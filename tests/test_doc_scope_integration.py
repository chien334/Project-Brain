"""End-to-End FastAPI Integration Tests for M9 Document-Level ACL & Working Set Scoping.

Covers:
  - `GET /sources/documents` (ACL filtering, `working_set_id`, `doc_keys`, `total_project_docs`, `authorized_docs_count`, `active_scope`)
  - `GET /sources/documents/{doc_key}/versions`, `/content`, `/download`, `/diff` (HTTP 403 enforcement)
  - `GET /sources/documents/search-history` (ACL + `working_set_id` filtering)
  - `POST /pm/search` & `POST /pm/generate-doc` (active working set, `doc_keys` intersection, `graph_matches` filtering, `active_scope`)
  - `POST /memory/search` (active working set, explicit `working_set_id`/`doc_keys`/`denied_doc_keys`, `active_scope`)
  - Legacy unauthenticated backward compatibility
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any, Dict, List, Set

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.graphify_engine import doc_governance as gov, doc_scope_engine
from projectbrain.graphify_engine.v31_contracts import register_audit_hook, reset_v31_contracts
from projectbrain.memory.hsg import invalidate_query_cache, invalidate_source_query_cache
from projectbrain.server import api as server_api
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes


@pytest.fixture(autouse=True)
def isolated_doc_scope_integration_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate Master/Project DBs, Graph DB, blob dir, and auth state per test."""
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_emb_kind = env.emb_kind
    orig_min_score = env.min_score
    orig_root_branch = env.root_branch
    orig_multi_db = env.multi_db_enabled
    orig_require_rest = getattr(env, "require_rest_auth", False)
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres

    temp_db = tmp_path / "doc_scope_integration.db"
    temp_graph_db = tmp_path / "doc_scope_integration_graph.db"
    temp_blobs = tmp_path / "doc_blobs"
    temp_blobs.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("PB_DB_PATH", str(temp_db))
    monkeypatch.setenv("OM_DB_PATH", str(temp_db))
    monkeypatch.setenv("PB_GRAPH_DB_PATH", str(temp_graph_db))
    monkeypatch.setenv("OM_GRAPH_DB_PATH", str(temp_graph_db))
    monkeypatch.setenv("PB_DOC_BLOBS_DIR", str(temp_blobs))
    monkeypatch.setenv("PB_STORE_RAW_DOC_BLOBS", "true")
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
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
    monkeypatch.setattr(env, "multi_db_enabled", True)
    monkeypatch.setattr(env, "require_rest_auth", False)

    db.conn = None
    db.is_postgres = False
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    tenant_manager.reset()
    db.connect()
    auth_routes.init_auth_system()
    server_api._client_write_rate_limiter.reset()
    reset_v31_contracts()
    register_audit_hook(gov.audit_hook)
    invalidate_query_cache()
    invalidate_source_query_cache()

    try:
        yield {"db_path": temp_db, "graph_db_path": temp_graph_db}
    finally:
        temp_conn = db.conn
        if temp_conn is not None and temp_conn is not orig_conn:
            try:
                temp_conn.close()
            except Exception:
                pass
        reset_v31_contracts()
        tenant_manager.reset()
        env.database_url = orig_db_url
        env.db_path = orig_db_path
        env.emb_kind = orig_emb_kind
        env.min_score = orig_min_score
        env.root_branch = orig_root_branch
        env.multi_db_enabled = orig_multi_db
        env.require_rest_auth = orig_require_rest
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        auth_routes._ensured_conn = None
        auth_routes._ensured_db_url = None
        invalidate_query_cache()
        invalidate_source_query_cache()


def _seed_account(
    client: TestClient,
    username: str,
    token: str,
    role: str = "collaborator",
    *,
    persona: str = "pm",
) -> Dict[str, str]:
    admin_hdr = {"Authorization": "Bearer pb_tok_admin"}
    res = client.post(
        "/auth/accounts",
        json={
            "username": username,
            "token": token,
            "role": role,
            "allowed_projects": "*",
            "allowed_tools": "*",
            "password": "StrongPassword123!",
        },
        headers=admin_hdr,
    )
    assert res.status_code == 200, res.text
    rp = client.put(
        f"/auth/personas/{username}",
        json={"primary_persona": persona, "allowed_personas": [persona]},
        headers=admin_hdr,
    )
    assert rp.status_code == 200, rp.text
    return {"Authorization": f"Bearer {token}"}


def _extract_memory_doc_keys(memories: List[Dict[str, Any]]) -> Set[str]:
    found: Set[str] = set()
    for m in memories:
        if m.get("doc_key"):
            found.add(str(m["doc_key"]))
            continue
        meta = m.get("metadata") if m.get("metadata") is not None else m.get("meta")
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except Exception:
                meta = {}
        if isinstance(meta, dict) and meta.get("doc_key"):
            found.add(str(meta["doc_key"]))
    return found


def _extract_graph_doc_keys(graph_nodes: List[Dict[str, Any]]) -> Set[str]:
    found: Set[str] = set()
    for node in graph_nodes:
        nid = str(node.get("id") or "")
        src_file = str(node.get("source_file") or "")
        if nid.startswith("shared_doc::"):
            parts = nid.split("::")
            if len(parts) >= 2:
                found.add(parts[1])
        elif src_file.endswith(".md"):
            found.add(Path(src_file).stem)
    return found


def test_m9_doc_acl_and_working_set_end_to_end():
    app = create_app()
    client = TestClient(app)

    admin_hdr = {"Authorization": "Bearer pb_tok_admin"}
    user_a_hdr = _seed_account(client, "user_a", "pb_tok_user_a", "collaborator", persona="pm")
    proj = "proj_m9_e2e"

    # Deterministic local RAG for PM endpoints
    r_ai = client.put("/pm/ai-settings", json={"provider": "local_rag"}, headers=admin_hdr)
    assert r_ai.status_code == 200, r_ai.text

    # 1. Seed 10 docs (pay_1..pay_5, hr_1..hr_5) as admin so user_a is NOT creator/owner
    all_keys = [f"pay_{i}" for i in range(1, 6)] + [f"hr_{i}" for i in range(1, 6)]
    for dk in all_keys:
        domain_label = "Payments" if dk.startswith("pay_") else "HR Confidential"
        md = (
            f"# {domain_label} Specification {dk}\n\n"
            f"SharedMarkerM9Scope covers {dk} policy and procedures.\n\n"
            f"## Details\nUniqueMarker_{dk.upper()} applies strictly to {dk}.\n"
        )
        r_up = client.post(
            "/sources/upload",
            data={
                "project_id": proj,
                "branch": "main",
                "doc_key": dk,
                "folder_path": "/pay" if dk.startswith("pay_") else "/hr",
                "doc_role": "spec",
            },
            files={"file": (f"{dk}.md", io.BytesIO(md.encode("utf-8")), "text/markdown")},
            headers=admin_hdr,
        )
        assert r_up.status_code == 200, r_up.text

    # Enforce document-level ACL & grant User A access ONLY to pay_1..pay_5
    gov.upsert_governance_policy(proj, enforce_doc_acl=True, actor_username="admin")
    for i in range(1, 6):
        doc_scope_engine.grant_document_access(
            proj,
            subject_type="username",
            subject_value="user_a",
            target_type="doc_key",
            target_value=f"pay_{i}",
            effect="allow",
            access_level="read",
            granted_by_username="admin",
        )

    # 2. GET /sources/documents returns ONLY pay_1..pay_5 (authorized_docs_count == 5, total_project_docs == 10)
    r_list = client.get("/sources/documents", params={"project_id": proj}, headers=user_a_hdr)
    assert r_list.status_code == 200, r_list.text
    list_body = r_list.json()
    listed_keys = {d["doc_key"] for d in list_body["documents"]}
    assert listed_keys == {"pay_1", "pay_2", "pay_3", "pay_4", "pay_5"}
    assert list_body["total"] == 5
    assert list_body["authorized_docs_count"] == 5
    assert list_body["total_project_docs"] == 10
    assert list_body["active_scope"] is not None
    assert sorted(list_body["active_scope"]["allowed_doc_keys"]) == [
        "pay_1",
        "pay_2",
        "pay_3",
        "pay_4",
        "pay_5",
    ]

    # Also test GET /sources/documents with explicit doc_keys intersecting ACL (hr_1 stripped)
    r_list_param = client.get(
        "/sources/documents",
        params={"project_id": proj, "doc_keys": "hr_1,pay_1,pay_2"},
        headers=user_a_hdr,
    )
    assert r_list_param.status_code == 200, r_list_param.text
    assert {d["doc_key"] for d in r_list_param.json()["documents"]} == {"pay_1", "pay_2"}
    assert r_list_param.json()["active_scope"]["revoked_count"] == 1

    # 3. GET /sources/documents/hr_1/... returns 403 Forbidden for User A; pay_1 returns 200
    r_hr_content = client.get(
        "/sources/documents/hr_1/versions/v1/content",
        params={"project_id": proj},
        headers=user_a_hdr,
    )
    assert r_hr_content.status_code == 403
    assert "Permission denied: You do not have access to this document." in r_hr_content.json()["detail"]

    r_hr_versions = client.get(
        "/sources/documents/hr_1/versions",
        params={"project_id": proj},
        headers=user_a_hdr,
    )
    assert r_hr_versions.status_code == 403

    r_hr_dl = client.get(
        "/sources/documents/hr_1/versions/v1/download",
        params={"project_id": proj, "format": "md"},
        headers=user_a_hdr,
    )
    assert r_hr_dl.status_code == 403

    r_hr_diff = client.get(
        "/sources/documents/hr_1/diff",
        params={"project_id": proj, "from_version": "v1", "to_version": "v1"},
        headers=user_a_hdr,
    )
    assert r_hr_diff.status_code == 403

    r_pay_content = client.get(
        "/sources/documents/pay_1/versions/v1/content",
        params={"project_id": proj},
        headers=user_a_hdr,
    )
    assert r_pay_content.status_code == 200, r_pay_content.text

    # Search history filters out hr_1..hr_5 for User A
    r_hist = client.get(
        "/sources/documents/search-history",
        params={"project_id": proj, "q": "SharedMarkerM9Scope", "limit": 50},
        headers=user_a_hdr,
    )
    assert r_hist.status_code == 200, r_hist.text
    hist_keys = {h["doc_key"] for h in r_hist.json()["hits"]}
    assert hist_keys == {"pay_1", "pay_2", "pay_3", "pay_4", "pay_5"}

    # 4. User A creates & activates Working Set "Focus Pay 1-2" (doc_keys=["pay_1", "pay_2"])
    ws = doc_scope_engine.create_working_set(
        proj,
        "Focus Pay 1-2",
        owner_username="user_a",
        role="collaborator",
        persona="pm",
        doc_keys=["pay_1", "pay_2"],
        activate=True,
    )
    ws_id = ws["id"]
    assert ws["is_active"] is True

    # GET /sources/documents with working_set_id filters to pay_1, pay_2
    r_list_ws = client.get(
        "/sources/documents",
        params={"project_id": proj, "working_set_id": ws_id},
        headers=user_a_hdr,
    )
    assert r_list_ws.status_code == 200, r_list_ws.text
    assert {d["doc_key"] for d in r_list_ws.json()["documents"]} == {"pay_1", "pay_2"}

    # GET /sources/documents/search-history with working_set_id filters to pay_1, pay_2
    r_hist_ws = client.get(
        "/sources/documents/search-history",
        params={"project_id": proj, "q": "SharedMarkerM9Scope", "working_set_id": ws_id},
        headers=user_a_hdr,
    )
    assert r_hist_ws.status_code == 200, r_hist_ws.text
    assert {h["doc_key"] for h in r_hist_ws.json()["hits"]} == {"pay_1", "pay_2"}

    # 5a. POST /pm/search returns matches STRICTLY from pay_1 / pay_2 and includes active_scope
    r_pm_search = client.post(
        "/pm/search",
        json={"query": "SharedMarkerM9Scope", "project_id": proj, "limit": 20},
        headers=user_a_hdr,
    )
    assert r_pm_search.status_code == 200, r_pm_search.text
    pm_s_body = r_pm_search.json()
    assert "active_scope" in pm_s_body
    assert pm_s_body["active_scope"]["working_set_id"] == ws_id
    assert pm_s_body["active_scope"]["working_set_name"] == "Focus Pay 1-2"
    assert sorted(pm_s_body["active_scope"]["allowed_doc_keys"]) == ["pay_1", "pay_2"]

    pm_mem_keys = _extract_memory_doc_keys(pm_s_body["source_memories"])
    assert pm_mem_keys <= {"pay_1", "pay_2"}
    assert len(pm_mem_keys) >= 1
    pm_graph_keys = _extract_graph_doc_keys(pm_s_body["graph_matches"])
    assert pm_graph_keys <= {"pay_1", "pay_2"}

    # 5b. POST /pm/generate-doc returns matches STRICTLY from pay_1 / pay_2 and includes active_scope
    r_pm_doc = client.post(
        "/pm/generate-doc",
        json={"prompt": "SharedMarkerM9Scope", "project_id": proj, "doc_type": "prd"},
        headers=user_a_hdr,
    )
    assert r_pm_doc.status_code == 200, r_pm_doc.text
    pm_d_body = r_pm_doc.json()
    assert "active_scope" in pm_d_body
    assert pm_d_body["active_scope"]["working_set_id"] == ws_id
    assert sorted(pm_d_body["active_scope"]["allowed_doc_keys"]) == ["pay_1", "pay_2"]

    doc_mem_keys = _extract_memory_doc_keys(pm_d_body["source_memories"])
    assert doc_mem_keys <= {"pay_1", "pay_2"}
    assert len(doc_mem_keys) >= 1
    doc_graph_keys = _extract_graph_doc_keys(pm_d_body["graph_matches"])
    assert doc_graph_keys <= {"pay_1", "pay_2"}
    for forbidden in ("PAY_3", "PAY_4", "PAY_5", "HR_1", "HR_2", "HR_3", "HR_4", "HR_5"):
        assert f"UniqueMarker_{forbidden}" not in pm_d_body["document"]

    # 5c. POST /memory/search returns matches STRICTLY from pay_1 / pay_2 and includes active_scope
    r_mem_search = client.post(
        "/memory/search",
        json={"query": "SharedMarkerM9Scope", "user_id": proj, "limit": 20},
        headers=user_a_hdr,
    )
    assert r_mem_search.status_code == 200, r_mem_search.text
    mem_body = r_mem_search.json()
    assert "active_scope" in mem_body
    assert mem_body["active_scope"]["working_set_id"] == ws_id
    assert sorted(mem_body["active_scope"]["allowed_doc_keys"]) == ["pay_1", "pay_2"]

    mem_res_keys = _extract_memory_doc_keys(mem_body["results"])
    assert mem_res_keys <= {"pay_1", "pay_2"}
    assert len(mem_res_keys) >= 1

    # Opting out of active working set on /memory/search expands to User A's full ACL (pay_1..pay_5) but NEVER hr_1..hr_5
    r_mem_no_ws = client.post(
        "/memory/search",
        json={
            "query": "SharedMarkerM9Scope",
            "user_id": proj,
            "limit": 20,
            "use_active_working_set": False,
        },
        headers=user_a_hdr,
    )
    assert r_mem_no_ws.status_code == 200, r_mem_no_ws.text
    mem_no_ws_keys = _extract_memory_doc_keys(r_mem_no_ws.json()["results"])
    assert mem_no_ws_keys <= {"pay_1", "pay_2", "pay_3", "pay_4", "pay_5"}
    assert not (mem_no_ws_keys & {"hr_1", "hr_2", "hr_3", "hr_4", "hr_5"})

    # 6. User A manually tries POST /pm/search with doc_keys=["hr_1", "pay_1"]
    # -> server-side intersection strips hr_1 (revoked_count == 1) and searches strictly on ["pay_1"]
    r_tamper = client.post(
        "/pm/search",
        json={
            "query": "SharedMarkerM9Scope",
            "project_id": proj,
            "limit": 20,
            "doc_keys": ["hr_1", "pay_1"],
        },
        headers=user_a_hdr,
    )
    assert r_tamper.status_code == 200, r_tamper.text
    tamper_body = r_tamper.json()
    scope_t = tamper_body["active_scope"]
    assert scope_t["revoked_count"] == 1
    assert scope_t["revoked_or_unauthorized_doc_keys"] == ["hr_1"]
    assert scope_t["allowed_doc_keys"] == ["pay_1"]
    tamper_mem_keys = _extract_memory_doc_keys(tamper_body["source_memories"])
    assert tamper_mem_keys == {"pay_1"}
    tamper_graph_keys = _extract_graph_doc_keys(tamper_body["graph_matches"])
    assert tamper_graph_keys <= {"pay_1"}


def test_legacy_unauthenticated_backward_compatibility_and_denied_doc_keys():
    app = create_app()
    client = TestClient(app)
    admin_hdr = {"Authorization": "Bearer pb_tok_admin"}
    client.put("/pm/ai-settings", json={"provider": "local_rag"}, headers=admin_hdr)

    proj = "proj_m9_legacy"
    for dk in ("doc_alpha", "doc_beta"):
        md = f"# {dk}\nLegacyCompatMarker in {dk}.\n"
        r = client.post(
            "/sources/upload",
            data={"project_id": proj, "branch": "main", "doc_key": dk},
            files={"file": (f"{dk}.md", io.BytesIO(md.encode("utf-8")), "text/markdown")},
        )
        assert r.status_code == 200, r.text

    # Unauthenticated with zero ACL rules & no working set -> unrestricted
    r_docs = client.get("/sources/documents", params={"project_id": proj})
    assert r_docs.status_code == 200
    assert {d["doc_key"] for d in r_docs.json()["documents"]} == {"doc_alpha", "doc_beta"}
    assert r_docs.json()["total_project_docs"] == 2
    assert r_docs.json()["authorized_docs_count"] == 2

    r_pm = client.post(
        "/pm/search",
        json={"query": "LegacyCompatMarker", "project_id": proj, "limit": 10},
    )
    assert r_pm.status_code == 200, r_pm.text
    assert r_pm.json()["active_scope"]["allowed_doc_keys"] is None
    assert _extract_memory_doc_keys(r_pm.json()["source_memories"]) == {"doc_alpha", "doc_beta"}

    r_mem = client.post(
        "/memory/search",
        json={"query": "LegacyCompatMarker", "user_id": proj, "limit": 10},
    )
    assert r_mem.status_code == 200, r_mem.text
    assert _extract_memory_doc_keys(r_mem.json()["results"]) == {"doc_alpha", "doc_beta"}

    # Explicit denied_doc_keys on /memory/search excludes doc_beta
    r_mem_deny = client.post(
        "/memory/search",
        json={
            "query": "LegacyCompatMarker",
            "user_id": proj,
            "limit": 10,
            "denied_doc_keys": ["doc_beta"],
        },
    )
    assert r_mem_deny.status_code == 200, r_mem_deny.text
    assert _extract_memory_doc_keys(r_mem_deny.json()["results"]) == {"doc_alpha"}


def test_m9_graph_node_filtering_explicit_working_set_and_404_errors(
    monkeypatch: pytest.MonkeyPatch,
):
    from projectbrain.server.routes import pm as pm_routes

    app = create_app()
    client = TestClient(app)
    admin_hdr = {"Authorization": "Bearer pb_tok_admin"}
    user_a_hdr = _seed_account(client, "user_g", "pb_tok_user_g", "collaborator", persona="pm")
    client.put("/pm/ai-settings", json={"provider": "local_rag"}, headers=admin_hdr)

    proj = "proj_m9_graph"
    for dk in ("pay_1", "pay_2", "hr_1"):
        md = f"# {dk}\nGraphScopeToken in {dk}.\n"
        r = client.post(
            "/sources/upload",
            data={"project_id": proj, "branch": "main", "doc_key": dk},
            files={"file": (f"{dk}.md", io.BytesIO(md.encode("utf-8")), "text/markdown")},
            headers=admin_hdr,
        )
        assert r.status_code == 200, r.text

    gov.upsert_governance_policy(proj, enforce_doc_acl=True, actor_username="admin")
    for dk in ("pay_1", "pay_2"):
        doc_scope_engine.grant_document_access(
            proj,
            subject_type="username",
            subject_value="user_g",
            target_type="doc_key",
            target_value=dk,
            effect="allow",
            granted_by_username="admin",
        )

    ws = doc_scope_engine.create_working_set(
        proj,
        "Pay 1 Only",
        owner_username="user_g",
        role="collaborator",
        persona="pm",
        doc_keys=["pay_1"],
        activate=False,
    )

    # Mock lookup_project_graph_matches to return pay_1, pay_2, hr_1, shared_doc::hr_1, and a pure code node
    def _fake_graph_matches(*args, **kwargs):
        return [
            {
                "id": "doc_pay_1",
                "label": "pay_1.md",
                "kind": "document",
                "source_file": "pay_1.md",
                "source_id": "__default__",
                "branch": "main",
                "scope": "source",
            },
            {
                "id": "doc_pay_2",
                "label": "pay_2.md",
                "kind": "document",
                "source_file": "pay_2.md",
                "source_id": "__default__",
                "branch": "main",
                "scope": "source",
            },
            {
                "id": "doc_hr_1",
                "label": "hr_1.md",
                "kind": "document",
                "source_file": "hr_1.md",
                "source_id": "__default__",
                "branch": "main",
                "scope": "source",
            },
            {
                "id": "shared_doc::hr_1::u0",
                "label": "HR Secret",
                "kind": "shared_doc",
                "source_file": "hr_1.md",
                "source_id": "__shared__",
                "branch": "main",
                "scope": "project_shared",
            },
            {
                "id": "src/payments.py::process_pay",
                "label": "process_pay",
                "kind": "function",
                "source_file": "src/payments.py",
                "source_id": "__default__",
                "branch": "main",
                "scope": "source",
            },
        ]

    monkeypatch.setattr(pm_routes, "lookup_project_graph_matches", _fake_graph_matches)

    # Explicit working_set_id (even when not activated) scopes both memories and graph_matches strictly to pay_1
    r_pm = client.post(
        "/pm/search",
        json={
            "query": "GraphScopeToken",
            "project_id": proj,
            "working_set_id": ws["id"],
            "use_active_working_set": False,
        },
        headers=user_a_hdr,
    )
    assert r_pm.status_code == 200, r_pm.text
    body = r_pm.json()
    assert body["active_scope"]["working_set_id"] == ws["id"]
    assert body["active_scope"]["allowed_doc_keys"] == ["pay_1"]
    assert _extract_memory_doc_keys(body["source_memories"]) == {"pay_1"}
    matched_node_ids = {n["id"] for n in body["graph_matches"]}
    assert matched_node_ids == {"doc_pay_1", "src/payments.py::process_pay"}

    # Explicit working_set_id on /memory/search
    r_mem = client.post(
        "/memory/search",
        json={
            "query": "GraphScopeToken",
            "user_id": proj,
            "working_set_id": ws["id"],
        },
        headers=user_a_hdr,
    )
    assert r_mem.status_code == 200, r_mem.text
    assert r_mem.json()["active_scope"]["allowed_doc_keys"] == ["pay_1"]
    assert _extract_memory_doc_keys(r_mem.json()["results"]) == {"pay_1"}

    # Nonexistent working_set_id -> 404 across endpoints
    assert (
        client.get(
            "/sources/documents",
            params={"project_id": proj, "working_set_id": "ws_does_not_exist"},
            headers=user_a_hdr,
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/pm/search",
            json={"query": "GraphScopeToken", "project_id": proj, "working_set_id": "ws_does_not_exist"},
            headers=user_a_hdr,
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/memory/search",
            json={"query": "GraphScopeToken", "user_id": proj, "working_set_id": "ws_does_not_exist"},
            headers=user_a_hdr,
        ).status_code
        == 404
    )
