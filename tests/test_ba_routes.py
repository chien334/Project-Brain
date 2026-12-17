"""Integration & Security Test Suite for TASK-V31-14: M4 BA REST Routes."""

from __future__ import annotations

import hashlib
import io
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import openpyxl
import pytest
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db, ensure_doc_versioning_tables
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.graphify_engine import ba_rtm
from projectbrain.graphify_engine.v31_contracts import (
    UATStatusProvider,
    register_uat_status_provider,
    reset_v31_contracts,
)
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes


@pytest.fixture(autouse=True)
def isolated_ba_routes_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres
    orig_multi_db = getattr(env, "multi_db_enabled", True)
    orig_require_rest = getattr(env, "require_rest_auth", False)

    env_keys = (
        "PB_DB_PATH",
        "OM_DB_PATH",
        "PB_MULTI_DB_ENABLED",
        "PB_REQUIRE_REST_AUTH",
        "PB_READ_ONLY",
        "OM_READ_ONLY",
    )
    orig_env = {k: os.environ.get(k) for k in env_keys}

    master_db = tmp_path / "ba_routes_master.sqlite"
    monkeypatch.setenv("PB_DB_PATH", str(master_db))
    monkeypatch.setenv("OM_DB_PATH", str(master_db))
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.delenv("PB_READ_ONLY", raising=False)
    monkeypatch.delenv("OM_READ_ONLY", raising=False)

    monkeypatch.setattr(env, "database_url", f"sqlite:///{master_db}")
    monkeypatch.setattr(env, "db_path", str(master_db))
    monkeypatch.setattr(env, "multi_db_enabled", True)
    monkeypatch.setattr(env, "require_rest_auth", False)

    if db.conn is not None:
        try:
            db.conn.close()
        except Exception:
            pass
    db.conn = None
    db.is_postgres = False
    tenant_manager.reset()
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    reset_v31_contracts()
    db.connect()
    auth_routes.init_auth_system()

    try:
        yield master_db
    finally:
        reset_v31_contracts()
        temp_conn = db.conn
        if temp_conn is not None and temp_conn is not orig_conn:
            try:
                temp_conn.close()
            except Exception:
                pass
        tenant_manager.reset()
        env.database_url = orig_db_url
        env.db_path = orig_db_path
        env.multi_db_enabled = orig_multi_db
        env.require_rest_auth = orig_require_rest
        for key, prev_val in orig_env.items():
            if prev_val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev_val
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        auth_routes._ensured_conn = None
        auth_routes._ensured_db_url = None


def _seed_doc_with_units(
    project_id: str,
    doc_key: str,
    version: str,
    units: List[Dict[str, str]],
    *,
    branch: str = "main",
    source_id: str = "__default__",
    scope: str = "source",
    doc_role: str = "spec",
    status: str = "active",
    approval_status: str = "approved",
    filename: Optional[str] = None,
) -> List[Dict[str, Any]]:
    ctx_src = None if source_id in ("__default__", "__shared__") else source_id
    now_ms = int(time.time() * 1000)
    full_text = "\n\n".join(u["markdown_text"] for u in units)
    file_sha = hashlib.sha256(full_text.encode("utf-8")).hexdigest()
    seeded_units: List[Dict[str, Any]] = []

    with tenant_context(project_id, branch, source_id=ctx_src):
        ensure_doc_versioning_tables()
        db.execute(
            """
            INSERT INTO document_versions (
                id, project_id, branch, doc_key, version, filename, file_sha256,
                total_units, status, created_at, source_id, scope, doc_role,
                title, author, created_by_username, approval_status, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"dv_{uuid.uuid4().hex[:16]}",
                project_id,
                branch,
                doc_key,
                version,
                filename or f"{doc_key}.md",
                file_sha,
                len(units),
                status,
                now_ms,
                source_id,
                scope,
                doc_role,
                doc_key.upper(),
                "ba_alice",
                "ba_alice",
                approval_status,
                now_ms,
            ),
        )
        for idx, u in enumerate(units):
            md = u["markdown_text"]
            u_sha = hashlib.sha256(md.encode("utf-8")).hexdigest()
            u_id = f"du_{uuid.uuid4().hex[:16]}"
            db.execute(
                """
                INSERT INTO document_units (
                    id, project_id, branch, doc_key, version, unit_index, unit_type,
                    unit_title, unit_sha256, markdown_text, memory_ids_json,
                    source_id, scope, doc_role
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    u_id,
                    project_id,
                    branch,
                    doc_key,
                    version,
                    idx,
                    u.get("unit_type", "section"),
                    u.get("unit_title", f"Section {idx}"),
                    u_sha,
                    md,
                    "[]",
                    source_id,
                    scope,
                    doc_role,
                ),
            )
            seeded_units.append(
                {
                    "id": u_id,
                    "unit_index": idx,
                    "unit_title": u.get("unit_title", f"Section {idx}"),
                    "unit_sha256": u_sha,
                    "markdown_text": md,
                }
            )
        db.commit()
    return seeded_units


def _seed_user(
    client: TestClient,
    username: str,
    token: str,
    role: str,
    *,
    allowed_projects: str = "*",
) -> None:
    res = client.post(
        "/auth/accounts",
        json={
            "username": username,
            "token": token,
            "role": role,
            "allowed_projects": allowed_projects,
            "password": "StrongPassword123!",
        },
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert res.status_code == 200, res.text


# ---------------------------------------------------------------------------
# 1. Router Auto-Mount, CRUD, Revisions & Link-Preserving Re-anchor (AC-BA-01)
# ---------------------------------------------------------------------------


def test_ba_routes_mounted_crud_revisions_links_and_reanchor() -> None:
    app = create_app()
    mounted_paths = {getattr(r, "path", "") for r in app.routes}
    for expected in (
        "/ba/requirements",
        "/ba/requirements/{req_id}",
        "/ba/requirements/{req_id}/revisions",
        "/ba/requirements/{req_id}/reanchor",
        "/ba/requirements/{req_id}/links",
        "/ba/requirements/extract-from-doc",
        "/ba/rtm",
        "/ba/rtm/export.xlsx",
        "/sources/documents/{doc_key}/impact",
    ):
        assert expected in mounted_paths, f"Expected route {expected} to be mounted"

    client = TestClient(app)

    # Create requirement -> rev 1
    r_create = client.post(
        "/ba/requirements",
        json={
            "project_id": "proj-ba-api",
            "req_code": "REQ-PAY-101",
            "title": "Validate idempotency key on payment submit",
            "description": "Reject duplicate payment requests.",
            "branch": "main",
            "doc_key": "payment_srs",
            "doc_version": "v1",
            "unit_index": 1,
            "unit_sha256": "sha_v1_u1",
            "gherkin_ac": "Given duplicate key\nWhen POST /v1/payments\nThen return 409",
            "priority": "P0",
            "status": "approved",
        },
    )
    assert r_create.status_code == 200, r_create.text
    created = r_create.json()
    req_id = created["id"]
    assert created["req_code"] == "REQ-PAY-101"
    assert created["revision_no"] == 1
    assert len(created["revisions"]) == 1

    # Duplicate req_code -> 409 Conflict
    r_dup = client.post(
        "/ba/requirements",
        json={
            "project_id": "proj-ba-api",
            "req_code": "REQ-PAY-101",
            "title": "Duplicate",
            "branch": "main",
        },
    )
    assert r_dup.status_code == 409

    # Add links (code_symbol, api_route, test_intent)
    for t_type, t_ref in (
        ("code_symbol", "src/payments.py::submit_payment"),
        ("api_route", "POST /v1/payments"),
        ("test_intent", "tests/test_payments.py::test_idempotency"),
    ):
        r_lnk = client.post(
            f"/ba/requirements/{req_id}/links",
            json={
                "project_id": "proj-ba-api",
                "target_type": t_type,
                "target_ref": t_ref,
                "target_source_id": "backend-api",
                "target_branch": "main",
                "link_confidence": 0.95,
            },
        )
        assert r_lnk.status_code == 200, r_lnk.text

    # List with filters & include_links
    r_list = client.get(
        "/ba/requirements",
        params={
            "project_id": "proj-ba-api",
            "branch": "main",
            "doc_key": "payment_srs",
            "priority": "P0",
            "q": "idempotency",
            "include_links": "true",
        },
    )
    assert r_list.status_code == 200, r_list.text
    assert r_list.json()["total"] == 1
    assert len(r_list.json()["requirements"][0]["links"]) == 3

    # PATCH requires project_id (missing -> 400)
    r_patch_missing = client.patch(f"/ba/requirements/{req_id}", json={"title": "No project"})
    assert r_patch_missing.status_code == 400

    # PATCH updates requirement & creates revision 2
    r_patch = client.patch(
        f"/ba/requirements/{req_id}",
        json={
            "project_id": "proj-ba-api",
            "title": "Validate idempotency key and currency",
            "change_reason": "Added currency check",
        },
    )
    assert r_patch.status_code == 200, r_patch.text
    assert r_patch.json()["revision_no"] == 2

    # GET single & GET revisions
    r_get = client.get(f"/ba/requirements/{req_id}", params={"project_id": "proj-ba-api"})
    assert r_get.status_code == 200
    assert r_get.json()["title"] == "Validate idempotency key and currency"

    # Cross-tenant isolation -> 404
    assert client.get(f"/ba/requirements/{req_id}", params={"project_id": "other-proj"}).status_code == 404

    r_revs = client.get(f"/ba/requirements/{req_id}/revisions", params={"project_id": "proj-ba-api"})
    assert r_revs.status_code == 200
    assert len(r_revs.json()["revisions"]) == 2
    assert r_revs.json()["revisions"][1]["change_reason"] == "Added currency check"

    # Re-anchor to v2 -> revision 3 AND preserves all 3 links!
    r_reanchor = client.post(
        f"/ba/requirements/{req_id}/reanchor",
        json={
            "project_id": "proj-ba-api",
            "new_doc_version": "v2",
            "new_unit_index": 3,
            "new_unit_sha256": "sha_v2_u3",
            "superseded_by": None,
            "change_reason": "Moved to section 3 in v2",
        },
    )
    assert r_reanchor.status_code == 200, r_reanchor.text
    reanchored = r_reanchor.json()
    assert reanchored["doc_version"] == "v2"
    assert reanchored["unit_index"] == 3
    assert reanchored["unit_sha256"] == "sha_v2_u3"
    assert reanchored["revision_no"] == 3
    assert reanchored["preserved_links_count"] == 3
    assert {lk["target_ref"] for lk in reanchored["links"]} == {
        "src/payments.py::submit_payment",
        "POST /v1/payments",
        "tests/test_payments.py::test_idempotency",
    }

    # Delete scoped to project_id
    r_del = client.delete(f"/ba/requirements/{req_id}", params={"project_id": "proj-ba-api"})
    assert r_del.status_code == 200
    assert r_del.json()["status"] == "deleted"
    assert client.get(f"/ba/requirements/{req_id}", params={"project_id": "proj-ba-api"}).status_code == 404


# ---------------------------------------------------------------------------
# 2. Extract From Doc (EN/VI/JA)
# ---------------------------------------------------------------------------


def test_ba_extract_from_doc_multilingual() -> None:
    units = [
        {
            "unit_title": "Auth EN",
            "markdown_text": (
                "REQ-AUTH-01: Gateway shall reject expired JWT tokens.\n\n"
                "Scenario: Expired JWT\n"
                "  Given an expired bearer token\n"
                "  When GET /v1/me is called\n"
                "  Then return 401"
            ),
        },
        {
            "unit_title": "Thanh toán VI",
            "markdown_text": (
                "Kịch bản: Hoàn tiền tự động\n"
                "  Cho đơn hàng đã thanh toán\n"
                "  Khi khách hàng hủy trong 24h\n"
                "  Thì hệ thống phải hoàn tiền"
            ),
        },
        {
            "unit_title": "セッション JA",
            "markdown_text": (
                "シナリオ: タイムアウト\n"
                "  前提 30分間操作なし\n"
                "  もし APIを呼び出す\n"
                "  ならば 401を返す"
            ),
        },
    ]
    _seed_doc_with_units("proj-ext", "multi_spec", "v1", units, branch="main")

    client = TestClient(create_app())
    res = client.post(
        "/ba/requirements/extract-from-doc",
        json={
            "project_id": "proj-ext",
            "doc_key": "multi_spec",
            "version": "v1",
            "branch": "main",
        },
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["provider_used"] == "deterministic_offline"
    assert data["extracted_count"] >= 4
    gherkin_list = [r["gherkin_ac"] for r in data["requirements"] if r.get("gherkin_ac")]
    assert any("Given" in g for g in gherkin_list)
    assert any("Cho" in g and "Thì" in g for g in gherkin_list)
    assert any("前提" in g and "ならば" in g for g in gherkin_list)

    # Validation guard on invalid doc_key / version
    assert (
        client.post(
            "/ba/requirements/extract-from-doc",
            json={"project_id": "proj-ext", "doc_key": "../bad", "version": "v1"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/ba/requirements/extract-from-doc",
            json={"project_id": "proj-ext", "doc_key": "multi_spec", "version": "bad-ver"},
        ).status_code
        == 400
    )


# ---------------------------------------------------------------------------
# 3. Interactive RTM Filters & Formula-Safe XLSX Download (AC-BA-02)
# ---------------------------------------------------------------------------


def test_ba_rtm_filters_and_xlsx_download_headers_and_formula_neutralization() -> None:
    v1_units = [
        {"unit_title": "Sec 0", "markdown_text": "Old v1 rule"},
        {"unit_title": "Sec 1", "markdown_text": "Stable rule"},
    ]
    v2_units = [
        {"unit_title": "Sec 0", "markdown_text": "Changed v2 rule"},
        {"unit_title": "Sec 1", "markdown_text": "Stable rule"},
    ]
    seeded_v1 = _seed_doc_with_units("proj-rtm-api", "core_srs", "v1", v1_units, status="superseded")
    seeded_v2 = _seed_doc_with_units("proj-rtm-api", "core_srs", "v2", v2_units, status="active")

    client = TestClient(create_app())

    # 1. Covered (code link + UAT pass via UATStatusProvider)
    r_cov = client.post(
        "/ba/requirements",
        json={
            "project_id": "proj-rtm-api",
            "req_code": "REQ-COV-1",
            "title": "Covered requirement",
            "doc_key": "core_srs",
            "doc_version": "v2",
            "unit_index": 1,
            "unit_sha256": seeded_v2[1]["unit_sha256"],
            "priority": "P0",
            "status": "verified",
        },
    ).json()
    client.post(
        f"/ba/requirements/{r_cov['id']}/links",
        json={"project_id": "proj-rtm-api", "target_type": "code_symbol", "target_ref": "app/a.py::fn"},
    )

    # 2. Orphan with formula-injection payloads (=, +, -, @)
    r_orp = client.post(
        "/ba/requirements",
        json={
            "project_id": "proj-rtm-api",
            "req_code": "=CMD|' /C calc'!A0",
            "title": "+SUM(1,2) Evil formula",
            "gherkin_ac": "@EXEC(evil)",
            "doc_key": "core_srs",
            "doc_version": "v2",
            "unit_index": 1,
            "unit_sha256": seeded_v2[1]["unit_sha256"],
            "priority": "P1",
            "status": "draft",
        },
    ).json()

    # 3. Untested
    r_unt = client.post(
        "/ba/requirements",
        json={
            "project_id": "proj-rtm-api",
            "req_code": "REQ-UNT-3",
            "title": "-1+1 Untested",
            "doc_key": "core_srs",
            "doc_version": "v2",
            "unit_index": 1,
            "unit_sha256": seeded_v2[1]["unit_sha256"],
            "priority": "P1",
            "status": "implemented",
        },
    ).json()
    client.post(
        f"/ba/requirements/{r_unt['id']}/links",
        json={"project_id": "proj-rtm-api", "target_type": "api_route", "target_ref": "GET /v1/a"},
    )

    # 4. Drifted
    r_drf = client.post(
        "/ba/requirements",
        json={
            "project_id": "proj-rtm-api",
            "req_code": "REQ-DRF-4",
            "title": "Drifted req",
            "doc_key": "core_srs",
            "doc_version": "v1",
            "unit_index": 0,
            "unit_sha256": seeded_v1[0]["unit_sha256"],
            "priority": "P0",
            "status": "approved",
        },
    ).json()
    client.post(
        f"/ba/requirements/{r_drf['id']}/links",
        json={"project_id": "proj-rtm-api", "target_type": "code_symbol", "target_ref": "app/b.py::fn"},
    )
    client.post(
        f"/ba/requirements/{r_drf['id']}/links",
        json={"project_id": "proj-rtm-api", "target_type": "test_intent", "target_ref": "tests/test_b.py::t"},
    )

    class StubUATProvider(UATStatusProvider):
        def get_requirement_uat_summary(
            self, *, project_id: str, branch: str = "main", requirement_ids: Optional[List[str]] = None
        ) -> Dict[str, Dict[str, Any]]:
            return {
                r_cov["id"]: {
                    "latest_status": "pass",
                    "pass_count": 1,
                    "fail_count": 0,
                    "blocked_count": 0,
                    "total_count": 1,
                }
            }

        def get_release_uat_metrics(
            self, *, project_id: str, release_tag: Optional[str] = None, branch: str = "main"
        ) -> Dict[str, Any]:
            return {"p0_pass_rate": 100.0}

    register_uat_status_provider(StubUATProvider())

    # RTM summary & filter_mode checks
    res_all = client.get("/ba/rtm", params={"project_id": "proj-rtm-api", "branch": "main"})
    assert res_all.status_code == 200, res_all.text
    body = res_all.json()
    assert body["summary"]["total"] == 4
    assert body["summary"]["covered"] == 1
    assert body["summary"]["orphan"] == 1
    assert body["summary"]["untested"] == 1
    assert body["summary"]["drifted"] == 1

    for mode, expected_id in (
        ("covered", r_cov["id"]),
        ("orphan", r_orp["id"]),
        ("untested", r_unt["id"]),
        ("drifted", r_drf["id"]),
        ("unapproved", r_orp["id"]),
    ):
        f_res = client.get(
            "/ba/rtm",
            params={"project_id": "proj-rtm-api", "branch": "main", "filter_mode": mode},
        )
        assert f_res.status_code == 200
        assert f_res.json()["total"] == 1
        assert f_res.json()["rows"][0]["id"] == expected_id

    # XLSX download headers & formula neutralization
    xlsx_res = client.get("/ba/rtm/export.xlsx", params={"project_id": "proj-rtm-api", "branch": "main"})
    assert xlsx_res.status_code == 200, xlsx_res.text
    assert xlsx_res.headers.get("content-disposition") == 'attachment; filename="rtm_proj-rtm-api.xlsx"'
    assert xlsx_res.headers.get("x-content-type-options") == "nosniff"
    assert xlsx_res.headers.get("content-security-policy") == "sandbox"

    wb = openpyxl.load_workbook(io.BytesIO(xlsx_res.content))
    assert len(wb.sheetnames) >= 2
    ws_matrix = wb["RTM_Matrix"]
    cells = [
        str(c.value)
        for row in ws_matrix.iter_rows(min_row=2)
        for c in row
        if c.value is not None
    ]
    assert "'=CMD|' /C calc'!A0" in cells
    assert "'+SUM(1,2) Evil formula" in cells
    assert "'-1+1 Untested" in cells
    assert "'@EXEC(evil)" in cells


# ---------------------------------------------------------------------------
# 4. Document Version Impact Endpoint & OpenAPI Breaking Changes (AC-BA-04)
# ---------------------------------------------------------------------------


def test_sources_document_impact_endpoint_with_openapi_breaking_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    v1_spec = (
        "openapi: 3.0.3\n"
        "info:\n  title: Orders API\n  version: '1.0'\n"
        "paths:\n"
        "  /v1/orders:\n"
        "    get:\n      responses:\n        '200':\n          description: ok\n"
        "    delete:\n      responses:\n        '204':\n          description: deleted\n"
    )
    v2_spec = (
        "openapi: 3.0.3\n"
        "info:\n  title: Orders API\n  version: '2.0'\n"
        "paths:\n"
        "  /v1/orders:\n"
        "    get:\n"
        "      parameters:\n"
        "        - name: tenant_token\n          in: header\n          required: true\n          schema:\n            type: string\n"
        "      responses:\n        '200':\n          description: ok\n"
    )
    seeded_v1 = _seed_doc_with_units(
        "proj-imp-api",
        "orders_api",
        "v1",
        [{"unit_title": "Orders Contract", "markdown_text": v1_spec}],
        doc_role="api_contract",
        filename="orders_api.yaml",
        status="superseded",
    )
    _seed_doc_with_units(
        "proj-imp-api",
        "orders_api",
        "v2",
        [{"unit_title": "Orders Contract", "markdown_text": v2_spec}],
        doc_role="api_contract",
        filename="orders_api.yaml",
        status="active",
    )

    client = TestClient(create_app())
    req = client.post(
        "/ba/requirements",
        json={
            "project_id": "proj-imp-api",
            "req_code": "REQ-ORD-01",
            "title": "Delete order endpoint",
            "doc_key": "orders_api",
            "doc_version": "v1",
            "unit_index": 0,
            "unit_sha256": seeded_v1[0]["unit_sha256"],
        },
    ).json()
    client.post(
        f"/ba/requirements/{req['id']}/links",
        json={
            "project_id": "proj-imp-api",
            "target_type": "test_intent",
            "target_ref": "tests/test_orders.py::test_delete",
        },
    )

    class SpyStore:
        def __init__(self) -> None:
            self.calls = 0

        def get_resolved_subgraph(
            self, project_id: str, branch: str = "main", limit: int = 100000, source_id: Optional[str] = None
        ) -> Dict[str, Any]:
            self.calls += 1
            return {
                "nodes": [
                    {
                        "id": "doc_orders_api",
                        "label": "orders_api",
                        "source_file": "orders_api.yaml",
                        "file_type": "document",
                        "metadata": {"heading_breadcrumb": "Orders Contract", "content": "/v1/orders"},
                    },
                    {
                        "id": "sym_orders",
                        "label": "delete_order",
                        "source_file": "src/orders.py",
                        "file_type": "code",
                        "metadata": {},
                    },
                ],
                "edges": [
                    {"source": "sym_orders", "target": "doc_orders_api", "relation": "documented_in"}
                ],
            }

    spy = SpyStore()
    monkeypatch.setattr(ba_rtm.UnifiedKBBuilder, "_resolve_default_store", lambda self: spy)

    res = client.get(
        "/sources/documents/orders_api/impact",
        params={
            "project_id": "proj-imp-api",
            "from_version": "v1",
            "to_version": "v2",
            "branch": "main",
        },
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert spy.calls == 1
    assert data["doc_key"] == "orders_api"
    assert data["openapi_diff"]["is_openapi"] is True
    breaking_types = {b["type"] for b in data["openapi_diff"]["breaking_changes"]}
    assert "removed_method" in breaking_types
    assert "added_required_parameter" in breaking_types
    assert len(data["impacted_requirements"]) == 1
    assert data["impacted_requirements"][0]["req_code"] == "REQ-ORD-01"
    assert any(s["label"] == "delete_order" for s in data["impacted_code_symbols"])
    assert data["risk_level"] == "critical"

    # Bad doc_key or version rejected with 400
    assert (
        client.get(
            "/sources/documents/BadKey/impact",
            params={"project_id": "proj-imp-api", "from_version": "v1", "to_version": "v2"},
        ).status_code
        == 400
    )


# ---------------------------------------------------------------------------
# 5. Auth, 403 for client (portal:only), Project Scope & Sanitized 500
# ---------------------------------------------------------------------------


def test_ba_routes_rbac_client_403_tenant_scope_and_sanitized_500(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app()
    client = TestClient(app)

    _seed_user(client, "client_portal", "pb_tok_client_portal", "reader", allowed_projects="proj_a")
    _seed_user(client, "internal_ro", "pb_tok_internal_ro", "reader", allowed_projects="proj_a")
    assert (
        client.put(
            "/auth/personas/internal_ro",
            json={"primary_persona": "developer", "allowed_personas": ["developer"]},
            headers={"Authorization": "Bearer pb_tok_admin"},
        ).status_code
        == 200
    )
    _seed_user(client, "ba_alice", "pb_tok_ba_alice", "collaborator", allowed_projects="proj_a")
    assert (
        client.put(
            "/auth/personas/ba_alice",
            json={"primary_persona": "ba", "allowed_personas": ["ba"]},
            headers={"Authorization": "Bearer pb_tok_admin"},
        ).status_code
        == 200
    )

    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    monkeypatch.setattr(env, "require_rest_auth", True)

    client_hdr = {"Authorization": "Bearer pb_tok_client_portal"}
    ro_hdr = {"Authorization": "Bearer pb_tok_internal_ro"}
    ba_hdr = {"Authorization": "Bearer pb_tok_ba_alice"}

    # Unauthenticated -> 401
    assert client.get("/ba/requirements", params={"project_id": "proj_a"}).status_code == 401

    # Seed a requirement as BA for proj_a
    created = client.post(
        "/ba/requirements",
        json={"project_id": "proj_a", "req_code": "REQ-SEC-1", "title": "Auth check"},
        headers=ba_hdr,
    )
    assert created.status_code == 200, created.text
    req_id = created.json()["id"]

    # client (portal:only) MUST receive 403 across ALL BA & impact endpoints
    for method, path, kwargs in (
        ("GET", "/ba/requirements", {"params": {"project_id": "proj_a"}}),
        ("POST", "/ba/requirements", {"json": {"project_id": "proj_a", "req_code": "REQ-X", "title": "X"}}),
        ("GET", f"/ba/requirements/{req_id}", {"params": {"project_id": "proj_a"}}),
        ("GET", f"/ba/requirements/{req_id}/revisions", {"params": {"project_id": "proj_a"}}),
        ("PATCH", f"/ba/requirements/{req_id}", {"json": {"project_id": "proj_a", "title": "Tamper"}}),
        ("DELETE", f"/ba/requirements/{req_id}", {"params": {"project_id": "proj_a"}}),
        (
            "POST",
            f"/ba/requirements/{req_id}/reanchor",
            {"json": {"project_id": "proj_a", "new_doc_version": "v2"}},
        ),
        (
            "POST",
            f"/ba/requirements/{req_id}/links",
            {"json": {"project_id": "proj_a", "target_type": "code_symbol", "target_ref": "a.py::f"}},
        ),
        (
            "POST",
            "/ba/requirements/extract-from-doc",
            {"json": {"project_id": "proj_a", "doc_key": "spec_a", "version": "v1"}},
        ),
        ("GET", "/ba/rtm", {"params": {"project_id": "proj_a"}}),
        ("GET", "/ba/rtm/export.xlsx", {"params": {"project_id": "proj_a"}}),
        (
            "GET",
            "/sources/documents/spec_a/impact",
            {"params": {"project_id": "proj_a", "from_version": "v1", "to_version": "v2"}},
        ),
    ):
        resp = client.request(method, path, headers=client_hdr, **kwargs)
        assert resp.status_code == 403, f"Expected 403 for portal:only on {method} {path}, got {resp.status_code}"

    # Internal reader (non-client) can read BA/RTM/export, but cannot mutate
    assert client.get("/ba/requirements", params={"project_id": "proj_a"}, headers=ro_hdr).status_code == 200
    assert client.get("/ba/rtm", params={"project_id": "proj_a"}, headers=ro_hdr).status_code == 200
    assert client.get("/ba/rtm/export.xlsx", params={"project_id": "proj_a"}, headers=ro_hdr).status_code == 200
    assert (
        client.post(
            "/ba/requirements",
            json={"project_id": "proj_a", "req_code": "REQ-RO", "title": "Denied"},
            headers=ro_hdr,
        ).status_code
        == 403
    )

    # Cross-tenant project_id mismatch -> 403
    assert client.get("/ba/requirements", params={"project_id": "proj_other"}, headers=ba_hdr).status_code == 403

    # Sanitized 500 error with correlation_id (never leaks internal exception details)
    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("SENSITIVE_SQL_TABLE_LEAK")

    monkeypatch.setattr(ba_rtm, "list_requirements", _boom)
    r_err = client.get("/ba/requirements", params={"project_id": "proj_a"}, headers=ba_hdr)
    assert r_err.status_code == 500
    err_body = r_err.json()
    assert err_body["detail"] == "Internal server error."
    assert isinstance(err_body.get("correlation_id"), str) and len(err_body["correlation_id"]) > 0
    assert "SENSITIVE_SQL_TABLE_LEAK" not in r_err.text
