"""Comprehensive boundary, out-of-bounds, stress, concurrency, security, and
QC boundary rulebook integration tests (`TEST-BOUNDARY-AND-STRESS`).

Covers:
1. Exact N vs N+1 bounds (`B1`):
   - Translation text length (`MAX_TEXT_CHARS` = 200,000 vs 200,001).
   - QC Testcase Set count (`MAX_SET_TESTCASES` = 2,000 vs 2,001).
   - QC Compare source count (`MAX_COMPARE_SOURCES` = 20 vs 21 and 1).
   - Glossary CSV import row count (`MAX_GLOSSARY_IMPORT_ROWS` = 5,000 vs 5,001).
   - `similarity_threshold` bounds (`0.01`, `1.0` vs `0.0`, `-0.5`, `1.01`, `NaN`, `Inf`, `-Inf`).
2. Large payload & exact byte-cap stress (`B1` / `B4`):
   - 4 MiB valid `.md` upload under 5 MiB cap (`201`) vs `5 MiB + 1` rejected (`400`).
   - 500-row `.xlsx` QC testcase parse + 2-member compare + multi-sheet export (< 10s)
     with CWE-1236 neutralization verified on injected cells.
3. True concurrency & race-condition stress (`B7`):
   - 8 concurrent threads calling `template_hub.set_default_template(...)` on 4 templates.
   - 6 concurrent threads patching 6 distinct conflict clusters via `apply_comparison_resolutions`.
   - 5 concurrent threads calling `merge_comparison_golden_suite(..., push_to_cycle_id=...)`.
4. Hardened security boundaries (`BLIND-OAUTH-HDR-01`, `SEC-P123-07`, `SEC-P123-08`):
   - 404 probes on `/oauth/*` & `/device/*` return all 4 security headers; valid `/device`
     preserves stricter `nonce-` CSP and `Referrer-Policy: no-referrer`.
   - `sanitize_spreadsheet_cell` neutralization edge cases & no double-quoting.
   - PDF fail-closed validation (truncated, garbage tail, encrypted vs valid 1-page PDF).
   - `PB_QA_LLM_RATE_LIMIT=2` returns `429` + `Retry-After` on 3rd LLM call, while
     `use_llm=False` stays unblocked.
5. QC Boundary Generation Rulebook integration (`B1..B8` & Sanity Validator Rule 6):
   - `GET /qa/generation-rules` contract & RBAC (`401` unauth, `403` client).
   - Spy-LLM prompt injection verification for `include_boundary_rules=True/False`.
   - Deterministic offline heuristic (`use_llm=False`) `rule:B*` coverage.
   - Sanity Validator Rule 6 (`missing_boundary_or_negative_coverage`).
"""

from __future__ import annotations

import io
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import openpyxl
import pypdf
import pytest
from fastapi import HTTPException

from projectbrain.core.db import db
from projectbrain.graphify_engine import qc_compare, qc_uat, template_hub, translator
from projectbrain.server import security_guards as sg
from projectbrain.server.routes import qa_uat as qa_uat_routes
from projectbrain.server.routes import translate as translate_routes

from tests.ges_helpers import login_session, make_ges_client, make_ges_env, seed_account


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_valid_pdf_bytes(*, pages: int = 1, password: str | None = None) -> bytes:
    writer = pypdf.PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    if password is not None:
        writer.encrypt(password)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_xlsx_bytes(rows: Sequence[Sequence[Any]], *, sheet_name: str = "TestCases") -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    for row in rows:
        ws.append(list(row))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _auth_headers(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _seed_qc_and_login(client: Any, username: str = "qc_boundary", project_id: str = "proj_boundary") -> Dict[str, str]:
    seed_account(
        username,
        role_preset="qc",
        allowed_projects=[project_id],
        primary_project_id=project_id,
    )
    tok = login_session(client, username)
    return _auth_headers(tok)


def _inline_pair(threshold_tag: str = "base") -> List[Dict[str, Any]]:
    return [
        {
            "author_member": "alice",
            "label": "Alice",
            "testcases": [
                {
                    "case_id": "TC-01",
                    "title": f"User login {threshold_tag}",
                    "steps": ["Open login page", "Submit valid credentials"],
                    "expected_result": "HTTP 200 dashboard loads",
                    "priority": "P0",
                }
            ],
        },
        {
            "author_member": "bob",
            "label": "Bob",
            "testcases": [
                {
                    "case_id": "TC-01",
                    "title": f"User login {threshold_tag}",
                    "steps": ["Open login page", "Submit valid credentials"],
                    "expected_result": "HTTP 200 dashboard loads",
                    "priority": "P0",
                }
            ],
        },
    ]


def _make_n_inline_sources(count: int) -> List[Dict[str, Any]]:
    return [
        {
            "author_member": f"member_{i:02d}",
            "label": f"Member {i:02d}",
            "testcases": [
                {
                    "case_id": "TC-01",
                    "title": "Verify checkout flow",
                    "steps": ["Add item", "Confirm payment"],
                    "expected_result": "Order confirmed",
                    "priority": "P1",
                }
            ],
        }
        for i in range(count)
    ]


@pytest.fixture(autouse=True)
def _reset_qa_rate_limiter_after_test():
    qa_uat_routes._qa_llm_rate_limiter.reset()
    try:
        yield
    finally:
        qa_uat_routes._qa_llm_rate_limiter.reset()


# ---------------------------------------------------------------------------
# 1. Exact N vs N+1 Bounds (B1)
# ---------------------------------------------------------------------------


def test_b1_translation_text_length_exact_n_vs_n_plus_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert translator.MAX_TEXT_CHARS == 200_000

    async def _offline_caller(*_args: Any, **_kwargs: Any):
        return None, None, "", ""

    monkeypatch.setattr(translate_routes, "_resolve_translation_llm_caller", _offline_caller)

    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        headers = _seed_qc_and_login(client, project_id="proj_tr_bounds")
        exact_text = "a" * translator.MAX_TEXT_CHARS
        over_text = "a" * (translator.MAX_TEXT_CHARS + 1)

        resp_ok = client.post(
            "/translate",
            headers=headers,
            json={
                "project_id": "proj_tr_bounds",
                "text": exact_text,
                "source_lang": "en",
                "target_lang": "vi",
                "use_glossary": False,
                "save_job": False,
            },
        )
        assert resp_ok.status_code == 200, resp_ok.text[:300]
        body_ok = resp_ok.json()
        assert body_ok.get("translated_text") is not None

        resp_over = client.post(
            "/translate",
            headers=headers,
            json={
                "project_id": "proj_tr_bounds",
                "text": over_text,
                "source_lang": "en",
                "target_lang": "vi",
                "use_glossary": False,
                "save_job": False,
            },
        )
        assert resp_over.status_code == 400, resp_over.text[:300]


def test_b1_qc_testcase_set_count_exact_n_vs_n_plus_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert qc_compare.MAX_SET_TESTCASES == 2000

    def _build_cases(n: int) -> List[Dict[str, Any]]:
        return [
            {
                "case_id": f"TC-{i:04d}",
                "title": f"Boundary case {i}",
                "expected_result": "OK",
                "priority": "P2",
            }
            for i in range(1, n + 1)
        ]

    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        headers = _seed_qc_and_login(client, project_id="proj_tc_bounds")

        resp_exact = client.post(
            "/qa/testcase-sets",
            headers=headers,
            json={
                "project_id": "proj_tc_bounds",
                "title": "Exact 2000 Set",
                "author_member": "alice",
                "testcases": _build_cases(qc_compare.MAX_SET_TESTCASES),
            },
        )
        assert resp_exact.status_code == 201, resp_exact.text[:300]
        assert resp_exact.json()["testcase_count"] == qc_compare.MAX_SET_TESTCASES

        resp_over = client.post(
            "/qa/testcase-sets",
            headers=headers,
            json={
                "project_id": "proj_tc_bounds",
                "title": "Over 2001 Set",
                "author_member": "alice",
                "testcases": _build_cases(qc_compare.MAX_SET_TESTCASES + 1),
            },
        )
        assert resp_over.status_code == 400, resp_over.text[:300]


def test_b1_qc_compare_source_count_exact_boundaries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert qc_compare.MAX_COMPARE_SOURCES == 20

    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        headers = _seed_qc_and_login(client, project_id="proj_cmp_bounds")

        resp_20 = client.post(
            "/qa/compare",
            headers=headers,
            json={
                "project_id": "proj_cmp_bounds",
                "title": "Exact 20 sources",
                "inline_sources": _make_n_inline_sources(qc_compare.MAX_COMPARE_SOURCES),
            },
        )
        assert resp_20.status_code == 201, resp_20.text[:300]

        resp_21 = client.post(
            "/qa/compare",
            headers=headers,
            json={
                "project_id": "proj_cmp_bounds",
                "title": "Too many 21 sources",
                "inline_sources": _make_n_inline_sources(qc_compare.MAX_COMPARE_SOURCES + 1),
            },
        )
        assert resp_21.status_code == 400, resp_21.text[:300]

        resp_1 = client.post(
            "/qa/compare",
            headers=headers,
            json={
                "project_id": "proj_cmp_bounds",
                "title": "Too few 1 source",
                "inline_sources": _make_n_inline_sources(1),
            },
        )
        assert resp_1.status_code == 400, resp_1.text[:300]


def test_b1_glossary_csv_import_exact_n_vs_n_plus_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert translator.MAX_GLOSSARY_IMPORT_ROWS == 5000

    def _build_csv(row_count: int) -> bytes:
        lines = ["source_term,target_term,source_lang,target_lang,do_not_translate"]
        lines.extend(f"term_{i},thuat_ngu_{i},en,vi,0" for i in range(row_count))
        return ("\n".join(lines) + "\n").encode("utf-8")

    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        headers = _seed_qc_and_login(client, project_id="proj_gloss_bounds")

        resp_exact = client.post(
            "/translate/glossary/import",
            headers=headers,
            data={"project_id": "proj_gloss_bounds"},
            files={
                "file": (
                    "glossary_5000.csv",
                    _build_csv(translator.MAX_GLOSSARY_IMPORT_ROWS),
                    "text/csv",
                )
            },
        )
        assert resp_exact.status_code == 200, resp_exact.text[:300]
        assert resp_exact.json()["imported_count"] == translator.MAX_GLOSSARY_IMPORT_ROWS

        resp_over = client.post(
            "/translate/glossary/import",
            headers=headers,
            data={"project_id": "proj_gloss_bounds"},
            files={
                "file": (
                    "glossary_5001.csv",
                    _build_csv(translator.MAX_GLOSSARY_IMPORT_ROWS + 1),
                    "text/csv",
                )
            },
        )
        assert resp_over.status_code == 400, resp_over.text[:300]


def test_b1_similarity_threshold_exact_and_non_finite_bounds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        headers = _seed_qc_and_login(client, project_id="proj_sim_bounds")
        sources = _inline_pair("sim")

        for valid_val in (0.01, 1.0):
            resp = client.post(
                "/qa/compare",
                headers=headers,
                json={
                    "project_id": "proj_sim_bounds",
                    "title": f"Valid sim {valid_val}",
                    "inline_sources": sources,
                    "similarity_threshold": valid_val,
                },
            )
            assert resp.status_code == 201, f"Expected 201 for {valid_val}, got {resp.status_code}: {resp.text}"

        for bad_val in (0.0, -0.5, 1.01):
            resp = client.post(
                "/qa/compare",
                headers=headers,
                json={
                    "project_id": "proj_sim_bounds",
                    "title": f"Invalid sim {bad_val}",
                    "inline_sources": sources,
                    "similarity_threshold": bad_val,
                },
            )
            assert resp.status_code == 400, f"Expected 400 for {bad_val}, got {resp.status_code}: {resp.text}"

        # Non-finite JSON tokens (`NaN`, `Infinity`, `-Infinity`) via raw JSON body
        for raw_token in ("NaN", "Infinity", "-Infinity"):
            raw_payload = (
                '{"project_id":"proj_sim_bounds","title":"Non-finite",'
                f'"similarity_threshold":{raw_token},'
                f'"inline_sources":{json.dumps(sources)}}}'
            )
            resp = client.post(
                "/qa/compare",
                headers={**headers, "Content-Type": "application/json"},
                content=raw_payload.encode("utf-8"),
            )
            assert resp.status_code == 400, f"Expected 400 for {raw_token}, got {resp.status_code}: {resp.text}"

        # Direct engine-level verification for Python floats
        for bad_float in (0.0, -0.5, 1.01, float("nan"), float("inf"), float("-inf")):
            with pytest.raises(qc_compare.QcCompareValidationError) as exc_info:
                qc_compare.compare_testcase_sources(sources, similarity_threshold=bad_float)
            assert exc_info.value.status_code == 400


# ---------------------------------------------------------------------------
# 2. Large Payload & Exact Byte-Cap Stress (B1 / B4)
# ---------------------------------------------------------------------------


def test_b1_b4_large_markdown_upload_4mib_and_byte_cap_plus_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PB_COMPARE_MAX_MB", "5")
    monkeypatch.setenv("PB_MAX_UPLOAD_MB", "50")
    max_bytes = 5 * 1024 * 1024
    assert qc_compare._get_max_compare_bytes() == max_bytes

    def _build_md_of_size(target_bytes: int) -> bytes:
        header = (
            "| ID | Title | Steps | Expected Result | Priority | Notes |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| TC-001 | Large markdown upload check | Submit payload | HTTP 201 | P1 | "
        )
        trailer = " |\n"
        pad_len = target_bytes - len(header.encode("utf-8")) - len(trailer.encode("utf-8"))
        assert pad_len > 0
        return (header + ("x" * pad_len) + trailer).encode("utf-8")

    md_4mib = _build_md_of_size(4 * 1024 * 1024)
    md_over = _build_md_of_size(max_bytes + 1)

    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        headers = _seed_qc_and_login(client, project_id="proj_big_md")

        resp_ok = client.post(
            "/qa/testcase-sets/upload",
            headers=headers,
            data={"project_id": "proj_big_md", "author_member": "alice", "title": "4 MiB MD"},
            files={"file": ("large_4mib.md", md_4mib, "text/markdown")},
        )
        assert resp_ok.status_code == 201, resp_ok.text[:300]
        assert resp_ok.json()["set"]["testcase_count"] >= 1

        resp_over = client.post(
            "/qa/testcase-sets/upload",
            headers=headers,
            data={"project_id": "proj_big_md", "author_member": "alice", "title": "Over 5 MiB MD"},
            files={"file": ("over_5mib.md", md_over, "text/markdown")},
        )
        assert resp_over.status_code == 400, resp_over.text[:300]


def test_b1_b5_500_row_xlsx_parse_compare_export_latency_and_cwe1236() -> None:
    hdr = ["TC ID", "Title", "Steps", "Expected Result", "Priority", "Notes"]
    payload_formulas = [
        "=CMD|' /C calc'!A0",
        "+1+1",
        "\n=1+1",
        "\u00a0+1+1",
        "\ufeff@SUM(1,2)",
        "|calc",
        "\uff1d1+1",
        "  \u200b\uff1dCMD",
    ]
    rows_a: List[List[Any]] = [hdr]
    rows_b: List[List[Any]] = [hdr]
    for i in range(1, 501):
        injected_note = payload_formulas[(i - 1) % len(payload_formulas)] if i <= 8 else f"Note A {i}"
        rows_a.append([
            f"TC-{i:04d}",
            f"Checkout scenario {i}",
            f"Open page {i}; Click submit",
            f"Expected OK {i}",
            "P1" if i % 2 == 0 else "P2",
            injected_note,
        ])
        rows_b.append([
            f"TC-{i:04d}",
            f"Checkout scenario {i}",
            f"Open page {i}; Click submit",
            f"Expected OK {i}" if i > 10 else f"Expected ALT {i}",
            "P1" if i % 2 == 0 else "P2",
            f"Note B {i}",
        ])

    xlsx_a = _make_xlsx_bytes(rows_a)
    xlsx_b = _make_xlsx_bytes(rows_b)

    t0 = time.monotonic()
    items_a, hmap_a, _ = qc_compare.parse_testcase_file("alice_500.xlsx", xlsx_a, author_member="alice")
    items_b, hmap_b, _ = qc_compare.parse_testcase_file("bob_500.xlsx", xlsx_b, author_member="bob")
    assert len(items_a) == 500
    assert len(items_b) == 500
    assert "title" in hmap_a.values() and "title" in hmap_b.values()

    cmp_res = qc_compare.compare_testcase_sources(
        [
            {"author_member": "alice", "label": "Alice 500", "testcases": items_a},
            {"author_member": "bob", "label": "Bob 500", "testcases": items_b},
        ],
        similarity_threshold=0.80,
    )
    assert cmp_res["summary_metrics"]["conflict_count"] >= 10
    assert cmp_res["summary_metrics"]["consensus_count"] >= 480

    export_bytes = qc_compare.export_comparison_xlsx(
        {**cmp_res, "project_id": "proj_stress", "title": "500 Row Compare"}
    )
    elapsed = time.monotonic() - t0
    assert elapsed < 10.0, f"500-row parse+compare+export took {elapsed:.2f}s (>= 10s)"

    wb = openpyxl.load_workbook(io.BytesIO(export_bytes), data_only=False)
    assert len(wb.sheetnames) >= 2
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        for row in ws.iter_rows(values_only=True):
            for val in row:
                if not isinstance(val, str) or not val or val[0] == "'":
                    continue
                stripped = val.lstrip(" \t\r\n\u00a0\u200b\ufeff")
                assert not stripped.startswith(("=", "+", "-", "@", "|", "\uff1d")), (
                    f"Unneutralized formula cell in sheet '{sheet_name}': {val!r}"
                )


# ---------------------------------------------------------------------------
# 3. True Concurrency & Race-Condition Stress (B7)
# ---------------------------------------------------------------------------


def test_b7_concurrent_set_default_template_single_winner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    make_ges_env(monkeypatch, tmp_path, local_only=True)
    monkeypatch.setenv("PB_TEMPLATES_DIR", str(tmp_path / "tpl_blobs"))
    proj = "proj_race_tpl"

    try:
        tpl_ids: List[str] = []
        for idx in range(4):
            tpl, _warns = template_hub.upload_template_file(
                proj,
                f"race_{idx}.md",
                f"# Template {idx}\n{{{{title}}}}\n".encode("utf-8"),
                title=f"Race Template {idx}",
                template_key=f"race_tpl_{idx}",
                target_persona="qc",
                category="qc",
                doc_role="test_plan",
                actor_username="seeder",
                actor_role="collaborator",
            )
            tpl_ids.append(tpl["id"])

        barrier = threading.Barrier(8)

        def _worker(worker_idx: int) -> str:
            target_id = tpl_ids[worker_idx % len(tpl_ids)]
            barrier.wait(timeout=10.0)
            res = template_hub.set_default_template(
                target_id,
                proj,
                target_persona="qc",
                doc_role="test_plan",
                actor_username=f"worker_{worker_idx}",
                actor_role="collaborator",
            )
            return str(res.get("id") or "")

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(_worker, i) for i in range(8)]
            results = [f.result(timeout=30.0) for f in futures]

        assert len(results) == 8
        assert all(r in tpl_ids for r in results)

        rows = db.fetchall(
            "SELECT id, is_default FROM document_templates "
            "WHERE project_id = ? AND target_persona = ? AND doc_role = ?",
            (proj, "qc", "test_plan"),
        )
        defaults = [r for r in rows if int(r.get("is_default") or 0) == 1]
        assert len(defaults) == 1, f"Expected exactly 1 default template (INV-DB-04), got {defaults!r}"
    finally:
        if db.conn is not None:
            db.conn.close()
            db.conn = None


def test_b7_concurrent_apply_comparison_resolutions_zero_lost_updates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    make_ges_env(monkeypatch, tmp_path, local_only=True)
    proj = "proj_race_res"

    try:
        alice_cases = [
            {
                "case_id": f"TC-{i:02d}",
                "title": f"Payment rule {i} validation",
                "steps": [f"Step A {i}"],
                "expected_result": f"Approve amount {i * 100}",
                "priority": "P1",
            }
            for i in range(1, 7)
        ]
        bob_cases = [
            {
                "case_id": f"TC-{i:02d}",
                "title": f"Payment rule {i} validation",
                "steps": [f"Step B {i}"],
                "expected_result": f"Reject amount {i * 100} with 400",
                "priority": "P0",
            }
            for i in range(1, 7)
        ]

        cmp_res = qc_compare.compare_testcase_sources(
            [
                {"author_member": "alice", "label": "Alice", "testcases": alice_cases},
                {"author_member": "bob", "label": "Bob", "testcases": bob_cases},
            ]
        )
        saved = qc_compare.save_comparison(
            proj, cmp_res, title="Concurrent Resolution Race", created_by="seeder"
        )
        comp_id = saved["id"]
        conflicts = [c for c in saved["clusters"] if c.get("classification") == "conflict"]
        assert len(conflicts) == 6, f"Expected 6 conflict clusters, got {len(conflicts)}"

        barrier = threading.Barrier(6)

        def _patch_one(idx: int) -> Dict[str, Any]:
            cluster = conflicts[idx]
            cid = str(cluster["cluster_id"])
            chosen = str(cluster["members"][idx % len(cluster["members"])])
            barrier.wait(timeout=10.0)
            return qc_compare.apply_comparison_resolutions(
                proj,
                comp_id,
                [
                    {
                        "cluster_id": cid,
                        "action": "keep_member",
                        "chosen_member": chosen,
                        "note": f"resolved-by-worker-{idx}",
                    }
                ],
                actor_username=f"qc_{idx}",
            )

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(_patch_one, i) for i in range(6)]
            _ = [f.result(timeout=30.0) for f in futures]

        latest = qc_compare.get_comparison(proj, comp_id)
        persisted = latest.get("resolutions") or {}
        assert len(persisted) == 6, f"Lost resolution updates detected! Persisted: {list(persisted.keys())}"
        for idx, cluster in enumerate(conflicts):
            cid = str(cluster["cluster_id"])
            assert cid in persisted
            assert persisted[cid]["note"] == f"resolved-by-worker-{idx}"
    finally:
        if db.conn is not None:
            db.conn.close()
            db.conn = None


def test_b7_concurrent_merge_comparison_golden_suite_idempotent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    make_ges_env(monkeypatch, tmp_path, local_only=True)
    proj = "proj_race_merge"

    try:
        alice_cases = [
            {"case_id": "TC-01", "title": "Login succeeds", "expected_result": "200 OK", "priority": "P0"},
            {"case_id": "TC-02", "title": "Logout clears cookie", "expected_result": "Cookie cleared", "priority": "P1"},
            {"case_id": "TC-03", "title": "MFA timeout check", "expected_result": "401 timeout", "priority": "P1"},
        ]
        bob_cases = [
            {"case_id": "TC-01", "title": "Login succeeds", "expected_result": "200 OK", "priority": "P0"},
            {"case_id": "TC-02", "title": "Logout clears cookie", "expected_result": "Redirect /login", "priority": "P0"},
            {"case_id": "TC-04", "title": "Export CSV audit log", "expected_result": "CSV downloaded", "priority": "P2"},
        ]
        cmp_res = qc_compare.compare_testcase_sources(
            [
                {"author_member": "alice", "label": "Alice", "testcases": alice_cases},
                {"author_member": "bob", "label": "Bob", "testcases": bob_cases},
            ]
        )
        saved = qc_compare.save_comparison(
            proj, cmp_res, title="Concurrent Merge Race", created_by="seeder"
        )
        comp_id = saved["id"]
        cycle = qc_uat.create_uat_cycle(proj, "Concurrent Merge Target Cycle", actor_username="seeder")

        barrier = threading.Barrier(5)

        def _merge_one(worker_idx: int) -> Dict[str, Any]:
            barrier.wait(timeout=10.0)
            return qc_compare.merge_comparison_golden_suite(
                proj,
                comp_id,
                merged_title="Golden Concurrent Suite",
                push_to_cycle_id=cycle["id"],
                actor_username=f"merger_{worker_idx}",
            )

        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = [pool.submit(_merge_one, i) for i in range(5)]
            results = [f.result(timeout=30.0) for f in futures]

        merged_set_ids = {r["merged_set_id"] for r in results}
        assert len(merged_set_ids) == 1, f"Multiple merged_set_ids created: {merged_set_ids}"

        all_sets = qc_compare.list_testcase_sets(proj, source_type="merged_golden")
        assert len(all_sets) == 1, f"Expected exactly 1 merged_golden set, got {len(all_sets)}"

        expected_count = results[0]["merged_count"]
        execs = qc_uat.list_uat_executions(proj, cycle["id"])
        intent_ids = [str(e.get("test_intent_id") or "") for e in execs]
        assert len(execs) == expected_count, (
            f"Duplicate UAT executions created under concurrent merge! "
            f"Expected {expected_count}, got {len(execs)} (intents={intent_ids})"
        )
        assert len(set(intent_ids)) == len(intent_ids)
    finally:
        if db.conn is not None:
            db.conn.close()
            db.conn = None


# ---------------------------------------------------------------------------
# 4. Hardened Security Boundaries (BLIND-OAUTH-HDR-01, SEC-P123-07, SEC-P123-08)
# ---------------------------------------------------------------------------


def test_blind_oauth_hdr_01_security_headers_on_404_and_device_200(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with make_ges_client(
        monkeypatch,
        tmp_path,
        local_only=True,
        extra_env={"PB_OAUTH_ALLOW_DEVICE_FLOW": "true"},
    ) as (client, _):
        for path in ("/oauth/nonexistent-boundary-probe", "/device/nonexistent-boundary-probe"):
            resp = client.get(path)
            assert resp.status_code == 404, f"Expected 404 for {path}, got {resp.status_code}"
            assert resp.headers.get("x-content-type-options") == "nosniff"
            assert resp.headers.get("x-frame-options") == "DENY"
            assert bool(resp.headers.get("referrer-policy"))
            assert bool(resp.headers.get("content-security-policy"))

        dev_resp = client.get("/device")
        assert dev_resp.status_code == 200, dev_resp.text[:300]
        assert dev_resp.headers.get("x-content-type-options") == "nosniff"
        assert dev_resp.headers.get("x-frame-options") == "DENY"
        assert dev_resp.headers.get("referrer-policy") == "no-referrer"
        csp = dev_resp.headers.get("content-security-policy") or ""
        assert "nonce-" in csp, f"Expected nonce- CSP on /device, got {csp!r}"


@pytest.mark.parametrize(
    "payload",
    [
        "   =CMD|' /C calc'!A0",
        "\n=1+1",
        "\u00a0+1+1",
        "\ufeff@SUM(1,2)",
        "|calc",
        "\uff1d1+1",
        "  \u200b\uff1dCMD",
    ],
)
def test_sec_p123_08_spreadsheet_formula_neutralization(payload: str) -> None:
    sanitized = sg.sanitize_spreadsheet_cell(payload)
    assert sanitized == "'" + payload


def test_sec_p123_08_spreadsheet_neutralization_preserves_safe_and_already_quoted() -> None:
    assert sg.sanitize_spreadsheet_cell("'=safe") == "'=safe"
    assert sg.sanitize_spreadsheet_cell("Regular test title") == "Regular test title"
    assert sg.sanitize_spreadsheet_cell("Tiếng Việt hợp lệ 123") == "Tiếng Việt hợp lệ 123"
    assert sg.sanitize_spreadsheet_cell("") == ""
    assert sg.sanitize_spreadsheet_cell(42) == 42


def test_sec_p123_08_pdf_upload_fail_closed() -> None:
    valid_pdf = _make_valid_pdf_bytes(pages=1)
    assert sg.validate_upload_bytes("valid.pdf", valid_pdf) == ".pdf"

    bad_pdfs = [
        ("truncated.pdf", b"%PDF-1.4\n%%EOF"),
        ("garbage_tail.pdf", b"%PDF-1.4\nnot-real-pdf-objects-\xde\xad\xbe\xef"),
        ("encrypted.pdf", _make_valid_pdf_bytes(pages=1, password="pw")),
    ]
    for fname, blob in bad_pdfs:
        with pytest.raises(HTTPException) as exc_info:
            sg.validate_upload_bytes(fname, blob)
        assert exc_info.value.status_code == 400
        assert isinstance(exc_info.value.detail, dict)
        assert exc_info.value.detail.get("error") == "invalid_pdf_structure"


def test_sec_p123_07_qa_llm_rate_limiter_enforces_429_and_spares_offline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PB_QA_LLM_RATE_LIMIT", "2")
    qa_uat_routes._qa_llm_rate_limiter.reset()

    async def _stub_resolve_llm() -> Tuple[Any, str]:
        async def _caller(_prompt: str) -> str:
            return json.dumps(
                {
                    "testcases": [
                        {
                            "intent_id": "TC-LLM-01",
                            "title": "Boundary test for N+1 limit",
                            "priority": "P1",
                            "category": "boundary",
                            "steps": ["Send N+1 payload"],
                            "expected_result": "Rejected with HTTP 400",
                        }
                    ]
                }
            )

        return _caller, "spy_llm"

    monkeypatch.setattr(qa_uat_routes, "_resolve_qa_llm_caller", _stub_resolve_llm)

    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        headers = _seed_qc_and_login(client, project_id="proj_qa_rl")

        # Call 1: suggest-testcases-from-diff (use_llm=True) -> 200
        r1 = client.post(
            "/qa/suggest-testcases-from-diff",
            headers=headers,
            json={
                "project_id": "proj_qa_rl",
                "raw_diff": "## Upload Spec\n- Must reject files > 5 MB.\n",
                "use_llm": True,
            },
        )
        assert r1.status_code == 200, r1.text[:300]

        # Call 2: generate-testcases (use_llm=True) -> 200
        r2 = client.post(
            "/qa/generate-testcases",
            headers=headers,
            json={
                "project_id": "proj_qa_rl",
                "prompt": "Validate file upload limit of 5 MB",
                "include_source_code": False,
                "use_llm": True,
            },
        )
        assert r2.status_code == 200, r2.text[:300]

        # Call 3: exceeds limit=2 -> 429 + Retry-After
        r3 = client.post(
            "/qa/generate-testcases",
            headers=headers,
            json={
                "project_id": "proj_qa_rl",
                "prompt": "Validate file upload limit again",
                "include_source_code": False,
                "use_llm": True,
            },
        )
        assert r3.status_code == 429, r3.text[:300]
        assert int(r3.headers.get("retry-after") or "0") >= 1

        # Offline heuristic mode (use_llm=False) MUST remain unblocked
        r_offline = client.post(
            "/qa/suggest-testcases-from-diff",
            headers=headers,
            json={
                "project_id": "proj_qa_rl",
                "raw_diff": "## Upload Spec\n- Must reject files > 5 MB.\n",
                "use_llm": False,
            },
        )
        assert r_offline.status_code == 200, r_offline.text[:300]
        assert r_offline.json()["provider_used"] == "heuristic_local"


# ---------------------------------------------------------------------------
# 5. QC Boundary Generation Rulebook Integration (B1..B8 & Validator Rule 6)
# ---------------------------------------------------------------------------


def test_qc_generation_rules_endpoint_contract_and_rbac(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        # Unauthenticated -> 401
        r_unauth = client.get("/qa/generation-rules")
        assert r_unauth.status_code == 401

        # Client portal-only -> 403
        seed_account("client_rules", role_preset="client", allowed_projects=["proj_rules"])
        client_tok = login_session(client, "client_rules")
        r_client = client.get("/qa/generation-rules", headers=_auth_headers(client_tok))
        assert r_client.status_code == 403

        # QC role -> 200 with version 1.0.0, B1..B8, and 6 validator rules
        headers = _seed_qc_and_login(client, project_id="proj_rules")
        r_ok = client.get("/qa/generation-rules?project_id=proj_rules", headers=headers)
        assert r_ok.status_code == 200, r_ok.text[:300]
        body = r_ok.json()
        assert body["version"] == "1.0.0"
        assert body["total_rules"] == 8
        short_codes = {r["short_code"] for r in body["rules"]}
        assert short_codes == {f"B{i}" for i in range(1, 9)}
        assert len(body["validator_rules"]) == 6
        assert body["validator_rule_count"] == 6


def test_generate_testcases_spy_llm_boundary_rules_toggle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured_prompts: List[str] = []

    async def _spy_resolve_llm() -> Tuple[Any, str]:
        async def _caller(prompt: str) -> str:
            captured_prompts.append(prompt)
            return json.dumps(
                {
                    "testcases": [
                        {
                            "intent_id": "TC-SPY-01",
                            "title": "Happy path upload",
                            "priority": "P1",
                            "category": "happy_path",
                            "steps": ["Upload valid file"],
                            "expected_result": "HTTP 201",
                        },
                        {
                            "intent_id": "TC-SPY-02",
                            "title": "Boundary N+1 upload rejected",
                            "priority": "P1",
                            "category": "boundary",
                            "steps": ["Upload max_mb + 1 file"],
                            "expected_result": "HTTP 400",
                        },
                    ]
                }
            )

        return _caller, "spy_llm"

    monkeypatch.setattr(qa_uat_routes, "_resolve_qa_llm_caller", _spy_resolve_llm)
    expected_rule_ids = [r["id"] for r in qc_uat.QC_BOUNDARY_GENERATION_RULES]

    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        headers = _seed_qc_and_login(client, project_id="proj_spy_rules")

        r_on = client.post(
            "/qa/generate-testcases",
            headers=headers,
            json={
                "project_id": "proj_spy_rules",
                "prompt": "File upload endpoint with auth and Excel export",
                "include_source_code": False,
                "use_llm": True,
                "include_boundary_rules": True,
            },
        )
        assert r_on.status_code == 200, r_on.text[:300]
        meta_on = r_on.json()["boundary_rules_applied"]
        assert meta_on["enabled"] is True
        assert meta_on["rule_ids"] == expected_rule_ids
        assert len(meta_on["rule_ids"]) == 8
        assert len(captured_prompts) == 1
        for rid in expected_rule_ids:
            assert rid in captured_prompts[0], f"Missing {rid} in LLM prompt"

        r_off = client.post(
            "/qa/generate-testcases",
            headers=headers,
            json={
                "project_id": "proj_spy_rules",
                "prompt": "File upload endpoint with auth and Excel export",
                "include_source_code": False,
                "use_llm": True,
                "include_boundary_rules": False,
            },
        )
        assert r_off.status_code == 200, r_off.text[:300]
        meta_off = r_off.json()["boundary_rules_applied"]
        assert meta_off["enabled"] is False
        assert meta_off["rule_ids"] == []
        assert len(captured_prompts) == 2
        for rid in expected_rule_ids:
            assert rid not in captured_prompts[1], f"Unexpected {rid} in LLM prompt when disabled"


def test_offline_heuristic_generates_rule_b_cases_only_when_enabled() -> None:
    spec_text = (
        "## Upload & Export Feature\n"
        "- Authenticated users can upload files up to 5 MB limit.\n"
        "- System must export results to Excel (.xlsx) securely.\n"
    )

    res_on = qc_uat.suggest_testcases_from_diff_sync(
        doc_key="upload_spec",
        diff_text=spec_text,
        include_boundary_rules=True,
    )
    rule_tcs_on = [
        tc
        for tc in res_on["testcases"]
        if any(str(t).startswith("rule:B") for t in (tc.get("tags") or []))
    ]
    assert rule_tcs_on, "Expected deterministic rule:B* testcases when include_boundary_rules=True"
    for tc in rule_tcs_on:
        assert tc["priority"] == "P1"
        assert tc["category"] in ("boundary", "security", "negative")

    res_off = qc_uat.suggest_testcases_from_diff_sync(
        doc_key="upload_spec",
        diff_text=spec_text,
        include_boundary_rules=False,
    )
    rule_tcs_off = [
        tc
        for tc in res_off["testcases"]
        if any(str(t).startswith("rule:B") for t in (tc.get("tags") or []))
    ]
    assert rule_tcs_off == [], f"Expected zero rule:B* cases when disabled, got {rule_tcs_off}"


def test_sanity_validator_rule_6_boundary_coverage_warning() -> None:
    happy_only = [
        {
            "intent_id": "TC-HP-1",
            "title": "Create item successfully",
            "category": "happy_path",
            "steps": ["Fill valid name", "Click Save"],
            "expected_result": "Item saved",
        },
        {
            "intent_id": "TC-HP-2",
            "title": "View saved item details",
            "category": "happy_path",
            "steps": ["Open item list", "Click item"],
            "expected_result": "Details displayed",
        },
    ]
    _, warnings_happy = qc_uat.validate_generated_testcases(happy_only)
    assert any(
        w.get("code") == "missing_boundary_or_negative_coverage" for w in warnings_happy
    ), f"Expected missing_boundary_or_negative_coverage warning, got {warnings_happy}"

    for boundary_title in (
        "Reject N+1 rows exceeding limit",
        "Kiểm tra dữ liệu vượt biên độ dài",
        "Return 403 for unauthorized role",
    ):
        with_boundary = list(happy_only) + [
            {
                "intent_id": "TC-BND-1",
                "title": boundary_title,
                "category": "functional",
                "steps": ["Submit edge payload"],
                "expected_result": "Request rejected cleanly",
            }
        ]
        _, warnings_bnd = qc_uat.validate_generated_testcases(with_boundary)
        assert not any(
            w.get("code") == "missing_boundary_or_negative_coverage" for w in warnings_bnd
        ), f"Expected warning cleared for title {boundary_title!r}, got {warnings_bnd}"
