"""Comprehensive unit, integration, boundary, security, and UI gate tests
covering all 5 ODC upgrades (Task TEST-UPG-COMPREHENSIVE).

Upgrade 1: JA/VI Taxonomy, Per-Project Folder Mapping & Preserve Mode
Upgrade 2: DMS Glossary Auto-Extraction & Batch Multi-File / ZIP Translation
Upgrade 3: QC Compare vs Spec / BA RTM Coverage Gaps
Upgrade 4: PM Release Notes & BA RTM Export via Dynamic Uploaded Templates
Upgrade 5: MCP Multi-Source Diversification & Frontend JS Gate
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
import shutil
import stat
import subprocess
import threading
import time
import unicodedata
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import docx
import openpyxl
import pytest

from projectbrain.ai import mcp as mcp_mod
from projectbrain.core.config import env
from projectbrain.core.db import db, ensure_doc_versioning_tables
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.gateway.project_memberships import upsert_project_membership
from projectbrain.graphify_engine import (
    ba_rtm,
    doc_scope_engine,
    doc_taxonomy,
    doc_versioning,
    learning_engine as le,
    qc_compare,
    template_hub,
    translator,
)
from projectbrain.graphify_engine.doc_build_runner import get_doc_build_runner
from projectbrain.graphify_engine.doc_taxonomy import ALL_DOC_GROUP_IDS, FIXED_ROOT_FOLDER_IDS
from projectbrain.graphify_engine.v31_contracts import (
    register_learned_rules_provider,
    reset_v31_contracts,
)
from projectbrain.server.routes import sources as sources_routes
from projectbrain.server.routes import translate as translate_routes
from tests.ges_helpers import login_session, make_ges_client, rotate_admin_token, seed_account

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_MODULES_ROOT = REPO_ROOT / "src" / "projectbrain" / "server" / "static" / "modules"

_USER_PW = "TestPass!2026"
_CDN_RE = re.compile(
    r"https?://(?:cdn\.|unpkg\.|cdnjs\.|fonts\.googleapis|fonts\.gstatic|jsdelivr)",
    re.I,
)
_INLINE_EVENT_ATTR_RE = re.compile(
    r"(?<!\.)\bon(?:click|change|input|submit|load|error|focus|blur|keyup|keydown|"
    r"mousedown|mouseup|mouseover|mouseout|dblclick|contextmenu)\s*=\s*[\"']",
    re.I,
)
_KEYFRAMES_RE = re.compile(r"@keyframes\b", re.I)


# =====================================================================
# Shared Helpers
# =====================================================================


def _auth(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _inject_zip_entry(base_zip_bytes: bytes, entry_name: str, entry_bytes: bytes) -> bytes:
    """Append a synthetic entry into an existing OOXML ZIP archive."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base_zip_bytes), "r") as zin:
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                zout.writestr(item, zin.read(item.filename))
            zout.writestr(entry_name, entry_bytes)
    return out.getvalue()


def _make_docx_bytes(paragraphs: List[str]) -> bytes:
    doc = docx.Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_xlsx_with_formula_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Budget"
    ws.append(["Item", "Cost"])
    ws.append(["Server", 100])
    ws.append(["Storage", 250])
    ws.append(["Total", "=SUM(B2:B3)"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_zip_bytes(entries: List[Tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, raw in entries:
            zf.writestr(name, raw)
    return buf.getvalue()


def _make_symlink_zip_bytes(entry_name: str, target_path: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zi = zipfile.ZipInfo(entry_name)
        zi.create_system = 3  # Unix
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, target_path.encode("utf-8"))
    return buf.getvalue()


def _extract_untrusted_payload(user_prompt: str) -> str:
    m = re.search(
        r"<pb_untrusted_nonce_[a-zA-Z0-9]+>\n(.*?)\n</pb_untrusted_nonce_[a-zA-Z0-9]+>",
        user_prompt,
        re.DOTALL,
    )
    return m.group(1) if m else user_prompt


def _patch_translate_spy_llm(
    monkeypatch: pytest.MonkeyPatch,
    transform: Callable[[str], str],
    captured: Optional[List[Tuple[str, str]]] = None,
) -> None:
    def _sync_call(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
        if captured is not None:
            captured.append((system_prompt, user_prompt))
        payload = _extract_untrusted_payload(user_prompt)
        return {
            "text": transform(payload),
            "finish_reason": "stop",
            "provider_used": "spy_llm",
            "model_used": "spy-v1",
        }

    async def _async_call(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
        return _sync_call(user_prompt, system_prompt=system_prompt)

    async def _fake_resolver(
        *, username: Optional[str] = None, project_id: Optional[str] = None
    ):
        return _sync_call, _async_call, "spy_llm", "spy-v1"

    monkeypatch.setattr(translate_routes, "_resolve_translation_llm_caller", _fake_resolver)


def _seed_dms_doc(
    project_id: str,
    doc_key: str,
    markdown_text: str,
    *,
    version: str = "v1.0",
    branch: str = "main",
    source_id: str = "__default__",
    doc_role: str = "spec",
    approval_status: str = "approved",
    status: str = "active",
    filename: Optional[str] = None,
    title: Optional[str] = None,
) -> str:
    ctx_src = None if source_id in ("__default__", "__shared__") else source_id
    now_ms = int(time.time() * 1000)
    doc_id = f"dv_{uuid.uuid4().hex[:16]}"
    file_sha = hashlib.sha256(markdown_text.encode("utf-8")).hexdigest()
    eff_filename = filename or f"{doc_key}.md"
    with tenant_context(project_id, branch, source_id=ctx_src):
        ensure_doc_versioning_tables()
        db.execute(
            """
            INSERT INTO document_versions (
                id, project_id, branch, doc_key, version, filename, file_sha256,
                total_units, status, created_at, source_id, scope, doc_role,
                title, author, created_by_username, owner, approval_status, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                doc_id,
                project_id,
                branch,
                doc_key,
                version,
                eff_filename,
                file_sha,
                1,
                status,
                now_ms,
                source_id,
                "source",
                doc_role,
                title or doc_key.upper(),
                "ba_seed",
                "ba_seed",
                "ba_seed",
                approval_status,
                now_ms,
            ),
        )
        db.execute(
            """
            INSERT INTO document_units (
                id, project_id, branch, doc_key, version, unit_index, unit_type,
                unit_title, unit_sha256, markdown_text, memory_ids_json,
                source_id, scope, doc_role
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                f"du_{uuid.uuid4().hex[:16]}",
                project_id,
                branch,
                doc_key,
                version,
                0,
                "section",
                title or doc_key.upper(),
                file_sha,
                markdown_text,
                "[]",
                source_id,
                "source",
                doc_role,
            ),
        )
        db.commit()
    return doc_id


def _setup_bound_project(
    client: Any,
    admin_hdr: Dict[str, str],
    ws_root: Path,
    *,
    program: str = "prog_upg",
    project_id: str = "proj_upg_1",
    strict_fixed_doc_folders: bool = True,
    folder_mapping: Optional[Dict[str, str]] = None,
) -> Path:
    docs_dir = ws_root / program / project_id / "document"
    src_dir = ws_root / program / project_id / "source"
    docs_dir.mkdir(parents=True, exist_ok=True)
    src_dir.mkdir(parents=True, exist_ok=True)
    r_p = client.post(
        "/master/projects",
        json={"project_id": program, "name": "Program UPG"},
        headers=admin_hdr,
    )
    assert r_p.status_code in (200, 201), r_p.text
    r_c = client.post(
        "/master/projects",
        json={"project_id": project_id, "name": f"Project {project_id}", "root_branch": "main"},
        headers=admin_hdr,
    )
    assert r_c.status_code in (200, 201), r_c.text
    r_bind = client.patch(
        f"/master/projects/{project_id}",
        json={
            "parent_program": program,
            "workspace_root_id": "primary",
            "workspace_rel_path": f"{program}/{project_id}",
            "source_rel_path": f"{program}/{project_id}/source",
            "docs_rel_path": f"{program}/{project_id}/document",
            "strict_fixed_doc_folders": strict_fixed_doc_folders,
            "sync_uploads_to_disk": True,
        },
        headers=admin_hdr,
    )
    assert r_bind.status_code == 200, r_bind.text
    if folder_mapping is not None:
        r_fm = client.put(
            "/sources/doc-build/folder-settings",
            json={
                "project_id": project_id,
                "strict_fixed_doc_folders": strict_fixed_doc_folders,
                "folder_mapping": folder_mapping,
            },
            headers=admin_hdr,
        )
        assert r_fm.status_code == 200, r_fm.text
    return docs_dir


def _collect_dry_run_items(dry: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    by_rel: Dict[str, Dict[str, Any]] = {}
    for g in dry.get("groups") or []:
        for key in ("sample_files", "items", "files"):
            entries = g.get(key)
            if isinstance(entries, list):
                for item in entries:
                    rel = item.get("relative_path") or item.get("rel_path") or item.get("filename")
                    if rel:
                        norm = dict(item)
                        norm.setdefault("folder_path", item.get("suggested_folder_path"))
                        norm.setdefault("doc_role", item.get("suggested_doc_role"))
                        by_rel[str(rel)] = norm
    return by_rel


def _upload_template_via_api(
    client: Any,
    hdr: Dict[str, str],
    *,
    project_id: str,
    filename: str,
    content: bytes,
    content_type: str,
    target_persona: str,
    category: str,
    doc_role: str,
    title: str,
    template_key: Optional[str] = None,
) -> Dict[str, Any]:
    data: Dict[str, str] = {
        "project_id": project_id,
        "title": title,
        "target_persona": target_persona,
        "category": category,
        "doc_role": doc_role,
    }
    if template_key:
        data["template_key"] = template_key
    resp = client.post(
        "/templates/upload",
        data=data,
        files={"file": (filename, content, content_type)},
        headers=hdr,
    )
    assert resp.status_code == 201, resp.text
    payload = resp.json()
    return payload["template"] if "template" in payload else payload


# =====================================================================
# Upgrade 1 — JA/VI Taxonomy & Per-Project Folder Mapping + Preserve Mode
# =====================================================================


@pytest.mark.parametrize(
    "rel_path,expected_group,expected_role",
    [
        # Japanese folders
        ("02_基本設計/spec.md", "02-design", None),
        ("02_基本設計/overview.md", "02-design", None),
        ("01-要件定義/a.docx", "01-requirements", None),
        ("05_結合テスト/tc.xlsx", "05-testing-qa", None),
        ("09_議事録/mom.md", "09-project-management", "meeting_notes"),
        # Vietnamese folders (unaccented + accented NFC & NFD)
        ("02_thiet_ke/screen.docx", "02-design", None),
        ("02_thiet_ke/screen_spec.docx", "02-design", "screen_spec"),
        ("05_kiem_thu/tc.xlsx", "05-testing-qa", None),
        (unicodedata.normalize("NFC", "02_thiết_kế/overview.md"), "02-design", None),
        (unicodedata.normalize("NFD", "02_thiết_kế/overview.md"), "02-design", None),
        (unicodedata.normalize("NFC", "05_kiểm_thử/suite.xlsx"), "05-testing-qa", None),
        (unicodedata.normalize("NFD", "05_kiểm_thử/suite.xlsx"), "05-testing-qa", None),
        (unicodedata.normalize("NFD", "01_yêu_cầu/alpha.docx"), "01-requirements", None),
        # Japanese filenames
        ("misc/画面遷移図.xlsx", "02-design", "screen_spec"),
        ("misc/テーブル定義.xlsx", "02-design", "db_design"),
        ("misc/テスト計画.docx", "05-testing-qa", "test_plan"),
        ("misc/受入テスト.md", "05-testing-qa", "uat_report"),
    ],
)
def test_upg1_classify_document_path_ja_vi_and_unicode_normalization(
    rel_path: str,
    expected_group: str,
    expected_role: Optional[str],
) -> None:
    res = doc_taxonomy.classify_document_path(rel_path)
    assert res["suggested_doc_group"] == expected_group, (
        f"{rel_path!r} classified as {res!r}, expected group {expected_group!r}"
    )
    assert res["suggested_folder_path"] == f"/{expected_group}"
    if expected_role is not None:
        assert res["suggested_doc_role"] == expected_role, (
            f"{rel_path!r} classified as {res!r}, expected role {expected_role!r}"
        )


def test_upg1_custom_folder_mapping_longest_prefix_and_preserve_mode_in_dry_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / "ws_upg1"
    ws_root.mkdir(parents=True, exist_ok=True)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _auth(admin_tok)
        docs_dir = _setup_bound_project(
            client,
            admin_hdr,
            ws_root,
            project_id="proj_upg1_map",
            strict_fixed_doc_folders=False,
            folder_mapping={
                "02_基本設計": "02-design",
                "Custom": "11-general",
                "Custom/QA": "05-testing-qa",
                "Custom/QA/Security": "08-security-compliance",
            },
        )

        # Create real documents matching custom prefixes and nested paths
        for rel, body in [
            ("02_基本設計/screen_flow.md", "# Basic Design\n"),
            ("Custom/notes.md", "# Misc notes\n"),
            ("Custom/QA/regression.md", "# QA Regression\n"),
            ("Custom/QA/Security/pentest.md", "# Security Test\n"),
            ("VendorDocs/Release/v2/guide.md", "# Vendor Guide\n"),
        ]:
            fp = docs_dir / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(body, encoding="utf-8")

        # 1. Taxonomy mode: custom folder_mapping longest-prefix wins over shorter prefix & built-in rules
        runner = get_doc_build_runner()
        dry_tax = runner.dry_run_doc_build(
            project_id="proj_upg1_map",
            root_id="project",
            rel_path="",
            branch="main",
            folder_mode="taxonomy",
            is_admin=True,
        )
        items_tax = _collect_dry_run_items(dry_tax)
        assert items_tax["02_基本設計/screen_flow.md"]["doc_group"] == "02-design"
        assert items_tax["02_基本設計/screen_flow.md"]["folder_path"] == "/02-design"
        assert items_tax["02_基本設計/screen_flow.md"]["matched_rule"] == "custom_folder:02_基本設計"

        assert items_tax["Custom/notes.md"]["doc_group"] == "11-general"
        assert items_tax["Custom/QA/regression.md"]["doc_group"] == "05-testing-qa"
        assert items_tax["Custom/QA/regression.md"]["matched_rule"] == "custom_folder:Custom/QA"
        assert items_tax["Custom/QA/Security/pentest.md"]["doc_group"] == "08-security-compliance"
        assert (
            items_tax["Custom/QA/Security/pentest.md"]["matched_rule"]
            == "custom_folder:Custom/QA/Security"
        )

        # 2. Preserve mode with strict_fixed_doc_folders=False keeps real relative folder paths
        dry_pres = runner.dry_run_doc_build(
            project_id="proj_upg1_map",
            root_id="project",
            rel_path="",
            branch="main",
            folder_mode="preserve",
            is_admin=True,
        )
        items_pres = _collect_dry_run_items(dry_pres)
        assert items_pres["VendorDocs/Release/v2/guide.md"]["folder_path"] == "/VendorDocs/Release/v2"
        assert items_pres["Custom/QA/regression.md"]["folder_path"] == "/Custom/QA"
        assert items_pres["Custom/QA/regression.md"]["doc_group"] == "05-testing-qa"
        assert items_pres["02_基本設計/screen_flow.md"]["folder_path"] == "/02_基本設計"
        assert items_pres["02_基本設計/screen_flow.md"]["doc_group"] == "02-design"

        # 3. Contrast: strict_fixed_doc_folders=True forces preserve mode outside 01..11 into fixed root
        r_strict = client.put(
            "/sources/doc-build/folder-settings",
            json={"project_id": "proj_upg1_map", "strict_fixed_doc_folders": True},
            headers=admin_hdr,
        )
        assert r_strict.status_code == 200, r_strict.text
        dry_strict = runner.dry_run_doc_build(
            project_id="proj_upg1_map",
            root_id="project",
            rel_path="",
            branch="main",
            folder_mode="preserve",
            is_admin=True,
        )
        items_strict = _collect_dry_run_items(dry_strict)
        root_seg = items_strict["VendorDocs/Release/v2/guide.md"]["folder_path"].strip("/").split("/")[0]
        assert root_seg in FIXED_ROOT_FOLDER_IDS


def test_upg1_folder_settings_boundaries_security_rbac_readonly_and_migration_idempotency(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / "ws_upg1_sec"
    ws_root.mkdir(parents=True, exist_ok=True)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _auth(admin_tok)
        proj = "proj_upg1_sec"
        _setup_bound_project(client, admin_hdr, ws_root, project_id=proj)

        # Unauthenticated rejected 401
        assert client.get(f"/sources/doc-build/folder-settings?project_id={proj}").status_code == 401
        assert (
            client.put(
                "/sources/doc-build/folder-settings",
                json={"project_id": proj, "strict_fixed_doc_folders": False},
            ).status_code
            == 401
        )

        # Exact boundary: 100 entries allowed (200), 101 entries rejected (400)
        map_100 = {f"Dir_{i:03d}": "02-design" for i in range(100)}
        r_100 = client.put(
            "/sources/doc-build/folder-settings",
            json={"project_id": proj, "folder_mapping": map_100},
            headers=admin_hdr,
        )
        assert r_100.status_code == 200, r_100.text
        assert len(r_100.json()["folder_mapping"]) == 100

        map_101 = {f"Dir_{i:03d}": "02-design" for i in range(101)}
        r_101 = client.put(
            "/sources/doc-build/folder-settings",
            json={"project_id": proj, "folder_mapping": map_101},
            headers=admin_hdr,
        )
        assert r_101.status_code == 400, r_101.text
        assert r_101.json()["detail"]["error"] == "invalid_folder_mapping"

        # Invalid/malicious mappings -> 400
        for bad_map in [
            {"../etc": "02-design"},
            {"a/../b": "02-design"},
            {"bad\x00dir": "02-design"},
            {"bad\u202edir": "02-design"},
            {"valid_dir": "99-unknown"},
            {"C:/Windows/System32": "02-design"},
            {"//server/share": "02-design"},
            {"   ": "02-design"},
        ]:
            r_bad = client.put(
                "/sources/doc-build/folder-settings",
                json={"project_id": proj, "folder_mapping": bad_map},
                headers=admin_hdr,
            )
            assert r_bad.status_code == 400, f"Expected 400 for {bad_map!r}, got {r_bad.status_code}: {r_bad.text}"

        # Persist a clean mapping and test double-run db.run_migrations() idempotency
        clean_map = {"02_基本設計": "02-design", "Custom/QA": "05-testing-qa"}
        r_save = client.put(
            "/sources/doc-build/folder-settings",
            json={
                "project_id": proj,
                "strict_fixed_doc_folders": False,
                "folder_mapping": clean_map,
            },
            headers=admin_hdr,
        )
        assert r_save.status_code == 200, r_save.text

        db.run_migrations()
        db.run_migrations()
        r_after = client.get(
            f"/sources/doc-build/folder-settings?project_id={proj}",
            headers=admin_hdr,
        )
        assert r_after.status_code == 200, r_after.text
        assert r_after.json()["strict_fixed_doc_folders"] is False
        assert r_after.json()["folder_mapping"] == clean_map
        assert [g["id"] for g in r_after.json()["taxonomy_groups"]] == list(FIXED_ROOT_FOLDER_IDS)

        # RBAC matrix
        pm_acc = seed_account("pm_u1", password=_USER_PW, role_preset="pm", allowed_projects=[proj])
        r_pm_get = client.get(f"/sources/doc-build/folder-settings?project_id={proj}", headers=_auth(pm_acc["token"]))
        assert r_pm_get.status_code == 200, r_pm_get.text
        r_pm_put = client.put(
            "/sources/doc-build/folder-settings",
            json={"project_id": proj, "folder_mapping": {"05_結合テスト": "05-testing-qa"}},
            headers=_auth(pm_acc["token"]),
        )
        assert r_pm_put.status_code == 200, r_pm_put.text

        client_acc = seed_account("cli_u1", password=_USER_PW, role_preset="client", allowed_projects=[proj])
        assert (
            client.get(f"/sources/doc-build/folder-settings?project_id={proj}", headers=_auth(client_acc["token"])).status_code
            == 403
        )
        assert (
            client.put(
                "/sources/doc-build/folder-settings",
                json={"project_id": proj, "strict_fixed_doc_folders": True},
                headers=_auth(client_acc["token"]),
            ).status_code
            == 403
        )

        for preset in ("auditor", "trainee", "developer"):
            acc = seed_account(f"{preset}_u1", password=_USER_PW, role_preset=preset, allowed_projects=[proj])
            r_put = client.put(
                "/sources/doc-build/folder-settings",
                json={"project_id": proj, "strict_fixed_doc_folders": True},
                headers=_auth(acc["token"]),
            )
            assert r_put.status_code == 403, f"Role {preset} should get 403 on PUT folder-settings, got {r_put.status_code}: {r_put.text}"
        for member_role in ("kb_reader", "doc_reader"):
            acc = seed_account(f"{member_role}_u1", password=_USER_PW, role_preset="developer", allowed_projects=[proj])
            upsert_project_membership(acc["username"], proj, member_role, granted_by="admin")
            tok = login_session(client, acc["username"], acc["password"])
            r_put = client.put(
                "/sources/doc-build/folder-settings",
                json={"project_id": proj, "strict_fixed_doc_folders": True},
                headers=_auth(tok),
            )
            assert r_put.status_code == 403, f"Member role {member_role} should get 403 on PUT folder-settings, got {r_put.status_code}: {r_put.text}"

        # PB_READ_ONLY=true blocks PUT (403)
        monkeypatch.setenv("PB_READ_ONLY", "true")
        r_ro = client.put(
            "/sources/doc-build/folder-settings",
            json={"project_id": proj, "strict_fixed_doc_folders": True},
            headers=admin_hdr,
        )
        assert r_ro.status_code == 403, r_ro.text


# =====================================================================
# Upgrade 2 — Auto-Extract Glossary from DMS + Batch Multi-File / ZIP
# =====================================================================


def test_upg2_glossary_auto_extract_compounds_identifiers_acl_and_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proj = "proj_upg2_ext"
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _auth(admin_tok)
        pm_acc = seed_account("pm_ext", password=_USER_PW, role_preset="pm", allowed_projects=[proj])
        ba_acc = seed_account("ba_ext", password=_USER_PW, role_preset="ba", allowed_projects=[proj])
        cli_acc = seed_account("cli_ext", password=_USER_PW, role_preset="client", allowed_projects=[proj])

        # Seed existing glossary term that MUST be skipped by auto-extract
        r_term = client.post(
            "/translate/glossary",
            json={
                "project_id": proj,
                "source_term": "既存用語",
                "target_term": "Thuật ngữ hiện có",
                "source_lang": "ja",
                "target_lang": "vi",
            },
            headers=admin_hdr,
        )
        assert r_term.status_code in (200, 201), r_term.text
        before_terms = translator.list_glossary_terms(proj, active_only=False)

        # Seed allowed doc and ACL-denied secret doc
        _seed_dms_doc(
            proj,
            "allowed_ja_spec",
            (
                "# 基本設計 Specification\n\n"
                "画面遷移図 と 結合テスト を確認し、検収 を実施する。\n"
                "Refer to SCR-001, Project-Brain, OAuth2, and 既存用語.\n"
                "基本設計 画面遷移図 結合テスト 検収 SCR-001 Project-Brain OAuth2.\n"
            ),
            doc_role="system_design",
        )
        _seed_dms_doc(
            proj,
            "restricted_secret_spec",
            "秘密契約書 CONFIDENTIAL_TOKEN_XYZ ZXQ-999\n",
            doc_role="security_policy",
        )

        # Deny ba_ext access to restricted_secret_spec
        doc_scope_engine.grant_document_access(
            proj,
            subject_type="username",
            subject_value="ba_ext",
            target_type="doc_key",
            target_value="restricted_secret_spec",
            effect="deny",
            granted_by_username="admin",
        )

        # Unauth 401 & Client 403
        assert (
            client.post("/translate/glossary/auto-extract", json={"project_id": proj}).status_code
            == 401
        )
        assert (
            client.post(
                "/translate/glossary/auto-extract",
                json={"project_id": proj},
                headers=_auth(cli_acc["token"]),
            ).status_code
            == 403
        )

        # 1. Explicit doc_key extraction extracts JA compounds & Latin identifiers, skips existing, does NOT mutate DB
        r_ext = client.post(
            "/translate/glossary/auto-extract",
            json={
                "project_id": proj,
                "doc_keys": ["allowed_ja_spec"],
                "source_lang": "auto",
                "target_lang": "vi",
                "max_candidates": 50,
                "use_llm": False,
            },
            headers=_auth(pm_acc["token"]),
        )
        assert r_ext.status_code == 200, r_ext.text
        data = r_ext.json()
        terms_found = {c["term"] for c in data["candidates"]}
        for expected in ("基本設計", "画面遷移図", "結合テスト", "検収", "SCR-001", "Project-Brain", "OAuth2"):
            assert expected in terms_found, f"Missing {expected!r} in extracted terms: {terms_found}"
        assert "既存用語" not in terms_found
        assert data["existing_glossary_skipped"] >= 1
        assert data["docs_scanned"] == 1
        assert data["provider_used"] == "local_offline_extractor"
        after_terms = translator.list_glossary_terms(proj, active_only=False)
        assert after_terms == before_terms, "auto-extract MUST NOT mutate glossary DB"

        # 2. Explicit denied doc_key -> 403
        r_denied = client.post(
            "/translate/glossary/auto-extract",
            json={
                "project_id": proj,
                "doc_keys": ["restricted_secret_spec"],
                "source_lang": "auto",
                "target_lang": "vi",
            },
            headers=_auth(ba_acc["token"]),
        )
        assert r_denied.status_code == 403, r_denied.text

        # 3. Auto-scan (no doc_keys) skips denied doc silently without leaking its content
        r_scan = client.post(
            "/translate/glossary/auto-extract",
            json={
                "project_id": proj,
                "source_lang": "auto",
                "target_lang": "vi",
            },
            headers=_auth(ba_acc["token"]),
        )
        assert r_scan.status_code == 200, r_scan.text
        scan_data = r_scan.json()
        scan_terms = {c["term"] for c in scan_data["candidates"]}
        assert scan_data["skipped_unauthorized"] >= 1
        assert "allowed_ja_spec" in scan_data["doc_keys_scanned"]
        assert "restricted_secret_spec" not in scan_data["doc_keys_scanned"]
        assert "秘密契約書" not in scan_terms
        assert "CONFIDENTIAL_TOKEN_XYZ" not in scan_terms
        assert "ZXQ-999" not in scan_terms

        # 4. Rate limit enforcement (429 + Retry-After) when use_llm=True
        monkeypatch.setenv("PB_TRANSLATE_TEXT_RATE_LIMIT", "1")
        monkeypatch.setenv("PB_TRANSLATE_RATE_WINDOW_SECONDS", "60")
        translate_routes.translate_rate_limiter.reset()
        _patch_translate_spy_llm(monkeypatch, lambda s: "{}")

        r_rl_1 = client.post(
            "/translate/glossary/auto-extract",
            json={
                "project_id": proj,
                "doc_keys": ["allowed_ja_spec"],
                "use_llm": True,
            },
            headers=_auth(pm_acc["token"]),
        )
        assert r_rl_1.status_code == 200, r_rl_1.text
        r_rl_2 = client.post(
            "/translate/glossary/auto-extract",
            json={
                "project_id": proj,
                "doc_keys": ["allowed_ja_spec"],
                "use_llm": True,
            },
            headers=_auth(pm_acc["token"]),
        )
        assert r_rl_2.status_code == 429, r_rl_2.text
        assert r_rl_2.headers.get("retry-after")


def test_upg2_batch_translate_multifile_zip_nested_formula_cwe1236_and_security(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proj = "proj_upg2_batch"
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        rotate_admin_token(client, "pb_tok_admin")
        pm_acc = seed_account("pm_batch", password=_USER_PW, role_preset="pm", allowed_projects=[proj])
        pm_hdr = _auth(pm_acc["token"])
        translate_routes.translate_rate_limiter.reset()

        # Spy LLM preserves PB_SEG framing, prefixes text, and injects CWE-1236 formula payload for "Server"
        seg_re = re.compile(r"(<<<PB_SEG_(\d+)>>>\n)(.*?)(\n<<<PB_END_\2>>>)", re.DOTALL)

        def _evil_or_tr(text: str) -> str:
            if seg_re.search(text):
                def _repl(m: re.Match[str]) -> str:
                    body = m.group(3)
                    tr = "=CMD|'/C calc'!A0" if body.strip() == "Server" else f"[VI] {body}"
                    return f"{m.group(1)}{tr}{m.group(4)}"
                return seg_re.sub(_repl, text)
            if text.strip() == "Server":
                return "=CMD|'/C calc'!A0"
            return f"[VI] {text}"

        _patch_translate_spy_llm(monkeypatch, _evil_or_tr)

        docx_bytes = _make_docx_bytes(["Basic design overview"])
        xlsx_bytes = _make_xlsx_with_formula_bytes()
        md_bytes = b"# Release Note\n\nAll tests passed.\n"

        # 1. Multi-file upload (.docx + .xlsx with =SUM + .md)
        r_batch = client.post(
            "/translate/batch",
            data={
                "project_id": proj,
                "source_lang": "en",
                "target_lang": "vi",
                "output_mode": "replace",
            },
            files=[
                ("files", ("guide.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")),
                ("files", ("budget.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")),
                ("files", ("notes.md", md_bytes, "text/markdown")),
            ],
            headers=pm_hdr,
        )
        assert r_batch.status_code == 200, r_batch.text
        job = r_batch.json()
        assert job["has_artifact"] is True
        assert "output_artifact_key" not in job
        assert job["total_files"] == 3
        assert job["succeeded_files"] == 3
        assert job["failed_files"] == 0
        dl_url = job["download_url"]

        r_dl = client.get(f"{dl_url}?project_id={proj}", headers=pm_hdr)
        assert r_dl.status_code == 200, r_dl.text
        assert r_dl.headers.get("x-content-type-options") == "nosniff"
        assert r_dl.headers.get("content-security-policy") == "sandbox"

        with zipfile.ZipFile(io.BytesIO(r_dl.content)) as zf:
            names = set(zf.namelist())
            assert "manifest.json" in names
            assert "guide_vi.docx" in names
            assert "budget_vi.xlsx" in names
            assert "notes_vi.md" in names

            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            assert manifest["total_files"] == 3
            assert manifest["succeeded_files"] == 3
            assert manifest["status"] == "completed"

            # Verify preserved =SUM formula AND CWE-1236 neutralization in translated .xlsx
            wb_out = openpyxl.load_workbook(io.BytesIO(zf.read("budget_vi.xlsx")), data_only=False)
            ws_out = wb_out["Budget"]
            assert ws_out["B4"].value == "=SUM(B2:B3)"
            server_cell = str(ws_out["A2"].value)
            assert not server_cell.startswith("="), f"CWE-1236 formula not neutralized: {server_cell!r}"
            assert server_cell.startswith("'"), f"Expected leading quote neutralization, got {server_cell!r}"
            assert "CMD|" in server_cell

        # 2. Single .zip archive with nested directory structure preserved
        nested_zip = _make_zip_bytes(
            [
                ("docs/a.md", b"# Alpha\n\nNested markdown.\n"),
                ("specs/b.xlsx", xlsx_bytes),
            ]
        )
        r_zip = client.post(
            "/translate/batch",
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=[("files", ("bundle.zip", nested_zip, "application/zip"))],
            headers=pm_hdr,
        )
        assert r_zip.status_code == 200, r_zip.text
        r_zip_dl = client.get(f"{r_zip.json()['download_url']}?project_id={proj}", headers=pm_hdr)
        assert r_zip_dl.status_code == 200, r_zip_dl.text
        with zipfile.ZipFile(io.BytesIO(r_zip_dl.content)) as zf:
            names = set(zf.namelist())
            assert {"manifest.json", "docs/a_vi.md", "specs/b_vi.xlsx"}.issubset(names)

        # 3. Boundary: 21 files (> MAX_BATCH_FILES=20) -> 400
        too_many = [("files", (f"f_{i:02d}.md", b"hello\n", "text/markdown")) for i in range(21)]
        r_21 = client.post(
            "/translate/batch",
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=too_many,
            headers=pm_hdr,
        )
        assert r_21.status_code == 400, r_21.text
        assert r_21.json()["detail"]["error"] == "batch_file_limit_exceeded"

        # 4. Security: Zip-Slip & symlink inside .zip -> 400
        slip_zip = _make_zip_bytes([("../../evil.txt", b"pwned")])
        r_slip = client.post(
            "/translate/batch",
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=[("files", ("slip.zip", slip_zip, "application/zip"))],
            headers=pm_hdr,
        )
        assert r_slip.status_code == 400, r_slip.text

        sym_zip = _make_symlink_zip_bytes("docs/link.md", "/etc/passwd")
        r_sym = client.post(
            "/translate/batch",
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=[("files", ("sym.zip", sym_zip, "application/zip"))],
            headers=pm_hdr,
        )
        assert r_sym.status_code == 400, r_sym.text

        # 5. Security: .xlsm and spoofed .xlsx with vbaProject.bin / Excel 4.0 macrosheet -> 400 macros_forbidden
        r_xlsm = client.post(
            "/translate/batch",
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=[("files", ("macro.xlsm", xlsx_bytes, "application/vnd.ms-excel.sheet.macroEnabled.12"))],
            headers=pm_hdr,
        )
        assert r_xlsm.status_code == 400, r_xlsm.text
        assert r_xlsm.json()["detail"]["error"] == "macros_forbidden"

        xlsm_zip = _make_zip_bytes([("docs/macro.xlsm", xlsx_bytes)])
        r_xlsm_zip = client.post(
            "/translate/batch",
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=[("files", ("xlsm_bundle.zip", xlsm_zip, "application/zip"))],
            headers=pm_hdr,
        )
        assert r_xlsm_zip.status_code == 400, r_xlsm_zip.text
        assert r_xlsm_zip.json()["detail"]["error"] == "macros_forbidden"

        spoof_vba = _inject_zip_entry(xlsx_bytes, "xl/vbaProject.bin", b"\xd0\xcf\x11\xe0dummy")
        vba_zip = _make_zip_bytes([("specs/vba.xlsx", spoof_vba)])
        r_vba = client.post(
            "/translate/batch",
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=[("files", ("vba_bundle.zip", vba_zip, "application/zip"))],
            headers=pm_hdr,
        )
        assert r_vba.status_code == 400, r_vba.text
        assert r_vba.json()["detail"]["error"] == "macros_forbidden"

        spoof_xlm4 = _inject_zip_entry(
            xlsx_bytes,
            "xl/macrosheets/sheet1.xml",
            b"<macrosheet xmlns='http://schemas.openxmlformats.org/spreadsheetml/2006/main'/>",
        )
        xlm4_zip = _make_zip_bytes([("specs/xlm4.xlsx", spoof_xlm4)])
        r_xlm4 = client.post(
            "/translate/batch",
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=[("files", ("xlm4_bundle.zip", xlm4_zip, "application/zip"))],
            headers=pm_hdr,
        )
        assert r_xlm4.status_code == 400, r_xlm4.text
        assert r_xlm4.json()["detail"]["error"] == "macros_forbidden"

        # 6. RBAC: client, auditor, trainee, kb_reader, doc_reader -> 403
        for preset in ("client", "auditor", "trainee"):
            acc = seed_account(f"{preset}_b2", password=_USER_PW, role_preset=preset, allowed_projects=[proj])
            r_forb = client.post(
                "/translate/batch",
                data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
                files=[("files", ("ok.md", b"hello\n", "text/markdown"))],
                headers=_auth(acc["token"]),
            )
            assert r_forb.status_code == 403, f"{preset} should get 403 on batch translate, got {r_forb.status_code}"
        for member_role in ("kb_reader", "doc_reader"):
            acc = seed_account(f"{member_role}_b2", password=_USER_PW, role_preset="developer", allowed_projects=[proj])
            upsert_project_membership(acc["username"], proj, member_role, granted_by="admin")
            tok = login_session(client, acc["username"], acc["password"])
            r_forb = client.post(
                "/translate/batch",
                data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
                files=[("files", ("ok.md", b"hello\n", "text/markdown"))],
                headers=_auth(tok),
            )
            assert r_forb.status_code == 403, f"{member_role} should get 403 on batch translate, got {r_forb.status_code}"

        # 7. Rate limit -> 429 + Retry-After
        monkeypatch.setenv("PB_TRANSLATE_FILE_RATE_LIMIT", "1")
        monkeypatch.setenv("PB_TRANSLATE_RATE_WINDOW_SECONDS", "60")
        translate_routes.translate_rate_limiter.reset()
        rl_acc = seed_account("pm_batch_rl", password=_USER_PW, role_preset="pm", allowed_projects=[proj])
        r_f1 = client.post(
            "/translate/batch",
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=[("files", ("one.md", b"one\n", "text/markdown"))],
            headers=_auth(rl_acc["token"]),
        )
        assert r_f1.status_code == 200, r_f1.text
        r_f2 = client.post(
            "/translate/batch",
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=[("files", ("two.md", b"two\n", "text/markdown"))],
            headers=_auth(rl_acc["token"]),
        )
        assert r_f2.status_code == 429, r_f2.text
        assert r_f2.headers.get("retry-after")


# =====================================================================
# Upgrade 3 — QC Compare vs Spec / BA RTM Coverage Gaps
# =====================================================================


def test_upg3_qc_compare_spec_coverage_ba_rtm_dms_acl_and_xlsx_cwe1236(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proj = "proj_upg3_qc"
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        rotate_admin_token(client, "pb_tok_admin")
        qc_acc = seed_account("qc_u3", password=_USER_PW, role_preset="qc", allowed_projects=[proj])
        qc_hdr = _auth(qc_acc["token"])

        # Seed 4 formal BA requirements (including CWE-1236 payload in REQ-04 title!)
        with tenant_context(proj, "main"):
            for req_code, title, desc in [
                ("REQ-01", "User login with MFA", "Authenticate via SSO and verify TOTP code"),
                ("REQ-02", "Password reset flow", "Send one-time email token for password recovery"),
                ("REQ-03", "Audit log export", "Export immutable audit entries as CSV"),
                ("REQ-04", "=CMD|'/C calc'!A0", "Biometric hardware token enrolment protocol"),
            ]:
                ba_rtm.create_requirement(
                    proj,
                    branch="main",
                    req_code=req_code,
                    title=title,
                    description=desc,
                    priority="P1",
                )

        inline_sources = [
            {
                "author_member": "alice",
                "display_name": "Alice",
                "testcases": [
                    {"title": "Verify REQ-01 MFA login", "steps": ["Enter creds", "Enter TOTP"], "expected_result": "Signed in"},
                    {"title": "Verify REQ-02 password reset email", "steps": ["Click forgot"], "expected_result": "Email sent"},
                ],
            },
            {
                "author_member": "bob",
                "display_name": "Bob",
                "testcases": [
                    {"title": "Check REQ-02 reset token expiry", "steps": ["Wait 15m"], "expected_result": "Expired"},
                    {"title": "Check REQ-03 audit log CSV export", "steps": ["Export CSV"], "expected_result": "Downloaded"},
                ],
            },
            {
                "author_member": "carol",
                "display_name": "Carol",
                "testcases": [
                    {"title": "Verify REQ-01 invalid MFA rejection", "steps": ["Enter wrong code"], "expected_result": "401 denied"},
                ],
            },
        ]

        # 1. Compare 3 members with use_project_requirements=True
        r_cmp = client.post(
            "/qa/compare",
            json={
                "project_id": proj,
                "title": "Auth Sprint Comparison",
                "inline_sources": inline_sources,
                "use_project_requirements": True,
            },
            headers=qc_hdr,
        )
        assert r_cmp.status_code == 201, r_cmp.text
        comp = r_cmp.json()
        spec_cov = comp["summary_metrics"]["spec_coverage"]
        assert spec_cov["total_requirements"] == 4
        assert spec_cov["covered_count"] == 3
        assert spec_cov["uncovered_count"] == 1
        assert spec_cov["spec_coverage_pct"] == 75.0

        req_map = {r["req_code"]: r for r in spec_cov["requirements"]}
        assert req_map["REQ-01"]["covered"] is True
        assert sorted(req_map["REQ-01"]["covered_by_members"]) == ["alice", "carol"]
        assert sorted(req_map["REQ-02"]["covered_by_members"]) == ["alice", "bob"]
        assert req_map["REQ-03"]["covered_by_members"] == ["bob"]
        assert [u["req_code"] for u in spec_cov["uncovered_requirements"]] == ["REQ-04"]

        # 2. Export multi-sheet .xlsx -> verify "Spec Coverage Gaps" sheet & CWE-1236 neutralization
        r_exp = client.post(
            f"/qa/comparisons/{comp['id']}/export",
            json={"project_id": proj, "format": "xlsx"},
            headers=qc_hdr,
        )
        assert r_exp.status_code == 200, r_exp.text
        wb = openpyxl.load_workbook(io.BytesIO(r_exp.content), data_only=False)
        assert "Spec Coverage Gaps" in wb.sheetnames
        ws_gap = wb["Spec Coverage Gaps"]
        gap_rows = list(ws_gap.iter_rows(values_only=True))
        req04_row = next(r for r in gap_rows if r and r[0] == "REQ-04")
        assert req04_row[3] == "Uncovered"
        title_cell = str(req04_row[1])
        assert not title_cell.startswith("="), f"CWE-1236 formula leaked in Spec Coverage Gaps: {title_cell!r}"
        assert title_cell.startswith("'")
        assert "CMD|" in title_cell

        # 3. Compare with reference_doc_key (DMS Markdown spec without formal BA RTM rows)
        _seed_dms_doc(
            proj,
            "dms_auth_spec",
            (
                "# Auth Feature Specification\n\n"
                "| Req ID | Requirement | Priority |\n"
                "| --- | --- | --- |\n"
                "| REQ-01 | SSO MFA login | P1 |\n"
                "| REQ-02 | Password reset email flow | P1 |\n"
                "| REQ-03 | Audit log export CSV | P2 |\n"
                "| REQ-04 | Webhook HMAC rotation | P1 |\n"
            ),
            doc_role="srs",
        )
        r_doc_cmp = client.post(
            "/qa/compare",
            json={
                "project_id": proj,
                "title": "Compare vs DMS Spec",
                "inline_sources": inline_sources[:2],
                "reference_doc_key": "dms_auth_spec",
            },
            headers=qc_hdr,
        )
        assert r_doc_cmp.status_code == 201, r_doc_cmp.text
        doc_cov = r_doc_cmp.json()["summary_metrics"]["spec_coverage"]
        assert {r["req_code"] for r in doc_cov["requirements"]} == {
            "REQ-01",
            "REQ-02",
            "REQ-03",
            "REQ-04",
        }
        assert [u["req_code"] for u in doc_cov["uncovered_requirements"]] == ["REQ-04"]

        # 4. Security: Traversal reference_doc_key -> 400
        r_trav = client.post(
            "/qa/compare",
            json={
                "project_id": proj,
                "title": "Traversal Test",
                "inline_sources": inline_sources[:2],
                "reference_doc_key": "../secret",
            },
            headers=qc_hdr,
        )
        assert r_trav.status_code == 400, r_trav.text

        # 5. Security: M9 ACL returns 403 BEFORE reading denied reference_doc_key
        _seed_dms_doc(
            proj,
            "denied_spec_doc",
            "## REQ-99 Secret internal requirement\n",
            doc_role="security_policy",
        )
        doc_scope_engine.grant_document_access(
            proj,
            subject_type="username",
            subject_value="qc_u3",
            target_type="doc_key",
            target_value="denied_spec_doc",
            effect="deny",
            granted_by_username="admin",
        )
        read_spy_calls: List[str] = []
        orig_get_content = doc_versioning.get_document_content

        def _spy_get_content(*args: Any, **kwargs: Any):
            read_spy_calls.append(str(kwargs.get("doc_key") or ""))
            return orig_get_content(*args, **kwargs)

        monkeypatch.setattr(doc_versioning, "get_document_content", _spy_get_content)
        r_acl = client.post(
            "/qa/compare",
            json={
                "project_id": proj,
                "title": "ACL Denied Ref Doc",
                "inline_sources": inline_sources[:2],
                "reference_doc_key": "denied_spec_doc",
            },
            headers=qc_hdr,
        )
        assert r_acl.status_code == 403, r_acl.text
        assert "denied_spec_doc" not in read_spy_calls, "Denied doc content must NOT be read before ACL check"


# =====================================================================
# Upgrade 4 — PM Release Notes & BA RTM Export via Dynamic Uploaded Templates
# =====================================================================


def test_upg4_pm_release_notes_and_ba_rtm_export_with_dynamic_templates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proj = "proj_upg4_a"
    foreign_proj = "proj_upg4_b"
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _auth(admin_tok)
        pm_acc = seed_account(
            "pm_u4", password=_USER_PW, role_preset="pm", allowed_projects=[proj, foreign_proj]
        )
        ba_acc = seed_account(
            "ba_u4", password=_USER_PW, role_preset="ba", allowed_projects=[proj, foreign_proj]
        )
        pm_hdr = _auth(pm_acc["token"])
        ba_hdr = _auth(ba_acc["token"])

        # Seed approved doc + internal learned rule (must NOT leak to client_summary)
        _seed_dms_doc(proj, "rel_spec", "# Core Spec\n", version="v1.0", approval_status="approved")
        reset_v31_contracts()
        register_learned_rules_provider(le.learned_rules_provider)
        with tenant_context(proj, "main"):
            fb_int = le.submit_feedback(
                project_id=proj,
                source_surface="pm_search",
                feedback_type="domain_rule",
                user_correction_text="INTERNAL_SECRET_RULE_DO_NOT_LEAK",
                query_text="release notes v1.0-GA rel_spec",
                submitted_by_username="ba_u4",
                visibility="internal",
            )
            asyncio.run(
                le.review_feedback(
                    proj,
                    fb_int["id"],
                    decision="approve",
                    reviewer_username="pm_u4",
                    trigger_pattern="release notes v1.0-GA rel_spec",
                    verified_correction="INTERNAL_SECRET_RULE_DO_NOT_LEAK",
                    visibility="internal",
                )
            )

        # 1. Upload corporate PM Markdown release template containing variables, sections, and external tracking image
        pm_tpl_md = (
            "# Corporate Release Brief — {{release_tag}} ({{project_name}})\n\n"
            "![tracker](https://evil.example/pixel.png)\n\n"
            "- Approved Docs: {{approved_docs_count}}\n"
            "- Author: {{author}}\n\n"
            "## Approved Docs Summary\n{{approved_documents}}\n\n"
            "## Verified Reqs\n{{verified_requirements}}\n"
        ).encode("utf-8")
        pm_tpl = _upload_template_via_api(
            client,
            pm_hdr,
            project_id=proj,
            filename="corp_release_notes.md",
            content=pm_tpl_md,
            content_type="text/markdown",
            target_persona="pm",
            category="pm",
            doc_role="release_notes",
            title="Corp Release Notes MD",
        )
        foreign_pm_tpl = _upload_template_via_api(
            client,
            pm_hdr,
            project_id=foreign_proj,
            filename="foreign_release.md",
            content=b"# Foreign {{release_tag}}\n",
            content_type="text/markdown",
            target_persona="pm",
            category="pm",
            doc_role="release_notes",
            title="Foreign PM Template",
        )

        # Generate release notes using uploaded PM template
        r_rn = client.post(
            "/pm/release-notes/generate",
            json={
                "project_id": proj,
                "branch": "main",
                "from_ref": "v0.9",
                "to_ref": "v1.0",
                "release_tag": "v1.0-GA",
                "template_id": pm_tpl["id"],
            },
            headers=pm_hdr,
        )
        assert r_rn.status_code == 200, r_rn.text
        rn = r_rn.json()
        assert rn["template_applied"] is not None
        assert rn["template_applied"]["id"] == pm_tpl["id"]
        assert rn["template_applied"]["title"] == "Corp Release Notes MD"
        assert rn["template_applied"]["format_type"] == "markdown"

        tech_md = rn["technical_markdown"]
        assert "Corporate Release Brief — v1.0-GA (proj_upg4_a)" in tech_md
        assert "rel_spec" in tech_md
        assert "https://evil.example/pixel.png" not in tech_md
        assert "INTERNAL_SECRET_RULE_DO_NOT_LEAK" not in rn["client_summary"]
        assert "Corporate Release Brief" not in rn["client_summary"]

        # Invalid & foreign template_id -> 404 template_not_found
        for bad_tid in ("tpl_does_not_exist", foreign_pm_tpl["id"]):
            r_nf = client.post(
                "/pm/release-notes/generate",
                json={
                    "project_id": proj,
                    "branch": "main",
                    "from_ref": "v0.9",
                    "to_ref": "v1.0",
                    "template_id": bad_tid,
                },
                headers=pm_hdr,
            )
            assert r_nf.status_code == 404, r_nf.text
            assert r_nf.json()["detail"]["error"] == "template_not_found"

        # 2. Download starter ba_rtm_xlsx corporate template and upload to project
        r_sample = client.get(f"/templates/samples/ba_rtm_xlsx?project_id={proj}", headers=ba_hdr)
        assert r_sample.status_code == 200, r_sample.text
        rtm_tpl = _upload_template_via_api(
            client,
            ba_hdr,
            project_id=proj,
            filename="corp_rtm.xlsx",
            content=r_sample.content,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            target_persona="ba",
            category="ba",
            doc_role="rtm",
            title="Corp BA RTM XLSX",
        )
        foreign_rtm_tpl = _upload_template_via_api(
            client,
            ba_hdr,
            project_id=foreign_proj,
            filename="foreign_rtm.xlsx",
            content=r_sample.content,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            target_persona="ba",
            category="ba",
            doc_role="rtm",
            title="Foreign RTM XLSX",
        )

        # Seed 4 requirements (more than starter template's 2 sample rows to force formula shift) + CWE-1236 payload
        with tenant_context(proj, "main"):
            for code, title in [
                ("REQ-101", "OAuth2 SSO login"),
                ("REQ-102", "Project RBAC enforcement"),
                ("REQ-103", "=CMD|'/C calc'!A0"),
                ("REQ-104", "Audit export CSV"),
            ]:
                ba_rtm.create_requirement(
                    proj,
                    branch="main",
                    req_code=code,
                    title=title,
                    priority="P1",
                )

        r_rtm = client.get(
            f"/ba/rtm/export.xlsx?project_id={proj}&template_id={rtm_tpl['id']}",
            headers=ba_hdr,
        )
        assert r_rtm.status_code == 200, r_rtm.text
        assert r_rtm.headers.get("x-content-type-options") == "nosniff"
        assert r_rtm.headers.get("content-security-policy") == "sandbox"

        wb = openpyxl.load_workbook(io.BytesIO(r_rtm.content), data_only=False)
        ws = wb["Traceability_Matrix"]
        # Merged banner row 1 preserved with substituted title
        assert any(str(rng) == "A1:G1" for rng in ws.merged_cells.ranges)
        assert "Traceability Matrix" in str(ws["A1"].value)
        assert proj in str(ws["A1"].value)
        # Headers row 3 preserved
        headers = [ws.cell(3, c).value for c in range(1, 8)]
        assert headers == [
            "Req ID",
            "Requirement",
            "Priority",
            "Module",
            "Test Case Ref",
            "Status",
            "Owner",
        ]
        # Freeze panes preserved
        assert ws.freeze_panes == "A4"
        # Check invalid & foreign template_id -> 404 template_not_found BEFORE asserting title mapping
        for bad_tid in ("tpl_missing_ba", foreign_rtm_tpl["id"]):
            r_nf = client.get(
                f"/ba/rtm/export.xlsx?project_id={proj}&template_id={bad_tid}",
                headers=ba_hdr,
            )
            assert r_nf.status_code == 404, r_nf.text
            assert r_nf.json()["detail"]["error"] == "template_not_found"

        # Summary formula shifted from row 6 (=COUNTA(A4:A5)) down to row 8 (=COUNTA(A4:A7))
        assert ws.cell(8, 1).value == "Total Requirements"
        assert ws.cell(8, 2).value == "=COUNTA(A4:A7)"

        # All 4 requirements present + CWE-1236 neutralized on REQ-103
        data_rows = [
            [ws.cell(r, c).value for c in range(1, 8)]
            for r in range(4, 8)
        ]
        by_code = {str(r[0]): r for r in data_rows}
        assert set(by_code.keys()) == {"REQ-101", "REQ-102", "REQ-103", "REQ-104"}
        assert by_code["REQ-101"][1] == "OAuth2 SSO login", (
            f"Expected requirement title in 'Requirement' column, got {by_code['REQ-101'][1]!r}"
        )
        cwe_title = str(by_code["REQ-103"][1])
        assert not cwe_title.startswith("="), f"CWE-1236 formula not neutralized in BA RTM export: {cwe_title!r}"
        assert cwe_title.startswith("'")
        assert "CMD|" in cwe_title


# =====================================================================
# Upgrade 5 — MCP Multi-Source Diversification & Frontend JS Gate
# =====================================================================


def test_upg5_mcp_diversify_items_by_source_id_preserves_all_sources() -> None:
    nodes = [
        {"id": f"src_a_{i}", "source_id": "backend-api", "label": f"API {i}"}
        for i in range(4)
    ] + [
        {"id": f"src_b_{i}", "source_id": "frontend-web", "label": f"Web {i}"}
        for i in range(4)
    ] + [
        {"id": f"src_c_{i}", "source_id": "mobile-ios", "label": f"iOS {i}"}
        for i in range(4)
    ]
    assert len(nodes) == 12

    diversified = mcp_mod._diversify_items_by_source_id(nodes, 3)
    assert len(diversified) == 3
    assert [it["source_id"] for it in diversified] == [
        "backend-api",
        "frontend-web",
        "mobile-ios",
    ]

    # Round-robin ordering across 6 items
    div6 = mcp_mod._diversify_items_by_source_id(nodes, 6)
    assert [it["id"] for it in div6] == [
        "src_a_0",
        "src_b_0",
        "src_c_0",
        "src_a_1",
        "src_b_1",
        "src_c_1",
    ]

    # Boundary & metadata.source_id fallback
    assert mcp_mod._diversify_items_by_source_id(nodes, 0) == []
    assert mcp_mod._diversify_items_by_source_id(nodes[:2], 5) == nodes[:2]
    meta_items = [
        {"id": "m1", "metadata": {"source_id": "s1"}},
        {"id": "m2", "metadata": {"source_id": "s1"}},
        {"id": "m3", "metadata": {"source_id": "s2"}},
        {"id": "m4", "metadata": {"source_id": "s3"}},
    ]
    assert [it["id"] for it in mcp_mod._diversify_items_by_source_id(meta_items, 3)] == [
        "m1",
        "m3",
        "m4",
    ]
    # Non-dict list falls back to simple slicing
    assert mcp_mod._diversify_items_by_source_id(["a", "b", "c", "d"], 2) == ["a", "b"]

    # End-to-end compaction via _compact_mcp_payload preserves all 3 sources
    compacted_raw = mcp_mod._compact_mcp_payload({"nodes": nodes}, max_items_per_list=3)
    compacted = json.loads(compacted_raw) if isinstance(compacted_raw, str) else compacted_raw
    assert isinstance(compacted, dict)
    assert len(compacted["nodes"]) == 3
    assert {it["source_id"] for it in compacted["nodes"]} == {
        "backend-api",
        "frontend-web",
        "mobile-ios",
    }


@pytest.mark.parametrize(
    "module_name",
    [
        "doc_build_panel.js",
        "qc_compare.js",
        "translator_studio.js",
        "pm_release_hub.js",
        "ba_rtm.js",
    ],
)
def test_upg5_frontend_js_syntax_zero_inline_handlers_zero_cdn_zero_keyframes(
    module_name: str,
) -> None:
    js_path = STATIC_MODULES_ROOT / module_name
    assert js_path.is_file(), f"Missing frontend module: {js_path}"

    node_bin = shutil.which("node")
    assert node_bin, "node binary is required for JS syntax verification"
    proc = subprocess.run(
        [node_bin, "--check", str(js_path)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"node --check failed for {module_name}: {proc.stderr}"

    src = js_path.read_text(encoding="utf-8")
    assert not _INLINE_EVENT_ATTR_RE.search(src), f"Inline on*= handler found in {module_name}"
    assert not _CDN_RE.search(src), f"External CDN URL found in {module_name}"
    assert not _KEYFRAMES_RE.search(src), f"Forbidden @keyframes found in {module_name}"


# =====================================================================
# SEC-5U-01 & SEC-5U-02 — M9 Document ACL Regression Tests in QC Compare
# =====================================================================


def test_sec_5u_01_compare_use_project_requirements_filters_denied_docs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proj = "proj_sec_5u_01"
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        rotate_admin_token(client, "pb_tok_admin")
        qc_acc = seed_account(
            "qc_sec5u1",
            password=_USER_PW,
            role_preset="qc",
            allowed_projects=[proj],
        )
        qc_hdr = _auth(qc_acc["token"])

        # Seed two DMS documents: one allowed and one explicitly M9-denied for qc_sec5u1
        _seed_dms_doc(
            proj,
            "allowed_req_spec",
            "# Public Feature Spec\n\nREQ-ALLOW-01 User login via OAuth2\n",
            doc_role="srs",
        )
        _seed_dms_doc(
            proj,
            "denied_req_spec",
            "# Classified Security Spec\n\nREQ-DENY-02 TOP_SECRET_HSM_KEY_ROTATION\n",
            doc_role="security_policy",
        )

        # Create 2 BA requirements linked to each document
        with tenant_context(proj, "main"):
            ba_rtm.create_requirement(
                proj,
                branch="main",
                req_code="REQ-ALLOW-01",
                title="OAuth2 SSO login verification",
                description="Verify standard OAuth2 login flow",
                doc_key="allowed_req_spec",
                priority="P1",
            )
            ba_rtm.create_requirement(
                proj,
                branch="main",
                req_code="REQ-DENY-02",
                title="TOP_SECRET_HSM_KEY_ROTATION",
                description="Classified hardware security module master key ceremony",
                doc_key="denied_req_spec",
                priority="P1",
            )

        # Explicitly deny qc_sec5u1 on denied_req_spec via M9 ACL
        doc_scope_engine.grant_document_access(
            proj,
            subject_type="username",
            subject_value="qc_sec5u1",
            target_type="doc_key",
            target_value="denied_req_spec",
            effect="deny",
            granted_by_username="admin",
        )

        inline_sources = [
            {
                "author_member": "alice",
                "display_name": "Alice",
                "testcases": [
                    {
                        "title": "Verify REQ-ALLOW-01 OAuth2 SSO login",
                        "steps": ["Click SSO", "Authenticate"],
                        "expected_result": "User logged in",
                    },
                ],
            },
            {
                "author_member": "bob",
                "display_name": "Bob",
                "testcases": [
                    {
                        "title": "Verify REQ-ALLOW-01 OAuth2 login failure handling",
                        "steps": ["Reject consent"],
                        "expected_result": "Error shown",
                    },
                ],
            },
        ]

        # Run POST /qa/compare with use_project_requirements=True as restricted user
        r_cmp = client.post(
            "/qa/compare",
            json={
                "project_id": proj,
                "title": "SEC-5U-01 ACL Filter Check",
                "inline_sources": inline_sources,
                "use_project_requirements": True,
            },
            headers=qc_hdr,
        )
        assert r_cmp.status_code == 201, r_cmp.text
        comp = r_cmp.json()
        spec_cov = comp["summary_metrics"]["spec_coverage"]

        # ONLY the allowed doc's requirement appears; denied doc's requirement is completely absent
        assert spec_cov["total_requirements"] == 1
        assert spec_cov["covered_count"] == 1
        assert spec_cov["uncovered_count"] == 0
        req_codes = [r["req_code"] for r in spec_cov["requirements"]]
        assert req_codes == ["REQ-ALLOW-01"]
        assert spec_cov["uncovered_requirements"] == []
        serialized = json.dumps(comp)
        assert "REQ-DENY-02" not in serialized
        assert "TOP_SECRET_HSM_KEY_ROTATION" not in serialized

        # Also verify explicit reference_requirement_ids cannot bypass M9 ACL on denied doc
        r_by_id = client.post(
            "/qa/compare",
            json={
                "project_id": proj,
                "title": "SEC-5U-01 Explicit IDs ACL Check",
                "inline_sources": inline_sources,
                "reference_requirement_ids": ["REQ-ALLOW-01", "REQ-DENY-02"],
            },
            headers=qc_hdr,
        )
        assert r_by_id.status_code == 201, r_by_id.text
        comp_id = r_by_id.json()
        id_cov = comp_id["summary_metrics"]["spec_coverage"]
        assert [r["req_code"] for r in id_cov["requirements"]] == ["REQ-ALLOW-01"]
        assert "REQ-DENY-02" not in json.dumps(comp_id)


def test_sec_5u_02_compare_reference_doc_fallback_source_rechecks_acl(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proj = "proj_sec_5u_02"
    doc_key = "fallback_src_b_spec"
    inline_sources = [
        {
            "author_member": "alice",
            "display_name": "Alice",
            "testcases": [
                {"title": "Check login flow", "steps": ["Open app"], "expected_result": "OK"},
            ],
        },
        {
            "author_member": "bob",
            "display_name": "Bob",
            "testcases": [
                {"title": "Check logout flow", "steps": ["Click logout"], "expected_result": "OK"},
            ],
        },
    ]

    # Single-DB mode lets fallback list_document_versions(source_id=None) discover a doc stored in source_id="src_b"
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        monkeypatch.setattr(env, "multi_db_enabled", False)
        rotate_admin_token(client, "pb_tok_admin")
        qc_acc = seed_account(
            "qc_sec5u2",
            password=_USER_PW,
            role_preset="qc",
            allowed_projects=[proj],
        )
        qc_hdr = _auth(qc_acc["token"])

        # Register source_id="src_b" branch in master catalog and ingest doc into src_b
        tenant_manager.ensure_source_branch_schema(proj, "src_b", "main")
        _seed_dms_doc(
            proj,
            doc_key,
            "# Secret Src-B Spec\n\n- REQ-SRCB-01 Restricted settlement flow\n",
            source_id="src_b",
            doc_role="security_policy",
        )

        # Deny user specifically on source_id="src_b" so initial check on source_id="src_a" passes
        # and ONLY the SEC-5U-02 fallback source re-check blocks access!
        doc_scope_engine.grant_document_access(
            proj,
            subject_type="username",
            subject_value="qc_sec5u2",
            target_type="source_id",
            target_value="src_b",
            effect="deny",
            granted_by_username="admin",
        )

        acl_checks: List[Tuple[str, Optional[str]]] = []
        orig_enforce = sources_routes._enforce_doc_access

        def _spy_enforce(project_id: str, dk: str, *args: Any, **kwargs: Any):
            acl_checks.append((dk, kwargs.get("source_id")))
            return orig_enforce(project_id, dk, *args, **kwargs)

        read_spy_calls: List[Tuple[str, Optional[str]]] = []
        orig_get_content = doc_versioning.get_document_content

        def _spy_get_content(*args: Any, **kwargs: Any):
            read_spy_calls.append((str(kwargs.get("doc_key") or ""), kwargs.get("source_id")))
            return orig_get_content(*args, **kwargs)

        monkeypatch.setattr(sources_routes, "_enforce_doc_access", _spy_enforce)
        monkeypatch.setattr(doc_versioning, "get_document_content", _spy_get_content)

        # Request with source_id="src_a" & reference_doc_key=doc_key -> fallback finds src_b -> re-checks ACL -> 403!
        r_cmp = client.post(
            "/qa/compare",
            json={
                "project_id": proj,
                "source_id": "src_a",
                "title": "SEC-5U-02 Fallback ACL Check",
                "inline_sources": inline_sources,
                "reference_doc_key": doc_key,
            },
            headers=qc_hdr,
        )
        assert r_cmp.status_code == 403, r_cmp.text
        assert (doc_key, "src_a") in acl_checks, f"Expected initial src_a ACL check, got {acl_checks}"
        assert (doc_key, "src_b") in acl_checks, f"Expected fallback src_b ACL re-check, got {acl_checks}"
        assert read_spy_calls == [], (
            f"get_document_content() MUST NOT be called before fallback ACL re-check, got {read_spy_calls}"
        )


# =====================================================================
# SEC-5U-03 — Translate Glossary Auto-Extract Hardening
# =====================================================================


def test_sec_5u_03_auto_extract_rate_limited_offline_and_doc_keys_capped(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proj = "proj_sec_5u_03"
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        rotate_admin_token(client, "pb_tok_admin")
        pm_acc = seed_account(
            "pm_sec5u3",
            password=_USER_PW,
            role_preset="pm",
            allowed_projects=[proj],
        )
        pm_hdr = _auth(pm_acc["token"])

        _seed_dms_doc(
            proj,
            "offline_glossary_doc",
            "# 基本設計\n\n画面遷移図 結合テスト SCR-100 OAuth2 基本設計 画面遷移図.\n",
            doc_role="system_design",
        )

        # 1. Passing 51 doc_keys (> max_length=50) MUST be rejected with 400/422
        translate_routes.translate_rate_limiter.reset()
        r_cap = client.post(
            "/translate/glossary/auto-extract",
            json={
                "project_id": proj,
                "doc_keys": [f"doc_{i:02d}" for i in range(51)],
                "use_llm": False,
            },
            headers=pm_hdr,
        )
        assert r_cap.status_code in (400, 422), (
            f"Expected 400 or 422 for 51 doc_keys, got {r_cap.status_code}: {r_cap.text}"
        )

        # 2. Offline auto-extract (use_llm=False) MUST STILL enforce rate limit (429 + Retry-After)
        monkeypatch.setenv("PB_TRANSLATE_TEXT_RATE_LIMIT", "1")
        monkeypatch.setenv("PB_TRANSLATE_RATE_WINDOW_SECONDS", "60")
        translate_routes.translate_rate_limiter.reset()

        r_ok = client.post(
            "/translate/glossary/auto-extract",
            json={
                "project_id": proj,
                "doc_keys": ["offline_glossary_doc"],
                "use_llm": False,
            },
            headers=pm_hdr,
        )
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json()["provider_used"] == "local_offline_extractor"

        r_rl = client.post(
            "/translate/glossary/auto-extract",
            json={
                "project_id": proj,
                "doc_keys": ["offline_glossary_doc"],
                "use_llm": False,
            },
            headers=pm_hdr,
        )
        assert r_rl.status_code == 429, f"Expected 429 on offline auto-extract rate limit, got {r_rl.status_code}: {r_rl.text}"
        retry_after = r_rl.headers.get("retry-after")
        assert retry_after and int(retry_after) >= 1, f"Missing/invalid Retry-After header: {retry_after!r}"


# =====================================================================
# QC Compare — Inverted Index Speedup, Background Jobs, Cancel & Set Editing
# =====================================================================


def test_qc_compare_inverted_index_speed_and_order_invariance() -> None:
    # 1. Benchmark 4 members x 250 realistic varied test cases = 1,000 raw test cases (< 3.0s, zero LLM calls)
    actions = (
        "authorize", "reconcile", "provision", "archive", "encrypt",
        "throttle", "rollback", "dispatch", "paginate", "serialize",
        "replicate", "quarantine", "decommission", "federate", "snapshot",
    )
    entities = (
        "invoice", "ledger", "shipment", "certificate", "webhook",
        "payroll", "manifest", "inventory", "subscription", "voucher",
        "telemetry", "settlement", "quota", "contract", "escalation",
    )
    outcomes = (
        "persisted", "acknowledged", "exported", "confirmed", "indexed",
        "completed", "validated", "synced", "accepted", "published",
    )
    channels = (
        "rest", "grpc", "cli", "batch", "portal",
        "mobile", "worker", "scheduler", "gateway", "relay",
    )
    distinct_pairs = [(a, e) for a in actions for e in entities]  # 225 distinct (action, entity) pairs
    unique_adjs = (
        "amber", "cobalt", "crimson", "emerald", "granite",
        "ivory", "jasper", "nickel", "obsidian", "quartz",
    )
    unique_nouns = (
        "beacon", "cipher", "conduit", "drifter", "falcon",
        "glacier", "harbor", "keel", "lantern", "monolith",
    )
    unique_verbs = ("calibrate", "defragment", "hydrating", "mutating", "pruning")
    unique_combos = [
        (a, n, v) for a in unique_adjs for n in unique_nouns for v in unique_verbs
    ]  # 500 distinct combos

    sources_1k: List[Dict[str, Any]] = []
    for m_idx in range(4):
        member = f"member_{m_idx}"
        cases: List[Dict[str, Any]] = []
        # 150 distinct shared cases across all 4 members
        for k in range(150):
            act, ent = distinct_pairs[k]
            out = outcomes[k % len(outcomes)]
            ch = channels[k % len(channels)]
            cases.append(
                {
                    "case_id": f"#{k + 1}",
                    "title": f"{act} {ent} {ch} sc{k:03d}",
                    "steps": [f"{ch} {act} {ent} req{k:03d}"],
                    "expected_result": f"{ent} {out} ok{k:03d}",
                    "priority": "P1" if k % 3 == 0 else "P2",
                }
            )
        # 50 partially overlapping cases across pairs of members (pairs 150..199)
        for k in range(50):
            act, ent = distinct_pairs[150 + k]
            cohort = f"cohort{m_idx // 2}k{k:03d}"
            out = outcomes[(k + 3) % len(outcomes)]
            cases.append(
                {
                    "case_id": f"#{150 + k + 1}",
                    "title": f"{cohort} {act} {ent}",
                    "steps": [f"{cohort} {act} {ent}"],
                    "expected_result": f"{cohort} {ent} {out}",
                    "priority": "P2",
                }
            )
        # 50 truly unique cases per member (disjoint slices of 500 combos + member-specific IDs)
        for k in range(50):
            adj, noun, verb = unique_combos[m_idx * 50 + k]
            tag = f"uniq{m_idx}x{k:03d}"
            cases.append(
                {
                    "case_id": f"M{m_idx}-U{k + 1:03d}",
                    "title": f"{tag} {verb} {adj} {noun}",
                    "steps": [f"{tag} {verb} {noun}"],
                    "expected_result": f"{tag} {adj} {noun}",
                    "priority": "P3",
                }
            )
        sources_1k.append(
            {
                "set_id": f"set_{member}",
                "label": f"{member}.xlsx",
                "author_member": member,
                "source_type": "upload",
                "testcases": cases,
            }
        )

    t0 = time.perf_counter()
    res_1k = qc_compare.compare_testcase_sources(sources_1k)
    elapsed = time.perf_counter() - t0

    metrics = res_1k["summary_metrics"]
    assert elapsed < 3.0, f"1,000-testcase comparison took {elapsed:.3f}s (expected < 3.0s)"
    assert metrics["total_raw"] == 1000
    assert metrics["uses_llm"] is False
    assert metrics["llm_calls_used"] == 0
    assert metrics["consensus_count"] == 150
    assert metrics["unique_count"] == 200

    # 2. Order-invariance check with inverted index active (n = 75 > 40): [A, B, C] == [C, A, B]
    src_a = {
        "set_id": "s_a",
        "label": "Alice Sheet",
        "author_member": "alice",
        "source_type": "upload",
        "testcases": [
            {
                "case_id": f"A-{i:03d}",
                "title": f"Order invariant scenario_shared_{i:03d} verification" if i < 15 else f"Alice exclusive case_{i:03d}",
                "steps": [f"Step shared_{i:03d}" if i < 15 else f"Alice step_{i:03d}"],
                "expected_result": f"Expected shared_{i:03d}" if i < 15 else f"Alice expected_{i:03d}",
                "priority": "P1",
            }
            for i in range(25)
        ],
    }
    src_b = {
        "set_id": "s_b",
        "label": "Bob Sheet",
        "author_member": "bob",
        "source_type": "upload",
        "testcases": [
            {
                "case_id": f"B-{i:03d}",
                "title": f"Order invariant scenario_shared_{i:03d} verification" if i < 15 else f"Bob exclusive case_{i:03d}",
                "steps": [f"Step shared_{i:03d}" if i < 15 else f"Bob step_{i:03d}"],
                "expected_result": f"Expected shared_{i:03d}" if i < 15 else f"Bob expected_{i:03d}",
                "priority": "P1" if i % 2 == 0 else "P2",
            }
            for i in range(25)
        ],
    }
    src_c = {
        "set_id": "s_c",
        "label": "Carol Sheet",
        "author_member": "carol",
        "source_type": "upload",
        "testcases": [
            {
                "case_id": f"C-{i:03d}",
                "title": f"Order invariant scenario_shared_{i:03d} verification" if i < 15 else f"Carol exclusive case_{i:03d}",
                "steps": [f"Step shared_{i:03d}" if i < 15 else f"Carol step_{i:03d}"],
                "expected_result": f"Expected shared_{i:03d}" if i < 15 else f"Carol expected_{i:03d}",
                "priority": "P2",
            }
            for i in range(25)
        ],
    }

    res_abc = qc_compare.compare_testcase_sources([src_a, src_b, src_c])
    res_cab = qc_compare.compare_testcase_sources([src_c, src_a, src_b])
    assert res_abc == res_cab, "Comparison output must be strictly order-invariant across [A, B, C] vs [C, A, B]"


def test_qc_compare_background_job_lifecycle_and_cancel(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proj = "proj_qc_bg"
    foreign_proj = "proj_qc_bg_other"
    inline_sources = [
        {
            "author_member": "alice",
            "display_name": "Alice",
            "testcases": [
                {
                    "title": f"Verify payment scenario_{i:02d}",
                    "steps": [f"Execute step_{i:02d}"],
                    "expected_result": f"Result_{i:02d} OK",
                }
                for i in range(15)
            ],
        },
        {
            "author_member": "bob",
            "display_name": "Bob",
            "testcases": [
                {
                    "title": f"Verify payment scenario_{i:02d}",
                    "steps": [f"Execute step_{i:02d}"],
                    "expected_result": f"Result_{i:02d} OK",
                }
                for i in range(15)
            ],
        },
    ]

    # 1. Engine-level pre-set cancel_event immediately raises QcCompareCancelledError
    pre_cancelled = threading.Event()
    pre_cancelled.set()
    with pytest.raises(qc_compare.QcCompareCancelledError):
        qc_compare.compare_testcase_sources(inline_sources, cancel_event=pre_cancelled)

    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        rotate_admin_token(client, "pb_tok_admin")
        qc_acc = seed_account(
            "qc_bg_user",
            password=_USER_PW,
            role_preset="qc",
            allowed_projects=[proj, foreign_proj],
        )
        qc_hdr = _auth(qc_acc["token"])

        # 2. POST /qa/compare?background=true -> 202 with job_id, uses_llm == False
        r_start = client.post(
            "/qa/compare?background=true",
            json={
                "project_id": proj,
                "title": "BG Lifecycle Comparison",
                "inline_sources": inline_sources,
            },
            headers=qc_hdr,
        )
        assert r_start.status_code == 202, r_start.text
        start_body = r_start.json()
        job_id = start_body["job_id"]
        assert job_id.startswith("qccj_")
        assert start_body["uses_llm"] is False

        # Poll GET /qa/compare/jobs/{job_id}?project_id=... until terminal state
        detail: Dict[str, Any] = {}
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            r_poll = client.get(
                f"/qa/compare/jobs/{job_id}?project_id={proj}",
                headers=qc_hdr,
            )
            assert r_poll.status_code == 200, r_poll.text
            detail = r_poll.json()
            if detail["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.03)

        assert detail["status"] == "completed", f"Unexpected job state: {detail}"
        assert detail["progress"] == 100
        assert detail["uses_llm"] is False
        assert detail["comparison_id"]
        assert isinstance(detail.get("comparison"), dict)
        assert detail["comparison"]["id"] == detail["comparison_id"]
        assert detail["comparison"]["summary_metrics"]["uses_llm"] is False

        # GET /qa/compare/jobs?project_id=... lists it cleanly WITHOUT heavy comparison payload
        r_list = client.get(f"/qa/compare/jobs?project_id={proj}", headers=qc_hdr)
        assert r_list.status_code == 200, r_list.text
        listed = r_list.json()["jobs"]
        match = next((j for j in listed if j["job_id"] == job_id), None)
        assert match is not None, f"Job {job_id} missing from jobs list: {listed}"
        assert "comparison" not in match, "Jobs list MUST omit heavy comparison body"
        assert match["comparison_id"] == detail["comparison_id"]

        # Foreign project GET /qa/compare/jobs/{job_id} -> 404
        r_foreign = client.get(
            f"/qa/compare/jobs/{job_id}?project_id={foreign_proj}",
            headers=qc_hdr,
        )
        assert r_foreign.status_code == 404, r_foreign.text

        # 3. Cancel via POST /qa/compare/jobs/{job_id}/cancel with deterministic progress hook
        before_comp_ids = {c["id"] for c in qc_compare.list_comparisons(proj)}
        started_ev = threading.Event()
        orig_compare = qc_compare.compare_testcase_sources

        def _pausing_compare(*args: Any, **kwargs: Any):
            orig_cb = kwargs.get("progress_callback")
            ev: Optional[threading.Event] = kwargs.get("cancel_event")

            def _wrapped_cb(pct: int, phase: str, msg: str) -> None:
                if callable(orig_cb):
                    orig_cb(pct, phase, msg)
                if pct >= 10 and not started_ev.is_set():
                    started_ev.set()
                    if ev is not None:
                        ev.wait(timeout=5.0)

            kwargs["progress_callback"] = _wrapped_cb
            return orig_compare(*args, **kwargs)

        monkeypatch.setattr(qc_compare, "compare_testcase_sources", _pausing_compare)

        r_cancel_start = client.post(
            "/qa/compare?background=true",
            json={
                "project_id": proj,
                "title": "BG Cancel Comparison",
                "inline_sources": inline_sources,
            },
            headers=qc_hdr,
        )
        assert r_cancel_start.status_code == 202, r_cancel_start.text
        cancel_job_id = r_cancel_start.json()["job_id"]

        # Wait deterministically until background worker enters progress callback
        assert started_ev.wait(timeout=5.0), "Background worker did not reach progress hook in time"

        r_cancel = client.post(
            f"/qa/compare/jobs/{cancel_job_id}/cancel?project_id={proj}",
            headers=qc_hdr,
        )
        assert r_cancel.status_code == 200, r_cancel.text
        assert r_cancel.json()["status"] in ("cancelling", "cancelled")

        cancel_detail: Dict[str, Any] = {}
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            r_poll_c = client.get(
                f"/qa/compare/jobs/{cancel_job_id}?project_id={proj}",
                headers=qc_hdr,
            )
            assert r_poll_c.status_code == 200, r_poll_c.text
            cancel_detail = r_poll_c.json()
            if cancel_detail["status"] in ("cancelled", "completed", "failed"):
                break
            time.sleep(0.03)

        assert cancel_detail["status"] == "cancelled", f"Expected cancelled, got {cancel_detail}"
        assert cancel_detail["comparison_id"] is None
        assert "comparison" not in cancel_detail
        after_comp_ids = {c["id"] for c in qc_compare.list_comparisons(proj)}
        assert after_comp_ids == before_comp_ids, (
            "Cancelled background job MUST NOT save a partial comparison"
        )


def test_qc_testcase_set_patch_add_remove_and_max_boundary(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proj = "proj_qc_set_patch"
    with make_ges_client(monkeypatch, tmp_path) as (client, _):
        rotate_admin_token(client, "pb_tok_admin")
        qc_acc = seed_account(
            "qc_patch_user",
            password=_USER_PW,
            role_preset="qc",
            allowed_projects=[proj],
        )
        qc_hdr = _auth(qc_acc["token"])

        # Create initial testcase set with 2 test cases
        r_create = client.post(
            "/qa/testcase-sets",
            json={
                "project_id": proj,
                "title": "Sprint 14 Checkout Set",
                "author_member": "alice",
                "testcases": [
                    {"case_id": "TC-01", "title": "Initial case 1", "steps": ["S1"], "expected_result": "E1"},
                    {"case_id": "TC-02", "title": "Initial case 2", "steps": ["S2"], "expected_result": "E2"},
                ],
            },
            headers=qc_hdr,
        )
        assert r_create.status_code == 201, r_create.text
        created = r_create.json()
        set_id = created["id"]
        assert created["testcase_count"] == 2

        # 1. PATCH adds 2 test cases -> testcase_count increases by 2 (2 -> 4)
        r_add = client.patch(
            f"/qa/testcase-sets/{set_id}",
            json={
                "project_id": proj,
                "add_testcases": [
                    {"case_id": "TC-03", "title": "Added case 3", "steps": ["S3"], "expected_result": "E3"},
                    {"case_id": "TC-04", "title": "Added case 4", "steps": ["S4"], "expected_result": "E4"},
                ],
            },
            headers=qc_hdr,
        )
        assert r_add.status_code == 200, r_add.text
        assert r_add.json()["testcase_count"] == 4

        # 2. PATCH removes 1 by remove_indices: [0] -> count decreases by 1 (4 -> 3)
        r_rem = client.patch(
            f"/qa/testcase-sets/{set_id}",
            json={
                "project_id": proj,
                "remove_indices": [0],
            },
            headers=qc_hdr,
        )
        assert r_rem.status_code == 200, r_rem.text
        rem_body = r_rem.json()
        assert rem_body["testcase_count"] == 3
        remaining_ids = [tc["case_id"] for tc in rem_body["testcases"]]
        assert remaining_ids == ["TC-02", "TC-03", "TC-04"]

        # 3. Exceeding MAX_SET_TESTCASES (2,001 total) rejected with HTTP 400
        overflow_count = qc_compare.MAX_SET_TESTCASES - 3 + 1  # 3 existing + 1998 = 2,001
        assert 3 + overflow_count == qc_compare.MAX_SET_TESTCASES + 1
        r_overflow = client.patch(
            f"/qa/testcase-sets/{set_id}",
            json={
                "project_id": proj,
                "add_testcases": [
                    {"title": f"Bulk overflow case {i}"} for i in range(overflow_count)
                ],
            },
            headers=qc_hdr,
        )
        assert r_overflow.status_code == 400, (
            f"Expected 400 when exceeding MAX_SET_TESTCASES (2,001), got {r_overflow.status_code}: {r_overflow.text}"
        )
        assert r_overflow.json().get("error") == "too_many_testcases"

        # Also verify replace_testcases with 2,001 items rejected with 400
        r_replace_overflow = client.patch(
            f"/qa/testcase-sets/{set_id}",
            json={
                "project_id": proj,
                "replace_testcases": [
                    {"title": f"Replace overflow case {i}"}
                    for i in range(qc_compare.MAX_SET_TESTCASES + 1)
                ],
            },
            headers=qc_hdr,
        )
        assert r_replace_overflow.status_code == 400, r_replace_overflow.text
        assert r_replace_overflow.json().get("error") == "too_many_testcases"

        # 4. RBAC: client, auditor, and kb_reader rejected with 403
        for preset in ("client", "auditor"):
            acc = seed_account(
                f"{preset}_patch_u",
                password=_USER_PW,
                role_preset=preset,
                allowed_projects=[proj],
            )
            r_forb = client.patch(
                f"/qa/testcase-sets/{set_id}",
                json={"project_id": proj, "title": "Unauthorized Rename"},
                headers=_auth(acc["token"]),
            )
            assert r_forb.status_code == 403, (
                f"Role {preset} should get 403 on PATCH /qa/testcase-sets, got {r_forb.status_code}: {r_forb.text}"
            )

        kb_acc = seed_account(
            "kb_reader_patch_u",
            password=_USER_PW,
            role_preset="developer",
            allowed_projects=[proj],
        )
        upsert_project_membership(kb_acc["username"], proj, "kb_reader", granted_by="admin")
        kb_tok = login_session(client, kb_acc["username"], kb_acc["password"])
        r_kb_forb = client.patch(
            f"/qa/testcase-sets/{set_id}",
            json={"project_id": proj, "title": "Unauthorized KB Reader Rename"},
            headers=_auth(kb_tok),
        )
        assert r_kb_forb.status_code == 403, (
            f"kb_reader should get 403 on PATCH /qa/testcase-sets, got {r_kb_forb.status_code}: {r_kb_forb.text}"
        )
