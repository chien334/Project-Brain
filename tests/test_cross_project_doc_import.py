"""Comprehensive unit, API, and security test suite for Cross-Project Parsed Document Reuse."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.core.vector_store import vector_store
from projectbrain.gateway.project_memberships import upsert_project_membership
from projectbrain.graphify_engine import doc_cross_project as cp_svc
from projectbrain.graphify_engine import doc_governance as doc_gov_mod
from projectbrain.graphify_engine import doc_versioning
from projectbrain.graphify_engine.v31_contracts import register_audit_hook
from projectbrain.memory import hsg
from projectbrain.memory.hsg import invalidate_query_cache
from projectbrain.server import api as server_api
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes


@pytest.fixture(autouse=True)
def isolated_cross_project_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate SQLite DBs, graph DB, blob jail dir, and auth state per test."""
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_emb_kind = env.emb_kind
    orig_min_score = env.min_score
    orig_root_branch = env.root_branch
    orig_require_rest = getattr(env, "require_rest_auth", False)
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres

    temp_db = tmp_path / "cross_proj_test.db"
    temp_graph_db = tmp_path / "cross_proj_graph.db"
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
    monkeypatch.delenv("PB_CROSS_PROJECT_IMPORT_MAX_DOCS", raising=False)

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
            "tmp_path": tmp_path,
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
    capabilities: List[str] | None = None,
    allowed_projects: str = "*",
    admin_token: str = "pb_tok_admin",
) -> None:
    hdr = {"Authorization": f"Bearer {admin_token}"}
    payload: Dict[str, Any] = {
        "username": username,
        "token": token,
        "role": role,
        "allowed_projects": allowed_projects,
    }
    if persona is not None:
        payload["primary_persona"] = persona
    res = client.post("/auth/accounts", json=payload, headers=hdr)
    assert res.status_code == 200, res.text
    if capabilities is not None:
        p_payload: Dict[str, Any] = {"capabilities": capabilities}
        if persona is not None:
            p_payload["primary_persona"] = persona
        p_res = client.put(f"/auth/personas/{username}", json=p_payload, headers=hdr)
        assert p_res.status_code == 200, p_res.text


def _ensure_project(project_id: str, name: str | None = None) -> None:
    tenant_manager.ensure_branch_schema(
        project_id,
        "main",
        base_branch="main",
        author="admin",
        has_doc=True,
    )
    if name:
        tenant_manager._master_execute(
            "UPDATE master_projects SET name=? WHERE project_id=?",
            (name, project_id),
        )


def _upload_md(
    client: TestClient,
    project_id: str,
    filename: str,
    content: str,
    *,
    token: str = "pb_tok_admin",
    doc_key: str | None = None,
    doc_role: str = "srs",
    folder_path: str = "/01-requirements",
    branch: str = "main",
    source_id: str | None = None,
) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "project_id": project_id,
        "branch": branch,
        "doc_role": doc_role,
        "folder_path": folder_path,
    }
    if doc_key:
        data["doc_key"] = doc_key
    if source_id:
        data["source_id"] = source_id
    res = client.post(
        "/sources/upload",
        data=data,
        files={"file": (filename, content.encode("utf-8"), "text/markdown")},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 200, res.text
    return res.json()


@pytest.mark.asyncio
async def test_clone_zero_reparse_zero_reembed_and_searchable(isolated_cross_project_env):
    """Cloning A -> B copies versions, units, memories, vectors & internal waypoints with zero embed/parse."""
    app = create_app()
    client = TestClient(app)
    _ensure_project("proj_a", "Project Alpha")
    _ensure_project("proj_b", "Project Beta")

    md_content = (
        "# Architecture Overview\n\n"
        "Zero-reparse distributed vector ledger uses quantum Merkle checkpoints.\n\n"
        "## Security Guarantees\n\n"
        "Every tenant blob stays jailed inside its own project root directory.\n"
    )
    up = _upload_md(
        client,
        "proj_a",
        "arch_guide.md",
        md_content,
        doc_key="arch_guide",
        doc_role="architecture",
        folder_path="/03-architecture",
    )
    assert up["doc_key"] == "arch_guide"

    # Seed one internal waypoint between two memories of proj_a/arch_guide
    # and one external waypoint pointing outside the doc to verify filtering.
    with tenant_context("proj_a", "main"):
        units = db.fetchall(
            "SELECT memory_ids_json FROM document_units WHERE project_id='proj_a' AND doc_key='arch_guide'"
        )
        mids: List[str] = []
        for u in units:
            mids.extend(json.loads(u["memory_ids_json"] or "[]"))
        assert len(mids) >= 2
        db.execute(
            "INSERT INTO waypoints(src_id, dst_id, dst_sector, user_id, weight, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT (src_id, dst_id) DO NOTHING",
            (mids[0], mids[1], "semantic", "proj_a", 0.9, 1000, 1000),
        )
        db.execute(
            "INSERT INTO waypoints(src_id, dst_id, dst_sector, user_id, weight, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT (src_id, dst_id) DO NOTHING",
            (mids[0], "external_uncloned_mem", "semantic", "proj_a", 0.5, 1000, 1000),
        )
        db.commit()
        mid_set = set(mids)
        src_internal_wps = [
            w
            for w in db.fetchall("SELECT src_id, dst_id FROM waypoints")
            if w["src_id"] in mid_set and w["dst_id"] in mid_set
        ]
        assert len(src_internal_wps) >= 1

    # Guard: ZERO parser or embedding calls during cross-project import!
    with (
        patch.object(
            doc_versioning,
            "extract_raw_units",
            side_effect=AssertionError("extract_raw_units must NOT be called!"),
        ),
        patch.object(
            doc_versioning,
            "_embed_unit_text",
            side_effect=AssertionError("_embed_unit_text must NOT be called!"),
        ),
        patch.object(
            hsg,
            "embed_multi_sector",
            side_effect=AssertionError("embed_multi_sector must NOT be called!"),
        ),
    ):
        res = client.post(
            "/sources/cross-project/import",
            json={
                "source_project_id": "proj_a",
                "target_project_id": "proj_b",
                "doc_keys": ["arch_guide"],
                "on_conflict": "skip",
                "copy_raw_blobs": True,
            },
            headers={"Authorization": "Bearer pb_tok_admin"},
        )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True
    assert body["source_project_id"] == "proj_a"
    assert body["target_project_id"] == "proj_b"
    assert body["imported_count"] == 1
    assert body["skipped_count"] == 0
    assert body["failed_count"] == 0
    assert body["reused_vectors_count"] > 0
    assert body["copied_blobs_count"] == 1
    assert body["imported_status"] == "active"

    item = body["items"][0]
    assert item["status"] == "imported"
    assert item["target_doc_key"] == "arch_guide"
    assert item["target_version"] == "v1"
    assert item["cloned_waypoints_count"] == len(src_internal_wps)

    # Verify rows exist cleanly in proj_b with imported_from_* provenance
    with tenant_context("proj_b", "main"):
        dv = db.fetchone(
            "SELECT * FROM document_versions WHERE project_id='proj_b' AND doc_key='arch_guide' AND version='v1'"
        )
        assert dv is not None
        assert dv["status"] == "active"
        assert "proj_a" in dv["change_summary"]
        assert dv["raw_blob_path"]

        b_units = db.fetchall(
            "SELECT * FROM document_units WHERE project_id='proj_b' AND doc_key='arch_guide' AND version='v1'"
        )
        assert len(b_units) == len(units)
        b_mids: List[str] = []
        for u in b_units:
            b_mids.extend(json.loads(u["memory_ids_json"] or "[]"))
        assert len(b_mids) == len(mids)
        assert set(b_mids).isdisjoint(set(mids))

        mem_row = db.fetchone("SELECT meta FROM memories WHERE id=?", (b_mids[0],))
        assert mem_row is not None
        meta = json.loads(mem_row["meta"])
        assert meta["imported_from_project"] == "proj_a"
        assert meta["imported_from_doc_key"] == "arch_guide"
        assert meta["imported_from_version"] == "v1"
        assert meta["project_id"] == "proj_b"

        # Internal waypoints cloned; dangling external waypoint NOT cloned
        wps = db.fetchall("SELECT src_id, dst_id FROM waypoints")
        assert len(wps) == len(src_internal_wps)
        assert all(w["src_id"] in b_mids and w["dst_id"] in b_mids for w in wps)
        assert all(
            w["src_id"] != "external_uncloned_mem" and w["dst_id"] != "external_uncloned_mem"
            for w in wps
        )

    # Verify vector search in proj_b finds the cloned document immediately
    results = await hsg.hsg_query("quantum Merkle checkpoints", k=5, f={"user_id": "proj_b"})
    assert len(results) > 0
    assert any("Merkle checkpoints" in str(r.get("content") or "") for r in results)


def test_conflict_modes_skip_new_version_and_rename(isolated_cross_project_env):
    """Verify skip (unchanged & existing), new_version (supersedes old active), and rename."""
    app = create_app()
    client = TestClient(app)
    hdr = {"Authorization": "Bearer pb_tok_admin"}
    _ensure_project("src_conf", "Source")
    _ensure_project("tgt_conf", "Target")

    _upload_md(
        client,
        "src_conf",
        "spec.md",
        "# Spec v1\n\nOriginal specification content for conflict testing.\n",
        doc_key="spec",
        doc_role="srs",
    )

    # 1. Initial import
    r1 = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "src_conf",
            "target_project_id": "tgt_conf",
            "doc_keys": ["spec"],
            "on_conflict": "skip",
        },
        headers=hdr,
    )
    assert r1.status_code == 200
    assert r1.json()["imported_count"] == 1

    # 2. Check /documents annotation -> unchanged
    ann = client.get(
        "/sources/cross-project/documents",
        params={"source_project_id": "src_conf", "target_project_id": "tgt_conf"},
        headers=hdr,
    )
    assert ann.status_code == 200
    docs = ann.json()["documents"]
    assert len(docs) == 1
    assert docs[0]["target_status"] == "unchanged"
    assert docs[0]["target_version"] == "v1"
    assert docs[0]["has_raw_blob"] is True

    # 3. Skip unchanged -> idempotent
    r2 = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "src_conf",
            "target_project_id": "tgt_conf",
            "doc_keys": ["spec"],
            "on_conflict": "skip",
        },
        headers=hdr,
    )
    assert r2.status_code == 200
    assert r2.json()["skipped_count"] == 1
    assert r2.json()["items"][0]["status"] == "skipped_unchanged"

    # Update source to v2 -> target_status becomes "conflict"
    _upload_md(
        client,
        "src_conf",
        "spec.md",
        "# Spec v2\n\nUpdated specification content producing a new hash.\n",
        doc_key="spec",
        doc_role="srs",
    )
    ann2 = client.get(
        "/sources/cross-project/documents",
        params={"source_project_id": "src_conf", "target_project_id": "tgt_conf"},
        headers=hdr,
    )
    assert ann2.json()["documents"][0]["target_status"] == "conflict"

    # 4. Skip existing (different hash)
    r3 = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "src_conf",
            "target_project_id": "tgt_conf",
            "doc_keys": ["spec"],
            "on_conflict": "skip",
        },
        headers=hdr,
    )
    assert r3.status_code == 200
    assert r3.json()["skipped_count"] == 1
    assert r3.json()["items"][0]["status"] == "skipped_existing"

    # 5. new_version -> allocates v2 on target and supersedes v1
    r4 = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "src_conf",
            "target_project_id": "tgt_conf",
            "doc_keys": ["spec"],
            "on_conflict": "new_version",
        },
        headers=hdr,
    )
    assert r4.status_code == 200
    assert r4.json()["imported_count"] == 1
    assert r4.json()["items"][0]["target_version"] == "v2"
    with tenant_context("tgt_conf", "main"):
        vers = {
            r["version"]: r["status"]
            for r in db.fetchall(
                "SELECT version, status FROM document_versions WHERE project_id='tgt_conf' AND doc_key='spec'"
            )
        }
        assert vers["v1"] == "superseded"
        assert vers["v2"] == "active"

    # 6. rename -> derives unique key with source slug (and counter suffix on second rename)
    r5 = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "src_conf",
            "target_project_id": "tgt_conf",
            "doc_keys": ["spec"],
            "on_conflict": "rename",
        },
        headers=hdr,
    )
    assert r5.status_code == 200
    renamed_1 = r5.json()["items"][0]["target_doc_key"]
    assert renamed_1 == "spec_src_conf"
    assert r5.json()["items"][0]["target_version"] == "v1"

    r6 = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "src_conf",
            "target_project_id": "tgt_conf",
            "doc_keys": ["spec"],
            "on_conflict": "rename",
        },
        headers=hdr,
    )
    assert r6.status_code == 200
    renamed_2 = r6.json()["items"][0]["target_doc_key"]
    assert renamed_2 == "spec_src_conf_2"


def test_raw_blob_jailing_and_export_download_privilege_guard(isolated_cross_project_env):
    """Raw blob is copied into target's own jail dir when allowed, and omitted without export:download."""
    app = create_app()
    client = TestClient(app)
    blobs_dir: Path = isolated_cross_project_env["blobs_dir"]
    _ensure_project("blob_src", "Blob Source")
    _ensure_project("blob_tgt_admin", "Blob Target Admin")
    _ensure_project("blob_tgt_reader", "Blob Target No Export")

    _upload_md(
        client,
        "blob_src",
        "manual.md",
        "# Operations Manual\n\nSensitive raw blob content.\n",
        doc_key="manual",
    )

    # Admin has export:download -> blob copied into blob_tgt_admin's own jailed folder (no symlink)
    res_admin = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "blob_src",
            "target_project_id": "blob_tgt_admin",
            "doc_keys": ["manual"],
            "copy_raw_blobs": True,
        },
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert res_admin.status_code == 200, res_admin.text
    assert res_admin.json()["copied_blobs_count"] == 1
    with tenant_context("blob_tgt_admin", "main"):
        dv = db.fetchone(
            "SELECT raw_blob_path FROM document_versions WHERE project_id='blob_tgt_admin' AND doc_key='manual'"
        )
        tgt_rel = dv["raw_blob_path"]
        assert tgt_rel
        assert "blob_src" not in tgt_rel
        src_path = doc_versioning._resolve_stored_blob_path("blob_src", tgt_rel)
        tgt_path = doc_versioning._resolve_stored_blob_path("blob_tgt_admin", tgt_rel)
        assert tgt_path.is_file()
        assert not tgt_path.is_symlink()
        assert tgt_path.resolve() != src_path.resolve()
        assert tgt_path.resolve().is_relative_to((blobs_dir / "blob_tgt_admin").resolve())

    # User with doc_reader on blob_src (NO export:download) and lead on blob_tgt_reader:
    # parsed doc + vectors MUST clone, raw_blob_path MUST be None!
    _seed_account(
        client,
        "alice_no_dl",
        "pb_tok_alice_no_dl",
        "collaborator",
        capabilities=["doc:read", "doc:read_approved", "doc:write", "copilot:ask"],
        allowed_projects="blob_src,blob_tgt_reader",
    )
    upsert_project_membership("alice_no_dl", "blob_src", "doc_reader", granted_by="admin")
    upsert_project_membership("alice_no_dl", "blob_tgt_reader", "lead", granted_by="admin")

    res_no_dl = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "blob_src",
            "target_project_id": "blob_tgt_reader",
            "doc_keys": ["manual"],
            "copy_raw_blobs": True,
        },
        headers={"Authorization": "Bearer pb_tok_alice_no_dl"},
    )
    assert res_no_dl.status_code == 200, res_no_dl.text
    body = res_no_dl.json()
    assert body["imported_count"] == 1
    assert body["reused_vectors_count"] > 0
    assert body["copied_blobs_count"] == 0
    assert body["items"][0]["has_raw_blob"] is False
    with tenant_context("blob_tgt_reader", "main"):
        dv2 = db.fetchone(
            "SELECT raw_blob_path FROM document_versions WHERE project_id='blob_tgt_reader' AND doc_key='manual'"
        )
        assert dv2 is not None
        assert dv2["raw_blob_path"] is None


def test_rbac_doc_reader_kb_reader_self_clone_and_client_auditor_blocks(isolated_cross_project_env):
    """Test RBAC matrix: doc_reader/kb_reader read A -> write B, denied writing B, client/auditor 403, self-clone 400."""
    app = create_app()
    client = TestClient(app)
    _ensure_project("rbac_a", "RBAC Source A")
    _ensure_project("rbac_b", "RBAC Target B")
    _ensure_project("rbac_c", "RBAC Unrelated C")

    _upload_md(
        client,
        "rbac_a",
        "policy.md",
        "# Security Policy\n\nRBAC cross-project policy text.\n",
        doc_key="policy",
    )

    # doc_reader on A, lead on B
    _seed_account(
        client,
        "bob_doc_reader",
        "pb_tok_bob_doc",
        "collaborator",
        capabilities=["doc:read", "doc:read_approved", "doc:write", "copilot:ask"],
        allowed_projects="rbac_a,rbac_b",
    )
    upsert_project_membership("bob_doc_reader", "rbac_a", "doc_reader", granted_by="admin")
    upsert_project_membership("bob_doc_reader", "rbac_b", "lead", granted_by="admin")

    # readable-projects MUST include rbac_a (doc_reader!) and exclude rbac_b and unrelated rbac_c
    rp = client.get(
        "/sources/cross-project/readable-projects",
        params={"exclude_project_id": "rbac_b"},
        headers={"Authorization": "Bearer pb_tok_bob_doc"},
    )
    assert rp.status_code == 200, rp.text
    projs = rp.json()["projects"]
    pids = [p["project_id"] for p in projs]
    assert pids == ["rbac_a"]
    assert projs[0]["membership_role"] == "doc_reader"
    assert projs[0]["can_download_raw"] is False
    assert projs[0]["active_doc_count"] == 1

    # doc_reader on A can list & import INTO B where they are lead
    imp_ok = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "rbac_a",
            "target_project_id": "rbac_b",
            "doc_keys": ["policy"],
        },
        headers={"Authorization": "Bearer pb_tok_bob_doc"},
    )
    assert imp_ok.status_code == 200, imp_ok.text
    assert imp_ok.json()["imported_count"] == 1

    # kb_reader on B MUST be denied (403) importing INTO B
    _seed_account(
        client,
        "carol_kb",
        "pb_tok_carol_kb",
        "collaborator",
        capabilities=["doc:read", "doc:read_approved", "doc:write", "copilot:ask"],
        allowed_projects="rbac_a,rbac_b",
    )
    upsert_project_membership("carol_kb", "rbac_a", "kb_reader", granted_by="admin")
    upsert_project_membership("carol_kb", "rbac_b", "kb_reader", granted_by="admin")

    imp_denied_kb = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "rbac_a",
            "target_project_id": "rbac_b",
            "doc_keys": ["policy"],
        },
        headers={"Authorization": "Bearer pb_tok_carol_kb"},
    )
    assert imp_denied_kb.status_code == 403

    # doc_reader on B MUST be denied (403) listing/importing INTO B
    upsert_project_membership("carol_kb", "rbac_b", "doc_reader", granted_by="admin")
    list_denied_doc = client.get(
        "/sources/cross-project/documents",
        params={"source_project_id": "rbac_a", "target_project_id": "rbac_b"},
        headers={"Authorization": "Bearer pb_tok_carol_kb"},
    )
    assert list_denied_doc.status_code == 403
    imp_denied_doc = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "rbac_a",
            "target_project_id": "rbac_b",
            "doc_keys": ["policy"],
        },
        headers={"Authorization": "Bearer pb_tok_carol_kb"},
    )
    assert imp_denied_doc.status_code == 403

    # Self-clone A -> A (same branch & source) returns 400
    self_res = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "rbac_a",
            "target_project_id": "rbac_a",
            "source_branch": "main",
            "target_branch": "main",
            "source_id": "__default__",
            "target_source_id": "__default__",
            "doc_keys": ["policy"],
        },
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert self_res.status_code == 400

    # Client portal-only & auditor without doc:read -> 403
    _seed_account(
        client,
        "client_u",
        "pb_tok_client_u",
        "reader",
        persona="client",
        capabilities=["portal:only", "doc:read_approved"],
        allowed_projects="rbac_a",
    )
    assert (
        client.get(
            "/sources/cross-project/readable-projects",
            headers={"Authorization": "Bearer pb_tok_client_u"},
        ).status_code
        == 403
    )

    _seed_account(
        client,
        "auditor_u",
        "pb_tok_auditor_u",
        "reader",
        persona="auditor",
        capabilities=["audit:read"],
        allowed_projects="rbac_a",
    )
    assert (
        client.get(
            "/sources/cross-project/readable-projects",
            headers={"Authorization": "Bearer pb_tok_auditor_u"},
        ).status_code
        == 403
    )

    # Unauthenticated readable-projects -> 401
    assert client.get("/sources/cross-project/readable-projects").status_code == 401


def test_target_require_doc_approval_forces_draft_and_max_docs_env(
    isolated_cross_project_env, monkeypatch: pytest.MonkeyPatch
):
    """require_doc_approval=1 forces non-approver imports into draft (0 active vectors), and MAX_DOCS env works."""
    app = create_app()
    client = TestClient(app)
    _ensure_project("gov_src", "Gov Source")
    _ensure_project("gov_tgt", "Gov Target")

    _upload_md(
        client,
        "gov_src",
        "srs_doc.md",
        "# SRS Draft Test\n\nGovernance draft isolation check.\n",
        doc_key="srs_doc",
        doc_role="srs",
    )
    _upload_md(
        client,
        "gov_src",
        "prd_doc.md",
        "# PRD Draft Test\n\nSecond document for max docs limit test.\n",
        doc_key="prd_doc",
        doc_role="prd",
    )

    # Enable require_doc_approval=1 on target
    doc_gov_mod.upsert_governance_policy(
        "gov_tgt",
        require_doc_approval=True,
    )

    # Non-approver collaborator (no doc:approve)
    _seed_account(
        client,
        "dev_no_approve",
        "pb_tok_dev_no_app",
        "collaborator",
        capabilities=["doc:read", "doc:read_approved", "doc:write", "copilot:ask"],
        allowed_projects="gov_src,gov_tgt",
    )

    # Attempting to force initial_status='active' MUST be denied (403)
    bad = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "gov_src",
            "target_project_id": "gov_tgt",
            "doc_keys": ["srs_doc"],
            "initial_status": "active",
        },
        headers={"Authorization": "Bearer pb_tok_dev_no_app"},
    )
    assert bad.status_code == 403
    assert isinstance(bad.json().get("detail"), dict)
    assert bad.json()["detail"].get("error") == "doc_approve_required"

    # Omitting initial_status coerces safely to draft (units cloned, zero active vectors)
    ok_draft = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "gov_src",
            "target_project_id": "gov_tgt",
            "doc_keys": ["srs_doc"],
        },
        headers={"Authorization": "Bearer pb_tok_dev_no_app"},
    )
    assert ok_draft.status_code == 200, ok_draft.text
    body = ok_draft.json()
    assert body["imported_status"] == "draft"
    assert body["imported_count"] == 1
    assert body["reused_vectors_count"] == 0

    with tenant_context("gov_tgt", "main"):
        dv = db.fetchone(
            "SELECT status, approval_status FROM document_versions WHERE project_id='gov_tgt' AND doc_key='srs_doc'"
        )
        assert dv["status"] == "draft"
        assert dv["approval_status"] == "draft"
        du = db.fetchall(
            "SELECT markdown_text, memory_ids_json FROM document_units WHERE project_id='gov_tgt' AND doc_key='srs_doc'"
        )
        assert len(du) >= 1
        assert "Governance draft isolation check." in du[0]["markdown_text"]
        assert json.loads(du[0]["memory_ids_json"] or "[]") == []

    # Verify PB_CROSS_PROJECT_IMPORT_MAX_DOCS override is enforced
    monkeypatch.setenv("PB_CROSS_PROJECT_IMPORT_MAX_DOCS", "1")
    assert cp_svc.get_cross_project_import_max_docs() == 1
    over = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "gov_src",
            "target_project_id": "gov_tgt",
            "doc_keys": ["srs_doc", "prd_doc"],
        },
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert over.status_code == 400
    assert "PB_CROSS_PROJECT_IMPORT_MAX_DOCS" in over.json()["detail"]


def test_ui_contract_import_all_filtered_folders_and_version_mismatch(
    isolated_cross_project_env,
):
    """Exact doc_hub.js payload returns HTTP 200 (not 422), supports import_all_filtered/target_folder_path, and rejects stale selected_docs version."""
    app = create_app()
    client = TestClient(app)
    hdr = {"Authorization": "Bearer pb_tok_admin"}
    _ensure_project("ui_src", "UI Source")
    _ensure_project("ui_tgt", "UI Target")

    _upload_md(
        client,
        "ui_src",
        "payments_srs.md",
        "# Payments SRS\n\nTokenized settlement gateway architecture.\n",
        doc_key="payments_srs",
        doc_role="srs",
        folder_path="/01-requirements",
    )
    _upload_md(
        client,
        "ui_src",
        "notes.md",
        "# Misc Notes\n\nShould be excluded by doc_role filter.\n",
        doc_key="misc_notes",
        doc_role="general",
        folder_path="/11-general",
    )

    # Exact payload shape sent by doc_hub.js
    res = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "ui_src",
            "source_branch": "main",
            "source_id": "__default__",
            "target_project_id": "ui_tgt",
            "target_branch": "main",
            "target_source_id": "__default__",
            "doc_keys": [],
            "import_all_filtered": True,
            "q": "payments",
            "doc_role": "srs",
            "folder_path": "/01-requirements",
            "on_conflict": "skip",
            "preserve_folders": False,
            "target_folder_path": "/03-architecture",
            "copy_raw_blobs": True,
        },
        headers=hdr,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["imported_count"] == 1
    assert body["skipped_count"] == 0
    assert body["failed_count"] == 0
    assert body["items"][0]["target_doc_key"] == "payments_srs"
    assert body["items"][0]["folder_path"] == "/03-architecture"

    with tenant_context("ui_tgt", "main"):
        assert (
            db.fetchone(
                "SELECT doc_key FROM document_versions WHERE project_id='ui_tgt' AND doc_key='misc_notes'"
            )
            is None
        )
        dv = db.fetchone(
            "SELECT folder_path FROM document_versions WHERE project_id='ui_tgt' AND doc_key='payments_srs'"
        )
        assert dv["folder_path"] == "/03-architecture"

    # Explicit stale selected_docs[].version must fail instead of silently importing active version
    stale_res = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "ui_src",
            "target_project_id": "ui_tgt",
            "selected_docs": [{"doc_key": "payments_srs", "version": "v99"}],
            "on_conflict": "new_version",
        },
        headers=hdr,
    )
    assert stale_res.status_code == 200, stale_res.text
    stale_body = stale_res.json()
    assert stale_body["imported_count"] == 0
    assert stale_body["failed_count"] == 1
    assert stale_body["items"][0]["error"] == "requested_version_not_active"


def test_fts5_sync_active_only_superseded_cleanup_and_composite_branch(
    isolated_cross_project_env,
):
    """Active import is indexed in FTS5, superseded version removed, draft import NOT indexed, and projA:feature resolves."""
    from projectbrain.graphify_engine import doc_fts

    app = create_app()
    client = TestClient(app)
    hdr = {"Authorization": "Bearer pb_tok_admin"}
    _ensure_project("fts_src", "FTS Source")
    _ensure_project("fts_tgt", "FTS Target")

    # Feature branch doc accessed via composite project:branch with omitted source_branch
    tenant_manager.ensure_branch_schema(
        "fts_src",
        "feature",
        base_branch="main",
        author="admin",
        has_doc=True,
    )
    _upload_md(
        client,
        "fts_src",
        "feat_spec.md",
        "# Feature Spec\n\nChronos hyperspace telemetry protocol alpha.\n",
        doc_key="feat_spec",
        doc_role="srs",
        branch="feature",
    )
    _upload_md(
        client,
        "fts_src",
        "draft_spec.md",
        "# Draft Spec\n\nStealth zephyr embargo sentinel phrase.\n",
        doc_key="draft_spec",
        doc_role="srs",
        branch="feature",
    )

    # Composite source_project_id='fts_src:feature' with NO source_branch query/body field
    docs_res = client.get(
        "/sources/cross-project/documents",
        params={"source_project_id": "fts_src:feature", "target_project_id": "fts_tgt"},
        headers=hdr,
    )
    assert docs_res.status_code == 200, docs_res.text
    assert docs_res.json()["source_branch"] == "feature"
    assert {d["doc_key"] for d in docs_res.json()["documents"]} == {"feat_spec", "draft_spec"}

    # Active import -> indexed in FTS5
    imp_active = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "fts_src:feature",
            "target_project_id": "fts_tgt",
            "doc_keys": ["feat_spec"],
            "initial_status": "active",
        },
        headers=hdr,
    )
    assert imp_active.status_code == 200, imp_active.text
    assert imp_active.json()["imported_count"] == 1

    # Draft import -> MUST NOT be indexed in FTS5
    imp_draft = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "fts_src:feature",
            "target_project_id": "fts_tgt",
            "doc_keys": ["draft_spec"],
            "initial_status": "draft",
        },
        headers=hdr,
    )
    assert imp_draft.status_code == 200, imp_draft.text
    assert imp_draft.json()["imported_status"] == "draft"

    with tenant_context("fts_tgt", "main"):
        hit_active = doc_fts.search_candidate_doc_keys_or_none(
            db, "fts_tgt", "main", "Chronos hyperspace telemetry"
        )
        assert hit_active is not None
        assert "feat_spec" in hit_active

        hit_draft = doc_fts.search_candidate_doc_keys_or_none(
            db, "fts_tgt", "main", "zephyr embargo sentinel"
        )
        assert hit_draft is not None
        assert "draft_spec" not in hit_draft

    # Update feature doc to v2 and import as new_version -> old v1 removed from FTS5, v2 searchable
    _upload_md(
        client,
        "fts_src",
        "feat_spec.md",
        "# Feature Spec v2\n\nNova pulsar beacon protocol beta.\n",
        doc_key="feat_spec",
        doc_role="srs",
        branch="feature",
    )
    imp_v2 = client.post(
        "/sources/cross-project/import",
        json={
            "source_project_id": "fts_src:feature",
            "target_project_id": "fts_tgt",
            "doc_keys": ["feat_spec"],
            "on_conflict": "new_version",
            "initial_status": "active",
        },
        headers=hdr,
    )
    assert imp_v2.status_code == 200, imp_v2.text
    assert imp_v2.json()["items"][0]["target_version"] == "v2"

    with tenant_context("fts_tgt", "main"):
        hit_old = doc_fts.search_candidate_doc_keys_or_none(
            db, "fts_tgt", "main", "Chronos hyperspace telemetry"
        )
        assert hit_old is not None
        assert "feat_spec" not in hit_old

        hit_new = doc_fts.search_candidate_doc_keys_or_none(
            db, "fts_tgt", "main", "Nova pulsar beacon"
        )
        assert hit_new is not None
        assert "feat_spec" in hit_new
