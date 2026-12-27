"""Deep QA Squad 3: Subsystems 07 (BA), 08 (PM), and 09 (QC/Tester).

Exhaustive happy-path, exception, security, RBAC/IDOR, CWE-1236, macro,
background-job, M9 ACL, read-only enforcement, and corner-case ("ngoc ngach")
verification across:
- Subsystem 07: BA Suite (requirements, revisions, Gherkin AC, RTM, impact, Excel/template export)
- Subsystem 08: PM Suite (release readiness gate, waivers, release notes + templates, risk radar, team IAM)
- Subsystem 09: QC/Tester Suite (UAT cycles, clone modes, sign-off, RCA, oracle, B1..B8 rules,
  multi-member compare, background jobs, cancel, set PATCH, spec coverage, tracker webhooks)
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import threading
import time
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import docx
import openpyxl
import pytest

from projectbrain.core.db import db
from projectbrain.core.tenant_manager import _effective_root_branch, tenant_context
from projectbrain.graphify_engine import doc_versioning, qc_compare, qc_uat
from projectbrain.plugins.registry import get_default_registry
from projectbrain.server import security_guards
from projectbrain.server.routes import qa_uat as qa_routes
from tests.ges_helpers import login_session, make_ges_client, rotate_admin_token, seed_account


# ---------------------------------------------------------------------------
# Local Helpers (Isolated SQLite, zero live PG mutations)
# ---------------------------------------------------------------------------


def _hdr(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _reset_qa_runtime_state() -> None:
    qa_routes._qa_llm_rate_limiter.reset()
    qa_routes._compare_llm_rate_limiter.reset()
    security_guards.clear_webhook_nonce_cache()
    with qa_routes._COMPARE_JOBS_LOCK:
        qa_routes._COMPARE_JOBS.clear()


def _ingest_doc(
    project_id: str,
    doc_key: str,
    markdown_content: str,
    *,
    doc_version: str = "1.0.0",
    branch: str = "main",
    source_id: Optional[str] = None,
    doc_role: str = "srs",
    scope: str = "source",
    title: Optional[str] = None,
    initial_status: str = "active",
    actor_username: str = "ba_user",
) -> Dict[str, Any]:
    return asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename=f"{doc_key}.md",
            markdown_content=markdown_content,
            project_id=project_id,
            branch=branch,
            source_id=source_id,
            doc_key=doc_key,
            doc_version=doc_version,
            doc_role=doc_role,
            scope=scope,
            title=title or doc_key,
            initial_status=initial_status,
            author=actor_username,
            created_by_username=actor_username,
            change_summary=f"Seed {doc_key} v{doc_version}",
        )
    )


def _seed_rca_incident(
    project_id: str,
    incident_id: str,
    *,
    severity: str = "critical",
    status: str = "open",
    fault_domain: str = "backend_api",
    normalized_signature: str = "NullPointerException in PaymentService.charge",
    self_heal_hint: str = "",
) -> None:
    qc_uat._ensure_project_root_tables(project_id, write=True)
    now_ms = int(time.time() * 1000)
    sig_hash = hashlib.sha256(f"{incident_id}:{normalized_signature}".encode("utf-8")).hexdigest()[:32]
    with tenant_context(project_id, _effective_root_branch()):
        db.execute(
            """
            INSERT INTO v3_rca_incidents (
                incident_id, project_id, signature_hash, normalized_signature,
                fault_domain, severity, status, occurrence_count, first_seen_at,
                last_seen_at, self_heal_hint, ticket_refs_json, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                incident_id,
                project_id,
                sig_hash,
                normalized_signature,
                fault_domain,
                severity,
                status,
                1,
                now_ms,
                now_ms,
                self_heal_hint,
                "[]",
                json.dumps({"owner": "tech_lead"}),
            ),
        )
        db.commit()


def _make_xlsx_bytes(
    headers: List[str],
    rows: List[List[Any]],
    *,
    sheet_name: str = "TestCases",
) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_xlsx_with_extra_entry(
    entry_path: str,
    entry_bytes: bytes = b"dummy-macro-payload",
) -> bytes:
    base = _make_xlsx_bytes(
        ["TC ID", "Title", "Expected Result"],
        [["TC-001", "Macro probe", "Rejected"]],
    )
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base), "r") as zin, zipfile.ZipFile(
        out, "w", zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info.filename))
        zout.writestr(entry_path, entry_bytes)
    return out.getvalue()


def _make_docx_bytes(headers: List[str], rows: List[List[str]]) -> bytes:
    doc = docx.Document()
    doc.add_heading("QC Test Suite", level=1)
    table = doc.add_table(rows=1 + len(rows), cols=len(headers))
    for c_idx, h in enumerate(headers):
        table.rows[0].cells[c_idx].text = h
    for r_idx, row in enumerate(rows, start=1):
        for c_idx, val in enumerate(row):
            table.rows[r_idx].cells[c_idx].text = val
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_signed_webhook_headers(
    raw_body: bytes,
    secret: str,
    *,
    timestamp: Optional[int] = None,
    nonce: str = "nonce-001",
    sig_header: str = "X-Hub-Signature-256",
    tamper_sig: bool = False,
) -> Dict[str, str]:
    ts_str = str(int(time.time()) if timestamp is None else int(timestamp))
    msg = f"{ts_str}.{nonce}.".encode("utf-8") + raw_body
    digest = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    if tamper_sig:
        digest = ("0" if digest[0] != "0" else "1") + digest[1:]
    return {
        "Content-Type": "application/json",
        sig_header: f"sha256={digest}",
        "X-PB-Timestamp": ts_str,
        "X-PB-Nonce": nonce,
    }


def _assert_cwe1236_neutralized(ws: Any, payloads: List[str]) -> int:
    """Assert no worksheet cell containing a CWE-1236 probe is an executable formula."""
    matched = 0
    for row in ws.iter_rows():
        for cell in row:
            val = cell.value
            if not isinstance(val, str):
                continue
            for p in payloads:
                if p in val:
                    matched += 1
                    assert cell.data_type != "f", (
                        f"CWE-1236 formula cell detected at {cell.coordinate}: {val!r}"
                    )
                    assert val.startswith("'"), (
                        f"CWE-1236 payload not prefixed with apostrophe at {cell.coordinate}: {val!r}"
                    )
    return matched


@pytest.fixture(autouse=True)
def _clean_state():
    _reset_qa_runtime_state()
    yield
    _reset_qa_runtime_state()


# ===========================================================================
# SUBSYSTEM 07: BA SUITE (Requirements, Revisions, RTM, Impact & Exports)
# ===========================================================================


def test_ba_happy_lifecycle_rtm_impact_and_template_export(monkeypatch, tmp_path):
    """Happy path: docs -> requirements CRUD -> revisions -> links -> RTM -> impact -> default & template xlsx."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "ba-happy-proj"
        seed_account("ba_lead", role_preset="ba", allowed_projects=[proj])
        ba_tok = login_session(client, "ba_lead")
        headers = _hdr(ba_tok)

        # 1. Seed v1.0.0 and v2.0.0 of an SRS document
        v1 = _ingest_doc(
            proj,
            "srs-payments",
            (
                "# Payments SRS\n\n"
                "## REQ-PAY-001 Refund Limit\n"
                "The system shall allow full refunds within 30 days.\n\n"
                "## REQ-PAY-002 Audit Log\n"
                "The system must emit an immutable audit record on refund.\n"
            ),
            doc_version="v1.0.0",
            title="Payments SRS",
        )
        v2 = _ingest_doc(
            proj,
            "srs-payments",
            (
                "# Payments SRS\n\n"
                "## REQ-PAY-001 Refund Limit\n"
                "The system shall allow full refunds within 14 days only.\n\n"
                "## REQ-PAY-002 Audit Log\n"
                "The system must emit an immutable audit record on refund.\n"
            ),
            doc_version="v2.0.0",
            title="Payments SRS",
        )
        assert v1 and v2

        # 2. Create 4 requirements (exceeds starter ba_rtm_xlsx 2-row slot -> triggers formula shift!)
        created_reqs: List[Dict[str, Any]] = []
        for idx in range(1, 5):
            r = client.post(
                "/ba/requirements",
                headers=headers,
                json={
                    "project_id": proj,
                    "req_code": f"REQ-PAY-{idx:03d}",
                    "title": f"Payment Requirement {idx}",
                    "description": f"Detailed spec for requirement {idx}",
                    "doc_key": "srs-payments",
                    "doc_version": "v2.0.0" if idx <= 3 else "v1.0.0",
                    "unit_index": 0,
                    "unit_sha256": f"deadbeef{idx:04d}" if idx == 4 else None,
                    "gherkin_ac": (
                        f"Given an active payment {idx}\n"
                        "When refund is requested\n"
                        "Then ledger is updated atomically"
                    ),
                    "req_type": "functional",
                    "priority": "P0" if idx == 1 else "P1",
                    "status": "approved" if idx <= 2 else "draft",
                    "owner": "ba_lead",
                    "tags": ["payments", "core"],
                },
            )
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["req_code"] == f"REQ-PAY-{idx:03d}"
            assert body["revision_no"] == 1
            created_reqs.append(body)

        req1 = created_reqs[0]

        # 3. Update REQ-PAY-001 -> creates revision 2
        r_upd = client.patch(
            f"/ba/requirements/{req1['id']}",
            headers=headers,
            json={
                "project_id": proj,
                "title": "Payment Requirement 1 - Updated Refund Window",
                "status": "verified",
                "change_reason": "Tightened refund window to 14 days",
            },
        )
        assert r_upd.status_code == 200, r_upd.text
        assert r_upd.json()["revision_no"] == 2

        r_revs = client.get(
            f"/ba/requirements/{req1['id']}/revisions",
            headers=headers,
            params={"project_id": proj},
        )
        assert r_revs.status_code == 200, r_revs.text
        assert len(r_revs.json()["revisions"]) == 2
        assert r_revs.json()["revisions"][1]["change_reason"] == "Tightened refund window to 14 days"

        # 4. Link REQ-PAY-001 to code, API route, and test intent
        for ttype, tref in [
            ("code_symbol", "PaymentService.refund"),
            ("api_route", "POST /api/payments/refund"),
            ("test_intent", "TC-PAY-001"),
        ]:
            r_lnk = client.post(
                f"/ba/requirements/{req1['id']}/links",
                headers=headers,
                json={
                    "project_id": proj,
                    "target_type": ttype,
                    "target_ref": tref,
                    "target_label": tref,
                },
            )
            assert r_lnk.status_code == 200, r_lnk.text

        # Link REQ-PAY-002 only to code (so it is Untested, not Covered)
        r_lnk2 = client.post(
            f"/ba/requirements/{created_reqs[1]['id']}/links",
            headers=headers,
            json={
                "project_id": proj,
                "target_type": "code_symbol",
                "target_ref": "AuditLogger.emit",
            },
        )
        assert r_lnk2.status_code == 200, r_lnk2.text

        # 5. Query RTM Matrix
        r_rtm = client.get(
            "/ba/rtm",
            headers=headers,
            params={"project_id": proj, "branch": "main"},
        )
        assert r_rtm.status_code == 200, r_rtm.text
        rtm = r_rtm.json()
        assert rtm["summary"]["total"] == 4
        assert rtm["summary"]["covered"] >= 1
        assert rtm["summary"]["orphan"] >= 1
        assert rtm["summary"]["untested"] >= 1
        assert rtm["summary"]["drifted"] >= 1
        by_code = {row["req_code"]: row for row in rtm["rows"]}
        assert by_code["REQ-PAY-001"]["classification"] == "Covered"
        assert by_code["REQ-PAY-002"]["classification"] == "Untested"
        assert by_code["REQ-PAY-003"]["classification"] == "Orphan"
        assert by_code["REQ-PAY-004"]["classification"] == "Drifted"

        # 6. Document version impact preview
        r_imp = client.get(
            "/sources/documents/srs-payments/impact",
            headers=headers,
            params={
                "project_id": proj,
                "from_version": "v1.0.0",
                "to_version": "v2.0.0",
            },
        )
        assert r_imp.status_code == 200, r_imp.text
        imp = r_imp.json()
        assert imp["doc_key"] == "srs-payments"
        assert imp["from_version"] == "v1.0.0"
        assert imp["to_version"] == "v2.0.0"

        # 7. Export default 2-sheet RTM .xlsx
        r_xlsx = client.get(
            "/ba/rtm/export.xlsx",
            headers=headers,
            params={"project_id": proj},
        )
        assert r_xlsx.status_code == 200, r_xlsx.text
        assert r_xlsx.headers.get("x-content-type-options") == "nosniff"
        assert r_xlsx.headers.get("content-security-policy") == "sandbox"
        wb_default = openpyxl.load_workbook(io.BytesIO(r_xlsx.content))
        assert wb_default.sheetnames == ["RTM_Matrix", "Summary_And_Gaps"]
        ws_m = wb_default["RTM_Matrix"]
        default_codes = [ws_m.cell(r, 1).value for r in range(2, ws_m.max_row + 1)]
        assert "REQ-PAY-001" in default_codes
        assert "REQ-PAY-004" in default_codes

        # 8. Download corporate ba_rtm_xlsx starter template, upload, and export
        r_sample = client.get(
            "/templates/samples/ba_rtm_xlsx",
            headers=headers,
            params={"project_id": proj},
        )
        assert r_sample.status_code == 200, r_sample.text

        r_up = client.post(
            "/templates/upload",
            headers=headers,
            data={
                "project_id": proj,
                "title": "Corporate BA RTM",
                "target_persona": "ba",
                "category": "ba",
                "doc_role": "rtm",
                "is_default": "false",
            },
            files={
                "file": (
                    "corp_rtm.xlsx",
                    r_sample.content,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_up.status_code == 201, r_up.text
        tpl_id = r_up.json()["template"]["id"]

        r_tpl_xlsx = client.get(
            "/ba/rtm/export.xlsx",
            headers=headers,
            params={"project_id": proj, "template_id": tpl_id},
        )
        assert r_tpl_xlsx.status_code == 200, r_tpl_xlsx.text
        wb_tpl = openpyxl.load_workbook(io.BytesIO(r_tpl_xlsx.content), data_only=False)
        ws_tpl = wb_tpl["Traceability_Matrix"]
        # Freeze panes preserved at A4
        assert ws_tpl.freeze_panes == "A4"
        # Header row 3 keeps corporate labels
        assert ws_tpl.cell(3, 1).value == "Req ID"
        assert ws_tpl.cell(3, 2).value == "Requirement"
        # 4 requirements written to rows 4..7
        req_ids = [ws_tpl.cell(r, 1).value for r in range(4, 8)]
        req_titles = [ws_tpl.cell(r, 2).value for r in range(4, 8)]
        assert set(req_ids) == {f"REQ-PAY-{i:03d}" for i in range(1, 5)}
        assert "Payment Requirement 1 - Updated Refund Window" in req_titles
        # Summary formula shifted from row 6 to row 8 and expanded from A4:A5 to A4:A7
        assert ws_tpl.cell(8, 1).value == "Total Requirements"
        shifted_formula = str(ws_tpl.cell(8, 2).value or "")
        assert shifted_formula.startswith("=COUNTA("), f"Expected shifted formula, got {shifted_formula!r}"
        assert "A4:A7" in shifted_formula, f"Expected expanded range A4:A7, got {shifted_formula!r}"


def test_ba_exception_duplicates_invalid_enums_and_not_found(monkeypatch, tmp_path):
    """Edge cases: duplicate req_code 409, invalid priority/status/req_type 400/422, missing ID 404."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "ba-edge-proj"
        seed_account("ba_user", role_preset="ba", allowed_projects=[proj])
        headers = _hdr(login_session(client, "ba_user"))

        r1 = client.post(
            "/ba/requirements",
            headers=headers,
            json={
                "project_id": proj,
                "req_code": "REQ-DUP-1",
                "title": "First copy",
            },
        )
        assert r1.status_code == 200, r1.text

        # Duplicate req_code -> 409
        r_dup = client.post(
            "/ba/requirements",
            headers=headers,
            json={
                "project_id": proj,
                "req_code": "REQ-DUP-1",
                "title": "Duplicate copy",
            },
        )
        assert r_dup.status_code == 409, f"Expected 409 on duplicate req_code, got {r_dup.status_code}: {r_dup.text}"

        # Invalid priority -> 400/422
        r_prio = client.post(
            "/ba/requirements",
            headers=headers,
            json={
                "project_id": proj,
                "req_code": "REQ-BAD-PRIO",
                "title": "Bad priority",
                "priority": "P9",
            },
        )
        assert r_prio.status_code in (400, 422), r_prio.text

        # Invalid status -> 400/422
        r_stat = client.post(
            "/ba/requirements",
            headers=headers,
            json={
                "project_id": proj,
                "req_code": "REQ-BAD-STAT",
                "title": "Bad status",
                "status": "made_up_status",
            },
        )
        assert r_stat.status_code in (400, 422), r_stat.text

        # Invalid req_type -> MUST be 400/422 (contract checks VALID_REQ_TYPES)
        r_type = client.post(
            "/ba/requirements",
            headers=headers,
            json={
                "project_id": proj,
                "req_code": "REQ-BAD-TYPE",
                "title": "Bad req_type",
                "req_type": "totally_invalid_type",
            },
        )
        assert r_type.status_code in (400, 422), (
            f"BUG: invalid req_type accepted with HTTP {r_type.status_code}: {r_type.text}"
        )

        # Nonexistent req_id -> 404 on GET / PATCH / DELETE
        assert client.get(
            "/ba/requirements/req_does_not_exist",
            headers=headers,
            params={"project_id": proj},
        ).status_code == 404
        assert client.patch(
            "/ba/requirements/req_does_not_exist",
            headers=headers,
            json={"project_id": proj, "title": "ghost"},
        ).status_code == 404
        assert client.delete(
            "/ba/requirements/req_does_not_exist",
            headers=headers,
            params={"project_id": proj},
        ).status_code == 404


def test_ba_cross_project_idor(monkeypatch, tmp_path):
    """Cross-project IDOR: user in proj-a cannot GET/PATCH/DELETE req belonging to proj-b."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        seed_account("ba_a", role_preset="ba", allowed_projects=["proj-a"])
        seed_account("ba_b", role_preset="ba", allowed_projects=["proj-b"])
        hdr_a = _hdr(login_session(client, "ba_a"))
        hdr_b = _hdr(login_session(client, "ba_b"))

        rb = client.post(
            "/ba/requirements",
            headers=hdr_b,
            json={
                "project_id": "proj-b",
                "req_code": "REQ-SECRET-B",
                "title": "Confidential B Requirement",
            },
        )
        assert rb.status_code == 200, rb.text
        req_b_id = rb.json()["id"]

        # Targeting proj-b directly -> 403
        assert client.get(f"/ba/requirements/{req_b_id}", headers=hdr_a, params={"project_id": "proj-b"}).status_code == 403
        assert client.patch(f"/ba/requirements/{req_b_id}", headers=hdr_a, json={"project_id": "proj-b", "title": "pwn"}).status_code == 403
        assert client.delete(f"/ba/requirements/{req_b_id}", headers=hdr_a, params={"project_id": "proj-b"}).status_code == 403
        assert client.get("/ba/rtm", headers=hdr_a, params={"project_id": "proj-b"}).status_code == 403

        # Passing own project_id=proj-a with foreign req_b_id -> 404
        assert client.get(f"/ba/requirements/{req_b_id}", headers=hdr_a, params={"project_id": "proj-a"}).status_code == 404
        assert client.patch(f"/ba/requirements/{req_b_id}", headers=hdr_a, json={"project_id": "proj-a", "title": "pwn"}).status_code == 404
        assert client.delete(f"/ba/requirements/{req_b_id}", headers=hdr_a, params={"project_id": "proj-a"}).status_code == 404

        # Verify B's requirement is completely untouched
        check_b = client.get(f"/ba/requirements/{req_b_id}", headers=hdr_b, params={"project_id": "proj-b"})
        assert check_b.status_code == 200
        assert check_b.json()["title"] == "Confidential B Requirement"


def test_ba_cwe1236_neutralized_default_and_template_xlsx(monkeypatch, tmp_path):
    """CWE-1236 payloads in title, gherkin_ac, and owner are neutralized in default and template .xlsx exports."""
    payloads = [
        "=CMD|' /C calc'!A0",
        "\u00a0+1+1",
        "\uff1dSUM(1,2)",
        "|calc",
    ]
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "ba-cwe-proj"
        seed_account("ba_sec", role_preset="ba", allowed_projects=[proj])
        headers = _hdr(login_session(client, "ba_sec"))

        for idx, pl in enumerate(payloads, start=1):
            r = client.post(
                "/ba/requirements",
                headers=headers,
                json={
                    "project_id": proj,
                    "req_code": f"REQ-CWE-{idx}",
                    "title": pl,
                    "gherkin_ac": pl,
                    "owner": pl,
                },
            )
            assert r.status_code == 200, r.text

        # Default 2-sheet export
        r_def = client.get("/ba/rtm/export.xlsx", headers=headers, params={"project_id": proj})
        assert r_def.status_code == 200, r_def.text
        wb_def = openpyxl.load_workbook(io.BytesIO(r_def.content), data_only=False)
        ws_def = wb_def["RTM_Matrix"]
        hits_def = _assert_cwe1236_neutralized(ws_def, payloads)
        # Note: title="\u00a0+1+1" is stripped by Python .strip() to "+1+1" and neutralized to "'+1+1"
        assert hits_def == 11, f"Expected 11 verbatim hits (+1 stripped NBSP title), saw {hits_def}"
        assert _assert_cwe1236_neutralized(ws_def, ["+1+1"]) >= 3
        _assert_cwe1236_neutralized(wb_def["Summary_And_Gaps"], payloads)

        # Corporate template export
        r_sample = client.get("/templates/samples/ba_rtm_xlsx", headers=headers, params={"project_id": proj})
        assert r_sample.status_code == 200
        r_up = client.post(
            "/templates/upload",
            headers=headers,
            data={
                "project_id": proj,
                "title": "CWE Template",
                "target_persona": "ba",
                "category": "ba",
                "doc_role": "rtm",
            },
            files={
                "file": (
                    "cwe_rtm.xlsx",
                    r_sample.content,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_up.status_code == 201, r_up.text
        tpl_id = r_up.json()["template"]["id"]

        r_tpl = client.get(
            "/ba/rtm/export.xlsx",
            headers=headers,
            params={"project_id": proj, "template_id": tpl_id},
        )
        assert r_tpl.status_code == 200, r_tpl.text
        wb_tpl = openpyxl.load_workbook(io.BytesIO(r_tpl.content), data_only=False)
        ws_tpl_cwe = wb_tpl["Traceability_Matrix"]
        hits_tpl = _assert_cwe1236_neutralized(ws_tpl_cwe, payloads)
        assert hits_tpl >= 7, f"Expected payloads in template title & owner, saw {hits_tpl}"
        assert _assert_cwe1236_neutralized(ws_tpl_cwe, ["+1+1"]) >= 2


def test_ba_invalid_foreign_template_and_restricted_roles(monkeypatch, tmp_path):
    """Invalid/foreign template_id -> 404; client/auditor/trainee/kb_reader/doc_reader blocked 403 on mutations."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj_a, proj_b = "ba-rbac-a", "ba-rbac-b"
        seed_account("admin", role_preset="admin", allowed_projects="*")
        admin_tok = login_session(client, "admin")
        rotate_admin_token(client, admin_tok)
        admin_hdr = _hdr(admin_tok)

        seed_account("ba_a", role_preset="ba", allowed_projects=[proj_a])
        seed_account("ba_b", role_preset="ba", allowed_projects=[proj_b])
        seed_account("cli_a", role_preset="client", allowed_projects=[proj_a])
        seed_account("aud_a", role_preset="auditor", allowed_projects=[proj_a])
        seed_account("trn_a", role_preset="trainee", allowed_projects=[proj_a])
        seed_account("kbr_a", role_preset="developer", allowed_projects=[proj_a])
        seed_account("docr_a", role_preset="developer", allowed_projects=[proj_a])

        # Demote kbr_a and docr_a to kb_reader / doc_reader memberships on proj_a
        r_m1 = client.put(
            f"/pm/team/projects/{proj_a}/memberships/kbr_a",
            headers=admin_hdr,
            json={"membership_role": "kb_reader"},
        )
        assert r_m1.status_code == 200, r_m1.text
        r_m2 = client.put(
            f"/pm/team/projects/{proj_a}/memberships/docr_a",
            headers=admin_hdr,
            json={"membership_role": "doc_reader"},
        )
        assert r_m2.status_code == 200, r_m2.text

        hdr_a = _hdr(login_session(client, "ba_a"))
        hdr_b = _hdr(login_session(client, "ba_b"))

        # Upload a template inside proj_b
        r_sample = client.get("/templates/samples/ba_rtm_xlsx", headers=hdr_b, params={"project_id": proj_b})
        assert r_sample.status_code == 200
        r_up_b = client.post(
            "/templates/upload",
            headers=hdr_b,
            data={
                "project_id": proj_b,
                "title": "Foreign B Template",
                "target_persona": "ba",
                "category": "ba",
                "doc_role": "rtm",
            },
            files={
                "file": (
                    "b_rtm.xlsx",
                    r_sample.content,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_up_b.status_code == 201, r_up_b.text
        tpl_b_id = r_up_b.json()["template"]["id"]

        # Invalid & foreign template_id on proj_a -> 404
        assert client.get(
            "/ba/rtm/export.xlsx",
            headers=hdr_a,
            params={"project_id": proj_a, "template_id": "tpl_nonexistent_999"},
        ).status_code == 404
        assert client.get(
            "/ba/rtm/export.xlsx",
            headers=hdr_a,
            params={"project_id": proj_a, "template_id": tpl_b_id},
        ).status_code == 404

        # Restricted roles blocked 403 on mutations
        for uname in ("cli_a", "aud_a", "trn_a", "kbr_a", "docr_a"):
            tok = login_session(client, uname)
            r_mut = client.post(
                "/ba/requirements",
                headers=_hdr(tok),
                json={
                    "project_id": proj_a,
                    "req_code": f"REQ-FORBIDDEN-{uname}",
                    "title": f"Should be blocked for {uname}",
                },
            )
            assert r_mut.status_code == 403, (
                f"Expected 403 for restricted account {uname!r}, got {r_mut.status_code}: {r_mut.text}"
            )


# ===========================================================================
# SUBSYSTEM 08: PM SUITE (Readiness Gate, Waivers, Release Notes, Team IAM)
# ===========================================================================


def test_pm_happy_readiness_waivers_release_notes_and_risk_radar(monkeypatch, tmp_path):
    """Happy path: readiness -> waiver lifecycle -> release notes default & template -> risk radar."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "pm-happy-proj"
        seed_account("admin", role_preset="admin", allowed_projects="*")
        admin_tok = login_session(client, "admin")
        rotate_admin_token(client, admin_tok)
        seed_account("pm_lead", role_preset="pm", allowed_projects=[proj])
        seed_account("tl_co", role_preset="tech_lead", allowed_projects=[proj])
        seed_account("qc_lead", role_preset="qc", allowed_projects=[proj])
        pm_hdr = _hdr(login_session(client, "pm_lead"))
        qc_hdr = _hdr(login_session(client, "qc_lead"))

        # Seed approved doc + verified requirement + passed UAT execution
        _ingest_doc(proj, "prd-v1", "# PRD v1\nCheckout flow.", doc_version="1.0.0", doc_role="prd")
        r_req = client.post(
            "/ba/requirements",
            headers=pm_hdr,
            json={
                "project_id": proj,
                "req_code": "REQ-REL-1",
                "title": "Checkout completes in < 2s",
                "status": "verified",
                "priority": "P0",
            },
        )
        assert r_req.status_code == 200, r_req.text

        r_cyc = client.post(
            "/qa/uat/cycles",
            headers=qc_hdr,
            json={"project_id": proj, "name": "Release 1.0 UAT", "release_tag": "v1.0.0"},
        )
        assert r_cyc.status_code == 200, r_cyc.text
        cycle_id = r_cyc.json()["id"]

        # Add a P0 FAIL execution so release is blocked
        r_ex = client.post(
            f"/qa/uat/cycles/{cycle_id}/executions",
            headers=qc_hdr,
            json={
                "project_id": proj,
                "title": "P0 Checkout payment smoke",
                "priority": "P0",
                "status": "fail",
            },
        )
        assert r_ex.status_code == 200, r_ex.text
        exec_id = r_ex.json()["id"]

        r_ready1 = client.get(
            "/pm/release-readiness",
            headers=pm_hdr,
            params={"project_id": proj, "release_tag": "v1.0.0"},
        )
        assert r_ready1.status_code == 200, r_ready1.text
        assert r_ready1.json()["verdict"] == "NO_GO"
        assert r_ready1.json()["blocker_count"] >= 1

        # Create dual-signed waiver for the P0 failure
        r_waiv = client.post(
            "/pm/release-readiness/waive",
            headers=pm_hdr,
            json={
                "project_id": proj,
                "release_tag": "v1.0.0",
                "blocker_type": "p0_uat_fail",
                "blocker_ref": exec_id,
                "severity": "critical",
                "reason": "Mitigated behind feature flag for canary cohort",
                "mitigation_plan": "Hotfix queued for v1.0.1",
                "second_approver_username": "tl_co",
            },
        )
        assert r_waiv.status_code == 200, r_waiv.text
        waiver_id = r_waiv.json()["id"]

        # List waivers
        r_wlist = client.get(
            "/pm/release-readiness/waivers",
            headers=pm_hdr,
            params={"project_id": proj, "release_tag": "v1.0.0"},
        )
        assert r_wlist.status_code == 200
        assert any(w["id"] == waiver_id for w in r_wlist.json()["waivers"])

        # Readiness now flips to GO_WITH_WAIVERS (no uncovered blockers)
        r_ready2 = client.get(
            "/pm/release-readiness",
            headers=pm_hdr,
            params={"project_id": proj, "release_tag": "v1.0.0"},
        )
        assert r_ready2.status_code == 200
        assert r_ready2.json()["verdict"] == "GO_WITH_WAIVERS"
        assert r_ready2.json()["blocker_count"] == 0

        # Revoke waiver -> reverts to NO_GO
        r_rev = client.post(
            f"/pm/release-readiness/waivers/{waiver_id}/revoke",
            headers=pm_hdr,
            json={"project_id": proj, "reason": "Hotfix required before launch"},
        )
        assert r_rev.status_code == 200, r_rev.text
        r_ready3 = client.get(
            "/pm/release-readiness",
            headers=pm_hdr,
            params={"project_id": proj, "release_tag": "v1.0.0"},
        )
        assert r_ready3.status_code == 200
        assert r_ready3.json()["verdict"] == "NO_GO"

        # Default release notes
        r_rn_def = client.post(
            "/pm/release-notes/generate",
            headers=pm_hdr,
            json={
                "project_id": proj,
                "from_ref": "v0.9.0",
                "to_ref": "v1.0.0",
                "release_tag": "v1.0.0",
            },
        )
        assert r_rn_def.status_code == 200, r_rn_def.text
        rn_def = r_rn_def.json()
        assert "v1.0.0" in rn_def["technical_markdown"]
        assert "REQ-REL-1" in rn_def["client_summary"]
        assert rn_def["template_applied"] is None

        # Upload PM markdown template with variables + external tracking pixel image
        r_tpl = client.post(
            "/templates",
            headers=pm_hdr,
            json={
                "project_id": proj,
                "template_key": "corp-release-notes",
                "title": "Corporate Release Notes MD",
                "target_persona": "pm",
                "category": "pm",
                "doc_role": "release_notes",
                "markdown_template": (
                    "# ACME Release {{release_tag}} ({{project_name}})\n"
                    "![tracker](https://evil.example/pixel.png)\n\n"
                    "## Summary\n{{content}}\n"
                ),
            },
        )
        assert r_tpl.status_code == 201, r_tpl.text
        pm_tpl_id = r_tpl.json()["template"]["id"]

        r_rn_tpl = client.post(
            "/pm/release-notes/generate",
            headers=pm_hdr,
            json={
                "project_id": proj,
                "from_ref": "v0.9.0",
                "to_ref": "v1.0.0",
                "release_tag": "v1.0.0",
                "template_id": pm_tpl_id,
            },
        )
        assert r_rn_tpl.status_code == 200, r_rn_tpl.text
        rn_tpl = r_rn_tpl.json()
        assert rn_tpl["template_applied"]["id"] == pm_tpl_id
        assert "# ACME Release v1.0.0 (pm-happy-proj)" in rn_tpl["technical_markdown"]
        assert "evil.example/pixel.png" not in rn_tpl["technical_markdown"]
        assert "evil.example/pixel.png" not in rn_tpl["client_summary"]

        # Risk Radar
        r_radar = client.get(
            "/pm/risk-radar",
            headers=pm_hdr,
            params={"project_id": proj, "release_tag": "v1.0.0"},
        )
        assert r_radar.status_code == 200, r_radar.text
        assert "untested_p0_reqs" in r_radar.json()
        assert "open_critical_rca" in r_radar.json()


def test_pm_release_blocker_gate_p0_and_critical_rca_and_dual_signoff(monkeypatch, tmp_path):
    """P0 UAT fail & critical open RCA block release until resolved; single-approver waivers rejected 403."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "pm-gate-proj"
        seed_account("admin", role_preset="admin", allowed_projects="*")
        admin_tok = login_session(client, "admin")
        rotate_admin_token(client, admin_tok)
        seed_account("pm_gate", role_preset="pm", allowed_projects=[proj])
        seed_account("qc_gate", role_preset="qc", allowed_projects=[proj])
        seed_account("dev_gate", role_preset="developer", allowed_projects=[proj])
        pm_hdr = _hdr(login_session(client, "pm_gate"))
        qc_hdr = _hdr(login_session(client, "qc_gate"))
        dev_hdr = _hdr(login_session(client, "dev_gate"))

        # Seed critical open RCA
        _seed_rca_incident(proj, "rca_crit_gate_1", severity="critical", status="open")
        r_ready = client.get(
            "/pm/release-readiness",
            headers=pm_hdr,
            params={"project_id": proj, "release_tag": "v2.0.0"},
        )
        assert r_ready.status_code == 200
        assert r_ready.json()["verdict"] == "NO_GO"
        assert any(b["blocker_type"] == "critical_rca" for b in r_ready.json()["hard_blockers"])

        # Waiving critical_rca without second_approver_username -> 403
        r_no_co = client.post(
            "/pm/release-readiness/waive",
            headers=pm_hdr,
            json={
                "project_id": proj,
                "release_tag": "v2.0.0",
                "blocker_type": "critical_rca",
                "blocker_ref": "rca_crit_gate_1",
                "severity": "critical",
                "reason": "Single approver attempt",
            },
        )
        assert r_no_co.status_code == 403, r_no_co.text

        # Self co-approval -> 403
        r_self_co = client.post(
            "/pm/release-readiness/waive",
            headers=pm_hdr,
            json={
                "project_id": proj,
                "release_tag": "v2.0.0",
                "blocker_type": "critical_rca",
                "blocker_ref": "rca_crit_gate_1",
                "severity": "critical",
                "reason": "Self co-approve attempt",
                "second_approver_username": "pm_gate",
            },
        )
        assert r_self_co.status_code == 403, r_self_co.text

        # Unauthorized role (developer) -> 403
        r_dev_waiv = client.post(
            "/pm/release-readiness/waive",
            headers=dev_hdr,
            json={
                "project_id": proj,
                "release_tag": "v2.0.0",
                "blocker_type": "critical_rca",
                "blocker_ref": "rca_crit_gate_1",
                "severity": "critical",
                "reason": "Dev waiver attempt",
                "second_approver_username": "pm_gate",
            },
        )
        assert r_dev_waiv.status_code == 403, r_dev_waiv.text

        # Resolve RCA + pass P0 UAT -> blocker cleared
        r_res = client.patch(
            "/qa/rca/incidents/rca_crit_gate_1",
            headers=qc_hdr,
            json={"project_id": proj, "status": "resolved"},
        )
        assert r_res.status_code == 200, r_res.text

        r_cyc = client.post(
            "/qa/uat/cycles",
            headers=qc_hdr,
            json={"project_id": proj, "name": "Gate Cycle", "release_tag": "v2.0.0"},
        )
        cid = r_cyc.json()["id"]
        client.post(
            f"/qa/uat/cycles/{cid}/executions",
            headers=qc_hdr,
            json={"project_id": proj, "title": "P0 core check", "priority": "P0", "status": "pass"},
        )
        r_ready_ok = client.get(
            "/pm/release-readiness",
            headers=pm_hdr,
            params={"project_id": proj, "release_tag": "v2.0.0"},
        )
        assert r_ready_ok.status_code == 200
        assert r_ready_ok.json()["blocker_count"] == 0
        assert r_ready_ok.json()["verdict"] in ("GO", "CONDITIONAL_GO")


def test_pm_team_delegated_crud_and_escalation_bounds(monkeypatch, tmp_path):
    """PM can CRUD qc/ba/developer in own project, CANNOT escalate to admin or touch foreign projects."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj_a, proj_b = "team-a", "team-b"
        seed_account("admin", role_preset="admin", allowed_projects="*")
        admin_tok = login_session(client, "admin")
        rotate_admin_token(client, admin_tok)

        seed_account("pm_a", role_preset="pm", allowed_projects=[proj_a])
        seed_account("dev_b", role_preset="developer", allowed_projects=[proj_b])
        pm_hdr = _hdr(login_session(client, "pm_a"))

        # Happy: PM creates qc, ba, developer inside proj_a
        for uname, preset in [("qc_new", "qc"), ("ba_new", "ba"), ("dev_new", "developer")]:
            rc = client.post(
                "/pm/team/users",
                headers=pm_hdr,
                json={
                    "username": uname,
                    "password": "StrongPassword!123",
                    "display_name": f"New {preset}",
                    "role_preset": preset,
                    "allowed_projects": [proj_a],
                },
            )
            assert rc.status_code == 201, f"Create {preset} failed: {rc.status_code} {rc.text}"

        # Membership upsert + list + delete
        r_mem = client.put(
            f"/pm/team/projects/{proj_a}/memberships/dev_new",
            headers=pm_hdr,
            json={"membership_role": "lead"},
        )
        assert r_mem.status_code == 200, r_mem.text
        r_mlist = client.get(f"/pm/team/projects/{proj_a}/memberships", headers=pm_hdr)
        assert r_mlist.status_code == 200
        assert any(m["username"] == "dev_new" for m in r_mlist.json().get("memberships", []))
        r_mdel = client.delete(f"/pm/team/projects/{proj_a}/memberships/dev_new", headers=pm_hdr)
        assert r_mdel.status_code == 200, r_mdel.text

        # Escalation 1: PM creates admin -> 403
        r_esc1 = client.post(
            "/pm/team/users",
            headers=pm_hdr,
            json={
                "username": "evil_admin",
                "password": "StrongPassword!123",
                "role_preset": "admin",
                "allowed_projects": [proj_a],
            },
        )
        assert r_esc1.status_code == 403, r_esc1.text

        # Escalation 2: PM grants admin role to developer -> 403
        r_esc2 = client.patch(
            "/pm/team/users/qc_new",
            headers=pm_hdr,
            json={"role_preset": "admin"},
        )
        assert r_esc2.status_code == 403, r_esc2.text

        # Escalation 3: PM escalates own role to admin -> 403
        r_esc3 = client.patch(
            "/pm/team/users/pm_a",
            headers=pm_hdr,
            json={"role_preset": "admin"},
        )
        assert r_esc3.status_code == 403, r_esc3.text

        # Escalation 4: PM modifies existing admin account -> 403
        r_esc4 = client.patch(
            "/pm/team/users/admin",
            headers=pm_hdr,
            json={"display_name": "hacked"},
        )
        assert r_esc4.status_code == 403, r_esc4.text

        # Escalation 5: PM creates/manages user in foreign proj_b or wildcard '*' -> 403
        assert client.post(
            "/pm/team/users",
            headers=pm_hdr,
            json={
                "username": "cross_proj_u",
                "password": "StrongPassword!123",
                "role_preset": "developer",
                "allowed_projects": [proj_b],
            },
        ).status_code == 403
        assert client.post(
            "/pm/team/users",
            headers=pm_hdr,
            json={
                "username": "wild_proj_u",
                "password": "StrongPassword!123",
                "role_preset": "developer",
                "allowed_projects": ["*"],
            },
        ).status_code == 403
        assert client.patch(
            "/pm/team/users/dev_b",
            headers=pm_hdr,
            json={"display_name": "tampered"},
        ).status_code == 403


def test_pm_release_notes_corner_cases_no_internal_leak(monkeypatch, tmp_path):
    """Foreign/invalid template_id -> 404; internal RCA incident_id & self_heal_hint MUST NEVER leak to client_summary."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj_a, proj_b = "rn-a", "rn-b"
        seed_account("pm_a", role_preset="pm", allowed_projects=[proj_a])
        seed_account("pm_b", role_preset="pm", allowed_projects=[proj_b])
        hdr_a = _hdr(login_session(client, "pm_a"))
        hdr_b = _hdr(login_session(client, "pm_b"))

        # Upload template in proj_b
        r_tpl_b = client.post(
            "/templates",
            headers=hdr_b,
            json={
                "project_id": proj_b,
                "template_key": "pm-b-only-rn",
                "title": "PM B Only",
                "target_persona": "pm",
                "category": "pm",
                "doc_role": "release_notes",
                "markdown_template": "# B {{release_tag}}\n{{content}}",
            },
        )
        assert r_tpl_b.status_code == 201
        tpl_b_id = r_tpl_b.json()["template"]["id"]

        # Invalid & foreign template_id -> 404
        assert client.post(
            "/pm/release-notes/generate",
            headers=hdr_a,
            json={
                "project_id": proj_a,
                "from_ref": "v1",
                "to_ref": "v2",
                "template_id": "tpl_missing_xyz",
            },
        ).status_code == 404
        assert client.post(
            "/pm/release-notes/generate",
            headers=hdr_a,
            json={
                "project_id": proj_a,
                "from_ref": "v1",
                "to_ref": "v2",
                "template_id": tpl_b_id,
            },
        ).status_code == 404

        # Seed resolved RCA with secret internal identifiers + self_heal_hint + external image
        secret_id = "rca_INTERNAL_SECRET_998877"
        secret_hint = "INTERNAL_SELF_HEAL_HINT_DROP_TABLE_XYZZY"
        _seed_rca_incident(
            proj_a,
            secret_id,
            severity="high",
            status="resolved",
            fault_domain="payments",
            normalized_signature="Traceback (most recent call last): File /srv/secret.py line 42",
            self_heal_hint=secret_hint,
        )
        client.post(
            "/ba/requirements",
            headers=hdr_a,
            json={
                "project_id": proj_a,
                "req_code": "REQ-IMG-1",
                "title": "Safe title ![px](https://evil.example/track.png)",
                "status": "verified",
            },
        )

        r_rn = client.post(
            "/pm/release-notes/generate",
            headers=hdr_a,
            json={
                "project_id": proj_a,
                "from_ref": "v1.0.0",
                "to_ref": "v1.1.0",
                "release_tag": "v1.1.0",
            },
        )
        assert r_rn.status_code == 200, r_rn.text
        body = r_rn.json()
        # Technical notes contain the resolved RCA for engineers
        assert secret_id in body["technical_markdown"]
        # Client summary MUST NEVER leak incident_id, self_heal_hint, traceback, or external tracking pixel
        cs = body["client_summary"]
        assert secret_id not in cs, f"LEAK: incident_id found in client_summary: {cs}"
        assert secret_hint not in cs, f"LEAK: self_heal_hint found in client_summary: {cs}"
        assert "Traceback" not in cs
        assert "evil.example/track.png" not in cs


def test_pm_read_only_blocks_waivers_release_notes_save_and_team(monkeypatch, tmp_path):
    """PB_READ_ONLY=true MUST block waiver create/revoke, release-notes save_as_doc, and team mutations with 403."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "pm-ro-proj"
        seed_account("admin", role_preset="admin", allowed_projects="*")
        admin_tok = login_session(client, "admin")
        rotate_admin_token(client, admin_tok)
        seed_account("pm_ro", role_preset="pm", allowed_projects=[proj])
        seed_account("tl_ro", role_preset="tech_lead", allowed_projects=[proj])
        seed_account("dev_ro", role_preset="developer", allowed_projects=[proj])
        pm_hdr = _hdr(login_session(client, "pm_ro"))

        # Pre-seed a waiver while writable so we can test revoke under read-only
        r_w = client.post(
            "/pm/release-readiness/waive",
            headers=pm_hdr,
            json={
                "project_id": proj,
                "release_tag": "v1.0.0",
                "blocker_type": "unapproved_doc",
                "blocker_ref": "srs-ro",
                "severity": "high",
                "reason": "Pre-seeded waiver",
            },
        )
        assert r_w.status_code == 200, r_w.text
        waiver_id = r_w.json()["id"]

        # Flip PB_READ_ONLY=true
        monkeypatch.setenv("PB_READ_ONLY", "true")

        r_waive_ro = client.post(
            "/pm/release-readiness/waive",
            headers=pm_hdr,
            json={
                "project_id": proj,
                "release_tag": "v1.0.0",
                "blocker_type": "unapproved_doc",
                "blocker_ref": "srs-ro-2",
                "severity": "high",
                "reason": "Should fail in read-only mode",
            },
        )
        r_revoke_ro = client.post(
            f"/pm/release-readiness/waivers/{waiver_id}/revoke",
            headers=pm_hdr,
            json={"project_id": proj, "reason": "Should fail in read-only"},
        )
        r_rn_save_ro = client.post(
            "/pm/release-notes/generate",
            headers=pm_hdr,
            json={
                "project_id": proj,
                "from_ref": "v0.9.0",
                "to_ref": "v1.0.0",
                "save_as_doc": True,
                "doc_key": "rn-ro-test",
            },
        )
        r_team_create_ro = client.post(
            "/pm/team/users",
            headers=pm_hdr,
            json={
                "username": "ro_created_user",
                "password": "StrongPassword!123",
                "role_preset": "developer",
                "allowed_projects": [proj],
            },
        )
        r_team_patch_ro = client.patch(
            "/pm/team/users/dev_ro",
            headers=pm_hdr,
            json={"display_name": "Should Not Change"},
        )
        r_team_mem_ro = client.put(
            f"/pm/team/projects/{proj}/memberships/dev_ro",
            headers=pm_hdr,
            json={"membership_role": "lead"},
        )

        failures = []
        for label, resp in [
            ("POST /pm/release-readiness/waive", r_waive_ro),
            (f"POST /pm/release-readiness/waivers/{waiver_id}/revoke", r_revoke_ro),
            ("POST /pm/release-notes/generate (save_as_doc=True)", r_rn_save_ro),
            ("POST /pm/team/users", r_team_create_ro),
            ("PATCH /pm/team/users/dev_ro", r_team_patch_ro),
            (f"PUT /pm/team/projects/{proj}/memberships/dev_ro", r_team_mem_ro),
        ]:
            if resp.status_code != 403:
                failures.append(f"{label} -> HTTP {resp.status_code} ({resp.text[:160]})")
        assert not failures, "BUG: PB_READ_ONLY=true bypassed on:\n  - " + "\n  - ".join(failures)


# ===========================================================================
# SUBSYSTEM 09: QC / TESTER SUITE (UAT, Rules B1..B8, Compare, Oracle, RCA)
# ===========================================================================


def test_qc_uat_lifecycle_clone_modes_and_signoff(monkeypatch, tmp_path):
    """Full UAT lifecycle: create -> P0..P3 execs -> update -> 3 clone modes -> QC sign-off."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "qc-uat-proj"
        seed_account("qc_lead", role_preset="qc", allowed_projects=[proj])
        hdr = _hdr(login_session(client, "qc_lead"))

        r_cyc = client.post(
            "/qa/uat/cycles",
            headers=hdr,
            json={"project_id": proj, "name": "Sprint 42 UAT", "release_tag": "v3.0.0"},
        )
        assert r_cyc.status_code == 200, r_cyc.text
        cid = r_cyc.json()["id"]

        exec_ids: Dict[str, str] = {}
        for prio, req_id in [("P0", "REQ-0"), ("P1", "REQ-1"), ("P2", "REQ-IMP"), ("P3", "REQ-3")]:
            re_add = client.post(
                f"/qa/uat/cycles/{cid}/executions",
                headers=hdr,
                json={
                    "project_id": proj,
                    "title": f"{prio} Case",
                    "priority": prio,
                    "requirement_id": req_id,
                    "expected_result": "Expected OK",
                },
            )
            assert re_add.status_code == 200, re_add.text
            exec_ids[prio] = re_add.json()["id"]

        # Update statuses: P0 pass, P1 fail, P2 pass (impacted!), P3 blocked
        for prio, st in [("P0", "pass"), ("P1", "fail"), ("P2", "pass"), ("P3", "blocked")]:
            r_u = client.patch(
                f"/qa/uat/executions/{exec_ids[prio]}",
                headers=hdr,
                json={"project_id": proj, "status": st, "actual_result": f"Result {st}"},
            )
            assert r_u.status_code == 200, r_u.text

        # Mode 1: retest_failed_and_impacted (impacted REQ-IMP)
        r_c1 = client.post(
            f"/qa/uat/cycles/{cid}/clone",
            headers=hdr,
            json={
                "project_id": proj,
                "name": "Clone Retest Impacted",
                "mode": "retest_failed_and_impacted",
                "impacted_requirement_ids": ["REQ-IMP"],
            },
        )
        assert r_c1.status_code == 200, r_c1.text
        assert r_c1.json()["carried_pass_count"] == 1
        assert r_c1.json()["reset_for_retest_count"] == 3
        c1_map = {e["priority"]: e for e in r_c1.json()["executions"]}
        assert c1_map["P0"]["status"] == "pass"
        assert c1_map["P2"]["status"] == "pending" and c1_map["P2"]["retest_count"] == 1
        assert c1_map["P1"]["status"] == "pending" and c1_map["P1"]["retest_count"] == 1

        # Mode 2: carry_passed
        r_c2 = client.post(
            f"/qa/uat/cycles/{cid}/clone",
            headers=hdr,
            json={"project_id": proj, "name": "Clone Carry Passed", "mode": "carry_passed"},
        )
        assert r_c2.status_code == 200, r_c2.text
        assert r_c2.json()["carried_pass_count"] == 2
        assert r_c2.json()["reset_for_retest_count"] == 2

        # Mode 3: full
        r_c3 = client.post(
            f"/qa/uat/cycles/{cid}/clone",
            headers=hdr,
            json={"project_id": proj, "name": "Clone Full", "mode": "full"},
        )
        assert r_c3.status_code == 200, r_c3.text
        assert r_c3.json()["carried_pass_count"] == 0
        assert r_c3.json()["reset_for_retest_count"] == 4

        # QC sign-off on cycle with no P0 failure -> signed_off
        r_so = client.post(
            f"/qa/uat/cycles/{cid}/signoff",
            headers=hdr,
            json={"project_id": proj, "decision": "signed_off", "notes": "All P0 green"},
        )
        assert r_so.status_code == 200, r_so.text
        assert r_so.json()["status"] == "signed_off"


def test_qc_uat_signoff_p0_blocker_and_invalid_inputs(monkeypatch, tmp_path):
    """P0 failure blocks sign-off (409); force_override works; nonexistent clone 404; invalid status 400/422."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "qc-p0-proj"
        seed_account("qc_lead", role_preset="qc", allowed_projects=[proj])
        hdr = _hdr(login_session(client, "qc_lead"))

        r_cyc = client.post(
            "/qa/uat/cycles",
            headers=hdr,
            json={"project_id": proj, "name": "P0 Block Cycle"},
        )
        cid = r_cyc.json()["id"]
        client.post(
            f"/qa/uat/cycles/{cid}/executions",
            headers=hdr,
            json={"project_id": proj, "title": "Login P0", "priority": "P0", "status": "fail"},
        )

        # Blocked 409 without override
        r_blk = client.post(
            f"/qa/uat/cycles/{cid}/signoff",
            headers=hdr,
            json={"project_id": proj, "decision": "signed_off"},
        )
        assert r_blk.status_code == 409, r_blk.text

        # Override allowed for qc holding uat:signoff
        r_ov = client.post(
            f"/qa/uat/cycles/{cid}/signoff",
            headers=hdr,
            json={
                "project_id": proj,
                "decision": "signed_off",
                "force_override": True,
                "notes": "Known issue tracked",
            },
        )
        assert r_ov.status_code == 200, r_ov.text
        assert r_ov.json()["status"] == "signed_off"

        # Clone nonexistent cycle -> 404
        assert client.post(
            "/qa/uat/cycles/uatc_nonexistent/clone",
            headers=hdr,
            json={"project_id": proj, "mode": "full"},
        ).status_code == 404

        # Invalid execution status -> 400/422
        r_bad_st = client.post(
            f"/qa/uat/cycles/{cid}/executions",
            headers=hdr,
            json={"project_id": proj, "title": "Bad status", "status": "definitely_invalid"},
        )
        assert r_bad_st.status_code in (400, 422), r_bad_st.text


def test_qc_generation_rules_boundary_cases_and_validator_rule6(monkeypatch, tmp_path):
    """GET /qa/generation-rules v1.0.0 (B1..B8 + 6 validator rules), boundary generation, and Rule 6 warning."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "qc-rules-proj"
        seed_account("qc_rules", role_preset="qc", allowed_projects=[proj])
        hdr = _hdr(login_session(client, "qc_rules"))

        r_rules = client.get("/qa/generation-rules", headers=hdr, params={"project_id": proj})
        assert r_rules.status_code == 200, r_rules.text
        rules_body = r_rules.json()
        assert rules_body["version"] == "1.0.0"
        short_codes = {r["short_code"] for r in rules_body["rules"]}
        assert short_codes == {"B1", "B2", "B3", "B4", "B5", "B6", "B7", "B8"}
        assert len(rules_body["validator_rules"]) == 6
        assert any(vr["code"] == "missing_boundary_or_negative_coverage" for vr in rules_body["validator_rules"])

        # Generate testcases with boundary rules enabled (offline deterministic mode)
        r_gen = client.post(
            "/qa/generate-testcases",
            headers=hdr,
            json={
                "project_id": proj,
                "prompt": (
                    "Test file upload xlsx macro validation, export formula injection, "
                    "max limit 2000 rows, auth role RBAC, concurrent merge retry, and rate limit 429."
                ),
                "use_llm": False,
                "include_boundary_rules": True,
                "max_cases": 25,
            },
        )
        assert r_gen.status_code == 200, r_gen.text
        gen = r_gen.json()
        assert gen["boundary_rules_applied"]["enabled"] is True
        assert len(gen["boundary_rules_applied"]["rule_ids"]) == 8
        boundary_or_sec = [
            tc for tc in gen["testcases"]
            if str(tc.get("category") or "").lower() in ("boundary", "security", "negative")
            and str(tc.get("priority") or "").upper() == "P1"
        ]
        assert boundary_or_sec, f"Expected P1 boundary/security cases, got {gen['testcases']}"

        # Validator Rule 6 warns on happy-path-only suite (>= 2 cases)
        _annotated, warnings = qc_uat.validate_generated_testcases(
            [
                {
                    "intent_id": "TC-H1",
                    "title": "Create standard invoice",
                    "category": "functional",
                    "steps": ["Fill valid invoice form and click Submit"],
                    "expected_result": "Invoice saved and confirmation banner shown",
                },
                {
                    "intent_id": "TC-H2",
                    "title": "Download invoice summary PDF",
                    "category": "functional",
                    "steps": ["Open saved invoice and click Download PDF"],
                    "expected_result": "Browser downloads valid invoice summary file",
                },
            ]
        )
        assert any(w["code"] == "missing_boundary_or_negative_coverage" for w in warnings), warnings


def test_qc_multi_member_compare_full_lifecycle(monkeypatch, tmp_path):
    """Upload xlsx/csv/json/md/docx -> PATCH set -> bg compare -> RTM+DMS spec coverage -> resolve -> idempotent merge+push -> xlsx & template export."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "qc-cmp-proj"
        seed_account("qc_cmp", role_preset="qc", allowed_projects=[proj])
        hdr = _hdr(login_session(client, "qc_cmp"))

        # Seed DMS spec & BA RTM requirements (1 covered, 1 uncovered)
        _ingest_doc(
            proj,
            "srs-auth",
            "# Auth SRS\n## REQ-AUTH-1 Login\nUser shall login.\n## REQ-AUTH-2 MFA\nUser must pass MFA.",
            doc_version="1.0.0",
        )
        r_req1 = client.post(
            "/ba/requirements",
            headers=hdr,
            json={"project_id": proj, "req_code": "REQ-AUTH-1", "title": "User Login with valid password", "doc_key": "srs-auth"},
        )
        r_req2 = client.post(
            "/ba/requirements",
            headers=hdr,
            json={"project_id": proj, "req_code": "REQ-AUTH-2", "title": "Biometric Hardware Passkey Attestation", "doc_key": "srs-auth"},
        )
        assert r_req1.status_code == 200 and r_req2.status_code == 200

        # 1. Upload all 5 supported formats
        xlsx_bytes = _make_xlsx_bytes(
            ["TC ID", "Title", "Priority", "Steps", "Expected Result", "Requirement ID"],
            [
                ["TC-1", "User login valid credentials", "P0", "1. Open login\n2. Submit valid creds", "Redirect to dashboard", "REQ-AUTH-1"],
                ["TC-2", "Logout clears session cookie", "P2", "1. Click logout", "Session cookie cleared", ""],
            ],
        )
        csv_bytes = (
            "TC ID,Title,Priority,Steps,Expected Result,Requirement ID\n"
            "TC-1,User login valid credentials,P1,1. Open login\n2. Submit valid creds,Dashboard opens,REQ-AUTH-1\n"
            "TC-3,Password reset email sent,P1,1. Click forgot password,Reset link delivered,\n"
        ).encode("utf-8")
        json_bytes = json.dumps(
            [
                {
                    "case_id": "TC-J1",
                    "title": "User login valid credentials",
                    "priority": "P0",
                    "steps": ["Open login", "Submit valid creds"],
                    "expected_result": "Redirect to dashboard",
                    "requirement_id": "REQ-AUTH-1",
                }
            ]
        ).encode("utf-8")
        md_bytes = (
            "| TC ID | Title | Priority | Steps | Expected Result |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| TC-M1 | Invalid login rejected | P1 | Submit bad password | HTTP 401 shown |\n"
        ).encode("utf-8")
        docx_bytes = _make_docx_bytes(
            ["TC ID", "Title", "Priority", "Steps", "Expected Result"],
            [["TC-D1", "Remember me persists token", "P2", "Check remember me", "Token persisted 7d"]],
        )

        uploaded_ids: List[str] = []
        for fname, content, author, mime in [
            ("alice.xlsx", xlsx_bytes, "Alice", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            ("bob.csv", csv_bytes, "Bob", "text/csv"),
            ("carol.json", json_bytes, "Carol", "application/json"),
            ("dave.md", md_bytes, "Dave", "text/markdown"),
            ("eve.docx", docx_bytes, "Eve", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ]:
            r_up = client.post(
                "/qa/testcase-sets/upload",
                headers=hdr,
                data={"project_id": proj, "author_member": author, "title": f"{author} Suite"},
                files={"file": (fname, content, mime)},
            )
            assert r_up.status_code == 201, f"Upload {fname} failed: {r_up.status_code} {r_up.text}"
            uploaded_ids.append(r_up.json()["set"]["id"])

        # 2. PATCH Alice's set: add 1 TC and remove TC-2
        r_patch = client.patch(
            f"/qa/testcase-sets/{uploaded_ids[0]}",
            headers=hdr,
            json={
                "project_id": proj,
                "add_testcases": [
                    {
                        "case_id": "TC-99",
                        "title": "Rate limit lockout after 5 failures",
                        "priority": "P1",
                        "steps": ["Fail login 5 times"],
                        "expected_result": "429 returned",
                    }
                ],
                "remove_case_ids": ["TC-2"],
            },
        )
        assert r_patch.status_code == 200, r_patch.text
        alice_titles = [t["title"] for t in r_patch.json()["testcases"]]
        assert "Rate limit lockout after 5 failures" in alice_titles
        assert "Logout clears session cookie" not in alice_titles

        # 3. Background compare vs BA RTM & DMS Spec
        r_bg = client.post(
            "/qa/compare",
            headers=hdr,
            json={
                "project_id": proj,
                "title": "Auth 5-Member Compare",
                "set_ids": uploaded_ids,
                "background": True,
                "use_project_requirements": True,
                "reference_doc_key": "srs-auth",
                "use_llm_tiebreak": False,
            },
        )
        assert r_bg.status_code == 202, r_bg.text
        job_id = r_bg.json()["job_id"]
        assert r_bg.json()["uses_llm"] is False

        # Poll until completed
        job_body: Dict[str, Any] = {}
        deadline = time.time() + 10.0
        while time.time() < deadline:
            r_poll = client.get(
                f"/qa/compare/jobs/{job_id}",
                headers=hdr,
                params={"project_id": proj},
            )
            assert r_poll.status_code == 200, r_poll.text
            job_body = r_poll.json()
            if job_body["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.05)
        assert job_body["status"] == "completed", job_body
        assert job_body["uses_llm"] is False
        comp_id = job_body["comparison_id"]
        comp = job_body["comparison"]
        spec_cov = (comp.get("summary_metrics") or {}).get("spec_coverage")
        assert spec_cov is not None, comp.get("summary_metrics")
        uncovered_codes = {
            r.get("req_code") for r in (spec_cov.get("uncovered_requirements") or [])
        }
        assert "REQ-AUTH-2" in uncovered_codes, spec_cov

        # 4. Resolve a conflict cluster if present
        conflict_clusters = [
            c for c in (comp.get("clusters") or []) if c.get("status") == "conflict"
        ]
        if conflict_clusters:
            r_res = client.patch(
                f"/qa/comparisons/{comp_id}/resolutions",
                headers=hdr,
                json={
                    "project_id": proj,
                    "resolutions": [
                        {
                            "cluster_id": conflict_clusters[0]["cluster_id"],
                            "action": "keep_member",
                            "chosen_member": "Alice",
                            "note": "Use P0 severity",
                        }
                    ],
                },
            )
            assert r_res.status_code == 200, r_res.text

        # 5. Idempotent merge + push to UAT cycle
        r_cyc = client.post(
            "/qa/uat/cycles",
            headers=hdr,
            json={"project_id": proj, "name": "Golden Cycle"},
        )
        cycle_id = r_cyc.json()["id"]

        r_m1 = client.post(
            f"/qa/comparisons/{comp_id}/merge",
            headers=hdr,
            json={"project_id": proj, "push_to_cycle_id": cycle_id},
        )
        assert r_m1.status_code == 200, r_m1.text
        merged_set_id = r_m1.json()["merged_set_id"]
        exec_count_1 = len(
            client.get(
                f"/qa/uat/cycles/{cycle_id}/executions",
                headers=hdr,
                params={"project_id": proj},
            ).json()["executions"]
        )
        assert exec_count_1 >= 1

        # Second merge call must be idempotent (same merged_set_id, zero duplicate executions)
        r_m2 = client.post(
            f"/qa/comparisons/{comp_id}/merge",
            headers=hdr,
            json={"project_id": proj, "push_to_cycle_id": cycle_id},
        )
        assert r_m2.status_code == 200, r_m2.text
        assert r_m2.json()["merged_set_id"] == merged_set_id
        exec_count_2 = len(
            client.get(
                f"/qa/uat/cycles/{cycle_id}/executions",
                headers=hdr,
                params={"project_id": proj},
            ).json()["executions"]
        )
        assert exec_count_2 == exec_count_1, f"Expected idempotent merge exec count {exec_count_1}, got {exec_count_2}"

        # 6. Export multi-sheet .xlsx (MUST include 'Spec Coverage Gaps' sheet)
        r_exp = client.post(
            f"/qa/comparisons/{comp_id}/export",
            headers=hdr,
            json={"project_id": proj, "format": "xlsx"},
        )
        assert r_exp.status_code == 200, r_exp.text
        wb_exp = openpyxl.load_workbook(io.BytesIO(r_exp.content))
        assert "Spec Coverage Gaps" in wb_exp.sheetnames, wb_exp.sheetnames

        # 7. Export using corporate QC template .xlsx
        r_sample = client.get("/templates/samples/qc_xlsx", headers=hdr, params={"project_id": proj})
        assert r_sample.status_code == 200
        r_tpl = client.post(
            "/templates/upload",
            headers=hdr,
            data={
                "project_id": proj,
                "title": "Corporate QC Export",
                "target_persona": "qc",
                "category": "qc",
                "doc_role": "test_plan",
            },
            files={
                "file": (
                    "corp_qc.xlsx",
                    r_sample.content,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_tpl.status_code == 201, r_tpl.text
        qc_tpl_id = r_tpl.json()["template"]["id"]

        r_exp_tpl = client.post(
            f"/qa/comparisons/{comp_id}/export",
            headers=hdr,
            json={"project_id": proj, "format": "xlsx", "template_id": qc_tpl_id},
        )
        assert r_exp_tpl.status_code == 200, r_exp_tpl.text
        wb_qc_tpl = openpyxl.load_workbook(io.BytesIO(r_exp_tpl.content))
        assert "QC_Test_Cases" in wb_qc_tpl.sheetnames


def test_qc_oracle_and_rca_kanban(monkeypatch, tmp_path):
    """Deterministic Oracle (/v3/oracle/context) & RCA Kanban (/v3/rca/triage -> /qa/rca/incidents)."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "qc-oracle-proj"
        seed_account("qc_ora", role_preset="qc", allowed_projects=[proj])
        hdr = _hdr(login_session(client, "qc_ora"))

        # Oracle context check
        r_ora = client.post(
            "/v3/oracle/context",
            headers=hdr,
            json={
                "project_id": proj,
                "test_intent_id": "TC-PWR-01",
                "telemetry_summary": {"avg_power_ma": 250.0, "logs": ["ERR_OVERCURRENT"]},
                "power_budget_ma": 150.0,
                "error_rules": [{"pattern": "ERR_OVERCURRENT", "severity": "critical"}],
            },
        )
        assert r_ora.status_code == 200, r_ora.text
        assert isinstance(r_ora.json(), dict)

        # RCA triage -> deduplicates -> list -> patch resolved
        triage_payload = {
            "project_id": proj,
            "run_id": "run-101",
            "stacktrace_or_log": "Traceback (most recent call last):\n  File 'app.py', line 12\nZeroDivisionError: division by zero",
        }
        r_t1 = client.post("/v3/rca/triage", headers=hdr, json=triage_payload)
        assert r_t1.status_code == 200, r_t1.text
        inc_id = r_t1.json().get("incident_id") or r_t1.json().get("incident", {}).get("incident_id")
        assert inc_id

        r_list = client.get("/qa/rca/incidents", headers=hdr, params={"project_id": proj})
        assert r_list.status_code == 200
        assert any(i["incident_id"] == inc_id for i in r_list.json()["incidents"])

        r_patch = client.patch(
            f"/qa/rca/incidents/{inc_id}",
            headers=hdr,
            json={"project_id": proj, "status": "resolved", "severity": "high"},
        )
        assert r_patch.status_code == 200, r_patch.text
        assert r_patch.json()["status"] == "resolved"


def test_qc_compare_adversarial_boundaries_and_macros(monkeypatch, tmp_path):
    """Compare adversarial cases: 0/1/21 sources, 2001 TCs, NaN/Inf/0/-0.1/1.5 threshold, bad files, macros, 501 req IDs, traversal doc_key."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "qc-adv-proj"
        seed_account("qc_adv", role_preset="qc", allowed_projects=[proj])
        hdr = _hdr(login_session(client, "qc_adv"))

        two_sources = [
            {"author_member": "A", "testcases": [{"title": "Login flow"}]},
            {"author_member": "B", "testcases": [{"title": "Login flow"}]},
        ]

        # 0, 1, 21 sources -> 400
        for bad_count in (0, 1, 21):
            srcs = [
                {"author_member": f"M{i}", "testcases": [{"title": f"TC {i}"}]}
                for i in range(bad_count)
            ]
            r = client.post(
                "/qa/compare",
                headers=hdr,
                json={"project_id": proj, "inline_sources": srcs},
            )
            assert r.status_code == 400, f"source_count={bad_count} got {r.status_code}: {r.text}"

        # 2,001 testcases in POST /qa/testcase-sets -> 400
        too_many_tcs = [{"title": f"Case {i}"} for i in range(2001)]
        r_2001 = client.post(
            "/qa/testcase-sets",
            headers=hdr,
            json={"project_id": proj, "title": "Huge", "author_member": "A", "testcases": too_many_tcs},
        )
        assert r_2001.status_code == 400, r_2001.text

        # 2,001 testcases via PATCH /qa/testcase-sets/{id} -> 400
        r_ok_set = client.post(
            "/qa/testcase-sets",
            headers=hdr,
            json={"project_id": proj, "title": "Seed2000", "author_member": "A", "testcases": [{"title": f"Case {i}"} for i in range(2000)]},
        )
        assert r_ok_set.status_code == 201, r_ok_set.text
        set_2000_id = r_ok_set.json()["id"]
        r_patch_2001 = client.patch(
            f"/qa/testcase-sets/{set_2000_id}",
            headers=hdr,
            json={"project_id": proj, "add_testcases": [{"title": "Overflow 2001"}]},
        )
        assert r_patch_2001.status_code == 400, r_patch_2001.text

        # Thresholds: NaN, Inf, 0, -0.1, 1.5 -> 400
        for raw_thresh in ("NaN", "Infinity", "0", "-0.1", "1.5"):
            raw_body = (
                f'{{"project_id":"{proj}","similarity_threshold":{raw_thresh},'
                f'"inline_sources":{json.dumps(two_sources)}}}'
            )
            r_t = client.post(
                "/qa/compare",
                headers={**hdr, "Content-Type": "application/json"},
                content=raw_body.encode("utf-8"),
            )
            assert r_t.status_code == 400, f"threshold={raw_thresh} got {r_t.status_code}: {r_t.text}"

        # Malformed JSON, empty file, malformed CSV
        for fname, content, mime in [
            ("broken.json", b"{not valid json", "application/json"),
            ("empty.csv", b"", "text/csv"),
            ("header_only.csv", b"TC ID,Title,Expected Result\n", "text/csv"),
        ]:
            r_bad = client.post(
                "/qa/testcase-sets/upload",
                headers=hdr,
                data={"project_id": proj, "author_member": "Bad"},
                files={"file": (fname, content, mime)},
            )
            assert r_bad.status_code == 400, f"{fname} got {r_bad.status_code}: {r_bad.text}"

        # Macro Office uploads: .xlsm, vbaProject.bin, Excel 4.0 xl/macrosheets/
        xlsm_bytes = _make_xlsx_with_extra_entry("xl/vbaProject.bin")
        disguised_vba = _make_xlsx_with_extra_entry("xl/vbaProject.bin")
        excel4_macro = _make_xlsx_with_extra_entry("xl/macrosheets/sheet1.xml", b"<macrosheet/>")
        for fname, content in [
            ("macro.xlsm", xlsm_bytes),
            ("disguised.xlsx", disguised_vba),
            ("excel4.xlsx", excel4_macro),
        ]:
            r_mac = client.post(
                "/qa/testcase-sets/upload",
                headers=hdr,
                data={"project_id": proj, "author_member": "Mallory"},
                files={
                    "file": (
                        fname,
                        content,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            )
            assert r_mac.status_code == 400, f"{fname} got {r_mac.status_code}: {r_mac.text}"
            assert "macro" in r_mac.text.lower(), f"Expected macros_forbidden error for {fname}: {r_mac.text}"

        # reference_requirement_ids > 500 -> 400
        r_501 = client.post(
            "/qa/compare",
            headers=hdr,
            json={
                "project_id": proj,
                "inline_sources": two_sources,
                "reference_requirement_ids": [f"REQ-{i}" for i in range(501)],
            },
        )
        assert r_501.status_code == 400, r_501.text

        # Traversal reference_doc_key -> 400
        r_trav = client.post(
            "/qa/compare",
            headers=hdr,
            json={
                "project_id": proj,
                "inline_sources": two_sources,
                "reference_doc_key": "../../etc/passwd",
            },
        )
        assert r_trav.status_code == 400, r_trav.text


def test_qc_compare_m9_acl_enforcement(monkeypatch, tmp_path):
    """M9 ACL: use_project_requirements drops denied doc reqs; reference_doc_key fallback re-checks ACL (403)."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "qc-acl-proj"
        seed_account("admin", role_preset="admin", allowed_projects="*")
        admin_tok = login_session(client, "admin")
        rotate_admin_token(client, admin_tok)
        seed_account("qc_acl", role_preset="qc", allowed_projects=[proj])
        admin_hdr = _hdr(admin_tok)
        qc_hdr = _hdr(login_session(client, "qc_acl"))

        # Seed secret-spec and public-spec in default source
        _ingest_doc(proj, "secret-spec", "# Secret\n## REQ-SEC-1 Secret\nMust stay hidden.", doc_version="1.0.0")
        _ingest_doc(proj, "public-spec", "# Public\n## REQ-PUB-1 Public\nVisible to QC.", doc_version="1.0.0")

        client.post(
            "/ba/requirements",
            headers=admin_hdr,
            json={"project_id": proj, "req_code": "REQ-SEC-1", "title": "Top Secret Vault Rule", "doc_key": "secret-spec"},
        )
        client.post(
            "/ba/requirements",
            headers=admin_hdr,
            json={"project_id": proj, "req_code": "REQ-PUB-1", "title": "Public Search Rule", "doc_key": "public-spec"},
        )

        # Deny qc_acl access to secret-spec via M9 ACL
        r_acl = client.post(
            "/dms/acl",
            headers=admin_hdr,
            json={
                "project_id": proj,
                "subject_type": "username",
                "subject_value": "qc_acl",
                "target_type": "doc_key",
                "target_value": "secret-spec",
                "effect": "deny",
                "access_level": "read",
            },
        )
        assert r_acl.status_code == 200, r_acl.text

        two_sources = [
            {"author_member": "A", "testcases": [{"title": "Unrelated case"}]},
            {"author_member": "B", "testcases": [{"title": "Unrelated case"}]},
        ]

        # 1. use_project_requirements=True drops REQ-SEC-1 while keeping REQ-PUB-1
        r_cmp = client.post(
            "/qa/compare",
            headers=qc_hdr,
            json={
                "project_id": proj,
                "inline_sources": two_sources,
                "use_project_requirements": True,
            },
        )
        assert r_cmp.status_code == 201, r_cmp.text
        spec_cov = (r_cmp.json().get("summary_metrics") or {}).get("spec_coverage") or {}
        uncovered = {r.get("req_code") for r in (spec_cov.get("uncovered_requirements") or [])}
        assert "REQ-PUB-1" in uncovered, spec_cov
        assert "REQ-SEC-1" not in uncovered, f"M9 ACL LEAK: REQ-SEC-1 appeared in {uncovered}"

        # 2. reference_doc_key='secret-spec' with fallback source_id='sub-src' -> 403 before read
        r_denied = client.post(
            "/qa/compare",
            headers=qc_hdr,
            json={
                "project_id": proj,
                "source_id": "sub-src",
                "inline_sources": two_sources,
                "reference_doc_key": "secret-spec",
            },
        )
        assert r_denied.status_code == 403, f"Expected 403 M9 ACL block, got {r_denied.status_code}: {r_denied.text}"


def test_qc_compare_background_job_cancel_and_isolation(monkeypatch, tmp_path):
    """Cancel in-flight -> 'cancelled' with no saved comparison; cancel completed stays 'completed'; foreign 404; client 403."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj_a, proj_b = "bg-a", "bg-b"
        seed_account("qc_bg", role_preset="qc", allowed_projects=[proj_a, proj_b])
        seed_account("cli_bg", role_preset="client", allowed_projects=[proj_a])
        qc_hdr = _hdr(login_session(client, "qc_bg"))
        cli_hdr = _hdr(login_session(client, "cli_bg"))

        two_sources = [
            {"author_member": "A", "testcases": [{"title": "Alpha case"}]},
            {"author_member": "B", "testcases": [{"title": "Alpha case"}]},
        ]

        # 1. Cancel in-flight job deterministically using Event barrier
        entered = threading.Event()
        release = threading.Event()
        orig_compare = qc_compare.compare_testcase_sources

        def _paused_compare(*args, **kwargs):
            cancel_ev = kwargs.get("cancel_event")
            entered.set()
            while not release.is_set():
                if cancel_ev is not None and cancel_ev.is_set():
                    raise qc_compare.QcCompareCancelledError("cancelled by test")
                time.sleep(0.02)
            return orig_compare(*args, **kwargs)

        monkeypatch.setattr(qc_compare, "compare_testcase_sources", _paused_compare)
        r_start = client.post(
            "/qa/compare",
            headers=qc_hdr,
            json={"project_id": proj_a, "inline_sources": two_sources, "background": True},
        )
        assert r_start.status_code == 202, r_start.text
        cancel_job_id = r_start.json()["job_id"]
        assert entered.wait(timeout=3.0), "Background job did not start in time"

        r_cancel = client.post(
            f"/qa/compare/jobs/{cancel_job_id}/cancel",
            headers=qc_hdr,
            params={"project_id": proj_a},
        )
        assert r_cancel.status_code == 200, r_cancel.text
        assert r_cancel.json()["status"] in ("cancelling", "cancelled")

        deadline = time.time() + 5.0
        final_job: Dict[str, Any] = {}
        while time.time() < deadline:
            r_j = client.get(
                f"/qa/compare/jobs/{cancel_job_id}",
                headers=qc_hdr,
                params={"project_id": proj_a},
            )
            final_job = r_j.json()
            if final_job["status"] == "cancelled":
                break
            time.sleep(0.03)
        release.set()
        assert final_job["status"] == "cancelled", final_job
        assert final_job["comparison_id"] is None
        # Zero partial comparisons persisted
        r_comps = client.get("/qa/comparisons", headers=qc_hdr, params={"project_id": proj_a})
        assert r_comps.json()["total"] == 0

        # 2. Restore original compare, run to completion, then cancel completed job -> stays completed
        monkeypatch.setattr(qc_compare, "compare_testcase_sources", orig_compare)
        r_start2 = client.post(
            "/qa/compare",
            headers=qc_hdr,
            json={"project_id": proj_a, "inline_sources": two_sources, "background": True},
        )
        assert r_start2.status_code == 202
        done_job_id = r_start2.json()["job_id"]

        done_body: Dict[str, Any] = {}
        deadline = time.time() + 5.0
        while time.time() < deadline:
            done_body = client.get(
                f"/qa/compare/jobs/{done_job_id}",
                headers=qc_hdr,
                params={"project_id": proj_a},
            ).json()
            if done_body["status"] == "completed":
                break
            time.sleep(0.03)
        assert done_body["status"] == "completed", done_body

        r_cancel_done = client.post(
            f"/qa/compare/jobs/{done_job_id}/cancel",
            headers=qc_hdr,
            params={"project_id": proj_a},
        )
        assert r_cancel_done.status_code == 200
        assert r_cancel_done.json()["status"] == "completed"
        assert client.get(
            f"/qa/compare/jobs/{done_job_id}",
            headers=qc_hdr,
            params={"project_id": proj_a},
        ).json()["status"] == "completed"

        # 3. Foreign-project GET / POST cancel -> 404
        assert client.get(
            f"/qa/compare/jobs/{done_job_id}",
            headers=qc_hdr,
            params={"project_id": proj_b},
        ).status_code == 404
        assert client.post(
            f"/qa/compare/jobs/{done_job_id}/cancel",
            headers=qc_hdr,
            params={"project_id": proj_b},
        ).status_code == 404

        # 4. Client role -> 403
        assert client.get(
            f"/qa/compare/jobs/{done_job_id}",
            headers=cli_hdr,
            params={"project_id": proj_a},
        ).status_code == 403


def test_qc_developer_no_uat_write_and_llm_rate_limit(monkeypatch, tmp_path):
    """Developer (no uat:write) blocked 403 on auto_add_to_cycle & push_to_cycle_id; PB_QA_LLM_RATE_LIMIT returns 429 + Retry-After."""
    monkeypatch.setenv("PB_QA_LLM_RATE_LIMIT", "2")
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "qc-dev-rl"
        seed_account("qc_owner", role_preset="qc", allowed_projects=[proj])
        seed_account("dev_user", role_preset="developer", allowed_projects=[proj])
        qc_hdr = _hdr(login_session(client, "qc_owner"))
        dev_hdr = _hdr(login_session(client, "dev_user"))

        r_cyc = client.post(
            "/qa/uat/cycles",
            headers=qc_hdr,
            json={"project_id": proj, "name": "Protected Cycle"},
        )
        cycle_id = r_cyc.json()["id"]

        # Developer blocked 403 on generate-testcases with auto_add_to_cycle=True
        r_gen_blk = client.post(
            "/qa/generate-testcases",
            headers=dev_hdr,
            json={
                "project_id": proj,
                "prompt": "Login tests",
                "use_llm": False,
                "auto_add_to_cycle": True,
                "target_cycle_id": cycle_id,
            },
        )
        assert r_gen_blk.status_code == 403, r_gen_blk.text

        # Developer creates comparison, blocked 403 on merge with push_to_cycle_id
        r_cmp = client.post(
            "/qa/compare",
            headers=dev_hdr,
            json={
                "project_id": proj,
                "inline_sources": [
                    {"author_member": "A", "testcases": [{"title": "Login ok"}]},
                    {"author_member": "B", "testcases": [{"title": "Login ok"}]},
                ],
            },
        )
        assert r_cmp.status_code == 201, r_cmp.text
        comp_id = r_cmp.json()["id"]

        r_merge_blk = client.post(
            f"/qa/comparisons/{comp_id}/merge",
            headers=dev_hdr,
            json={"project_id": proj, "push_to_cycle_id": cycle_id},
        )
        assert r_merge_blk.status_code == 403, r_merge_blk.text

        # PB_QA_LLM_RATE_LIMIT=2 -> 3rd call with use_llm=True returns 429 + Retry-After
        for i in range(2):
            r_ok = client.post(
                "/qa/generate-testcases",
                headers=qc_hdr,
                json={"project_id": proj, "prompt": f"Check {i}", "use_llm": True},
            )
            assert r_ok.status_code == 200, f"Call {i + 1} failed: {r_ok.status_code} {r_ok.text}"

        r_429 = client.post(
            "/qa/generate-testcases",
            headers=qc_hdr,
            json={"project_id": proj, "prompt": "Check 3", "use_llm": True},
        )
        assert r_429.status_code == 429, f"Expected 429, got {r_429.status_code}: {r_429.text}"
        assert r_429.headers.get("retry-after"), f"Missing Retry-After header: {dict(r_429.headers)}"


def test_qc_tracker_webhook_hmac_invalid_stale_and_replay(monkeypatch, tmp_path):
    """Tracker webhook rejects invalid HMAC, stale timestamp, and replayed nonce without Bearer token."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "wh-proj"
        seed_account("admin", role_preset="admin", allowed_projects="*")
        admin_tok = login_session(client, "admin")
        rotate_admin_token(client, admin_tok)
        admin_hdr = _hdr(admin_tok)

        secret = "whsec_test_super_secret_key_12345"
        reg = get_default_registry()
        prev_override = reg._project_overrides.get(proj, {}).get("tracker.github_issues")

        try:
            r_cfg = client.put(
                "/plugins/tracker.github_issues/config",
                headers=admin_hdr,
                json={
                    "project_id": proj,
                    "config": {
                        "base_url": "http://127.0.0.1:9999",
                        "webhook_secret": secret,
                    },
                },
            )
            assert r_cfg.status_code == 200, r_cfg.text

            raw_body = json.dumps(
                {
                    "action": "closed",
                    "issue": {"number": 42, "state": "closed", "title": "Fix bug"},
                    "repository": {"full_name": "acme/demo"},
                }
            ).encode("utf-8")

            # 1. Invalid HMAC signature -> 401
            bad_hdrs = _make_signed_webhook_headers(raw_body, secret, nonce="n-bad", tamper_sig=True)
            r_bad = client.post(
                f"/v3/webhooks/tracker/github?project_id={proj}",
                content=raw_body,
                headers=bad_hdrs,
            )
            assert r_bad.status_code in (401, 403), r_bad.text
            assert "Valid Bearer token" not in r_bad.text, (
                f"BUG: REST Bearer auth middleware blocked HMAC webhook before signature check: {r_bad.text}"
            )

            # 2. Stale timestamp (>300s skew) -> 401
            stale_hdrs = _make_signed_webhook_headers(
                raw_body, secret, timestamp=int(time.time()) - 900, nonce="n-stale"
            )
            r_stale = client.post(
                f"/v3/webhooks/tracker/github?project_id={proj}",
                content=raw_body,
                headers=stale_hdrs,
            )
            assert r_stale.status_code in (401, 403), r_stale.text

            # 3. Valid webhook -> 200
            valid_hdrs = _make_signed_webhook_headers(raw_body, secret, nonce="n-replay-1")
            r_ok = client.post(
                f"/v3/webhooks/tracker/github?project_id={proj}",
                content=raw_body,
                headers=valid_hdrs,
            )
            assert r_ok.status_code == 200, r_ok.text

            # 4. Exact replay with same nonce -> 401/403/409
            r_rep = client.post(
                f"/v3/webhooks/tracker/github?project_id={proj}",
                content=raw_body,
                headers=valid_hdrs,
            )
            assert r_rep.status_code in (401, 403, 409), (
                f"Expected replay rejection, got {r_rep.status_code}: {r_rep.text}"
            )
        finally:
            proj_map = reg._project_overrides.get(proj)
            if isinstance(proj_map, dict):
                if prev_override is None:
                    proj_map.pop("tracker.github_issues", None)
                else:
                    proj_map["tracker.github_issues"] = prev_override


def test_qc_tracker_webhook_inner_hmac_layer_verified_with_bearer(monkeypatch, tmp_path):
    """Verify inner HMAC-SHA256 + timestamp skew + nonce replay check directly when Bearer passes middleware."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "wh-inner-proj"
        seed_account("admin", role_preset="admin", allowed_projects="*")
        admin_tok = login_session(client, "admin")
        rotate_admin_token(client, admin_tok)
        admin_hdr = _hdr(admin_tok)

        secret = "whsec_inner_hmac_secret_98765"
        reg = get_default_registry()
        prev_override = reg._project_overrides.get(proj, {}).get("tracker.github_issues")

        try:
            r_cfg = client.put(
                "/plugins/tracker.github_issues/config",
                headers=admin_hdr,
                json={
                    "project_id": proj,
                    "config": {
                        "base_url": "http://127.0.0.1:9999",
                        "webhook_secret": secret,
                    },
                },
            )
            assert r_cfg.status_code == 200, r_cfg.text

            raw_body = json.dumps(
                {
                    "action": "closed",
                    "issue": {"number": 77, "state": "closed", "title": "Fix race"},
                    "repository": {"full_name": "acme/demo"},
                }
            ).encode("utf-8")

            bad_hdrs = {**_make_signed_webhook_headers(raw_body, secret, nonce="i-bad", tamper_sig=True), **admin_hdr}
            assert client.post(f"/v3/webhooks/tracker/github?project_id={proj}", content=raw_body, headers=bad_hdrs).status_code == 401

            stale_hdrs = {**_make_signed_webhook_headers(raw_body, secret, timestamp=int(time.time()) - 900, nonce="i-stale"), **admin_hdr}
            assert client.post(f"/v3/webhooks/tracker/github?project_id={proj}", content=raw_body, headers=stale_hdrs).status_code == 401

            valid_hdrs = {**_make_signed_webhook_headers(raw_body, secret, nonce="i-replay-1"), **admin_hdr}
            assert client.post(f"/v3/webhooks/tracker/github?project_id={proj}", content=raw_body, headers=valid_hdrs).status_code == 200
            assert client.post(f"/v3/webhooks/tracker/github?project_id={proj}", content=raw_body, headers=valid_hdrs).status_code == 401
        finally:
            proj_map = reg._project_overrides.get(proj)
            if isinstance(proj_map, dict):
                if prev_override is None:
                    proj_map.pop("tracker.github_issues", None)
                else:
                    proj_map["tracker.github_issues"] = prev_override
