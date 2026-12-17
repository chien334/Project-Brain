"""Verification suite for TASK-V31-10: M4 BA Requirements, RTM & Document Impact Engine."""

from __future__ import annotations

import hashlib
import io
import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import openpyxl
import pytest

from projectbrain.core.config import env
from projectbrain.core.db import db, ensure_doc_versioning_tables
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.graphify_engine import ba_rtm
from projectbrain.graphify_engine.ba_rtm import (
    ConflictError,
    NotFoundError,
    ValidationError,
    analyze_document_version_impact,
    build_rtm,
    create_requirement,
    delete_requirement,
    detect_openapi_breaking_changes,
    export_rtm_xlsx,
    extract_requirements_from_doc,
    get_requirement,
    link_requirement,
    list_requirements,
    reanchor_requirement,
    update_requirement,
)
from projectbrain.graphify_engine.v31_contracts import (
    AuditHook,
    UATStatusProvider,
    register_audit_hook,
    register_uat_status_provider,
    reset_v31_contracts,
)


def _reset_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, multi_db: bool = True) -> None:
    master_path = tmp_path / "master.sqlite"
    if db.conn is not None:
        try:
            db.conn.close()
        except Exception:
            pass
        db.conn = None
    db.is_postgres = False
    tenant_manager.reset()
    reset_v31_contracts()
    monkeypatch.setenv("PB_DB_PATH", str(master_path))
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true" if multi_db else "false")
    monkeypatch.setattr(env, "database_url", f"sqlite:///{master_path}")
    monkeypatch.setattr(env, "multi_db_enabled", multi_db)
    db.connect()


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


# ---------------------------------------------------------------------------
# AC-BA-01: Requirements CRUD, Revisions, Cross-Tenant Guard & Re-anchor
# ---------------------------------------------------------------------------


def test_requirements_crud_revisions_links_and_reanchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_db(tmp_path, monkeypatch, multi_db=True)

    audit_events: List[Dict[str, Any]] = []

    class SpyAuditHook(AuditHook):
        def record_audit(self, **kwargs: Any) -> str:
            audit_events.append(kwargs)
            return f"aud_{len(audit_events)}"

    register_audit_hook(SpyAuditHook())

    # 1. Create requirement -> revision 1
    req = create_requirement(
        project_id="proj-ba",
        req_code="REQ-PAY-001",
        title="Validate idempotency key on payment submit",
        description="Prevent duplicate payment charges on retries.",
        branch="main",
        doc_key="payment_srs",
        doc_version="v1",
        unit_index=2,
        unit_sha256="sha_v1_u2",
        gherkin_ac="Given a duplicate key\nWhen POST /payments is called\nThen return 409",
        priority="P0",
        status="approved",
        actor_username="ba_linh",
    )
    assert req["req_code"] == "REQ-PAY-001"
    assert req["revision_no"] == 1
    assert len(req["revisions"]) == 1
    assert req["revisions"][0]["unit_sha256"] == "sha_v1_u2"

    # Duplicate req_code in same (project, branch) -> 409 ConflictError
    with pytest.raises(ConflictError):
        create_requirement(
            project_id="proj-ba",
            req_code="REQ-PAY-001",
            title="Duplicate",
            branch="main",
        )

    # Cross-tenant isolation check
    with pytest.raises(NotFoundError):
        get_requirement("other-proj", req["id"])
    with pytest.raises(NotFoundError):
        update_requirement("other-proj", req["id"], title="Tamper")

    # 2. Update requirement -> revision 2
    updated = update_requirement(
        project_id="proj-ba",
        req_id=req["id"],
        title="Validate idempotency key & currency on payment submit",
        gherkin_ac="Given duplicate key\nWhen POST /payments\nThen return 409 Conflict",
        priority="P0",
        change_reason="Clarified currency validation",
        actor_username="ba_linh",
    )
    assert updated["revision_no"] == 2
    assert len(updated["revisions"]) == 2
    assert updated["revisions"][1]["change_reason"] == "Clarified currency validation"

    # 3. Link code, API, and test targets (including ON CONFLICT DO UPDATE)
    l1 = link_requirement(
        project_id="proj-ba",
        req_id=req["id"],
        target_type="code_symbol",
        target_ref="src/payments/service.py::submit_payment",
        target_source_id="backend-api",
        link_confidence=0.9,
    )
    l1_upd = link_requirement(
        project_id="proj-ba",
        req_id=req["id"],
        target_type="code_symbol",
        target_ref="src/payments/service.py::submit_payment",
        target_source_id="backend-api",
        link_confidence=0.99,
        verification_status="passed",
    )
    assert l1_upd["id"] == l1["id"]
    assert l1_upd["confidence"] == pytest.approx(0.99)
    assert l1_upd["verification_status"] == "passed"

    link_requirement(
        project_id="proj-ba",
        req_id=req["id"],
        target_type="api_route",
        target_ref="POST /v1/payments",
        target_source_id="backend-api",
    )
    link_requirement(
        project_id="proj-ba",
        req_id=req["id"],
        target_type="test_intent",
        target_ref="tests/test_payments.py::test_idempotency_conflict",
        target_source_id="backend-api",
    )

    # 4. Re-anchor to v2 -> revision 3 AND 100% of links preserved!
    reanchored = reanchor_requirement(
        project_id="proj-ba",
        req_id=req["id"],
        new_doc_version="v2",
        new_unit_index=4,
        new_unit_sha256="sha_v2_u4",
        superseded_by=None,
        change_reason="Section shifted in payment_srs v2",
        actor_username="ba_linh",
    )
    assert reanchored["doc_version"] == "v2"
    assert reanchored["unit_index"] == 4
    assert reanchored["unit_sha256"] == "sha_v2_u4"
    assert reanchored["revision_no"] == 3
    assert len(reanchored["revisions"]) == 3
    assert reanchored["preserved_links_count"] == 3
    assert {lk["target_ref"] for lk in reanchored["links"]} == {
        "src/payments/service.py::submit_payment",
        "POST /v1/payments",
        "tests/test_payments.py::test_idempotency_conflict",
    }

    # 5. List & filter requirements
    listed = list_requirements("proj-ba", branch="main", doc_key="payment_srs", q="idempotency")
    assert listed["total"] == 1
    assert listed["requirements"][0]["id"] == req["id"]

    # 6. Audit records emitted
    actions = [e["action"] for e in audit_events]
    assert "create" in actions and "update" in actions and "link" in actions and "reanchor" in actions

    # 7. Delete scoped to project
    del_res = delete_requirement("proj-ba", req["id"])
    assert del_res["status"] == "deleted"
    with pytest.raises(NotFoundError):
        get_requirement("proj-ba", req["id"])


# ---------------------------------------------------------------------------
# AC-BA-01: Multilingual Deterministic Extractor (EN / VI / JA)
# ---------------------------------------------------------------------------


def test_extract_requirements_multilingual_en_vi_ja(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_db(tmp_path, monkeypatch, multi_db=True)

    units = [
        {
            "unit_title": "English Authentication",
            "markdown_text": (
                "REQ-EN-01: The gateway shall reject expired JWT tokens with HTTP 401.\n\n"
                "Scenario: Expired token check\n"
                "  Given a client sends an expired token\n"
                "  When calling GET /api/v1/profile\n"
                "  Then the server must respond with 401 Unauthorized"
            ),
        },
        {
            "unit_title": "Quy tắc Thanh toán (VI)",
            "markdown_text": (
                "- Hệ thống bắt buộc kiểm tra số dư ví trước khi xác nhận giao dịch.\n"
                "- Kịch bản: Thanh toán thành công\n"
                "  Giả sử số dư ví lớn hơn giá trị đơn hàng\n"
                "  Khi người dùng nhấn Thanh toán\n"
                "  Thì hệ thống phải trừ tiền và trả về mã 200"
            ),
        },
        {
            "unit_title": "セッション要件 (JA)",
            "markdown_text": (
                "- セッションタイムアウトの検証は必須とする。\n"
                "シナリオ: 無操作タイムアウト\n"
                "  前提 ユーザーが30分間操作を行わない\n"
                "  もし 保護されたAPIを呼び出す\n"
                "  ならば システムは401エラーを返す"
            ),
        },
    ]
    seeded = _seed_doc_with_units("proj-i18n", "multi_srs", "v1", units, branch="main")

    res = extract_requirements_from_doc(
        project_id="proj-i18n",
        doc_key="multi_srs",
        version="v1",
        branch="main",
        actor_username="ba_minh",
    )
    assert res["provider_used"] == "deterministic_offline"
    assert res["fallback_reason"]
    reqs = res["requirements"]
    assert len(reqs) >= 5

    # Verify EN, VI, JA Gherkin blocks and unit anchors populated accurately
    gherkin_texts = [r["gherkin_ac"] for r in reqs if r.get("gherkin_ac")]
    assert any("Given" in g and "When" in g and "Then" in g for g in gherkin_texts)
    assert any("Giả sử" in g and "Khi" in g and "Thì" in g for g in gherkin_texts)
    assert any("前提" in g and "もし" in g and "ならば" in g for g in gherkin_texts)

    # Verify REQ-EN-01 anchored to unit 0 sha256
    req_en = next(r for r in reqs if r["req_code"] == "REQ-EN-01")
    assert req_en["doc_version"] == "v1"
    assert req_en["unit_index"] == 0
    assert req_en["unit_sha256"] == seeded[0]["unit_sha256"]

    # Verify VI & JA normative items captured
    all_titles = " | ".join(r["title"] for r in reqs)
    assert "bắt buộc" in all_titles
    assert "必須" in all_titles

    # Idempotent re-extraction does not duplicate or raise ConflictError
    res_again = extract_requirements_from_doc("proj-i18n", "multi_srs", "v1", branch="main")
    assert len(res_again["requirements"]) == len(reqs)


# ---------------------------------------------------------------------------
# AC-BA-02: Interactive RTM Classification & Formula-Safe XLSX Export
# ---------------------------------------------------------------------------


def test_build_rtm_classification_uat_provider_and_formula_safe_xlsx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_db(tmp_path, monkeypatch, multi_db=True)

    # Active doc v2 has modified unit 0 (different sha from v1) and unchanged unit 1
    v1_units = [
        {"unit_title": "Section 0", "markdown_text": "Original rule v1"},
        {"unit_title": "Section 1", "markdown_text": "Stable rule"},
    ]
    v2_units = [
        {"unit_title": "Section 0", "markdown_text": "Modified rule in v2!"},
        {"unit_title": "Section 1", "markdown_text": "Stable rule"},
    ]
    seeded_v1 = _seed_doc_with_units(
        "proj-rtm", "core_srs", "v1", v1_units, status="superseded", approval_status="approved"
    )
    seeded_v2 = _seed_doc_with_units(
        "proj-rtm", "core_srs", "v2", v2_units, status="active", approval_status="approved"
    )

    # 1. Covered (anchored to v2 unit 1, has code link + UAT execution via provider)
    r_cov = create_requirement(
        project_id="proj-rtm",
        req_code="REQ-COV-1",
        title="Covered via UAT provider",
        doc_key="core_srs",
        doc_version="v2",
        unit_index=1,
        unit_sha256=seeded_v2[1]["unit_sha256"],
        status="verified",
        priority="P0",
    )
    link_requirement("proj-rtm", r_cov["id"], "code_symbol", "app/auth.py::verify")

    # 2. Orphan (no code/api links, even with formula-injection payload in title!)
    r_orp = create_requirement(
        project_id="proj-rtm",
        req_code="=CMD|' /C calc'!A0",
        title="+SUM(1,2) Orphan requirement",
        gherkin_ac="@EXEC(evil)",
        doc_key="core_srs",
        doc_version="v2",
        unit_index=1,
        unit_sha256=seeded_v2[1]["unit_sha256"],
        status="draft",
        priority="P1",
    )

    # 3. Untested (has api_route link, no test_intent & no UAT executions)
    r_unt = create_requirement(
        project_id="proj-rtm",
        req_code="REQ-UNT-3",
        title="-1+1 Untested requirement",
        doc_key="core_srs",
        doc_version="v2",
        unit_index=1,
        unit_sha256=seeded_v2[1]["unit_sha256"],
        status="implemented",
        priority="P1",
    )
    link_requirement("proj-rtm", r_unt["id"], "api_route", "GET /v1/orders")

    # 4. Drifted (anchored to v1 unit 0 whose sha changed in active v2)
    r_drf = create_requirement(
        project_id="proj-rtm",
        req_code="REQ-DRF-4",
        title="Drifted requirement from v1",
        doc_key="core_srs",
        doc_version="v1",
        unit_index=0,
        unit_sha256=seeded_v1[0]["unit_sha256"],
        status="approved",
        priority="P0",
    )
    link_requirement("proj-rtm", r_drf["id"], "code_symbol", "app/pay.py::charge")
    link_requirement("proj-rtm", r_drf["id"], "test_intent", "tests/test_pay.py::test_charge")

    class MockUATProvider(UATStatusProvider):
        def get_requirement_uat_summary(
            self,
            *,
            project_id: str,
            branch: str = "main",
            requirement_ids: Optional[List[str]] = None,
        ) -> Dict[str, Dict[str, Any]]:
            return {
                r_cov["id"]: {
                    "latest_status": "pass",
                    "pass_count": 2,
                    "fail_count": 0,
                    "blocked_count": 0,
                    "total_count": 2,
                    "cycle_code": "UAT-001",
                }
            }

        def get_release_uat_metrics(
            self, *, project_id: str, release_tag: Optional[str] = None, branch: str = "main"
        ) -> Dict[str, Any]:
            return {"p0_pass_rate": 100.0, "blocked_pct": 0.0}

    register_uat_status_provider(MockUATProvider())

    rtm_all = build_rtm("proj-rtm", branch="main", filter_mode="all")
    assert rtm_all["total"] == 4
    assert rtm_all["summary"]["covered"] == 1
    assert rtm_all["summary"]["orphan"] == 1
    assert rtm_all["summary"]["untested"] == 1
    assert rtm_all["summary"]["drifted"] == 1
    assert rtm_all["summary"]["unapproved"] == 1
    assert rtm_all["summary"]["coverage_pct"] == pytest.approx(25.0)

    by_id = {row["id"]: row for row in rtm_all["rows"]}
    assert by_id[r_cov["id"]]["classification"] == "Covered"
    assert by_id[r_cov["id"]]["uat_status"] == "pass"
    assert by_id[r_orp["id"]]["classification"] == "Orphan"
    assert by_id[r_unt["id"]]["classification"] == "Untested"
    assert by_id[r_drf["id"]]["classification"] == "Drifted"
    assert by_id[r_drf["id"]]["reanchor_recommended"] is True

    # Filter modes
    for mode, expected_id in (
        ("covered", r_cov["id"]),
        ("orphan", r_orp["id"]),
        ("untested", r_unt["id"]),
        ("drifted", r_drf["id"]),
        ("unapproved", r_orp["id"]),
    ):
        filtered = build_rtm("proj-rtm", branch="main", filter_mode=mode)
        assert filtered["total"] == 1
        assert filtered["rows"][0]["id"] == expected_id

    # XLSX Export: >= 2 sheets + CWE-1236 formula injection neutralized with leading '
    xlsx_bytes = export_rtm_xlsx("proj-rtm", branch="main")
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
    assert len(wb.sheetnames) >= 2
    assert "RTM_Matrix" in wb.sheetnames
    assert "Summary_And_Gaps" in wb.sheetnames

    ws_matrix = wb["RTM_Matrix"]
    cell_values = [
        str(cell.value)
        for row in ws_matrix.iter_rows(min_row=2)
        for cell in row
        if cell.value is not None
    ]
    assert "'=CMD|' /C calc'!A0" in cell_values
    assert "'+SUM(1,2) Orphan requirement" in cell_values
    assert "'-1+1 Untested requirement" in cell_values
    assert "'@EXEC(evil)" in cell_values

    ws_summary = wb["Summary_And_Gaps"]
    summary_cells = [
        str(cell.value)
        for row in ws_summary.iter_rows(min_row=2)
        for cell in row
        if cell.value is not None
    ]
    assert "'=CMD|' /C calc'!A0" in summary_cells


# ---------------------------------------------------------------------------
# AC-BA-04: OpenAPI Breaking-Change Detector & Single-Fetch Doc Impact Engine
# ---------------------------------------------------------------------------


def test_detect_openapi_breaking_changes() -> None:
    v1_yaml = """
openapi: 3.0.3
info:
  title: Payment API
  version: 1.0.0
paths:
  /v1/legacy:
    get:
      responses:
        '200':
          description: ok
  /v1/orders/{id}:
    get:
      parameters:
        - name: include_items
          in: query
          required: false
          schema:
            type: boolean
      responses:
        '200':
          description: ok
          content:
            application/json:
              schema:
                type: object
                properties:
                  amount:
                    type: integer
    delete:
      responses:
        '204':
          description: deleted
  /v1/payments:
    post:
      parameters:
        - name: currency
          in: query
          required: false
          schema:
            type: string
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [amount]
              properties:
                amount:
                  type: integer
      responses:
        '201':
          description: created
"""

    v2_yaml = """
openapi: 3.0.3
info:
  title: Payment API
  version: 2.0.0
paths:
  /v1/orders/{id}:
    get:
      parameters:
        - name: include_items
          in: query
          required: false
          schema:
            type: boolean
        - name: trace_id
          in: header
          required: true
          schema:
            type: string
        - name: page_size
          in: query
          required: false
          schema:
            type: integer
      responses:
        '200':
          description: ok
          content:
            application/json:
              schema:
                type: object
                properties:
                  amount:
                    type: string
        '404':
          description: not found
  /v1/payments:
    post:
      parameters:
        - name: currency
          in: query
          required: true
          schema:
            type: string
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [amount, merchant_id]
              properties:
                amount:
                  type: integer
                merchant_id:
                  type: string
      responses:
        '201':
          description: created
  /v1/health:
    get:
      responses:
        '200':
          description: healthy
"""

    res = detect_openapi_breaking_changes(v1_yaml, v2_yaml)
    assert res["is_openapi"] is True
    breaking_types = {c["type"] for c in res["breaking_changes"]}
    assert "removed_path" in breaking_types  # /v1/legacy
    assert "removed_method" in breaking_types  # DELETE /v1/orders/{id}
    assert "added_required_parameter" in breaking_types  # trace_id
    assert "parameter_became_required" in breaking_types  # currency
    assert "added_required_body_field" in breaking_types  # merchant_id
    assert "changed_response_schema_type" in breaking_types  # amount integer -> string

    non_breaking_types = {c["type"] for c in res["non_breaking_changes"]}
    assert "added_path" in non_breaking_types  # /v1/health
    assert "added_optional_parameter" in non_breaking_types  # page_size
    assert "added_response_status" in non_breaking_types  # 404

    non_api = detect_openapi_breaking_changes("# Regular markdown", "# Updated markdown")
    assert non_api == {"is_openapi": False, "breaking_changes": [], "non_breaking_changes": []}


def test_analyze_document_version_impact_single_subgraph_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_db(tmp_path, monkeypatch, multi_db=True)

    v1_spec = (
        "openapi: 3.0.3\n"
        "info:\n"
        "  title: Orders API\n"
        "  version: '1.0'\n"
        "paths:\n"
        "  /v1/orders:\n"
        "    get:\n"
        "      responses:\n"
        "        '200':\n"
        "          description: ok\n"
        "    delete:\n"
        "      responses:\n"
        "        '204':\n"
        "          description: deleted\n"
    )
    v2_spec = (
        "openapi: 3.0.3\n"
        "info:\n"
        "  title: Orders API\n"
        "  version: '2.0'\n"
        "paths:\n"
        "  /v1/orders:\n"
        "    get:\n"
        "      parameters:\n"
        "        - name: tenant_token\n"
        "          in: header\n"
        "          required: true\n"
        "          schema:\n"
        "            type: string\n"
        "      responses:\n"
        "        '200':\n"
        "          description: ok\n"
    )

    seeded_v1 = _seed_doc_with_units(
        "proj-impact",
        "orders_api",
        "v1",
        [{"unit_title": "Orders API Contract", "markdown_text": v1_spec}],
        doc_role="api_contract",
        filename="orders_api.yaml",
        status="superseded",
    )
    _seed_doc_with_units(
        "proj-impact",
        "orders_api",
        "v2",
        [{"unit_title": "Orders API Contract", "markdown_text": v2_spec}],
        doc_role="api_contract",
        filename="orders_api.yaml",
        status="active",
    )

    req = create_requirement(
        project_id="proj-impact",
        req_code="REQ-ORD-01",
        title="Support listing and deleting orders",
        doc_key="orders_api",
        doc_version="v1",
        unit_index=0,
        unit_sha256=seeded_v1[0]["unit_sha256"],
    )
    link_requirement(
        "proj-impact", req["id"], "test_intent", "tests/test_orders.py::test_delete_order"
    )

    # Seed cross-source relation linking orders_api -> frontend-web
    now_ms = int(time.time() * 1000)
    db.execute(
        """
        INSERT INTO cross_source_relations (
            id, project_id, src_source_id, src_branch, src_node_id, src_file_path,
            dst_source_id, dst_branch, dst_node_id, dst_doc_key, relation_type,
            contract_key, confidence_score, status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "csr_orders_1",
            "proj-impact",
            "backend-api",
            "main",
            "orders_handler",
            "src/orders.py",
            "frontend-web",
            "main",
            "orders_client",
            "orders_api",
            "consumes_api",
            "/v1/orders",
            0.95,
            "active",
            now_ms,
            now_ms,
        ),
    )
    db.commit()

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
                        "metadata": {"heading_breadcrumb": "Orders API Contract", "content": "/v1/orders"},
                    },
                    {
                        "id": "sym_list_orders",
                        "label": "list_orders",
                        "source_file": "src/orders.py",
                        "file_type": "code",
                        "metadata": {"doc_coverage": "documented"},
                    },
                    {
                        "id": "test_orders_endpoint",
                        "label": "test_orders_endpoint",
                        "source_file": "tests/test_orders_api.py",
                        "file_type": "code",
                        "metadata": {},
                    },
                ],
                "edges": [
                    {"source": "sym_list_orders", "target": "doc_orders_api", "relation": "documented_in"},
                    {"source": "test_orders_endpoint", "target": "sym_list_orders", "relation": "verifies_symbol"},
                ],
            }

    spy_store = SpyStore()
    impact = analyze_document_version_impact(
        project_id="proj-impact",
        doc_key="orders_api",
        from_version="v1",
        to_version="v2",
        branch="main",
        store=spy_store,
    )

    # Subgraph fetched AT MOST ONCE
    assert spy_store.calls == 1

    assert impact["doc_key"] == "orders_api"
    assert impact["from_version"] == "v1"
    assert impact["to_version"] == "v2"
    assert len(impact["changed_units"]) == 1
    assert impact["openapi_diff"]["is_openapi"] is True
    breaking_types = {b["type"] for b in impact["openapi_diff"]["breaking_changes"]}
    assert "removed_method" in breaking_types
    assert "added_required_parameter" in breaking_types

    assert len(impact["impacted_requirements"]) == 1
    assert impact["impacted_requirements"][0]["req_code"] == "REQ-ORD-01"
    assert impact["impacted_requirements"][0]["impact_status"] == "drifted"

    assert any(s["label"] == "list_orders" for s in impact["impacted_code_symbols"])
    assert "backend-api" in impact["cross_source_impact"]["affected_sources"]
    assert "frontend-web" in impact["cross_source_impact"]["affected_sources"]
    test_refs = {t["target_ref"] for t in impact["impacted_test_targets"]}
    assert "tests/test_orders.py::test_delete_order" in test_refs
    assert "test_orders_endpoint" in test_refs
    assert impact["risk_level"] == "critical"


def test_openapi_json_ref_and_vi_cho_khi_thi_and_validation_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. OpenAPI JSON with $ref and removed response status
    v1_json = json.dumps(
        {
            "openapi": "3.0.3",
            "paths": {
                "/v1/items": {
                    "post": {
                        "requestBody": {
                            "required": False,
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/ItemReq"}
                                }
                            },
                        },
                        "responses": {
                            "200": {"description": "ok"},
                            "202": {"description": "accepted"},
                        },
                    }
                }
            },
            "components": {
                "schemas": {
                    "ItemReq": {
                        "type": "object",
                        "required": ["name"],
                        "properties": {"name": {"type": "string"}},
                    }
                }
            },
        }
    )
    v2_json = json.dumps(
        {
            "openapi": "3.0.3",
            "paths": {
                "/v1/items": {
                    "post": {
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/ItemReq"}
                                }
                            },
                        },
                        "responses": {"200": {"description": "ok"}},
                    }
                }
            },
            "components": {
                "schemas": {
                    "ItemReq": {
                        "type": "object",
                        "required": ["name", "sku"],
                        "properties": {
                            "name": {"type": "string"},
                            "sku": {"type": "string"},
                        },
                    }
                }
            },
        }
    )
    oa = detect_openapi_breaking_changes(v1_json, v2_json)
    assert oa["is_openapi"] is True
    b_types = {b["type"] for b in oa["breaking_changes"]}
    assert "request_body_became_required" in b_types
    assert "added_required_body_field" in b_types
    assert "removed_response_status" in b_types

    # 2. Single-DB mode, empty RTM, Cho/Khi/Thi VI variant, and input validations
    _reset_db(tmp_path, monkeypatch, multi_db=False)
    empty_rtm = build_rtm("proj-empty", branch="main")
    assert empty_rtm["total"] == 0
    assert empty_rtm["rows"] == []

    _seed_doc_with_units(
        "proj-vi-cho",
        "cho_spec",
        "v1",
        [
            {
                "unit_title": "Hoàn tiền",
                "markdown_text": (
                    "Kịch bản: Hoàn tiền tự động\n"
                    "  Cho giao dịch đã thanh toán thành công\n"
                    "  Khi khách hàng hủy đơn trong 24 giờ\n"
                    "  Thì hệ thống phải hoàn tiền về ví"
                ),
            }
        ],
    )
    ext = extract_requirements_from_doc("proj-vi-cho", "cho_spec", "v1")
    assert ext["provider_used"] == "deterministic_offline"
    assert len(ext["requirements"]) == 1
    assert "Cho giao dịch" in ext["requirements"][0]["gherkin_ac"]

    with pytest.raises(ValidationError):
        create_requirement("", "REQ-1", "title")
    with pytest.raises(ValidationError):
        create_requirement("proj-vi-cho", "REQ-9", "title", priority="P9")
    with pytest.raises(ValidationError):
        build_rtm("proj-vi-cho", filter_mode="bogus")
    with pytest.raises(ValidationError):
        link_requirement("proj-vi-cho", ext["requirements"][0]["id"], "unknown_type", "ref")

