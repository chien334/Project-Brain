"""Deep QA Squad 4 — Subsystems 10, 11, and 14 comprehensive test suite.

Covers BOTH happy paths AND adversarial / boundary / corner-case ("ngóc ngách")
scenarios across:
  - Subsystem 10: Translation Studio, JA/VI/EN glossary, Batch ZIP, DMS doc
    translation, CWE-1236, Office macros, Zip-Slip/symlinks, M9 ACL-before-read,
    restricted-role isolation, privacy stripping, and offline rate limiting.
  - Subsystem 11: Dynamic Template Hub, 5 corporate starter templates, AI
    `template_markdown` / `template_schema` spy verification (sync, stream,
    local_rag), all 6 Office macro variants, split-run XML header/footer/table
    substitution, XLSX formula shifting, CWE-1236, cross-tenant IDOR, builtin
    protection, wildcard membership bypass, missing blob handling, and
    concurrent `set-default` race safety.
  - Subsystem 14: Idempotent double-run migrations (001..021 + 13 template cols
    + 14 builtins), `drop_project_database()` blob isolation & path jail,
    `BLIND-OAUTH-HDR-01` headers & `/device` nonce CSP, `PB_READ_ONLY=true`
    mutation guards, Air-Gap UI hygiene across all 35 JS files + CSS + HTML,
    and optional read-only live probe against `http://127.0.0.1:8090`.

Strictly read-only with respect to application code — assertions are never
weakened to mask genuine application defects.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import openpyxl
import pytest
from docx import Document
from docx.oxml.ns import qn
from docx.shared import RGBColor
from pptx import Presentation
from pypdf import PdfWriter

from projectbrain.ai import runtime_settings
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.gateway.project_memberships import upsert_project_membership
from projectbrain.graphify_engine import (
    doc_governance,
    doc_scope_engine,
    doc_versioning,
    template_hub,
    translator,
)
from projectbrain.server.routes import translate as translate_routes
from tests.ges_helpers import login_session, make_ges_client, seed_account

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_ROOT = REPO_ROOT / "src" / "projectbrain" / "server" / "static"
MODULES_ROOT = STATIC_ROOT / "modules"

SENSITIVE_TEMPLATE_KEYS = (
    "file_storage_key",
    "file_path",
    "blob_path",
    "storage_path",
    "abs_path",
)

RETIRED_DEAD_TABS: Tuple[str, ...] = (
    "v3TestingTab",
    "memoriesTab",
    "searchTab",
    "mcpTab",
    "pluginsTab",
    "aiSettingsTab",
)

EXPECTED_TEMPLATE_HUB_COLS: Tuple[str, ...] = (
    "format_type",
    "category",
    "original_filename",
    "file_storage_key",
    "file_sha256",
    "file_size_bytes",
    "schema_json",
    "sample_preview_md",
    "is_default",
    "is_active",
    "version",
    "tags_json",
    "updated_by",
)


# ---------------------------------------------------------------------------
# Local Helpers & Artifact Builders
# ---------------------------------------------------------------------------


def _hdr(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _reset_translate_limiter() -> None:
    translate_routes.translate_rate_limiter.reset()


def _parse_sse_events(raw_text: str) -> List[Tuple[str, Dict[str, Any]]]:
    """Parse standard SSE (`event:` + `data:`) chunks into `(event_name, json_dict)`."""
    events: List[Tuple[str, Dict[str, Any]]] = []
    cur_event = "message"
    data_lines: List[str] = []
    for line in raw_text.splitlines():
        if line == "":
            if data_lines:
                joined = "\n".join(data_lines)
                try:
                    payload = json.loads(joined)
                except json.JSONDecodeError:
                    payload = {"raw": joined}
                events.append((cur_event, payload))
            cur_event = "message"
            data_lines = []
        elif line.startswith("event:"):
            cur_event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
    if data_lines:
        joined = "\n".join(data_lines)
        try:
            payload = json.loads(joined)
        except json.JSONDecodeError:
            payload = {"raw": joined}
        events.append((cur_event, payload))
    return events


def _make_docx_bytes(paragraphs: Sequence[str] = ("Hello Project-Brain",)) -> bytes:
    doc = Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_xlsx_with_formula_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Budget"
    ws["A1"] = "Item"
    ws["B1"] = "Amount"
    ws["A2"] = "Server"
    ws["B2"] = 100
    ws["A3"] = "Storage"
    ws["B3"] = 50
    ws["A4"] = "Total"
    ws["B4"] = "=SUM(B2:B3)"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_pptx_bytes(text: str = "Quarterly Architecture Review") -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = text
    slide.placeholders[1].text = "Key milestone verification"
    slide.notes_slide.notes_text_frame.text = "Speaker note for review"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _make_pdf_with_text_bytes(text: str = "Project-Brain Specification Document") -> bytes:
    """Build a valid minimal single-page PDF containing extractable ASCII text."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objs: List[bytes] = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        (
            b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n"
        ),
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        (
            f"5 0 obj << /Length {len(stream)} >> stream\n".encode("ascii")
            + stream
            + b"\nendstream endobj\n"
        ),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(out)


def _make_blank_pdf_bytes() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_encrypted_pdf_bytes() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.encrypt("qa-secret-pass")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_zip_bytes(entries: Sequence[Tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def _inject_zip_entry(base_ooxml: bytes, entry_name: str, entry_data: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base_ooxml), "r") as zin, zipfile.ZipFile(
        buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr(entry_name, entry_data)
    return buf.getvalue()


def _replace_zip_entry(
    base_ooxml: bytes,
    entry_name: str,
    transform: Callable[[bytes], bytes],
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base_ooxml), "r") as zin, zipfile.ZipFile(
        buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            raw = zin.read(item.filename)
            if item.filename == entry_name:
                raw = transform(raw)
            zout.writestr(item, raw)
    return buf.getvalue()


def _make_symlink_zip_bytes(link_name: str = "evil_link.md", target: str = "/etc/passwd") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo(link_name)
        info.create_system = 3  # Unix
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, target.encode("utf-8"))
    return buf.getvalue()


def _make_macro_variant_payloads() -> List[Tuple[str, str, bytes]]:
    """Return all Office macro variants (label, filename, bytes) for negative testing."""
    base_docx = _make_docx_bytes(["Clean body"])
    base_xlsx = _make_xlsx_with_formula_bytes()
    return [
        ("ext_docm", "macro.docm", base_docx),
        ("ext_xlsm", "macro.xlsm", base_xlsx),
        (
            "vba_bin",
            "hidden_vba.xlsx",
            _inject_zip_entry(base_xlsx, "xl/vbaProject.bin", b"\xd0\xcf\x11\xe0VBA"),
        ),
        (
            "excel4_macrosheet",
            "xl4_macro.xlsx",
            _inject_zip_entry(
                base_xlsx,
                "xl/macrosheets/sheet1.xml",
                b'<?xml version="1.0"?><macrosheet/>',
            ),
        ),
        (
            "content_types_macroenabled",
            "ct_macro.xlsx",
            _replace_zip_entry(
                base_xlsx,
                "[Content_Types].xml",
                lambda raw: raw.replace(
                    b"spreadsheetml.sheet.main+xml",
                    b"ms-excel.sheet.macroEnabled.main+xml",
                ),
            ),
        ),
        (
            "rels_vbaproject",
            "rels_macro.docx",
            _replace_zip_entry(
                base_docx,
                "word/_rels/document.xml.rels",
                lambda raw: raw.replace(
                    b"</Relationships>",
                    b'<Relationship Id="rId999" Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" Target="vbaProject.bin"/></Relationships>',
                ),
            ),
        ),
        (
            "embedded_xlsm",
            "embed_macro.docx",
            _inject_zip_entry(base_docx, "word/embeddings/embed.xlsm", base_xlsx),
        ),
    ]


def _patch_spy_translation_llm(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[str, str], str],
    *,
    recorded: Optional[List[Dict[str, str]]] = None,
) -> None:
    """Patch route-level LLM caller resolution to use a deterministic Spy LLM."""

    async def _fake_resolve(
        *,
        username: Optional[str] = None,
        project_id: Optional[str] = None,
    ):
        def _sync_caller(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
            if recorded is not None:
                recorded.append({"user": user_prompt, "system": system_prompt})
            return {
                "text": handler(user_prompt, system_prompt),
                "provider_used": "spy_llm",
                "model_used": "spy-1",
            }

        async def _async_caller(user_prompt: str, system_prompt: str = "") -> Dict[str, Any]:
            if recorded is not None:
                recorded.append({"user": user_prompt, "system": system_prompt})
            return {
                "text": handler(user_prompt, system_prompt),
                "provider_used": "spy_llm",
                "model_used": "spy-1",
            }

        return _sync_caller, _async_caller, "spy_llm", "spy-1"

    monkeypatch.setattr(translate_routes, "_resolve_translation_llm_caller", _fake_resolve)


def _setup_blob_dirs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Tuple[Path, Path]:
    tpl_dir = tmp_path / "tpl_blobs"
    tr_dir = tmp_path / "tr_blobs"
    tpl_dir.mkdir(parents=True, exist_ok=True)
    tr_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PB_TEMPLATES_DIR", str(tpl_dir))
    monkeypatch.setenv("PB_TRANSLATION_ARTIFACTS_DIR", str(tr_dir))
    return tpl_dir, tr_dir


def _extract_echo_translated(user_prompt: str, prefix: str = "[TR]") -> str:
    """Extract nonce-fenced source payload from translator prompt and echo it with prefix."""
    m = re.search(
        r"<pb_translate_source_[a-zA-Z0-9]+>\s*(.*?)\s*</pb_translate_source_[a-zA-Z0-9]+>",
        user_prompt,
        re.DOTALL,
    )
    body = m.group(1) if m else user_prompt
    # Preserve JSON batch array structure when invoked by _translate_segments_batch
    stripped = body.strip()
    if stripped.startswith("[") and stripped.endswith("]"):
        try:
            arr = json.loads(stripped)
            if isinstance(arr, list):
                return json.dumps([f"{prefix} {x}" for x in arr], ensure_ascii=False)
        except json.JSONDecodeError:
            pass
    return f"{prefix} {body}"


def _assert_no_sensitive_keys(obj: Any, forbidden: Sequence[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            assert k not in forbidden, f"Sensitive key leaked in JSON response: {k!r}"
            _assert_no_sensitive_keys(v, forbidden)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_sensitive_keys(item, forbidden)


def _seed_doc_sync(
    project_id: str,
    doc_key: str,
    markdown_content: str,
    *,
    source_id: str = "__default__",
    branch: str = "main",
    folder_path: str = "/02_BA_Specs",
    title: str = "Sample Doc",
    doc_role: str = "spec",
) -> Dict[str, Any]:
    return asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename=f"{doc_key}.md",
            markdown_content=markdown_content,
            project_id=project_id,
            branch=branch,
            source_id=source_id,
            doc_key=doc_key,
            doc_role=doc_role,
            title=title,
            folder_path=folder_path,
            created_by_username="admin",
            author="admin",
            actor_role="admin",
            actor_persona="admin",
            auth_method="internal",
        )
    )


def _make_split_run_docx_bytes() -> bytes:
    """Create a .docx with `{{project_name}}` split across 3 runs in body, table, header, footer."""
    doc = Document()

    def _add_split_placeholder(para: Any, label: str) -> None:
        r0 = para.add_run(f"{label}: {{{{pro")
        r0.bold = True
        r0.font.color.rgb = RGBColor(0x1F, 0x4E, 0x78)
        r1 = para.add_run("ject_")
        r1.bold = False
        r2 = para.add_run("name}} end")
        r2.italic = True

    p_body = doc.add_paragraph()
    _add_split_placeholder(p_body, "Body")

    tbl = doc.add_table(rows=1, cols=1)
    _add_split_placeholder(tbl.cell(0, 0).paragraphs[0], "Table")

    section = doc.sections[0]
    _add_split_placeholder(section.header.paragraphs[0], "Header")
    _add_split_placeholder(section.footer.paragraphs[0], "Footer")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_formula_shift_xlsx_bytes() -> bytes:
    """Create an .xlsx template with header, 1 sample row, LOG10, quoted sheet ref, and SUM total row."""
    wb = openpyxl.Workbook()
    ws_sum = wb.active
    ws_sum.title = "Summary Sheet"
    ws_sum["B5"] = 100

    ws = wb.create_sheet("Details")
    ws["A1"] = "ID"
    ws["B1"] = "Amount"
    ws["C1"] = "Notes"
    ws["A2"] = "TC-1"
    ws["B2"] = 10
    ws["C2"] = "{{owner}}"
    ws["A3"] = "TOTAL"
    ws["B3"] = "=SUM(B2:B2)"
    ws["C3"] = "=LOG10(B2)+'Summary Sheet'!B5"
    buf = io.BytesIO()
    wb.save(buf)
    # Set primary sheet to Details by placing it first
    wb2 = openpyxl.load_workbook(io.BytesIO(buf.getvalue()))
    wb2._sheets = [wb2["Details"], wb2["Summary Sheet"]]
    out = io.BytesIO()
    wb2.save(out)
    return out.getvalue()


# ===========================================================================
# SUBSYSTEM 10 — Translation Studio, Glossary JA/VI/EN, Batch ZIP & DMS Doc
# ===========================================================================


def test_translate_text_sync_stream_and_unspaced_ja_dnt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)
    _reset_translate_limiter()
    recorded: List[Dict[str, str]] = []
    _patch_spy_translation_llm(
        monkeypatch,
        lambda u, _s: _extract_echo_translated(u, "[VI]"),
        recorded=recorded,
    )

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj = "proj_tr_sync"

        # Seed unspaced JA+Latin DNT term
        r_g = client.post(
            "/translate/glossary",
            headers=_hdr(tok),
            json={
                "project_id": proj,
                "source_term": "Project-Brain",
                "target_term": "Project-Brain",
                "source_lang": "ja",
                "target_lang": "vi",
                "do_not_translate": True,
            },
        )
        assert r_g.status_code == 201, r_g.text

        # Sync POST /translate
        src_text = "Project-Brainの検収を確認してください。"
        r_sync = client.post(
            "/translate",
            headers=_hdr(tok),
            json={
                "project_id": proj,
                "text": src_text,
                "source_lang": "ja",
                "target_lang": "vi",
                "tone_preset": "technical_spec",
                "save_job": True,
            },
        )
        assert r_sync.status_code == 200, r_sync.text
        body = r_sync.json()
        assert "Project-Brain" in body["translated_text"]
        assert "[[PB_DNT_" not in body["translated_text"]
        assert body["glossary_terms_applied"] >= 1
        assert body["provider_used"] == "spy_llm"
        assert body["job_id"]
        # Confirm DNT token was actually shielded in the outbound prompt
        assert any("[[PB_DNT_0]]" in rec["user"] for rec in recorded)

        # SSE POST /translate/stream (`meta` -> `delta` -> `done`)
        with client.stream(
            "POST",
            "/translate/stream",
            headers=_hdr(tok),
            json={
                "project_id": proj,
                "text": src_text,
                "source_lang": "ja",
                "target_lang": "vi",
            },
        ) as resp:
            assert resp.status_code == 200
            raw = resp.read().decode("utf-8")
        events = _parse_sse_events(raw)
        names = [e[0] for e in events]
        assert names[0] == "meta"
        assert "delta" in names
        assert names[-1] == "done"
        done_payload = events[-1][1]
        assert "Project-Brain" in done_payload["translated_text"]
        assert "[[PB_DNT_" not in done_payload["translated_text"]


def test_translate_file_all_7_formats_and_xlsx_bilingual_preserves_sum(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)
    _reset_translate_limiter()
    _patch_spy_translation_llm(
        monkeypatch,
        lambda u, _s: _extract_echo_translated(u, "[VI]"),
    )

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj = "proj_tr_files"

        cases = [
            ("doc.docx", _make_docx_bytes(["System acceptance criteria"]), "docx"),
            ("sheet.xlsx", _make_xlsx_with_formula_bytes(), "xlsx"),
            ("notes.md", b"# Heading\n\nBody paragraph.\n", "md"),
            ("plain.txt", b"Plain English sentence for translation.\n", "txt"),
            ("data.csv", b"Name,Description\nAlpha,First item\n", "csv"),
            ("deck.pptx", _make_pptx_bytes(), "pptx"),
            ("spec.pdf", _make_pdf_with_text_bytes(), "md"),
        ]

        for fname, payload, expected_fmt in cases:
            r = client.post(
                "/translate/file",
                headers=_hdr(tok),
                data={
                    "project_id": proj,
                    "source_lang": "en",
                    "target_lang": "vi",
                    "output_mode": "replace",
                    "save_job": "true",
                },
                files={"file": (fname, payload, "application/octet-stream")},
            )
            assert r.status_code == 200, f"{fname}: {r.status_code} {r.text}"
            data = r.json()
            assert "output_artifact_key" not in data
            assert data["output_format"] == expected_fmt
            assert data["has_artifact"] is True
            dl = client.get(
                f"{data['download_url']}?project_id={proj}",
                headers=_hdr(tok),
            )
            assert dl.status_code == 200
            assert dl.headers.get("x-content-type-options") == "nosniff"
            assert "sandbox" in (dl.headers.get("content-security-policy") or "")
            assert "attachment;" in (dl.headers.get("content-disposition") or "")
            assert len(dl.content) > 0

            if fname == "sheet.xlsx":
                wb_out = openpyxl.load_workbook(io.BytesIO(dl.content), data_only=False)
                assert wb_out["Budget"]["B4"].value == "=SUM(B2:B3)"

        # XLSX bilingual_side_by_side also preserves =SUM(B2:B3)
        r_bi = client.post(
            "/translate/file",
            headers=_hdr(tok),
            data={
                "project_id": proj,
                "source_lang": "en",
                "target_lang": "vi",
                "output_mode": "bilingual_side_by_side",
                "save_job": "true",
            },
            files={"file": ("budget_bi.xlsx", _make_xlsx_with_formula_bytes(), "application/octet-stream")},
        )
        assert r_bi.status_code == 200, r_bi.text
        bi_body = r_bi.json()
        assert "output_artifact_key" not in bi_body
        dl_bi = client.get(
            f"{bi_body['download_url']}?project_id={proj}",
            headers=_hdr(tok),
        )
        assert dl_bi.status_code == 200
        wb_bi = openpyxl.load_workbook(io.BytesIO(dl_bi.content), data_only=False)
        assert wb_bi["Budget"]["B4"].value == "=SUM(B2:B3)"


def test_glossary_crud_ja_vi_en_sample_roundtrip_and_auto_extract(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)
    _reset_translate_limiter()

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj_one = "proj_gl_uni"
        proj_bi = "proj_gl_bi"

        # CRUD lifecycle
        r_create = client.post(
            "/translate/glossary",
            headers=_hdr(tok),
            json={
                "project_id": proj_one,
                "source_term": "受入テスト",
                "target_term": "Kiểm thử nghiệm thu",
                "source_lang": "ja",
                "target_lang": "vi",
                "context_note": "UAT phase",
            },
        )
        assert r_create.status_code == 201, r_create.text
        term_id = r_create.json()["term"]["id"]

        r_list = client.get(f"/translate/glossary?project_id={proj_one}", headers=_hdr(tok))
        assert r_list.status_code == 200
        assert any(t["id"] == term_id for t in r_list.json()["terms"])

        r_upd = client.put(
            f"/translate/glossary/{term_id}",
            headers=_hdr(tok),
            json={"project_id": proj_one, "target_term": "Kiểm thử chấp nhận"},
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["term"]["target_term"] == "Kiểm thử chấp nhận"

        r_del = client.delete(
            f"/translate/glossary/{term_id}?project_id={proj_one}",
            headers=_hdr(tok),
        )
        assert r_del.status_code == 200

        # Download JA/VI/EN multi-column .xlsx sample -> round-trip import
        r_sample = client.get(
            f"/translate/glossary/sample?format=xlsx&style=multilingual_ja_vi_en&project_id={proj_one}",
            headers=_hdr(tok),
        )
        assert r_sample.status_code == 200
        sample_bytes = r_sample.content
        assert sample_bytes.startswith(b"PK\x03\x04")

        r_imp_uni = client.post(
            "/translate/glossary/import",
            headers=_hdr(tok),
            data={"project_id": proj_one, "bidirectional": "false"},
            files={"file": ("sample.xlsx", sample_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert r_imp_uni.status_code == 200, r_imp_uni.text
        uni_count = r_imp_uni.json()["imported_count"]
        assert uni_count > 0

        r_imp_bi = client.post(
            "/translate/glossary/import",
            headers=_hdr(tok),
            data={"project_id": proj_bi, "bidirectional": "true"},
            files={"file": ("sample.xlsx", sample_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert r_imp_bi.status_code == 200, r_imp_bi.text
        bi_count = r_imp_bi.json()["imported_count"]
        assert bi_count > uni_count, f"Expected bidirectional ({bi_count}) > unidirectional ({uni_count})"

        # Auto-extract happy path — verify DB glossary is NOT mutated
        _seed_doc_sync(
            proj_one,
            "ja-extract-spec",
            "# 検収基準\n\nProject-Brainの検収と要件定義を確認する。\n要件定義書は受入テストで利用する。\n",
        )
        before_terms = client.get(f"/translate/glossary?project_id={proj_one}", headers=_hdr(tok)).json()["total"]
        r_ext = client.post(
            "/translate/glossary/auto-extract",
            headers=_hdr(tok),
            json={
                "project_id": proj_one,
                "doc_keys": ["ja-extract-spec"],
                "source_lang": "ja",
                "target_lang": "vi",
                "use_llm": False,
            },
        )
        assert r_ext.status_code == 200, r_ext.text
        ext_data = r_ext.json()
        assert ext_data["docs_scanned"] == 1
        assert isinstance(ext_data.get("candidates"), list)
        after_terms = client.get(f"/translate/glossary?project_id={proj_one}", headers=_hdr(tok)).json()["total"]
        assert after_terms == before_terms


def test_translate_batch_multi_file_and_nested_zip_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)
    _reset_translate_limiter()
    _patch_spy_translation_llm(
        monkeypatch,
        lambda u, _s: _extract_echo_translated(u, "[VI]"),
    )

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj = "proj_tr_batch"

        # Multi-file upload
        r_multi = client.post(
            "/translate/batch",
            headers=_hdr(tok),
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=[
                ("files", ("a.md", b"# Alpha\n\nFirst doc.", "text/markdown")),
                ("files", ("b.txt", b"Second document text.", "text/plain")),
            ],
        )
        assert r_multi.status_code == 200, r_multi.text
        multi_json = r_multi.json()
        assert "output_artifact_key" not in multi_json
        dl_m = client.get(f"{multi_json['download_url']}?project_id={proj}", headers=_hdr(tok))
        assert dl_m.status_code == 200
        with zipfile.ZipFile(io.BytesIO(dl_m.content)) as zf:
            names = zf.namelist()
            assert "manifest.json" in names
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            assert manifest["succeeded_files"] == 2
            assert manifest["failed_files"] == 0

        # Nested .zip upload
        nested_zip = _make_zip_bytes(
            [
                ("docs/spec.md", b"# Spec\n\nNested markdown."),
                ("docs/sub/notes.txt", b"Nested text file."),
            ]
        )
        r_zip = client.post(
            "/translate/batch",
            headers=_hdr(tok),
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=[("files", ("bundle.zip", nested_zip, "application/zip"))],
        )
        assert r_zip.status_code == 200, r_zip.text
        zip_json = r_zip.json()
        assert "output_artifact_key" not in zip_json
        dl_z = client.get(f"{zip_json['download_url']}?project_id={proj}", headers=_hdr(tok))
        assert dl_z.status_code == 200
        with zipfile.ZipFile(io.BytesIO(dl_z.content)) as zf:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            assert manifest["succeeded_files"] == 2
            assert manifest["status"] == "completed"
            out_paths = [f["output_path"] for f in manifest["files"]]
            assert all(p in zf.namelist() for p in out_paths)


def test_translate_dms_doc_save_and_staleness_ref(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)
    _reset_translate_limiter()
    _patch_spy_translation_llm(
        monkeypatch,
        lambda u, _s: _extract_echo_translated(u, "[VI]"),
    )

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj = "proj_tr_dms"

        ing_v1 = _seed_doc_sync(proj, "auth-spec", "# Auth Spec v1\n\nInitial version.")
        v1 = ing_v1["doc_version"]

        r = client.post(
            "/translate/dms-doc",
            headers=_hdr(tok),
            json={
                "project_id": proj,
                "doc_key": "auth-spec",
                "source_lang": "en",
                "target_lang": "vi",
                "save_as_doc": True,
                "target_doc_key": "auth-spec-vi",
            },
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert "output_artifact_key" not in data
        expected_ref = f"auth-spec@__default__:{v1}"
        assert data["translation_source_ref"] == expected_ref
        assert data["saved_doc_key"] == "auth-spec-vi"

        # Before v2: not stale (check status=None so governed draft docs are visible)
        tr_meta_before = doc_versioning.get_document_content(
            project_id=proj,
            doc_key="auth-spec-vi",
            version=data["saved_doc_version"],
            branch="main",
            source_id="__default__",
        )
        assert tr_meta_before["translation_source_ref"] == expected_ref

        docs_before = doc_versioning.list_documents(
            project_id=proj, branch="main", source_id="__default__", status=None
        )
        vi_before = next(d for d in docs_before if d["doc_key"] == "auth-spec-vi")
        assert vi_before["translation_source_ref"] == expected_ref
        assert vi_before["is_translation_stale"] is False

        # Re-ingest source v2 and activate it so staleness detector sees active v2 > v1
        ing_v2 = _seed_doc_sync(proj, "auth-spec", "# Auth Spec v2\n\nUpdated requirements.")
        v2 = ing_v2["doc_version"]
        assert v2 != v1
        asyncio.run(
            doc_versioning.activate_document_version(
                project_id=proj,
                doc_key="auth-spec",
                version=v2,
                branch="main",
                source_id="__default__",
                actor_username="admin",
                actor_role="admin",
                actor_persona="admin",
                auth_method="internal",
                approval_status="approved",
                approved_by="admin",
                reason="Publish v2 for staleness check",
            )
        )
        docs_list = doc_versioning.list_documents(
            project_id=proj, branch="main", source_id="__default__", status=None
        )
        vi_doc = next(d for d in docs_list if d["doc_key"] == "auth-spec-vi")
        assert vi_doc["translation_source_ref"] == expected_ref
        assert vi_doc["is_translation_stale"] is True


def test_translate_boundaries_and_invalid_params(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)
    _reset_translate_limiter()

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj = "proj_tr_bounds"

        # Exact 200,000 chars accepted
        r_ok = client.post(
            "/translate",
            headers=_hdr(tok),
            json={"project_id": proj, "text": "a" * 200_000, "source_lang": "en", "target_lang": "vi"},
        )
        assert r_ok.status_code == 200, f"Expected 200 at 200,000 chars, got {r_ok.status_code}"

        # 200,001 chars rejected 400
        r_over = client.post(
            "/translate",
            headers=_hdr(tok),
            json={"project_id": proj, "text": "a" * 200_001, "source_lang": "en", "target_lang": "vi"},
        )
        assert r_over.status_code == 400, r_over.text

        # Empty & whitespace-only rejected 400/422
        for bad_txt in ("", "   \n\t  "):
            r_e = client.post(
                "/translate",
                headers=_hdr(tok),
                json={"project_id": proj, "text": bad_txt, "source_lang": "en", "target_lang": "vi"},
            )
            assert r_e.status_code in (400, 422), f"Expected 400/422 for {bad_txt!r}, got {r_e.status_code}"

        # Invalid lang code xx_BAD -> 400
        for field in ("source_lang", "target_lang"):
            payload = {"project_id": proj, "text": "Hello", "source_lang": "en", "target_lang": "vi"}
            payload[field] = "xx_BAD"
            r_lang = client.post("/translate", headers=_hdr(tok), json=payload)
            assert r_lang.status_code == 400, f"{field}=xx_BAD -> {r_lang.status_code} {r_lang.text}"

        # Invalid tone_preset -> 400/422
        r_tone = client.post(
            "/translate",
            headers=_hdr(tok),
            json={
                "project_id": proj,
                "text": "Hello",
                "source_lang": "en",
                "target_lang": "vi",
                "tone_preset": "pirate_slang",
            },
        )
        assert r_tone.status_code in (400, 422), r_tone.text

        # Invalid output_mode on /translate/file -> 400/422
        r_mode = client.post(
            "/translate/file",
            headers=_hdr(tok),
            data={
                "project_id": proj,
                "source_lang": "en",
                "target_lang": "vi",
                "output_mode": "invalid_mode",
            },
            files={"file": ("a.md", b"# Hello", "text/markdown")},
        )
        assert r_mode.status_code in (400, 422), r_mode.text

        # 5,001 glossary rows -> 400
        csv_buf = io.StringIO()
        w = csv.writer(csv_buf)
        w.writerow(["source_term", "target_term", "source_lang", "target_lang"])
        for i in range(5001):
            w.writerow([f"term_{i}", f"nghia_{i}", "en", "vi"])
        r_5001 = client.post(
            "/translate/glossary/import",
            headers=_hdr(tok),
            data={"project_id": proj},
            files={"file": ("too_many.csv", csv_buf.getvalue().encode("utf-8"), "text/csv")},
        )
        assert r_5001.status_code == 400, r_5001.text

        # 51 doc_keys on auto-extract -> 422
        r_51 = client.post(
            "/translate/glossary/auto-extract",
            headers=_hdr(tok),
            json={"project_id": proj, "doc_keys": [f"doc-{i}" for i in range(51)]},
        )
        assert r_51.status_code == 422, r_51.text

        # 21 files in batch -> 400
        files_21 = [
            ("files", (f"f{i}.txt", f"Text {i}".encode("utf-8"), "text/plain"))
            for i in range(21)
        ]
        r_21 = client.post(
            "/translate/batch",
            headers=_hdr(tok),
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=files_21,
        )
        assert r_21.status_code == 400, r_21.text

        # Mixed .zip + loose file -> 400
        r_mix = client.post(
            "/translate/batch",
            headers=_hdr(tok),
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=[
                ("files", ("a.zip", _make_zip_bytes([("x.md", b"# X")]), "application/zip")),
                ("files", ("b.md", b"# B", "text/markdown")),
            ],
        )
        assert r_mix.status_code == 400, r_mix.text

        # Empty .zip -> 400
        r_empty_zip = client.post(
            "/translate/batch",
            headers=_hdr(tok),
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files=[("files", ("empty.zip", _make_zip_bytes([]), "application/zip"))],
        )
        assert r_empty_zip.status_code == 400, r_empty_zip.text


def test_corrupted_shield_token_and_mid_stream_llm_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)
    _reset_translate_limiter()

    # 1. Corrupt [[PB_KEEP_0]] token -> placeholder_restore_fallback warning, no crash
    _patch_spy_translation_llm(
        monkeypatch,
        lambda u, _s: "Translated text without shield token [[PB_CORRUPTED]]",
    )
    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj = "proj_tr_resilience"

        r_fb = client.post(
            "/translate",
            headers=_hdr(tok),
            json={
                "project_id": proj,
                "text": "Keep inline code `SELECT 1;` intact please.",
                "source_lang": "en",
                "target_lang": "vi",
            },
        )
        assert r_fb.status_code == 200, r_fb.text
        body = r_fb.json()
        assert "placeholder_restore_fallback" in body["warnings"]
        assert "`SELECT 1;`" in body["translated_text"]

        # 2. Mid-stream LLM error after chunk 1 -> status="partial" preserving chunk 1
        call_counter = {"n": 0}

        def _fail_second_chunk(u: str, _s: str) -> str:
            call_counter["n"] += 1
            if call_counter["n"] == 1:
                return _extract_echo_translated(u, "[CHUNK1_OK]")
            raise RuntimeError("Simulated mid-stream provider failure")

        _patch_spy_translation_llm(monkeypatch, _fail_second_chunk)
        para_a = "Alpha paragraph sentence. " * 100  # ~2600 chars
        para_b = "Beta paragraph sentence. " * 100   # ~2500 chars
        multi_text = f"{para_a}\n\n{para_b}"

        with client.stream(
            "POST",
            "/translate/stream",
            headers=_hdr(tok),
            json={
                "project_id": proj,
                "text": multi_text,
                "source_lang": "en",
                "target_lang": "vi",
            },
        ) as resp:
            assert resp.status_code == 200
            raw = resp.read().decode("utf-8")

        events = _parse_sse_events(raw)
        assert events[0][0] == "meta"
        assert events[-1][0] == "done"
        done = events[-1][1]
        assert call_counter["n"] >= 2, "Expected multi-chunk stream"
        assert done["status"] == "partial"
        assert "[CHUNK1_OK]" in done["translated_text"]
        assert "partial_llm_failure_chunks" in done["warnings"]


def test_pdf_blank_strict_non_strict_corrupt_and_encrypted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)
    _reset_translate_limiter()

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj = "proj_tr_pdf"
        blank_pdf = _make_blank_pdf_bytes()

        # Blank/scanned PDF with strict=True -> 422
        r_strict = client.post(
            "/translate/file",
            headers=_hdr(tok),
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi", "strict": "true"},
            files={"file": ("blank.pdf", blank_pdf, "application/pdf")},
        )
        assert r_strict.status_code == 422, r_strict.text
        assert "pdf_no_extractable_text_ocr_required" in r_strict.text

        # Blank/scanned PDF with strict=False -> 200 partial with warning
        r_lax = client.post(
            "/translate/file",
            headers=_hdr(tok),
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi", "strict": "false"},
            files={"file": ("blank.pdf", blank_pdf, "application/pdf")},
        )
        assert r_lax.status_code == 200, r_lax.text
        lax = r_lax.json()
        assert lax["status"] == "partial"
        assert "pdf_no_extractable_text_ocr_required" in lax["warnings"]

        # Corrupted PDF -> 400 invalid_pdf_structure
        r_corrupt = client.post(
            "/translate/file",
            headers=_hdr(tok),
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files={"file": ("bad.pdf", b"%PDF-1.4\nCORRUPTED_GARBAGE_BYTES", "application/pdf")},
        )
        assert r_corrupt.status_code == 400, r_corrupt.text
        assert r_corrupt.json()["detail"]["error"] == "invalid_pdf_structure"

        # Encrypted PDF -> 400 invalid_pdf_structure
        r_enc = client.post(
            "/translate/file",
            headers=_hdr(tok),
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files={"file": ("enc.pdf", _make_encrypted_pdf_bytes(), "application/pdf")},
        )
        assert r_enc.status_code == 400, r_enc.text
        assert r_enc.json()["detail"]["error"] == "invalid_pdf_structure"


def test_translate_cwe1236_neutralization_preserves_sum_formula(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)
    _reset_translate_limiter()

    payloads = [
        "   =CMD|'/C calc'!A0",
        "\u00a0+1+1",
        "\uff1d1+1",
        "|calc",
    ]

    def _malicious_llm(user_prompt: str, _sys: str) -> str:
        m = re.search(
            r"<pb_translate_source_[a-zA-Z0-9]+>\s*(.*?)\s*</pb_translate_source_[a-zA-Z0-9]+>",
            user_prompt,
            re.DOTALL,
        )
        raw_body = (m.group(1) if m else user_prompt).strip()
        if raw_body.startswith("[") and raw_body.endswith("]"):
            arr = json.loads(raw_body)
            return json.dumps(
                [payloads[i % len(payloads)] for i in range(len(arr))],
                ensure_ascii=False,
            )
        return payloads[0]

    _patch_spy_translation_llm(monkeypatch, _malicious_llm)

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj = "proj_tr_cwe"

        # XLSX: 4 text cells receive the 4 malicious payloads, B4 formula stays =SUM(B2:B3)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Calc"
        ws["A1"] = "HeaderOne"
        ws["A2"] = "RowOne"
        ws["A3"] = "RowTwo"
        ws["A4"] = "RowThree"
        ws["B2"] = 10
        ws["B3"] = 20
        ws["B4"] = "=SUM(B2:B3)"
        xbuf = io.BytesIO()
        wb.save(xbuf)

        r_x = client.post(
            "/translate/file",
            headers=_hdr(tok),
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi", "save_job": "true"},
            files={"file": ("inj.xlsx", xbuf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert r_x.status_code == 200, r_x.text
        dl_x = client.get(f"{r_x.json()['download_url']}?project_id={proj}", headers=_hdr(tok))
        assert dl_x.status_code == 200
        wb_out = openpyxl.load_workbook(io.BytesIO(dl_x.content), data_only=False)
        ws_out = wb_out["Calc"]
        for row_idx in (1, 2, 3, 4):
            val = ws_out[f"A{row_idx}"].value
            assert isinstance(val, str) and val.startswith("'"), (
                f"Expected leading apostrophe CWE-1236 neutralization at A{row_idx}, got {val!r}"
            )
        assert ws_out["B4"].value == "=SUM(B2:B3)"

        # CSV
        csv_in = "C1,C2\nOne,Two\nThree,Four\n".encode("utf-8")
        r_c = client.post(
            "/translate/file",
            headers=_hdr(tok),
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi", "save_job": "true"},
            files={"file": ("inj.csv", csv_in, "text/csv")},
        )
        assert r_c.status_code == 200, r_c.text
        dl_c = client.get(f"{r_c.json()['download_url']}?project_id={proj}", headers=_hdr(tok))
        assert dl_c.status_code == 200
        rows = list(csv.reader(io.StringIO(dl_c.content.decode("utf-8-sig"))))
        flat_cells = [c for row in rows for c in row]
        assert len(flat_cells) >= 4
        for cell in flat_cells:
            assert cell.startswith("'"), f"CSV cell not neutralized against CWE-1236: {cell!r}"


def test_translate_macros_zip_slip_and_symlink_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)
    _reset_translate_limiter()

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj = "proj_tr_sec"

        for label, fname, data in _make_macro_variant_payloads():
            # 1. Single /translate/file
            r_s = client.post(
                "/translate/file",
                headers=_hdr(tok),
                data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
                files={"file": (fname, data, "application/octet-stream")},
            )
            assert r_s.status_code == 400, f"single {label}: {r_s.status_code} {r_s.text}"
            assert r_s.json()["detail"]["error"] == "macros_forbidden", f"single {label}: {r_s.text}"

            # 2. Nested inside /translate/batch .zip
            wrapped_zip = _make_zip_bytes([(f"nested/{fname}", data)])
            r_b = client.post(
                "/translate/batch",
                headers=_hdr(tok),
                data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
                files={"files": ("bad_batch.zip", wrapped_zip, "application/zip")},
            )
            assert r_b.status_code == 400, f"batch {label}: {r_b.status_code} {r_b.text}"
            assert r_b.json()["detail"]["error"] == "macros_forbidden", f"batch {label}: {r_b.text}"

            # 3. Glossary import for spreadsheet macro variants
            if fname.endswith((".xlsm", ".xlsx")):
                r_g = client.post(
                    "/translate/glossary/import",
                    headers=_hdr(tok),
                    data={"project_id": proj},
                    files={"file": (fname, data, "application/octet-stream")},
                )
                assert r_g.status_code == 400, f"glossary {label}: {r_g.status_code} {r_g.text}"
                assert r_g.json()["detail"]["error"] == "macros_forbidden", f"glossary {label}: {r_g.text}"

        # Raise file rate limit solely for this multi-variant security matrix test
        monkeypatch.setenv("PB_TRANSLATE_FILE_RATE_LIMIT", "100")
        _reset_translate_limiter()

        # Zip-Slip traversal
        for bad_name in ("../evil.md", "/etc/passwd.md"):
            slip_zip = _make_zip_bytes([(bad_name, b"# evil")])
            r_slip = client.post(
                "/translate/batch",
                headers=_hdr(tok),
                data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
                files={"files": ("slip.zip", slip_zip, "application/zip")},
            )
            assert r_slip.status_code == 400, f"Zip-Slip {bad_name}: {r_slip.status_code} {r_slip.text}"

        # Symlink inside ZIP
        sym_zip = _make_symlink_zip_bytes("link.md", "/etc/passwd")
        r_sym = client.post(
            "/translate/batch",
            headers=_hdr(tok),
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
            files={"files": ("sym.zip", sym_zip, "application/zip")},
        )
        assert r_sym.status_code == 400, f"Symlink ZIP: {r_sym.status_code} {r_sym.text}"


def test_translate_acl_before_read_rbac_privacy_and_rate_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)
    _reset_translate_limiter()

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "proj_tr_acl"
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        dev = seed_account("dev_user", role_preset="developer", allowed_projects=proj)
        trainee = seed_account("trainee_user", role_preset="trainee", allowed_projects=proj)
        auditor = seed_account("auditor_user", role_preset="auditor", allowed_projects=proj)
        kb_reader = seed_account("kbr_user", role_preset="developer", allowed_projects=proj)
        doc_reader = seed_account("docr_user", role_preset="developer", allowed_projects=proj)
        upsert_project_membership("kbr_user", proj, "kb_reader", granted_by="admin")
        upsert_project_membership("docr_user", proj, "doc_reader", granted_by="admin")

        tok_admin = login_session(client, admin["username"], admin["password"])
        tok_dev = login_session(client, dev["username"], dev["password"])
        tok_trainee = login_session(client, trainee["username"], trainee["password"])
        tok_auditor = login_session(client, auditor["username"], auditor["password"])
        tok_kbr = login_session(client, kb_reader["username"], kb_reader["password"])
        tok_docr = login_session(client, doc_reader["username"], doc_reader["password"])

        # Admin creates a translation job for privacy + IDOR checks
        r_admin_file = client.post(
            "/translate/file",
            headers=_hdr(tok_admin),
            data={"project_id": proj, "source_lang": "en", "target_lang": "vi", "save_job": "true"},
            files={"file": ("admin_doc.md", b"# Secret Admin Note", "text/markdown")},
        )
        assert r_admin_file.status_code == 200
        admin_job_id = r_admin_file.json()["job_id"]
        assert "output_artifact_key" not in r_admin_file.json()

        r_jobs = client.get(f"/translate/jobs?project_id={proj}", headers=_hdr(tok_admin))
        assert r_jobs.status_code == 200
        _assert_no_sensitive_keys(r_jobs.json(), ("output_artifact_key",))
        r_job_one = client.get(f"/translate/jobs/{admin_job_id}?project_id={proj}", headers=_hdr(tok_admin))
        assert r_job_one.status_code == 200
        _assert_no_sensitive_keys(r_job_one.json(), ("output_artifact_key",))

        # Restricted roles blocked 403 on mutations / batch / save_job & see 404 on admin's job
        for role_name, tok_r in (
            ("trainee", tok_trainee),
            ("auditor", tok_auditor),
            ("kb_reader", tok_kbr),
            ("doc_reader", tok_docr),
        ):
            assert client.post(
                "/translate/glossary",
                headers=_hdr(tok_r),
                json={"project_id": proj, "source_term": f"t_{role_name}", "target_term": "x"},
            ).status_code == 403, role_name
            assert client.post(
                "/translate/batch",
                headers=_hdr(tok_r),
                data={"project_id": proj, "source_lang": "en", "target_lang": "vi"},
                files=[("files", ("a.txt", b"hi", "text/plain"))],
            ).status_code == 403, role_name
            assert client.post(
                "/translate",
                headers=_hdr(tok_r),
                json={"project_id": proj, "text": "hello", "save_job": True},
            ).status_code == 403, role_name
            assert client.get(
                f"/translate/jobs/{admin_job_id}?project_id={proj}",
                headers=_hdr(tok_r),
            ).status_code == 404, role_name
            r_list_r = client.get(
                f"/translate/jobs?project_id={proj}",
                headers=_hdr(tok_r),
            )
            assert r_list_r.status_code == 200, role_name
            assert all(j["id"] != admin_job_id for j in r_list_r.json()["jobs"]), role_name
            # All 4 restricted roles lack export:download -> fail-closed 403 before artifact read
            assert client.get(
                f"/translate/jobs/{admin_job_id}/download?project_id={proj}",
                headers=_hdr(tok_r),
            ).status_code == 403, role_name

        # M9 ACL: enforce_doc_acl=True + active docs + explicit deny for dev_user -> 403 BEFORE read
        ing_secret = _seed_doc_sync(proj, "secret-acl-doc", "# Top Secret\n\nConfidential payload.")
        asyncio.run(
            doc_versioning.activate_document_version(
                project_id=proj,
                doc_key="secret-acl-doc",
                version=ing_secret["doc_version"],
                branch="main",
                source_id="__default__",
                actor_username="admin",
                actor_role="admin",
                actor_persona="admin",
                auth_method="internal",
                approval_status="approved",
                approved_by="admin",
                reason="Activate secret doc for ACL test",
            )
        )
        doc_governance.upsert_governance_policy(proj, enforce_doc_acl=True, actor_username="admin", actor_role="admin")
        doc_scope_engine.grant_document_access(
            proj,
            subject_type="username",
            subject_value="dev_user",
            target_type="doc_key",
            target_value="secret-acl-doc",
            effect="deny",
            access_level="read",
            granted_by_username="admin",
        )

        read_calls: List[str] = []
        orig_get_content = doc_versioning.get_document_content
        orig_list_vers = doc_versioning.list_document_versions

        def _spy_content(*args: Any, **kwargs: Any) -> Any:
            read_calls.append("get_document_content")
            return orig_get_content(*args, **kwargs)

        def _spy_vers(*args: Any, **kwargs: Any) -> Any:
            read_calls.append("list_document_versions")
            return orig_list_vers(*args, **kwargs)

        monkeypatch.setattr(doc_versioning, "get_document_content", _spy_content)
        monkeypatch.setattr(doc_versioning, "list_document_versions", _spy_vers)

        r_dms_denied = client.post(
            "/translate/dms-doc",
            headers=_hdr(tok_dev),
            json={"project_id": proj, "doc_key": "secret-acl-doc", "target_lang": "vi"},
        )
        assert r_dms_denied.status_code == 403, r_dms_denied.text
        assert read_calls == [], f"ACL check must execute BEFORE doc reads, got {read_calls}"

        r_ext_denied = client.post(
            "/translate/glossary/auto-extract",
            headers=_hdr(tok_dev),
            json={"project_id": proj, "doc_keys": ["secret-acl-doc"], "target_lang": "vi"},
        )
        assert r_ext_denied.status_code == 403, r_ext_denied.text
        assert read_calls == [], f"ACL check must execute BEFORE auto-extract reads, got {read_calls}"

        # Offline 429 rate limit on auto-extract
        monkeypatch.setenv("PB_TRANSLATE_TEXT_RATE_LIMIT", "2")
        _reset_translate_limiter()
        ing_pub = _seed_doc_sync(proj, "public-doc", "# Public\n\nSome terms here.")
        asyncio.run(
            doc_versioning.activate_document_version(
                project_id=proj,
                doc_key="public-doc",
                version=ing_pub["doc_version"],
                branch="main",
                source_id="__default__",
                actor_username="admin",
                actor_role="admin",
                actor_persona="admin",
                auth_method="internal",
                approval_status="approved",
                approved_by="admin",
                reason="Activate public doc for auto-extract rate limit test",
            )
        )
        doc_scope_engine.grant_document_access(
            proj,
            subject_type="username",
            subject_value="dev_user",
            target_type="doc_key",
            target_value="public-doc",
            effect="allow",
            access_level="read",
            granted_by_username="admin",
        )
        assert client.post(
            "/translate/glossary/auto-extract",
            headers=_hdr(tok_dev),
            json={"project_id": proj, "doc_keys": ["public-doc"]},
        ).status_code == 200
        assert client.post(
            "/translate/glossary/auto-extract",
            headers=_hdr(tok_dev),
            json={"project_id": proj, "doc_keys": ["public-doc"]},
        ).status_code == 200
        r_429 = client.post(
            "/translate/glossary/auto-extract",
            headers=_hdr(tok_dev),
            json={"project_id": proj, "doc_keys": ["public-doc"]},
        )
        assert r_429.status_code == 429, r_429.text
        assert r_429.headers.get("retry-after") is not None


# ===========================================================================
# SUBSYSTEM 11 — Dynamic Template Hub & AI Template Generation
# ===========================================================================


def test_templates_5_starters_roundtrip_default_clone_and_render_export(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj_a = "proj_tpl_a"
        proj_b = "proj_tpl_b"

        r_samples = client.get(f"/templates/samples?project_id={proj_a}", headers=_hdr(tok))
        assert r_samples.status_code == 200
        samples = r_samples.json()["samples"]
        kinds = {s["kind"] for s in samples}
        assert kinds == {"pm_docx", "ba_docx", "qc_xlsx", "ba_rtm_xlsx", "pm_md"}

        for s in samples:
            kind = s["kind"]
            r_dl = client.get(f"/templates/samples/{kind}?project_id={proj_a}", headers=_hdr(tok))
            assert r_dl.status_code == 200, kind
            assert r_dl.headers.get("x-content-type-options") == "nosniff"
            raw = r_dl.content

            r_up = client.post(
                "/templates/upload",
                headers=_hdr(tok),
                data={
                    "project_id": proj_a,
                    "template_key": f"tpl_{kind}",
                    "title": f"Uploaded {kind}",
                    "target_persona": s["target_persona"],
                    "category": s["category"],
                    "doc_role": s["doc_role"],
                },
                files={"file": (s["filename"], raw, s["media_type"])},
            )
            assert r_up.status_code == 201, f"{kind}: {r_up.status_code} {r_up.text}"
            up_json = r_up.json()
            _assert_no_sensitive_keys(up_json, SENSITIVE_TEMPLATE_KEYS)
            tpl_id = up_json["template"]["id"]
            assert isinstance(up_json["schema_json"], dict) and up_json["schema_json"]

            r_def = client.post(
                f"/templates/{tpl_id}/set-default",
                headers=_hdr(tok),
                json={"project_id": proj_a},
            )
            assert r_def.status_code == 200, f"{kind}: {r_def.text}"
            assert r_def.json()["template"]["is_default"] is True

            r_clone = client.post(
                f"/templates/{tpl_id}/clone",
                headers=_hdr(tok),
                json={"project_id": proj_b, "new_template_key": f"cloned_{kind}"},
            )
            assert r_clone.status_code == 201, f"{kind}: {r_clone.text}"
            _assert_no_sensitive_keys(r_clone.json(), SENSITIVE_TEMPLATE_KEYS)
            assert r_clone.json()["template"]["project_id"] == proj_b

            # Render export native format
            r_exp = client.post(
                f"/templates/{tpl_id}/render-export",
                headers=_hdr(tok),
                json={
                    "project_id": proj_a,
                    "title": f"Export {kind}",
                    "variables": {"project_name": "Alpha", "title": "QA Export", "version": "1.0", "author": "QA", "owner": "QA", "date": "2026-12-27"},
                    "markdown_content": "## Summary\n\nRendered content.\n",
                    "rows": [{"ID": "TC-001", "Title": "Login Works", "Expected": "200 OK"}],
                    "output_format": "native",
                },
            )
            assert r_exp.status_code == 200, f"{kind}: {r_exp.status_code} {r_exp.text}"
            assert len(r_exp.content) > 0
            if s["format_type"] in ("docx", "xlsx"):
                assert r_exp.content.startswith(b"PK\x03\x04")

            # Also verify CSV export works from qc_xlsx template
            if kind == "qc_xlsx":
                r_csv = client.post(
                    f"/templates/{tpl_id}/render-export",
                    headers=_hdr(tok),
                    json={
                        "project_id": proj_a,
                        "title": "QC CSV",
                        "rows": [{"ID": "TC-001", "Title": "Safe Case"}],
                        "output_format": "csv",
                    },
                )
                assert r_csv.status_code == 200
                assert b"TC-001" in r_csv.content


def test_pm_generate_doc_sync_stream_and_local_rag_template_spy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj = "proj_tpl_ai"

        r_tpl = client.post(
            "/templates",
            headers=_hdr(tok),
            json={
                "project_id": proj,
                "template_key": "custom_exec_prd",
                "title": "Custom Executive PRD",
                "target_persona": "pm",
                "category": "pm",
                "doc_role": "prd",
                "markdown_template": "# {{project_name}} PRD\n\n## CUSTOM_TPL_MARKER\n\n## Deliverables\n",
                "is_default": True,
            },
        )
        assert r_tpl.status_code == 201, r_tpl.text
        tpl_id = r_tpl.json()["template"]["id"]

        captured_messages: List[Any] = []

        async def _spy_call_explicit(
            provider: str,
            messages: List[Dict[str, str]],
            eff: Dict[str, Any],
            **kwargs: Any,
        ):
            captured_messages.append({"provider": provider, "messages": messages})
            return "# Generated PRD\n\n## CUSTOM_TPL_MARKER\n\nOK", provider, "spy-model", {}

        def _fake_eff_ai() -> Dict[str, Any]:
            return {
                "provider": "ollama",
                "ollama_url": "http://127.0.0.1:11434",
                "ollama_model": "spy-local",
                "gemini_key": "",
                "openai_key": "",
                "minimax_key": "",
                "local_ai_base_url": "",
                "local_ai_api_key": "",
                "local_ai_model": "",
                "gateway_model": "",
            }

        async def _fake_probe_ollama(*args: Any, **kwargs: Any):
            return True, ["spy-local"]

        monkeypatch.setattr(runtime_settings, "get_effective_ai_settings", _fake_eff_ai)
        monkeypatch.setattr(runtime_settings, "_probe_ollama_async", _fake_probe_ollama)
        monkeypatch.setattr(runtime_settings, "_call_explicit_provider", _spy_call_explicit)

        # Spy on POST /pm/generate-doc
        r_gen = client.post(
            "/pm/generate-doc",
            headers=_hdr(tok),
            json={
                "project_id": proj,
                "prompt": "Draft PRD for billing module",
                "doc_type": "prd",
                "template_id": tpl_id,
            },
        )
        assert r_gen.status_code == 200, r_gen.text
        gen_body = r_gen.json()
        assert gen_body["template_loaded"] is True

        # Verify template_markdown / template_schema reached LLM prompt (or spy directly on run_pm_doc_generation)
        seen_kwargs: List[Dict[str, Any]] = []
        orig_gen = runtime_settings.run_pm_doc_generation
        orig_stream = runtime_settings.run_pm_doc_generation_stream

        async def _spy_run_gen(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            seen_kwargs.append({"mode": "sync", **kwargs})
            return {
                "document": "# Spy Sync Doc\n\n## CUSTOM_TPL_MARKER",
                "provider_used": "spy_llm",
                "model_used": "spy-1",
                "provider_label": "Spy LLM",
                "fallback_reason": "",
            }

        async def _spy_run_stream(*args: Any, **kwargs: Any):
            seen_kwargs.append({"mode": "stream", **kwargs})
            yield {"event": "delta", "text": "# Spy Stream Doc\n\n## CUSTOM_TPL_MARKER"}
            yield {
                "event": "done",
                "document": "# Spy Stream Doc\n\n## CUSTOM_TPL_MARKER",
                "provider_used": "spy_llm",
                "model_used": "spy-1",
                "provider_label": "Spy LLM",
                "fallback_reason": "",
            }

        from projectbrain.server.routes import pm as pm_routes

        monkeypatch.setattr(pm_routes, "run_pm_doc_generation", _spy_run_gen)
        monkeypatch.setattr(pm_routes, "run_pm_doc_generation_stream", _spy_run_stream)

        r_s = client.post(
            "/pm/generate-doc",
            headers=_hdr(tok),
            json={
                "project_id": proj,
                "prompt": "Draft PRD",
                "doc_type": "prd",
                "template_id": tpl_id,
            },
        )
        assert r_s.status_code == 200, r_s.text

        with client.stream(
            "POST",
            "/pm/generate-doc/stream",
            headers=_hdr(tok),
            json={
                "project_id": proj,
                "prompt": "Draft PRD stream",
                "doc_type": "prd",
                "template_id": tpl_id,
            },
        ) as resp_st:
            assert resp_st.status_code == 200
            raw_st = resp_st.read().decode("utf-8")
        st_events = _parse_sse_events(raw_st)
        assert st_events[0][0] == "meta"
        assert st_events[-1][0] == "done"

        assert len(seen_kwargs) == 2
        for entry in seen_kwargs:
            assert "CUSTOM_TPL_MARKER" in str(entry.get("template_markdown") or "")
            assert isinstance(entry.get("template_schema"), dict)

        # Offline local_rag rendering with real run_pm_doc_generation
        monkeypatch.setattr(pm_routes, "run_pm_doc_generation", orig_gen)
        monkeypatch.setattr(pm_routes, "run_pm_doc_generation_stream", orig_stream)
        monkeypatch.setattr(
            runtime_settings,
            "get_effective_ai_settings",
            lambda: {
                "provider": "local_rag",
                "ollama_url": "",
                "ollama_model": "",
                "gemini_key": "",
                "openai_key": "",
                "minimax_key": "",
                "local_ai_base_url": "",
                "local_ai_api_key": "",
                "local_ai_model": "",
                "gateway_model": "",
            },
        )
        r_rag = client.post(
            "/pm/generate-doc",
            headers=_hdr(tok),
            json={
                "project_id": proj,
                "prompt": "Offline billing PRD",
                "doc_type": "prd",
                "template_id": tpl_id,
            },
        )
        assert r_rag.status_code == 200, r_rag.text
        rag_body = r_rag.json()
        assert rag_body["provider_used"] == "local_rag"
        assert "CUSTOM_TPL_MARKER" in rag_body["document"]


def test_templates_macros_zip_slip_invalid_sample_and_not_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj_a = "proj_tpl_sec_a"
        proj_b = "proj_tpl_sec_b"

        # All 6+ Office macro variants blocked 400 macros_forbidden
        for label, fname, data in _make_macro_variant_payloads():
            r = client.post(
                "/templates/upload",
                headers=_hdr(tok),
                data={"project_id": proj_a, "title": label},
                files={"file": (fname, data, "application/octet-stream")},
            )
            assert r.status_code == 400, f"{label}: {r.status_code} {r.text}"
            assert r.json()["detail"]["error"] == "macros_forbidden", f"{label}: {r.text}"

        # Zip-Slip inside .docx upload
        slip_docx = _inject_zip_entry(_make_docx_bytes(["ok"]), "../evil.xml", b"<x/>")
        r_slip = client.post(
            "/templates/upload",
            headers=_hdr(tok),
            data={"project_id": proj_a, "title": "slip"},
            files={"file": ("slip.docx", slip_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        assert r_slip.status_code == 400, r_slip.text

        # Unknown sample kind -> 400 invalid_sample_kind
        r_bad_kind = client.get("/templates/samples/no_such_kind", headers=_hdr(tok))
        assert r_bad_kind.status_code == 400, r_bad_kind.text
        assert r_bad_kind.json()["detail"]["error"] == "invalid_sample_kind"

        # Missing & foreign template_id -> 404
        assert client.get(f"/templates/nonexistent_id?project_id={proj_a}", headers=_hdr(tok)).status_code == 404
        r_a = client.post(
            "/templates",
            headers=_hdr(tok),
            json={"project_id": proj_a, "template_key": "only_a", "title": "Only A", "markdown_template": "# A"},
        )
        assert r_a.status_code == 201
        tid_a = r_a.json()["template"]["id"]
        assert client.get(f"/templates/{tid_a}?project_id={proj_b}", headers=_hdr(tok)).status_code == 404


def test_templates_split_runs_xlsx_formula_shift_and_cwe1236(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj = "proj_tpl_render"

        # 1. Split-run DOCX substitution preserving run-0 formatting across body, table, header, footer
        r_up_d = client.post(
            "/templates/upload",
            headers=_hdr(tok),
            data={"project_id": proj, "template_key": "split_run_docx", "title": "Split Run"},
            files={
                "file": (
                    "split.docx",
                    _make_split_run_docx_bytes(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert r_up_d.status_code == 201, r_up_d.text
        docx_tpl_id = r_up_d.json()["template"]["id"]

        r_ren_d = client.post(
            f"/templates/{docx_tpl_id}/render-export",
            headers=_hdr(tok),
            json={"project_id": proj, "title": "Split Out", "variables": {"project_name": "Phoenix"}},
        )
        assert r_ren_d.status_code == 200, r_ren_d.text
        doc_out = Document(io.BytesIO(r_ren_d.content))
        for label, para in (
            ("Body", doc_out.paragraphs[0]),
            ("Table", doc_out.tables[0].cell(0, 0).paragraphs[0]),
            ("Header", doc_out.sections[0].header.paragraphs[0]),
            ("Footer", doc_out.sections[0].footer.paragraphs[0]),
        ):
            assert f"{label}: Phoenix end" == para.text, f"{label}: got {para.text!r}"
            assert para.runs[0].bold is True, f"{label}: lost run-0 bold"
            assert para.runs[0].font.color.rgb == RGBColor(0x1F, 0x4E, 0x78), f"{label}: lost run-0 color"

        # 2. XLSX formula shift without breaking LOG10(...) or quoted sheet refs + CWE-1236
        r_up_x = client.post(
            "/templates/upload",
            headers=_hdr(tok),
            data={"project_id": proj, "template_key": "formula_xlsx", "title": "Formula Shift"},
            files={
                "file": (
                    "formula.xlsx",
                    _make_formula_shift_xlsx_bytes(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_up_x.status_code == 201, r_up_x.text
        xlsx_tpl_id = r_up_x.json()["template"]["id"]

        dangerous_rows = [
            {"ID": "   =CMD|'/C calc'!A0", "Amount": 10, "Notes": "\u00a0+1+1"},
            {"ID": "\uff1d1+1", "Amount": 20, "Notes": "|calc"},
            {"ID": "TC-3", "Amount": 30, "Notes": "Safe"},
            {"ID": "TC-4", "Amount": 40, "Notes": "Done"},
        ]
        r_ren_x = client.post(
            f"/templates/{xlsx_tpl_id}/render-export",
            headers=_hdr(tok),
            json={
                "project_id": proj,
                "title": "Formula Out",
                "variables": {"owner": "QA"},
                "rows": dangerous_rows,
            },
        )
        assert r_ren_x.status_code == 200, r_ren_x.text
        wb_out = openpyxl.load_workbook(io.BytesIO(r_ren_x.content), data_only=False)
        ws = wb_out["Details"]

        # CWE-1236 neutralized in data rows
        assert str(ws["A2"].value).startswith("'")
        assert str(ws["C2"].value).startswith("'")
        assert str(ws["A3"].value).startswith("'")
        assert str(ws["C3"].value).startswith("'")

        # Total row shifted to row 6 without breaking LOG10 or 'Summary Sheet'!
        total_row = None
        for r_idx in range(2, ws.max_row + 1):
            if ws.cell(r_idx, 1).value == "TOTAL":
                total_row = r_idx
                break
        assert total_row is not None and total_row >= 6, f"Expected TOTAL shifted >= 6, got {total_row}"
        c_formula = str(ws.cell(total_row, 3).value or "")
        assert "LOG10(" in c_formula, f"LOG10 corrupted: {c_formula!r}"
        assert "'Summary Sheet'!B5" in c_formula, f"Quoted sheet ref corrupted: {c_formula!r}"


def test_templates_idor_builtin_protection_and_wildcard_membership_bypass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj_a = "proj_tpl_idor_a"
        proj_b = "proj_tpl_idor_b"
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        collab = seed_account("collab_tpl", role_preset="developer", allowed_projects=proj_a)
        # User with allowed_projects="*" AND restricted doc_reader membership on proj_b
        wild_restricted = seed_account("wild_user", role_preset="developer", allowed_projects="*")
        upsert_project_membership("wild_user", proj_b, "doc_reader", granted_by="admin")

        tok_admin = login_session(client, admin["username"], admin["password"])
        tok_collab = login_session(client, collab["username"], collab["password"])
        tok_wild = login_session(client, wild_restricted["username"], wild_restricted["password"])

        # Find a builtin __global__ template
        builtin_row = db.fetchone(
            "SELECT id, template_key FROM document_templates WHERE project_id = '__global__' AND is_builtin = 1 LIMIT 1"
        )
        assert builtin_row is not None
        b_id = builtin_row["id"]
        b_key = builtin_row["template_key"]

        # Non-admin blocked 403 editing/deleting builtin & __global__ on /templates/*
        assert client.put(f"/templates/{b_id}", headers=_hdr(tok_collab), json={"title": "Hacked"}).status_code == 403
        assert client.delete(f"/templates/{b_id}", headers=_hdr(tok_collab)).status_code == 403
        assert client.post(
            "/templates",
            headers=_hdr(tok_collab),
            json={"project_id": "__global__", "template_key": "evil_glob", "title": "Evil", "markdown_template": "# X"},
        ).status_code == 403

        # Non-admin blocked 403 on legacy /dms/templates*
        assert client.post(
            "/dms/templates",
            headers=_hdr(tok_collab),
            json={"project_id": "__global__", "template_key": b_key, "title": "Hacked", "markdown_template": "# X"},
        ).status_code == 403
        assert client.put(
            f"/dms/templates/{b_key}",
            headers=_hdr(tok_collab),
            json={"project_id": "__global__", "template_key": b_key, "title": "Hacked", "markdown_template": "# X"},
        ).status_code == 403

        # Admin creates a template in proj_b
        r_b = client.post(
            "/templates",
            headers=_hdr(tok_admin),
            json={"project_id": proj_b, "template_key": "secret_b", "title": "Secret B", "markdown_template": "# B"},
        )
        assert r_b.status_code == 201
        tid_b = r_b.json()["template"]["id"]

        # collab_tpl (allowed_projects=proj_a, no membership on proj_b) omitting project_id:
        # All 5 routes targeting proj_b template must enforce re-authorization (403).
        assert client.get(f"/templates/{tid_b}", headers=_hdr(tok_collab)).status_code == 403
        assert client.put(f"/templates/{tid_b}", headers=_hdr(tok_collab), json={"title": "Tamper"}).status_code == 403
        assert client.delete(f"/templates/{tid_b}", headers=_hdr(tok_collab)).status_code == 403
        assert client.get(f"/templates/{tid_b}/download", headers=_hdr(tok_collab)).status_code == 403
        assert client.post(
            f"/templates/{tid_b}/render-export",
            headers=_hdr(tok_collab),
            json={"title": "Leak"},
        ).status_code == 403

        # wild_user (allowed_projects="*" + doc_reader on proj_b) omitting project_id:
        # Mutations + export/download blocked 403 (doc_reader lacks doc:write & export:download);
        # GET metadata allowed read-only (200) per DOC_READER_CAPABILITIES.
        assert client.get(f"/templates/{tid_b}", headers=_hdr(tok_wild)).status_code == 200
        assert client.put(f"/templates/{tid_b}", headers=_hdr(tok_wild), json={"title": "Tamper"}).status_code == 403
        assert client.delete(f"/templates/{tid_b}", headers=_hdr(tok_wild)).status_code == 403
        assert client.get(f"/templates/{tid_b}/download", headers=_hdr(tok_wild)).status_code == 403
        assert client.post(
            f"/templates/{tid_b}/render-export",
            headers=_hdr(tok_wild),
            json={"title": "Leak"},
        ).status_code == 403


def test_templates_missing_blob_on_disk_clean_error_no_path_leak(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tpl_dir, _ = _setup_blob_dirs(monkeypatch, tmp_path)

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj = "proj_tpl_missing_blob"

        r_up = client.post(
            "/templates/upload",
            headers=_hdr(tok),
            data={"project_id": proj, "template_key": "gone_blob", "title": "Gone Blob"},
            files={
                "file": (
                    "gone.docx",
                    _make_docx_bytes(["Body"]),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert r_up.status_code == 201
        tid = r_up.json()["template"]["id"]

        # Delete the backing blob file directly from disk
        raw_row = db.fetchone("SELECT file_storage_key FROM document_templates WHERE id = ?", (tid,))
        blob_path = tpl_dir / proj / raw_row["file_storage_key"]
        assert blob_path.is_file()
        blob_path.unlink()

        for method, path, kwargs in (
            ("GET", f"/templates/{tid}/download?project_id={proj}", {}),
            (
                "POST",
                f"/templates/{tid}/render-export",
                {"json": {"project_id": proj, "title": "Out"}},
            ),
        ):
            r = client.request(method, path, headers=_hdr(tok), **kwargs)
            assert str(tmp_path) not in r.text, f"Raw host OS path leaked in {path}: {r.text}"
            assert str(tpl_dir) not in r.text, f"Raw tpl_dir leaked in {path}: {r.text}"
            assert r.status_code in (404, 422), (
                f"Expected 404/422 when backing blob is missing on disk for {path}, "
                f"got {r.status_code}: {r.text}"
            )


def test_templates_concurrent_set_default_race(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        proj = "proj_tpl_race"

        ids: List[str] = []
        for i in range(6):
            r = client.post(
                "/templates",
                headers=_hdr(tok),
                json={
                    "project_id": proj,
                    "template_key": f"race_tpl_{i}",
                    "title": f"Race {i}",
                    "target_persona": "ba",
                    "category": "ba",
                    "doc_role": "spec",
                    "markdown_template": f"# Spec {i}",
                },
            )
            assert r.status_code == 201
            ids.append(r.json()["template"]["id"])

        barrier = threading.Barrier(len(ids))
        results: List[int] = []
        errors: List[str] = []
        lock = threading.Lock()

        def _worker(tid: str) -> None:
            try:
                barrier.wait(timeout=10)
                resp = client.post(
                    f"/templates/{tid}/set-default",
                    headers=_hdr(tok),
                    json={"project_id": proj, "target_persona": "ba", "doc_role": "spec"},
                )
                with lock:
                    results.append(resp.status_code)
            except Exception as exc:
                with lock:
                    errors.append(repr(exc))

        threads = [threading.Thread(target=_worker, args=(tid,)) for tid in ids]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

        assert not errors, errors
        assert all(code in (200, 409) for code in results), results
        assert results.count(200) >= 1

        listed = client.get(
            f"/templates?project_id={proj}&include_global=false&target_persona=ba&doc_role=spec",
            headers=_hdr(tok),
        )
        assert listed.status_code == 200
        defaults = [t for t in listed.json()["templates"] if t["is_default"] is True]
        assert len(defaults) == 1, f"Expected strictly 1 default, got {len(defaults)}"


# ===========================================================================
# SUBSYSTEM 14 — Migrations, Drop Isolation, Headers, Read-Only & Air-Gap UI
# ===========================================================================


def test_ops_double_run_migrations_schema_and_14_builtins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)

    with make_ges_client(monkeypatch, tmp_path) as (_client, _env):
        # Double-run idempotently
        db.run_migrations()
        db.run_migrations()

        mig_rows = db.fetchall("SELECT name FROM _migrations ORDER BY name")
        mig_names = {r["name"] for r in mig_rows}
        for prefix in [f"{i:03d}_" for i in range(1, 22)]:
            assert any(m.startswith(prefix) for m in mig_names), f"Missing migration {prefix}*"

        mp_cols = {r["name"] for r in db.fetchall("PRAGMA table_info(master_projects)")}
        assert "folder_mapping_json" in mp_cols

        dt_cols = {r["name"] for r in db.fetchall("PRAGMA table_info(document_templates)")}
        for col in EXPECTED_TEMPLATE_HUB_COLS:
            assert col in dt_cols, f"Missing document_templates column: {col}"

        builtins = db.fetchall(
            "SELECT template_key FROM document_templates WHERE project_id = '__global__' AND is_builtin = 1"
        )
        assert len(builtins) == 14, f"Expected 14 builtin templates, got {len(builtins)}"


def test_ops_drop_project_database_blob_isolation_and_jail(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tpl_dir, tr_dir = _setup_blob_dirs(monkeypatch, tmp_path)
    sentinel_dir = tmp_path / "outside_sentinel"
    sentinel_dir.mkdir(parents=True, exist_ok=True)
    sentinel_file = sentinel_dir / "keep.txt"
    sentinel_file.write_text("DO_NOT_DELETE", encoding="utf-8")

    with make_ges_client(monkeypatch, tmp_path) as (_client, _env):
        proj_a = "proj_drop_a"
        proj_b = "proj_drop_b"
        tenant_manager.ensure_project_database(proj_a)
        tenant_manager.ensure_project_database(proj_b)

        for root in (tpl_dir, tr_dir):
            (root / proj_a).mkdir(parents=True, exist_ok=True)
            (root / proj_a / "a.bin").write_bytes(b"A")
            (root / proj_b).mkdir(parents=True, exist_ok=True)
            (root / proj_b / "b.bin").write_bytes(b"B")

        tenant_manager.drop_project_database(proj_a)

        for root in (tpl_dir, tr_dir):
            assert not (root / proj_a).exists(), f"{root / proj_a} should be deleted"
            assert (root / proj_b / "b.bin").read_bytes() == b"B"
        assert sentinel_file.read_text(encoding="utf-8") == "DO_NOT_DELETE"

        # Path traversal attempt in drop_project_database must never escape jail
        tenant_manager.drop_project_database("../outside_sentinel")
        assert sentinel_file.read_text(encoding="utf-8") == "DO_NOT_DELETE"


def test_ops_blind_oauth_hdr_01_and_device_nonce_csp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)

    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_OAUTH_ALLOW_DEVICE_FLOW": "true"},
    ) as (client, _env):
        for path in ("/oauth/nonexistent", "/device/nonexistent"):
            r = client.get(path)
            assert r.status_code == 404, f"{path}: {r.status_code}"
            assert r.headers.get("x-content-type-options") == "nosniff", path
            assert r.headers.get("x-frame-options") == "DENY", path
            assert r.headers.get("referrer-policy"), path
            assert r.headers.get("content-security-policy"), path

        r_dev = client.get("/device")
        assert r_dev.status_code == 200
        csp = r_dev.headers.get("content-security-policy") or ""
        assert "'nonce-" in csp, csp
        assert r_dev.headers.get("referrer-policy") == "no-referrer"
        assert r_dev.headers.get("x-content-type-options") == "nosniff"
        assert r_dev.headers.get("x-frame-options") == "DENY"


def test_ops_pb_read_only_blocks_all_mutations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_blob_dirs(monkeypatch, tmp_path)
    _reset_translate_limiter()

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        proj = "proj_ro"
        admin = seed_account("admin", role_preset="admin", allowed_projects="*")
        tok = login_session(client, admin["username"], admin["password"])
        tenant_manager.ensure_project_database(proj)

        # Pre-create resources before enabling read-only mode
        r_tpl = client.post(
            "/templates",
            headers=_hdr(tok),
            json={"project_id": proj, "template_key": "ro_tpl", "title": "RO", "markdown_template": "# RO"},
        )
        assert r_tpl.status_code == 201
        tid = r_tpl.json()["template"]["id"]

        r_gl = client.post(
            "/translate/glossary",
            headers=_hdr(tok),
            json={"project_id": proj, "source_term": "ro_src", "target_term": "ro_tgt"},
        )
        assert r_gl.status_code == 201
        gid = r_gl.json()["term"]["id"]

        monkeypatch.setenv("PB_READ_ONLY", "true")

        checks = [
            ("POST", "/templates", {"json": {"project_id": proj, "template_key": "x", "title": "X", "markdown_template": "# X"}}),
            ("PUT", f"/templates/{tid}", {"json": {"project_id": proj, "title": "Edit"}}),
            ("DELETE", f"/templates/{tid}?project_id={proj}", {}),
            ("POST", "/translate/glossary", {"json": {"project_id": proj, "source_term": "a", "target_term": "b"}}),
            ("PUT", f"/translate/glossary/{gid}", {"json": {"project_id": proj, "target_term": "c"}}),
            ("DELETE", f"/translate/glossary/{gid}?project_id={proj}", {}),
            ("POST", "/translate/batch", {"data": {"project_id": proj}, "files": [("files", ("a.txt", b"hi", "text/plain"))]}),
            ("POST", "/qa/testcase-sets", {"json": {"project_id": proj, "title": "Set", "author_member": "qa", "testcases": []}}),
            ("PUT", "/sources/doc-build/folder-settings", {"json": {"project_id": proj, "strict_fixed_doc_folders": False}}),
        ]
        for method, path, kwargs in checks:
            r = client.request(method, path, headers=_hdr(tok), **kwargs)
            assert r.status_code == 403, f"PB_READ_ONLY failed to block {method} {path}: {r.status_code} {r.text}"


def test_ops_airgap_ui_hygiene_all_35_js_css_and_html() -> None:
    app_js = STATIC_ROOT / "app.js"
    module_js_files = sorted(MODULES_ROOT.glob("*.js"))
    all_js_files = [app_js] + module_js_files
    assert len(all_js_files) == 35, f"Expected 35 JS files (app.js + 34 modules), got {len(all_js_files)}"

    node_bin = shutil.which("node")
    assert node_bin is not None, "node binary is required for JS syntax checks"
    for js_file in all_js_files:
        proc = subprocess.run(
            [node_bin, "--check", str(js_file)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 0, f"node --check failed on {js_file.name}: {proc.stderr}"

    inline_handler_re = re.compile(
        r"\bon(?:click|change|input|submit|load|error|mouseover|mouseout|keydown|keyup|focus|blur|dblclick|contextmenu)\s*=",
        re.IGNORECASE,
    )
    cdn_url_re = re.compile(
        r"""(?:src|href)\s*=\s*["']https?://|url\(\s*["']?https?://|@import\s+["']https?://""",
        re.IGNORECASE,
    )

    index_html = (STATIC_ROOT / "index.html").read_text(encoding="utf-8")
    assert not inline_handler_re.search(index_html), "Inline on*= event handler found in index.html"
    assert not cdn_url_re.search(index_html), "External CDN URL found in index.html"

    for js_file in all_js_files:
        txt = js_file.read_text(encoding="utf-8")
        for m in inline_handler_re.finditer(txt):
            line_no = txt[: m.start()].count("\n") + 1
            line = txt.splitlines()[line_no - 1]
            if "<" in line and ">" in line:
                pytest.fail(f"Inline on*= handler in {js_file.name}:{line_no}: {line.strip()[:120]}")
        for m in cdn_url_re.finditer(txt):
            line_no = txt[: m.start()].count("\n") + 1
            line = txt.splitlines()[line_no - 1]
            pytest.fail(f"External CDN URL in {js_file.name}:{line_no}: {line.strip()[:120]}")

    style_css = (STATIC_ROOT / "style.css").read_text(encoding="utf-8")
    assert not cdn_url_re.search(style_css), "External CDN URL found in style.css"
    assert "@keyframes" not in style_css, "Found @keyframes in style.css"
    assert style_css.count("{") == style_css.count("}"), (
        f"Unbalanced braces in style.css: {{={style_css.count('{')} }}={style_css.count('}')}"
    )

    for dead_tab in RETIRED_DEAD_TABS:
        assert f'id="{dead_tab}"' not in index_html, f"Dead legacy tab ID '{dead_tab}' in index.html"
    data_tabs = re.findall(r'data-tab="([^"]+)"', index_html)
    assert len(data_tabs) > 0
    for tab_id in data_tabs:
        assert f'id="{tab_id}"' in index_html, f"Tab target id='{tab_id}' missing from index.html"


def test_ops_live_8090_read_only_probe_if_reachable() -> None:
    """Read-only live smoke probe against http://127.0.0.1:8090 if running."""
    base = "http://127.0.0.1:8090"
    try:
        with urllib.request.urlopen(f"{base}/health", timeout=3) as resp:
            assert resp.status == 200
            body = json.loads(resp.read().decode("utf-8"))
            assert body.get("status") == "ok"
            assert resp.headers.get("x-content-type-options") == "nosniff"
            assert resp.headers.get("x-frame-options") == "DENY"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        pytest.skip(f"Live server on {base} not reachable: {exc}")

    with urllib.request.urlopen(f"{base}/openapi.json", timeout=15) as resp:
        assert resp.status == 200
        spec = json.loads(resp.read().decode("utf-8"))
        paths = spec.get("paths") or {}
        assert "/translate" in paths
        assert "/templates" in paths

    for missing_path in ("/oauth/nonexistent", "/device/nonexistent"):
        try:
            urllib.request.urlopen(f"{base}{missing_path}", timeout=5)
            pytest.fail(f"Expected 404 from {missing_path}")
        except urllib.error.HTTPError as err:
            assert err.code == 404
            assert err.headers.get("x-content-type-options") == "nosniff"
            assert err.headers.get("x-frame-options") == "DENY"
            assert err.headers.get("referrer-policy")
            assert err.headers.get("content-security-policy")
