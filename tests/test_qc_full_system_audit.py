"""Cross-Pillar & Deduplication Automated QC Audit Suite (`QC-EXEC-CROSS-AUDIT`).

Verifies three critical system-wide audit dimensions without modifying app code:
1. Deduplication & Canonical Single-Source Integrity (`TC-OPS-04`):
   - Retired dead tab shells absent from `index.html`.
   - Retired SPA routes still return HTTP 200 SPA HTML and map to `redirectTo`
     in `app.js` (7 retired `ROUTES` entries + `/app/v3` alias -> `/app/platform/qa`).
   - `spec_studio.js` fetches `/templates` and never legacy `/dms/templates`.
   - `qc_compare.MULTILINGUAL_HEADER_ALIASES is template_hub.MULTILINGUAL_HEADER_ALIASES`.
   - All 3 engines (`template_hub`, `qc_compare`, `translator`) delegate to shared
     `security_guards.validate_no_office_macros` and reject Excel 4.0 macrosheet
     `.xlsx` (`xl/macrosheets/sheet1.xml`) with `macros_forbidden`.
2. Complex End-to-End Cross-Pillar ODC Workflow:
   - Seeds `admin`, `pm`, `ba`, `tester` (alias -> `qc`), `dev`, `client`, `trainee`.
   - PM uploads corporate `.docx` template (split-run `{{project_name}}` + headings)
     and sets default; `tester` (`qc`) uploads corporate `.xlsx` template (merged
     banner, EN/VI/JA headers, `=COUNTA(A4:A4)` summary row, freeze panes).
   - PM generates spec doc via `/pm/generate-doc` (`template_applied` verified) ->
     exports native `.docx` via `/templates/{id}/render-export` -> ingests into
     DMS via `doc_versioning.ingest_document_versioned` -> restricts ACL for `dev`
     -> verifies `dev` receives `403` on `/translate/dms-doc` BEFORE content read
     -> `ba` translates to Japanese (`save_as_doc=true`) with persisted
     `translation_source_ref` staleness tracking flipping `False -> True` on v2.
   - `tester` generates test cases using the uploaded QC `.xlsx` template
     (`save_as_set=true`), uploads 2 additional member files (Vietnamese `.xlsx`
     with banner row + Japanese CP932 `.csv` carrying CWE-1236 payload
     `=CMD|' /C calc'!A0`), runs 3-member `POST /qa/compare`, resolves a conflict
     via `PATCH /qa/comparisons/{id}/resolutions`, executes
     `POST /qa/comparisons/{id}/merge` with `push_to_cycle_id` TWICE (idempotent,
     zero duplicate sets or UAT executions), and exports Golden Suite via the
     uploaded corporate QC `.xlsx` template (banner preserved, formula shifted
     cleanly, `=CMD|...` neutralized to `'=CMD|...`).
3. Adversarial Cross-Subsystem Security & Boundary Checks:
   - `client` (`portal:only`) blocked `403` across all internal route groups
     while allowed `200` on `/portal/summary`.
   - `pm` delegated team management cannot escalate/create an `admin` account (`403`).
   - Non-`eval` workflow expression engine (`workflows/expression.py`) safely
     rejects dangerous injection/RCE expressions while permitting safe expressions.
   - `/v1/responses` returns clean `501` OpenAI error envelope with authenticated
     gateway key (and `401` without auth).
"""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import docx
from docx.shared import RGBColor
import openpyxl
from openpyxl.styles import Font, PatternFill
import pytest
from fastapi import HTTPException

from projectbrain.ai import runtime_settings
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.gateway import oauth_service
from projectbrain.gateway.presets import get_preset
from projectbrain.graphify_engine import (
    doc_scope_engine,
    doc_versioning,
    qc_compare,
    template_hub,
    translator,
)
from projectbrain.server import security_guards
from projectbrain.server.routes import translate as translate_routes
from projectbrain.workflows.expression import (
    UnsafeExpressionError,
    evaluate_condition,
    validate_condition,
    validate_template,
)
from tests.ges_helpers import login_session, make_ges_client, seed_account

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_ROOT = REPO_ROOT / "src" / "projectbrain" / "server" / "static"
MODULES_ROOT = STATIC_ROOT / "modules"

RETIRED_DEAD_TABS: Tuple[str, ...] = (
    "v3TestingTab",
    "memoriesTab",
    "searchTab",
    "mcpTab",
    "pluginsTab",
    "aiSettingsTab",
)

RETIRED_ROUTE_PATHS: Tuple[str, ...] = (
    "/app/platform/qa",
    "/app/workspace/memories",
    "/app/workspace/search",
    "/app/platform/mcp",
    "/app/platform/plugins",
    "/app/settings/ai",
    "/app/settings/iam",
)

RETIRED_ROUTE_ALIAS = "/app/v3"
CWE1236_PAYLOAD = "=CMD|' /C calc'!A0"
TEST_PASSWORD = "QcAudit!2026#Strong"


# ---------------------------------------------------------------------------
# In-Memory Office & CSV Fixture Helpers
# ---------------------------------------------------------------------------


def _auth_header(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_xlsx_bytes(
    rows: Sequence[Sequence[Any]],
    *,
    sheet_name: str = "TestCases",
) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    for row in rows:
        ws.append(list(row))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_macrosheet_xlsx_bytes() -> bytes:
    """Create a valid `.xlsx` ZIP injected with Excel 4.0 `xl/macrosheets/sheet1.xml`."""
    base = _make_xlsx_bytes(
        [
            ["TC ID", "Title", "Expected Result"],
            ["TC-01", "Login", "HTTP 200"],
        ]
    )
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base), "r") as zin, zipfile.ZipFile(
        out, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr(
            "xl/macrosheets/sheet1.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<xm:macrosheet xmlns:xm="http://schemas.microsoft.com/office/excel/2006/main"/>'
            ).encode("utf-8"),
        )
    return out.getvalue()


def _build_corporate_docx_template_bytes() -> bytes:
    """Build a `.docx` template with split-run `{{project_name}}`, headings, header & table."""
    doc = docx.Document()
    doc.add_heading("ODC Architecture Specification", level=1)

    p_split = doc.add_paragraph()
    p_split.add_run("Project: ")
    r1 = p_split.add_run("{{proj")
    r1.bold = True
    r1.font.color.rgb = RGBColor(0x0F, 0x3D, 0x7E)
    r2 = p_split.add_run("ect_")
    r2.italic = True
    r3 = p_split.add_run("name}}")
    r3.underline = True

    doc.add_heading("Acceptance Criteria", level=2)
    tbl = doc.add_table(rows=2, cols=3)
    for col_idx, header in enumerate(("ID", "Requirement", "Verification")):
        run = tbl.rows[0].cells[col_idx].paragraphs[0].add_run(header)
        run.bold = True
    for col_idx, sample in enumerate(("REQ-01", "Sample requirement", "Automated test")):
        tbl.rows[1].cells[col_idx].text = sample

    header_p = doc.sections[0].header.paragraphs[0]
    header_p.add_run("Version {{doc_")
    header_p.add_run("version}}")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _build_corporate_qc_xlsx_template_bytes() -> bytes:
    """Build a corporate QC `.xlsx` template with banner merge, EN/VI/JA headers,
    freeze panes (`A4`), and `=COUNTA(A4:A4)` summary formula row on Row 5."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "QC_Matrix"

    # Row 1: Merged title banner
    ws.merge_cells("A1:G1")
    ws["A1"] = "CORPORATE ODC QC MATRIX - {{title}}"
    ws["A1"].font = Font(name="Calibri", size=14, bold=True)

    # Row 2: Intentional spacer row

    # Row 3: Multilingual EN/VI/JA headers
    headers = [
        "TC ID",
        "Tên kịch bản",
        "前提条件",
        "Các bước",
        "期待結果",
        "Priority",
        "Ghi chú",
    ]
    hdr_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    hdr_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    for col_idx, htext in enumerate(headers, start=1):
        cell = ws.cell(row=3, column=col_idx, value=htext)
        cell.fill = hdr_fill
        cell.font = hdr_font

    for letter, width in (
        ("A", 14.0),
        ("B", 40.0),
        ("C", 26.0),
        ("D", 38.0),
        ("E", 38.0),
        ("F", 12.0),
        ("G", 28.0),
    ):
        ws.column_dimensions[letter].width = width

    ws.freeze_panes = "A4"

    # Row 4: Sample row
    ws.cell(row=4, column=1, value="TC-SAMPLE")
    ws.cell(row=4, column=2, value="Sample login check")
    ws.cell(row=4, column=3, value="Active user")
    ws.cell(row=4, column=4, value="1. POST /login")
    ws.cell(row=4, column=5, value="HTTP 200")
    ws.cell(row=4, column=6, value="P1")
    ws.cell(row=4, column=7, value="Baseline")

    # Row 5: Formula summary row (must shift down & expand range on multi-row export)
    ws.cell(row=5, column=1, value="Total")
    ws.cell(row=5, column=2, value="=COUNTA(A4:A4)")

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_vi_member_xlsx_with_banner(shared_case_id: str, shared_title: str) -> bytes:
    """Vietnamese member `.xlsx` with banner merge on Row 1 and VI headers on Row 2."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "VN_TestCases"
    ws.merge_cells("A1:G1")
    ws["A1"] = "BAO CAO KIEM THU THANH VIEN VN - DU AN ODC"

    headers = [
        "Mã TC",
        "Tên kịch bản",
        "Tiền điều kiện",
        "Các bước",
        "Kết quả mong đợi",
        "Độ ưu tiên",
        "Ghi chú",
    ]
    ws.append(headers)
    # Overlapping case with intentionally conflicting priority & expected result
    ws.append(
        [
            shared_case_id,
            shared_title,
            "Người dùng đã kích hoạt",
            "1. Gửi yêu cầu hợp lệ\n2. Kiểm tra phản hồi",
            "HTTP 200 và phát hành audit log bắt buộc",
            "P0",
            "Phiên bản VN ưu tiên bảo mật cao hơn",
        ]
    )
    # Unique Vietnamese coverage-gap case
    ws.append(
        [
            "TC-VN-UNIQ",
            "Kiểm tra khóa phiên khi đổi mật khẩu",
            "Đang có phiên đăng nhập",
            "1. Đổi mật khẩu\n2. Gọi lại endpoint bằng token cũ",
            "HTTP 401 token cũ bị thu hồi ngay",
            "P1",
            "Bao phủ bổ sung từ VN",
        ]
    )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_ja_cp932_member_csv(shared_case_id: str, shared_title: str) -> bytes:
    """Japanese CP932-encoded CSV containing overlapping case + CWE-1236 payload."""
    lines = [
        "TC ID,テストケース名,前提条件,手順,期待結果,優先度,備考",
        (
            f'"{shared_case_id}","{shared_title}","有効ユーザー",'
            '"1. ログイン実行","HTTP 200 応答","P2","JP側確認済み"'
        ),
        (
            f'"TC-JA-SEC","セキュリティ記号検証","権限あり",'
            f'"1. 出力検証","{CWE1236_PAYLOAD}","P1","CWE-1236 テスト"'
        ),
    ]
    return "\n".join(lines).encode("cp932")


def _extract_untrusted_payload(user_prompt: str) -> str:
    m = re.search(
        r"<pb_untrusted_nonce_[a-zA-Z0-9]+>\n(.*?)\n</pb_untrusted_nonce_[a-zA-Z0-9]+>",
        user_prompt,
        re.DOTALL,
    )
    return m.group(1) if m else user_prompt


def _patch_translate_llm(
    monkeypatch: pytest.MonkeyPatch,
    transform: Callable[[str], str],
    *,
    provider: str = "mock_llm",
    model: str = "mock-translator-v1",
) -> None:
    def _apply(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
        payload = _extract_untrusted_payload(user_prompt)
        if "<<<PB_SEG_0>>>" in payload:
            def _sub_seg(match: re.Match[str]) -> str:
                idx, body = match.group(1), match.group(2)
                return f"<<<PB_SEG_{idx}>>>\n{transform(body)}\n<<<PB_END_{idx}>>>"

            out = translator._BATCH_SEG_RE.sub(_sub_seg, payload)
        else:
            out = transform(payload)
        return {
            "text": out,
            "finish_reason": "stop",
            "provider_used": provider,
            "model_used": model,
        }

    async def _async_apply(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
        return _apply(user_prompt, system_prompt=system_prompt)

    async def _fake_resolver(*, username: Optional[str] = None, project_id: Optional[str] = None):
        return _apply, _async_apply, provider, model

    async def _no_auto_llm(_eff: Dict[str, Any]):
        return None

    monkeypatch.setattr(translate_routes, "_select_auto_llm_candidate", _no_auto_llm)
    monkeypatch.setattr(translate_routes, "_resolve_translation_llm_caller", _fake_resolver)


def _extract_error_code_from_http_exc(exc: HTTPException) -> str:
    detail = exc.detail
    if isinstance(detail, dict):
        return str(detail.get("error") or detail.get("code") or "")
    return str(detail or "")


# ===========================================================================
# 1. Deduplication & Canonical Single-Source Integrity (TC-OPS-04)
# ===========================================================================


def test_tc_ops_04_static_deduplication_routes_and_canonical_aliases() -> None:
    """Verify dead tabs removed, retired SPA routes redirect in app.js, spec_studio uses /templates,
    and qc_compare shares the exact MULTILINGUAL_HEADER_ALIASES object with template_hub."""
    index_html = (STATIC_ROOT / "index.html").read_text(encoding="utf-8")
    app_js = (STATIC_ROOT / "app.js").read_text(encoding="utf-8")
    spec_studio_js = (MODULES_ROOT / "spec_studio.js").read_text(encoding="utf-8")

    # 1. All 6 retired dead tab shells MUST be absent from index.html
    for tab_id in RETIRED_DEAD_TABS:
        assert tab_id not in index_html, f"Retired dead tab shell '{tab_id}' still present in index.html"

    # 2. Extract ROUTES and ROUTE_ALIASES blocks from app.js
    routes_match = re.search(r"const\s+ROUTES\s*=\s*\[(.*?)\];", app_js, re.DOTALL)
    aliases_match = re.search(r"const\s+ROUTE_ALIASES\s*=\s*\{(.*?)\};", app_js, re.DOTALL)
    assert routes_match is not None, "ROUTES array not found in app.js"
    assert aliases_match is not None, "ROUTE_ALIASES object not found in app.js"
    routes_block = routes_match.group(1)
    aliases_block = aliases_match.group(1)

    for route_path in RETIRED_ROUTE_PATHS:
        entry_match = re.search(
            rf"\{{[^{{}}]*path:\s*'{re.escape(route_path)}'[^{{}}]*\}}",
            routes_block,
        )
        assert entry_match is not None, f"Retired route '{route_path}' missing from app.js ROUTES"
        entry_text = entry_match.group(0)
        assert "redirectTo:" in entry_text, (
            f"Retired route '{route_path}' in app.js ROUTES is missing redirectTo: {entry_text}"
        )
        assert "hiddenFromNav: true" in entry_text, (
            f"Retired route '{route_path}' should be hiddenFromNav: true: {entry_text}"
        )

    # /app/v3 is an alias pointing to /app/platform/qa (which redirects to /app/qa/workbench)
    assert re.search(
        rf"'{re.escape(RETIRED_ROUTE_ALIAS)}'\s*:\s*'/app/platform/qa'",
        aliases_block,
    ), f"Alias '{RETIRED_ROUTE_ALIAS}' -> '/app/platform/qa' missing from app.js ROUTE_ALIASES"

    # 3. spec_studio.js uses canonical /templates and never legacy /dms/templates
    assert "/templates" in spec_studio_js, "spec_studio.js must fetch canonical /templates"
    assert "/dms/templates" not in spec_studio_js, (
        "spec_studio.js must NOT fetch legacy /dms/templates"
    )

    # 4. Exact canonical single-source object identity (zero drift)
    assert qc_compare.MULTILINGUAL_HEADER_ALIASES is template_hub.MULTILINGUAL_HEADER_ALIASES


def test_tc_ops_04_retired_spa_routes_return_200_html(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """All 7 retired SPA routes plus /app/v3 alias return HTTP 200 SPA HTML."""
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        for spa_path in (*RETIRED_ROUTE_PATHS, RETIRED_ROUTE_ALIAS):
            resp = client.get(spa_path)
            assert resp.status_code == 200, f"{spa_path} returned {resp.status_code}"
            assert "text/html" in resp.headers.get("content-type", "").lower(), (
                f"{spa_path} did not return text/html"
            )
            assert "<!doctype html" in resp.text.lower() or "<html" in resp.text.lower()


def test_tc_ops_04_all_three_engines_reject_excel4_macrosheet_via_shared_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """template_hub, qc_compare, and translator all delegate to shared
    security_guards.validate_no_office_macros and reject `xl/macrosheets/sheet1.xml`."""
    macrosheet_bytes = _make_macrosheet_xlsx_bytes()
    fname = "evil_macrosheet.xlsx"

    # Canonical function identity across all 3 engines
    assert template_hub.validate_no_office_macros is security_guards.validate_no_office_macros
    assert qc_compare.validate_no_office_macros is security_guards.validate_no_office_macros
    assert translator.validate_no_office_macros is security_guards.validate_no_office_macros

    # Direct shared guard check
    with pytest.raises(HTTPException) as guard_exc:
        security_guards.validate_no_office_macros(fname, macrosheet_bytes)
    assert guard_exc.value.status_code == 400
    assert _extract_error_code_from_http_exc(guard_exc.value) == "macros_forbidden"

    # Engine 1: template_hub (upload_template_file validates macros before schema extraction)
    with pytest.raises(template_hub.TemplateValidationError) as tpl_exc:
        template_hub.upload_template_file(
            "proj_macro_audit",
            fname,
            macrosheet_bytes,
            title="Evil Macrosheet Template",
            template_key="evil_macro_tpl",
        )
    assert tpl_exc.value.status_code == 400
    assert tpl_exc.value.code == "macros_forbidden"

    # Engine 2: qc_compare
    with pytest.raises(qc_compare.QcCompareValidationError) as qc_exc:
        qc_compare.parse_testcase_file(fname, macrosheet_bytes, author_member="tester")
    assert qc_exc.value.status_code == 400
    assert qc_exc.value.code == "macros_forbidden"

    # Engine 3: translator
    with pytest.raises(translator.TranslatorValidationError) as tr_exc:
        translator.translate_file_bytes(
            "proj_macro_audit",
            fname,
            macrosheet_bytes,
            source_lang="en",
            target_lang="vi",
            save_job=False,
        )
    assert tr_exc.value.status_code == 400
    assert tr_exc.value.error_code == "macros_forbidden"

    # Verify HTTP upload routes enforce macros_forbidden end-to-end as well
    extra_env = {
        "PB_TEMPLATES_DIR": str(tmp_path / "tpl_blobs"),
        "PB_TRANSLATION_ARTIFACTS_DIR": str(tmp_path / "tr_blobs"),
    }
    translate_routes.translate_rate_limiter.reset()
    with make_ges_client(monkeypatch, tmp_path / "http_macro", extra_env=extra_env) as (client, _env):
        proj = "proj_macro_http"
        tenant_manager.ensure_project_database(proj, name=proj)
        seed_account("qc_macro", password=TEST_PASSWORD, role_preset="tester", allowed_projects=proj)
        hdr = _auth_header(login_session(client, "qc_macro", TEST_PASSWORD))

        xlsx_mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

        r_tpl = client.post(
            "/templates/upload",
            data={"project_id": proj, "template_key": "macro_tpl", "title": "Macro", "target_persona": "qc", "doc_role": "test_plan"},
            files={"file": (fname, macrosheet_bytes, xlsx_mime)},
            headers=hdr,
        )
        assert r_tpl.status_code == 400, r_tpl.text
        assert "macros_forbidden" in r_tpl.text

        r_qc = client.post(
            "/qa/testcase-sets/upload",
            data={"project_id": proj, "author_member": "qc_macro", "title": "Macro Set"},
            files={"file": (fname, macrosheet_bytes, xlsx_mime)},
            headers=hdr,
        )
        assert r_qc.status_code == 400, r_qc.text
        assert "macros_forbidden" in r_qc.text

        r_tr = client.post(
            "/translate/file",
            data={"project_id": proj, "target_lang": "vi"},
            files={"file": (fname, macrosheet_bytes, xlsx_mime)},
            headers=hdr,
        )
        assert r_tr.status_code == 400, r_tr.text
        assert "macros_forbidden" in r_tr.text


# ===========================================================================
# 2. Complex End-to-End Cross-Pillar ODC Workflow
#    (PM -> DMS -> Translation -> QC Tester -> Compare -> UAT Push -> Export)
# ===========================================================================


@pytest.mark.anyio
async def test_e2e_cross_pillar_odc_workflow_full_lifecycle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Full cross-pillar audit across Template Hub, PM Copilot, DMS ACL, Translation Studio
    staleness tracking, QC generator, multilingual CP932/VN compare, idempotent UAT push,
    and formula-shifting + CWE-1236-neutralizing corporate Excel export."""
    proj = "proj_odc_cross_audit"
    extra_env = {
        "PB_TEMPLATES_DIR": str(tmp_path / "tpl_blobs"),
        "PB_TRANSLATION_ARTIFACTS_DIR": str(tmp_path / "tr_blobs"),
    }
    monkeypatch.delenv("PB_READ_ONLY", raising=False)
    monkeypatch.delenv("OM_READ_ONLY", raising=False)
    translate_routes.translate_rate_limiter.reset()
    _patch_translate_llm(monkeypatch, lambda s: f"[JA] {s}")

    # Spy LLM for PM /pm/generate-doc so we prove template schema/headings are injected
    captured_pm_messages: List[List[Dict[str, Any]]] = []

    async def _spy_pm_llm(
        provider: str,
        messages: List[Dict[str, Any]],
        eff: Dict[str, Any],
        meta_out: Any = None,
        project_id: Any = None,
    ) -> Tuple[str, str, str, str]:
        captured_pm_messages.append(list(messages))
        if isinstance(meta_out, dict):
            meta_out["done_reason"] = "stop"
        return (
            (
                "# ODC Architecture Specification\n\n"
                "## Acceptance Criteria\n"
                "REQ-AUTH-01: Authenticated users must pass RBAC checks before reading DMS specs.\n"
                "Given active user session\n"
                "When user requests /translate/dms-doc\n"
                "Then authorized roles receive HTTP 200 and denied users receive HTTP 403.\n"
            ),
            "ollama",
            "spy-pm-model",
            "Spy Ollama",
        )

    with make_ges_client(monkeypatch, tmp_path, extra_env=extra_env) as (client, _env):
        tenant_manager.ensure_project_database(proj, name="ODC Cross Audit Project")

        # 1. Seed full 7-persona ODC cast (verify 'tester' alias -> canonical 'qc')
        assert get_preset("tester").role_preset == "qc"
        admin = seed_account("audit_admin", password=TEST_PASSWORD, role_preset="admin", allowed_projects="*")
        pm = seed_account("audit_pm", password=TEST_PASSWORD, role_preset="pm", allowed_projects=proj)
        ba = seed_account("audit_ba", password=TEST_PASSWORD, role_preset="ba", allowed_projects=proj)
        tester = seed_account("audit_tester", password=TEST_PASSWORD, role_preset="tester", allowed_projects=proj)
        dev = seed_account("audit_dev", password=TEST_PASSWORD, role_preset="developer", allowed_projects=proj)
        client_acct = seed_account("audit_client", password=TEST_PASSWORD, role_preset="client", allowed_projects=proj)
        trainee = seed_account("audit_trainee", password=TEST_PASSWORD, role_preset="trainee", allowed_projects=proj)

        tester_row = db.fetchone(
            "SELECT role_preset, role FROM mcp_accounts WHERE username = ?",
            ("audit_tester",),
        )
        assert tester_row is not None
        assert tester_row["role_preset"] == "qc"
        assert tester_row["role"] == "collaborator"

        pm_hdr = _auth_header(login_session(client, pm["username"], TEST_PASSWORD))
        ba_hdr = _auth_header(login_session(client, ba["username"], TEST_PASSWORD))
        tester_hdr = _auth_header(login_session(client, tester["username"], TEST_PASSWORD))
        dev_hdr = _auth_header(login_session(client, dev["username"], TEST_PASSWORD))
        trainee_hdr = _auth_header(login_session(client, trainee["username"], TEST_PASSWORD))
        # Verify client & admin accounts exist and are usable
        assert client_acct["username"] == "audit_client"
        assert admin["username"] == "audit_admin"

        # 2. PM uploads corporate .docx template (split-run {{project_name}}) & sets default
        docx_tpl_bytes = _build_corporate_docx_template_bytes()
        docx_mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        xlsx_mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

        r_pm_tpl = client.post(
            "/templates/upload",
            data={
                "project_id": proj,
                "template_key": "corp_odc_spec_docx",
                "title": "Corporate ODC Spec Template",
                "target_persona": "pm",
                "category": "pm",
                "doc_role": "spec",
            },
            files={"file": ("corp_odc_spec.docx", docx_tpl_bytes, docx_mime)},
            headers=pm_hdr,
        )
        assert r_pm_tpl.status_code == 201, r_pm_tpl.text
        pm_tpl = r_pm_tpl.json().get("template") or r_pm_tpl.json()
        pm_tpl_id = pm_tpl["id"]
        assert "file_storage_key" not in pm_tpl
        assert "file_path" not in pm_tpl
        schema_vars = pm_tpl.get("variables") or (pm_tpl.get("schema_json") or {}).get("variables") or []
        assert "project_name" in schema_vars, f"Split-run project_name missing from template vars: {schema_vars}"

        r_pm_default = client.post(
            f"/templates/{pm_tpl_id}/set-default",
            json={"project_id": proj, "target_persona": "pm", "doc_role": "spec"},
            headers=pm_hdr,
        )
        assert r_pm_default.status_code == 200, r_pm_default.text

        # QC (tester) uploads corporate .xlsx template (merged banner, EN/VI/JA headers, =COUNTA, freeze panes)
        qc_tpl_bytes = _build_corporate_qc_xlsx_template_bytes()
        r_qc_tpl = client.post(
            "/templates/upload",
            data={
                "project_id": proj,
                "template_key": "corp_odc_qc_xlsx",
                "title": "Corporate ODC QC Template",
                "target_persona": "qc",
                "category": "qc",
                "doc_role": "test_plan",
            },
            files={"file": ("corp_odc_qc.xlsx", qc_tpl_bytes, xlsx_mime)},
            headers=tester_hdr,
        )
        assert r_qc_tpl.status_code == 201, r_qc_tpl.text
        qc_tpl = r_qc_tpl.json().get("template") or r_qc_tpl.json()
        qc_tpl_id = qc_tpl["id"]

        r_qc_default = client.post(
            f"/templates/{qc_tpl_id}/set-default",
            json={"project_id": proj, "target_persona": "qc", "doc_role": "test_plan"},
            headers=tester_hdr,
        )
        assert r_qc_default.status_code == 200, r_qc_default.text

        # 3. PM generates spec doc via /pm/generate-doc using uploaded .docx template
        base_settings = runtime_settings.get_effective_ai_settings()
        spy_settings = dict(base_settings)
        spy_settings["provider"] = "ollama"
        spy_settings["fallback_to_local_rag"] = False
        monkeypatch.setattr(runtime_settings, "get_effective_ai_settings", lambda: spy_settings)
        monkeypatch.setattr(runtime_settings, "_invoke_explicit_provider", _spy_pm_llm)

        r_pm_gen = client.post(
            "/pm/generate-doc",
            json={
                "project_id": proj,
                "doc_type": "spec",
                "template_id": pm_tpl_id,
                "prompt": "Generate ODC RBAC & DMS translation spec for Project Phoenix",
            },
            headers=pm_hdr,
        )
        assert r_pm_gen.status_code == 200, r_pm_gen.text
        pm_gen = r_pm_gen.json()
        assert pm_gen["template_loaded"] is True
        assert pm_gen["template_applied"] is not None
        assert pm_gen["template_applied"]["id"] == pm_tpl_id
        assert pm_gen["template_applied"]["format_type"] == "docx"
        assert len(captured_pm_messages) == 1
        pm_prompt_sent = "\n".join(m.get("content", "") for m in captured_pm_messages[0])
        assert "ODC Architecture Specification" in pm_prompt_sent
        assert "project_name" in pm_prompt_sent
        generated_spec_md = pm_gen["document"]

        # 4. Export native .docx via /templates/{id}/render-export
        r_docx_exp = client.post(
            f"/templates/{pm_tpl_id}/render-export",
            json={
                "project_id": proj,
                "title": "ODC Phoenix Spec",
                "variables": {"project_name": "ODC Phoenix", "doc_version": "v1.0"},
                "markdown_content": generated_spec_md,
                "output_format": "native",
            },
            headers=pm_hdr,
        )
        assert r_docx_exp.status_code == 200, r_docx_exp.text
        assert r_docx_exp.headers.get("x-content-type-options") == "nosniff"
        assert r_docx_exp.headers.get("content-security-policy") == "sandbox"
        assert "attachment;" in (r_docx_exp.headers.get("content-disposition") or "")
        exported_docx = docx.Document(io.BytesIO(r_docx_exp.content))
        all_docx_text = "\n".join(p.text for p in exported_docx.paragraphs)
        header_text = "\n".join(p.text for p in exported_docx.sections[0].header.paragraphs)
        assert "ODC Phoenix" in all_docx_text
        assert "{{project_name}}" not in all_docx_text
        assert "v1.0" in header_text

        # 5. Ingest exported spec into DMS (active v1)
        spec_doc_key = "odc_phoenix_spec"
        ing_v1 = await doc_versioning.ingest_document_versioned(
            filename="odc_phoenix_spec.docx",
            file_bytes=r_docx_exp.content,
            markdown_content=generated_spec_md,
            project_id=proj,
            branch="main",
            source_id="__default__",
            doc_key=spec_doc_key,
            doc_role="spec",
            title="ODC Phoenix Architecture Spec",
            initial_status="active",
            language="en",
            created_by_username=pm["username"],
            author=pm["username"],
            actor_role="collaborator",
            actor_persona="pm",
        )
        v1_ver = ing_v1["doc_version"]
        assert v1_ver

        # 6. Restrict ACL for dev via M9 document_access_rules -> verify 403 BEFORE read
        doc_scope_engine.grant_document_access(
            proj,
            subject_type="username",
            subject_value=dev["username"],
            target_type="doc_key",
            target_value=spec_doc_key,
            effect="deny",
            granted_by_username=admin["username"],
        )

        read_calls = {"count": 0}
        orig_get_content = doc_versioning.get_document_content

        def _spy_get_content(*args: Any, **kwargs: Any):
            read_calls["count"] += 1
            return orig_get_content(*args, **kwargs)

        monkeypatch.setattr(doc_versioning, "get_document_content", _spy_get_content)

        r_dev_denied = client.post(
            "/translate/dms-doc",
            json={
                "project_id": proj,
                "doc_key": spec_doc_key,
                "target_lang": "ja",
                "save_as_doc": False,
            },
            headers=dev_hdr,
        )
        assert r_dev_denied.status_code == 403, r_dev_denied.text
        assert read_calls["count"] == 0, "ACL denial must happen BEFORE reading document content"
        assert translator.list_translation_jobs(proj) == []

        # Trainee cannot save translated DMS document
        r_trainee_write = client.post(
            "/translate/dms-doc",
            json={
                "project_id": proj,
                "doc_key": spec_doc_key,
                "target_lang": "ja",
                "save_as_doc": True,
            },
            headers=trainee_hdr,
        )
        assert r_trainee_write.status_code == 403, r_trainee_write.text
        assert read_calls["count"] == 0

        # 7. BA translates active spec doc to Japanese (save_as_doc=true) + staleness tracking
        r_ba_tr = client.post(
            "/translate/dms-doc",
            json={
                "project_id": proj,
                "branch": "main",
                "source_id": "__default__",
                "doc_key": spec_doc_key,
                "version": "latest",
                "target_lang": "ja",
                "save_as_doc": True,
            },
            headers=ba_hdr,
        )
        assert r_ba_tr.status_code == 200, r_ba_tr.text
        tr_body = r_ba_tr.json()
        expected_ref = f"{spec_doc_key}@__default__:{v1_ver}"
        assert tr_body["translation_source_ref"] == expected_ref
        assert tr_body["saved_doc_key"] == f"{spec_doc_key}_ja"
        assert "[JA]" in tr_body["translated_markdown"]
        assert read_calls["count"] >= 1

        with tenant_context(proj, "main", source_id=None):
            ja_row = db.fetchone(
                "SELECT * FROM document_versions "
                "WHERE project_id = ? AND doc_key = ? AND version = ?",
                (proj, tr_body["saved_doc_key"], tr_body["saved_doc_version"]),
            )
        assert ja_row is not None
        assert ja_row["language"] == "ja"
        assert ja_row["translation_source_ref"] == expected_ref
        assert doc_versioning._compute_translation_staleness(ja_row, proj) is False

        # Publish v2 of source spec -> staleness must flip to True
        ing_v2 = await doc_versioning.ingest_document_versioned(
            filename="odc_phoenix_spec_v2.md",
            markdown_content="# ODC Architecture Specification v2\n\nUpdated RBAC timeout policy.",
            project_id=proj,
            branch="main",
            source_id="__default__",
            doc_key=spec_doc_key,
            doc_role="spec",
            title="ODC Phoenix Architecture Spec v2",
            initial_status="active",
            language="en",
            created_by_username=pm["username"],
            author=pm["username"],
            actor_role="collaborator",
            actor_persona="pm",
        )
        assert ing_v2["doc_version"] != v1_ver
        assert doc_versioning._compute_translation_staleness(ja_row, proj) is True

        # 8. Tester generates test cases using uploaded QC .xlsx template (save_as_set=true)
        r_tc_gen = client.post(
            "/qa/generate-testcases",
            json={
                "project_id": proj,
                "prompt": (
                    "## DMS RBAC Translation Access\n"
                    "REQ-AUTH-01: System must block denied developer with HTTP 403 before reading spec.\n"
                    "Given authenticated user session\n"
                    "When user submits POST /translate/dms-doc with denied ACL\n"
                    "Then system returns HTTP 403 and emits zero content reads"
                ),
                "use_llm": False,
                "include_source_code": False,
                "template_id": qc_tpl_id,
                "save_as_set": True,
                "set_title": "Tester Generated Base Set",
                "author_member": "tester_base",
            },
            headers=tester_hdr,
        )
        assert r_tc_gen.status_code == 200, r_tc_gen.text
        tc_gen = r_tc_gen.json()
        assert tc_gen["total"] >= 1
        assert tc_gen["template_applied"] is not None
        assert tc_gen["template_applied"]["id"] == qc_tpl_id
        assert tc_gen["template_applied"]["format_type"] == "xlsx"
        gen_set_id = tc_gen["saved_set_id"]
        assert gen_set_id

        # Extract the first generated testcase's id & title so VN/JA members overlap deterministically
        gen_set_detail = client.get(
            f"/qa/testcase-sets/{gen_set_id}?project_id={proj}",
            headers=tester_hdr,
        )
        assert gen_set_detail.status_code == 200, gen_set_detail.text
        first_tc = gen_set_detail.json()["testcases"][0]
        shared_case_id = str(first_tc.get("case_id") or first_tc.get("intent_id") or "TC-001")
        shared_title = str(first_tc.get("title") or "DMS ACL Check")

        # 9. Upload 2 additional member files: Vietnamese .xlsx (banner row) + Japanese CP932 .csv (CWE-1236)
        vn_xlsx_bytes = _build_vi_member_xlsx_with_banner(shared_case_id, shared_title)
        r_vn_up = client.post(
            "/qa/testcase-sets/upload",
            data={
                "project_id": proj,
                "author_member": "tester_vn",
                "title": "VN Member Excel Set",
            },
            files={"file": ("member_vn.xlsx", vn_xlsx_bytes, xlsx_mime)},
            headers=tester_hdr,
        )
        assert r_vn_up.status_code == 201, r_vn_up.text
        vn_set_id = r_vn_up.json()["set"]["id"]

        ja_csv_bytes = _build_ja_cp932_member_csv(shared_case_id, shared_title)
        r_ja_up = client.post(
            "/qa/testcase-sets/upload",
            data={
                "project_id": proj,
                "author_member": "tester_ja",
                "title": "JA CP932 CSV Set",
            },
            files={"file": ("member_ja_cp932.csv", ja_csv_bytes, "text/csv")},
            headers=tester_hdr,
        )
        assert r_ja_up.status_code == 201, r_ja_up.text
        ja_set_id = r_ja_up.json()["set"]["id"]
        # Confirm CP932 Japanese decoding actually succeeded (no mojibake replacement chars)
        ja_tcs = r_ja_up.json()["set"]["testcases"]
        assert any("セキュリティ" in str(tc.get("title") or "") for tc in ja_tcs)
        assert any(CWE1236_PAYLOAD in str(tc.get("expected_result") or "") for tc in ja_tcs)

        # 10. Run 3-member POST /qa/compare
        r_cmp = client.post(
            "/qa/compare",
            json={
                "project_id": proj,
                "title": "ODC 3-Member QC Audit",
                "set_ids": [gen_set_id, vn_set_id, ja_set_id],
            },
            headers=tester_hdr,
        )
        assert r_cmp.status_code == 201, r_cmp.text
        cmp_data = r_cmp.json()
        cmp_id = cmp_data["comparison_id"]
        assert len(cmp_data["members"]) == 3
        conflict_clusters = [cl for cl in cmp_data["clusters"] if cl["classification"] == "conflict"]
        assert len(conflict_clusters) >= 1, f"Expected >= 1 conflict cluster, got: {cmp_data['clusters']}"

        # 11. Resolve conflict cluster(s) via PATCH /qa/comparisons/{id}/resolutions
        resolutions = [
            {
                "cluster_id": cl["cluster_id"],
                "action": "keep_member",
                "chosen_member": "tester_vn",
                "note": "VN P0 security expectation approved as Golden baseline",
            }
            for cl in conflict_clusters
        ]
        r_patch = client.patch(
            f"/qa/comparisons/{cmp_id}/resolutions",
            json={"project_id": proj, "resolutions": resolutions},
            headers=tester_hdr,
        )
        assert r_patch.status_code == 200, r_patch.text
        assert r_patch.json()["unresolved_conflicts"] == 0

        # 12. Create UAT cycle & merge TWICE (verify idempotency)
        r_cyc = client.post(
            "/qa/uat/cycles",
            json={"project_id": proj, "name": "ODC Cross Audit UAT", "release_tag": "v1.0-rc1"},
            headers=tester_hdr,
        )
        assert r_cyc.status_code == 200, r_cyc.text
        cycle_id = r_cyc.json()["id"]

        merge_payload = {
            "project_id": proj,
            "merged_title": "ODC Golden Suite v1.0",
            "include_unanimous": True,
            "include_unique": True,
            "default_conflict_strategy": "highest_priority",
            "push_to_cycle_id": cycle_id,
        }
        r_merge_1 = client.post(f"/qa/comparisons/{cmp_id}/merge", json=merge_payload, headers=tester_hdr)
        assert r_merge_1.status_code == 200, r_merge_1.text
        m1 = r_merge_1.json()
        assert m1["status"] == "pushed_uat"
        assert m1["merged_count"] >= 3
        assert m1["added_executions_count"] == m1["merged_count"]
        assert m1["skipped_executions_count"] == 0
        merged_set_id = m1["merged_set_id"]

        r_merge_2 = client.post(f"/qa/comparisons/{cmp_id}/merge", json=merge_payload, headers=tester_hdr)
        assert r_merge_2.status_code == 200, r_merge_2.text
        m2 = r_merge_2.json()
        assert m2["status"] == "pushed_uat"
        assert m2["merged_set_id"] == merged_set_id
        assert m2["merged_count"] == m1["merged_count"]
        assert m2["added_executions_count"] == 0
        assert m2["skipped_executions_count"] == m1["merged_count"]

        r_sets = client.get(
            f"/qa/testcase-sets?project_id={proj}&source_type=merged_golden",
            headers=tester_hdr,
        )
        assert r_sets.status_code == 200, r_sets.text
        assert r_sets.json()["total"] == 1
        assert r_sets.json()["sets"][0]["id"] == merged_set_id

        r_execs = client.get(
            f"/qa/uat/cycles/{cycle_id}/executions?project_id={proj}",
            headers=tester_hdr,
        )
        assert r_execs.status_code == 200, r_execs.text
        exec_items = r_execs.json().get("executions") or r_execs.json().get("items") or []
        assert len(exec_items) == m1["merged_count"]

        # 13. Export Golden Suite via corporate QC .xlsx template
        r_exp = client.post(
            f"/qa/comparisons/{cmp_id}/export",
            json={
                "project_id": proj,
                "format": "xlsx",
                "template_id": qc_tpl_id,
                "include_merged_only": True,
            },
            headers=tester_hdr,
        )
        assert r_exp.status_code == 200, r_exp.text
        assert r_exp.headers.get("x-content-type-options") == "nosniff"
        assert r_exp.headers.get("content-security-policy") == "sandbox"
        assert "attachment;" in (r_exp.headers.get("content-disposition") or "")

        wb_out = openpyxl.load_workbook(io.BytesIO(r_exp.content), data_only=False)
        ws_out = wb_out["QC_Matrix"]

        # Banner merge & variable substitution preserved
        assert "A1:G1" in {str(rng) for rng in ws_out.merged_cells.ranges}
        assert "ODC 3-Member QC Audit" in str(ws_out["A1"].value or "")
        assert "{{title}}" not in str(ws_out["A1"].value or "")

        # Freeze panes preserved
        assert ws_out.freeze_panes == "A4"

        # Multilingual headers on row 3 preserved verbatim
        assert [ws_out.cell(row=3, column=c).value for c in range(1, 8)] == [
            "TC ID",
            "Tên kịch bản",
            "前提条件",
            "Các bước",
            "期待結果",
            "Priority",
            "Ghi chú",
        ]

        # Formula summary row shifted down cleanly from row 5 (1 sample slot on row 4)
        expected_overflow = m1["merged_count"] - 1
        summary_row = 5 + expected_overflow
        expected_end_row = 4 + expected_overflow
        assert ws_out.cell(row=summary_row, column=1).value == "Total"
        shifted_formula = str(ws_out.cell(row=summary_row, column=2).value or "")
        assert shifted_formula == f"=COUNTA(A4:A{expected_end_row})", (
            f"Expected shifted formula =COUNTA(A4:A{expected_end_row}), got {shifted_formula!r}"
        )

        # CWE-1236 payload neutralized to '=CMD|' /C calc'!A0 & zero raw formula cells in data rows
        data_strings: List[str] = []
        for r_idx in range(4, summary_row):
            for c_idx in range(1, 8):
                val = ws_out.cell(row=r_idx, column=c_idx).value
                if isinstance(val, str) and val:
                    data_strings.append(val)
                    assert not val.startswith(("=", "+", "-", "@")), (
                        f"Un-neutralized CWE-1236 formula cell at R{r_idx}C{c_idx}: {val!r}"
                    )
        assert f"'{CWE1236_PAYLOAD}" in data_strings, (
            f"Expected neutralized payload '{CWE1236_PAYLOAD!r} in exported data rows: {data_strings}"
        )


# ===========================================================================
# 3. Adversarial Cross-Subsystem Security & Boundary Checks
# ===========================================================================


def test_adversarial_client_portal_only_isolated_across_all_internal_routes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`client` (`portal:only`) MUST get 403 across all internal route groups and 200 on /portal/summary."""
    proj = "proj_client_isolation"
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        tenant_manager.ensure_project_database(proj, name=proj)
        seed_account("sec_client", password=TEST_PASSWORD, role_preset="client", allowed_projects=proj)
        client_hdr = _auth_header(login_session(client, "sec_client", TEST_PASSWORD))

        blocked_internal_paths = (
            f"/templates?project_id={proj}",
            f"/translate/glossary?project_id={proj}",
            f"/qa/comparisons?project_id={proj}",
            f"/ba/requirements?project_id={proj}",
            "/pm/team/users",
            "/admin/gateway/upstreams",
            f"/workflows/templates?project_id={proj}",
        )
        for path in blocked_internal_paths:
            resp = client.get(path, headers=client_hdr)
            assert resp.status_code == 403, (
                f"portal:only client unexpectedly got {resp.status_code} on {path}: {resp.text}"
            )

        # Client portal summary remains accessible (200)
        r_portal = client.get(f"/portal/summary?project_id={proj}", headers=client_hdr)
        assert r_portal.status_code == 200, r_portal.text


def test_adversarial_pm_cannot_escalate_or_create_admin_account(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Delegated PM team management MUST block creating an `admin` account with HTTP 403."""
    proj = "proj_pm_esc"
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        tenant_manager.ensure_project_database(proj, name=proj)
        seed_account("sec_pm", password=TEST_PASSWORD, role_preset="pm", allowed_projects=proj)
        pm_hdr = _auth_header(login_session(client, "sec_pm", TEST_PASSWORD))

        resp = client.post(
            "/pm/team/users",
            json={
                "username": "rogue_admin",
                "password": TEST_PASSWORD,
                "role_preset": "admin",
                "allowed_projects": [proj],
            },
            headers=pm_hdr,
        )
        assert resp.status_code == 403, f"Expected 403 on PM->admin escalation, got {resp.status_code}: {resp.text}"

        row = db.fetchone("SELECT username FROM mcp_accounts WHERE username = ?", ("rogue_admin",))
        assert row is None, "Escalated admin account must NOT be persisted in mcp_accounts"


@pytest.mark.parametrize(
    "payload",
    [
        "__import__('os')",
        "eval('1')",
        "().__class__.__base__.__subclasses__()",
        "exec('import os')",
        "steps.a.output.__class__",
        "trigger.input.__globals__",
    ],
)
def test_adversarial_workflow_expression_engine_blocks_rce_payloads(payload: str) -> None:
    """Non-`eval` workflow expression parser safely rejects injection/RCE payloads."""
    with pytest.raises(UnsafeExpressionError) as cond_exc:
        validate_condition(payload)
    assert cond_exc.value.code == "unsafe_expression"

    with pytest.raises(UnsafeExpressionError) as eval_exc:
        evaluate_condition(payload, {"trigger": {"input": {}}, "steps": {"a": {"output": {}}}})
    assert eval_exc.value.code == "unsafe_expression"

    with pytest.raises(UnsafeExpressionError) as tpl_exc:
        validate_template(f"{{{{ {payload} }}}}")
    assert tpl_exc.value.code == "unsafe_expression"


def test_workflow_expression_engine_allows_safe_conditions() -> None:
    """Sanity check ensuring safe allowlisted expressions evaluate accurately."""
    ctx = {"trigger": {"input": {"env": "prod", "count": 3}}, "steps": {"s1": {"status": "ok"}}}
    assert evaluate_condition("trigger.input.env == 'prod' and steps.s1.status == 'ok'", ctx) is True
    assert evaluate_condition("trigger.input.count > 5", ctx) is False


def test_adversarial_v1_responses_returns_clean_501_authenticated_and_401_unauth(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`/v1/responses` returns clean non-500 501 OpenAI envelope when authenticated and 401 unauth."""
    proj = "proj_gw_resp"
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        tenant_manager.ensure_project_database(proj, name=proj)
        seed_account("gw_dev", password=TEST_PASSWORD, role_preset="developer", allowed_projects=proj)
        gw_token, _key_row = oauth_service.issue_gateway_key(
            "gw_dev",
            project_id=proj,
            ttl_seconds=3600,
            issued_by="audit_admin",
        )

        # Unauthenticated request fails closed with 401
        r_unauth = client.post("/v1/responses", json={"model": "any", "input": "ping"})
        assert r_unauth.status_code == 401, r_unauth.text
        assert r_unauth.json()["error"]["type"] == "authentication_error"

        # Authenticated request returns clean non-500 501 not_implemented envelope
        r_auth = client.post(
            "/v1/responses",
            headers=_auth_header(gw_token),
            json={"model": "any", "input": "hello"},
        )
        assert r_auth.status_code == 501, r_auth.text
        body = r_auth.json()
        assert "detail" not in body
        assert body["error"]["code"] == "not_implemented"
        assert body["error"]["type"] == "not_implemented_error"
