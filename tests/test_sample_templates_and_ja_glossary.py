"""Comprehensive unit, integration, security, boundary, and UI contract tests for
Sample Template Downloads & Multi-Column JA/VI/EN Excel Glossary Import
(Task TEST-SAMPLES-AND-JA-GLOSSARY).

Coverage:
1. Glossary Sample Downloads (`GET /translate/glossary/sample`) & Multi-Column
   JA/VI/EN Excel/CSV/JSON Import (`POST /translate/glossary/import`):
   - `.xlsx` (`multilingual_ja_vi_en` & `pair`), `.csv` (`multilingual_ja_vi_en` &
     `pair`), `.json`; safe download headers, `400` on invalid format/style, `401`
     unauth, `403` for `client`, `200` for `reader`.
   - Full round-trip: downloaded `glossary_sample_ja_vi_en.xlsx` ->
     `POST /translate/glossary/import` (`bidirectional=false`) -> verifies `ja->vi`
     (`検収`->`Nghiệm thu`), `ja->en` (`検収`->`Acceptance Inspection`), and `DNT`
     (`Project-Brain`) are persisted AND immediately applied by `POST /translate`
     for both JA->VI and JA->EN (offline fallback + spy LLM prompt verification).
   - Bidirectional round-trip: re-upload with `bidirectional=true` -> verifies
     reverse pairs (`vi->ja`, `en->ja`) are created and applied cleanly.
   - Boundary & security: `.xlsm`, spoofed `.xlsx` with `xl/vbaProject.bin`, and
     spoofed `.xlsx` with Excel 4.0 `xl/macrosheets/sheet1.xml` rejected `400`
     (`macros_forbidden`); `>5,000` expanded rows rejected `400`; NUL byte in cell
     rejected `400`; `auditor`/`trainee`/`kb_reader`/`doc_reader`/`client` blocked
     `403` on import.
2. QC Test Case Sample Downloads (`GET /qa/testcase-sets/sample`):
   - `format=xlsx` and `format=csv` across all 3 languages (`vi`, `en`, `ja`);
     safe download headers, `400` on invalid `format`/`lang`, `401` unauth, `403`
     for `client`.
   - Full round-trip: feed each of the 6 downloaded payloads directly into
     `POST /qa/testcase-sets/upload` -> verify all 4 sample rows (Happy Path,
     Boundary `B1`, Security `B5`, Concurrency `B7`) parse cleanly with 0 warnings.
3. Template Hub Starter Samples (`GET /templates/samples` &
   `GET /templates/samples/{kind}`):
   - `GET /templates/samples` returns all 5 kinds (`pm_docx`, `ba_docx`,
     `qc_xlsx`, `ba_rtm_xlsx`, `pm_md`); `401` unauth, `403` for `client`.
   - Download all 5 kinds (safe download headers, `400 invalid_sample_kind` on
     unknown kind) AND round-trip upload each directly to `POST /templates/upload`
     -> verify valid `schema_json` (headings/tables/sheets/freeze panes/formulas/
     `{{variables}}`) extracted cleanly for all 5.
4. Frontend UI Wiring & Hygiene Check:
   - Verify `translator_studio.js`, `qc_compare.js`, `qc_workbench.js`, and
     `template_hub.js` expose the sample download buttons & endpoints, pass
     `node --check`, and maintain 0 inline `on*=` handlers & 0 external CDN URLs.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import re
import shutil
import subprocess
import unicodedata
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import docx
import openpyxl
import pytest

from projectbrain.gateway.project_memberships import upsert_project_membership
from projectbrain.graphify_engine import qc_compare, template_hub, translator
from projectbrain.server.routes import translate as translate_routes
from tests.ges_helpers import login_session, make_ges_client, seed_account

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_MODULES_ROOT = REPO_ROOT / "src" / "projectbrain" / "server" / "static" / "modules"

_CDN_RE = re.compile(
    r"https?://(?:cdn\.|unpkg\.|cdnjs\.|fonts\.googleapis|fonts\.gstatic|jsdelivr)",
    re.I,
)
_INLINE_EVENT_ATTR_RE = re.compile(
    r"(?<!\.)\bon(?:click|change|input|submit|load|error|focus|blur|keyup|keydown|"
    r"mousedown|mouseup|mouseover|mouseout|dblclick|contextmenu)\s*=\s*[\"']",
    re.I,
)


# =====================================================================
# Shared Fixtures & Helpers
# =====================================================================


def _auth(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _assert_safe_download_headers(
    resp: Any,
    *,
    expected_filename: Optional[str] = None,
    expected_ext: Optional[str] = None,
) -> None:
    cd = resp.headers.get("content-disposition", "")
    assert cd.startswith("attachment;"), f"Expected attachment Content-Disposition, got {cd!r}"
    if expected_filename is not None:
        assert expected_filename in cd, f"Expected filename {expected_filename!r} in {cd!r}"
    if expected_ext is not None:
        assert expected_ext in cd, f"Expected extension {expected_ext!r} in {cd!r}"
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("content-security-policy") == "sandbox"


def _inject_zip_entry(base_zip_bytes: bytes, entry_name: str, entry_bytes: bytes) -> bytes:
    """Append a synthetic entry into an existing OOXML ZIP container."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base_zip_bytes), "r") as zin:
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                zout.writestr(item, zin.read(item.filename))
            zout.writestr(entry_name, entry_bytes)
    return out.getvalue()


def _extract_untrusted_payload(user_prompt: str) -> str:
    m = re.search(
        r"<pb_untrusted_nonce_[a-zA-Z0-9]+>\n(.*?)\n</pb_untrusted_nonce_[a-zA-Z0-9]+>",
        user_prompt,
        re.DOTALL,
    )
    return m.group(1) if m else user_prompt


def _parse_sse_events(raw_body: str) -> List[Tuple[str, Dict[str, Any]]]:
    """Parse ``event: ...\\ndata: {...}`` frames from an SSE response body."""
    events: List[Tuple[str, Dict[str, Any]]] = []
    cur_event = "message"
    cur_data_lines: List[str] = []
    for raw_line in raw_body.splitlines():
        line = raw_line.strip("\r")
        if not line:
            if cur_data_lines:
                events.append((cur_event, json.loads("\n".join(cur_data_lines))))
            cur_event = "message"
            cur_data_lines = []
            continue
        if line.startswith("event:"):
            cur_event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            cur_data_lines.append(line.split(":", 1)[1].strip())
    if cur_data_lines:
        events.append((cur_event, json.loads("\n".join(cur_data_lines))))
    return events


def _patch_translate_spy_llm(
    monkeypatch: pytest.MonkeyPatch,
    transform: Callable[[str], str],
    captured_prompts: List[Tuple[str, str]],
) -> None:
    def _sync_call(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
        captured_prompts.append((system_prompt, user_prompt))
        payload = _extract_untrusted_payload(user_prompt)
        return {
            "text": transform(payload),
            "finish_reason": "stop",
            "provider_used": "spy_llm",
            "model_used": "spy-translator-v1",
        }

    async def _async_call(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
        return _sync_call(user_prompt, system_prompt=system_prompt)

    async def _fake_resolver(
        *, username: Optional[str] = None, project_id: Optional[str] = None
    ):
        return _sync_call, _async_call, "spy_llm", "spy-translator-v1"

    monkeypatch.setattr(translate_routes, "_resolve_translation_llm_caller", _fake_resolver)


def _build_matrix_xlsx_bytes(row_count: int) -> bytes:
    """Build a valid `.xlsx` with JA/VI/EN multi-column headers and ``row_count`` rows."""
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet("Glossary")
    ws.append(["ja", "vi", "en", "context_note", "do_not_translate", "domain_role"])
    for idx in range(row_count):
        ws.append(
            [
                f"用語_{idx}",
                f"Thuật ngữ {idx}",
                f"Term {idx}",
                f"Note {idx}",
                "false",
                "general",
            ]
        )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture()
def api_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Isolated GES TestClient with jailed blob dirs & offline-safe translator."""
    tpl_dir = tmp_path / "template_blobs"
    tr_dir = tmp_path / "translation_blobs"
    tpl_dir.mkdir(parents=True, exist_ok=True)
    tr_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.delenv("PB_READ_ONLY", raising=False)
    monkeypatch.delenv("OM_READ_ONLY", raising=False)
    monkeypatch.delenv("PB_TRANSLATE_TEXT_RATE_LIMIT", raising=False)
    monkeypatch.delenv("PB_TRANSLATE_FILE_RATE_LIMIT", raising=False)

    async def _no_auto_llm(_eff: Dict[str, Any]):
        return None

    monkeypatch.setattr(translate_routes, "_select_auto_llm_candidate", _no_auto_llm)
    translate_routes.translate_rate_limiter.reset()

    extra_env = {
        "PB_TEMPLATES_DIR": str(tpl_dir),
        "PB_TRANSLATION_ARTIFACTS_DIR": str(tr_dir),
    }
    with make_ges_client(monkeypatch, tmp_path, local_only=True, extra_env=extra_env) as (
        client,
        env_info,
    ):
        dev = seed_account("dev_brse", role_preset="developer", allowed_projects="*")
        qc = seed_account("qc_lead", role_preset="qc", allowed_projects="*")
        client_acct = seed_account("portal_client", role_preset="client", allowed_projects="*")
        reader_acct = seed_account("auditor_reader", role_preset="auditor", allowed_projects="*")

        env_info.update(
            {
                "tpl_dir": tpl_dir,
                "tr_dir": tr_dir,
                "dev_headers": _auth(login_session(client, dev["username"], dev["password"])),
                "qc_headers": _auth(login_session(client, qc["username"], qc["password"])),
                "client_headers": _auth(
                    login_session(client, client_acct["username"], client_acct["password"])
                ),
                "reader_headers": _auth(
                    login_session(client, reader_acct["username"], reader_acct["password"])
                ),
            }
        )
        try:
            yield client, env_info
        finally:
            translate_routes.translate_rate_limiter.reset()


# =====================================================================
# 1. Glossary Sample Downloads & Multi-Column JA/VI/EN Excel Import
# =====================================================================


@pytest.mark.parametrize(
    ("fmt", "style", "expected_name"),
    [
        ("xlsx", "multilingual_ja_vi_en", "glossary_sample_ja_vi_en.xlsx"),
        ("xlsx", "pair", "glossary_sample_pair.xlsx"),
        ("csv", "multilingual_ja_vi_en", "glossary_sample_ja_vi_en.csv"),
        ("csv", "pair", "glossary_sample_pair.csv"),
        ("json", "multilingual_ja_vi_en", "glossary_sample_ja_vi_en.json"),
        ("json", "pair", "glossary_sample_pair.json"),
    ],
)
def test_glossary_sample_downloads_all_formats_and_styles(
    api_env, fmt: str, style: str, expected_name: str
) -> None:
    """GET /translate/glossary/sample returns valid payloads with safe headers across xlsx/csv/json & styles."""
    client, env = api_env

    resp = client.get(
        "/translate/glossary/sample",
        params={"format": fmt, "style": style},
        headers=env["dev_headers"],
    )
    assert resp.status_code == 200, resp.text
    _assert_safe_download_headers(resp, expected_filename=expected_name)
    assert len(resp.content) > 64

    if fmt == "xlsx":
        wb = openpyxl.load_workbook(io.BytesIO(resp.content), data_only=True)
        try:
            expected_sheet = (
                "Glossary_JA_VI_EN" if style == "multilingual_ja_vi_en" else "Glossary_Pair"
            )
            assert expected_sheet in wb.sheetnames
            assert "Guide" in wb.sheetnames
            ws = wb[expected_sheet]
            rows = list(ws.iter_rows(values_only=True))
            assert len(rows) >= 7  # 1 header + 6 sample rows
            header_joined = " ".join(str(c or "") for c in rows[0])
            if style == "multilingual_ja_vi_en":
                assert "JA" in header_joined
                assert "VI" in header_joined
                assert "EN" in header_joined
            else:
                assert "source_term" in header_joined
                assert "target_term" in header_joined
            flat_text = " ".join(str(c or "") for r in rows for c in r)
            assert "検収" in flat_text
            assert "Project-Brain" in flat_text
        finally:
            wb.close()
    elif fmt == "csv":
        decoded = resp.content.decode("utf-8-sig")
        parsed_rows = list(csv.reader(io.StringIO(decoded)))
        assert len(parsed_rows) >= 7
        if style == "multilingual_ja_vi_en":
            assert parsed_rows[0][:3] == ["ja", "vi", "en"]
        else:
            assert parsed_rows[0][:4] == [
                "source_term",
                "target_term",
                "source_lang",
                "target_lang",
            ]
        assert "検収" in decoded
        assert "Project-Brain" in decoded
    else:
        payload = resp.json()
        assert isinstance(payload.get("terms"), list)
        assert len(payload["terms"]) >= 11
        sources = {t["source_term"] for t in payload["terms"]}
        assert "検収" in sources
        assert "Project-Brain" in sources


def test_glossary_sample_auth_rbac_and_invalid_params(api_env) -> None:
    """GET /translate/glossary/sample enforces 401 unauth, 403 client, 200 reader, and 400 on invalid format/style."""
    client, env = api_env

    # 401 Unauthenticated
    r_unauth = client.get("/translate/glossary/sample", params={"format": "xlsx"})
    assert r_unauth.status_code == 401, r_unauth.text

    # 403 Client (portal:only)
    r_client = client.get(
        "/translate/glossary/sample",
        params={"format": "xlsx"},
        headers=env["client_headers"],
    )
    assert r_client.status_code == 403, r_client.text

    # 200 Reader (non-portal reader can download sample templates)
    r_reader = client.get(
        "/translate/glossary/sample",
        params={"format": "csv", "style": "multilingual_ja_vi_en"},
        headers=env["reader_headers"],
    )
    assert r_reader.status_code == 200, r_reader.text
    _assert_safe_download_headers(r_reader, expected_filename="glossary_sample_ja_vi_en.csv")

    # 400 Invalid format
    for bad_fmt in ("xml", "pdf", "xlsm", "exe"):
        r_bad = client.get(
            "/translate/glossary/sample",
            params={"format": bad_fmt},
            headers=env["dev_headers"],
        )
        assert r_bad.status_code == 400, f"Expected 400 for format={bad_fmt}, got {r_bad.status_code}: {r_bad.text}"

    # 400 Invalid style
    r_bad_style = client.get(
        "/translate/glossary/sample",
        params={"format": "xlsx", "style": "invalid_style"},
        headers=env["dev_headers"],
    )
    assert r_bad_style.status_code == 400, r_bad_style.text


def test_glossary_ja_vi_en_xlsx_full_round_trip_and_translation_application(
    api_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Download JA/VI/EN .xlsx -> import (bidirectional=false) -> apply in POST /translate (JA->VI & JA->EN) -> re-import (bidirectional=true)."""
    client, env = api_env
    headers = env["dev_headers"]
    proj = "proj_ja_glossary_rt"

    # Step 1: Download the multilingual JA/VI/EN .xlsx sample
    r_dl = client.get(
        "/translate/glossary/sample",
        params={"format": "xlsx", "style": "multilingual_ja_vi_en"},
        headers=headers,
    )
    assert r_dl.status_code == 200, r_dl.text
    _assert_safe_download_headers(r_dl, expected_filename="glossary_sample_ja_vi_en.xlsx")
    sample_xlsx_bytes = r_dl.content

    # Step 2: Upload downloaded .xlsx directly to POST /translate/glossary/import (bidirectional=false)
    r_imp = client.post(
        "/translate/glossary/import",
        data={"project_id": proj, "bidirectional": "false"},
        files={
            "file": (
                "glossary_sample_ja_vi_en.xlsx",
                sample_xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=headers,
    )
    assert r_imp.status_code == 200, r_imp.text
    imp_body = r_imp.json()
    assert imp_body["detected_format"] == "multilingual_matrix"
    assert imp_body["bidirectional"] is False
    assert imp_body["skipped_count"] == 0
    assert imp_body["errors"] == []
    # 5 translatable JA/VI/EN rows -> full pairwise expansion:
    # 5 ja->vi + 5 ja->en + 5 en->vi = 15 pairs, plus 1 DNT row = 16 total
    assert imp_body["imported_count"] == 16
    assert imp_body["updated_count"] == 0

    # Step 3: Verify stored entries in GET /translate/glossary
    r_list = client.get(
        "/translate/glossary",
        params={"project_id": proj, "limit": 100},
        headers=headers,
    )
    assert r_list.status_code == 200, r_list.text
    terms = r_list.json()["terms"]
    assert len(terms) == 16

    by_key = {
        (t["source_lang"], t["target_lang"], t["source_term"]): t
        for t in terms
    }
    assert ("ja", "vi", "検収") in by_key
    assert by_key[("ja", "vi", "検収")]["target_term"] == "Nghiệm thu"
    assert by_key[("ja", "vi", "検収")]["do_not_translate"] is False

    assert ("ja", "en", "検収") in by_key
    assert by_key[("ja", "en", "検収")]["target_term"] == "Acceptance Inspection"
    assert by_key[("ja", "en", "検収")]["do_not_translate"] is False

    # Full pairwise expansion also generates en->vi directly when bidirectional=false
    assert ("en", "vi", "Acceptance Inspection") in by_key
    assert by_key[("en", "vi", "Acceptance Inspection")]["target_term"] == "Nghiệm thu"
    assert by_key[("en", "vi", "Acceptance Inspection")]["do_not_translate"] is False
    assert ("en", "vi", "Basic Design") in by_key
    assert by_key[("en", "vi", "Basic Design")]["target_term"] == "Thiết kế cơ bản"

    assert ("auto", "auto", "Project-Brain") in by_key
    assert by_key[("auto", "auto", "Project-Brain")]["do_not_translate"] is True
    assert by_key[("auto", "auto", "Project-Brain")]["case_sensitive"] is True

    # No reverse pairs yet when bidirectional=false
    assert ("vi", "ja", "Nghiệm thu") not in by_key
    assert ("en", "ja", "Acceptance Inspection") not in by_key
    assert ("vi", "en", "Nghiệm thu") not in by_key

    # Step 4A: Immediate application in POST /translate (OFFLINE fallback mode — JA->VI and JA->EN)
    ja_sentence = "Project-Brain の検収と基本設計を完了しました。"

    r_tr_vi_off = client.post(
        "/translate",
        json={
            "project_id": proj,
            "text": ja_sentence,
            "source_lang": "ja",
            "target_lang": "vi",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_tr_vi_off.status_code == 200, r_tr_vi_off.text
    vi_off_data = r_tr_vi_off.json()
    assert vi_off_data["is_partial_offline"] is True
    assert "Nghiệm thu" in vi_off_data["translated_text"]
    assert "Thiết kế cơ bản" in vi_off_data["translated_text"]
    assert "Project-Brain" in vi_off_data["translated_text"]
    assert "検収" not in vi_off_data["translated_text"]

    r_tr_en_off = client.post(
        "/translate",
        json={
            "project_id": proj,
            "text": ja_sentence,
            "source_lang": "ja",
            "target_lang": "en",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_tr_en_off.status_code == 200, r_tr_en_off.text
    en_off_data = r_tr_en_off.json()
    assert en_off_data["is_partial_offline"] is True
    assert "Acceptance Inspection" in en_off_data["translated_text"]
    assert "Basic Design" in en_off_data["translated_text"]
    assert "Project-Brain" in en_off_data["translated_text"]
    assert "検収" not in en_off_data["translated_text"]

    # Step 4B: Immediate application in POST /translate (SPY LLM verification — JA->VI and JA->EN)
    captured_vi: List[Tuple[str, str]] = []
    _patch_translate_spy_llm(
        monkeypatch,
        lambda s: s.replace("検収", "Nghiệm thu").replace("基本設計", "Thiết kế cơ bản"),
        captured_vi,
    )
    r_tr_vi_spy = client.post(
        "/translate",
        json={
            "project_id": proj,
            "text": ja_sentence,
            "source_lang": "ja",
            "target_lang": "vi",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_tr_vi_spy.status_code == 200, r_tr_vi_spy.text
    vi_spy_data = r_tr_vi_spy.json()
    assert vi_spy_data["provider_used"] == "spy_llm"
    assert "Project-Brain" in vi_spy_data["translated_text"]
    assert "Nghiệm thu" in vi_spy_data["translated_text"]
    assert len(captured_vi) == 1
    _sys_vi, usr_vi = captured_vi[0]
    # DNT term must be shielded as [[PB_DNT_0]] before reaching LLM
    assert "[[PB_DNT_0]]" in usr_vi
    assert "Project-Brain" not in usr_vi
    # Glossary instruction must include JA->VI mapping
    assert "検収" in usr_vi and "Nghiệm thu" in usr_vi

    captured_en: List[Tuple[str, str]] = []
    _patch_translate_spy_llm(
        monkeypatch,
        lambda s: s.replace("検収", "Acceptance Inspection").replace("基本設計", "Basic Design"),
        captured_en,
    )
    r_tr_en_spy = client.post(
        "/translate",
        json={
            "project_id": proj,
            "text": ja_sentence,
            "source_lang": "ja",
            "target_lang": "en",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_tr_en_spy.status_code == 200, r_tr_en_spy.text
    en_spy_data = r_tr_en_spy.json()
    assert en_spy_data["provider_used"] == "spy_llm"
    assert "Project-Brain" in en_spy_data["translated_text"]
    assert "Acceptance Inspection" in en_spy_data["translated_text"]
    assert len(captured_en) == 1
    _sys_en, usr_en = captured_en[0]
    assert "[[PB_DNT_0]]" in usr_en
    assert "Project-Brain" not in usr_en
    assert "検収" in usr_en and "Acceptance Inspection" in usr_en

    # Step 5: Re-upload the SAME .xlsx with bidirectional=true -> reverse pairs created cleanly
    r_imp_bi = client.post(
        "/translate/glossary/import",
        data={"project_id": proj, "bidirectional": "true"},
        files={
            "file": (
                "glossary_sample_ja_vi_en.xlsx",
                sample_xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=headers,
    )
    assert r_imp_bi.status_code == 200, r_imp_bi.text
    bi_body = r_imp_bi.json()
    assert bi_body["detected_format"] == "multilingual_matrix"
    assert bi_body["bidirectional"] is True
    assert bi_body["skipped_count"] == 0
    assert bi_body["errors"] == []
    assert bi_body["updated_count"] == 16  # Existing 16 entries (ja->vi, ja->en, en->vi, DNT) updated
    assert bi_body["imported_count"] == 15  # 5 vi->ja + 5 en->ja + 5 vi->en newly added

    r_list_bi = client.get(
        "/translate/glossary",
        params={"project_id": proj, "limit": 100},
        headers=headers,
    )
    assert r_list_bi.status_code == 200, r_list_bi.text
    bi_terms = r_list_bi.json()["terms"]
    assert len(bi_terms) == 31
    bi_by_key = {
        (t["source_lang"], t["target_lang"], t["source_term"]): t
        for t in bi_terms
    }
    assert bi_by_key[("vi", "ja", "Nghiệm thu")]["target_term"] == "検収"
    assert bi_by_key[("en", "ja", "Acceptance Inspection")]["target_term"] == "検収"
    assert bi_by_key[("en", "vi", "Acceptance Inspection")]["target_term"] == "Nghiệm thu"
    assert bi_by_key[("vi", "en", "Nghiệm thu")]["target_term"] == "Acceptance Inspection"
    assert bi_by_key[("vi", "ja", "Thiết kế cơ bản")]["target_term"] == "基本設計"
    assert bi_by_key[("en", "ja", "Basic Design")]["target_term"] == "基本設計"
    assert bi_by_key[("en", "vi", "Basic Design")]["target_term"] == "Thiết kế cơ bản"
    assert bi_by_key[("vi", "en", "Thiết kế cơ bản")]["target_term"] == "Basic Design"

    # Verify reverse pair works immediately in offline fallback (restore offline resolver)
    async def _offline_resolver(*, username: Optional[str] = None, project_id: Optional[str] = None):
        return None, None, None, None

    monkeypatch.setattr(translate_routes, "_resolve_translation_llm_caller", _offline_resolver)

    r_rev_vi_ja = client.post(
        "/translate",
        json={
            "project_id": proj,
            "text": "Hoàn thành Nghiệm thu cho Project-Brain.",
            "source_lang": "vi",
            "target_lang": "ja",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_rev_vi_ja.status_code == 200, r_rev_vi_ja.text
    assert "検収" in r_rev_vi_ja.json()["translated_text"]
    assert "Project-Brain" in r_rev_vi_ja.json()["translated_text"]

    r_rev_en_ja = client.post(
        "/translate",
        json={
            "project_id": proj,
            "text": "Complete Acceptance Inspection for Project-Brain.",
            "source_lang": "en",
            "target_lang": "ja",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_rev_en_ja.status_code == 200, r_rev_en_ja.text
    assert "検収" in r_rev_en_ja.json()["translated_text"]
    assert "Project-Brain" in r_rev_en_ja.json()["translated_text"]

    # Verify pairwise en->vi and reverse vi->en work immediately in offline fallback
    r_pair_en_vi = client.post(
        "/translate",
        json={
            "project_id": proj,
            "text": "Complete Acceptance Inspection and Basic Design for Project-Brain.",
            "source_lang": "en",
            "target_lang": "vi",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_pair_en_vi.status_code == 200, r_pair_en_vi.text
    assert "Nghiệm thu" in r_pair_en_vi.json()["translated_text"]
    assert "Thiết kế cơ bản" in r_pair_en_vi.json()["translated_text"]
    assert "Project-Brain" in r_pair_en_vi.json()["translated_text"]

    r_rev_vi_en = client.post(
        "/translate",
        json={
            "project_id": proj,
            "text": "Hoàn thành Nghiệm thu và Thiết kế cơ bản cho Project-Brain.",
            "source_lang": "vi",
            "target_lang": "en",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_rev_vi_en.status_code == 200, r_rev_vi_en.text
    assert "Acceptance Inspection" in r_rev_vi_en.json()["translated_text"]
    assert "Basic Design" in r_rev_vi_en.json()["translated_text"]
    assert "Project-Brain" in r_rev_vi_en.json()["translated_text"]


def test_glossary_csv_and_json_sample_round_trip(api_env) -> None:
    """Downloaded CSV (multilingual_ja_vi_en) and JSON samples also round-trip cleanly into import."""
    client, env = api_env
    headers = env["dev_headers"]

    # CSV multilingual round-trip
    r_csv_dl = client.get(
        "/translate/glossary/sample",
        params={"format": "csv", "style": "multilingual_ja_vi_en"},
        headers=headers,
    )
    assert r_csv_dl.status_code == 200
    r_csv_imp = client.post(
        "/translate/glossary/import",
        data={"project_id": "proj_csv_rt", "bidirectional": "false"},
        files={"file": ("glossary_sample_ja_vi_en.csv", r_csv_dl.content, "text/csv")},
        headers=headers,
    )
    assert r_csv_imp.status_code == 200, r_csv_imp.text
    assert r_csv_imp.json()["detected_format"] == "multilingual_matrix"
    # 5 translatable JA/VI/EN rows -> 5 ja->vi + 5 ja->en + 5 en->vi = 15 pairs + 1 DNT = 16
    assert r_csv_imp.json()["imported_count"] == 16
    assert r_csv_imp.json()["skipped_count"] == 0
    r_csv_list = client.get(
        "/translate/glossary",
        params={"project_id": "proj_csv_rt", "limit": 100},
        headers=headers,
    )
    assert r_csv_list.status_code == 200, r_csv_list.text
    csv_keys = {
        (t["source_lang"], t["target_lang"], t["source_term"]): t["target_term"]
        for t in r_csv_list.json()["terms"]
    }
    assert csv_keys[("en", "vi", "Acceptance Inspection")] == "Nghiệm thu"
    assert csv_keys[("ja", "vi", "検収")] == "Nghiệm thu"
    assert csv_keys[("ja", "en", "検収")] == "Acceptance Inspection"

    # JSON pair round-trip
    r_json_dl = client.get(
        "/translate/glossary/sample",
        params={"format": "json", "style": "pair"},
        headers=headers,
    )
    assert r_json_dl.status_code == 200
    r_json_imp = client.post(
        "/translate/glossary/import",
        data={"project_id": "proj_json_rt"},
        files={"file": ("glossary_sample_pair.json", r_json_dl.content, "application/json")},
        headers=headers,
    )
    assert r_json_imp.status_code == 200, r_json_imp.text
    assert r_json_imp.json()["imported_count"] == 11
    assert r_json_imp.json()["skipped_count"] == 0


def test_glossary_import_xlsm_rejected_with_macros_forbidden(api_env) -> None:
    """Macro-enabled .xlsm glossary uploads must be rejected with HTTP 400 and error code `macros_forbidden`."""
    client, env = api_env
    headers = env["dev_headers"]
    proj = "proj_glossary_xlsm_sec"

    base_xlsx = client.get(
        "/translate/glossary/sample",
        params={"format": "xlsx", "style": "multilingual_ja_vi_en"},
        headers=headers,
    ).content

    r_xlsm = client.post(
        "/translate/glossary/import",
        data={"project_id": proj},
        files={
            "file": (
                "evil_glossary.xlsm",
                base_xlsx,
                "application/vnd.ms-excel.sheet.macroEnabled.12",
            )
        },
        headers=headers,
    )
    assert r_xlsm.status_code == 400, r_xlsm.text
    assert "macros_forbidden" in r_xlsm.text, (
        f"Expected error code 'macros_forbidden' for .xlsm upload, got: {r_xlsm.text}"
    )


def test_glossary_import_security_macros_row_cap_nul_and_rbac(
    api_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject spoofed vbaProject.bin, Excel 4.0 macrosheets, >5000 expanded rows, NUL bytes, and non-writer RBAC."""
    client, env = api_env
    headers = env["dev_headers"]
    proj = "proj_glossary_sec"

    # Grab a valid sample .xlsx as base archive
    base_xlsx = client.get(
        "/translate/glossary/sample",
        params={"format": "xlsx", "style": "multilingual_ja_vi_en"},
        headers=headers,
    ).content

    # 1. Spoofed .xlsx with xl/vbaProject.bin -> 400 macros_forbidden
    spoof_vba = _inject_zip_entry(base_xlsx, "xl/vbaProject.bin", b"\xd0\xcf\x11\xe0FAKE_VBA")
    r_vba = client.post(
        "/translate/glossary/import",
        data={"project_id": proj},
        files={"file": ("spoof_vba.xlsx", spoof_vba, "application/octet-stream")},
        headers=headers,
    )
    assert r_vba.status_code == 400, r_vba.text
    assert "macros_forbidden" in r_vba.text

    # 3. Spoofed .xlsx with Excel 4.0 xl/macrosheets/sheet1.xml -> 400 macros_forbidden
    spoof_xlm4 = _inject_zip_entry(
        base_xlsx,
        "xl/macrosheets/sheet1.xml",
        b'<?xml version="1.0"?><xm:macrosheet xmlns:xm="http://schemas.microsoft.com/office/excel/2006/main"/>',
    )
    r_xlm4 = client.post(
        "/translate/glossary/import",
        data={"project_id": proj},
        files={"file": ("spoof_xlm4.xlsx", spoof_xlm4, "application/octet-stream")},
        headers=headers,
    )
    assert r_xlm4.status_code == 400, r_xlm4.text
    assert "macros_forbidden" in r_xlm4.text

    # 4. >5,000 expanded rows rejected 400:
    #    (a) 2,501 JA/VI/EN rows with bidirectional=false -> 5,002 expanded rows (>5,000)
    over_5000_xlsx = _build_matrix_xlsx_bytes(2501)
    r_over_uni = client.post(
        "/translate/glossary/import",
        data={"project_id": proj, "bidirectional": "false"},
        files={"file": ("over_5000_uni.xlsx", over_5000_xlsx, "application/octet-stream")},
        headers=headers,
    )
    assert r_over_uni.status_code == 400, r_over_uni.text
    assert "5000" in r_over_uni.text

    #    (b) 1,251 JA/VI/EN rows with bidirectional=true -> 5,004 expanded rows (>5,000)
    over_5000_bi_xlsx = _build_matrix_xlsx_bytes(1251)
    r_over_bi = client.post(
        "/translate/glossary/import",
        data={"project_id": proj, "bidirectional": "true"},
        files={"file": ("over_5000_bi.xlsx", over_5000_bi_xlsx, "application/octet-stream")},
        headers=headers,
    )
    assert r_over_bi.status_code == 400, r_over_bi.text
    assert "5000" in r_over_bi.text

    # 5. NUL byte in cell rejected 400 (CSV cell + XLSX raw XML + XLSX parsed cell guard)
    r_nul_csv = client.post(
        "/translate/glossary/import",
        data={"project_id": proj},
        files={"file": ("nul.csv", b"ja,vi,en\n\xe6\xa4\x9c\xe5\x8f\x8e\x00bad,Nghiem thu,Accept\n", "text/csv")},
        headers=headers,
    )
    assert r_nul_csv.status_code == 400, r_nul_csv.text

    # Inject a literal NUL byte into xl/worksheets/sheet1.xml of a valid xlsx -> rejected 400
    nul_xlsx_out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base_xlsx), "r") as zin, zipfile.ZipFile(
        nul_xlsx_out, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            content = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                content = content.replace(b"</sheetData>", b"\x00</sheetData>")
            zout.writestr(item, content)
    r_nul_xlsx = client.post(
        "/translate/glossary/import",
        data={"project_id": proj},
        files={"file": ("nul_cell.xlsx", nul_xlsx_out.getvalue(), "application/octet-stream")},
        headers=headers,
    )
    assert r_nul_xlsx.status_code == 400, r_nul_xlsx.text

    # Also unit-verify the explicit in-cell NUL guard inside _load_glossary_xlsx_records
    class _FakeSheet:
        def iter_rows(self, values_only: bool = True):
            yield ("ja", "vi", "en")
            yield ("検収\x00evil", "Nghiệm thu", "Accept")

    class _FakeWb:
        worksheets = [_FakeSheet()]

        def close(self) -> None:
            pass

    with monkeypatch.context() as mp:
        mp.setattr(openpyxl, "load_workbook", lambda *a, **kw: _FakeWb())
        with pytest.raises(translator.TranslatorValidationError, match="NUL"):
            translator._load_glossary_xlsx_records("nul_in_cell.xlsx", base_xlsx)

    # 6. RBAC: unauth -> 401; auditor, trainee, kb_reader, doc_reader, client -> 403
    r_unauth_imp = client.post(
        "/translate/glossary/import",
        data={"project_id": proj},
        files={"file": ("sample.xlsx", base_xlsx, "application/octet-stream")},
    )
    assert r_unauth_imp.status_code == 401, r_unauth_imp.text

    blocked_cases: List[Tuple[str, Dict[str, str]]] = []
    for preset in ("auditor", "trainee", "client"):
        acct = seed_account(f"blocked_{preset}_gl", role_preset=preset, allowed_projects="*")
        tok = login_session(client, acct["username"], acct["password"])
        blocked_cases.append((preset, _auth(tok)))
    for member_role in ("kb_reader", "doc_reader"):
        acct = seed_account(f"blocked_{member_role}_gl", role_preset="developer", allowed_projects=proj)
        upsert_project_membership(acct["username"], proj, member_role, granted_by="admin")
        tok = login_session(client, acct["username"], acct["password"])
        blocked_cases.append((member_role, _auth(tok)))

    for role_label, role_hdr in blocked_cases:
        r_blk = client.post(
            "/translate/glossary/import",
            data={"project_id": proj},
            files={"file": ("sample.xlsx", base_xlsx, "application/octet-stream")},
            headers=role_hdr,
        )
        assert r_blk.status_code == 403, (
            f"Role '{role_label}' MUST be blocked with 403 on glossary import, "
            f"got {r_blk.status_code}: {r_blk.text}"
        )


# =====================================================================
# 2. QC Test Case Sample Downloads & Round-Trip Upload
# =====================================================================


@pytest.mark.parametrize("fmt", ["xlsx", "csv"])
@pytest.mark.parametrize("lang", ["vi", "en", "ja"])
def test_qc_testcase_sample_download_and_zero_warning_upload_round_trip(
    api_env, fmt: str, lang: str
) -> None:
    """Download QC sample (.xlsx/.csv x vi/en/ja) -> feed directly into POST /qa/testcase-sets/upload with 0 warnings."""
    client, env = api_env
    qc_headers = env["qc_headers"]
    proj = f"proj_qc_sample_{fmt}_{lang}"
    expected_filename = f"qc_testcase_sample_{lang}.{fmt}"

    # 1. Download sample
    r_dl = client.get(
        "/qa/testcase-sets/sample",
        params={"format": fmt, "lang": lang, "project_id": proj},
        headers=qc_headers,
    )
    assert r_dl.status_code == 200, r_dl.text
    _assert_safe_download_headers(r_dl, expected_filename=expected_filename)
    assert len(r_dl.content) > 100

    # Verify structural integrity of downloaded workbook / CSV
    if fmt == "xlsx":
        wb = openpyxl.load_workbook(io.BytesIO(r_dl.content), data_only=True)
        try:
            assert wb.sheetnames == ["TestCases", "Column_Guide"]
            ws = wb["TestCases"]
            assert ws.freeze_panes == "A2"
            assert ws.max_row == 5  # 1 header + 4 sample rows
        finally:
            wb.close()
    else:
        csv_rows = list(csv.reader(io.StringIO(r_dl.content.decode("utf-8-sig"))))
        assert len(csv_rows) == 5  # 1 header + 4 sample rows

    # 2. Round-trip directly into POST /qa/testcase-sets/upload
    media_type = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if fmt == "xlsx"
        else "text/csv"
    )
    r_up = client.post(
        "/qa/testcase-sets/upload",
        data={
            "project_id": proj,
            "branch": "main",
            "author_member": f"qa_{lang}",
            "title": f"Sample Suite {fmt.upper()} {lang.upper()}",
        },
        files={"file": (expected_filename, r_dl.content, media_type)},
        headers=qc_headers,
    )
    assert r_up.status_code == 201, r_up.text
    up_body = r_up.json()
    assert up_body.get("warnings") == [], f"Expected 0 warnings for {fmt}/{lang}, got {up_body.get('warnings')}"
    assert up_body["set"]["testcase_count"] == 4

    # All 9 canonical fields detected cleanly
    detected_values = set((up_body.get("detected_headers") or {}).values())
    assert {
        "case_id",
        "module",
        "title",
        "preconditions",
        "steps",
        "expected_result",
        "priority",
        "severity",
        "category",
    }.issubset(detected_values), f"Missing canonical headers for {fmt}/{lang}: {up_body.get('detected_headers')}"

    # Fetch stored test cases and verify all 4 canonical rows (Happy Path, Boundary B1, Security B5, Concurrency B7)
    set_id = up_body["set"]["id"]
    r_detail = client.get(
        f"/qa/testcase-sets/{set_id}",
        params={"project_id": proj},
        headers=qc_headers,
    )
    assert r_detail.status_code == 200, r_detail.text
    items = r_detail.json()["set"]["testcases"]
    assert len(items) == 4

    by_id = {tc["case_id"]: tc for tc in items}
    assert set(by_id.keys()) == {"TC-001", "TC-002", "TC-003", "TC-004"}

    # Row 1: Happy Path
    assert by_id["TC-001"]["category"] == "happy_path"
    assert by_id["TC-001"]["priority"] == "P1"
    # Row 2: Boundary B1
    assert by_id["TC-002"]["category"] == "boundary"
    assert "B1" in by_id["TC-002"]["title"]
    # Row 3: Security B5
    assert by_id["TC-003"]["category"] == "security"
    assert by_id["TC-003"]["priority"] == "P0"
    assert "B5" in by_id["TC-003"]["title"]
    # Row 4: Concurrency B7
    assert by_id["TC-004"]["category"] == "concurrency"
    assert "B7" in by_id["TC-004"]["title"]


def test_qc_testcase_sample_auth_rbac_and_invalid_params(api_env) -> None:
    """GET /qa/testcase-sets/sample enforces 401 unauth, 403 client, 200 reader, and 400 on bad format/lang."""
    client, env = api_env

    # 401 Unauth
    assert client.get("/qa/testcase-sets/sample").status_code == 401

    # 403 Client
    assert (
        client.get("/qa/testcase-sets/sample", headers=env["client_headers"]).status_code
        == 403
    )

    # 200 Reader
    r_rd = client.get(
        "/qa/testcase-sets/sample",
        params={"format": "csv", "lang": "en"},
        headers=env["reader_headers"],
    )
    assert r_rd.status_code == 200, r_rd.text
    _assert_safe_download_headers(r_rd, expected_filename="qc_testcase_sample_en.csv")

    # 400 invalid format
    r_bad_fmt = client.get(
        "/qa/testcase-sets/sample",
        params={"format": "docx", "lang": "vi"},
        headers=env["qc_headers"],
    )
    assert r_bad_fmt.status_code == 400, r_bad_fmt.text
    assert "invalid_sample_format" in r_bad_fmt.text

    # 400 invalid lang
    r_bad_lang = client.get(
        "/qa/testcase-sets/sample",
        params={"format": "xlsx", "lang": "fr"},
        headers=env["qc_headers"],
    )
    assert r_bad_lang.status_code == 400, r_bad_lang.text
    assert "invalid_sample_lang" in r_bad_lang.text


# =====================================================================
# 3. Template Hub Starter Samples & Round-Trip Upload
# =====================================================================


EXPECTED_STARTER_KINDS = ("pm_docx", "ba_docx", "qc_xlsx", "ba_rtm_xlsx", "pm_md")


def test_template_hub_samples_catalog_auth_rbac_and_unknown_kind(api_env) -> None:
    """GET /templates/samples returns all 5 kinds; enforces 401 unauth, 403 client, and 400 invalid_sample_kind."""
    client, env = api_env

    # 401 Unauth
    assert client.get("/templates/samples").status_code == 401
    assert client.get("/templates/samples/pm_docx").status_code == 401

    # 403 Client
    assert client.get("/templates/samples", headers=env["client_headers"]).status_code == 403
    assert (
        client.get("/templates/samples/pm_docx", headers=env["client_headers"]).status_code
        == 403
    )

    # 200 List all 5 starter templates (reader and developer both allowed)
    for hdr in (env["reader_headers"], env["dev_headers"]):
        r_list = client.get("/templates/samples", headers=hdr)
        assert r_list.status_code == 200, r_list.text
        samples = r_list.json().get("samples", [])
        kinds = [s["kind"] for s in samples]
        assert kinds == list(EXPECTED_STARTER_KINDS)
        for s in samples:
            assert s["filename"]
            assert s["title"]
            assert s["format_type"] in ("docx", "xlsx", "markdown")
            assert s["download_path"] == f"/templates/samples/{s['kind']}"
            assert isinstance(s["variables"], list) and len(s["variables"]) >= 3

    # 400 invalid_sample_kind on unknown kind
    for bad_kind in ("unknown_kind", "xlsm_macro", "pm_pdf"):
        r_bad = client.get(
            f"/templates/samples/{bad_kind}",
            headers=env["dev_headers"],
        )
        assert r_bad.status_code == 400, f"Expected 400 for kind={bad_kind}, got {r_bad.status_code}: {r_bad.text}"
        assert "invalid_sample_kind" in r_bad.text


@pytest.mark.parametrize(
    ("kind", "expected_fmt", "expected_vars"),
    [
        ("pm_docx", "docx", {"project_name", "report_date", "owner", "overall_status"}),
        ("ba_docx", "docx", {"feature_name", "version", "author"}),
        ("qc_xlsx", "xlsx", {"title", "project_name", "version", "author"}),
        ("ba_rtm_xlsx", "xlsx", {"title", "project_name", "version", "owner"}),
        ("pm_md", "markdown", {"project_name", "date", "author"}),
    ],
)
def test_template_hub_starter_sample_download_and_upload_round_trip(
    api_env, kind: str, expected_fmt: str, expected_vars: set[str]
) -> None:
    """Download each of the 5 starter templates -> upload directly to POST /templates/upload -> verify schema_json."""
    client, env = api_env
    headers = env["dev_headers"]
    proj = f"proj_starter_{kind}"

    # Look up catalog entry metadata
    catalog = {
        s["kind"]: s
        for s in client.get("/templates/samples", headers=headers).json()["samples"]
    }
    meta = catalog[kind]

    # 1. Download starter sample
    r_dl = client.get(
        f"/templates/samples/{kind}",
        params={"project_id": proj},
        headers=headers,
    )
    assert r_dl.status_code == 200, r_dl.text
    _assert_safe_download_headers(r_dl, expected_filename=meta["filename"])
    assert len(r_dl.content) > 100

    # 2. Round-trip directly into POST /templates/upload
    r_up = client.post(
        "/templates/upload",
        headers=headers,
        data={
            "project_id": proj,
            "title": f"Uploaded {meta['title']}",
            "template_key": f"starter_{kind}",
            "target_persona": meta["target_persona"],
            "category": meta["category"],
            "doc_role": meta["doc_role"],
        },
        files={"file": (meta["filename"], r_dl.content, meta["media_type"])},
    )
    assert r_up.status_code == 201, r_up.text
    body = r_up.json()
    tpl = body["template"]
    schema = body["schema_json"]

    assert tpl["format_type"] == expected_fmt
    assert expected_vars.issubset(set(schema.get("variables") or [])), (
        f"Expected vars {expected_vars} in {schema.get('variables')} for {kind}"
    )
    assert expected_vars.issubset(set(tpl.get("variables") or []))
    assert body.get("sample_preview_md")

    # Format-specific schema assertions
    if kind == "pm_docx":
        heading_texts = [h["text"] for h in schema["headings"]]
        assert "1. Executive Summary" in heading_texts
        assert "2. Milestones & Deliverables" in heading_texts
        assert "3. Risks & Blockers" in heading_texts
        assert "4. Next Sprint Plan" in heading_texts
        assert len(schema["tables"]) == 2
        assert schema["tables"][0]["headers"] == [
            "ID",
            "Title",
            "Owner",
            "Target Date",
            "Status",
            "Notes",
        ]
        # Verify valid DOCX binary
        parsed_doc = docx.Document(io.BytesIO(r_dl.content))
        assert len(parsed_doc.tables) == 2

    elif kind == "ba_docx":
        heading_texts = [h["text"] for h in schema["headings"]]
        assert "1. Overview" in heading_texts
        assert "2. Business Rules" in heading_texts
        assert "3. Functional Requirements" in heading_texts
        assert "4. Acceptance Criteria (Gherkin)" in heading_texts
        assert len(schema["tables"]) == 1
        assert schema["tables"][0]["headers"] == [
            "Req ID",
            "Module",
            "Requirement",
            "Priority",
            "Owner",
            "Status",
        ]

    elif kind == "qc_xlsx":
        assert len(schema["sheets"]) == 1
        s0 = schema["sheets"][0]
        assert s0["name"] == "QC_Test_Cases"
        assert s0["header_row_index"] == 3
        assert s0["data_start_row"] == 4
        assert s0["freeze_panes"] == "A4"
        assert s0["has_formulas"] is True
        assert "A1:I1" in s0["merged_ranges"]
        assert len(s0["columns"]) == 9

    elif kind == "ba_rtm_xlsx":
        assert len(schema["sheets"]) == 1
        s0 = schema["sheets"][0]
        assert s0["name"] == "Traceability_Matrix"
        assert s0["header_row_index"] == 3
        assert s0["data_start_row"] == 4
        assert s0["freeze_panes"] == "A4"
        assert s0["has_formulas"] is True
        assert "A1:G1" in s0["merged_ranges"]
        assert len(s0["columns"]) == 7

    elif kind == "pm_md":
        heading_texts = [h["text"] for h in schema["headings"]]
        assert any("Executive Summary" in h for h in heading_texts)
        assert any("Scope & Deliverables" in h for h in heading_texts)
        assert any("Acceptance Criteria" in h for h in heading_texts)
        assert len(schema["tables"]) == 1
        assert schema["tables"][0]["headers"] == [
            "Req ID",
            "Deliverable",
            "Owner",
            "Target Date",
            "Status",
        ]


# =====================================================================
# 4. Frontend UI Wiring, Syntax (node --check) & Security Hygiene
# =====================================================================


FRONTEND_SAMPLE_MODULES = (
    "translator_studio.js",
    "qc_compare.js",
    "qc_workbench.js",
    "template_hub.js",
)


def test_frontend_sample_buttons_endpoints_and_hygiene() -> None:
    """Verify UI wiring for all 4 JS modules plus 0 inline on*= handlers and 0 external CDN URLs."""
    sources: Dict[str, str] = {}
    for fname in FRONTEND_SAMPLE_MODULES:
        fpath = STATIC_MODULES_ROOT / fname
        assert fpath.is_file(), f"Missing frontend module: {fpath}"
        src = fpath.read_text(encoding="utf-8")
        sources[fname] = src

        # Security hygiene: zero inline event handlers & zero external CDN URLs
        inline_hits = _INLINE_EVENT_ATTR_RE.findall(src)
        assert not inline_hits, f"Inline on*= handler(s) found in {fname}: {inline_hits}"
        cdn_hits = _CDN_RE.findall(src)
        assert not cdn_hits, f"External CDN URL(s) found in {fname}: {cdn_hits}"

    # 1. translator_studio.js wiring
    ts_src = sources["translator_studio.js"]
    assert "/translate/glossary/sample?" in ts_src
    assert "trsGlSampleXlsxBtn" in ts_src
    assert "trsGlSampleCsvBtn" in ts_src
    assert "trsGlImportBidirectional" in ts_src
    assert 'accept=".xlsx,.csv,.json"' in ts_src
    assert "multilingual_ja_vi_en" in ts_src
    assert "trsGlQuickMultiCheck" in ts_src

    # 2. qc_compare.js wiring
    qcc_src = sources["qc_compare.js"]
    assert "/qa/testcase-sets/sample?" in qcc_src
    assert "qccSampleLangSel" in qcc_src
    assert "qccSampleXlsxBtn" in qcc_src
    assert "qccSampleCsvBtn" in qcc_src

    # 3. qc_workbench.js wiring
    qcw_src = sources["qc_workbench.js"]
    assert "/qa/testcase-sets/sample?" in qcw_src
    assert "qcEtlDownloadXlsxBtn" in qcw_src
    assert "qcEtlDownloadCsvBtn" in qcw_src

    # 4. template_hub.js wiring
    th_src = sources["template_hub.js"]
    assert "/templates/samples" in th_src
    assert "/templates/samples/${encodeURIComponent(normKind)}" in th_src
    assert 'data-tph-action="download-sample"' in th_src
    assert "data-sample-kind" in th_src
    for kind in EXPECTED_STARTER_KINDS:
        assert f"'{kind}'" in th_src, f"Starter kind '{kind}' missing in template_hub.js"


@pytest.mark.parametrize("fname", FRONTEND_SAMPLE_MODULES)
def test_frontend_sample_modules_pass_node_check(fname: str) -> None:
    """All 4 modified frontend ES modules must pass `node --check` syntax validation."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not installed in PATH")
    fpath = STATIC_MODULES_ROOT / fname
    proc = subprocess.run(
        [node_bin, "--check", str(fpath)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"node --check failed for {fname}:\n{proc.stderr}"


# =====================================================================
# 5. Strict Glossary Enforcement Regression Tests (All 6 Fixes)
# =====================================================================


def test_glossary_non_destructive_domain_role_matching_and_tie_breaking(api_env) -> None:
    """Fix #1: qa_testcase/business_pm terms still match under technical_spec, while exact domain_role wins ties."""
    client, env = api_env
    headers = env["dev_headers"]
    proj = "proj_glossary_domain_role_fix"

    # Seed non-overlapping domain-specific terms (qa_testcase & business_pm)
    translator.upsert_glossary_term(
        proj,
        source_term="テスト仕様書",
        target_term="Đặc tả kiểm thử",
        source_lang="ja",
        target_lang="vi",
        domain_role="qa_testcase",
    )
    translator.upsert_glossary_term(
        proj,
        source_term="検収基準",
        target_term="Tiêu chí nghiệm thu",
        source_lang="ja",
        target_lang="vi",
        domain_role="business_pm",
    )

    # Seed competing definitions for the SAME source_term across two domain_roles
    translator.upsert_glossary_term(
        proj,
        source_term="レビュー",
        target_term="Đánh giá kỹ thuật",
        source_lang="ja",
        target_lang="vi",
        domain_role="technical_spec",
    )
    translator.upsert_glossary_term(
        proj,
        source_term="レビュー",
        target_term="Rà soát nghiệp vụ",
        source_lang="ja",
        target_lang="vi",
        domain_role="business_pm",
    )

    # Seed general vs unrelated-role tie-breaker: general should beat qa_testcase under technical_spec
    translator.upsert_glossary_term(
        proj,
        source_term="承認",
        target_term="Phê duyệt chung",
        source_lang="ja",
        target_lang="vi",
        domain_role="general",
    )
    translator.upsert_glossary_term(
        proj,
        source_term="承認",
        target_term="Xác nhận QA",
        source_lang="ja",
        target_lang="vi",
        domain_role="qa_testcase",
    )

    sample_text = "テスト仕様書と検収基準のレビューおよび承認を実施する。"

    # 1. Direct matcher check under domain_role="technical_spec"
    _dnt, trans_tech = translator.match_glossary_terms(
        proj,
        sample_text,
        source_lang="ja",
        target_lang="vi",
        domain_role="technical_spec",
    )
    tech_map = {t["source_term"]: t["target_term"] for t in trans_tech}
    assert tech_map["テスト仕様書"] == "Đặc tả kiểm thử"
    assert tech_map["検収基準"] == "Tiêu chí nghiệm thu"
    assert tech_map["レビュー"] == "Đánh giá kỹ thuật"
    assert tech_map["承認"] == "Phê duyệt chung"

    # 2. End-to-end POST /translate under tone_preset="technical_spec" & domain_role="technical_spec"
    r_tech = client.post(
        "/translate",
        json={
            "project_id": proj,
            "text": sample_text,
            "source_lang": "ja",
            "target_lang": "vi",
            "tone_preset": "technical_spec",
            "domain_role": "technical_spec",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_tech.status_code == 200, r_tech.text
    tech_out = r_tech.json()["translated_text"]
    assert "Đặc tả kiểm thử" in tech_out
    assert "Tiêu chí nghiệm thu" in tech_out
    assert "Đánh giá kỹ thuật" in tech_out
    assert "Rà soát nghiệp vụ" not in tech_out
    assert "Phê duyệt chung" in tech_out

    # 3. Switching to business_pm flips the tie-breaker while still preserving qa_testcase term
    r_pm = client.post(
        "/translate",
        json={
            "project_id": proj,
            "text": sample_text,
            "source_lang": "ja",
            "target_lang": "vi",
            "tone_preset": "business_pm",
            "domain_role": "business_pm",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_pm.status_code == 200, r_pm.text
    pm_out = r_pm.json()["translated_text"]
    assert "Đặc tả kiểm thử" in pm_out
    assert "Tiêu chí nghiệm thu" in pm_out
    assert "Rà soát nghiệp vụ" in pm_out
    assert "Đánh giá kỹ thuật" not in pm_out


def test_glossary_kanji_only_ja_auto_refines_from_zh_and_matches_ja_vi(
    api_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix #2: Kanji-only JA under source_lang='auto' refines detected_source_lang zh->ja and matches JA->VI."""
    client, env = api_env
    headers = env["dev_headers"]
    proj = "proj_glossary_kanji_auto_ja"

    kanji_only = "基本設計書 検収"
    # Precondition: script-only detector without Kana classifies pure Kanji as 'zh'
    assert translator.detect_source_language(kanji_only) == "zh"

    translator.upsert_glossary_term(
        proj,
        source_term="基本設計書",
        target_term="Tài liệu thiết kế cơ bản",
        source_lang="ja",
        target_lang="vi",
    )
    translator.upsert_glossary_term(
        proj,
        source_term="検収",
        target_term="Nghiệm thu",
        source_lang="ja",
        target_lang="vi",
    )
    translator.upsert_glossary_term(
        proj,
        source_term="結合テスト",
        target_term="Kiểm thử tích hợp",
        source_lang="ja",
        target_lang="vi",
    )

    # 1. Offline POST /translate with Kanji-only JA under source_lang="auto"
    r_off = client.post(
        "/translate",
        json={
            "project_id": proj,
            "text": kanji_only,
            "source_lang": "auto",
            "target_lang": "vi",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_off.status_code == 200, r_off.text
    off_body = r_off.json()
    assert off_body["detected_source_lang"] == "ja"
    assert "Tài liệu thiết kế cơ bản" in off_body["translated_text"]
    assert "Nghiệm thu" in off_body["translated_text"]
    assert off_body["glossary_terms_matched"] >= 2
    assert off_body["glossary_terms_applied"] >= 2
    assert off_body["glossary_terms_missed"] == []

    # Also verify Kanji+Katakana term (結合テスト) works cleanly under source_lang="auto"
    r_katakana = client.post(
        "/translate",
        json={
            "project_id": proj,
            "text": "基本設計書 結合テスト",
            "source_lang": "auto",
            "target_lang": "vi",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_katakana.status_code == 200, r_katakana.text
    assert r_katakana.json()["detected_source_lang"] == "ja"
    assert "Tài liệu thiết kế cơ bản" in r_katakana.json()["translated_text"]
    assert "Kiểm thử tích hợp" in r_katakana.json()["translated_text"]

    # 2. Spy LLM path: verifies refined source_lang="ja" reaches the translation prompt for pure Kanji
    captured: List[Tuple[str, str]] = []
    _patch_translate_spy_llm(
        monkeypatch,
        lambda s: s.replace("基本設計書", "Tài liệu thiết kế cơ bản").replace(
            "検収", "Nghiệm thu"
        ),
        captured,
    )
    r_llm = client.post(
        "/translate",
        json={
            "project_id": proj,
            "text": kanji_only,
            "source_lang": "auto",
            "target_lang": "vi",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_llm.status_code == 200, r_llm.text
    llm_body = r_llm.json()
    assert llm_body["detected_source_lang"] == "ja"
    assert "Tài liệu thiết kế cơ bản" in llm_body["translated_text"]
    assert "Nghiệm thu" in llm_body["translated_text"]
    assert len(captured) == 1
    sys_p, usr_p = captured[0]
    assert "Japanese" in sys_p or "(ja)" in sys_p
    assert "基本設計書" in usr_p and "Tài liệu thiết kế cơ bản" in usr_p

    # 3. Batch segment translation path also auto-refines pure Kanji JA ("zh" -> "ja")
    assert translator.detect_source_language("基本設計書\n検収") == "zh"
    batch_res = translator._translate_segments_batch(
        proj,
        ["基本設計書", "検収"],
        source_lang="auto",
        target_lang="vi",
        tone_preset="technical_spec",
        use_glossary=True,
        domain_role="general",
        llm_caller=None,
        provider_used="",
        model_used="",
    )
    assert batch_res["detected_source_lang"] == "ja"
    assert batch_res["translated"] == ["Tài liệu thiết kế cơ bản", "Nghiệm thu"]

    # 4. Guard: if a project explicitly defines a matching ZH term, do NOT mis-refine to 'ja'
    proj_zh = "proj_glossary_real_zh"
    translator.upsert_glossary_term(
        proj_zh,
        source_term="基本設計書",
        target_term="Tài liệu thiết kế (ZH)",
        source_lang="zh",
        target_lang="vi",
    )
    zh_res = translator.translate_text(
        proj_zh,
        "基本設計書",
        source_lang="auto",
        target_lang="vi",
        use_glossary=True,
        llm_caller=None,
    )
    assert zh_res["detected_source_lang"] == "zh"
    assert "Tài liệu thiết kế (ZH)" in zh_res["translated_text"]


def test_glossary_mixed_language_spec_and_unicode_nfkc_nfc_matching(api_env) -> None:
    """Fix #3: Halfwidth Katakana, NFD Vietnamese diacritics, and embedded EN terms inside JA text all match cleanly."""
    _client, _env = api_env
    proj = "proj_glossary_unicode_mixed"

    # Fullwidth Katakana stored in glossary (NFKC equivalent of ﾆﾝｼｮｳﾄｰｸﾝ and ﾄｰｸﾝ)
    translator.upsert_glossary_term(
        proj,
        source_term="ニンショウトークン",
        target_term="Token xác thực",
        source_lang="ja",
        target_lang="vi",
    )
    translator.upsert_glossary_term(
        proj,
        source_term="トークン",
        target_term="Mã định danh",
        source_lang="ja",
        target_lang="vi",
    )
    # NFC Vietnamese stored in glossary for VI->JA
    translator.upsert_glossary_term(
        proj,
        source_term=unicodedata.normalize("NFC", "Nghiệm thu"),
        target_term="検収",
        source_lang="vi",
        target_lang="ja",
    )
    translator.upsert_glossary_term(
        proj,
        source_term=unicodedata.normalize("NFC", "Thiết kế cơ bản"),
        target_term="基本設計",
        source_lang="vi",
        target_lang="ja",
    )
    # JA->VI + EN->VI for mixed-language JA/EN technical spec
    translator.upsert_glossary_term(
        proj,
        source_term="検収",
        target_term="Nghiệm thu",
        source_lang="ja",
        target_lang="vi",
    )
    translator.upsert_glossary_term(
        proj,
        source_term="Rate Limiter",
        target_term="Bộ giới hạn tốc độ",
        source_lang="en",
        target_lang="vi",
    )

    # 1. Halfwidth Katakana (ﾆﾝｼｮｳﾄｰｸﾝ and ﾄｰｸﾝ) must match fullwidth glossary entries via NFKC
    halfwidth_ja = "ﾆﾝｼｮｳﾄｰｸﾝを発行し、ﾄｰｸﾝを検証する。"
    _dnt_hw, trans_hw = translator.match_glossary_terms(
        proj, halfwidth_ja, source_lang="ja", target_lang="vi"
    )
    hw_sources = [t["source_term"] for t in trans_hw]
    assert "ニンショウトークン" in hw_sources
    assert "トークン" in hw_sources

    res_hw = translator.translate_text(
        proj,
        halfwidth_ja,
        source_lang="ja",
        target_lang="vi",
        use_glossary=True,
        llm_caller=None,
    )
    assert "Token xác thực" in res_hw["translated_text"]
    assert "Mã định danh" in res_hw["translated_text"]
    assert "ﾆﾝｼｮｳﾄｰｸﾝ" not in res_hw["translated_text"]
    assert "ﾄｰｸﾝ" not in res_hw["translated_text"]

    # 2. Decomposed Vietnamese NFD accents must match NFC glossary entries
    nfd_vi = unicodedata.normalize("NFD", "Hoàn thành Nghiệm thu và Thiết kế cơ bản.")
    assert nfd_vi != unicodedata.normalize("NFC", nfd_vi)
    _dnt_nfd, trans_nfd = translator.match_glossary_terms(
        proj, nfd_vi, source_lang="vi", target_lang="ja"
    )
    nfd_sources = {t["source_term"] for t in trans_nfd}
    assert "Nghiệm thu" in nfd_sources
    assert "Thiết kế cơ bản" in nfd_sources

    res_nfd = translator.translate_text(
        proj,
        nfd_vi,
        source_lang="vi",
        target_lang="ja",
        use_glossary=True,
        llm_caller=None,
    )
    assert "検収" in res_nfd["translated_text"]
    assert "基本設計" in res_nfd["translated_text"]

    # 3. Embedded English term inside Japanese spec matches en->vi alongside ja->vi
    mixed_ja_en = "本システムの検収では Rate Limiter の動作確認を行う。"
    _dnt_mix, trans_mix = translator.match_glossary_terms(
        proj, mixed_ja_en, source_lang="ja", target_lang="vi"
    )
    mix_map = {t["source_term"]: t["target_term"] for t in trans_mix}
    assert mix_map["検収"] == "Nghiệm thu"
    assert mix_map["Rate Limiter"] == "Bộ giới hạn tốc độ"

    res_mix = translator.translate_text(
        proj,
        mixed_ja_en,
        source_lang="auto",
        target_lang="vi",
        use_glossary=True,
        llm_caller=None,
    )
    assert res_mix["detected_source_lang"] == "ja"
    assert "Nghiệm thu" in res_mix["translated_text"]
    assert "Bộ giới hạn tốc độ" in res_mix["translated_text"]
    assert res_mix["glossary_terms_matched"] >= 2
    assert res_mix["glossary_terms_applied"] >= 2


def test_glossary_one_shot_surgical_repair_and_honest_telemetry_all_paths(
    api_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix #4: 1-shot surgical repair fixes ignored glossary terms across translate_text, translate_text_stream SSE, and _translate_segments_batch."""
    client, env = api_env
    headers = env["dev_headers"]
    proj = "proj_glossary_surgical_repair"

    translator.upsert_glossary_term(
        proj,
        source_term="検収",
        target_term="Nghiệm thu bàn giao",
        source_lang="ja",
        target_lang="vi",
    )
    translator.upsert_glossary_term(
        proj,
        source_term="基本設計書",
        target_term="Tài liệu thiết kế cơ bản",
        source_lang="ja",
        target_lang="vi",
    )
    translator.upsert_glossary_term(
        proj,
        source_term="Project-Brain",
        target_term="Project-Brain",
        source_lang="auto",
        target_lang="auto",
        do_not_translate=True,
        case_sensitive=True,
    )

    source_sentence = "Project-Brain の基本設計書と検収を完了しました。"

    def _make_two_pass_llm(call_log: List[Tuple[str, str]]):
        def _sync_llm(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
            call_log.append((system_prompt, user_prompt))
            if "<pb_draft_" in user_prompt:
                # Pass 2: Surgical glossary repair prompt must name the violated term
                assert "検収" in user_prompt
                assert "Nghiệm thu bàn giao" in user_prompt
                return {
                    "text": "Đã hoàn thành Tài liệu thiết kế cơ bản và Nghiệm thu bàn giao cho [[PB_DNT_0]].",
                    "finish_reason": "stop",
                    "provider_used": "mock_repair_llm",
                    "model_used": "mock-v1",
                }
            # Pass 1: LLM ignores glossary for 検収 and outputs generic internet translation
            return {
                "text": "Đã hoàn thành Tài liệu thiết kế cơ bản và kiểm tra nhận hàng cho [[PB_DNT_0]].",
                "finish_reason": "stop",
                "provider_used": "mock_repair_llm",
                "model_used": "mock-v1",
            }

        async def _async_llm(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
            return _sync_llm(user_prompt, system_prompt=system_prompt)

        return _sync_llm, _async_llm

    # --- Path A: translate_text (direct) ---
    calls_text: List[Tuple[str, str]] = []
    sync_llm_a, _ = _make_two_pass_llm(calls_text)
    res_text = translator.translate_text(
        proj,
        source_sentence,
        source_lang="ja",
        target_lang="vi",
        use_glossary=True,
        llm_caller=sync_llm_a,
        provider_used="mock_repair_llm",
        model_used="mock-v1",
    )
    assert len(calls_text) == 2
    assert "Nghiệm thu bàn giao" in res_text["translated_text"]
    assert "Tài liệu thiết kế cơ bản" in res_text["translated_text"]
    assert "Project-Brain" in res_text["translated_text"]
    assert res_text["glossary_terms_repaired"] == 1
    assert res_text["glossary_terms_applied"] == res_text["glossary_terms_matched"]
    assert res_text["glossary_terms_matched"] == 3  # 1 DNT + 1 applied + 1 repaired
    assert res_text["glossary_terms_missed"] == []
    assert "glossary_terms_partially_missed" not in res_text["warnings"]
    details_by_src = {d["source_term"]: d for d in res_text["glossary_applied_details"]}
    assert details_by_src["検収"]["status"] == "repaired"
    assert details_by_src["検収"]["target_term"] == "Nghiệm thu bàn giao"
    assert details_by_src["基本設計書"]["status"] == "applied"
    assert details_by_src["Project-Brain"]["status"] == "dnt"

    # --- Path B1: translate_text_stream (direct async generator) ---
    calls_stream_direct: List[Tuple[str, str]] = []
    _, async_llm_b1 = _make_two_pass_llm(calls_stream_direct)

    async def _collect_stream() -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        async for evt in translator.translate_text_stream(
            proj,
            source_sentence,
            source_lang="ja",
            target_lang="vi",
            use_glossary=True,
            llm_caller=async_llm_b1,
            provider_used="mock_repair_llm",
            model_used="mock-v1",
        ):
            out.append(evt)
        return out

    stream_events = asyncio.run(_collect_stream())
    assert len(calls_stream_direct) == 2
    done_direct = [e for e in stream_events if e.get("event") == "done"][-1]
    assert "Nghiệm thu bàn giao" in done_direct["translated_text"]
    assert "Project-Brain" in done_direct["translated_text"]
    assert done_direct["glossary_terms_repaired"] == 1
    assert done_direct["glossary_terms_applied"] == done_direct["glossary_terms_matched"]
    assert done_direct["glossary_terms_missed"] == []
    assert any(
        d["source_term"] == "検収" and d["status"] == "repaired"
        for d in done_direct["glossary_applied_details"]
    )

    # --- Path B2: POST /translate/stream HTTP SSE `done` payload ---
    calls_sse: List[Tuple[str, str]] = []
    sync_llm_b2, async_llm_b2 = _make_two_pass_llm(calls_sse)

    async def _resolver_b2(*, username: Optional[str] = None, project_id: Optional[str] = None):
        return sync_llm_b2, async_llm_b2, "mock_repair_llm", "mock-v1"

    monkeypatch.setattr(translate_routes, "_resolve_translation_llm_caller", _resolver_b2)
    r_sse = client.post(
        "/translate/stream",
        json={
            "project_id": proj,
            "text": source_sentence,
            "source_lang": "ja",
            "target_lang": "vi",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_sse.status_code == 200, r_sse.text
    parsed_sse = _parse_sse_events(r_sse.text)
    done_payloads = [payload for evt_name, payload in parsed_sse if evt_name == "done"]
    assert len(done_payloads) == 1
    done_sse = done_payloads[0]
    assert "Nghiệm thu bàn giao" in done_sse["translated_text"]
    assert done_sse["glossary_terms_repaired"] >= 1
    assert done_sse["glossary_terms_applied"] == done_sse["glossary_terms_matched"]
    assert done_sse["glossary_terms_missed"] == []
    assert any(
        d["source_term"] == "検収" and d["status"] == "repaired"
        for d in done_sse["glossary_applied_details"]
    )

    # --- Path C: _translate_segments_batch (multi-segment batch with surgical repair) ---
    calls_batch: List[Tuple[str, str]] = []

    def _batch_llm(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
        calls_batch.append((system_prompt, user_prompt))
        if "<pb_draft_" in user_prompt:
            assert "検収" in user_prompt
            assert "Nghiệm thu bàn giao" in user_prompt
            return {
                "text": "Đã hoàn tất Nghiệm thu bàn giao.",
                "finish_reason": "stop",
                "provider_used": "mock_batch_llm",
                "model_used": "mock-v1",
            }
        # Pass 1 framed batch: segment 0 obeys glossary, segment 1 uses generic synonym
        return {
            "text": (
                "<<<PB_SEG_0>>>\n"
                "Tạo Tài liệu thiết kế cơ bản cho [[PB_DNT_0]].\n"
                "<<<PB_END_0>>>\n"
                "<<<PB_SEG_1>>>\n"
                "Đã hoàn tất kiểm tra nhận hàng.\n"
                "<<<PB_END_1>>>"
            ),
            "finish_reason": "stop",
            "provider_used": "mock_batch_llm",
            "model_used": "mock-v1",
        }

    batch_res = translator._translate_segments_batch(
        proj,
        ["Project-Brain の基本設計書を作成する。", "検収を完了しました。"],
        source_lang="ja",
        target_lang="vi",
        tone_preset="technical_spec",
        use_glossary=True,
        domain_role="general",
        llm_caller=_batch_llm,
        provider_used="mock_batch_llm",
        model_used="mock-v1",
    )
    assert len(calls_batch) == 2
    assert "Tài liệu thiết kế cơ bản" in batch_res["translated"][0]
    assert "Project-Brain" in batch_res["translated"][0]
    assert "Nghiệm thu bàn giao" in batch_res["translated"][1]
    assert batch_res["glossary_terms_repaired"] == 1
    assert batch_res["glossary_terms_applied"] == batch_res["glossary_terms_matched"]
    assert batch_res["glossary_terms_missed"] == []
    assert "glossary_terms_partially_missed" not in batch_res["warnings"]
    batch_details = {d["source_term"]: d for d in batch_res["glossary_applied_details"]}
    assert batch_details["検収"]["status"] == "repaired"
    assert batch_details["基本設計書"]["status"] == "applied"
    assert batch_details["Project-Brain"]["status"] == "dnt"


def test_glossary_honest_missed_term_reporting_when_llm_ignores_repair(
    api_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix #5: Stubborn LLM ignoring glossary even on repair yields honest missed telemetry and warning."""
    client, env = api_env
    headers = env["dev_headers"]
    proj = "proj_glossary_honest_missed"

    translator.upsert_glossary_term(
        proj,
        source_term="検収",
        target_term="Nghiệm thu bàn giao",
        source_lang="ja",
        target_lang="vi",
    )
    translator.upsert_glossary_term(
        proj,
        source_term="基本設計書",
        target_term="Tài liệu thiết kế cơ bản",
        source_lang="ja",
        target_lang="vi",
    )

    source_sentence = "基本設計書と検収を完了しました。"
    calls: List[Tuple[str, str]] = []

    def _stubborn_sync(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
        calls.append((system_prompt, user_prompt))
        # Always ignores 検収 -> Nghiệm thu bàn giao on both pass 1 and pass 2
        return {
            "text": "Đã hoàn thành Tài liệu thiết kế cơ bản và kiểm tra nhận hàng.",
            "finish_reason": "stop",
            "provider_used": "stubborn_llm",
            "model_used": "stubborn-v1",
        }

    async def _stubborn_async(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
        return _stubborn_sync(user_prompt, system_prompt=system_prompt)

    # 1. translate_text
    res = translator.translate_text(
        proj,
        source_sentence,
        source_lang="ja",
        target_lang="vi",
        use_glossary=True,
        llm_caller=_stubborn_sync,
        provider_used="stubborn_llm",
        model_used="stubborn-v1",
    )
    # Must attempt at most 1 surgical repair (2 total calls), never loop
    assert len(calls) == 2
    assert res["glossary_terms_matched"] == 2
    assert res["glossary_terms_applied"] == 1
    assert res["glossary_terms_repaired"] == 0
    assert res["glossary_terms_missed"] == [
        {"source_term": "検収", "target_term": "Nghiệm thu bàn giao"}
    ]
    assert "glossary_terms_partially_missed" in res["warnings"]
    det = {d["source_term"]: d for d in res["glossary_applied_details"]}
    assert det["検収"]["status"] == "missed"
    assert det["基本設計書"]["status"] == "applied"

    # 2. POST /translate/stream SSE `done` payload reports identical honest warning & missed term
    async def _stubborn_resolver(*, username: Optional[str] = None, project_id: Optional[str] = None):
        return _stubborn_sync, _stubborn_async, "stubborn_llm", "stubborn-v1"

    monkeypatch.setattr(translate_routes, "_resolve_translation_llm_caller", _stubborn_resolver)
    r_sse = client.post(
        "/translate/stream",
        json={
            "project_id": proj,
            "text": source_sentence,
            "source_lang": "ja",
            "target_lang": "vi",
            "use_glossary": True,
        },
        headers=headers,
    )
    assert r_sse.status_code == 200, r_sse.text
    done_sse = [p for name, p in _parse_sse_events(r_sse.text) if name == "done"][-1]
    assert done_sse["glossary_terms_missed"] == [
        {"source_term": "検収", "target_term": "Nghiệm thu bàn giao"}
    ]
    assert "glossary_terms_partially_missed" in done_sse["warnings"]
    assert done_sse["glossary_terms_applied"] == 1
    assert done_sse["glossary_terms_matched"] == 2
    assert done_sse["glossary_terms_repaired"] == 0


def test_glossary_residual_untranslated_source_term_deterministic_replacement(api_env) -> None:
    """Fix #6: Untranslated source_term left verbatim by LLM is deterministically replaced with target_term."""
    _client, _env = api_env
    proj = "proj_glossary_residual_fix"

    translator.upsert_glossary_term(
        proj,
        source_term="検収",
        target_term="Nghiệm thu bàn giao",
        source_lang="ja",
        target_lang="vi",
    )
    translator.upsert_glossary_term(
        proj,
        source_term="結合テスト",
        target_term="Kiểm thử tích hợp",
        source_lang="ja",
        target_lang="vi",
    )
    translator.upsert_glossary_term(
        proj,
        source_term="認証トークン",
        target_term="Token xác thực",
        source_lang="ja",
        target_lang="vi",
    )
    translator.upsert_glossary_term(
        proj,
        source_term="Project-Brain",
        target_term="Project-Brain",
        source_lang="auto",
        target_lang="auto",
        do_not_translate=True,
        case_sensitive=True,
    )

    calls: List[Tuple[str, str]] = []

    def _leaky_llm(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
        calls.append((system_prompt, user_prompt))
        # Leaves Japanese '検収' verbatim and halfwidth-tail '認証ﾄｰｸﾝ' (NFKC == '認証トークン') untranslated
        return {
            "text": "Hoàn thành 検収, Kiểm thử tích hợp và xác minh 認証ﾄｰｸﾝ cho [[PB_DNT_0]].",
            "finish_reason": "stop",
            "provider_used": "leaky_llm",
            "model_used": "leaky-v1",
        }

    res = translator.translate_text(
        proj,
        "Project-Brain の検収、結合テスト、および認証トークンを確認する。",
        source_lang="ja",
        target_lang="vi",
        use_glossary=True,
        llm_caller=_leaky_llm,
        provider_used="leaky_llm",
        model_used="leaky-v1",
    )

    # Deterministic residual fix resolves all untranslated terms without a 2nd LLM repair call
    assert len(calls) == 1
    assert "Nghiệm thu bàn giao" in res["translated_text"]
    assert "Token xác thực" in res["translated_text"]
    assert "Kiểm thử tích hợp" in res["translated_text"]
    assert "Project-Brain" in res["translated_text"]
    assert "検収" not in res["translated_text"]
    assert "認証ﾄｰｸﾝ" not in res["translated_text"]
    assert res["glossary_terms_repaired"] == 2
    assert res["glossary_terms_applied"] == res["glossary_terms_matched"]
    assert res["glossary_terms_matched"] == 4  # 1 DNT + 1 applied + 2 deterministically repaired
    assert res["glossary_terms_missed"] == []
    assert "glossary_terms_partially_missed" not in res["warnings"]
    det = {d["source_term"]: d for d in res["glossary_applied_details"]}
    assert det["検収"]["status"] == "repaired"
    assert det["認証トークン"]["status"] == "repaired"
    assert det["結合テスト"]["status"] == "applied"
    assert det["Project-Brain"]["status"] == "dnt"
