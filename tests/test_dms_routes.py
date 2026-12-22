"""Comprehensive End-to-End FastAPI Route Test Suite for TASK-V31-07:
DMS v2 Routes (sources.py), Document Governance Routes (docs_governance.py),
and Pre-Drop Atomic Branch Promotion + Rollback (graphify.py — AC-DMS-01..08).
"""

from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path
from typing import Any, Dict

import docx
import pytest
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.graphify_engine import doc_governance as doc_gov_mod
from projectbrain.graphify_engine.v31_contracts import register_audit_hook
from projectbrain.memory.hsg import invalidate_query_cache
from projectbrain.server import api as server_api
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes
from projectbrain.server.routes import graphify as graphify_routes


@pytest.fixture(autouse=True)
def isolated_dms_routes_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate SQLite DBs, graph DB, blob jail dir, and auth state per test."""
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_emb_kind = env.emb_kind
    orig_min_score = env.min_score
    orig_root_branch = env.root_branch
    orig_require_rest = getattr(env, "require_rest_auth", False)
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres

    temp_db = tmp_path / "dms_routes_test.db"
    temp_graph_db = tmp_path / "dms_routes_graph.db"
    temp_blobs = tmp_path / "doc_blobs"
    temp_blobs.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("PB_DB_PATH", str(temp_db))
    monkeypatch.setenv("OM_DB_PATH", str(temp_db))
    monkeypatch.setenv("PB_GRAPH_DB_PATH", str(temp_graph_db))
    monkeypatch.setenv("OM_GRAPH_DB_PATH", str(temp_graph_db))
    monkeypatch.setenv("PB_DOC_BLOBS_DIR", str(temp_blobs))
    monkeypatch.setenv("PB_STORE_RAW_DOC_BLOBS", "true")
    monkeypatch.delenv("PB_MAX_PROJECT_BLOB_MB", raising=False)
    monkeypatch.delenv("PB_REQUIRE_REST_AUTH", raising=False)
    monkeypatch.delenv("PB_REQUIRE_DOC_APPROVAL", raising=False)
    monkeypatch.delenv("PB_READ_ONLY", raising=False)
    monkeypatch.delenv("OM_READ_ONLY", raising=False)
    monkeypatch.delenv("PB_MODE", raising=False)
    monkeypatch.delenv("PB_ROOT_BRANCH", raising=False)

    monkeypatch.setattr(env, "database_url", f"sqlite:///{temp_db}")
    monkeypatch.setattr(env, "db_path", str(temp_db))
    monkeypatch.setattr(env, "emb_kind", "synthetic")
    monkeypatch.setattr(env, "min_score", 0.0)
    monkeypatch.setattr(env, "root_branch", "main")
    monkeypatch.setattr(env, "require_rest_auth", False)

    db.conn = None
    db.is_postgres = False
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    db.connect()
    auth_routes.init_auth_system()
    server_api._client_write_rate_limiter.reset()
    register_audit_hook(doc_gov_mod.audit_hook)
    invalidate_query_cache()

    try:
        yield {
            "db_path": temp_db,
            "graph_db_path": temp_graph_db,
            "blobs_dir": temp_blobs,
        }
    finally:
        temp_conn = db.conn
        if temp_conn is not None and temp_conn is not orig_conn:
            try:
                temp_conn.close()
            except Exception:
                pass
        env.database_url = orig_db_url
        env.db_path = orig_db_path
        env.emb_kind = orig_emb_kind
        env.min_score = orig_min_score
        env.root_branch = orig_root_branch
        env.require_rest_auth = orig_require_rest
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        auth_routes._ensured_conn = None
        auth_routes._ensured_db_url = None
        invalidate_query_cache()


def _seed_account(
    client: TestClient,
    username: str,
    token: str,
    role: str,
    *,
    persona: str | None = None,
    allowed_projects: str = "*",
    admin_token: str = "pb_tok_admin",
) -> None:
    hdr = {"Authorization": f"Bearer {admin_token}"}
    res = client.post(
        "/auth/accounts",
        json={
            "username": username,
            "token": token,
            "role": role,
            "allowed_projects": allowed_projects,
            "allowed_tools": "*",
            "password": "StrongPassword123!",
        },
        headers=hdr,
    )
    assert res.status_code == 200, res.text
    if persona is not None:
        r_p = client.put(
            f"/auth/personas/{username}",
            json={"primary_persona": persona, "allowed_personas": [persona]},
            headers=hdr,
        )
        assert r_p.status_code == 200, r_p.text


def _rotate_admin(client: TestClient) -> str:
    res = client.post(
        "/auth/accounts/admin/rotate-token",
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert res.status_code == 200, res.text
    return res.json()["token"]


# =====================================================================
# 1. Composite tenant spec, validation, 409/413, verified author
# =====================================================================


def test_upload_and_push_processed_preserve_composite_source_id_and_guards(
    monkeypatch: pytest.MonkeyPatch,
):
    app = create_app()
    client = TestClient(app)

    _seed_account(client, "dev_alice", "pb_tok_dev_alice", "collaborator", persona="developer")
    alice_hdr = {"Authorization": "Bearer pb_tok_dev_alice"}

    # Composite proj@source:branch on /upload preserves source_id AND verified created_by_username
    md_v1 = "# Auth Service\nJWT token validation.\n\n# Rate Limits\n100 req/min.\n"
    r1 = client.post(
        "/sources/upload",
        data={
            "project_id": "acme@backend-api:feat/auth",
            "author": "spoofed_other_user",
            "doc_key": "auth_spec",
            "doc_version": "v1",
            "change_summary": "Initial auth spec",
            "folder_path": "/specs/auth",
            "language": "en",
        },
        files={"file": ("auth_spec.md", io.BytesIO(md_v1.encode("utf-8")), "text/markdown")},
        headers=alice_hdr,
    )
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["project_id"] == "acme"
    assert b1["source_id"] == "backend-api"
    assert b1["branch"] == "feat/auth"
    assert b1["doc_key"] == "auth_spec"
    assert b1["doc_version"] == "v1"
    # Governance creator MUST be authenticated user, never spoofed `author`!
    assert b1["created_by_username"] == "dev_alice"

    # Duplicate explicit doc_version -> HTTP 409
    r_dup = client.post(
        "/sources/upload",
        data={
            "project_id": "acme@backend-api:feat/auth",
            "doc_key": "auth_spec",
            "doc_version": "v1",
        },
        files={"file": ("auth_spec.md", io.BytesIO(md_v1.encode("utf-8")), "text/markdown")},
        headers=alice_hdr,
    )
    assert r_dup.status_code == 409, r_dup.text

    # Optimistic lock mismatch on expected_parent_version -> HTTP 409
    r_lock = client.post(
        "/sources/upload",
        data={
            "project_id": "acme@backend-api:feat/auth",
            "doc_key": "auth_spec",
            "expected_parent_version": "v99",
        },
        files={"file": ("auth_spec.md", io.BytesIO((md_v1 + "\n# New\nAdded.").encode("utf-8")), "text/markdown")},
        headers=alice_hdr,
    )
    assert r_lock.status_code == 409, r_lock.text

    # Invalid doc_key -> HTTP 400
    r_bad_key = client.post(
        "/sources/upload",
        data={"project_id": "acme", "doc_key": "../BadKey!"},
        files={"file": ("doc.md", io.BytesIO(b"# Hi\nBody"), "text/markdown")},
        headers=alice_hdr,
    )
    assert r_bad_key.status_code == 400

    # Invalid PDF magic bytes -> HTTP 400
    r_bad_magic = client.post(
        "/sources/upload",
        data={"project_id": "acme"},
        files={"file": ("fake.pdf", io.BytesIO(b"NOT_A_REAL_PDF_HEADER"), "application/pdf")},
        headers=alice_hdr,
    )
    assert r_bad_magic.status_code == 400

    # Composite proj@source:branch on /push-processed preserves source_id
    r_push = client.post(
        "/sources/push-processed",
        json={
            "project_id": "acme@web-ui:main",
            "doc_key": "ui_guide",
            "document": {
                "filename": "ui_guide.md",
                "author": "spoofed_push_author",
                "markdown_content": "# UI Guide\nDesign tokens and spacing.\n",
            },
        },
        headers=alice_hdr,
    )
    assert r_push.status_code == 200, r_push.text
    pb = r_push.json()
    assert pb["project_id"] == "acme"
    assert pb["source_id"] == "web-ui"
    assert pb["branch"] == "main"
    assert pb["created_by_username"] == "dev_alice"

    # Blob storage quota exceeded -> HTTP 413
    monkeypatch.setenv("PB_MAX_PROJECT_BLOB_MB", "0.00001")
    r_quota = client.post(
        "/sources/upload",
        data={"project_id": "quota_proj", "doc_key": "big_doc"},
        files={"file": ("big_doc.md", io.BytesIO(("# Big\n" + "A" * 5000).encode("utf-8")), "text/markdown")},
        headers=alice_hdr,
    )
    assert r_quota.status_code == 413, r_quota.text


# =====================================================================
# 2. Content Pagination & Safe Download Security Headers (AC-DMS-01)
# =====================================================================


def test_content_pagination_and_download_security_headers():
    app = create_app()
    client = TestClient(app)

    md_doc = (
        "# Intro\nOverview section.\n\n"
        "# Architecture\nService boundaries.\n\n"
        "# Security\nZero-trust controls.\n"
    )
    r_up = client.post(
        "/sources/upload",
        data={
            "project_id": "proj_dl",
            "branch": "main",
            "doc_key": "sys_design",
            "change_summary": "Initial architecture draft",
        },
        files={"file": ("sys_design.md", io.BytesIO(md_doc.encode("utf-8")), "text/markdown")},
    )
    assert r_up.status_code == 200, r_up.text

    # Paginated content read: page 1 (2 units) & page 2 (1 unit)
    r_p1 = client.get(
        "/sources/documents/sys_design/versions/v1/content",
        params={"project_id": "proj_dl", "unit_offset": 0, "unit_limit": 2},
    )
    assert r_p1.status_code == 200, r_p1.text
    p1 = r_p1.json()
    assert p1["total_units"] == 3
    assert len(p1["units"]) == 2
    assert p1["has_more"] is True
    assert "Overview section" in p1["markdown_content"]

    r_p2 = client.get(
        "/sources/documents/sys_design/versions/v1/content",
        params={"project_id": "proj_dl", "unit_offset": 2, "unit_limit": 2},
    )
    assert r_p2.status_code == 200, r_p2.text
    p2 = r_p2.json()
    assert len(p2["units"]) == 1
    assert p2["has_more"] is False
    assert "Zero-trust controls" in p2["markdown_content"]

    # Download in original, md, and docx formats with strict security headers
    for fmt in ("original", "md", "docx"):
        r_dl = client.get(
            "/sources/documents/sys_design/versions/v1/download",
            params={"project_id": "proj_dl", "format": fmt},
        )
        assert r_dl.status_code == 200, f"Download {fmt} failed: {r_dl.text}"
        assert r_dl.headers.get("content-disposition", "").startswith("attachment;")
        assert r_dl.headers.get("x-content-type-options") == "nosniff"
        assert r_dl.headers.get("content-security-policy") == "sandbox"
        assert len(r_dl.content) > 0

        if fmt == "docx":
            parsed = docx.Document(io.BytesIO(r_dl.content))
            full_txt = "\n".join(p.text for p in parsed.paragraphs)
            assert "Revision History" in full_txt
            assert "Zero-trust controls" in full_txt
            assert len(parsed.tables) >= 2  # Cover metadata table + revision history table


# =====================================================================
# 3. Source-Scoped Versions & Rich Diff (AC-DMS-02)
# =====================================================================


def test_source_scoped_versions_and_rich_diff():
    app = create_app()
    client = TestClient(app)

    # Upload same doc_key `api_spec` into BOTH __default__ and __shared__ (v1 & v2)
    r_def = client.post(
        "/sources/upload",
        data={"project_id": "proj_diff", "doc_key": "api_spec", "doc_version": "v1"},
        files={"file": ("api_spec.md", io.BytesIO(b"# Auth\nDefault auth v1.\n"), "text/markdown")},
    )
    assert r_def.status_code == 200, r_def.text

    r_sh1 = client.post(
        "/sources/upload",
        data={
            "project_id": "proj_diff",
            "scope": "project_shared",
            "doc_key": "api_spec",
            "doc_version": "v1",
        },
        files={
            "file": (
                "api_spec.md",
                io.BytesIO(b"# Intro\nShared intro.\n\n# Endpoints\nGET /v1/orders\n"),
                "text/markdown",
            )
        },
    )
    assert r_sh1.status_code == 200, r_sh1.text

    r_sh2 = client.post(
        "/sources/upload",
        data={
            "project_id": "proj_diff",
            "scope": "project_shared",
            "doc_key": "api_spec",
            "doc_version": "v2",
        },
        files={
            "file": (
                "api_spec.md",
                io.BytesIO(b"# Intro\nShared intro.\n\n# Endpoints\nGET /v2/orders?cursor=1\n"),
                "text/markdown",
            )
        },
    )
    assert r_sh2.status_code == 200, r_sh2.text

    # Versions strictly filtered by source_id
    r_v_def = client.get(
        "/sources/documents/api_spec/versions",
        params={"project_id": "proj_diff", "source_id": "__default__"},
    )
    assert r_v_def.status_code == 200
    assert {v["version"] for v in r_v_def.json()["versions"]} == {"v1"}

    r_v_sh = client.get(
        "/sources/documents/api_spec/versions",
        params={"project_id": "proj_diff", "source_id": "__shared__"},
    )
    assert r_v_sh.status_code == 200
    assert {v["version"] for v in r_v_sh.json()["versions"]} == {"v1", "v2"}

    # Metadata-only diff (include_content=false)
    r_meta = client.get(
        "/sources/documents/api_spec/diff",
        params={
            "project_id": "proj_diff",
            "source_id": "__shared__",
            "from_version": "v1",
            "to_version": "v2",
            "include_content": "false",
        },
    )
    assert r_meta.status_code == 200, r_meta.text
    meta_diff = r_meta.json()
    assert meta_diff["from_source_id"] == "__shared__"
    assert meta_diff["summary"]["unchanged"] == 1
    assert meta_diff["summary"]["modified"] == 1
    assert "from_markdown" not in meta_diff["modified"][0]

    # Rich diff with unified_diff + AI semantic summary
    r_rich = client.get(
        "/sources/documents/api_spec/diff",
        params={
            "project_id": "proj_diff",
            "source_id": "__shared__",
            "from_version": "v1",
            "to_version": "v2",
            "include_content": "true",
            "include_line_diff": "true",
            "ai_summary": "true",
            "unit_offset": 0,
            "unit_limit": 20,
        },
    )
    assert r_rich.status_code == 200, r_rich.text
    rich = r_rich.json()
    mod = rich["modified"][0]
    assert "GET /v1/orders" in mod["from_markdown"]
    assert "GET /v2/orders?cursor=1" in mod["to_markdown"]
    assert "@@" in mod["unified_diff"]
    assert rich["ai_semantic_summary"]
    assert rich["provider_used"] == "heuristic_local"


# =====================================================================
# 4. Rollback, Metadata Patch, Frozen Baseline 409, Archive & Restore
# =====================================================================


def test_rollback_patch_archive_frozen_409_and_restore():
    app = create_app()
    client = TestClient(app)

    client.post(
        "/sources/upload",
        data={"project_id": "proj_ops", "doc_key": "billing_spec"},
        files={"file": ("billing_spec.md", io.BytesIO(b"# Rules\nTax is 10%.\n"), "text/markdown")},
    )
    client.post(
        "/sources/upload",
        data={"project_id": "proj_ops", "doc_key": "billing_spec"},
        files={"file": ("billing_spec.md", io.BytesIO(b"# Rules\nTax is 25% (broken).\n"), "text/markdown")},
    )

    # Rollback v2 -> v1 creates v3 with 0 OCR calls
    r_rb = client.post(
        "/sources/documents/billing_spec/rollback",
        json={
            "project_id": "proj_ops",
            "target_version": "v1",
            "reason": "Revert accidental tax hike",
            "activate": True,
        },
    )
    assert r_rb.status_code == 200, r_rb.text
    rb = r_rb.json()
    assert rb["new_version"] == "v3"
    assert rb["rollback_from_version"] == "v1"
    assert rb["ocr_calls"] == 0
    assert rb["audit_id"]

    # PATCH metadata (changing doc_role to governed 'srs' resets approval_status='draft')
    r_patch = client.patch(
        "/sources/documents/billing_spec",
        json={
            "project_id": "proj_ops",
            "version": "v3",
            "title": "Billing Specification v3",
            "folder_path": "/finance",
            "doc_role": "srs",
            "tags": ["finance", "billing"],
        },
    )
    assert r_patch.status_code == 200, r_patch.text
    p_data = r_patch.json()
    assert p_data["approval_reset"] is True
    assert p_data["document"]["title"] == "Billing Specification v3"
    assert p_data["document"]["approval_status"] == "draft"

    # Pin v3 into a baseline and freeze it -> DELETE must return 409 Conflict!
    r_bl = client.post(
        "/dms/baselines",
        json={"project_id": "proj_ops", "release_tag": "rel-ops-1.0", "title": "Ops Release 1.0"},
    )
    assert r_bl.status_code == 200, r_bl.text
    bl_id = r_bl.json()["baseline"]["id"]

    r_item = client.post(
        f"/dms/baselines/{bl_id}/items",
        json={"project_id": "proj_ops", "doc_key": "billing_spec", "version": "v3"},
    )
    assert r_item.status_code == 200, r_item.text

    r_frz = client.post(
        f"/dms/baselines/{bl_id}/freeze",
        json={"project_id": "proj_ops"},
    )
    assert r_frz.status_code == 200, r_frz.text

    r_del_frozen = client.delete(
        "/sources/documents/billing_spec",
        params={"project_id": "proj_ops", "version": "v3", "mode": "archive"},
    )
    assert r_del_frozen.status_code == 409, r_del_frozen.text

    # Unpinned version v2 can be archived and then restored to draft
    r_del_v2 = client.delete(
        "/sources/documents/billing_spec",
        params={"project_id": "proj_ops", "version": "v2", "mode": "archive"},
    )
    assert r_del_v2.status_code == 200, r_del_v2.text
    assert r_del_v2.json()["status"] == "archived"

    r_rest = client.post(
        "/sources/documents/billing_spec/restore",
        json={"project_id": "proj_ops", "version": "v2", "reason": "Re-open for inspection"},
    )
    assert r_rest.status_code == 200, r_rest.text
    assert r_rest.json()["status"] == "draft"
    assert r_rest.json()["approval_status"] == "draft"


# =====================================================================
# 5. Q1 Lifecycle Transition, Self-Approval 403, Client Isolation, Comments & Audit
# =====================================================================


def test_governance_lifecycle_self_approval_client_comments_and_audit(
    monkeypatch: pytest.MonkeyPatch,
):
    app = create_app()
    client = TestClient(app)

    admin_tok = _rotate_admin(client)
    _seed_account(client, "ba_author", "pb_tok_ba", "collaborator", persona="ba", admin_token=admin_tok)
    _seed_account(client, "tl_reviewer", "pb_tok_tl", "collaborator", persona="tech_lead", admin_token=admin_tok)
    _seed_account(client, "pm_owner", "pb_tok_pm", "collaborator", persona="pm", admin_token=admin_tok)
    _seed_account(client, "client_exec", "pb_tok_client", "reader", allowed_projects="proj_gov", admin_token=admin_tok)

    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")

    admin_hdr = {"Authorization": f"Bearer {admin_tok}"}
    ba_hdr = {"Authorization": "Bearer pb_tok_ba"}
    tl_hdr = {"Authorization": "Bearer pb_tok_tl"}
    pm_hdr = {"Authorization": "Bearer pb_tok_pm"}
    cli_hdr = {"Authorization": "Bearer pb_tok_client"}

    # PUT /dms/governance-policy: BA cannot update (403), PM can update (200)
    r_pol_deny = client.put(
        "/dms/governance-policy",
        json={"project_id": "proj_gov", "require_doc_approval": True, "prevent_self_approval": True},
        headers=ba_hdr,
    )
    assert r_pol_deny.status_code == 403

    r_pol_ok = client.put(
        "/dms/governance-policy",
        json={"project_id": "proj_gov", "require_doc_approval": True, "prevent_self_approval": True},
        headers=pm_hdr,
    )
    assert r_pol_ok.status_code == 200, r_pol_ok.text
    assert r_pol_ok.json()["policy"]["require_doc_approval"] is True

    r_pol_get = client.get("/dms/governance-policy", params={"project_id": "proj_gov"}, headers=tl_hdr)
    assert r_pol_get.status_code == 200
    assert r_pol_get.json()["policy"]["prevent_self_approval"] is True

    # BA uploads governed SRS doc -> lands as draft (0 live memories, graph sync deferred!)
    r_up = client.post(
        "/sources/upload",
        data={
            "project_id": "proj_gov",
            "scope": "project_shared",
            "doc_role": "srs",
            "doc_key": "checkout_srs",
            "author": "tl_reviewer",  # Spoofed author must be ignored for governance!
        },
        files={
            "file": (
                "checkout_srs.md",
                io.BytesIO(b"# Checkout Flow\nUniqueDraftTokenXYZ must stay isolated until publish.\n"),
                "text/markdown",
            )
        },
        headers=ba_hdr,
    )
    assert r_up.status_code == 200, r_up.text
    up = r_up.json()
    assert up["doc_status"] == "draft"
    assert up["approval_status"] == "draft"
    assert up["graphify_synced"] is False
    assert up["memory_id"] is None
    assert up["created_by_username"] == "ba_author"

    # Client cannot see draft in listing, versions, content, or download
    r_cli_list = client.get("/sources/documents", params={"project_id": "proj_gov", "status": "draft"}, headers=cli_hdr)
    assert r_cli_list.status_code == 200
    assert r_cli_list.json()["documents"] == []

    r_cli_content = client.get(
        "/sources/documents/checkout_srs/versions/v1/content",
        params={"project_id": "proj_gov", "source_id": "__shared__"},
        headers=cli_hdr,
    )
    assert r_cli_content.status_code == 403

    r_cli_dl = client.get(
        "/sources/documents/checkout_srs/versions/v1/download",
        params={"project_id": "proj_gov", "source_id": "__shared__", "format": "md"},
        headers=cli_hdr,
    )
    assert r_cli_dl.status_code == 403

    # Submit for review
    r_sub = client.post(
        "/sources/documents/checkout_srs/versions/v1/transition",
        json={
            "project_id": "proj_gov",
            "source_id": "__shared__",
            "action": "submit_review",
            "reviewers": ["tl_reviewer"],
        },
        headers=ba_hdr,
    )
    assert r_sub.status_code == 200, r_sub.text
    assert r_sub.json()["new_state"] == "in_review"

    # Self-approval by ba_author -> HTTP 403!
    r_self = client.post(
        "/sources/documents/checkout_srs/versions/v1/transition",
        json={"project_id": "proj_gov", "source_id": "__shared__", "action": "approve"},
        headers=ba_hdr,
    )
    assert r_self.status_code == 403, r_self.text

    # Approval by tl_reviewer -> HTTP 200 (still not active/published yet!)
    r_app = client.post(
        "/sources/documents/checkout_srs/versions/v1/transition",
        json={
            "project_id": "proj_gov",
            "source_id": "__shared__",
            "action": "approve",
            "comment": "Architecture verified",
        },
        headers=tl_hdr,
    )
    assert r_app.status_code == 200, r_app.text
    assert r_app.json()["new_state"] == "approved"

    # Client still cannot read approved-but-unpublished doc
    assert (
        client.get(
            "/sources/documents/checkout_srs/versions/v1/content",
            params={"project_id": "proj_gov", "source_id": "__shared__"},
            headers=cli_hdr,
        ).status_code
        == 403
    )

    # Publish -> activates HSG memories & GraphStore!
    r_pub = client.post(
        "/sources/documents/checkout_srs/versions/v1/transition",
        json={"project_id": "proj_gov", "source_id": "__shared__", "action": "publish"},
        headers=tl_hdr,
    )
    assert r_pub.status_code == 200, r_pub.text
    pub = r_pub.json()
    assert pub["new_state"] == "active"
    assert pub["approval_status"] == "approved"
    assert pub["memories_created"] >= 1
    assert pub["graphify_synced"] is True

    # Now client CAN read the published approved version!
    r_cli_ok = client.get(
        "/sources/documents/checkout_srs/versions/v1/content",
        params={"project_id": "proj_gov", "source_id": "__shared__"},
        headers=cli_hdr,
    )
    assert r_cli_ok.status_code == 200, r_cli_ok.text
    assert "UniqueDraftTokenXYZ" in r_cli_ok.json()["markdown_content"]

    # Comments: internal vs client_visible isolation
    r_int_cmt = client.post(
        "/sources/documents/checkout_srs/versions/v1/comments",
        json={
            "project_id": "proj_gov",
            "source_id": "__shared__",
            "visibility": "internal",
            "body": "Internal tech debt note — never show to client",
        },
        headers=tl_hdr,
    )
    assert r_int_cmt.status_code == 200, r_int_cmt.text
    internal_cmt_id = r_int_cmt.json()["comment"]["id"]

    # Client attempts to post with visibility="internal" -> forced to "client_visible"
    r_cli_cmt = client.post(
        "/sources/documents/checkout_srs/versions/v1/comments",
        json={
            "project_id": "proj_gov",
            "source_id": "__shared__",
            "visibility": "internal",
            "body": "Looks great from client side!",
        },
        headers=cli_hdr,
    )
    assert r_cli_cmt.status_code == 200, r_cli_cmt.text
    cli_cmt = r_cli_cmt.json()["comment"]
    assert cli_cmt["visibility"] == "client_visible"
    assert cli_cmt["author_username"] == "client_exec"

    # Client cannot reply to internal comment (403) or exceed 4000 chars (400)
    r_cli_reply_int = client.post(
        "/sources/documents/checkout_srs/versions/v1/comments",
        json={
            "project_id": "proj_gov",
            "source_id": "__shared__",
            "parent_comment_id": internal_cmt_id,
            "body": "Sneaky reply",
        },
        headers=cli_hdr,
    )
    assert r_cli_reply_int.status_code == 403

    r_cli_long = client.post(
        "/sources/documents/checkout_srs/versions/v1/comments",
        json={
            "project_id": "proj_gov",
            "source_id": "__shared__",
            "body": "x" * 4001,
        },
        headers=cli_hdr,
    )
    assert r_cli_long.status_code == 400

    # Client GET comments ONLY returns client_visible comments
    r_cli_cmts = client.get(
        "/sources/documents/checkout_srs/versions/v1/comments",
        params={"project_id": "proj_gov", "source_id": "__shared__"},
        headers=cli_hdr,
    )
    assert r_cli_cmts.status_code == 200
    assert len(r_cli_cmts.json()["comments"]) == 1
    assert all(c["visibility"] == "client_visible" for c in r_cli_cmts.json()["comments"])

    # PATCH comment requires mandatory project_id
    r_patch_no_proj = client.patch(
        f"/sources/documents/checkout_srs/comments/{cli_cmt['id']}",
        json={"status": "resolved"},
        headers=tl_hdr,
    )
    assert r_patch_no_proj.status_code == 400

    r_patch_ok = client.patch(
        f"/sources/documents/checkout_srs/comments/{cli_cmt['id']}",
        json={"project_id": "proj_gov", "status": "resolved"},
        headers=tl_hdr,
    )
    assert r_patch_ok.status_code == 200, r_patch_ok.text
    assert r_patch_ok.json()["comment"]["status"] == "resolved"

    # Audit access: client -> 403, ba -> 403, tech_lead/pm/admin -> 200 + chain_valid=True
    assert (
        client.get("/sources/documents/checkout_srs/audit", params={"project_id": "proj_gov"}, headers=cli_hdr).status_code
        == 403
    )
    assert (
        client.get("/sources/documents/checkout_srs/audit", params={"project_id": "proj_gov"}, headers=ba_hdr).status_code
        == 403
    )
    r_aud = client.get(
        "/sources/documents/checkout_srs/audit",
        params={"project_id": "proj_gov"},
        headers=tl_hdr,
    )
    assert r_aud.status_code == 200, r_aud.text
    assert r_aud.json()["chain_valid"] is True
    assert len(r_aud.json()["logs"]) >= 4

    r_ver = client.get("/dms/audit/verify", params={"project_id": "proj_gov"}, headers=admin_hdr)
    assert r_ver.status_code == 200, r_ver.text
    assert r_ver.json()["chain_valid"] is True

    # Notifications feed works for both internal & client (client sees filtered feed)
    r_feed_tl = client.get("/notifications/feed", params={"project_id": "proj_gov"}, headers=tl_hdr)
    assert r_feed_tl.status_code == 200
    assert r_feed_tl.json()["total"] >= 1

    r_feed_cli = client.get("/notifications/feed", params={"project_id": "proj_gov"}, headers=cli_hdr)
    assert r_feed_cli.status_code == 200
    assert r_feed_cli.json()["client_only"] is True


# =====================================================================
# 6. Baselines Freeze 409, CR Compare & Templates (AC-DMS-06)
# =====================================================================


def test_baselines_freeze_cr_compare_and_templates():
    app = create_app()
    client = TestClient(app)

    # Create Baseline 1 (rel-1.0) with spec_a@v1 and spec_b@v1, then freeze
    r_b1 = client.post(
        "/dms/baselines",
        json={
            "project_id": "proj_bl",
            "release_tag": "rel-1.0",
            "title": "Release 1.0",
            "items": [
                {"doc_key": "spec_a", "version": "v1"},
                {"doc_key": "spec_b", "version": "v1"},
            ],
        },
    )
    assert r_b1.status_code == 200, r_b1.text
    b1_id = r_b1.json()["baseline"]["id"]

    r_frz = client.post(f"/dms/baselines/{b1_id}/freeze", json={"project_id": "proj_bl"})
    assert r_frz.status_code == 200, r_frz.text
    assert r_frz.json()["status"] == "frozen"

    # Mutating frozen baseline returns 409 Conflict
    r_mut = client.post(
        f"/dms/baselines/{b1_id}/items",
        json={"project_id": "proj_bl", "doc_key": "spec_c", "version": "v1"},
    )
    assert r_mut.status_code == 409

    # Create Baseline 2 (rel-2.0) with spec_a@v2 (changed) and spec_c@v1 (added); spec_b removed
    r_b2 = client.post(
        "/dms/baselines",
        json={
            "project_id": "proj_bl",
            "release_tag": "rel-2.0",
            "title": "Release 2.0",
            "items": [
                {"doc_key": "spec_a", "version": "v2"},
                {"doc_key": "spec_c", "version": "v1"},
            ],
        },
    )
    assert r_b2.status_code == 200, r_b2.text

    # List baselines
    r_list = client.get("/dms/baselines", params={"project_id": "proj_bl"})
    assert r_list.status_code == 200
    assert r_list.json()["total"] == 2

    # Compare baselines (CR Delta Report)
    r_cmp = client.get(
        "/dms/baselines/compare",
        params={"project_id": "proj_bl", "base_tag": "rel-1.0", "target_tag": "rel-2.0"},
    )
    assert r_cmp.status_code == 200, r_cmp.text
    cmp_data = r_cmp.json()
    assert [d["doc_key"] for d in cmp_data["added_docs"]] == ["spec_c"]
    assert [d["doc_key"] for d in cmp_data["removed_docs"]] == ["spec_b"]
    assert len(cmp_data["changed_docs"]) == 1
    assert cmp_data["changed_docs"][0]["doc_key"] == "spec_a"
    assert cmp_data["changed_docs"][0]["from_version"] == "v1"
    assert cmp_data["changed_docs"][0]["to_version"] == "v2"

    # Templates: Master DB __global__ + project override
    r_tg = client.post(
        "/dms/templates",
        json={
            "project_id": "__global__",
            "template_key": "custom_adr",
            "title": "Global ADR Template",
            "doc_role": "adr",
            "markdown_template": "# ADR {{id}}\n## Context\n{{context}}\n",
        },
    )
    assert r_tg.status_code == 200, r_tg.text

    r_tp = client.post(
        "/dms/templates",
        json={
            "project_id": "proj_bl",
            "template_key": "custom_adr",
            "title": "Project BL ADR Template",
            "doc_role": "adr",
            "markdown_template": "# Proj BL ADR {{id}}\n## Decision\n{{decision}}\n",
        },
    )
    assert r_tp.status_code == 200, r_tp.text

    r_tpls = client.get("/dms/templates", params={"project_id": "proj_bl", "doc_role": "adr"})
    assert r_tpls.status_code == 200
    matched = [t for t in r_tpls.json()["templates"] if t["template_key"] == "custom_adr"]
    assert len(matched) == 1
    assert matched[0]["title"] == "Project BL ADR Template"
    assert matched[0]["project_id"] == "proj_bl"


# =====================================================================
# 7. Batch Upload (Multi-File / ZIP / ZIP Bomb 400) & Search History (AC-DMS-08)
# =====================================================================


def test_upload_batch_zip_bomb_and_search_history():
    app = create_app()
    client = TestClient(app)

    # Create a valid ZIP containing two Markdown docs
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("guides/onboarding.md", "# Onboarding\nWelcome token_onboard_v1.\n")
        zf.writestr("specs/payments.md", "# Payments\nLegacy token_pay_old_fee.\n")
    zip_bytes = zbuf.getvalue()

    r_batch = client.post(
        "/sources/upload-batch",
        data={"project_id": "proj_batch", "branch": "main", "folder_path": "/docs"},
        files=[("files", ("docs_pack.zip", io.BytesIO(zip_bytes), "application/zip"))],
    )
    assert r_batch.status_code == 200, r_batch.text
    b_res = r_batch.json()
    assert len(b_res["uploaded"]) == 2
    assert b_res["errors"] == []

    # Re-uploading identical ZIP skips unchanged docs
    r_batch2 = client.post(
        "/sources/upload-batch",
        data={"project_id": "proj_batch", "branch": "main", "folder_path": "/docs"},
        files=[("files", ("docs_pack.zip", io.BytesIO(zip_bytes), "application/zip"))],
    )
    assert r_batch2.status_code == 200, r_batch2.text
    assert len(r_batch2.json()["skipped_unchanged"]) == 2

    # Upload v2 of payments replacing token_pay_old_fee
    r_pay2 = client.post(
        "/sources/upload",
        data={"project_id": "proj_batch", "branch": "main", "doc_key": "payments"},
        files={"file": ("payments.md", io.BytesIO(b"# Payments\nNew token_pay_new_fee.\n"), "text/markdown")},
    )
    assert r_pay2.status_code == 200, r_pay2.text

    # Search history finds BOTH superseded v1 token and active v2 token
    r_hist_old = client.get(
        "/sources/documents/search-history",
        params={"project_id": "proj_batch", "q": "token_pay_old_fee", "include_superseded": "true"},
    )
    assert r_hist_old.status_code == 200, r_hist_old.text
    hits = r_hist_old.json()["hits"]
    assert len(hits) == 1
    assert hits[0]["doc_key"] == "payments"
    assert hits[0]["version"] == "v1"
    assert hits[0]["status"] == "superseded"

    # ZIP bomb (huge compression ratio > 20:1) -> HTTP 400
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bomb.txt", b"0" * (2 * 1024 * 1024))
    r_bomb = client.post(
        "/sources/upload-batch",
        data={"project_id": "proj_batch", "branch": "main"},
        files=[("files", ("bomb.zip", io.BytesIO(bomb_buf.getvalue()), "application/zip"))],
    )
    assert r_bomb.status_code == 400, r_bomb.text


# =====================================================================
# 8. Real End-to-End AC-DMS-07: POST /graphify/promote (Pre-Drop + Dry-Run + Rollback)
# =====================================================================


def test_graphify_promote_ac_dms_07_pre_drop_dry_run_and_rollback(
    monkeypatch: pytest.MonkeyPatch,
):
    app = create_app()
    client = TestClient(app)

    proj = "proj_promote_e2e"

    # 1. Seed `main` branch: graph node + doc `payment_spec` v1
    r_g_main = client.post(
        "/graphify/sync",
        json={
            "project_id": proj,
            "branch": "main",
            "nodes": [
                {
                    "id": "node_main_root",
                    "project_id": proj,
                    "label": "PaymentRouter",
                    "file_type": "code",
                    "source_file": "src/router.py",
                }
            ],
            "edges": [],
        },
    )
    assert r_g_main.status_code == 200, r_g_main.text

    r_d_main = client.post(
        "/sources/upload",
        data={"project_id": proj, "branch": "main", "doc_key": "payment_spec"},
        files={"file": ("payment_spec.md", io.BytesIO(b"# Payment\nMain v1 spec.\n"), "text/markdown")},
    )
    assert r_d_main.status_code == 200, r_d_main.text

    # 2. Seed `feat/promo` branch: graph node + updated `payment_spec` v2 + new `checkout_guide` v1
    r_g_feat = client.post(
        "/graphify/sync",
        json={
            "project_id": proj,
            "branch": "feat/promo",
            "base_branch": "main",
            "partial": True,
            "synced_files_list": ["src/checkout.py"],
            "nodes": [
                {
                    "id": "node_feat_checkout",
                    "project_id": proj,
                    "label": "CheckoutHandler",
                    "file_type": "code",
                    "source_file": "src/checkout.py",
                }
            ],
            "edges": [
                {
                    "project_id": proj,
                    "source": "node_feat_checkout",
                    "target": "node_main_root",
                    "relation": "calls",
                }
            ],
        },
    )
    assert r_g_feat.status_code == 200, r_g_feat.text

    r_d_feat1 = client.post(
        "/sources/upload",
        data={
            "project_id": proj,
            "branch": "feat/promo",
            "base_branch": "main",
            "doc_key": "payment_spec",
        },
        files={"file": ("payment_spec.md", io.BytesIO(b"# Payment\nFeature v2 spec with Pix.\n"), "text/markdown")},
    )
    assert r_d_feat1.status_code == 200, r_d_feat1.text

    r_d_feat2 = client.post(
        "/sources/upload",
        data={
            "project_id": proj,
            "branch": "feat/promo",
            "base_branch": "main",
            "doc_key": "checkout_guide",
        },
        files={"file": ("checkout_guide.md", io.BytesIO(b"# Checkout Guide\nStep-by-step checkout.\n"), "text/markdown")},
    )
    assert r_d_feat2.status_code == 200, r_d_feat2.text

    # 3. DRY-RUN: previews graph + document promotions with ZERO mutations
    r_dry = client.post(
        "/graphify/promote",
        json={
            "project_id": proj,
            "branch": "feat/promo",
            "include_documents": True,
            "dry_run": True,
        },
    )
    assert r_dry.status_code == 200, r_dry.text
    dry = r_dry.json()
    assert dry["status"] == "dry_run"
    assert dry["dry_run"] is True
    assert dry["upserted_nodes"] >= 1
    planned_keys = {d["doc_key"] for d in dry["documents"]["planned_promotions"]}
    assert planned_keys == {"payment_spec", "checkout_guide"}

    # Confirm main is untouched after dry_run
    main_docs_after_dry = client.get("/sources/documents", params={"project_id": proj, "branch": "main"}).json()["documents"]
    assert {(d["doc_key"], d["version"]) for d in main_docs_after_dry} == {("payment_spec", "v1")}

    # 4. COMPENSATING ROLLBACK: inject DB failure during graph promotion AFTER pre_drop_callback ran!
    real_get_store = graphify_routes._get_store

    def _failing_graph_store():
        store = real_get_store()
        real_conn = store.get_conn()

        class _FailingConn:
            def __init__(self, inner):
                self._inner = inner

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, et, ev, tb):
                return self._inner.__exit__(et, ev, tb)

            def execute(self, sql: str, params: Any = ()):
                if "INSERT INTO root_nodes" in sql:
                    raise RuntimeError("SECRET_INTERNAL_GRAPH_CRASH_999")
                return self._inner.execute(sql, params)

            def __getattr__(self, name: str):
                return getattr(self._inner, name)

        store.get_conn = lambda: _FailingConn(real_conn)  # type: ignore[method-assign]
        return store

    monkeypatch.setattr(graphify_routes, "_get_store", _failing_graph_store)

    r_fail = client.post(
        "/graphify/promote",
        json={
            "project_id": proj,
            "branch": "feat/promo",
            "include_documents": True,
            "dry_run": False,
        },
    )
    assert r_fail.status_code == 500
    fail_body = r_fail.json()
    assert "correlation_id" in fail_body
    assert "SECRET_INTERNAL_GRAPH_CRASH_999" not in r_fail.text

    # Undo mock and verify compensating rollback restored `main` cleanly!
    monkeypatch.setattr(graphify_routes, "_get_store", real_get_store)

    main_docs_after_rb = client.get("/sources/documents", params={"project_id": proj, "branch": "main"}).json()["documents"]
    assert {(d["doc_key"], d["version"], d["status"]) for d in main_docs_after_rb} == {
        ("payment_spec", "v1", "active")
    }
    main_sub_after_rb = client.get("/graphify/subgraph", params={"project_id": proj, "branch": "main"}).json()
    assert "node_feat_checkout" not in {n["id"] for n in main_sub_after_rb["nodes"]}

    # 5. REAL PRE-DROP PROMOTION: promotes docs BEFORE branch schema drops, then merges graph & drops branch
    r_ok = client.post(
        "/graphify/promote",
        json={
            "project_id": proj,
            "branch": "feat/promo",
            "include_documents": True,
            "dry_run": False,
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    ok = r_ok.json()
    assert ok["status"] == "promoted"
    assert ok["documents"]["status"] == "promoted"
    assert {d["doc_key"] for d in ok["documents"]["promoted_docs"]} == {"payment_spec", "checkout_guide"}
    # Internal binary promotion_snapshot must NOT leak into JSON response
    assert "promotion_snapshot" not in ok["documents"]

    # Verify both graph node AND promoted docs exist on `main`, and `payment_spec` v1 is superseded
    main_sub_final = client.get("/graphify/subgraph", params={"project_id": proj, "branch": "main"}).json()
    assert {"node_main_root", "node_feat_checkout"}.issubset({n["id"] for n in main_sub_final["nodes"]})

    main_docs_final = client.get("/sources/documents", params={"project_id": proj, "branch": "main"}).json()["documents"]
    assert {(d["doc_key"], d["version"]) for d in main_docs_final} == {
        ("payment_spec", "v2"),
        ("checkout_guide", "v1"),
    }

    r_vers_main = client.get(
        "/sources/documents/payment_spec/versions",
        params={"project_id": proj, "branch": "main"},
    )
    assert r_vers_main.status_code == 200
    status_by_ver = {v["version"]: v["status"] for v in r_vers_main.json()["versions"]}
    assert status_by_ver["v1"] == "superseded"
    assert status_by_ver["v2"] == "active"

    # Branch was dropped from graph_branches
    branches = client.get("/graphify/branches", params={"project_id": proj}).json()["branches"]
    assert "feat/promo" not in {b["branch_name"] for b in branches}


# =====================================================================
# 9. Sanitized HTTP 500 Error Hygiene
# =====================================================================


def test_sanitized_500_error_hides_internal_exception(monkeypatch: pytest.MonkeyPatch):
    from projectbrain.graphify_engine import doc_versioning as dv_mod

    app = create_app()
    client = TestClient(app)

    def _boom(*args, **kwargs):
        raise RuntimeError("SECRET_SQL_CONN_PASSWORD=supersecret")

    monkeypatch.setattr(dv_mod, "list_documents", _boom)

    r = client.get("/sources/documents", params={"project_id": "proj_err"})
    assert r.status_code == 500
    body = r.json()
    assert "correlation_id" in body
    assert "supersecret" not in r.text
    assert "SECRET_SQL_CONN_PASSWORD" not in r.text


# =====================================================================
# 10. Dual-Mode RAG Ingestion: Folder Scan & Selective Tick Ingestion
# =====================================================================


def test_folder_scan_selective_ingest_and_security_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PB_PROJECT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.delenv("PB_EXTRA_WORKSPACE_ROOTS", raising=False)

    app = create_app()
    client = TestClient(app)
    proj = "proj_folder_rag"

    sample_dir = tmp_path / "emr_docs_src"
    (sample_dir / "billing").mkdir(parents=True)
    (sample_dir / "emr").mkdir(parents=True)
    (sample_dir / ".git").mkdir(parents=True)
    (sample_dir / "node_modules" / "pkg").mkdir(parents=True)

    (sample_dir / "billing" / "README.md").write_text("# Billing\nCo-pay rule 80/20.\n", encoding="utf-8")
    (sample_dir / "emr" / "README.md").write_text("# EMR\nOutpatient intake workflow.\n", encoding="utf-8")
    (sample_dir / "emr" / "ignored_notes.txt").write_text("Skip this file when unticked.\n", encoding="utf-8")
    (sample_dir / "script.exe").write_bytes(b"MZ_UNSUPPORTED")
    (sample_dir / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (sample_dir / "node_modules" / "pkg" / "readme.md").write_text("Ignore vendor.\n", encoding="utf-8")

    # 1. Security guards: path traversal -> 400; outside allowlist (/etc) -> 403
    assert client.post("/sources/folder-scan", json={"folder_path": "../escape"}).status_code == 400
    assert client.post("/sources/folder-scan", json={"folder_path": "/etc"}).status_code == 403

    # 2. Scan existing directory
    r_scan = client.post(
        "/sources/folder-scan",
        json={"folder_path": str(sample_dir), "project_id": proj, "recursive": True, "include_unsupported": True},
    )
    assert r_scan.status_code == 200, r_scan.text
    scan = r_scan.json()
    rel_map = {f["relative_path"]: f for f in scan["files"]}
    assert "billing/README.md" in rel_map
    assert "emr/README.md" in rel_map
    assert "emr/ignored_notes.txt" in rel_map
    assert "script.exe" in rel_map
    assert rel_map["script.exe"]["supported"] is False
    assert rel_map["script.exe"]["selected_default"] is False
    assert rel_map["billing/README.md"]["selected_default"] is True
    assert not any(p.startswith(".git/") or p.startswith("node_modules/") for p in rel_map)

    # 3. Selective tick ingestion: tick ONLY billing/README.md and emr/README.md (leave ignored_notes.txt unticked)
    r_ing = client.post(
        "/sources/ingest-folder",
        json={
            "local_folder_path": str(sample_dir),
            "selected_files": ["billing/README.md", "emr/README.md"],
            "project_id": proj,
            "branch": "main",
            "scope": "project_shared",
            "folder_path": "/emr-rag",
            "preserve_subfolders": True,
        },
    )
    assert r_ing.status_code == 200, r_ing.text
    ing = r_ing.json()
    assert ing["selected_count"] == 2
    assert len(ing["uploaded"]) == 2
    assert ing["errors"] == []

    # Verify nested READMEs did not collide and ignored_notes.txt was not ingested
    docs = client.get("/sources/documents", params={"project_id": proj, "branch": "main"}).json()["documents"]
    assert len(docs) == 2
    assert {d["folder_path"] for d in docs} == {"/emr-rag/billing", "/emr-rag/emr"}
    assert "ignored_notes" not in {d["doc_key"] for d in docs}

    # 4. Re-running with same ticked files skips unchanged via SHA256
    r_ing2 = client.post(
        "/sources/ingest-folder",
        json={
            "local_folder_path": str(sample_dir),
            "selected_files": ["billing/README.md", "emr/README.md"],
            "project_id": proj,
            "branch": "main",
            "scope": "project_shared",
            "folder_path": "/emr-rag",
            "preserve_subfolders": True,
        },
    )
    assert r_ing2.status_code == 200, r_ing2.text
    assert len(r_ing2.json()["skipped_unchanged"]) == 2

    # 5. Path escape in selected_files blocked with 400
    r_esc = client.post(
        "/sources/ingest-folder",
        json={
            "local_folder_path": str(sample_dir),
            "selected_files": ["../../etc/passwd"],
            "project_id": proj,
        },
    )
    assert r_esc.status_code == 400

    # 6. UI static wiring check for server document picker, scaffolding & local webkitdirectory upload
    repo_root = Path(__file__).resolve().parent.parent
    dh_js = (repo_root / "src/projectbrain/server/static/modules/doc_hub.js").read_text(encoding="utf-8")
    dsp_js = (repo_root / "src/projectbrain/server/static/modules/doc_server_picker.js").read_text(encoding="utf-8")
    idx_html = (repo_root / "src/projectbrain/server/static/index.html").read_text(encoding="utf-8")
    assert "doc_server_picker.js" in dh_js
    assert "openServerDocPickerModal" in dh_js
    assert "openFolderScaffoldModal" in dh_js
    assert "/sources/workspace/import-docs" in dsp_js
    assert "webkitdirectory" in dh_js
    assert "dh-rag-file-cb" in dh_js
    assert "btnScanKbFolderRag" in idx_html
