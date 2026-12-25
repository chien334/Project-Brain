"""Comprehensive unit tests for RAG chunking, HSG accuracy/metadata reranking,
context budgeting, strict grounding prompts, hybrid PM search knobs, and env overrides.
"""

from __future__ import annotations

import asyncio
import math
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest

from projectbrain.ai import runtime_settings as rs
from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.memory import hsg
from projectbrain.memory.hsg import (
    add_hsg_memory,
    hsg_query,
    invalidate_source_query_cache,
)
from projectbrain.server.routes import pm as pm_routes
from projectbrain.utils.chunking import CPT, chunk_text
from projectbrain.utils.keyword import compute_keyword_overlap


@pytest.fixture(autouse=True)
def _restore_global_db_state():
    orig_url = env.database_url
    orig_multi = getattr(env, "multi_db_enabled", True)
    orig_min = getattr(env, "min_score", 0.0)
    yield
    if db.conn is not None:
        try:
            db.conn.close()
        except Exception:
            pass
        db.conn = None
    db.is_postgres = False
    env.database_url = orig_url
    env.multi_db_enabled = orig_multi
    env.min_score = orig_min
    tenant_manager.reset()
    invalidate_source_query_cache()


def _setup_isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    master_path = tmp_path / "rag_test_master.sqlite"
    if db.conn is not None:
        try:
            db.conn.close()
        except Exception:
            pass
        db.conn = None
    db.is_postgres = False
    tenant_manager.reset()
    monkeypatch.setenv("PB_DB_PATH", str(master_path))
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setattr(env, "database_url", f"sqlite:///{master_path}")
    monkeypatch.setattr(env, "multi_db_enabled", True)
    monkeypatch.setattr(env, "min_score", 0.0)
    db.connect()
    invalidate_source_query_cache()


# ============================================================================
# 1. Recursive Multi-Level Chunking (Tables, Single-Newline, CJK, Unbroken)
# ============================================================================


def test_chunk_text_bounds_large_markdown_table_and_cjk_and_unbroken_line(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv("PB_CHUNK_TARGET_TOKENS", raising=False)
    tgt = 256
    tch = tgt * CPT
    max_allowed = max(tch, int(tch * 1.15))

    # 1. Huge Markdown / Excel table with single newlines only (no blank lines)
    header = "| ColA | ColB | ColC | Description |"
    rows = [f"| R{i:04d} | VAL_{i:04d} | OK | Carriage specification row number {i} details |" for i in range(400)]
    table_text = "\n".join([header] + rows)
    table_chunks = chunk_text(table_text, tgt=tgt, ovr=0.1)
    assert len(table_chunks) > 5
    for c in table_chunks:
        assert 0 < len(c["text"]) <= max_allowed
        assert 0 <= c["start"] <= c["end"] <= len(table_text)

    # 2. Huge Japanese prose with no blank lines and CJK punctuation (。)
    ja_sentence = "キャリッジ標準仕様書には、自動給油装置と手動点検手順の差分が明記されています。"
    ja_text = ja_sentence * 300
    ja_chunks = chunk_text(ja_text, tgt=tgt, ovr=0.1)
    assert len(ja_chunks) > 5
    for c in ja_chunks:
        assert 0 < len(c["text"]) <= max_allowed
        assert 0 <= c["start"] <= c["end"] <= len(ja_text)

    # 3. Single unbroken line with no newlines or sentence punctuation
    blob = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" * 600
    blob_chunks = chunk_text(blob, tgt=tgt, ovr=0.1)
    assert len(blob_chunks) > 10
    for c in blob_chunks:
        assert 0 < len(c["text"]) <= max_allowed
        assert 0 <= c["start"] <= c["end"] <= len(blob)


# ============================================================================
# 2. Keyword Overlap Fix, Generic Tag Pollution & Exact Filename Reranking
# ============================================================================


def test_keyword_overlap_set_matching_prevents_bogus_char_scores():
    query = "CC1.5-2005AB_0.08_HLD_Carriage_standard"
    unrelated = "Manual Lubrication pump valve grease weekly inspection schedule"
    matching = "Overview of CC1.5-2005AB_0.08_HLD_Carriage_standard carriage rail tolerances"

    q_kw = hsg._extract_keyword_set(query)
    unrelated_kw = hsg._extract_keyword_set(unrelated)
    matching_kw = hsg._extract_keyword_set(matching)

    unrelated_score = compute_keyword_overlap(q_kw, unrelated_kw)
    matching_score = compute_keyword_overlap(q_kw, matching_kw)

    assert unrelated_score < 0.25, f"Expected low overlap for unrelated doc, got {unrelated_score}"
    assert matching_score > 0.75, f"Expected high overlap for matching doc, got {matching_score}"
    assert matching_score > unrelated_score + 0.5


@pytest.mark.asyncio
async def test_exact_filename_query_outranks_unrelated_and_supports_min_score(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _setup_isolated_db(tmp_path, monkeypatch)
    proj = "proj-carriage"
    uid = f"{proj}@__shared__:main"

    # Unrelated doc carrying generic ["document"] tag (must NOT beat exact filename match via "file"->"document")
    unrelated = await add_hsg_memory(
        "Manual Lubrication procedure for grease valves, oil pumps, and daily maintenance checks.",
        tags='["document"]',
        metadata={
            "doc_key": "manual-lubrication",
            "filename": "Manual_Lubrication_Guide.pdf",
            "title": "Manual Lubrication Guide",
            "unit_title": "Oil Pump Checks",
            "scope": "project_shared",
            "source_id": "__shared__",
            "branch": "main",
        },
        user_id=uid,
        source_id="__shared__",
        salience_override=0.95,
        skip_simhash_dedup=True,
    )
    carriage = await add_hsg_memory(
        "Rail assembly tolerance and guide block alignment parameters for high load design.",
        tags='["document"]',
        metadata={
            "doc_key": "cc1-5-2005ab-hld-carriage-standard",
            "filename": "CC1.5-2005AB_0.08_HLD_Carriage_standard.xlsx",
            "title": "CC1.5-2005AB_0.08_HLD_Carriage_standard",
            "unit_title": "Carriage Standard Spec",
            "scope": "project_shared",
            "source_id": "__shared__",
            "branch": "main",
        },
        user_id=uid,
        source_id="__shared__",
        salience_override=0.70,
        skip_simhash_dedup=True,
    )

    hits = await hsg_query(
        "What does file CC1.5-2005AB_0.08_HLD_Carriage_standard say?",
        k=10,
        f={"user_id": uid, "source_id": "__shared__", "debug": True},
    )
    assert len(hits) >= 2
    assert hits[0]["id"] == carriage["id"]
    assert hits[0]["score"] > hits[1]["score"] + 0.15
    assert hits[0]["_debug"]["meta_boost"] >= 1.8
    # Unrelated doc's generic "document" tag must NOT inflate tag_match when query has specific entity tokens
    unrelated_hit = next(h for h in hits if h["id"] == unrelated["id"])
    assert unrelated_hit["_debug"]["tag"] == 0.0

    # min_score filtering drops the lower-scoring unrelated doc
    strict_hits = await hsg_query(
        "What does file CC1.5-2005AB_0.08_HLD_Carriage_standard say?",
        k=10,
        f={"user_id": uid, "source_id": "__shared__"},
        min_score=0.80,
    )
    assert {h["id"] for h in strict_hits} == {carriage["id"]}

    # Large k=200 runs cleanly without crashing or truncating
    big_k_hits = await hsg_query(
        "CC1.5-2005AB_0.08_HLD_Carriage_standard",
        k=200,
        f={"user_id": uid, "source_id": "__shared__"},
    )
    assert len(big_k_hits) >= 2
    assert big_k_hits[0]["id"] == carriage["id"]


# ============================================================================
# 3. Context Budgeting (150 Giant Memories), Provenance & Token Guard
# ============================================================================


def test_compact_rag_memory_lines_packs_150_giant_memories_within_budget_with_provenance(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv("PB_RAG_MAX_MEM_CHARS", raising=False)
    monkeypatch.delenv("PB_RAG_MAX_CONTEXT_CHARS", raising=False)
    monkeypatch.setenv("PB_RAG_MAX_CONTEXT_TOKENS", "24000")

    memories: List[Dict[str, Any]] = []
    for i in range(150):
        filler = f"Padding block {i}. " * 400
        if i == 3:
            content = filler + "CRITICAL_CARRIAGE_KEYWORD_999 tolerance is 0.08mm. " + filler
        else:
            content = f"Doc{i} body: " + filler
        memories.append(
            {
                "primary_sector": "semantic",
                "tags": ["spec"],
                "score": 0.95 - (i * 0.002),
                "content": content,
                "metadata": {
                    "filename": f"spec_{i:03d}.xlsx",
                    "doc_key": f"doc-key-{i:03d}",
                    "title": f"Specification {i:03d}",
                    "unit_title": f"Sheet {i:03d}",
                    "doc_version": "v1.2.0",
                },
            }
        )

    stats: Dict[str, Any] = {}
    lines = rs._compact_rag_memory_lines(
        memories,
        include_tags=True,
        query="CRITICAL_CARRIAGE_KEYWORD_999",
        stats_out=stats,
    )
    joined = "\n".join(lines)
    budget_chars = int(24000 * rs._CHARS_PER_TOKEN)

    assert len(lines) >= 20
    assert len(joined) <= budget_chars
    assert stats["estimated_tokens"] <= 24000
    assert stats["included_count"] == len(lines)
    assert stats["dropped_count"] == 150 - len(lines)
    assert stats["truncated_count"] >= 20
    # Provenance header must include file=, title=, section=, ver=, score=
    assert "file=spec_000.xlsx" in lines[0]
    assert "title=Specification 000" in lines[0]
    assert "section=Sheet 000" in lines[0]
    assert "ver=v1.2.0" in lines[0]
    assert "score=0.95" in lines[0]
    # Query-centered windowing finds the keyword deep inside giant chunk #3
    assert any("CRITICAL_CARRIAGE_KEYWORD_999" in ln for ln in lines)


def test_preflight_token_safety_guard_trims_oversized_messages():
    huge_inner = "Line of detailed engineering notes. " * 4000
    msgs = [
        {
            "role": "system",
            "content": (
                "System instructions.\n"
                f"<pb_doc_nonce_deadbeef01234567>\n{huge_inner}\n</pb_doc_nonce_deadbeef01234567>"
            ),
        },
        {"role": "user", "content": "Turn 1 " + ("x" * 6000)},
        {"role": "assistant", "content": "Reply 1 " + ("y" * 6000)},
        {"role": "user", "content": "Final question about Carriage?"},
    ]
    trimmed = rs._enforce_messages_token_budget(msgs, max_context_tokens=4096)
    total_tokens = sum(rs.estimate_prompt_tokens(m["content"]) for m in trimmed)
    assert total_tokens <= 4096
    assert trimmed[-1]["content"] == "Final question about Carriage?"
    assert "</pb_doc_nonce_deadbeef01234567>" in trimmed[0]["content"]


def test_rag_prompt_and_messages_contain_strict_grounding_rules():
    sample_mems = [
        {
            "primary_sector": "semantic",
            "tags": ["spec"],
            "score": 0.91,
            "content": "Carriage load limit is 500kg.",
            "metadata": {
                "filename": "CC1.5-2005AB_0.08_HLD_Carriage_standard.xlsx",
                "title": "Carriage Standard",
                "unit_title": "Limits",
                "doc_version": "v1.0.0",
            },
        }
    ]
    prompt = rs._build_rag_prompt("Explain Carriage standard", sample_mems, [])
    assert "Strict File & Feature Grounding Rules" in prompt
    assert "NEVER silently answer about a different file" in prompt
    assert "list which files/documents WERE actually retrieved" in prompt
    assert "file=CC1.5-2005AB_0.08_HLD_Carriage_standard.xlsx" in prompt
    assert "NEVER mention internal retrieval terms" in prompt

    msgs = rs._build_rag_messages(
        "Follow up on Carriage",
        sample_mems,
        [],
        conversation_history=[{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}],
    )
    assert msgs[0]["role"] == "system"
    assert "Strict File & Feature Grounding Rules" in msgs[0]["content"]
    assert "NEVER silently answer about a different file" in msgs[0]["content"]


# ============================================================================
# 4. PMSearchRequest & Dynamic Environment Variable Knobs
# ============================================================================


def test_pm_search_request_accepts_new_retrieval_fields():
    req = pm_routes.PMSearchRequest(
        query="Carriage standard",
        project_id="proj-x",
        limit=200,
        min_score=0.3,
        max_context_tokens=24000,
        max_chunks_per_doc=3,
    )
    assert req.limit == 200
    assert req.min_score == pytest.approx(0.3)
    assert req.max_context_tokens == 24000
    assert req.max_chunks_per_doc == 3


def test_dynamic_env_overrides_for_all_rag_knobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # PB_CHUNK_TARGET_TOKENS
    monkeypatch.setenv("PB_CHUNK_TARGET_TOKENS", "150")
    long_text = "Sentence number one is clear. " * 100
    chunks = chunk_text(long_text)
    assert len(chunks) > 3
    assert all(len(c["text"]) <= int(150 * CPT * 1.15) for c in chunks)

    # Dynamic getters in runtime_settings
    monkeypatch.setenv("PB_RAG_DEFAULT_LIMIT", "35")
    monkeypatch.setenv("PB_RAG_MAX_LIMIT", "500")
    monkeypatch.setenv("PB_RAG_DEFAULT_MIN_SCORE", "0.42")
    monkeypatch.setenv("PB_RAG_MAX_CONTEXT_TOKENS_CAP", "180000")
    monkeypatch.setenv("PB_RAG_MAX_CONTEXT_TOKENS", "150000")
    monkeypatch.setenv("PB_RAG_MAX_CHUNKS_PER_DOC", "2")
    monkeypatch.setenv("PB_RAG_PINNED_MAX_CHARS", "12345")

    assert rs.get_rag_default_limit() == 35
    assert rs.get_rag_max_limit() == 500
    assert rs.get_rag_default_min_score() == pytest.approx(0.42)
    assert rs.get_rag_max_context_tokens_cap() == 180000
    assert rs.get_rag_max_context_tokens() == 150000
    assert rs.get_rag_max_chunks_per_doc() == 2
    assert rs.get_rag_pinned_max_chars() == 12345

    # PB_RAG_MAX_CHUNKS_PER_DOC caps chunks per document in _compact_rag_memory_lines
    monkeypatch.delenv("PB_RAG_MAX_MEM_CHARS", raising=False)
    monkeypatch.delenv("PB_RAG_MAX_CONTEXT_CHARS", raising=False)
    same_doc_mems = [
        {
            "primary_sector": "semantic",
            "tags": [],
            "content": f"Unique chunk {i} content with enough text to avoid dedup.",
            "metadata": {"doc_key": "noisy-doc", "filename": "noisy.pdf"},
        }
        for i in range(6)
    ]
    lines = rs._compact_rag_memory_lines(same_doc_mems)
    assert len(lines) == 2

    # PB_RAG_DEFAULT_MIN_SCORE & PB_RAG_MAX_LIMIT in hsg_query
    _setup_isolated_db(tmp_path, monkeypatch)
    monkeypatch.setenv("PB_RAG_DEFAULT_MIN_SCORE", "0.99")
    uid = "proj-env-score@__shared__:main"
    asyncio.run(
        add_hsg_memory(
            "Low match unrelated content for env min_score test.",
            metadata={"doc_key": "env-doc", "scope": "project_shared", "source_id": "__shared__", "branch": "main"},
            user_id=uid,
            source_id="__shared__",
            skip_simhash_dedup=True,
        )
    )
    filtered = asyncio.run(
        hsg_query("totally different query tokens", k=10, f={"user_id": uid, "source_id": "__shared__"})
    )
    assert filtered == []

    # Dynamic PMSearchRequest limit > 300 works when PB_RAG_MAX_LIMIT=500
    captured: Dict[str, Any] = {}

    async def _spy_search(query: str, user_id=None, limit=10, **kwargs):
        captured["limit"] = limit
        captured["min_score"] = kwargs.get("min_score")
        return []

    monkeypatch.setattr(pm_routes.mem, "search", _spy_search)
    monkeypatch.setattr(
        pm_routes,
        "_authorize_pm",
        lambda *a, **kw: {"username": "dev", "role": "collaborator", "primary_persona": "developer"},
    )
    monkeypatch.setattr(
        pm_routes,
        "_resolve_pm_doc_scope",
        lambda *a, **kw: {"allowed_doc_keys": None, "denied_doc_keys": [], "working_set_id": None},
    )
    monkeypatch.setattr(pm_routes, "_load_pinned_doc_memories", lambda *a, **kw: ([], []))
    monkeypatch.setattr(pm_routes, "_load_hybrid_lexical_memories", lambda *a, **kw: ([], []))
    monkeypatch.setattr(pm_routes, "lookup_project_graph_matches", lambda *a, **kw: [])
    monkeypatch.setattr(pm_routes, "resolve_cross_source_relations_summary", lambda *a, **kw: [])
    monkeypatch.setattr(pm_routes, "_build_source_document_citations", lambda *a, **kw: [])

    req_450 = pm_routes.PMSearchRequest(query="check limit", project_id="proj-env", limit=450)
    ctx = asyncio.run(pm_routes._prepare_pm_search_context(req_450, None))
    assert captured["limit"] == 450
    assert captured["min_score"] == pytest.approx(0.99)
    assert ctx["retrieval_meta"]["limit"] == 450
    assert ctx["retrieval_meta"]["max_context_tokens"] == 150000
    assert ctx["retrieval_meta"]["budget_tokens"] == 150000
    assert ctx["retrieval_meta"]["max_chunks_per_doc"] == 2


# ============================================================================
# 5. Security & Review Regression Tests (Fence Safety, min_score=0, Hybrid, Word Boundary)
# ============================================================================


def test_preflight_token_guard_preserves_all_doc_and_learned_rules_fences():
    doc_a = "Document A detail line. " * 2500
    doc_b = "Document B detail line. " * 2500
    rules_body = "Verified stakeholder rule line. " * 1500
    huge_plain = "System framing instruction word. " * 2500

    msgs = [
        {
            "role": "system",
            "content": (
                f"{huge_plain}\n"
                f"<pb_learned_rules_1111aaaa2222bbbb>\n{rules_body}\n</pb_learned_rules_1111aaaa2222bbbb>\n"
                f"<pb_doc_nonce_aaaa1111bbbb2222>\n{doc_a}\n</pb_doc_nonce_aaaa1111bbbb2222>\n"
                f"<pb_doc_nonce_cccc3333dddd4444>\n{doc_b}\n</pb_doc_nonce_cccc3333dddd4444>"
            ),
        },
        {"role": "user", "content": "Final question?"},
    ]
    trimmed = rs._enforce_messages_token_budget(msgs, max_context_tokens=2048)
    sys_content = trimmed[0]["content"]
    total_tokens = sum(rs.estimate_prompt_tokens(m["content"]) for m in trimmed)
    assert total_tokens <= 2048
    # Every single opening and closing fence tag MUST remain intact
    for tag in (
        "pb_learned_rules_1111aaaa2222bbbb",
        "pb_doc_nonce_aaaa1111bbbb2222",
        "pb_doc_nonce_cccc3333dddd4444",
    ):
        assert f"<{tag}>" in sys_content, f"Missing opening tag <{tag}>"
        assert f"</{tag}>" in sys_content, f"Missing closing tag </{tag}>"
        assert sys_content.index(f"<{tag}>") < sys_content.index(f"</{tag}>")

    # Small trim_by (< 41 chars) must still shorten inner text cleanly (never grow inner)
    small_inner = "X" * 200
    sm_msgs = [
        {
            "role": "system",
            "content": f"<pb_doc_nonce_deadbeef00001111>{small_inner}</pb_doc_nonce_deadbeef00001111>",
        }
    ]
    sm_out = rs._enforce_messages_token_budget(sm_msgs, max_context_tokens=2048)
    assert len(sm_out[0]["content"]) <= len(sm_msgs[0]["content"])
    assert "</pb_doc_nonce_deadbeef00001111>" in sm_out[0]["content"]


def test_explicit_min_score_zero_overrides_env_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _setup_isolated_db(tmp_path, monkeypatch)
    monkeypatch.setenv("PB_RAG_DEFAULT_MIN_SCORE", "0.99")
    uid = "proj-zero-ms@__shared__:main"
    asyncio.run(
        add_hsg_memory(
            "Low match unrelated content that must still return on explicit min_score=0.0.",
            metadata={"doc_key": "zero-doc", "scope": "project_shared", "source_id": "__shared__", "branch": "main"},
            user_id=uid,
            source_id="__shared__",
            skip_simhash_dedup=True,
        )
    )
    # Without explicit min_score, env default 0.99 filters everything out
    assert asyncio.run(hsg_query("totally unrelated xyz", k=10, f={"user_id": uid, "source_id": "__shared__"})) == []
    # Explicit min_score=0.0 overrides env default 0.99 and returns the candidate
    hits = asyncio.run(
        hsg_query("totally unrelated xyz", k=10, f={"user_id": uid, "source_id": "__shared__"}, min_score=0.0)
    )
    assert len(hits) == 1

    # Verify pm.py ALWAYS forwards explicit min_score=0.0
    captured: Dict[str, Any] = {}

    async def _spy_search(query: str, user_id=None, limit=10, **kwargs):
        captured["has_min_score"] = "min_score" in kwargs
        captured["min_score"] = kwargs.get("min_score")
        return []

    monkeypatch.setattr(pm_routes.mem, "search", _spy_search)
    monkeypatch.setattr(pm_routes, "_authorize_pm", lambda *a, **kw: {"username": "dev", "role": "collaborator", "primary_persona": "developer"})
    monkeypatch.setattr(pm_routes, "_resolve_pm_doc_scope", lambda *a, **kw: {"allowed_doc_keys": None, "denied_doc_keys": [], "working_set_id": None})
    monkeypatch.setattr(pm_routes, "_load_pinned_doc_memories", lambda *a, **kw: ([], []))
    monkeypatch.setattr(pm_routes, "_load_hybrid_lexical_memories", lambda *a, **kw: ([], []))
    monkeypatch.setattr(pm_routes, "lookup_project_graph_matches", lambda *a, **kw: [])
    monkeypatch.setattr(pm_routes, "resolve_cross_source_relations_summary", lambda *a, **kw: [])
    monkeypatch.setattr(pm_routes, "_build_source_document_citations", lambda *a, **kw: [])

    req_zero = pm_routes.PMSearchRequest(query="hello", project_id="proj-zero-ms", min_score=0.0)
    ctx = asyncio.run(pm_routes._prepare_pm_search_context(req_zero, None))
    assert captured["has_min_score"] is True
    assert captured["min_score"] == 0.0
    assert ctx["retrieval_meta"]["min_score"] == 0.0


def test_hybrid_lexical_respects_shared_visibility_min_score_and_dedup(
    monkeypatch: pytest.MonkeyPatch,
):
    content_calls: List[Dict[str, Any]] = []

    monkeypatch.setattr(
        pm_routes.doc_scope_engine,
        "discover_relevant_documents",
        lambda *a, **kw: {
            "candidates": [
                {
                    "doc_key": "shared-spec",
                    "version": "v1",
                    "title": "shared-spec.md",
                    "source_id": "__shared__",
                    "scope": "project_shared",
                    "branch": "main",
                    "visibility": "client_visible",
                    "approval_status": "approved",
                    "relevance_score": 0.9,
                    "matched_unit_titles": ["Overview"],
                },
                {
                    "doc_key": "internal-spec",
                    "version": "v1",
                    "title": "internal-spec.md",
                    "source_id": "__default__",
                    "scope": "source",
                    "branch": "main",
                    "visibility": "internal",
                    "approval_status": "approved",
                    "relevance_score": 0.9,
                    "matched_unit_titles": ["Secrets"],
                },
                {
                    "doc_key": "draft-spec",
                    "version": "v1",
                    "title": "draft-spec.md",
                    "source_id": "__default__",
                    "scope": "source",
                    "branch": "main",
                    "visibility": "client_visible",
                    "approval_status": "draft",
                    "relevance_score": 0.9,
                    "matched_unit_titles": ["Draft"],
                },
            ]
        },
    )

    def _fake_get_content(**kwargs):
        content_calls.append(dict(kwargs))
        return {
            "title": kwargs["doc_key"],
            "filename": f"{kwargs['doc_key']}.md",
            "units": [{"unit_index": 0, "unit_title": "Overview", "markdown_text": "Shared body text."}],
        }

    monkeypatch.setattr(pm_routes.doc_versioning, "get_document_content", _fake_get_content)

    # 1. include_shared_docs=True + visibility_filter="client_visible" -> ONLY shared-spec, source_id="__shared__" preserved!
    mems, keys = pm_routes._load_hybrid_lexical_memories(
        "proj-hyb",
        "shared-spec internal-spec draft-spec",
        account={"username": "client_u", "role": "reader", "primary_persona": "client"},
        scope={"allowed_doc_keys": None, "denied_doc_keys": []},
        branch="main",
        source_id=None,
        eff_limit=10,
        max_chunks_per_doc=2,
        include_shared_docs=True,
        visibility_filter="client_visible",
        eff_min_score=0.0,
    )
    assert keys == ["shared-spec"]
    assert len(mems) == 1
    assert content_calls[0]["source_id"] == "__shared__"

    # 2. include_shared_docs=False skips __shared__ doc
    _mems_no_sh, keys_no_sh = pm_routes._load_hybrid_lexical_memories(
        "proj-hyb",
        "shared-spec",
        account={"username": "dev", "role": "collaborator", "primary_persona": "developer"},
        scope={"allowed_doc_keys": None, "denied_doc_keys": []},
        branch="main",
        source_id=None,
        eff_limit=10,
        max_chunks_per_doc=2,
        include_shared_docs=False,
        visibility_filter=None,
        eff_min_score=0.0,
    )
    assert "shared-spec" not in keys_no_sh

    # 3. eff_min_score=0.99 drops exact hybrid hit (score=0.97)
    mems_ms, keys_ms = pm_routes._load_hybrid_lexical_memories(
        "proj-hyb",
        "shared-spec",
        account={"username": "dev", "role": "collaborator", "primary_persona": "developer"},
        scope={"allowed_doc_keys": None, "denied_doc_keys": []},
        branch="main",
        source_id=None,
        eff_limit=10,
        max_chunks_per_doc=2,
        include_shared_docs=True,
        visibility_filter=None,
        eff_min_score=0.99,
    )
    assert mems_ms == [] and keys_ms == []

    # 4. _merge_hybrid_and_vector_memories deduplicates duplicates INSIDE hybrid_mems too
    dup_h = [
        {"id": "h1", "content": "Same text body here", "metadata": {"doc_key": "d1", "unit_title": "U1"}},
        {"id": "h2", "content": "Same text body here", "metadata": {"doc_key": "d1", "unit_title": "U1"}},
    ]
    merged = pm_routes._merge_hybrid_and_vector_memories(dup_h, [])
    assert len(merged) == 1
    assert merged[0]["id"] == "h1"


def test_metadata_match_boost_enforces_word_boundaries_for_short_stems():
    admin_meta = {"filename": "admin.pdf", "doc_key": "admin", "title": "admin"}
    assert hsg._compute_metadata_match_boost("administrator guide overview", admin_meta) == 0.0
    assert hsg._compute_metadata_match_boost("check admin.pdf permissions", admin_meta) == 2.2
    assert hsg._compute_metadata_match_boost("check admin manual", admin_meta) == 2.2

