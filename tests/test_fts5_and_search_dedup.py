"""Tests for SQLite FTS5 indexing, discovery acceleration, shared-doc lookup fix, and search deduplication."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import patch

import pytest

from projectbrain.ai import runtime_settings
from projectbrain.core.config import env
from projectbrain.core.db import db, ensure_doc_versioning_tables
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.graphify_engine import (
    doc_fts,
    doc_governance as gov,
    doc_scope_engine,
    doc_versioning,
)
from projectbrain.graphify_engine.v31_contracts import register_audit_hook
from projectbrain.server.routes import pm as pm_routes, sources as sources_routes


def _reset_sqlite_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, multi_db: bool = True) -> None:
    master_path = tmp_path / "master.sqlite"
    if db.conn is not None:
        try:
            db.conn.close()
        except Exception:
            pass
        db.conn = None
    db.is_postgres = False
    tenant_manager.reset()
    monkeypatch.setenv("PB_DB_PATH", str(master_path))
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true" if multi_db else "false")
    monkeypatch.setattr(env, "database_url", f"sqlite:///{master_path}")
    monkeypatch.setattr(env, "multi_db_enabled", multi_db)
    db.connect()
    register_audit_hook(gov.audit_hook)


def _bulk_seed_docs(
    project_id: str,
    branch: str,
    docs: List[Dict[str, Any]],
    *,
    source_id: str = "__default__",
) -> None:
    """Fast bulk-insert into `document_versions` + `document_units` inside a single SQLite transaction."""
    ensure_doc_versioning_tables()
    ctx_src = None if source_id in ("__default__", "__shared__") else source_id
    conn, is_pg, _, _ = tenant_manager.get_tenant_connection(
        project_id, branch, source_id=ctx_src
    )
    assert not is_pg and isinstance(conn, sqlite3.Connection)
    now_ms = int(time.time() * 1000)

    ver_rows = []
    unit_rows = []
    for idx, d in enumerate(docs):
        dk = d["doc_key"]
        ver = d.get("version", "v1")
        fname = d.get("filename", f"{dk}.md")
        title = d.get("title", dk)
        scope = d.get("scope", "project_shared" if source_id == "__shared__" else "source")
        status = d.get("status", "active")
        approval = d.get("approval_status", "auto_approved")
        folder = d.get("folder_path", "/")
        role = d.get("doc_role", "general")
        tags_json = json.dumps(d.get("tags", []))
        summary = d.get("change_summary", "")
        ts = now_ms - idx

        ver_rows.append(
            (
                str(uuid.uuid4()),
                project_id,
                branch,
                dk,
                ver,
                None,
                None,
                fname,
                f"sha-{dk}-{ver}",
                len(d["units"]),
                0,
                len(d["units"]),
                0,
                status,
                ts,
                source_id,
                scope,
                role,
                title,
                "tester",
                d.get("created_by_username", "tester"),
                summary,
                tags_json,
                folder,
                "tester",
                approval,
                None,
                None,
                None,
                "text/markdown",
                None,
                d.get("language", "en"),
                None,
                "[]",
                None,
                ts,
            )
        )
        for u_idx, (u_title, u_text) in enumerate(d["units"]):
            unit_rows.append(
                (
                    str(uuid.uuid4()),
                    project_id,
                    branch,
                    dk,
                    ver,
                    u_idx,
                    "section",
                    u_title,
                    f"usha-{dk}-{ver}-{u_idx}",
                    u_text,
                    "[]",
                    source_id,
                    scope,
                    role,
                )
            )

    conn.executemany(
        "INSERT INTO document_versions("
        "id, project_id, branch, doc_key, version, parent_version, base_branch, "
        "filename, file_sha256, total_units, reused_units, new_units, deleted_units, "
        "status, created_at, source_id, scope, doc_role, title, author, "
        "created_by_username, change_summary, tags_json, folder_path, owner, "
        "approval_status, approved_by, approved_at, rollback_from_version, "
        "content_mime, raw_blob_path, language, translation_source_ref, "
        "supersedes_doc_keys_json, archived_at, updated_at"
        ") VALUES (" + ",".join("?" for _ in range(36)) + ")",
        ver_rows,
    )
    conn.executemany(
        "INSERT INTO document_units("
        "id, project_id, branch, doc_key, version, unit_index, unit_type, "
        "unit_title, unit_sha256, markdown_text, memory_ids_json, "
        "source_id, scope, doc_role"
        ") VALUES (" + ",".join("?" for _ in range(14)) + ")",
        unit_rows,
    )
    conn.commit()


def test_doc_fts_backfill_sync_delete_and_multilingual_ranking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_sqlite_env(tmp_path, monkeypatch, multi_db=True)
    proj = "fts_unit_proj"
    br = "main"

    _bulk_seed_docs(
        proj,
        br,
        [
            {
                "doc_key": "cc1_5_2005ab_0_08_hld",
                "filename": "CC1.5-2005AB_0.08_HLD_Carriage_standard.xlsx",
                "title": "Carriage Standard HLD",
                "units": [
                    ("Overview", "General specification for carriage assembly tolerances."),
                    ("Calibration", "Step-by-step carriage alignment checklist."),
                ],
            },
            {
                "doc_key": "vi_motor_guide",
                "filename": "huong_dan_dieu_khien.md",
                "title": "Hướng dẫn điều khiển động cơ",
                "units": [
                    ("Điều khiển tốc độ", "Quy trình điều khiển mô-men xoắn và hiệu chuẩn cảm biến."),
                ],
            },
            {
                "doc_key": "ja_approval_flow",
                "filename": "approval_jp.md",
                "title": "支払い承認フロー",
                "units": [
                    ("概要", "経理部門向けの支払い承認フローとエスカレーション手順。"),
                ],
            },
            {
                "doc_key": "archived_secret_doc",
                "filename": "archived_secret.md",
                "title": "Archived Carriage Secret",
                "status": "archived",
                "units": [
                    ("Deprecated", "CC1.5-2005AB_0.08_HLD_Carriage_standard obsolete content"),
                ],
            },
        ],
    )

    assert doc_fts.is_fts5_available(db) is True
    assert doc_fts.ensure_fts_populated(db, proj, br) is True

    # Exact filename stem ranks #1 and archived doc is excluded
    res_fn = doc_fts.search_candidate_doc_keys(
        db, proj, br, "CC1.5-2005AB_0.08_HLD_Carriage_standard", limit=10
    )
    assert res_fn[0] == "cc1_5_2005ab_0_08_hld"
    assert "archived_secret_doc" not in res_fn

    # Vietnamese accented & unaccented (including đ -> d)
    res_vi_acc = doc_fts.search_candidate_doc_keys(db, proj, br, "điều khiển động cơ", limit=10)
    assert res_vi_acc[0] == "vi_motor_guide"
    res_vi_plain = doc_fts.search_candidate_doc_keys(db, proj, br, "dieu khien dong co", limit=10)
    assert res_vi_plain[0] == "vi_motor_guide"

    # CJK (Japanese) query
    res_ja = doc_fts.search_candidate_doc_keys(db, proj, br, "支払い承認フロー", limit=10)
    assert res_ja[0] == "ja_approval_flow"

    # Incremental sync & delete
    assert doc_fts.sync_doc_version_fts(
        db,
        proj,
        br,
        "__default__",
        "live_sync_doc",
        "v2",
        "quantum_ledger_spec.md",
        "Quantum Ledger",
        [{"unit_index": 0, "unit_title": "Protocol", "markdown_text": "Merkle-proof settlement tokenomics."}],
    )
    # Must exist as active in document_versions to surface in search_candidate_doc_keys_or_none
    _bulk_seed_docs(
        proj,
        br,
        [
            {
                "doc_key": "live_sync_doc",
                "version": "v2",
                "filename": "quantum_ledger_spec.md",
                "title": "Quantum Ledger",
                "status": "active",
                "units": [("Protocol", "Merkle-proof settlement tokenomics.")],
            },
            {
                "doc_key": "stale_draft_doc",
                "version": "v1",
                "filename": "stale_draft.md",
                "title": "Stale Draft",
                "status": "draft",
                "units": [("Draft", "Unpublished tokenomics draft secret.")],
            },
            {
                "doc_key": "stale_superseded_doc",
                "version": "v1",
                "filename": "stale_superseded.md",
                "title": "Stale Superseded",
                "status": "superseded",
                "units": [("Old", "Superseded tokenomics legacy content.")],
            },
        ],
    )
    # Force stale/draft/superseded rows into document_units_fts directly (simulating out-of-sync FTS state)
    assert doc_fts.sync_doc_version_fts(
        db,
        proj,
        br,
        "__default__",
        "stale_draft_doc",
        "v1",
        "stale_draft.md",
        "Stale Draft",
        [{"unit_index": 0, "unit_title": "Draft", "markdown_text": "Unpublished tokenomics draft secret."}],
    )
    assert doc_fts.sync_doc_version_fts(
        db,
        proj,
        br,
        "__default__",
        "stale_superseded_doc",
        "v1",
        "stale_superseded.md",
        "Stale Superseded",
        [{"unit_index": 0, "unit_title": "Old", "markdown_text": "Superseded tokenomics legacy content."}],
    )

    cand_tokenomics = doc_fts.search_candidate_doc_keys_or_none(db, proj, br, "tokenomics", limit=10)
    assert cand_tokenomics is not None
    assert "live_sync_doc" in cand_tokenomics
    assert "stale_draft_doc" not in cand_tokenomics
    assert "stale_superseded_doc" not in cand_tokenomics

    assert doc_fts.delete_doc_version_fts(db, proj, br, "__default__", "live_sync_doc", version="v2")
    assert "live_sync_doc" not in doc_fts.search_candidate_doc_keys(db, proj, br, "tokenomics", limit=5)


def test_discover_relevant_documents_1000_docs_fast_and_accurate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_sqlite_env(tmp_path, monkeypatch, multi_db=True)
    proj = "perf_1k_proj"
    br = "main"

    docs: List[Dict[str, Any]] = []
    filler = (
        "Standard enterprise platform architecture notes covering logging, retries, "
        "monitoring dashboards, sprint cadence, release checklists, and QA guidelines. "
    ) * 4
    for i in range(1047):
        docs.append(
            {
                "doc_key": f"noise_doc_{i:04d}",
                "filename": f"enterprise_module_{i:04d}.md",
                "title": f"Enterprise Module {i:04d} Design",
                "folder_path": f"/modules/group_{i % 10}",
                "doc_role": "design",
                "units": [
                    ("Introduction", filler),
                    ("Implementation", filler),
                    ("Verification", filler),
                ],
            }
        )

    docs.append(
        {
            "doc_key": "target_carriage_hld",
            "filename": "CC1.5-2005AB_0.08_HLD_Carriage_standard.xlsx",
            "title": "Carriage Standard HLD Spec",
            "folder_path": "/hardware/carriage",
            "doc_role": "spec",
            "units": [
                ("Scope", "Mechanical carriage standard specification for CC1.5-2005AB revision 0.08."),
                ("Tolerances", "Zirconia bushing clearance 0.08mm under thermal load."),
                ("Inspection", "Torque verification matrix and laser interferometer check."),
            ],
        }
    )
    docs.append(
        {
            "doc_key": "target_vi_refund",
            "filename": "quy_trinh_hoan_tien.md",
            "title": "Quy trình hoàn tiền tự động",
            "folder_path": "/billing",
            "doc_role": "sop",
            "units": [
                ("Tổng quan", "Hướng dẫn điều phối hoàn tiền qua cổng thanh toán nội bộ."),
                ("Đối soát", "Kiểm tra mã giao dịch hoàn trả ngân hàng."),
                ("Lỗi", "Xử lý webhook thất bại."),
            ],
        }
    )
    docs.append(
        {
            "doc_key": "target_ja_spec",
            "filename": "shiharai_spec_ja.md",
            "title": "決済仕様書",
            "folder_path": "/jp/billing",
            "doc_role": "spec",
            "units": [
                ("承認", "支払い承認フローの二段階確認ルールについて説明します。"),
                ("監査", "すべての承認操作は監査ログに記録されます。"),
                ("例外", "緊急停止手順。"),
            ],
        }
    )

    _bulk_seed_docs(proj, br, docs)
    assert len(docs) == 1050

    # Trigger one-time lazy FTS5 backfill
    assert doc_fts.ensure_fts_populated(db, proj, br) is True

    # Warm FTS5-accelerated discovery for exact filename stem
    t0 = time.perf_counter()
    res = doc_scope_engine.discover_relevant_documents(
        proj,
        "CC1.5-2005AB_0.08_HLD_Carriage_standard",
        username="dev1",
        role="collaborator",
        persona="developer",
        branch=br,
        top_k=10,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert res["total_project_docs"] == 1050
    assert res["candidates"][0]["doc_key"] == "target_carriage_hld"
    assert elapsed_ms < 250.0, f"Expected < 250ms on 1,050 docs, got {elapsed_ms:.1f}ms"

    # Unique body phrase (no filename/title overlap)
    t1 = time.perf_counter()
    res_body = doc_scope_engine.discover_relevant_documents(
        proj,
        "zirconia bushing interferometer",
        username="dev1",
        role="collaborator",
        persona="developer",
        branch=br,
        top_k=5,
    )
    body_ms = (time.perf_counter() - t1) * 1000.0
    assert res_body["candidates"][0]["doc_key"] == "target_carriage_hld"
    assert body_ms < 250.0, f"Expected body FTS5 < 250ms, got {body_ms:.1f}ms"

    # Vietnamese & Japanese queries
    res_vi = doc_scope_engine.discover_relevant_documents(
        proj, "hoan tien cong thanh toan", username="dev1", branch=br, top_k=5
    )
    assert res_vi["candidates"][0]["doc_key"] == "target_vi_refund"

    res_ja = doc_scope_engine.discover_relevant_documents(
        proj, "支払い承認フロー", username="dev1", branch=br, top_k=5
    )
    assert res_ja["candidates"][0]["doc_key"] == "target_ja_spec"

    # ACL deny still hides unauthorized docs even with FTS5 acceleration
    doc_scope_engine.grant_document_access(
        proj,
        subject_type="username",
        subject_value="dev1",
        target_type="doc_key",
        target_value="target_carriage_hld",
        effect="deny",
        granted_by_username="admin",
    )
    res_denied = doc_scope_engine.discover_relevant_documents(
        proj, "zirconia bushing interferometer", username="dev1", branch=br, top_k=5
    )
    assert all(c["doc_key"] != "target_carriage_hld" for c in res_denied["candidates"])


def test_lookup_shared_doc_unit_matches_uses_fts5_and_breaks_outer_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_sqlite_env(tmp_path, monkeypatch, multi_db=True)
    proj = "shared_fts_proj"
    br = "main"

    shared_docs = [
        {
            "doc_key": f"shared_policy_{i:02d}",
            "filename": f"shared_policy_{i:02d}.md",
            "title": f"Shared Policy {i:02d}",
            "units": [
                ("Rule", f"Global shared compliance guideline about webhook retries item {i}."),
                ("Checklist", f"Verification step for webhook retries item {i}."),
            ],
        }
        for i in range(25)
    ]
    _bulk_seed_docs(proj, br, shared_docs, source_id="__shared__")

    # 1. FTS5 path: ZERO db.fetchall N+1 queries on document_units
    real_fetchall = db.fetchall
    unit_queries = 0

    def spy_fetchall(sql: str, params: tuple = ()):
        nonlocal unit_queries
        if "from document_units" in sql.lower():
            unit_queries += 1
        return real_fetchall(sql, params)

    monkeypatch.setattr(db, "fetchall", spy_fetchall)
    hits = runtime_settings._lookup_shared_doc_unit_matches(
        proj,
        br,
        "webhook retries",
        ["webhook", "retries"],
        limit=3,
        target_source_id=None,
        binding_map={},
        existing_doc_keys=set(),
    )
    assert len(hits) == 3
    assert unit_queries == 0

    # 2. Fallback path (FTS5 disabled): outer loop MUST stop immediately once `limit` reached
    monkeypatch.setattr(doc_fts, "is_fts5_available", lambda _db=None: False)
    unit_queries = 0
    hits_fb = runtime_settings._lookup_shared_doc_unit_matches(
        proj,
        br,
        "webhook retries",
        ["webhook", "retries"],
        limit=3,
        target_source_id=None,
        binding_map={},
        existing_doc_keys=set(),
    )
    assert len(hits_fb) == 3
    # 2 units per doc -> at most 2 per-doc unit fetches instead of all 25 docs!
    assert unit_queries <= 2


def test_build_source_document_citations_skips_is_doc_authorized_and_batches_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_sqlite_env(tmp_path, monkeypatch, multi_db=True)
    proj = "cite_batch_proj"
    br = "main"

    docs = [
        {
            "doc_key": f"cited_doc_{i:02d}",
            "filename": f"cited_doc_{i:02d}.md",
            "title": f"Cited Doc {i:02d}",
            "units": [("Intro", f"Content for cited doc {i:02d}.")],
        }
        for i in range(15)
    ]
    _bulk_seed_docs(proj, br, docs)

    account = {"username": "alice", "role": "collaborator", "primary_persona": "developer"}
    scope, preloaded_auth, _ = pm_routes._resolve_pm_doc_scope_with_auth(
        proj,
        account=account,
        branch=br,
        source_id=None,
        working_set_id=None,
        doc_keys=None,
        use_active_working_set=False,
    )
    mems = [
        {
            "id": f"m-{i}",
            "content": f"Snippet {i}",
            "metadata": {"doc_key": f"cited_doc_{i:02d}", "version": "v1", "unit_title": "Intro"},
        }
        for i in range(15)
    ]

    # Count `is_doc_authorized` calls (must be 0) and `document_versions` SQL queries (must be batched)
    auth_calls = 0
    ver_sql_calls = 0
    real_fetchall = db.fetchall

    def spy_fetchall(sql: str, params: tuple = ()):
        nonlocal ver_sql_calls
        if "from document_versions" in sql.lower() and "in (" in sql.lower():
            ver_sql_calls += 1
        return real_fetchall(sql, params)

    def fail_if_called(*args, **kwargs):
        nonlocal auth_calls
        auth_calls += 1
        raise AssertionError("is_doc_authorized should not be called when scope is pre-resolved!")

    monkeypatch.setattr(doc_scope_engine, "is_doc_authorized", fail_if_called)
    monkeypatch.setattr(db, "fetchall", spy_fetchall)

    citations = pm_routes._build_source_document_citations(
        base_proj=proj,
        branch=br,
        req_source_id=None,
        include_shared_docs=True,
        account=account,
        scope=scope,
        mems=mems,
        pinned_docs_meta=[],
        preloaded_auth=preloaded_auth,
    )
    assert len(citations) == 15
    assert auth_calls == 0
    assert ver_sql_calls == 1

    # Also verify pre-resolved `scope` WITHOUT `preloaded_auth` still skips `is_doc_authorized`
    citations2 = pm_routes._build_source_document_citations(
        base_proj=proj,
        branch=br,
        req_source_id=None,
        include_shared_docs=True,
        account=account,
        scope=scope,
        mems=mems,
        pinned_docs_meta=[],
    )
    assert len(citations2) == 15
    assert auth_calls == 0


def test_sources_get_documents_calls_list_documents_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_sqlite_env(tmp_path, monkeypatch, multi_db=True)
    proj = "sources_dedup_proj"
    _bulk_seed_docs(
        proj,
        "main",
        [
            {
                "doc_key": f"sdoc_{i:02d}",
                "filename": f"sdoc_{i:02d}.md",
                "title": f"Source Doc {i:02d}",
                "units": [("Sec", f"Text {i}")],
            }
            for i in range(10)
        ],
    )

    real_list_docs = doc_versioning.list_documents
    list_calls = 0

    def spy_list_docs(*args, **kwargs):
        nonlocal list_calls
        list_calls += 1
        return real_list_docs(*args, **kwargs)

    monkeypatch.setattr(doc_versioning, "list_documents", spy_list_docs)
    monkeypatch.setattr(doc_scope_engine, "list_documents", spy_list_docs)
    monkeypatch.setattr(
        sources_routes,
        "_require_capability",
        lambda *args, **kwargs: {
            "username": "dev1",
            "role": "collaborator",
            "primary_persona": "developer",
        },
    )

    resp = asyncio.run(
        sources_routes.get_documents(
            project_id=proj,
            branch="main",
            status="active",
            include_shared=True,
            request=None,
        )
    )
    assert resp["total"] == 10
    assert resp["total_project_docs"] == 10
    assert resp["authorized_docs_count"] == 10
    assert list_calls == 1


def test_search_document_history_fts_active_and_superseded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _reset_sqlite_env(tmp_path, monkeypatch, multi_db=True)
    proj = "hist_fts_proj"
    br = "main"

    _bulk_seed_docs(
        proj,
        br,
        [
            {
                "doc_key": "spec_alpha",
                "version": "v1",
                "status": "superseded",
                "filename": "spec_alpha.md",
                "title": "Spec Alpha",
                "units": [("Old", "Legacy frobnicator token behavior in v1.")],
            },
            {
                "doc_key": "spec_alpha",
                "version": "v2",
                "status": "active",
                "filename": "spec_alpha.md",
                "title": "Spec Alpha",
                "units": [("New", "Updated frobnicator token behavior in v2.")],
            },
            {
                "doc_key": "spec_beta",
                "version": "v1",
                "status": "archived",
                "filename": "spec_beta.md",
                "title": "Spec Beta",
                "units": [("Gone", "Archived frobnicator text.")],
            },
        ],
    )

    hits_active = doc_versioning.search_document_history(
        proj, "frobnicator", branch=br, include_superseded=False
    )
    assert [(h["doc_key"], h["version"]) for h in hits_active] == [("spec_alpha", "v2")]

    hits_all = doc_versioning.search_document_history(
        proj, "frobnicator", branch=br, include_superseded=True
    )
    assert sorted((h["doc_key"], h["version"]) for h in hits_all) == [
        ("spec_alpha", "v1"),
        ("spec_alpha", "v2"),
    ]
