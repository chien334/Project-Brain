"""Comprehensive unit, API, security, and RBAC test suite for Pillar 1:
QC/Tester Re-Enablement, Multi-Member Test Case Compare & Template-Aware Export.

Covers spec §6.1, §8 Edge Cases #1–#10, and plan §7 `TEST-01`:
- Multilingual EN/VI/JA header normalization & multi-format parsing
  (`.xlsx` with banner rows, `.csv` BOM/`;`/CP932/VI, `.json`, `.md` table + headings, `.docx`).
- Macro rejection (`.xlsm`, spoofed `.xlsx` with `vbaProject.bin`) & Zip-Slip -> 400.
- Order-invariant union-find clustering, `TC-01` non-collision, field-level conflict diffs,
  within-member duplicate detection, coverage gaps, pairwise overlap, agreement score,
  duplicate `author_member` disambiguation, and source count boundaries (`<2`, `>20`).
- End-to-end FastAPI TestClient lifecycle (`/qa/testcase-sets*`, `/qa/compare`,
  `/qa/comparisons*`, resolution patching, Golden Suite merge + UAT cycle push,
  multi-sheet `.xlsx` CWE-1236 neutralization + `.md` + uploaded QC `.xlsx` template export).
- Template-aware `/qa/generate-testcases` (`template_applied`, `save_as_set`) and
  `/qa/export-testcases-xlsx` with uploaded QC `.xlsx` template.
- RBAC & `tester` alias matrix (`INV-RBAC-01..03`) + LLM tie-break rate limit (`429` + `Retry-After`).
"""

from __future__ import annotations

import copy
import io
import json
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import docx
import openpyxl
from openpyxl.styles import Font, PatternFill
import pytest

from projectbrain.gateway.presets import get_preset
from projectbrain.gateway.project_memberships import upsert_project_membership
from projectbrain.graphify_engine import qc_compare
from projectbrain.server.routes import qa_uat as qa_uat_routes

from tests.ges_helpers import login_session, make_ges_client, seed_account


# ---------------------------------------------------------------------------
# In-Memory Fixture Builders (XLSX, DOCX, Spoofed Macro, Zip-Slip)
# ---------------------------------------------------------------------------


def _make_xlsx_bytes(
    rows: Sequence[Sequence[Any]],
    *,
    sheet_name: str = "TestCases",
    extra_sheets: Dict[str, Sequence[Sequence[Any]]] | None = None,
) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    for row in rows:
        ws.append(list(row))
    if extra_sheets:
        for sname, srows in extra_sheets.items():
            ews = wb.create_sheet(sname)
            for row in srows:
                ews.append(list(row))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_qc_template_xlsx_bytes() -> bytes:
    """Create a realistic corporate QC `.xlsx` template with banner row, styled headers & widths."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "QC_Template"

    # Row 1: Corporate title banner
    ws["A1"] = "CORPORATE QA TEST CASE MATRIX - {{title}}"
    ws["A1"].font = Font(bold=True, size=13)
    ws.merge_cells("A1:G1")

    # Row 2: Styled multilingual headers
    headers = [
        "Mã TC",
        "Tên kịch bản",
        "Tiền điều kiện",
        "Các bước",
        "Kết quả mong đợi",
        "Độ ưu tiên",
        "Ghi chú",
    ]
    hdr_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    hdr_font = Font(bold=True, color="FFFFFF")
    for idx, htext in enumerate(headers, start=1):
        cell = ws.cell(row=2, column=idx, value=htext)
        cell.fill = hdr_fill
        cell.font = hdr_font

    # Set distinct column widths to verify layout preservation
    widths = {"A": 14, "B": 42, "C": 28, "D": 44, "E": 38, "F": 12, "G": 24}
    for col_letter, width in widths.items():
        ws.column_dimensions[col_letter].width = width

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_docx_table_bytes(rows: Sequence[Sequence[str]]) -> bytes:
    doc = docx.Document()
    doc.add_heading("QA Test Cases Specification", level=1)
    tbl = doc.add_table(rows=len(rows), cols=len(rows[0]))
    for r_idx, row in enumerate(rows):
        for c_idx, val in enumerate(row):
            tbl.cell(r_idx, c_idx).text = val
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_spoofed_macro_xlsx_bytes() -> bytes:
    """Valid `.xlsx` ZIP structure injected with `xl/vbaProject.bin`."""
    base = _make_xlsx_bytes(
        [
            ["TC ID", "Title", "Expected Result"],
            ["TC-1", "Login", "200 OK"],
        ]
    )
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base), "r") as zin, zipfile.ZipFile(
        out, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("xl/vbaProject.bin", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1FAKEVBA")
    return out.getvalue()


def _make_zip_slip_xlsx_bytes() -> bytes:
    """ZIP archive containing a Zip-Slip path traversal entry (`../../etc/passwd`)."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
        zf.writestr("../../etc/passwd", "root:x:0:0:root:/root:/bin/bash\n")
    return out.getvalue()


def _auth_header(session_token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {session_token}"}


def _upload_qc_xlsx_template(
    client: Any,
    headers: Dict[str, str],
    project_id: str,
    *,
    template_key: str = "corp_qc_matrix",
    title: str = "Corporate QC Excel Template",
    is_default: bool = False,
) -> Dict[str, Any]:
    tpl_bytes = _make_qc_template_xlsx_bytes()
    resp = client.post(
        "/templates/upload",
        data={
            "project_id": project_id,
            "template_key": template_key,
            "title": title,
            "target_persona": "qc",
            "category": "qc",
            "doc_role": "test_plan",
            "is_default": "true" if is_default else "false",
        },
        files={
            "file": (
                "corp_qc_matrix.xlsx",
                tpl_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=headers,
    )
    assert resp.status_code == 201, f"Template upload failed: {resp.status_code} {resp.text}"
    return resp.json()["template"]


# ---------------------------------------------------------------------------
# 1. Unit Tests: Multilingual Header Normalization & Multi-Format Parsing
# ---------------------------------------------------------------------------


def test_multilingual_header_normalization_en_vi_ja_whitespace_and_diacritics() -> None:
    """Edge Case #2: Mixed EN/VI/JA headers with accents, newlines & whitespace normalize cleanly."""
    assert qc_compare.normalize_header_token("  Kết quả\nmong đợi  ") == "ket qua mong doi"
    assert qc_compare.normalize_header_token("Độ ưu tiên") == "do uu tien"
    # Japanese kana dakuten (U+3099) preserved
    assert qc_compare.normalize_header_token("テストケース名") == "テストケース名"

    en_map = qc_compare.detect_canonical_header_map(
        ["ID", "Scenario", "Priority", "Pre-condition", "Steps", "Expected Result", "Notes"]
    )
    assert en_map == {
        0: "case_id",
        1: "title",
        2: "priority",
        3: "preconditions",
        4: "steps",
        5: "expected_result",
        6: "notes",
    }

    vi_map = qc_compare.detect_canonical_header_map(
        [
            "  Mã TC  ",
            "Tên kịch bản",
            "Độ ưu tiên",
            "Tiền điều kiện",
            "Các bước",
            "  Kết quả\nmong đợi  ",
            "Mã yêu cầu",
        ]
    )
    assert vi_map == {
        0: "case_id",
        1: "title",
        2: "priority",
        3: "preconditions",
        4: "steps",
        5: "expected_result",
        6: "requirement_id",
    }

    ja_map = qc_compare.detect_canonical_header_map(
        ["テストID", "テストケース名", "優先度", "前提条件", "手順", "期待結果", "備考"]
    )
    assert ja_map == {
        0: "case_id",
        1: "title",
        2: "priority",
        3: "preconditions",
        4: "steps",
        5: "expected_result",
        6: "notes",
    }


def test_parse_xlsx_banner_rows_empty_rows_and_missing_title_synthesis() -> None:
    """Edge Cases #3 & #6: Banner rows above header, blank spacer rows skipped, missing title synthesized."""
    xlsx_bytes = _make_xlsx_bytes(
        [
            ["ACME Corp - Release v4.2 Test Matrix"],
            ["Author: Binh | Updated: 2026-12-01"],
            ["Mã TC", "Tên kịch bản", "Độ ưu tiên", "Các bước", "Kết quả mong đợi", "Custom Col"],
            ["TC-01", "Đăng nhập thành công", "Khẩn", "1. Mở trang login\n2. Nhập thông tin đúng", "HTTP 200 vào dashboard", "web"],
            [None, None, None, None, None, None],  # Empty spacer row -> skipped silently
            ["", "", "Cao", "1. Click nút Quên mật khẩu\n2. Nhập email", "Gửi email reset mật khẩu", "auth"],  # Missing title -> synthesized
        ]
    )

    items, header_map, warnings = qc_compare.parse_testcase_file(
        "binh_cases.xlsx",
        xlsx_bytes,
        author_member="binh",
    )

    assert len(items) == 2
    assert header_map["Mã TC"] == "case_id"
    assert header_map["Tên kịch bản"] == "title"
    assert header_map["Kết quả mong đợi"] == "expected_result"

    first = items[0]
    assert first["case_id"] == "TC-01"
    assert first["title"] == "Đăng nhập thành công"
    assert first["priority"] == "P0"
    assert first["severity"] == "critical"
    assert len(first["steps"]) == 2
    assert first["extra_fields"] == {"Custom Col": "web"}
    assert first["source_member"] == "binh"

    second = items[1]
    assert second["title"] == "Click nút Quên mật khẩu"
    assert second["priority"] == "P1"
    assert any("missing_title_synthesized_from_step" in w for w in warnings)

    # Explicit header_row override on wrong row (row 1) produces no canonical headers warning
    _items_ov, _hmap_ov, warns_ov = qc_compare.parse_testcase_file(
        "binh_cases.xlsx",
        xlsx_bytes,
        author_member="binh",
        header_row=1,
    )
    assert "no_canonical_headers_detected" in warns_ov


def test_parse_csv_utf8_bom_semicolon_shift_jis_and_vietnamese_diacritics() -> None:
    """Edge Case #4: CSV with UTF-8 BOM + `;` delimiter + Vietnamese, and CP932/Shift-JIS Japanese."""
    vi_csv = (
        "\ufeff"
        "Mã TC;Tên kịch bản;Độ ưu tiên;Các bước;Kết quả mong đợi\n"
        "TC-10;Xác thực OTP hết hạn;Cao;Nhập OTP sau 5 phút;Trả về lỗi OTP hết hạn\n"
        ";;;;\n"
    ).encode("utf-8")

    vi_items, vi_hmap, _vi_warns = qc_compare.parse_testcase_file(
        "vi_semi.csv",
        vi_csv,
        author_member="linh",
    )
    assert len(vi_items) == 1
    assert vi_hmap["Mã TC"] == "case_id"
    assert vi_items[0]["title"] == "Xác thực OTP hết hạn"
    assert vi_items[0]["priority"] == "P1"
    assert vi_items[0]["expected_result"] == "Trả về lỗi OTP hết hạn"

    ja_csv_text = (
        "テストID,テストケース名,優先度,手順,期待結果\n"
        "TC-JA-1,有効な資格情報でログイン,緊急,メールアドレスとパスワードを入力,ダッシュボードへ遷移する\n"
    )
    ja_bytes = ja_csv_text.encode("cp932")
    ja_items, ja_hmap, ja_warns = qc_compare.parse_testcase_file(
        "kenji_shiftjis.csv",
        ja_bytes,
        author_member="kenji",
    )
    assert len(ja_items) == 1
    assert ja_hmap["テストID"] == "case_id"
    assert ja_hmap["期待結果"] == "expected_result"
    assert ja_items[0]["case_id"] == "TC-JA-1"
    assert ja_items[0]["title"] == "有効な資格情報でログイン"
    assert ja_items[0]["priority"] == "P0"
    assert any("csv_decoded_with_" in w for w in ja_warns)


def test_parse_json_markdown_table_markdown_headings_and_docx_table() -> None:
    """Parse `.json`, `.md` (table + heading style), and `.docx` table formats accurately."""
    # 1. JSON object shape
    json_payload = json.dumps(
        {
            "testcases": [
                {
                    "TC ID": "TC-J1",
                    "Scenario": "Create invoice with tax",
                    "Priority": "high",
                    "Steps": ["Select customer", "Add line item", "Submit"],
                    "Expected Result": "Invoice status is ISSUED",
                }
            ]
        }
    ).encode("utf-8")
    j_items, j_hmap, _ = qc_compare.parse_testcase_file(
        "suite.json", json_payload, author_member="alice"
    )
    assert len(j_items) == 1
    assert j_items[0]["case_id"] == "TC-J1"
    assert j_items[0]["priority"] == "P1"
    assert len(j_items[0]["steps"]) == 3
    assert j_hmap["Scenario"] == "title"

    # 2. Markdown table (with fenced code block ignored)
    md_table = (
        "# Test Plan\n\n"
        "```markdown\n| ID | Title |\n| --- | --- |\n| FAKE | Ignored |\n```\n\n"
        "| TC ID | Title | Priority | Steps | Expected Result |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| TC-M1 | Reset password via email | P0 | Click forgot; Enter email | Reset link sent |\n"
    ).encode("utf-8")
    mt_items, mt_hmap, _ = qc_compare.parse_testcase_file(
        "table.md", md_table, author_member="bob"
    )
    assert len(mt_items) == 1
    assert mt_items[0]["case_id"] == "TC-M1"
    assert mt_items[0]["title"] == "Reset password via email"
    assert mt_items[0]["priority"] == "P0"
    assert mt_hmap["TC ID"] == "case_id"

    # 3. Markdown heading style
    md_headings = (
        "# Suite\n\n"
        "## TC-101: Export audit log CSV\n"
        "- Priority: P1\n"
        "- Preconditions: Logged in as auditor\n"
        "- Steps:\n"
        "  1. Navigate to Audit tab\n"
        "  2. Click Export CSV\n"
        "- Expected Result: CSV file downloads with HTTP 200\n"
    ).encode("utf-8")
    mh_items, _mh_hmap, _ = qc_compare.parse_testcase_file(
        "headings.md", md_headings, author_member="carol"
    )
    assert len(mh_items) == 1
    assert mh_items[0]["case_id"] == "TC-101"
    assert mh_items[0]["title"] == "Export audit log CSV"
    assert mh_items[0]["priority"] == "P1"
    assert len(mh_items[0]["steps"]) == 2
    assert "HTTP 200" in mh_items[0]["expected_result"]

    # 4. DOCX table
    docx_bytes = _make_docx_table_bytes(
        [
            ["Case ID", "Test Name", "Priority", "Steps", "Expected Outcome"],
            ["TC-D1", "Upload avatar PNG", "Medium", "Select PNG\nClick Save", "Avatar updated"],
        ]
    )
    d_items, d_hmap, _ = qc_compare.parse_testcase_file(
        "suite.docx", docx_bytes, author_member="dave"
    )
    assert len(d_items) == 1
    assert d_items[0]["case_id"] == "TC-D1"
    assert d_items[0]["title"] == "Upload avatar PNG"
    assert d_items[0]["priority"] == "P2"
    assert d_items[0]["expected_result"] == "Avatar updated"
    assert d_hmap["Expected Outcome"] == "expected_result"


def test_unit_macro_and_zip_slip_rejection() -> None:
    """INV-SEC-01 & INV-SEC-08: Reject `.xlsm`, spoofed `.xlsx` with `vbaProject.bin`, and Zip-Slip."""
    valid_xlsx = _make_xlsx_bytes([["ID", "Title"], ["TC-1", "Valid"]])
    with pytest.raises(qc_compare.QcCompareValidationError) as exc_xlsm:
        qc_compare.parse_testcase_file("macros.xlsm", valid_xlsx, author_member="mallory")
    assert exc_xlsm.value.code == "macros_forbidden"
    assert exc_xlsm.value.status_code == 400

    spoofed = _make_spoofed_macro_xlsx_bytes()
    with pytest.raises(qc_compare.QcCompareValidationError) as exc_spoof:
        qc_compare.parse_testcase_file("spoofed.xlsx", spoofed, author_member="mallory")
    assert exc_spoof.value.code == "macros_forbidden"
    assert exc_spoof.value.status_code == 400

    zip_slip = _make_zip_slip_xlsx_bytes()
    with pytest.raises(qc_compare.QcCompareValidationError) as exc_slip:
        qc_compare.parse_testcase_file("evil.xlsx", zip_slip, author_member="mallory")
    assert exc_slip.value.status_code == 400


# ---------------------------------------------------------------------------
# 2. Unit Tests: Core Multi-Member Compare Invariants (Edge Cases #1–#10)
# ---------------------------------------------------------------------------


def _sample_three_member_sources() -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    src_a = {
        "set_id": "set_alice",
        "label": "Alice Suite",
        "author_member": "alice",
        "testcases": [
            {
                "case_id": "TC-AUTH-1",
                "title": "Login with valid credentials",
                "priority": "P0",
                "preconditions": ["Active account exists"],
                "steps": ["Open /login", "Enter valid email and password", "Click Sign In"],
                "expected_result": "Redirect to /app/overview with HTTP 200",
            },
            {
                "case_id": "TC-AUTH-2",
                "title": "Logout clears session cookie",
                "priority": "P1",
                "steps": ["Click Logout"],
                "expected_result": "Session cookie deleted and redirected to /login",
            },
            {
                "case_id": "TC-AUTH-2B",
                "title": "Logout clears session cookie",
                "priority": "P1",
                "steps": ["Click Logout button"],
                "expected_result": "Session cookie deleted and redirected to /login",
            },
        ],
    }
    src_b = {
        "set_id": "set_binh",
        "label": "Binh Suite",
        "author_member": "binh",
        "testcases": [
            {
                "case_id": "TC-AUTH-1",
                "title": "Login with valid credentials",
                "priority": "P2",  # Conflict on priority + expected_result + preconditions + steps
                "preconditions": ["Account unlocked and MFA disabled"],
                "steps": ["Navigate to mobile app login", "Submit credentials via OAuth"],
                "expected_result": "Return JSON token payload with HTTP 201",
            },
            {
                "case_id": "TC-SEARCH-1",
                "title": "Search documents by keyword",
                "priority": "P1",
                "steps": ["Type keyword", "Press Enter"],
                "expected_result": "Matching documents are listed",
            },
        ],
    }
    src_c = {
        "set_id": "set_kenji",
        "label": "Kenji Suite",
        "author_member": "kenji",
        "testcases": [
            {
                "case_id": "TC-AUTH-1",
                "title": "Login with valid credentials",
                "priority": "P0",
                "preconditions": ["Active account exists"],
                "steps": ["Open /login", "Enter valid email and password", "Click Sign In"],
                "expected_result": "Redirect to /app/overview with HTTP 200",
            },
            {
                "case_id": "TC-SEARCH-1",
                "title": "Search documents by keyword",
                "priority": "P1",
                "steps": ["Type keyword", "Press Enter"],
                "expected_result": "Matching documents are listed",
            },
            {
                "case_id": "TC-SSO-9",
                "title": "SSO token expiration handling",
                "priority": "P1",
                "steps": ["Wait until SSO token expires", "Call protected endpoint"],
                "expected_result": "HTTP 401 and redirect to SSO login",
            },
        ],
    }
    return src_a, src_b, src_c


def test_compare_order_invariance_permutations() -> None:
    """Edge Case #9: [A, B, C], [C, A, B], and [B, C, A] yield identical clusters & metrics."""
    a, b, c = _sample_three_member_sources()
    res_abc = qc_compare.compare_testcase_sources([copy.deepcopy(a), copy.deepcopy(b), copy.deepcopy(c)])
    res_cab = qc_compare.compare_testcase_sources([copy.deepcopy(c), copy.deepcopy(a), copy.deepcopy(b)])
    res_bca = qc_compare.compare_testcase_sources([copy.deepcopy(b), copy.deepcopy(c), copy.deepcopy(a)])

    def _canonical_fingerprint(res: Dict[str, Any]) -> Any:
        return (
            res["summary_metrics"],
            [
                (
                    cl["cluster_id"],
                    cl["classification"],
                    cl["title"],
                    cl["members"],
                    cl["has_within_duplicate"],
                    [(d["field"], d["values_by_member"]) for d in cl["field_diffs"]],
                )
                for cl in res["clusters"]
            ],
        )

    fp_abc = _canonical_fingerprint(res_abc)
    assert _canonical_fingerprint(res_cab) == fp_abc
    assert _canonical_fingerprint(res_bca) == fp_abc


def test_compare_sequential_tc01_id_non_collision() -> None:
    """Edge Case #1: Same `TC-01` ID with unrelated titles (`title_sim < 0.40`) must NOT merge."""
    res = qc_compare.compare_testcase_sources(
        [
            {
                "author_member": "alice",
                "testcases": [
                    {
                        "case_id": "TC-01",
                        "title": "User login with valid email and password",
                        "priority": "P0",
                        "steps": ["Open login page", "Submit credentials"],
                        "expected_result": "User logged into dashboard",
                    }
                ],
            },
            {
                "author_member": "bob",
                "testcases": [
                    {
                        "case_id": "TC-01",
                        "title": "Stripe webhook refund reconciliation batch job",
                        "priority": "P1",
                        "steps": ["Trigger refund webhook", "Inspect ledger table"],
                        "expected_result": "Refund entry persisted in accounting DB",
                    }
                ],
            },
        ]
    )

    assert res["summary_metrics"]["total_clusters"] == 2
    assert res["summary_metrics"]["conflict_count"] == 0
    assert res["summary_metrics"]["consensus_count"] == 0
    assert res["summary_metrics"]["unique_count"] == 2
    assert all(cl["classification"] == "unique" for cl in res["clusters"])


def test_compare_conflict_field_diffs_and_majority_resolution() -> None:
    """Edge Case #5: Conflict captures all field diffs; majority merge picks 2-vs-1 winner."""
    a, b, c = _sample_three_member_sources()
    res = qc_compare.compare_testcase_sources([a, b, c])

    login_cluster = next(
        cl for cl in res["clusters"] if "Login with valid credentials" in cl["title"]
    )
    assert login_cluster["classification"] == "conflict"
    assert sorted(login_cluster["members"]) == ["alice", "binh", "kenji"]

    diff_fields = {d["field"]: d for d in login_cluster["field_diffs"]}
    assert {"priority", "preconditions", "steps", "expected_result"}.issubset(diff_fields.keys())
    assert diff_fields["priority"]["values_by_member"] == {
        "alice": "P0",
        "binh": "P2",
        "kenji": "P0",
    }
    assert "HTTP 200" in diff_fields["expected_result"]["values_by_member"]["alice"]
    assert "HTTP 201" in diff_fields["expected_result"]["values_by_member"]["binh"]

    # Majority strategy resolves 2-vs-1 conflict to Alice & Kenji's agreed values
    merged = qc_compare._build_merged_cases(
        res,
        include_unanimous=True,
        include_unique=True,
        default_conflict_strategy="majority",
    )
    merged_login = next(it for it in merged if "Login with valid credentials" in it["title"])
    assert merged_login["priority"] == "P0"
    assert merged_login["expected_result"] == "Redirect to /app/overview with HTTP 200"
    assert merged_login["preconditions"] == ["Active account exists"]


def test_compare_within_member_duplicates_coverage_gaps_and_metrics() -> None:
    """Within-member duplicates (>=0.88), unique coverage gaps, pairwise overlap & agreement score."""
    a, b, c = _sample_three_member_sources()
    res = qc_compare.compare_testcase_sources([a, b, c])
    metrics = res["summary_metrics"]

    # Consensus: "Search documents by keyword" (binh + kenji)
    assert metrics["consensus_count"] == 1
    # Conflict: "Login with valid credentials" (alice + binh + kenji)
    assert metrics["conflict_count"] == 1
    # Unique coverage gap: "SSO token expiration handling" (kenji only)
    assert metrics["unique_count"] == 1
    # Duplicate within member: Alice's repeated Logout case
    assert metrics["duplicate_within_member_count"] == 1
    assert metrics["duplicate_cluster_count"] == 1

    logout_cluster = next(cl for cl in res["clusters"] if "Logout" in cl["title"])
    assert logout_cluster["classification"] == "duplicate"
    assert logout_cluster["has_within_duplicate"] is True
    assert all(entry["is_within_duplicate"] is True for entry in logout_cluster["entries"])

    sso_cluster = next(cl for cl in res["clusters"] if "SSO token expiration" in cl["title"])
    assert sso_cluster["classification"] == "unique"
    assert sso_cluster["members"] == ["kenji"]

    # Agreement score = 100 * consensus / (consensus + conflict + unique) = 100 * 1 / 3 = 33.3
    assert metrics["agreement_score"] == 33.3

    # Pairwise overlap matrix symmetry and diagonal
    ov = metrics["pairwise_overlap"]
    for m in ("alice", "binh", "kenji"):
        assert ov[m][m] == 100.0
    assert ov["alice"]["binh"] == ov["binh"]["alice"]
    assert ov["binh"]["kenji"] == ov["kenji"]["binh"]
    # binh (2 clusters: login, search) & kenji (3 clusters: login, search, sso) share 2 of 3 = 66.7%
    assert ov["binh"]["kenji"] == 66.7
    assert metrics["member_coverage"]["kenji"]["cluster_count"] == 3


def test_compare_duplicate_author_member_disambiguation() -> None:
    """Edge Case #8: Repeated `author_member` label is disambiguated cleanly (`alice (set 1)` / `(set 2)`)."""
    res = qc_compare.compare_testcase_sources(
        [
            {
                "set_id": "s1",
                "label": "Alice v1",
                "author_member": "alice",
                "testcases": [
                    {"case_id": "TC-1", "title": "Create order", "priority": "P1", "expected_result": "Order created"}
                ],
            },
            {
                "set_id": "s2",
                "label": "Alice v2",
                "author_member": "alice",
                "testcases": [
                    {"case_id": "TC-1", "title": "Create order", "priority": "P0", "expected_result": "Order created"}
                ],
            },
        ]
    )
    member_keys = [m["member_key"] for m in res["members"]]
    assert member_keys == ["alice (set 1)", "alice (set 2)"]
    assert res["summary_metrics"]["conflict_count"] == 1
    assert set(res["summary_metrics"]["pairwise_overlap"].keys()) == {
        "alice (set 1)",
        "alice (set 2)",
    }


def test_compare_source_count_boundaries() -> None:
    """Edge Case #7: Reject < 2 sources and > 20 sources with validation error."""
    single = [{"author_member": "alice", "testcases": [{"title": "Only one"}]}]
    with pytest.raises(qc_compare.QcCompareValidationError) as exc_low:
        qc_compare.compare_testcase_sources(single)
    assert exc_low.value.code == "invalid_source_count"

    with pytest.raises(qc_compare.QcCompareValidationError) as exc_zero:
        qc_compare.compare_testcase_sources([])
    assert exc_zero.value.code == "invalid_source_count"

    too_many = [
        {"author_member": f"m{i}", "testcases": [{"title": f"Case {i}"}]}
        for i in range(21)
    ]
    with pytest.raises(qc_compare.QcCompareValidationError) as exc_high:
        qc_compare.compare_testcase_sources(too_many)
    assert exc_high.value.code == "invalid_source_count"


# ---------------------------------------------------------------------------
# 3. End-to-End REST API Lifecycle (`/qa/testcase-sets*`, `/qa/compare`, `/qa/comparisons*`)
# ---------------------------------------------------------------------------


def test_api_testcase_sets_crud_upload_and_security_rejections(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Upload + inline create + list + get + delete + 400 on macro & Zip-Slip uploads."""
    extra_env = {"PB_TEMPLATES_DIR": str(tmp_path / "tpl_blobs")}
    with make_ges_client(monkeypatch, tmp_path, extra_env=extra_env) as (client, _env):
        seed_account("qc_lead", role_preset="qc", allowed_projects="proj_cmp")
        qc_hdr = _auth_header(login_session(client, "qc_lead"))

        # 1. Upload XLSX set
        xlsx_bytes = _make_xlsx_bytes(
            [
                ["Banner Row"],
                ["Mã TC", "Tên kịch bản", "Độ ưu tiên", "Các bước", "Kết quả mong đợi"],
                ["TC-01", "Đăng nhập thành công", "P0", "Nhập user/pass", "HTTP 200"],
                ["TC-02", "Đăng xuất hệ thống", "P1", "Nhấn đăng xuất", "Xóa phiên đăng nhập"],
            ]
        )
        up_res = client.post(
            "/qa/testcase-sets/upload",
            data={
                "project_id": "proj_cmp",
                "branch": "main",
                "author_member": "binh",
                "title": "Binh Auth Suite",
            },
            files={
                "file": (
                    "binh_auth.xlsx",
                    xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            headers=qc_hdr,
        )
        assert up_res.status_code == 201, up_res.text
        up_body = up_res.json()
        set1_id = up_body["set"]["id"]
        assert up_body["set"]["testcase_count"] == 2
        assert up_body["detected_headers"]["Mã TC"] == "case_id"

        # 2. Inline JSON set create
        inline_res = client.post(
            "/qa/testcase-sets",
            json={
                "project_id": "proj_cmp",
                "title": "Alice Inline Suite",
                "author_member": "alice",
                "testcases": [
                    {
                        "case_id": "TC-01",
                        "title": "Đăng nhập thành công",
                        "priority": "P1",
                        "steps": ["Nhập user/pass"],
                        "expected_result": "HTTP 200",
                    }
                ],
            },
            headers=qc_hdr,
        )
        assert inline_res.status_code == 201, inline_res.text
        set2_id = inline_res.json()["set"]["id"]

        # 3. List sets (omits heavy testcases) & filter by author_member
        list_res = client.get("/qa/testcase-sets?project_id=proj_cmp", headers=qc_hdr)
        assert list_res.status_code == 200
        assert list_res.json()["total"] == 2
        assert all("testcases" not in s for s in list_res.json()["sets"])

        filtered = client.get(
            "/qa/testcase-sets?project_id=proj_cmp&author_member=binh", headers=qc_hdr
        )
        assert filtered.status_code == 200
        assert filtered.json()["total"] == 1
        assert filtered.json()["sets"][0]["id"] == set1_id

        # 4. Get full set detail
        detail_res = client.get(
            f"/qa/testcase-sets/{set1_id}?project_id=proj_cmp", headers=qc_hdr
        )
        assert detail_res.status_code == 200
        assert len(detail_res.json()["testcases"]) == 2

        # 5. Delete set & verify 404
        del_res = client.delete(
            f"/qa/testcase-sets/{set2_id}?project_id=proj_cmp", headers=qc_hdr
        )
        assert del_res.status_code == 200
        assert del_res.json()["status"] == "deleted"
        assert (
            client.get(
                f"/qa/testcase-sets/{set2_id}?project_id=proj_cmp", headers=qc_hdr
            ).status_code
            == 404
        )

        # 6. Security rejections -> 400 for .xlsm, spoofed vbaProject.bin, Zip-Slip
        for bad_name, bad_bytes in (
            ("macro.xlsm", xlsx_bytes),
            ("spoofed.xlsx", _make_spoofed_macro_xlsx_bytes()),
            ("zipslip.xlsx", _make_zip_slip_xlsx_bytes()),
        ):
            bad_res = client.post(
                "/qa/testcase-sets/upload",
                data={"project_id": "proj_cmp", "author_member": "mallory"},
                files={"file": (bad_name, bad_bytes, "application/octet-stream")},
                headers=qc_hdr,
            )
            assert bad_res.status_code == 400, f"Expected 400 for {bad_name}, got {bad_res.status_code}: {bad_res.text}"


def test_api_compare_json_multipart_list_omits_clusters_and_boundaries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Compare via JSON (`set_ids` + `uat_cycle_ids` + `inline_sources`) AND multipart `files`."""
    extra_env = {"PB_TEMPLATES_DIR": str(tmp_path / "tpl_blobs")}
    with make_ges_client(monkeypatch, tmp_path, extra_env=extra_env) as (client, _env):
        seed_account("qc_cmp", role_preset="qc", allowed_projects="proj_cmp2")
        qc_hdr = _auth_header(login_session(client, "qc_cmp"))

        # Seed 1 saved set + 1 UAT cycle with execution
        set_resp = client.post(
            "/qa/testcase-sets",
            json={
                "project_id": "proj_cmp2",
                "title": "Alice Set",
                "author_member": "alice",
                "testcases": [
                    {
                        "case_id": "TC-01",
                        "title": "Checkout payment success",
                        "priority": "P0",
                        "steps": ["Add item", "Pay"],
                        "expected_result": "Order confirmed",
                    }
                ],
            },
            headers=qc_hdr,
        )
        assert set_resp.status_code == 201
        set_id = set_resp.json()["set"]["id"]

        cyc_resp = client.post(
            "/qa/uat/cycles",
            json={"project_id": "proj_cmp2", "name": "Baseline UAT", "release_tag": "v1.0"},
            headers=qc_hdr,
        )
        assert cyc_resp.status_code == 200
        cycle_id = cyc_resp.json()["id"]

        ex_resp = client.post(
            f"/qa/uat/cycles/{cycle_id}/executions",
            json={
                "project_id": "proj_cmp2",
                "title": "Checkout payment success",
                "priority": "P0",
                "severity": "critical",
                "steps": ["Add item", "Pay"],
                "expected_result": "Order confirmed",
            },
            headers=qc_hdr,
        )
        assert ex_resp.status_code == 200

        # Boundary checks: < 2 sources -> 400, > 20 sources -> 400
        res_too_few = client.post(
            "/qa/compare",
            json={"project_id": "proj_cmp2", "set_ids": [set_id]},
            headers=qc_hdr,
        )
        assert res_too_few.status_code == 400

        res_too_many = client.post(
            "/qa/compare",
            json={
                "project_id": "proj_cmp2",
                "inline_sources": [
                    {"author_member": f"u{i}", "testcases": [{"title": f"TC {i}"}]}
                    for i in range(21)
                ],
            },
            headers=qc_hdr,
        )
        assert res_too_many.status_code == 400

        # Compare via JSON combining set_ids + uat_cycle_ids + inline_sources
        cmp_json = client.post(
            "/qa/compare",
            json={
                "project_id": "proj_cmp2",
                "title": "Triple Source Compare",
                "set_ids": [set_id],
                "uat_cycle_ids": [cycle_id],
                "inline_sources": [
                    {
                        "author_member": "kenji",
                        "label": "Kenji Inline",
                        "testcases": [
                            {
                                "case_id": "TC-02",
                                "title": "Refund declined card",
                                "priority": "P1",
                                "steps": ["Submit invalid card"],
                                "expected_result": "HTTP 402 payment required",
                            }
                        ],
                    }
                ],
            },
            headers=qc_hdr,
        )
        assert cmp_json.status_code == 201, cmp_json.text
        cmp_body = cmp_json.json()
        cmp_id = cmp_body["comparison_id"]
        assert len(cmp_body["members"]) == 3
        assert cmp_body["summary_metrics"]["consensus_count"] == 1
        assert cmp_body["summary_metrics"]["unique_count"] == 1

        # Compare via multipart repeated `files` + `authors_json` + `meta_json`
        csv_a = (
            "ID,Title,Priority,Steps,Expected Result\n"
            "TC-1,Create user profile,P1,Fill form and submit,User profile saved\n"
        ).encode("utf-8")
        csv_b = (
            "Mã TC,Tên kịch bản,Độ ưu tiên,Các bước,Kết quả mong đợi\n"
            "TC-1,Create user profile,P0,Fill form and submit,User profile saved\n"
        ).encode("utf-8")
        cmp_mp = client.post(
            "/qa/compare",
            data={
                "meta_json": json.dumps({"project_id": "proj_cmp2", "title": "Multipart Compare"}),
                "authors_json": json.dumps(["alice", "binh"]),
            },
            files=[
                ("files", ("alice.csv", csv_a, "text/csv")),
                ("files", ("binh.csv", csv_b, "text/csv")),
            ],
            headers=qc_hdr,
        )
        assert cmp_mp.status_code == 201, cmp_mp.text
        mp_body = cmp_mp.json()
        mp_id = mp_body["comparison_id"]
        assert mp_body["summary_metrics"]["conflict_count"] == 1

        # GET /qa/comparisons omits heavy `clusters` field while GET /qa/comparisons/{id} includes it
        list_res = client.get("/qa/comparisons?project_id=proj_cmp2", headers=qc_hdr)
        assert list_res.status_code == 200
        comps = list_res.json()["comparisons"]
        assert len(comps) == 2
        assert all("clusters" not in c for c in comps)

        det_res = client.get(f"/qa/comparisons/{cmp_id}?project_id=proj_cmp2", headers=qc_hdr)
        assert det_res.status_code == 200
        det_body = det_res.json()
        assert "clusters" in det_body and len(det_body["clusters"]) == 2
        assert "resolutions" in det_body

        # Delete comparison
        del_res = client.delete(f"/qa/comparisons/{mp_id}?project_id=proj_cmp2", headers=qc_hdr)
        assert del_res.status_code == 200
        assert (
            client.get(f"/qa/comparisons/{mp_id}?project_id=proj_cmp2", headers=qc_hdr).status_code
            == 404
        )


def test_api_resolve_conflicts_merge_golden_suite_and_push_to_uat_cycle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """PATCH resolutions -> POST merge Golden Suite -> push to UAT cycle & verify executions."""
    extra_env = {"PB_TEMPLATES_DIR": str(tmp_path / "tpl_blobs")}
    with make_ges_client(monkeypatch, tmp_path, extra_env=extra_env) as (client, _env):
        seed_account("qc_merge", role_preset="qc", allowed_projects="proj_merge")
        qc_hdr = _auth_header(login_session(client, "qc_merge"))

        # Run comparison with 1 conflict, 1 consensus, 1 unique gap
        a, b, c = _sample_three_member_sources()
        cmp_res = client.post(
            "/qa/compare",
            json={
                "project_id": "proj_merge",
                "title": "Release v4.2 Golden Merge",
                "inline_sources": [a, b, c],
            },
            headers=qc_hdr,
        )
        assert cmp_res.status_code == 201, cmp_res.text
        cmp_data = cmp_res.json()
        cmp_id = cmp_data["comparison_id"]

        conflict_cl = next(
            cl for cl in cmp_data["clusters"] if cl["classification"] == "conflict"
        )
        unique_cl = next(
            cl for cl in cmp_data["clusters"] if cl["classification"] == "unique"
        )

        # Invalid cluster_id rejected with 400
        bad_patch = client.patch(
            f"/qa/comparisons/{cmp_id}/resolutions",
            json={
                "project_id": "proj_merge",
                "resolutions": [
                    {"cluster_id": "cmp_nonexistent", "action": "keep_member", "chosen_member": "alice"}
                ],
            },
            headers=qc_hdr,
        )
        assert bad_patch.status_code == 400

        # Valid resolution: keep_member on conflict + merge_custom on unique
        patch_res = client.patch(
            f"/qa/comparisons/{cmp_id}/resolutions",
            json={
                "project_id": "proj_merge",
                "resolutions": [
                    {
                        "cluster_id": conflict_cl["cluster_id"],
                        "action": "keep_member",
                        "chosen_member": "alice",
                        "note": "Alice P0 spec is authoritative",
                    },
                    {
                        "cluster_id": unique_cl["cluster_id"],
                        "action": "merge_custom",
                        "merged_case": {
                            "case_id": "TC-SSO-GOLDEN",
                            "title": "SSO token expiration handling (Golden)",
                            "priority": "P0",
                            "steps": ["Expire SSO token", "Invoke /api/me"],
                            "expected_result": "HTTP 401 and redirect to IdP",
                        },
                    },
                ],
            },
            headers=qc_hdr,
        )
        assert patch_res.status_code == 200, patch_res.text
        patch_body = patch_res.json()
        assert patch_body["status"] == "resolving"
        assert patch_body["resolved_count"] == 2
        assert patch_body["unresolved_conflicts"] == 0

        # Create target UAT cycle
        cyc_res = client.post(
            "/qa/uat/cycles",
            json={"project_id": "proj_merge", "name": "v4.2 UAT Execution", "release_tag": "v4.2"},
            headers=qc_hdr,
        )
        assert cyc_res.status_code == 200
        cycle_id = cyc_res.json()["id"]

        # Merge Golden Suite + push directly into UAT cycle
        merge_res = client.post(
            f"/qa/comparisons/{cmp_id}/merge",
            json={
                "project_id": "proj_merge",
                "merged_title": "v4.2 Golden Suite",
                "include_unanimous": True,
                "include_unique": True,
                "default_conflict_strategy": "highest_priority",
                "push_to_cycle_id": cycle_id,
            },
            headers=qc_hdr,
        )
        assert merge_res.status_code == 200, merge_res.text
        merge_body = merge_res.json()
        assert merge_body["status"] == "pushed_uat"
        assert merge_body["pushed_cycle_id"] == cycle_id
        assert merge_body["merged_count"] >= 3
        assert merge_body["added_executions_count"] == merge_body["merged_count"]

        # Verify merged_golden set exists
        mset_res = client.get(
            f"/qa/testcase-sets/{merge_body['merged_set_id']}?project_id=proj_merge",
            headers=qc_hdr,
        )
        assert mset_res.status_code == 200
        assert mset_res.json()["source_type"] == "merged_golden"
        assert mset_res.json()["testcase_count"] == merge_body["merged_count"]

        # Verify rows actually landed in GET /qa/uat/cycles/{cycle_id}/executions
        execs_res = client.get(
            f"/qa/uat/cycles/{cycle_id}/executions?project_id=proj_merge",
            headers=qc_hdr,
        )
        assert execs_res.status_code == 200, execs_res.text
        execs = execs_res.json()["executions"]
        assert len(execs) == merge_body["merged_count"]
        titles = {e["title"] for e in execs}
        assert "Login with valid credentials" in titles
        assert "SSO token expiration handling (Golden)" in titles
        assert "Search documents by keyword" in titles


def test_api_export_comparison_xlsx_cwe1236_md_and_uploaded_qc_template(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Edge Case #10: Export multi-sheet XLSX (5 sheets + CWE-1236 + safe headers), MD, and template-filled XLSX."""
    extra_env = {"PB_TEMPLATES_DIR": str(tmp_path / "tpl_blobs")}
    with make_ges_client(monkeypatch, tmp_path, extra_env=extra_env) as (client, _env):
        seed_account("qc_exp", role_preset="qc", allowed_projects="proj_exp")
        qc_hdr = _auth_header(login_session(client, "qc_exp"))

        formula_title = "=CMD|' /C calc'!A0"
        formula_expected = "+1+1; @SUM(A1:A5)"
        cmp_res = client.post(
            "/qa/compare",
            json={
                "project_id": "proj_exp",
                "title": "Security Export Compare",
                "inline_sources": [
                    {
                        "author_member": "alice",
                        "testcases": [
                            {
                                "case_id": "TC-SEC-1",
                                "title": formula_title,
                                "priority": "P0",
                                "steps": ["-2+3 malicious step"],
                                "expected_result": formula_expected,
                                "notes": "@IMPORTXML('http://evil')",
                            }
                        ],
                    },
                    {
                        "author_member": "bob",
                        "testcases": [
                            {
                                "case_id": "TC-SEC-1",
                                "title": formula_title,
                                "priority": "P2",
                                "steps": ["-2+3 malicious step"],
                                "expected_result": "Normal result",
                            },
                            {
                                "case_id": "TC-GAP-1",
                                "title": "Bob unique coverage gap",
                                "priority": "P1",
                                "steps": ["Check gap"],
                                "expected_result": "Gap verified",
                            },
                        ],
                    },
                ],
            },
            headers=qc_hdr,
        )
        assert cmp_res.status_code == 201, cmp_res.text
        cmp_id = cmp_res.json()["comparison_id"]

        # 1. Export multi-sheet XLSX (all 5 sheets + CWE-1236 + safe headers)
        xlsx_res = client.post(
            f"/qa/comparisons/{cmp_id}/export",
            json={"project_id": "proj_exp", "format": "xlsx"},
            headers=qc_hdr,
        )
        assert xlsx_res.status_code == 200, xlsx_res.text
        assert xlsx_res.headers.get("x-content-type-options") == "nosniff"
        assert xlsx_res.headers.get("content-security-policy") == "sandbox"
        assert "attachment;" in (xlsx_res.headers.get("content-disposition") or "")

        wb = openpyxl.load_workbook(io.BytesIO(xlsx_res.content), data_only=False)
        assert wb.sheetnames == [
            "Summary",
            "Overlap Matrix",
            "Conflicts",
            "Coverage Gaps",
            "Merged Suite",
        ]

        # Inspect Merged Suite & Conflicts for CWE-1236 neutralization
        merged_ws = wb["Merged Suite"]
        merged_vals = [
            cell.value
            for row in merged_ws.iter_rows(min_row=2)
            for cell in row
            if isinstance(cell.value, str)
        ]
        assert any(v == f"'{formula_title}" for v in merged_vals), f"Un-neutralized formula title in {merged_vals}"
        assert any(v == f"'{formula_expected}" for v in merged_vals), f"Un-neutralized expected formula in {merged_vals}"
        # Zero dangerous raw formula cells across EVERY sheet
        for sname in wb.sheetnames:
            ws = wb[sname]
            for row in ws.iter_rows():
                for cell in row:
                    if isinstance(cell.value, str) and cell.value:
                        assert not cell.value.startswith(("=", "+", "-", "@")), (
                            f"Raw CWE-1236 formula cell found in sheet {sname}: {cell.value!r}"
                        )

        # 2. Export Markdown report
        md_res = client.post(
            f"/qa/comparisons/{cmp_id}/export",
            json={"project_id": "proj_exp", "format": "md"},
            headers=qc_hdr,
        )
        assert md_res.status_code == 200
        assert md_res.headers.get("x-content-type-options") == "nosniff"
        assert md_res.headers.get("content-security-policy") == "sandbox"
        md_text = md_res.text
        for heading in ("## Summary", "## Overlap Matrix", "## Conflicts", "## Coverage Gaps", "## Merged Golden Suite"):
            assert heading in md_text

        # 3. Export into uploaded corporate QC `.xlsx` template
        uploaded_tpl = _upload_qc_xlsx_template(client, qc_hdr, "proj_exp", template_key="qc_cmp_tpl")
        tpl_exp_res = client.post(
            f"/qa/comparisons/{cmp_id}/export",
            json={
                "project_id": "proj_exp",
                "format": "xlsx",
                "template_id": uploaded_tpl["id"],
            },
            headers=qc_hdr,
        )
        assert tpl_exp_res.status_code == 200, tpl_exp_res.text
        assert tpl_exp_res.headers.get("x-content-type-options") == "nosniff"
        assert tpl_exp_res.headers.get("content-security-policy") == "sandbox"

        wb_tpl = openpyxl.load_workbook(io.BytesIO(tpl_exp_res.content), data_only=False)
        ws_tpl = wb_tpl["QC_Template"]
        # Template headers on row 2 preserved verbatim
        row2_headers = [ws_tpl.cell(row=2, column=c).value for c in range(1, 8)]
        assert row2_headers == [
            "Mã TC",
            "Tên kịch bản",
            "Tiền điều kiện",
            "Các bước",
            "Kết quả mong đợi",
            "Độ ưu tiên",
            "Ghi chú",
        ]
        # Data rows populated starting row 3 with CWE-1236 neutralized
        data_vals = [
            cell.value
            for row in ws_tpl.iter_rows(min_row=3)
            for cell in row
            if isinstance(cell.value, str) and cell.value
        ]
        assert any(v == f"'{formula_title}" for v in data_vals), f"Missing neutralized title in template export: {data_vals}"
        assert all(not v.startswith(("=", "+", "-", "@")) for v in data_vals)


# ---------------------------------------------------------------------------
# 4. Template-Aware Test Case Generation & Export
# ---------------------------------------------------------------------------


def test_api_generate_testcases_with_template_save_as_set_and_template_xlsx_export(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """POST /qa/generate-testcases (`template_id` + `save_as_set=true`) & `/qa/export-testcases-xlsx`."""
    extra_env = {"PB_TEMPLATES_DIR": str(tmp_path / "tpl_blobs")}
    with make_ges_client(monkeypatch, tmp_path, extra_env=extra_env) as (client, _env):
        seed_account("qc_gen", role_preset="qc", allowed_projects="proj_gen")
        qc_hdr = _auth_header(login_session(client, "qc_gen"))

        tpl = _upload_qc_xlsx_template(
            client, qc_hdr, "proj_gen", template_key="qc_gen_tpl", is_default=True
        )

        # 1. Generate testcases with template_id + save_as_set=true
        gen_res = client.post(
            "/qa/generate-testcases",
            json={
                "project_id": "proj_gen",
                "prompt": (
                    "## Payment Checkout\n"
                    "REQ-PAY-10: System must reject expired credit cards with HTTP 402.\n"
                    "Given authenticated user with items in cart\n"
                    "When user submits POST /checkout with valid card\n"
                    "Then system returns HTTP 200 and order receipt"
                ),
                "use_llm": False,
                "include_source_code": False,
                "template_id": tpl["id"],
                "save_as_set": True,
                "set_title": "AI Generated Checkout Set",
                "author_member": "qc_gen",
            },
            headers=qc_hdr,
        )
        assert gen_res.status_code == 200, gen_res.text
        gen_body = gen_res.json()
        assert gen_body["total"] >= 1
        assert gen_body["template_applied"] is not None
        assert gen_body["template_applied"]["id"] == tpl["id"]
        assert gen_body["template_applied"]["format_type"] == "xlsx"
        assert gen_body["saved_set_id"]

        # Retrieve saved set via GET /qa/testcase-sets/{saved_set_id}
        set_res = client.get(
            f"/qa/testcase-sets/{gen_body['saved_set_id']}?project_id=proj_gen",
            headers=qc_hdr,
        )
        assert set_res.status_code == 200, set_res.text
        set_data = set_res.json()
        assert set_data["title"] == "AI Generated Checkout Set"
        assert set_data["author_member"] == "qc_gen"
        assert set_data["source_type"] == "ai_generated"
        assert set_data["template_id"] == tpl["id"]
        assert set_data["testcase_count"] == gen_body["total"]

        # 2. Export testcases via POST /qa/export-testcases-xlsx with uploaded QC template & CWE-1236 payload
        exp_res = client.post(
            "/qa/export-testcases-xlsx",
            json={
                "project_id": "proj_gen",
                "title": "Checkout Matrix",
                "template_id": tpl["id"],
                "testcases": [
                    {
                        "case_id": "TC-EXP-1",
                        "title": '=HYPERLINK("http://evil.local","Click")',
                        "preconditions": ["Cart has 1 item"],
                        "steps": ["1. Submit checkout"],
                        "expected_result": "+CMD|' /C calc'!A0",
                        "priority": "P0",
                        "notes": "-unsafe note",
                    }
                ],
            },
            headers=qc_hdr,
        )
        assert exp_res.status_code == 200, exp_res.text
        assert exp_res.headers.get("x-content-type-options") == "nosniff"
        assert exp_res.headers.get("content-security-policy") == "sandbox"

        wb = openpyxl.load_workbook(io.BytesIO(exp_res.content), data_only=False)
        ws = wb["QC_Template"]
        # Corporate template headers & banner preserved
        assert "CORPORATE QA TEST CASE MATRIX" in str(ws["A1"].value or "")
        assert [ws.cell(row=2, column=c).value for c in range(1, 8)] == [
            "Mã TC",
            "Tên kịch bản",
            "Tiền điều kiện",
            "Các bước",
            "Kết quả mong đợi",
            "Độ ưu tiên",
            "Ghi chú",
        ]
        # Row 3 populated with neutralized CWE-1236 payloads
        assert ws.cell(row=3, column=1).value == "TC-EXP-1"
        assert ws.cell(row=3, column=2).value == '\'=HYPERLINK("http://evil.local","Click")'
        assert ws.cell(row=3, column=5).value == "'+CMD|' /C calc'!A0"
        assert ws.cell(row=3, column=6).value == "P0"
        assert ws.cell(row=3, column=7).value == "'-unsafe note"


# ---------------------------------------------------------------------------
# 5. RBAC & `tester` Alias Matrix (`INV-RBAC-01..03`) + Rate Limit (`429`)
# ---------------------------------------------------------------------------


def test_rbac_tester_alias_resolves_as_qc_with_full_permissions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """INV-RBAC-01: `tester` resolves cleanly as `qc` with full compare & UAT permissions."""
    preset = get_preset("tester")
    assert preset.role_preset == "qc"
    assert preset.default_route == "/app/qa/workbench"
    assert "qa:run" in preset.capabilities
    assert "uat:write" in preset.capabilities

    extra_env = {"PB_TEMPLATES_DIR": str(tmp_path / "tpl_blobs")}
    with make_ges_client(monkeypatch, tmp_path, extra_env=extra_env) as (client, _env):
        acct = seed_account("tester_user", role_preset="tester", allowed_projects="proj_tst")
        assert acct["role_preset"] == "qc"
        assert acct["primary_persona"] == "qc"
        hdr = _auth_header(login_session(client, "tester_user"))

        # Create set, compare, resolve, merge + push to UAT, export, delete
        s_res = client.post(
            "/qa/testcase-sets",
            json={
                "project_id": "proj_tst",
                "title": "Tester Set",
                "author_member": "tester_user",
                "testcases": [{"case_id": "TC-1", "title": "Smoke login", "expected_result": "200 OK"}],
            },
            headers=hdr,
        )
        assert s_res.status_code == 201, s_res.text
        set_id = s_res.json()["set"]["id"]

        cmp_res = client.post(
            "/qa/compare",
            json={
                "project_id": "proj_tst",
                "set_ids": [set_id],
                "inline_sources": [
                    {
                        "author_member": "peer_qc",
                        "testcases": [{"case_id": "TC-1", "title": "Smoke login", "priority": "P0", "expected_result": "200 OK"}],
                    }
                ],
            },
            headers=hdr,
        )
        assert cmp_res.status_code == 201, cmp_res.text
        cmp_id = cmp_res.json()["comparison_id"]

        cyc_res = client.post(
            "/qa/uat/cycles",
            json={"project_id": "proj_tst", "name": "Tester Cycle"},
            headers=hdr,
        )
        assert cyc_res.status_code == 200
        cycle_id = cyc_res.json()["id"]

        merge_res = client.post(
            f"/qa/comparisons/{cmp_id}/merge",
            json={"project_id": "proj_tst", "push_to_cycle_id": cycle_id},
            headers=hdr,
        )
        assert merge_res.status_code == 200, merge_res.text
        assert merge_res.json()["status"] == "pushed_uat"

        exp_res = client.post(
            f"/qa/comparisons/{cmp_id}/export",
            json={"project_id": "proj_tst", "format": "md"},
            headers=hdr,
        )
        assert exp_res.status_code == 200

        del_res = client.delete(f"/qa/comparisons/{cmp_id}?project_id=proj_tst", headers=hdr)
        assert del_res.status_code == 200


def test_rbac_client_auditor_trainee_readers_and_developer_matrix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """INV-RBAC-02: Verify 403 blocks for client, auditor, trainee, kb_reader, doc_reader, and dev UAT push."""
    extra_env = {"PB_TEMPLATES_DIR": str(tmp_path / "tpl_blobs")}
    with make_ges_client(monkeypatch, tmp_path, extra_env=extra_env) as (client, _env):
        proj = "proj_rbac"
        seed_account("qc_owner", role_preset="qc", allowed_projects=proj)
        seed_account("client_u", role_preset="client", allowed_projects=proj)
        seed_account("auditor_u", role_preset="auditor", allowed_projects=proj)
        seed_account("trainee_u", role_preset="trainee", allowed_projects=proj)
        seed_account("kb_u", role_preset="developer", allowed_projects=proj)
        seed_account("doc_u", role_preset="developer", allowed_projects=proj)
        seed_account("dev_u", role_preset="developer", allowed_projects=proj)

        upsert_project_membership("kb_u", proj, "kb_reader", granted_by="admin")
        upsert_project_membership("doc_u", proj, "doc_reader", granted_by="admin")

        qc_hdr = _auth_header(login_session(client, "qc_owner"))
        client_hdr = _auth_header(login_session(client, "client_u"))
        auditor_hdr = _auth_header(login_session(client, "auditor_u"))
        trainee_hdr = _auth_header(login_session(client, "trainee_u"))
        kb_hdr = _auth_header(login_session(client, "kb_u"))
        doc_hdr = _auth_header(login_session(client, "doc_u"))
        dev_hdr = _auth_header(login_session(client, "dev_u"))

        # Seed a testcase set, comparison, and UAT cycle as QC owner
        s_res = client.post(
            "/qa/testcase-sets",
            json={
                "project_id": proj,
                "title": "Seeded Set",
                "author_member": "qc_owner",
                "testcases": [{"case_id": "TC-1", "title": "Login flow", "expected_result": "200"}],
            },
            headers=qc_hdr,
        )
        assert s_res.status_code == 201
        set_id = s_res.json()["set"]["id"]

        cmp_res = client.post(
            "/qa/compare",
            json={
                "project_id": proj,
                "set_ids": [set_id],
                "inline_sources": [
                    {
                        "author_member": "peer",
                        "testcases": [{"case_id": "TC-1", "title": "Login flow", "priority": "P0", "expected_result": "200"}],
                    }
                ],
            },
            headers=qc_hdr,
        )
        assert cmp_res.status_code == 201
        cmp_id = cmp_res.json()["comparison_id"]
        cluster_id = cmp_res.json()["clusters"][0]["cluster_id"]

        cyc_res = client.post(
            "/qa/uat/cycles",
            json={"project_id": proj, "name": "RBAC Cycle"},
            headers=qc_hdr,
        )
        assert cyc_res.status_code == 200
        cycle_id = cyc_res.json()["id"]

        csv_upload = b"ID,Title,Expected\nTC-9,Sample,OK\n"

        # 1. Client gets 403 on ALL /qa/testcase-sets* and /qa/compare* endpoints (GET & mutations)
        assert client.get(f"/qa/testcase-sets?project_id={proj}", headers=client_hdr).status_code == 403
        assert client.get(f"/qa/testcase-sets/{set_id}?project_id={proj}", headers=client_hdr).status_code == 403
        assert client.post(
            "/qa/testcase-sets",
            json={"project_id": proj, "title": "No", "author_member": "c", "testcases": [{"title": "x"}]},
            headers=client_hdr,
        ).status_code == 403
        assert client.post(
            "/qa/testcase-sets/upload",
            data={"project_id": proj, "author_member": "c"},
            files={"file": ("c.csv", csv_upload, "text/csv")},
            headers=client_hdr,
        ).status_code == 403
        assert client.delete(f"/qa/testcase-sets/{set_id}?project_id={proj}", headers=client_hdr).status_code == 403
        assert client.post(
            "/qa/compare",
            json={
                "project_id": proj,
                "inline_sources": [
                    {"author_member": "a", "testcases": [{"title": "x"}]},
                    {"author_member": "b", "testcases": [{"title": "x"}]},
                ],
            },
            headers=client_hdr,
        ).status_code == 403
        assert client.get(f"/qa/comparisons?project_id={proj}", headers=client_hdr).status_code == 403
        assert client.get(f"/qa/comparisons/{cmp_id}?project_id={proj}", headers=client_hdr).status_code == 403
        assert client.patch(
            f"/qa/comparisons/{cmp_id}/resolutions",
            json={"project_id": proj, "resolutions": [{"cluster_id": cluster_id, "action": "drop"}]},
            headers=client_hdr,
        ).status_code == 403
        assert client.post(
            f"/qa/comparisons/{cmp_id}/merge",
            json={"project_id": proj},
            headers=client_hdr,
        ).status_code == 403
        assert client.post(
            f"/qa/comparisons/{cmp_id}/export",
            json={"project_id": proj, "format": "md"},
            headers=client_hdr,
        ).status_code == 403
        assert client.delete(f"/qa/comparisons/{cmp_id}?project_id={proj}", headers=client_hdr).status_code == 403

        # 2. Auditor, trainee, kb_reader, doc_reader ALL blocked 403 on mutations (POST/PATCH/DELETE)
        for label, hdr in (
            ("auditor", auditor_hdr),
            ("trainee", trainee_hdr),
            ("kb_reader", kb_hdr),
            ("doc_reader", doc_hdr),
        ):
            r1 = client.post(
                "/qa/testcase-sets",
                json={"project_id": proj, "title": "Deny", "author_member": label, "testcases": [{"title": "x"}]},
                headers=hdr,
            )
            assert r1.status_code == 403, f"{label} should be 403 on POST /qa/testcase-sets, got {r1.status_code}"

            r2 = client.post(
                "/qa/testcase-sets/upload",
                data={"project_id": proj, "author_member": label},
                files={"file": ("x.csv", csv_upload, "text/csv")},
                headers=hdr,
            )
            assert r2.status_code == 403, f"{label} should be 403 on POST /qa/testcase-sets/upload, got {r2.status_code}"

            r3 = client.delete(f"/qa/testcase-sets/{set_id}?project_id={proj}", headers=hdr)
            assert r3.status_code == 403, f"{label} should be 403 on DELETE /qa/testcase-sets, got {r3.status_code}"

            r4 = client.post(
                "/qa/compare",
                json={
                    "project_id": proj,
                    "inline_sources": [
                        {"author_member": "a", "testcases": [{"title": "x"}]},
                        {"author_member": "b", "testcases": [{"title": "x"}]},
                    ],
                },
                headers=hdr,
            )
            assert r4.status_code == 403, f"{label} should be 403 on POST /qa/compare, got {r4.status_code}"

            r5 = client.patch(
                f"/qa/comparisons/{cmp_id}/resolutions",
                json={"project_id": proj, "resolutions": [{"cluster_id": cluster_id, "action": "drop"}]},
                headers=hdr,
            )
            assert r5.status_code == 403, f"{label} should be 403 on PATCH resolutions, got {r5.status_code}"

            r6 = client.post(
                f"/qa/comparisons/{cmp_id}/merge",
                json={"project_id": proj},
                headers=hdr,
            )
            assert r6.status_code == 403, f"{label} should be 403 on POST merge, got {r6.status_code}"

            r7 = client.delete(f"/qa/comparisons/{cmp_id}?project_id={proj}", headers=hdr)
            assert r7.status_code == 403, f"{label} should be 403 on DELETE comparison, got {r7.status_code}"

            r8 = client.post(
                "/qa/generate-testcases",
                json={"project_id": proj, "prompt": "Login", "use_llm": False, "save_as_set": True},
                headers=hdr,
            )
            assert r8.status_code == 403, f"{label} should be 403 on generate-testcases save_as_set, got {r8.status_code}"

        # 3. Developer without `uat:write` is blocked 403 on `/merge` WITH `push_to_cycle_id`,
        #    while allowed to merge WITHOUT `push_to_cycle_id` (has `qa:run`).
        dev_push = client.post(
            f"/qa/comparisons/{cmp_id}/merge",
            json={"project_id": proj, "push_to_cycle_id": cycle_id},
            headers=dev_hdr,
        )
        assert dev_push.status_code == 403, f"Developer without uat:write must get 403 on UAT push, got {dev_push.status_code}: {dev_push.text}"

        dev_merge_only = client.post(
            f"/qa/comparisons/{cmp_id}/merge",
            json={"project_id": proj},
            headers=dev_hdr,
        )
        assert dev_merge_only.status_code == 200, dev_merge_only.text


def test_compare_llm_tiebreak_rate_limit_429_with_retry_after(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """INV-SEC-02: Exceeding `PB_COMPARE_LLM_RATE_LIMIT` with `use_llm_tiebreak=true` returns 429 + Retry-After."""
    extra_env = {
        "PB_TEMPLATES_DIR": str(tmp_path / "tpl_blobs"),
        "PB_COMPARE_LLM_RATE_LIMIT": "2",
    }
    qa_uat_routes._compare_llm_rate_limiter.reset()
    with make_ges_client(monkeypatch, tmp_path, extra_env=extra_env) as (client, _env):
        seed_account("qc_rl", role_preset="qc", allowed_projects="proj_rl")
        qc_hdr = _auth_header(login_session(client, "qc_rl"))

        payload = {
            "project_id": "proj_rl",
            "use_llm_tiebreak": True,
            "inline_sources": [
                {"author_member": "alice", "testcases": [{"title": "Login with email"}]},
                {"author_member": "bob", "testcases": [{"title": "Sign in using email address"}]},
            ],
        }
        try:
            r1 = client.post("/qa/compare", json=payload, headers=qc_hdr)
            assert r1.status_code == 201, r1.text
            r2 = client.post("/qa/compare", json=payload, headers=qc_hdr)
            assert r2.status_code == 201, r2.text
            r3 = client.post("/qa/compare", json=payload, headers=qc_hdr)
            assert r3.status_code == 429, f"Expected 429 on 3rd tie-break call, got {r3.status_code}: {r3.text}"
            retry_after = r3.headers.get("retry-after")
            assert retry_after is not None and int(retry_after) >= 1
        finally:
            qa_uat_routes._compare_llm_rate_limiter.reset()


# ---------------------------------------------------------------------------
# 6. Security & P1 Regression Guards (TEST-05-REGRESSION)
# ---------------------------------------------------------------------------


def test_regression_p1_2_merge_with_push_to_cycle_is_idempotent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """P1-2: Calling POST /qa/comparisons/{id}/merge twice with push_to_cycle_id reuses merged_set_id and skips duplicate UAT executions."""
    extra_env = {"PB_TEMPLATES_DIR": str(tmp_path / "tpl_blobs")}
    with make_ges_client(monkeypatch, tmp_path, extra_env=extra_env) as (client, _env):
        proj = "proj_merge_idem"
        seed_account("qc_idem", role_preset="qc", allowed_projects=proj)
        qc_hdr = _auth_header(login_session(client, "qc_idem"))

        a, b, c = _sample_three_member_sources()
        cmp_res = client.post(
            "/qa/compare",
            json={"project_id": proj, "title": "Idempotency Compare", "inline_sources": [a, b, c]},
            headers=qc_hdr,
        )
        assert cmp_res.status_code == 201, cmp_res.text
        cmp_id = cmp_res.json()["comparison_id"]

        cyc_res = client.post(
            "/qa/uat/cycles",
            json={"project_id": proj, "name": "Idempotent Cycle", "release_tag": "v1.0"},
            headers=qc_hdr,
        )
        assert cyc_res.status_code == 200, cyc_res.text
        cycle_id = cyc_res.json()["id"]

        merge_payload = {
            "project_id": proj,
            "merged_title": "Golden Suite Idempotent",
            "include_unanimous": True,
            "include_unique": True,
            "default_conflict_strategy": "highest_priority",
            "push_to_cycle_id": cycle_id,
        }

        # First merge + push
        m1 = client.post(f"/qa/comparisons/{cmp_id}/merge", json=merge_payload, headers=qc_hdr)
        assert m1.status_code == 200, m1.text
        b1 = m1.json()
        assert b1["status"] == "pushed_uat"
        assert b1["merged_count"] >= 3
        assert b1["added_executions_count"] == b1["merged_count"]
        assert b1["skipped_executions_count"] == 0
        first_merged_set_id = b1["merged_set_id"]

        # Second identical merge + push -> MUST reuse merged_set_id & skip all already-pushed executions
        m2 = client.post(f"/qa/comparisons/{cmp_id}/merge", json=merge_payload, headers=qc_hdr)
        assert m2.status_code == 200, m2.text
        b2 = m2.json()
        assert b2["status"] == "pushed_uat"
        assert b2["merged_set_id"] == first_merged_set_id
        assert b2["merged_count"] == b1["merged_count"]
        assert b2["added_executions_count"] == 0
        assert b2["skipped_executions_count"] == b1["merged_count"]

        # Only ONE merged_golden testcase set exists (no duplicate sets)
        sets_res = client.get(
            f"/qa/testcase-sets?project_id={proj}&source_type=merged_golden",
            headers=qc_hdr,
        )
        assert sets_res.status_code == 200, sets_res.text
        assert sets_res.json()["total"] == 1
        assert sets_res.json()["sets"][0]["id"] == first_merged_set_id

        # Cycle contains exact non-duplicated execution count
        execs_res = client.get(
            f"/qa/uat/cycles/{cycle_id}/executions?project_id={proj}",
            headers=qc_hdr,
        )
        assert execs_res.status_code == 200, execs_res.text
        assert len(execs_res.json()["executions"]) == b1["merged_count"]


def test_regression_p1_4_apply_comparison_resolutions_preserves_sequential_interleaved_updates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """P1-4: Sequential/interleaved apply_comparison_resolutions() calls preserve all cluster resolutions cleanly."""
    extra_env = {"PB_TEMPLATES_DIR": str(tmp_path / "tpl_blobs")}
    with make_ges_client(monkeypatch, tmp_path, extra_env=extra_env) as (_client, _env):
        proj = "proj_res_seq"
        a, b, c = _sample_three_member_sources()
        cmp_result = qc_compare.compare_testcase_sources([a, b, c])
        saved = qc_compare.save_comparison(
            proj,
            cmp_result,
            title="Sequential Resolution Integrity",
            created_by="qc_lead",
        )
        cmp_id = saved["comparison_id"]
        clusters = saved["clusters"]
        assert len(clusters) >= 3

        cl_conflict = next(cl for cl in clusters if cl["classification"] == "conflict")
        cl_consensus = next(cl for cl in clusters if cl["classification"] == "consensus")
        cl_unique = next(cl for cl in clusters if cl["classification"] == "unique")

        # Step 1: Resolve conflict cluster with keep_member
        r1 = qc_compare.apply_comparison_resolutions(
            proj,
            cmp_id,
            [
                {
                    "cluster_id": cl_conflict["cluster_id"],
                    "action": "keep_member",
                    "chosen_member": "alice",
                    "note": "Initial pick Alice",
                }
            ],
            actor_username="reviewer_1",
        )
        assert r1["resolved_count"] == 1
        assert r1["unresolved_conflicts"] == 0

        # Step 2: Interleaved update on unique cluster with merge_custom
        r2 = qc_compare.apply_comparison_resolutions(
            proj,
            cmp_id,
            [
                {
                    "cluster_id": cl_unique["cluster_id"],
                    "action": "merge_custom",
                    "merged_case": {
                        "case_id": "TC-SSO-CUSTOM",
                        "title": "SSO token expiration custom merged",
                        "priority": "P0",
                        "steps": ["Expire token", "Call /api/me"],
                        "expected_result": "HTTP 401",
                    },
                    "note": "Custom merged SSO case",
                }
            ],
            actor_username="reviewer_2",
        )
        assert r2["resolved_count"] == 2
        assert cl_conflict["cluster_id"] in r2["resolutions"]
        assert cl_unique["cluster_id"] in r2["resolutions"]

        # Step 3: Interleaved update resolving consensus cluster + updating conflict cluster
        r3 = qc_compare.apply_comparison_resolutions(
            proj,
            cmp_id,
            [
                {
                    "cluster_id": cl_consensus["cluster_id"],
                    "action": "drop",
                    "note": "Out of scope for release",
                },
                {
                    "cluster_id": cl_conflict["cluster_id"],
                    "action": "keep_all",
                    "note": "Keep both variants for regression",
                },
            ],
            actor_username="reviewer_1",
        )
        assert r3["resolved_count"] == 3
        assert r3["unresolved_conflicts"] == 0

        # Reload persisted comparison and verify all 3 clusters & resolutions remained intact
        persisted = qc_compare.get_comparison(proj, cmp_id)
        res_map = persisted["resolutions"]
        assert set(res_map.keys()) == {
            cl_conflict["cluster_id"],
            cl_consensus["cluster_id"],
            cl_unique["cluster_id"],
        }
        assert res_map[cl_conflict["cluster_id"]]["action"] == "keep_all"
        assert res_map[cl_conflict["cluster_id"]]["note"] == "Keep both variants for regression"
        assert res_map[cl_unique["cluster_id"]]["action"] == "merge_custom"
        assert res_map[cl_unique["cluster_id"]]["merged_case"]["case_id"] == "TC-SSO-CUSTOM"
        assert res_map[cl_consensus["cluster_id"]]["action"] == "drop"

        # Embedded cluster["resolution"] mirrors res_map
        by_cid = {c["cluster_id"]: c for c in persisted["clusters"]}
        assert by_cid[cl_conflict["cluster_id"]]["resolution"]["action"] == "keep_all"
        assert by_cid[cl_unique["cluster_id"]]["resolution"]["action"] == "merge_custom"
        assert by_cid[cl_consensus["cluster_id"]]["resolution"]["action"] == "drop"


def test_regression_sec_p123_04_developer_denied_auto_add_to_cycle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SEC-P123-04: developer lacking uat:write receives 403 on POST /qa/generate-testcases with auto_add_to_cycle=true + target_cycle_id."""
    extra_env = {"PB_TEMPLATES_DIR": str(tmp_path / "tpl_blobs")}
    with make_ges_client(monkeypatch, tmp_path, extra_env=extra_env) as (client, _env):
        proj = "proj_sec04"
        seed_account("qc_owner04", role_preset="qc", allowed_projects=proj)
        seed_account("dev_no_uat", role_preset="developer", allowed_projects=proj)

        qc_hdr = _auth_header(login_session(client, "qc_owner04"))
        dev_hdr = _auth_header(login_session(client, "dev_no_uat"))

        cyc_res = client.post(
            "/qa/uat/cycles",
            json={"project_id": proj, "name": "Protected UAT Cycle"},
            headers=qc_hdr,
        )
        assert cyc_res.status_code == 200, cyc_res.text
        cycle_id = cyc_res.json()["id"]

        # Developer attempting auto_add_to_cycle=True + target_cycle_id -> 403
        r_denied = client.post(
            "/qa/generate-testcases",
            json={
                "project_id": proj,
                "prompt": "REQ-1: User login must return HTTP 200 on valid credentials.",
                "use_llm": False,
                "include_source_code": False,
                "auto_add_to_cycle": True,
                "target_cycle_id": cycle_id,
            },
            headers=dev_hdr,
        )
        assert r_denied.status_code == 403, (
            f"Developer lacking uat:write must get 403 on auto_add_to_cycle, got {r_denied.status_code}: {r_denied.text}"
        )

        # Verify cycle remained untouched (0 executions added)
        execs_res = client.get(
            f"/qa/uat/cycles/{cycle_id}/executions?project_id={proj}",
            headers=qc_hdr,
        )
        assert execs_res.status_code == 200
        assert len(execs_res.json()["executions"]) == 0

        # Sanity: developer CAN still generate testcases when auto_add_to_cycle=False
        r_ok = client.post(
            "/qa/generate-testcases",
            json={
                "project_id": proj,
                "prompt": "REQ-1: User login must return HTTP 200 on valid credentials.",
                "use_llm": False,
                "include_source_code": False,
                "auto_add_to_cycle": False,
            },
            headers=dev_hdr,
        )
        assert r_ok.status_code == 200, r_ok.text


def test_regression_p1_3b_and_sec_p123_09_template_404_and_nan_inf_threshold_400(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """P1-3b & SEC-P123-09: Invalid/foreign template_id -> 404 on QA endpoints; NaN/Inf similarity_threshold -> 400 invalid_similarity_threshold."""
    # 1. Unit check: NaN / +Inf / -Inf rejected with QcCompareValidationError(code="invalid_similarity_threshold")
    two_sources = [
        {"author_member": "alice", "testcases": [{"title": "Login flow"}]},
        {"author_member": "bob", "testcases": [{"title": "Login flow"}]},
    ]
    for bad_thr in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(qc_compare.QcCompareValidationError) as exc_info:
            qc_compare.compare_testcase_sources(two_sources, similarity_threshold=bad_thr)
        assert exc_info.value.code == "invalid_similarity_threshold"
        assert exc_info.value.status_code == 400

    # 2. API integration checks
    extra_env = {"PB_TEMPLATES_DIR": str(tmp_path / "tpl_blobs")}
    with make_ges_client(monkeypatch, tmp_path, extra_env=extra_env) as (client, _env):
        proj_a = "proj_qa_p13b_a"
        proj_b = "proj_qa_p13b_b"
        seed_account("qc_p13b", role_preset="qc", allowed_projects=[proj_a, proj_b])
        qc_hdr = _auth_header(login_session(client, "qc_p13b"))

        foreign_tpl = _upload_qc_xlsx_template(
            client, qc_hdr, proj_b, template_key="foreign_qc_tpl"
        )
        foreign_tpl_id = foreign_tpl["id"]

        for bad_tid in ("tpl_missing_qa_999", foreign_tpl_id):
            # (a) POST /qa/generate-testcases -> 404
            r_gen = client.post(
                "/qa/generate-testcases",
                json={
                    "project_id": proj_a,
                    "prompt": "Login test case",
                    "use_llm": False,
                    "include_source_code": False,
                    "template_id": bad_tid,
                },
                headers=qc_hdr,
            )
            assert r_gen.status_code == 404, (
                f"/qa/generate-testcases template_id={bad_tid} expected 404, got {r_gen.status_code}: {r_gen.text}"
            )

            # (b) POST /qa/export-testcases-xlsx -> 404
            r_exp = client.post(
                "/qa/export-testcases-xlsx",
                json={
                    "project_id": proj_a,
                    "title": "Export Test",
                    "template_id": bad_tid,
                    "testcases": [{"case_id": "TC-1", "title": "Login", "expected_result": "200 OK"}],
                },
                headers=qc_hdr,
            )
            assert r_exp.status_code == 404, (
                f"/qa/export-testcases-xlsx template_id={bad_tid} expected 404, got {r_exp.status_code}: {r_exp.text}"
            )

            # (c) POST /qa/testcase-sets -> 404
            r_set = client.post(
                "/qa/testcase-sets",
                json={
                    "project_id": proj_a,
                    "title": "Set with bad template",
                    "author_member": "alice",
                    "template_id": bad_tid,
                    "testcases": [{"case_id": "TC-1", "title": "Login", "expected_result": "200 OK"}],
                },
                headers=qc_hdr,
            )
            assert r_set.status_code == 404, (
                f"/qa/testcase-sets template_id={bad_tid} expected 404, got {r_set.status_code}: {r_set.text}"
            )

            # (d) POST /qa/testcase-sets/upload -> 404
            r_up = client.post(
                "/qa/testcase-sets/upload",
                data={
                    "project_id": proj_a,
                    "author_member": "alice",
                    "template_id": bad_tid,
                },
                files={"file": ("cases.csv", b"ID,Title\nTC-1,Login\n", "text/csv")},
                headers=qc_hdr,
            )
            assert r_up.status_code == 404, (
                f"/qa/testcase-sets/upload template_id={bad_tid} expected 404, got {r_up.status_code}: {r_up.text}"
            )

        # (e) POST /qa/compare rejects NaN / Inf / -Inf similarity_threshold with 400 invalid_similarity_threshold
        csv_a = b"ID,Title,Expected Result\nTC-1,Login flow,200 OK\n"
        csv_b = b"ID,Title,Expected Result\nTC-1,Login flow,200 OK\n"
        for bad_str in ("nan", "inf", "-inf"):
            r_mp = client.post(
                "/qa/compare",
                data={
                    "meta_json": json.dumps({"project_id": proj_a, "title": "Bad Threshold"}),
                    "authors_json": json.dumps(["alice", "bob"]),
                    "similarity_threshold": bad_str,
                },
                files=[
                    ("files", ("alice.csv", csv_a, "text/csv")),
                    ("files", ("bob.csv", csv_b, "text/csv")),
                ],
                headers=qc_hdr,
            )
            assert r_mp.status_code == 400, (
                f"Expected 400 for similarity_threshold={bad_str}, got {r_mp.status_code}: {r_mp.text}"
            )
            assert "invalid_similarity_threshold" in r_mp.text
