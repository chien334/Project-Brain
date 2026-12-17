"""Tests for M9 fail-closed multi-document filtering (`doc_keys` & `denied_doc_keys`) in HSG retrieval."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Set

import pytest

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.main import Memory
from projectbrain.memory.hsg import (
    add_hsg_memory,
    hsg_query,
    invalidate_source_query_cache,
)


@pytest.fixture(autouse=True)
def _restore_global_db_state():
    yield
    if db.conn is not None:
        try:
            db.conn.close()
        except Exception:
            pass
        db.conn = None
    db.is_postgres = False
    tenant_manager.reset()
    invalidate_source_query_cache()


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, multi_db: bool = True) -> None:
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
    monkeypatch.setattr(env, "min_score", 0.05)
    db.connect()
    invalidate_source_query_cache()


async def _seed_five_docs(proj: str, *, use_shared_source: bool = True) -> Dict[str, str]:
    """Ingest 5 distinct documents (`doc_1`..`doc_5`) with overlapping terms."""
    uid = f"{proj}@__shared__:main" if use_shared_source else proj
    src = "__shared__" if use_shared_source else None
    scope = "project_shared" if use_shared_source else "source"
    doc_ids: Dict[str, str] = {}
    for i in range(1, 6):
        dk = f"doc_{i}"
        content = (
            f"Payment settlement gateway retry protocol specification section {i} "
            f"for {dk} unique_marker_{i}"
        )
        meta: Dict[str, Any] = {
            "doc_key": dk,
            "scope": scope,
            "branch": "main",
        }
        if src:
            meta["source_id"] = src
        res = await add_hsg_memory(
            content,
            metadata=meta,
            user_id=uid,
            source_id=src,
            salience_override=0.8,
            skip_simhash_dedup=True,
        )
        doc_ids[dk] = res["id"]
    return doc_ids


def _hit_doc_keys(hits: List[Dict[str, Any]]) -> Set[str]:
    return {
        str((h.get("metadata") or {}).get("doc_key") or "").strip()
        for h in hits
        if (h.get("metadata") or {}).get("doc_key")
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("use_shared_source", [True, False])
async def test_hsg_doc_scope_allowlist_and_denylist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_shared_source: bool
) -> None:
    _setup_env(tmp_path, monkeypatch)
    proj = f"proj-m9-{'shared' if use_shared_source else 'legacy'}"
    await _seed_five_docs(proj, use_shared_source=use_shared_source)

    # Also add an unkeyed chunk with the same overlapping terms -> must never leak into doc_keys queries
    uid = f"{proj}@__shared__:main" if use_shared_source else proj
    src = "__shared__" if use_shared_source else None
    unkeyed = await add_hsg_memory(
        "Payment settlement gateway retry protocol unkeyed orphan note",
        metadata={"scope": "project_shared" if use_shared_source else "source", "branch": "main"},
        user_id=uid,
        source_id=src,
        salience_override=0.9,
        skip_simhash_dedup=True,
    )

    f_base: Dict[str, Any] = {"user_id": uid}
    if src:
        f_base["source_id"] = src

    query = "Payment settlement gateway retry protocol specification"

    # 1. Unscoped hsg_query returns matches across all 5 docs
    unscoped_hits = await hsg_query(query, k=10, f=dict(f_base))
    assert _hit_doc_keys(unscoped_hits) == {"doc_1", "doc_2", "doc_3", "doc_4", "doc_5"}

    # 2. doc_keys=["doc_2", "doc_4"] returns ONLY chunks from doc_2 & doc_4 (0 leaks)
    scoped_hits = await hsg_query(
        query,
        k=10,
        f=dict(f_base),
        doc_keys=["doc_2", "doc_4"],
    )
    assert _hit_doc_keys(scoped_hits) == {"doc_2", "doc_4"}
    assert unkeyed["id"] not in {h["id"] for h in scoped_hits}
    assert len(scoped_hits) == 2

    # Also verify via f_dict["doc_keys"]
    f_scoped = {**f_base, "doc_keys": ["doc_2", "doc_4"]}
    scoped_via_f = await hsg_query(query, k=10, f=f_scoped)
    assert _hit_doc_keys(scoped_via_f) == {"doc_2", "doc_4"}

    # 3. doc_keys=[] fails closed and returns [] (and whitespace-only also fails closed)
    assert await hsg_query(query, k=10, f=dict(f_base), doc_keys=[]) == []
    assert await hsg_query(query, k=10, f={**f_base, "doc_keys": []}) == []
    assert await hsg_query(query, k=10, f=dict(f_base), doc_keys=["  ", ""]) == []

    # 4. denied_doc_keys=["doc_3"] blocks doc_3 cleanly even on unscoped query
    denied_hits = await hsg_query(
        query,
        k=10,
        f=dict(f_base),
        denied_doc_keys=["doc_3"],
    )
    denied_keys = _hit_doc_keys(denied_hits)
    assert "doc_3" not in denied_keys
    assert denied_keys == {"doc_1", "doc_2", "doc_4", "doc_5"}

    # Combined allowlist + denylist: denylist wins over allowlist
    combo_hits = await hsg_query(
        query,
        k=10,
        f=dict(f_base),
        doc_keys=["doc_2", "doc_3", "doc_4"],
        denied_doc_keys=["doc_3"],
    )
    assert _hit_doc_keys(combo_hits) == {"doc_2", "doc_4"}


@pytest.mark.asyncio
async def test_hsg_doc_scope_cache_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    proj = "proj-m9-cache"
    await _seed_five_docs(proj, use_shared_source=True)

    f_base = {"user_id": f"{proj}@__shared__:main", "source_id": "__shared__"}
    query = "Payment settlement gateway retry protocol specification"

    # 5. Cache isolation: doc_keys=["doc_1"] immediately followed by doc_keys=["doc_2"]
    hits_1 = await hsg_query(query, k=10, f=dict(f_base), doc_keys=["doc_1"])
    assert _hit_doc_keys(hits_1) == {"doc_1"}
    assert len(hits_1) == 1

    hits_2 = await hsg_query(query, k=10, f=dict(f_base), doc_keys=["doc_2"])
    assert _hit_doc_keys(hits_2) == {"doc_2"}
    assert len(hits_2) == 1

    # Empty allowlist immediately after non-empty allowlist must return [] (no cache bleed)
    hits_empty = await hsg_query(query, k=10, f=dict(f_base), doc_keys=[])
    assert hits_empty == []

    # Denylist immediately after unscoped must exclude denied doc (no cache bleed)
    hits_unscoped = await hsg_query(query, k=10, f=dict(f_base))
    assert "doc_3" in _hit_doc_keys(hits_unscoped)

    hits_denied = await hsg_query(
        query, k=10, f=dict(f_base), denied_doc_keys=["doc_3"]
    )
    assert "doc_3" not in _hit_doc_keys(hits_denied)


@pytest.mark.asyncio
async def test_hsg_doc_scope_m8_learned_rules_interaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    proj = "proj-m9-m8"
    await _seed_five_docs(proj, use_shared_source=True)

    uid = f"{proj}@__shared__:main"
    # Project-wide M8 learned rule (scope_type="project")
    proj_rule = await add_hsg_memory(
        "Project-wide rule: Payment settlement gateway retry protocol uses exponential backoff",
        metadata={
            "sector": "reflective",
            "is_learned_rule": True,
            "rule_id": "lr_proj_global",
            "rule_status": "active",
            "visibility": "client_visible",
            "scope_type": "project",
            "target_doc_key": None,
            "source_id": "__shared__",
            "scope": "project_shared",
            "branch": "main",
        },
        user_id=uid,
        source_id="__shared__",
        salience_override=0.95,
        skip_simhash_dedup=True,
    )

    # Doc-scoped M8 learned rule for doc_5 (must be excluded when doc_keys=["doc_2"])
    doc5_rule = await add_hsg_memory(
        "Doc-5 rule: Payment settlement gateway retry protocol limit is 99 for doc_5",
        metadata={
            "sector": "reflective",
            "is_learned_rule": True,
            "rule_id": "lr_doc_5",
            "rule_status": "active",
            "visibility": "client_visible",
            "scope_type": "doc_key",
            "target_doc_key": "doc_5",
            "source_id": "__shared__",
            "scope": "project_shared",
            "branch": "main",
        },
        user_id=uid,
        source_id="__shared__",
        salience_override=0.95,
        skip_simhash_dedup=True,
    )

    # Doc-scoped M8 learned rule for doc_2 (must be included when doc_keys=["doc_2"])
    doc2_rule = await add_hsg_memory(
        "Doc-2 rule: Payment settlement gateway retry protocol limit is 3 for doc_2",
        metadata={
            "sector": "reflective",
            "is_learned_rule": True,
            "rule_id": "lr_doc_2",
            "rule_status": "active",
            "visibility": "client_visible",
            "scope_type": "doc_key",
            "target_doc_key": "doc_2",
            "source_id": "__shared__",
            "scope": "project_shared",
            "branch": "main",
        },
        user_id=uid,
        source_id="__shared__",
        salience_override=0.95,
        skip_simhash_dedup=True,
    )

    # 6. Project-wide rule applies while doc_5 rule is excluded when doc_keys=["doc_2"]
    hits = await hsg_query(
        "Payment settlement gateway retry protocol",
        k=10,
        f={"user_id": uid, "source_id": "__shared__"},
        doc_keys=["doc_2"],
    )
    hit_ids = {h["id"] for h in hits}
    assert proj_rule["id"] in hit_ids
    assert doc2_rule["id"] in hit_ids
    assert doc5_rule["id"] not in hit_ids
    assert _hit_doc_keys(hits) == {"doc_2"}

    # Denied doc_keys=["doc_2"] also excludes doc2_rule (via target_doc_key) and doc_2 chunks
    denied_hits = await hsg_query(
        "Payment settlement gateway retry protocol",
        k=10,
        f={"user_id": uid, "source_id": "__shared__"},
        denied_doc_keys=["doc_2"],
    )
    denied_ids = {h["id"] for h in denied_hits}
    assert doc2_rule["id"] not in denied_ids
    assert "doc_2" not in _hit_doc_keys(denied_hits)
    assert proj_rule["id"] in denied_ids


@pytest.mark.asyncio
async def test_memory_search_forwards_doc_scope_filters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    proj = "proj-m9-main"
    await _seed_five_docs(proj, use_shared_source=True)

    mem = Memory(mode="local")
    uid = f"{proj}@__shared__:main"
    query = "Payment settlement gateway retry protocol specification"

    hits = await mem.search(
        query,
        user_id=uid,
        limit=10,
        source_id="__shared__",
        doc_keys=["doc_1", "doc_4"],
    )
    assert _hit_doc_keys(hits) == {"doc_1", "doc_4"}

    empty_hits = await mem.search(
        query,
        user_id=uid,
        limit=10,
        source_id="__shared__",
        doc_keys=[],
    )
    assert empty_hits == []

    denied_hits = await mem.search(
        query,
        user_id=uid,
        limit=10,
        source_id="__shared__",
        denied_doc_keys=["doc_3", "doc_5"],
    )
    assert _hit_doc_keys(denied_hits) == {"doc_1", "doc_2", "doc_4"}
