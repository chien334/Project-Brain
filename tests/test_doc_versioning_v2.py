"""Comprehensive verification suite for TASK-V31-03 (M1 Core DMS v2 Engine).

Covers:
- Strict multi-tenant `source_id` isolation (`__default__`, `__shared__`, child sub-sources) & ANSI SQL
- Per-(project_id, source_id, branch, doc_key) concurrency serialization
- Version immutability (409 ConflictError), optimistic locking, server-side `unit_sha256`
- Draft isolation (`initial_status='draft'`, Q1 `auth_method='session'`) & `activate_document_version`
- Q2 local project-jailed blob storage, path-jail tamper protection & `PB_MAX_PROJECT_BLOB_MB` quota
- Paginated `get_document_content`, `export_document_version` (`original`, `md`, `docx` cover+rev table)
- Rich `diff_document_versions` (metadata-only SQL when `include_content=False`, `unified_diff`, cross-source)
- Zero-ReOCR `rollback_document_version` with smart vector reuse, branch lineage lookup, & draft mode
- `update_document_metadata` (governed approval reset + translation staleness detection)
- Baseline-protected `archive_document` (409 on frozen/released baseline) & unindexed `restore_document`
- LIKE-escaped `search_document_history` & `upload_batch_documents` (ZIP + skip unchanged)
- Pre-drop reversible `promote_branch_documents` (dry_run, explicit delete tombstones) & `rollback_promoted_documents`
- `resolve_bound_shared_docs` (`latest_active`, `latest_approved`, `pinned_version`, `baseline`)
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import io
import os
import sys
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import docx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
for p in (str(REPO_ROOT), str(SRC_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from projectbrain.core.config import env
from projectbrain.core.db import db, ensure_doc_versioning_tables, record_memory_tombstone, register_memory_branch
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.graphify_engine import doc_versioning as dv
from projectbrain.graphify_engine.doc_versioning import (
    ConflictError,
    QuotaExceededError,
    activate_document_version,
    archive_document,
    diff_document_versions,
    diff_document_versions_async,
    export_document_version,
    get_document_content,
    ingest_document_versioned,
    list_document_versions,
    list_documents,
    next_doc_version,
    prepare_document_download,
    promote_branch_documents,
    resolve_bound_shared_docs,
    restore_document,
    rollback_document_version,
    rollback_promoted_documents,
    search_document_history,
    update_document_metadata,
    upload_batch_documents,
)
from projectbrain.graphify_engine.v31_contracts import (
    AuditHook,
    LearnedRulesProvider,
    register_audit_hook,
    register_learned_rules_provider,
    reset_v31_contracts,
)
from projectbrain.memory import hsg as hsg_mod
from projectbrain.memory.hsg import hsg_query, invalidate_query_cache
from projectbrain.utils import doc_parser


class _SpyAuditHook(AuditHook):
    def __init__(self) -> None:
        self.records: List[Dict[str, Any]] = []

    def record_audit(self, **kwargs: Any) -> str:
        aid = f"aud_{len(self.records) + 1}"
        self.records.append({"audit_id": aid, **kwargs})
        return aid


class _SpyLearnedRulesProvider(LearnedRulesProvider):
    def __init__(self) -> None:
        self.mutations: List[Dict[str, Any]] = []

    async def retrieve_matching_rules(self, **kwargs: Any) -> List[Dict[str, Any]]:
        return []

    def format_nonce_prompt_block(self, rules: List[Dict[str, Any]]):
        return "testnonce", ""

    async def handle_document_mutated(self, **kwargs: Any) -> Dict[str, Any]:
        self.mutations.append(dict(kwargs))
        return {"affected_rules": 1, "purged": 1}


@pytest.fixture(autouse=True)
def isolated_dms_v2_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate each test to fresh SQLite Multi-DB + fresh blob directory + reset v31 contracts."""
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_emb_kind = env.emb_kind
    orig_min_score = env.min_score
    orig_root_branch = env.root_branch
    orig_multi_db = getattr(env, "multi_db_enabled", True)
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres

    master_db = tmp_path / "dms_v2_master.db"
    blob_dir = tmp_path / "doc_blobs"

    monkeypatch.setenv("PB_DB_PATH", str(master_db))
    monkeypatch.setenv("OM_DB_PATH", str(master_db))
    monkeypatch.setenv("PB_DOC_BLOBS_DIR", str(blob_dir))
    monkeypatch.setenv("PB_STORE_RAW_DOC_BLOBS", "true")
    monkeypatch.setenv("PB_MAX_PROJECT_BLOB_MB", "50")
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("OM_MULTI_DB_ENABLED", "true")
    monkeypatch.delenv("PB_REQUIRE_REST_AUTH", raising=False)
    monkeypatch.delenv("PB_REQUIRE_DOC_APPROVAL", raising=False)
    monkeypatch.delenv("PB_ROOT_BRANCH", raising=False)

    monkeypatch.setattr(env, "database_url", f"sqlite:///{master_db}")
    monkeypatch.setattr(env, "db_path", str(master_db))
    monkeypatch.setattr(env, "emb_kind", "synthetic")
    monkeypatch.setattr(env, "min_score", 0.0)
    monkeypatch.setattr(env, "root_branch", "main")
    monkeypatch.setattr(env, "multi_db_enabled", True)

    reset_v31_contracts()
    tenant_manager.reset()
    db.conn = None
    db.is_postgres = False
    db.connect()
    tenant_manager.bind_master_db(db)
    tenant_manager.ensure_master_catalog()
    ensure_doc_versioning_tables()
    invalidate_query_cache()

    try:
        yield {"tmp_path": tmp_path, "master_db": master_db, "blob_dir": blob_dir}
    finally:
        reset_v31_contracts()
        tenant_manager.reset()
        temp_conn = db.conn
        if temp_conn is not None and temp_conn is not orig_conn:
            try:
                temp_conn.close()
            except Exception:
                pass
        env.database_url = orig_db_url
        env.db_path = orig_db_path
        env.emb_kind = orig_emb_kind
        env.min_score = orig_min_score
        env.root_branch = orig_root_branch
        env.multi_db_enabled = orig_multi_db
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        invalidate_query_cache()


# =====================================================================
# 1. Strict Multi-Tenant source_id Isolation, ANSI SQL & Concurrency
# =====================================================================


@pytest.mark.asyncio
async def test_multi_tenant_source_id_isolation_and_cross_source_diff():
    # Ensure no SQLite-only INSERT OR REPLACE remains in doc_versioning.py
    src_code = inspect.getsource(dv)
    assert "INSERT OR REPLACE" not in src_code

    proj = "proj_iso_v2"
    r_def = await ingest_document_versioned(
        filename="API_Spec.md",
        markdown_content="# Auth\nDefault source token_default_only v1.\n\n# Users\nDefault users endpoint.",
        project_id=proj,
        branch="main",
        doc_key="api_spec",
        doc_version="v1",
        source_id="__default__",
        scope="source",
    )
    r_sh = await ingest_document_versioned(
        filename="API_Spec.md",
        markdown_content="# Auth\nShared source token_shared_only v1.\n\n# Users\nShared users endpoint.",
        project_id=proj,
        branch="main",
        doc_key="api_spec",
        doc_version="v1",
        scope="project_shared",
    )
    r_be = await ingest_document_versioned(
        filename="API_Spec.md",
        markdown_content="# Auth\nBackend source token_backend_only v1.",
        project_id=proj,
        branch="main",
        doc_key="api_spec",
        doc_version="v1",
        source_id="backend-api",
        scope="source",
    )

    assert r_def["source_id"] == "__default__"
    assert r_sh["source_id"] == "__shared__"
    assert r_be["source_id"] == "backend-api"

    # Next version computes independently per source_id
    assert next_doc_version(proj, "main", "api_spec", source_id="__default__") == "v2"
    assert next_doc_version(proj, "main", "api_spec", source_id="__shared__") == "v2"
    assert next_doc_version(proj, "main", "api_spec", source_id="backend-api") == "v2"

    # Upload v2 ONLY on __shared__ -> __default__ still at v1!
    await ingest_document_versioned(
        filename="API_Spec.md",
        markdown_content="# Auth\nShared source token_shared_v2.\n\n# Users\nShared users endpoint.",
        project_id=proj,
        branch="main",
        doc_key="api_spec",
        scope="project_shared",
    )

    def_vers = list_document_versions(proj, "api_spec", branch="main", source_id="__default__")
    sh_vers = list_document_versions(proj, "api_spec", branch="main", source_id="__shared__")
    assert [v["version"] for v in def_vers] == ["v1"]
    assert {v["version"] for v in sh_vers} == {"v1", "v2"}

    # list_documents strict filtering
    def_only = list_documents(proj, branch="main", source_id="__default__", include_shared=False)
    assert len(def_only) == 1 and def_only[0]["source_id"] == "__default__"
    sh_only = list_documents(proj, branch="main", source_id="__shared__", include_shared=True)
    assert len(sh_only) == 1 and sh_only[0]["source_id"] == "__shared__" and sh_only[0]["version"] == "v2"

    # Cross-source diff (__default__:v1 vs __shared__:v1)
    xdiff = diff_document_versions(
        proj,
        "api_spec",
        from_version="v1",
        to_version="v1",
        branch="main",
        from_source_id="__default__",
        to_source_id="__shared__",
        include_content=True,
    )
    assert xdiff["from_source_id"] == "__default__"
    assert xdiff["to_source_id"] == "__shared__"
    assert xdiff["summary"]["modified"] == 2
    assert "token_default_only" in xdiff["modified"][0]["from_markdown"]
    assert "token_shared_only" in xdiff["modified"][0]["to_markdown"]
    assert "-Default source token_default_only" in xdiff["modified"][0]["unified_diff"]
    assert "+Shared source token_shared_only" in xdiff["modified"][0]["unified_diff"]


@pytest.mark.asyncio
async def test_concurrent_version_allocation_is_serialized():
    proj = "proj_concurrent"

    async def _upload(idx: int):
        return await ingest_document_versioned(
            filename="Spec.md",
            markdown_content=f"# Sec\nConcurrent payload iteration_{idx}",
            project_id=proj,
            branch="main",
            doc_key="concurrent_spec",
        )

    results = await asyncio.gather(_upload(1), _upload(2), _upload(3))
    versions = sorted(r["doc_version"] for r in results)
    assert versions == ["v1", "v2", "v3"]


# =====================================================================
# 2. Immutability, Optimistic Lock & Server-Side unit_sha256 (AC-DMS-04)
# =====================================================================


@pytest.mark.asyncio
async def test_immutability_optimistic_lock_and_server_side_unit_sha256():
    proj = "proj_immut"
    body_text = "# Policy\nAuthoritative security policy content."
    expected_sha = hashlib.sha256(body_text.encode("utf-8")).hexdigest()

    # Forged client unit_sha256 must be ignored and recomputed server-side
    r1 = await ingest_document_versioned(
        filename="Policy.md",
        precomputed_units=[
            {
                "unit_index": 0,
                "unit_type": "section",
                "unit_title": "Policy",
                "unit_sha256": "0" * 64,  # forged!
                "markdown_text": body_text,
            }
        ],
        project_id=proj,
        branch="main",
        doc_key="sec_policy",
        doc_version="v1",
        expected_parent_version="",
    )
    assert r1["doc_version"] == "v1"
    content = get_document_content(proj, "sec_policy", "v1", branch="main")
    assert content["units"][0]["unit_sha256"] == expected_sha
    assert content["units"][0]["unit_sha256"] != "0" * 64

    # Duplicate explicit doc_version -> 409 ConflictError
    with pytest.raises(ConflictError) as exc_dup:
        await ingest_document_versioned(
            filename="Policy.md",
            markdown_content="# Policy\nOverwrite attempt.",
            project_id=proj,
            branch="main",
            doc_key="sec_policy",
            doc_version="v1",
        )
    assert exc_dup.value.status_code == 409
    assert exc_dup.value.code == "version_exists"

    # Mismatched expected_parent_version -> 409 ConflictError
    with pytest.raises(ConflictError) as exc_opt:
        await ingest_document_versioned(
            filename="Policy.md",
            markdown_content="# Policy\nStale parent update.",
            project_id=proj,
            branch="main",
            doc_key="sec_policy",
            expected_parent_version="v99",
        )
    assert exc_opt.value.status_code == 409
    assert exc_opt.value.code == "parent_version_mismatch"

    # Correct expected_parent_version="v1" succeeds
    r2 = await ingest_document_versioned(
        filename="Policy.md",
        markdown_content="# Policy\nUpdated policy v2.",
        project_id=proj,
        branch="main",
        doc_key="sec_policy",
        expected_parent_version="v1",
    )
    assert r2["doc_version"] == "v2"


# =====================================================================
# 3. Draft Isolation & Publish Activation (AC-DMS-05 / M1 Core)
# =====================================================================


@pytest.mark.asyncio
async def test_draft_isolation_and_activate_document_version(monkeypatch: pytest.MonkeyPatch):
    audit_spy = _SpyAuditHook()
    learn_spy = _SpyLearnedRulesProvider()
    register_audit_hook(audit_spy)
    register_learned_rules_provider(learn_spy)

    proj = "proj_draft"
    await ingest_document_versioned(
        filename="Guide.md",
        markdown_content=(
            "# Intro\nStable intro alpha_draft_shared.\n\n"
            "# Rules\nLive production rule token_active_v1_only."
        ),
        project_id=proj,
        branch="main",
        doc_key="guide",
        doc_version="v1",
        created_by_username="ba_alice",
    )

    # Ingest v2 as DRAFT -> must NOT embed and must NOT supersede v1
    r_draft = await ingest_document_versioned(
        filename="Guide.md",
        markdown_content=(
            "# Intro\nStable intro alpha_draft_shared.\n\n"
            "# Rules\nUnapproved draft secret token_draft_v2_secret."
        ),
        project_id=proj,
        branch="main",
        doc_key="guide",
        doc_version="v2",
        initial_status="draft",
        created_by_username="ba_alice",
        change_summary="Draft rule update",
    )
    assert r_draft["status"] == "draft"
    assert r_draft["approval_status"] == "draft"
    assert r_draft["memories_created"] == 0
    assert r_draft["memory_ids"] == []

    # HSG query MUST return v1 and MUST NOT leak v2 draft text
    hits_before = await hsg_query("production rule secret intro", k=20, f={"user_id": proj})
    joined_before = "\n".join(h["content"] for h in hits_before)
    assert "token_active_v1_only" in joined_before
    assert "token_draft_v2_secret" not in joined_before

    # Spy on add_hsg_memory during activation: Intro unit is unchanged -> reused (0 embed), Rules unit embedded (1 embed)
    embed_calls: List[str] = []
    orig_add_hsg = hsg_mod.add_hsg_memory

    async def spy_add_hsg(content: str, tags=None, metadata=None, user_id=None):
        embed_calls.append(content)
        return await orig_add_hsg(content, tags=tags, metadata=metadata, user_id=user_id)

    monkeypatch.setattr(hsg_mod, "add_hsg_memory", spy_add_hsg)

    act_res = await activate_document_version(
        project_id=proj,
        doc_key="guide",
        version="v2",
        branch="main",
        actor_username="tl_bob",
        approval_status="approved",
        approved_by="tl_bob",
    )
    assert act_res["status"] == "active"
    assert act_res["approval_status"] == "approved"
    assert act_res["superseded_version"] == "v1"
    assert act_res["reused_vectors"] == 1
    assert act_res["reembedded_units"] == 1
    assert len(embed_calls) == 1
    assert "token_draft_v2_secret" in embed_calls[0]

    # HSG query now returns v2 and zero v1 stale chunks
    hits_after = await hsg_query("production rule secret intro", k=20, f={"user_id": proj})
    joined_after = "\n".join(h["content"] for h in hits_after)
    assert "token_draft_v2_secret" in joined_after
    assert "alpha_draft_shared" in joined_after
    assert "token_active_v1_only" not in joined_after

    # Audit hook & LearnedRulesProvider notified
    assert any(a["action"] == "publish" and a["version"] == "v2" for a in audit_spy.records)
    assert any(m["reason"] == "doc_version_published" and m["doc_key"] == "guide" for m in learn_spy.mutations)

    # Q1: auth_method='session' forces draft for governed project_shared docs automatically
    r_q1 = await ingest_document_versioned(
        filename="SRS_Core.md",
        markdown_content="# SRS\nSession-uploaded governed doc.",
        project_id=proj,
        branch="main",
        scope="project_shared",
        doc_role="srs",
        auth_method="session",
    )
    assert r_q1["status"] == "draft"
    assert r_q1["approval_status"] == "draft"


# =====================================================================
# 4. Content Pagination, Q2 Blob Jail, Quota & Exports (AC-DMS-01)
# =====================================================================


@pytest.mark.asyncio
async def test_content_pagination_blob_storage_quota_and_exports(
    isolated_dms_v2_env: Dict[str, Path], monkeypatch: pytest.MonkeyPatch
):
    proj = "proj/exports"
    raw_md = "\n\n".join(
        [
            "# Section 1\nBody of section one.",
            "# Section 2\nBody of section two.",
            "# Section 3\nBody of section three.",
            "# Section 4\nBody of section four.",
        ]
    )
    raw_bytes = raw_md.encode("utf-8")

    res = await ingest_document_versioned(
        filename="Architecture_Spec_v1.md",
        file_bytes=raw_bytes,
        project_id=proj,
        branch="main",
        doc_key="arch_spec",
        doc_version="v1",
        title="System Architecture Specification",
        created_by_username="arch_lead",
        change_summary="Initial baseline spec",
    )
    assert res["raw_blob_path"] is not None
    blob_root = isolated_dms_v2_env["blob_dir"]
    stored_files = list(blob_root.rglob("*.md"))
    assert len(stored_files) == 1

    # Paginated get_document_content
    page = get_document_content(proj, "arch_spec", "v1", branch="main", unit_offset=1, unit_limit=2)
    assert page["total_units"] == 4
    assert page["unit_offset"] == 1
    assert page["unit_limit"] == 2
    assert page["has_more"] is True
    assert len(page["units"]) == 2
    assert [u["unit_title"] for u in page["units"]] == ["Section 2", "Section 3"]
    assert "Body of section two." in page["markdown_content"]
    assert "Body of section one." not in page["markdown_content"]

    # Export: original
    exp_orig = export_document_version(proj, "arch_spec", "v1", fmt="original", branch="main")
    assert exp_orig["content_bytes"] == raw_bytes
    assert exp_orig["headers"]["X-Content-Type-Options"] == "nosniff"
    assert exp_orig["headers"]["Content-Security-Policy"] == "sandbox"
    assert exp_orig["headers"]["Content-Disposition"].startswith("attachment;")

    # Export: md
    exp_md = export_document_version(proj, "arch_spec", "v1", fmt="md", branch="main")
    assert "Body of section four." in exp_md["content_bytes"].decode("utf-8")

    # Export: docx (async prepare_document_download) with cover page + revision table
    exp_docx = await prepare_document_download(
        proj,
        "arch_spec",
        "v1",
        format="docx",
        branch="main",
        include_cover=True,
        baseline_tag="release-v3.1.0",
    )
    assert exp_docx["filename"].endswith(".docx")
    parsed_doc = docx.Document(io.BytesIO(exp_docx["content_bytes"]))
    full_para_text = "\n".join(p.text for p in parsed_doc.paragraphs)
    all_table_text = "\n".join(
        cell.text for tbl in parsed_doc.tables for row in tbl.rows for cell in row.cells
    )
    assert "System Architecture Specification" in full_para_text
    assert "Revision History" in full_para_text
    assert "Body of section three." in full_para_text
    assert "release-v3.1.0" in all_table_text
    assert "Initial baseline spec" in all_table_text

    # Quota enforcement: tiny PB_MAX_PROJECT_BLOB_MB blocks upload with QuotaExceededError (413)
    monkeypatch.setenv("PB_MAX_PROJECT_BLOB_MB", "0.00001")
    with pytest.raises(QuotaExceededError) as exc_quota:
        await ingest_document_versioned(
            filename="Large.md",
            file_bytes=b"# Big\n" + (b"x" * 2048),
            project_id=proj,
            branch="main",
            doc_key="large_doc",
        )
    assert exc_quota.value.status_code == 413

    # Tampered raw_blob_path traversal is blocked by path jail
    monkeypatch.setenv("PB_MAX_PROJECT_BLOB_MB", "50")
    with tenant_context(proj, "main", source_id=None):
        db.execute(
            "UPDATE document_versions SET raw_blob_path='../../etc/passwd' WHERE project_id=? AND doc_key=? AND version='v1'",
            (proj, "arch_spec"),
        )
        db.commit()
    with pytest.raises(Exception):
        export_document_version(proj, "arch_spec", "v1", fmt="original", branch="main")


# =====================================================================
# 5. Diff Metadata-Only SQL & Unified Diff Truncation (AC-DMS-02)
# =====================================================================


@pytest.mark.asyncio
async def test_diff_metadata_only_sql_and_unified_diff_cap(monkeypatch: pytest.MonkeyPatch):
    proj = "proj_diff_v2"
    long_v1 = "# Big\n" + "\n".join(f"old_line_{i}" for i in range(60))
    long_v2 = "# Big\n" + "\n".join(f"new_line_{i}" for i in range(60))

    await ingest_document_versioned(
        filename="Diff.md", markdown_content=long_v1, project_id=proj, branch="main", doc_key="diff_doc", doc_version="v1"
    )
    await ingest_document_versioned(
        filename="Diff.md", markdown_content=long_v2, project_id=proj, branch="main", doc_key="diff_doc", doc_version="v2"
    )

    executed_sqls: List[str] = []
    orig_fetchall = db.fetchall

    def spy_fetchall(sql: str, params=()):
        executed_sqls.append(sql)
        return orig_fetchall(sql, params)

    monkeypatch.setattr(db, "fetchall", spy_fetchall)

    # include_content=False MUST NOT select markdown_text
    meta_diff = diff_document_versions(
        proj, "diff_doc", "v1", "v2", branch="main", include_content=False
    )
    unit_sqls = [s for s in executed_sqls if "FROM document_units" in s]
    assert unit_sqls
    assert all("markdown_text" not in s for s in unit_sqls)
    assert "from_markdown" not in meta_diff["modified"][0]
    assert "unified_diff" not in meta_diff["modified"][0]

    # include_content=True includes markdown & bounded unified_diff
    rich_diff = diff_document_versions(
        proj,
        "diff_doc",
        "v1",
        "v2",
        branch="main",
        include_content=True,
        max_diff_lines_per_unit=20,
    )
    mod0 = rich_diff["modified"][0]
    assert "old_line_0" in mod0["from_markdown"]
    assert "new_line_0" in mod0["to_markdown"]
    assert "truncated" in mod0["unified_diff"]

    # Async wrapper with deterministic AI summary
    async_diff = await diff_document_versions_async(
        proj, "diff_doc", "v1", "v2", branch="main", include_content=True, ai_summary=True
    )
    assert "ai_semantic_summary" in async_diff
    assert async_diff["provider_used"] == "heuristic_local"


# =====================================================================
# 6. Zero-ReOCR Rollback, Smart Vector Reuse & Lineage (AC-DMS-03)
# =====================================================================


@pytest.mark.asyncio
async def test_rollback_zero_ocr_smart_vector_reuse_draft_and_lineage(
    monkeypatch: pytest.MonkeyPatch,
):
    audit_spy = _SpyAuditHook()
    learn_spy = _SpyLearnedRulesProvider()
    register_audit_hook(audit_spy)
    register_learned_rules_provider(learn_spy)

    proj = "proj_rb"
    md_v1 = (
        "# S1\nStable section one alpha_rb.\n\n"
        "# S2\nOriginal v1 payment rule token_rb_v1.\n\n"
        "# S3\nStable section three gamma_rb."
    )
    md_v2 = (
        "# S1\nStable section one alpha_rb.\n\n"
        "# S2\nBroken v2 payment rule token_rb_v2.\n\n"
        "# S3\nStable section three gamma_rb."
    )

    await ingest_document_versioned(
        filename="Pay.md", markdown_content=md_v1, project_id=proj, branch="main", doc_key="pay_srs", doc_version="v1"
    )
    await ingest_document_versioned(
        filename="Pay.md", markdown_content=md_v2, project_id=proj, branch="main", doc_key="pay_srs", doc_version="v2"
    )

    # Spy on OCR & embedding
    async def forbid_ocr(*args, **kwargs):
        raise AssertionError("OCR must NEVER be called during rollback!")

    monkeypatch.setattr(doc_parser, "call_ocr_if_available", forbid_ocr)
    monkeypatch.setattr(doc_parser, "_ocr_full_pdf_page", forbid_ocr)

    embed_calls: List[str] = []
    orig_add_hsg = hsg_mod.add_hsg_memory

    async def spy_add_hsg(content: str, tags=None, metadata=None, user_id=None):
        embed_calls.append(content)
        return await orig_add_hsg(content, tags=tags, metadata=metadata, user_id=user_id)

    monkeypatch.setattr(hsg_mod, "add_hsg_memory", spy_add_hsg)

    # Wrong expected_active_version -> 409 ConflictError
    with pytest.raises(ConflictError):
        await rollback_document_version(
            proj, "pay_srs", target_version="v1", branch="main", expected_active_version="v99"
        )

    # Rollback v2 -> v1 with activate=True -> creates v3, 0 OCR, 2 reused vectors (S1, S3), 1 re-embedded (S2 v1)
    rb = await rollback_document_version(
        project_id=proj,
        doc_key="pay_srs",
        target_version="v1",
        branch="main",
        activate=True,
        actor_username="pm_huy",
        reason="Revert broken v2 rule",
        expected_active_version="v2",
    )
    assert rb["new_version"] == "v3"
    assert rb["rollback_from_version"] == "v1"
    assert rb["status"] == "active"
    assert rb["ocr_calls"] == 0
    assert rb["reused_vectors"] == 2
    assert rb["reembedded_units"] == 1
    assert len(embed_calls) == 1
    assert "token_rb_v1" in embed_calls[0]

    # Verify HSG reflects v3 (v1 content) with zero v2 leak
    hits = await hsg_query("payment rule section alpha gamma", k=20, f={"user_id": proj})
    joined = "\n".join(h["content"] for h in hits)
    assert "token_rb_v1" in joined
    assert "token_rb_v2" not in joined
    assert any(a["action"] == "rollback" and a["version"] == "v3" for a in audit_spy.records)
    assert any(m["reason"] == "doc_rollback" for m in learn_spy.mutations)

    # Rollback with activate=False -> creates draft v4, does NOT supersede v3, 0 embeddings
    embed_calls.clear()
    rb_draft = await rollback_document_version(
        project_id=proj,
        doc_key="pay_srs",
        target_version="v2",
        branch="main",
        activate=False,
        actor_username="pm_huy",
        reason="Draft preview of v2",
    )
    assert rb_draft["new_version"] == "v4"
    assert rb_draft["status"] == "draft"
    assert rb_draft["approval_status"] == "draft"
    assert len(embed_calls) == 0
    active_docs = list_documents(proj, branch="main", status="active")
    assert len(active_docs) == 1 and active_docs[0]["version"] == "v3"

    # Cross-branch lineage rollback: feat/rb overrides to v5; rollback on feat/rb to main's v3 -> 0 re-embeds!
    await ingest_document_versioned(
        filename="Pay.md",
        markdown_content=md_v2,
        project_id=proj,
        branch="feat/rb",
        base_branch="main",
        doc_key="pay_srs",
        doc_version="v5",
    )
    embed_calls.clear()
    rb_lin = await rollback_document_version(
        project_id=proj,
        doc_key="pay_srs",
        target_version="v3",
        branch="feat/rb",
        activate=True,
        actor_username="dev_nam",
    )
    assert rb_lin["rollback_source_branch"] == "main"
    assert rb_lin["reused_vectors"] == 3
    assert rb_lin["reembedded_units"] == 0
    assert len(embed_calls) == 0


# =====================================================================
# 7. Metadata Update, Translation Staleness, Frozen Baseline & Archive/Restore
# =====================================================================


@pytest.mark.asyncio
async def test_metadata_translation_staleness_baseline_409_archive_and_restore():
    learn_spy = _SpyLearnedRulesProvider()
    register_learned_rules_provider(learn_spy)

    proj = "proj_meta_arch"
    await ingest_document_versioned(
        filename="SRS_EN.md",
        markdown_content="# Spec\nEnglish specification v1 token_archive_live.",
        project_id=proj,
        branch="main",
        doc_key="srs_en",
        doc_version="v1",
        doc_role="general",
        language="en",
    )
    await ingest_document_versioned(
        filename="SRS_JA.md",
        markdown_content="# Spec\nJapanese translation of v1.",
        project_id=proj,
        branch="main",
        doc_key="srs_ja",
        doc_version="v1",
        language="ja",
        translation_source_ref="srs_en:v1",
    )

    # Translation is fresh while srs_en is at v1
    ja_docs = list_documents(proj, branch="main", language="ja")
    assert len(ja_docs) == 1
    assert ja_docs[0]["is_translation_stale"] is False

    # Updating non-governance field does NOT reset approval_status
    m_title = update_document_metadata(
        proj,
        "srs_en",
        version="v1",
        title="Core SRS English",
        folder_path="/specs/core",
        tags=["core", "v1"],
        owner_username="ba_linh",
        actor_username="ba_linh",
    )
    assert m_title["approval_reset"] is False
    assert m_title["document"]["title"] == "Core SRS English"
    assert m_title["document"]["folder_path"] == "/specs/core"
    assert m_title["document"]["owner"] == "ba_linh"

    # Changing doc_role to governed 'srs' MUST reset approval_status='draft'
    m_role = update_document_metadata(
        proj, "srs_en", version="v1", doc_role="srs", actor_username="ba_linh"
    )
    assert m_role["approval_reset"] is True
    assert m_role["document"]["approval_status"] == "draft"

    # Advance srs_en to v2 -> srs_ja becomes stale!
    await ingest_document_versioned(
        filename="SRS_EN.md",
        markdown_content="# Spec\nEnglish specification v2 updated.",
        project_id=proj,
        branch="main",
        doc_key="srs_en",
        doc_version="v2",
    )
    ja_docs_after = list_documents(proj, branch="main", language="ja")
    assert ja_docs_after[0]["is_translation_stale"] is True

    # Pin srs_en@v2 in a FROZEN baseline -> archive_document MUST raise 409 ConflictError
    now_ms = int(time.time() * 1000)
    bl_id = str(uuid.uuid4())
    with tenant_context(proj, "main", source_id=None):
        db.execute(
            "INSERT INTO document_baselines(id, project_id, release_tag, title, branch, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (bl_id, proj, "rel-v1.0", "Release 1.0", "main", "frozen", now_ms, now_ms),
        )
        db.execute(
            "INSERT INTO document_baseline_items(id, baseline_id, project_id, source_id, branch, doc_key, version, pinned_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), bl_id, proj, "__default__", "main", "srs_en", "v2", now_ms),
        )
        db.commit()

    with pytest.raises(ConflictError) as exc_bl:
        await archive_document(proj, "srs_en", version="v2", branch="main")
    assert exc_bl.value.status_code == 409
    assert exc_bl.value.code == "pinned_in_baseline"

    # Archive unpinned srs_ja@v1 -> purges active vectors & records doc_delete tombstone
    arch = await archive_document(proj, "srs_ja", version="v1", branch="main", actor_username="pm_huy")
    assert arch["status"] == "archived"
    assert arch["archived_at"] is not None
    assert arch["deleted_memories"] >= 1
    assert any(m["reason"] == "doc_archived" and m["doc_key"] == "srs_ja" for m in learn_spy.mutations)

    hits_arch = await hsg_query("Japanese translation", k=10, f={"user_id": proj})
    assert all("Japanese translation" not in h["content"] for h in hits_arch)

    # Restore srs_ja@v1 -> status='draft', approval_status='draft', remains unindexed!
    rest = restore_document(proj, "srs_ja", version="v1", branch="main", actor_username="pm_huy")
    assert rest["status"] == "draft"
    assert rest["approval_status"] == "draft"
    hits_rest = await hsg_query("Japanese translation", k=10, f={"user_id": proj})
    assert all("Japanese translation" not in h["content"] for h in hits_rest)


# =====================================================================
# 8. History Search (LIKE Escaping) & Batch/ZIP Upload (AC-DMS-08)
# =====================================================================


@pytest.mark.asyncio
async def test_search_document_history_like_escaping_and_batch_zip_upload():
    proj = "proj_hist_batch"
    await ingest_document_versioned(
        filename="SLA.md",
        markdown_content="# SLA\nTarget uptime is 100%_exact guaranteed in v1.",
        project_id=proj,
        branch="main",
        doc_key="sla",
        doc_version="v1",
    )
    await ingest_document_versioned(
        filename="SLA.md",
        markdown_content="# SLA\nTarget uptime is 100Xexact or 99.9% in v2.",
        project_id=proj,
        branch="main",
        doc_key="sla",
        doc_version="v2",
    )
    await ingest_document_versioned(
        filename="Secret.md",
        markdown_content="# Archived\nShould not appear: 100%_exact archived.",
        project_id=proj,
        branch="main",
        doc_key="secret_arch",
        doc_version="v1",
    )
    await archive_document(proj, "secret_arch", version="v1", branch="main")

    # Literal LIKE metacharacter search: "100%_exact" MUST match v1 ONLY (not v2's "100Xexact", not archived)
    hits = search_document_history(proj, q="100%_exact", branch="main")
    assert len(hits) == 1
    assert hits[0]["doc_key"] == "sla"
    assert hits[0]["version"] == "v1"
    assert hits[0]["status"] == "superseded"
    assert "100%_exact" in hits[0]["snippet"]

    # include_superseded=False filters out v1
    hits_no_sup = search_document_history(proj, q="100%_exact", branch="main", include_superseded=False)
    assert hits_no_sup == []

    # Batch ZIP upload + skip unchanged
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("specs/doc_a.md", "# Doc A\nAlpha batch content.")
        zf.writestr("specs/doc_b.md", "# Doc B\nBeta batch content.")
    zip_bytes = zip_buf.getvalue()

    batch1 = await upload_batch_documents(
        [("bundle.zip", zip_bytes)], project_id=proj, branch="main", folder_path="/imports"
    )
    assert len(batch1["uploaded"]) == 2
    assert batch1["errors"] == []

    # Re-uploading identical ZIP skips unchanged docs
    batch2 = await upload_batch_documents(
        [("bundle.zip", zip_bytes)], project_id=proj, branch="main", folder_path="/imports"
    )
    assert batch2["uploaded"] == []
    assert len(batch2["skipped_unchanged"]) == 2


# =====================================================================
# 9. Pre-Drop Reversible Branch Promotion & Rollback Snapshot (AC-DMS-07)
# =====================================================================


@pytest.mark.asyncio
async def test_promote_branch_documents_dry_run_tombstones_and_rollback_snapshot():
    proj = "proj_promo"

    # Base docs on main
    await ingest_document_versioned(
        filename="Keep.md",
        markdown_content="# Keep\nUnchanged baseline token_keep_main.",
        project_id=proj,
        branch="main",
        doc_key="keep_doc",
        doc_version="v1",
    )
    await ingest_document_versioned(
        filename="Update.md",
        markdown_content="# Update\nMain version token_upd_main_v1.",
        project_id=proj,
        branch="main",
        doc_key="update_doc",
        doc_version="v1",
    )
    await ingest_document_versioned(
        filename="Remove.md",
        markdown_content="# Remove\nMain doomed doc token_del_main_v1.",
        project_id=proj,
        branch="main",
        doc_key="delete_me",
        doc_version="v1",
    )

    # Feature branch changes:
    # 1) update update_doc (records normal shadow "doc" tombstone — MUST NOT delete on promote!)
    await ingest_document_versioned(
        filename="Update.md",
        markdown_content="# Update\nFeature updated token_upd_feat_v2.",
        project_id=proj,
        branch="feat/promo",
        base_branch="main",
        doc_key="update_doc",
        doc_version="v2",
    )
    # 2) add brand new doc on feat/promo
    await ingest_document_versioned(
        filename="NewFeat.md",
        markdown_content="# New\nFeature brand new token_new_feat_v1.",
        project_id=proj,
        branch="feat/promo",
        base_branch="main",
        doc_key="new_feat_doc",
        doc_version="v1",
    )
    # 3) explicitly delete delete_me on feat/promo (ingest + archive records explicit doc_delete tombstone)
    await ingest_document_versioned(
        filename="Remove.md",
        markdown_content="# Remove\nBranch copy before delete.",
        project_id=proj,
        branch="feat/promo",
        base_branch="main",
        doc_key="delete_me",
        doc_version="v2",
    )
    await archive_document(proj, "delete_me", version="v2", branch="feat/promo")

    # 4) add an approved requirement on feat/promo
    now_ms = int(time.time() * 1000)
    with tenant_context(proj, "main", source_id=None):
        db.execute(
            "INSERT INTO requirements(id, project_id, branch, req_code, title, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), proj, "feat/promo", "REQ-PROMO-1", "Promo Req", "approved", now_ms, now_ms),
        )
        db.commit()

    # Dry run: returns exact plan without mutating main
    dry = await promote_branch_documents(proj, "feat/promo", "main", dry_run=True)
    assert dry["dry_run"] is True
    assert {p["doc_key"] for p in dry["planned_promotions"]} == {"update_doc", "new_feat_doc"}
    assert {d["doc_key"] for d in dry["planned_deletions"]} == {"delete_me"}
    assert len(dry["planned_requirements"]) == 1
    assert {d["doc_key"] for d in list_documents(proj, branch="main", status="active")} == {
        "keep_doc",
        "update_doc",
        "delete_me",
    }

    # Execute promotion
    promo = await promote_branch_documents(proj, "feat/promo", "main", dry_run=False, actor_username="tl_bob")
    assert promo["status"] == "promoted"
    assert {p["doc_key"] for p in promo["promoted_docs"]} == {"update_doc", "new_feat_doc"}
    assert {d["doc_key"] for d in promo["deleted_docs"]} == {"delete_me"}
    assert len(promo["promoted_requirements"]) == 1

    # Verify main reflects promoted state & cleaned vectors
    main_active = {d["doc_key"]: d["version"] for d in list_documents(proj, branch="main", status="active")}
    assert main_active == {"keep_doc": "v1", "update_doc": "v2", "new_feat_doc": "v1"}

    hits_after_promo = await hsg_query("Update Remove New Keep", k=20, f={"user_id": proj})
    text_after_promo = "\n".join(h["content"] for h in hits_after_promo)
    assert "token_upd_feat_v2" in text_after_promo
    assert "token_new_feat_v1" in text_after_promo
    assert "token_upd_main_v1" not in text_after_promo
    assert "token_del_main_v1" not in text_after_promo

    with tenant_context(proj, "main", source_id=None):
        req_main = db.fetchone(
            "SELECT * FROM requirements WHERE project_id=? AND branch='main' AND req_code='REQ-PROMO-1'",
            (proj,),
        )
        assert req_main is not None

    # Simulate graph promotion failure -> call compensating rollback_promoted_documents!
    rb_res = await rollback_promoted_documents(promo["promotion_snapshot"])
    assert rb_res["status"] == "rolled_back"
    assert rb_res["reverted_docs"] == 2
    assert rb_res["restored_target_docs"] == 2
    assert rb_res["reverted_requirements"] == 1

    # Verify main is restored to EXACT pre-promotion state (including restored vectors!)
    main_restored = {d["doc_key"]: d["version"] for d in list_documents(proj, branch="main", status="active")}
    assert main_restored == {"keep_doc": "v1", "update_doc": "v1", "delete_me": "v1"}

    hits_restored = await hsg_query("Update Remove New Keep", k=20, f={"user_id": proj})
    text_restored = "\n".join(h["content"] for h in hits_restored)
    assert "token_upd_main_v1" in text_restored
    assert "token_del_main_v1" in text_restored
    assert "token_upd_feat_v2" not in text_restored
    assert "token_new_feat_v1" not in text_restored

    with tenant_context(proj, "main", source_id=None):
        req_main_after = db.fetchone(
            "SELECT * FROM requirements WHERE project_id=? AND branch='main' AND req_code='REQ-PROMO-1'",
            (proj,),
        )
        assert req_main_after is None


# =====================================================================
# 10. Shared Doc Binding Resolution (`resolution_mode`) (AC-DMS-08)
# =====================================================================


@pytest.mark.asyncio
async def test_resolve_bound_shared_docs_all_four_resolution_modes():
    proj = "proj_bind_modes"
    tenant_manager.ensure_project_database(proj)
    tenant_manager.register_project_source(proj, "svc-a")

    # Create 4 shared docs covering all 4 resolution modes
    # 1) doc_active: v1 (active), v2 (active)
    await ingest_document_versioned(
        filename="Active.md", markdown_content="# A\nv1", project_id=proj, doc_key="doc_active", doc_version="v1", scope="project_shared"
    )
    await ingest_document_versioned(
        filename="Active.md", markdown_content="# A\nv2", project_id=proj, doc_key="doc_active", doc_version="v2", scope="project_shared"
    )

    # 2) doc_approved: v1 (draft -> activated as approved), v2 (auto_approved active)
    await ingest_document_versioned(
        filename="App.md", markdown_content="# App\nv1", project_id=proj, doc_key="doc_approved", doc_version="v1", scope="project_shared", initial_status="draft"
    )
    await activate_document_version(proj, "doc_approved", "v1", source_id="__shared__", approval_status="approved", approved_by="tl")
    await ingest_document_versioned(
        filename="App.md", markdown_content="# App\nv2", project_id=proj, doc_key="doc_approved", doc_version="v2", scope="project_shared", initial_status="draft"
    )

    # 3) doc_pinned: v1, v2 -> pinned to v1
    await ingest_document_versioned(
        filename="Pin.md", markdown_content="# Pin\nv1", project_id=proj, doc_key="doc_pinned", doc_version="v1", scope="project_shared"
    )
    await ingest_document_versioned(
        filename="Pin.md", markdown_content="# Pin\nv2", project_id=proj, doc_key="doc_pinned", doc_version="v2", scope="project_shared"
    )

    # 4) doc_base: v1, v2 -> baseline rel-2.0 pins v1
    await ingest_document_versioned(
        filename="Base.md", markdown_content="# Base\nv1", project_id=proj, doc_key="doc_base", doc_version="v1", scope="project_shared"
    )
    await ingest_document_versioned(
        filename="Base.md", markdown_content="# Base\nv2", project_id=proj, doc_key="doc_base", doc_version="v2", scope="project_shared"
    )
    now_ms = int(time.time() * 1000)
    bl_id = str(uuid.uuid4())
    with tenant_context(proj, "main", source_id=None):
        db.execute(
            "INSERT INTO document_baselines(id, project_id, release_tag, title, branch, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (bl_id, proj, "rel-2.0", "Release 2.0", "main", "frozen", now_ms, now_ms),
        )
        db.execute(
            "INSERT INTO document_baseline_items(id, baseline_id, project_id, source_id, branch, doc_key, version, pinned_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), bl_id, proj, "__shared__", "main", "doc_base", "v1", now_ms),
        )
        db.commit()

    # Bind with each resolution_mode for svc-a
    tenant_manager.bind_shared_doc(proj, "doc_active", target_source_id="svc-a", resolution_mode="latest_active")
    tenant_manager.bind_shared_doc(proj, "doc_approved", target_source_id="svc-a", resolution_mode="latest_approved")
    tenant_manager.bind_shared_doc(proj, "doc_pinned", target_source_id="svc-a", resolution_mode="pinned_version", pinned_version="v1")
    tenant_manager.bind_shared_doc(proj, "doc_base", target_source_id="svc-a", resolution_mode="baseline", baseline_tag="rel-2.0")

    resolved = resolve_bound_shared_docs(proj, source_id="svc-a", branch="main")
    by_key = {r["doc_key"]: r for r in resolved}

    assert by_key["doc_active"]["resolved_version"] == "v2"
    assert by_key["doc_approved"]["resolved_version"] == "v1"
    assert by_key["doc_approved"]["document"]["approval_status"] == "approved"
    assert by_key["doc_pinned"]["resolved_version"] == "v1"
    assert by_key["doc_base"]["resolved_version"] == "v1"
