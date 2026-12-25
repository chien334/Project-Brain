"""Tests and benchmarks for Vector Matrix Cache, SQLite PRAGMAs/Indexes,
DDL memoization, and HSG N+1 / batched-commit optimizations.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pytest

from projectbrain.core import db as db_mod
from projectbrain.core.config import env
from projectbrain.core.db import (
    db,
    ensure_doc_versioning_tables,
    ensure_memory_overlay_tables,
    q,
)
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.core.vector_store import (
    SQLiteVectorStore,
    _VECTOR_MATRIX_CACHE,
    invalidate_vector_cache,
)
from projectbrain.memory import decay as decay_mod
from projectbrain.memory import hsg
from projectbrain.memory.hsg import (
    add_hsg_memory,
    calc_multi_vec_fusion_score,
    compute_tag_match_score,
    expand_via_waypoints,
    hsg_query,
    invalidate_source_query_cache,
)


@pytest.fixture(autouse=True)
def _restore_global_state():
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
    invalidate_vector_cache()
    invalidate_source_query_cache()


def _setup_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    multi_db: bool = False,
    name: str = "perf_master.sqlite",
) -> Path:
    master_path = tmp_path / name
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
    monkeypatch.setattr(env, "min_score", 0.0)
    db.connect()
    invalidate_vector_cache()
    invalidate_source_query_cache()
    return master_path


def _naive_cosine_topk(
    vecs: Dict[str, np.ndarray],
    query: np.ndarray,
    k: int,
    allowed_ids: set[str] | None = None,
) -> List[Dict[str, Any]]:
    q_norm = float(np.linalg.norm(query))
    scored = []
    for vid, v in vecs.items():
        if allowed_ids is not None and vid not in allowed_ids:
            continue
        v_norm = float(np.linalg.norm(v))
        sim = float(np.dot(query, v) / (q_norm * v_norm)) if (q_norm * v_norm) > 0 else 0.0
        scored.append({"id": vid, "similarity": sim})
    scored.sort(key=lambda x: x["similarity"], reverse=True)
    return scored[:k]


# ============================================================================
# 1. SQLiteVectorStore Matrix Cache Correctness, Filtering & Invalidation
# ============================================================================


@pytest.mark.asyncio
async def test_vector_cache_parity_filters_mixed_dims_and_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    master_path = _setup_db(tmp_path, monkeypatch, multi_db=False)
    vs = SQLiteVectorStore()
    rng = np.random.default_rng(42)

    dim = 64
    vectors: Dict[str, np.ndarray] = {}
    users: Dict[str, str] = {}
    rows_to_insert = []
    for i in range(120):
        vid = f"v_{i:04d}"
        uid = f"proj_a:main" if i < 60 else (f"proj_a:feat" if i < 90 else "proj_b:main")
        vec = rng.standard_normal(dim).astype(np.float32)
        if i == 5:
            vec = np.zeros(dim, dtype=np.float32)  # zero-norm edge case
        vectors[vid] = vec
        users[vid] = uid
        rows_to_insert.append((vid, "semantic", uid, vec.tobytes(), dim))

    # Add a mixed-dimension row in the same sector -> must not crash or drop matching-dim rows
    odd_vec = rng.standard_normal(16).astype(np.float32)
    rows_to_insert.append(("v_odd_dim", "semantic", "proj_a:main", odd_vec.tobytes(), 16))

    db.conn.executemany(
        "INSERT OR REPLACE INTO vectors(id, sector, user_id, v, dim) VALUES (?, ?, ?, ?, ?)",
        rows_to_insert,
    )
    db.conn.commit()

    query = rng.standard_normal(dim).astype(np.float32)

    # 1. Unfiltered parity (warm build + cached repeat)
    expected = _naive_cosine_topk(vectors, query, k=15)
    got_cold = await vs.search(query.tolist(), "semantic", k=15)
    got_warm = await vs.search(query.tolist(), "semantic", k=15)
    for got in (got_cold, got_warm):
        assert [r["id"] for r in got] == [r["id"] for r in expected]
        for g, e in zip(got, expected):
            assert g["similarity"] == pytest.approx(e["similarity"], abs=1e-5)

    # 2. Exact user_id filter
    allowed_feat = {vid for vid, u in users.items() if u == "proj_a:feat"}
    expected_feat = _naive_cosine_topk(vectors, query, k=10, allowed_ids=allowed_feat)
    got_feat = await vs.search(query.tolist(), "semantic", k=10, filter={"user_id": "proj_a:feat"})
    assert [r["id"] for r in got_feat] == [r["id"] for r in expected_feat]

    # 3. LIKE wildcard user_id filter
    allowed_proj_a = {vid for vid, u in users.items() if u.startswith("proj_a:")}
    expected_like = _naive_cosine_topk(vectors, query, k=10, allowed_ids=allowed_proj_a)
    got_like = await vs.search(query.tolist(), "semantic", k=10, filter={"user_id": "proj_a:%"})
    assert [r["id"] for r in got_like] == [r["id"] for r in expected_like]

    # 4. Multi-user filter
    got_multi = await vs.search(
        query.tolist(), "semantic", k=50, filter={"user_ids": ["proj_a:feat", "proj_b:main"]}
    )
    assert all(users[r["id"]] in ("proj_a:feat", "proj_b:main") for r in got_multi)
    assert len(got_multi) == 50

    # 5. storeVector insert (exact match -> sim ~ 1.0) immediately visible
    await vs.storeVector("v_exact", "semantic", query.tolist(), dim, user_id="proj_a:main")
    top1 = await vs.search(query.tolist(), "semantic", k=3)
    assert top1[0]["id"] == "v_exact"
    assert top1[0]["similarity"] == pytest.approx(1.0, abs=1e-5)

    # 6. storeVector overwrite existing ID with negated vector -> drops to bottom
    await vs.storeVector("v_exact", "semantic", (-query).tolist(), dim, user_id="proj_a:main")
    after_overwrite = await vs.search(query.tolist(), "semantic", k=3)
    assert after_overwrite[0]["id"] != "v_exact"

    # 7. Raw SQL INSERT on SAME connection (bypassing VectorStore & db.execute) detected immediately
    db.conn.execute(
        "INSERT OR REPLACE INTO vectors(id, sector, user_id, v, dim) VALUES (?, ?, ?, ?, ?)",
        ("v_raw_same", "semantic", "proj_a:main", query.tobytes(), dim),
    )
    db.conn.commit()
    after_raw_insert = await vs.search(query.tolist(), "semantic", k=3)
    assert after_raw_insert[0]["id"] == "v_raw_same"

    # 8. Raw SQL in-place UPDATE on SAME connection (same row count!) detected immediately
    db.conn.execute(
        "UPDATE vectors SET v = ? WHERE id = ?",
        ((-query).tobytes(), "v_raw_same"),
    )
    db.conn.commit()
    after_raw_update = await vs.search(query.tolist(), "semantic", k=3)
    assert after_raw_update[0]["id"] != "v_raw_same"

    # 9. External second connection write detected via PRAGMA data_version
    ext_conn = sqlite3.connect(str(master_path))
    try:
        ext_conn.execute(
            "INSERT OR REPLACE INTO vectors(id, sector, user_id, v, dim) VALUES (?, ?, ?, ?, ?)",
            ("v_ext_conn", "semantic", "proj_a:main", query.tobytes(), dim),
        )
        ext_conn.commit()
    finally:
        ext_conn.close()
    after_ext = await vs.search(query.tolist(), "semantic", k=3)
    assert after_ext[0]["id"] == "v_ext_conn"

    # 10. deleteVector / deleteVectors / deleteByUser / clear
    await vs.deleteVector("v_ext_conn", "semantic")
    assert all(r["id"] != "v_ext_conn" for r in await vs.search(query.tolist(), "semantic", k=5))

    await vs.deleteVectors("v_raw_same")
    assert all(r["id"] != "v_raw_same" for r in await vs.search(query.tolist(), "semantic", k=150))

    await vs.deleteByUser("proj_b:main")
    assert await vs.search(query.tolist(), "semantic", k=10, filter={"user_id": "proj_b:main"}) == []

    await vs.clear("semantic")
    assert await vs.search(query.tolist(), "semantic", k=10) == []

    # 11. Disabled cache fallback matches exact behavior
    await vs.storeVector("v_nocache", "semantic", query.tolist(), dim, user_id="proj_a:main")
    monkeypatch.setenv("PB_VECTOR_CACHE_ENABLED", "false")
    res_nocache = await vs.search(query.tolist(), "semantic", k=5)
    assert res_nocache[0]["id"] == "v_nocache"


@pytest.mark.asyncio
async def test_vector_cache_lru_eviction_and_memory_db(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if db.conn is not None:
        try:
            db.conn.close()
        except Exception:
            pass
    tenant_manager.reset()
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "false")
    monkeypatch.setattr(env, "multi_db_enabled", False)
    monkeypatch.setattr(env, "database_url", "sqlite:///:memory:")
    monkeypatch.setenv("PB_VECTOR_CACHE_MAX_ENTRIES", "4")
    db.conn = None
    db.connect()
    invalidate_vector_cache()

    vs = SQLiteVectorStore()
    vec = [1.0, 0.0, 0.0, 0.0]
    for s_idx in range(6):
        sec = f"sec_{s_idx}"
        await vs.storeVector(f"id_{s_idx}", sec, vec, 4, user_id="u1")
        res = await vs.search(vec, sec, k=1)
        assert res == [{"id": f"id_{s_idx}", "similarity": pytest.approx(1.0, abs=1e-5)}]

    assert len(_VECTOR_MATRIX_CACHE) <= 4


@pytest.mark.asyncio
async def test_vector_store_underscore_is_literal_no_cross_tenant_bleed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """H1 regression: `_` must NOT act as SQL LIKE single-char wildcard."""
    _setup_db(tmp_path, monkeypatch, multi_db=False, name="underscore_h1.sqlite")
    vs = SQLiteVectorStore()
    vec = [1.0, 0.0, 0.0, 0.0]

    await vs.storeVector("id_exact", "semantic", vec, 4, user_id="proj_1")
    await vs.storeVector("id_exact_br", "semantic", vec, 4, user_id="proj_1:main")
    await vs.storeVector("id_alpha", "semantic", vec, 4, user_id="projA1")
    await vs.storeVector("id_alpha_br", "semantic", vec, 4, user_id="projA1:main")
    await vs.storeVector("id_dash", "semantic", vec, 4, user_id="proj-1")
    await vs.storeVector("id_dash_br", "semantic", vec, 4, user_id="proj-1:main")

    for cache_enabled in ("true", "false"):
        monkeypatch.setenv("PB_VECTOR_CACHE_ENABLED", cache_enabled)

        exact_hits = await vs.search(vec, "semantic", k=10, filter={"user_id": "proj_1"})
        assert {r["id"] for r in exact_hits} == {"id_exact"}, f"cache={cache_enabled}"

        prefix_hits = await vs.search(vec, "semantic", k=10, filter={"user_id": "proj_1:%"})
        assert {r["id"] for r in prefix_hits} == {"id_exact_br"}, f"cache={cache_enabled}"

        # Consecutive % collapse behaves identically
        multi_pct_hits = await vs.search(vec, "semantic", k=10, filter={"user_id": "proj_1:%%%"})
        assert {r["id"] for r in multi_pct_hits} == {"id_exact_br"}, f"cache={cache_enabled}"

    # deleteByUser("proj_1") must delete ONLY proj_1, not projA1 or proj-1
    await vs.deleteByUser("proj_1")
    assert await vs.search(vec, "semantic", k=10, filter={"user_id": "proj_1"}) == []
    assert {r["id"] for r in await vs.search(vec, "semantic", k=10, filter={"user_id": "projA1"})} == {"id_alpha"}
    assert {r["id"] for r in await vs.search(vec, "semantic", k=10, filter={"user_id": "proj-1"})} == {"id_dash"}


# ============================================================================
# 2. Benchmark: 20,000 x 384 Vectors (< 150 ms warm cached search)
# ============================================================================


@pytest.mark.asyncio
async def test_vector_search_benchmark_20k_x_384(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_db(tmp_path, monkeypatch, multi_db=False, name="bench_20k.sqlite")
    vs = SQLiteVectorStore()

    n_rows = 20_000
    dim = 384
    rng = np.random.default_rng(123)
    mat = rng.standard_normal((n_rows, dim), dtype=np.float32)
    # Force one known exact hit at row 12345
    query = rng.standard_normal(dim, dtype=np.float32)
    mat[12345] = query

    rows = [
        (f"m_{i:05d}", "semantic", f"proj_{i % 10}:main", mat[i].tobytes(), dim)
        for i in range(n_rows)
    ]
    t_ins = time.perf_counter()
    db.conn.execute("BEGIN")
    db.conn.executemany(
        "INSERT INTO vectors(id, sector, user_id, v, dim) VALUES (?, ?, ?, ?, ?)",
        rows,
    )
    db.conn.execute("COMMIT")
    ins_ms = (time.perf_counter() - t_ins) * 1000.0

    # Cold search (builds matrix cache)
    t_cold = time.perf_counter()
    cold_res = await vs.search(query.tolist(), "semantic", k=10)
    cold_ms = (time.perf_counter() - t_cold) * 1000.0
    assert cold_res[0]["id"] == "m_12345"
    assert cold_res[0]["similarity"] == pytest.approx(1.0, abs=1e-5)

    # Warm cached searches (unfiltered)
    warm_times: List[float] = []
    for _ in range(5):
        t0 = time.perf_counter()
        warm_res = await vs.search(query.tolist(), "semantic", k=10)
        warm_times.append((time.perf_counter() - t0) * 1000.0)
        assert warm_res[0]["id"] == "m_12345"
    best_warm_ms = min(warm_times)
    median_warm_ms = sorted(warm_times)[len(warm_times) // 2]

    # Warm cached search filtered by user_id (2,000 rows)
    t_flt = time.perf_counter()
    flt_res = await vs.search(query.tolist(), "semantic", k=10, filter={"user_id": "proj_5:main"})
    flt_ms = (time.perf_counter() - t_flt) * 1000.0
    assert flt_res[0]["id"] == "m_12345"

    # Non-vector db.execute write (simulating hsg_query reinforcement) must NOT rebuild matrix cache!
    cache_key = next(iter(_VECTOR_MATRIX_CACHE.keys()))
    entry_before = _VECTOR_MATRIX_CACHE[cache_key]
    db.execute(
        "INSERT INTO memories(id, user_id, content, primary_sector, salience, last_seen_at) VALUES (?,?,?,?,?,?)",
        ("mem_touch", "proj_5:main", "hello", "semantic", 0.5, int(time.time() * 1000)),
    )
    db.execute("UPDATE memories SET salience=0.9 WHERE id=?", ("mem_touch",))
    _ = await vs.search(query.tolist(), "semantic", k=5)
    entry_after = _VECTOR_MATRIX_CACHE[cache_key]
    assert entry_after is entry_before, "Non-vector db.execute must preserve vector matrix cache entry!"

    print(
        f"\n[BENCH 20k x 384] insert={ins_ms:.1f}ms | cold={cold_ms:.1f}ms | "
        f"warm_best={best_warm_ms:.2f}ms | warm_med={median_warm_ms:.2f}ms | "
        f"filtered_2k={flt_ms:.2f}ms"
    )
    assert median_warm_ms < 150.0, f"Expected <150ms cached search, got {median_warm_ms:.2f}ms"
    assert flt_ms < 150.0, f"Expected <150ms filtered cached search, got {flt_ms:.2f}ms"


# ============================================================================
# 3. SQLite PRAGMAs, Indexes & DDL Memoization
# ============================================================================


def test_sqlite_pragmas_indexes_and_ddl_memoization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PB_SQLITE_CACHE_KB", raising=False)
    monkeypatch.delenv("PB_SQLITE_MMAP_MB", raising=False)
    _setup_db(tmp_path, monkeypatch, multi_db=True, name="pragma_master.sqlite")

    def _assert_pragmas_and_indexes(conn: sqlite3.Connection, expected_cache: int, expected_mmap: int):
        cache_sz = conn.execute("PRAGMA cache_size").fetchone()[0]
        mmap_sz = conn.execute("PRAGMA mmap_size").fetchone()[0]
        temp_st = conn.execute("PRAGMA temp_store").fetchone()[0]
        busy_to = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        assert cache_sz == expected_cache
        assert mmap_sz == expected_mmap
        assert temp_st == 2  # MEMORY
        assert busy_to == 5000

        idx_names = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert "idx_vectors_sector_user" in idx_names
        assert "idx_doc_units_proj_branch_doc_ver" in idx_names
        assert "idx_memories_segment_col" in idx_names

    # Master DB defaults
    _assert_pragmas_and_indexes(db.conn, -65536, 256 * 1024 * 1024)

    # Tenant DB defaults
    t_conn, is_pg, _, _ = tenant_manager.get_tenant_connection("proj-pragma", "main")
    assert not is_pg
    _assert_pragmas_and_indexes(t_conn, -65536, 256 * 1024 * 1024)

    # Memoization: first call runs DDL, second call performs 0 execute and 0 commit
    ensure_doc_versioning_tables()
    ensure_memory_overlay_tables()

    exec_calls = 0
    commit_calls = 0
    orig_exec = db.execute
    orig_commit = db.commit

    def _count_exec(*args, **kwargs):
        nonlocal exec_calls
        exec_calls += 1
        return orig_exec(*args, **kwargs)

    def _count_commit(*args, **kwargs):
        nonlocal commit_calls
        commit_calls += 1
        return orig_commit(*args, **kwargs)

    monkeypatch.setattr(db, "execute", _count_exec)
    monkeypatch.setattr(db, "commit", _count_commit)
    ensure_doc_versioning_tables()
    ensure_memory_overlay_tables()
    assert exec_calls == 0
    assert commit_calls == 0

    # Custom env overrides
    monkeypatch.setattr(db, "execute", orig_exec)
    monkeypatch.setattr(db, "commit", orig_commit)
    monkeypatch.setenv("PB_SQLITE_CACHE_KB", "-32768")
    monkeypatch.setenv("PB_SQLITE_MMAP_MB", "0")
    _setup_db(tmp_path, monkeypatch, multi_db=False, name="pragma_override.sqlite")
    _assert_pragmas_and_indexes(db.conn, -32768, 0)


# ============================================================================
# 4. hsg_query() Batch Fetch, Zero Per-Candidate N+1 & Single-Commit Reinforce
# ============================================================================


@pytest.mark.asyncio
async def test_hsg_query_eliminates_n_plus_1_and_batches_reinforce_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_db(tmp_path, monkeypatch, multi_db=True, name="hsg_batch.sqlite")
    monkeypatch.setenv("PB_HSG_BATCH_REINFORCE", "true")
    proj = "proj-hsg-batch"
    uid = f"{proj}@__shared__:main"

    mids: List[str] = []
    for i in range(12):
        res = await add_hsg_memory(
            f"Kubernetes deployment rollout guide section {i} with readiness probes and autoscaling.",
            tags=json.dumps(["kubernetes", f"sec{i}"]),
            metadata={
                "doc_key": f"k8s_{i}",
                "scope": "project_shared",
                "source_id": "__shared__",
                "branch": "main",
            },
            user_id=uid,
            source_id="__shared__",
            salience_override=0.3,
            skip_simhash_dedup=True,
        )
        mids.append(res["id"])

    # Add multi-hop waypoints to test batched BFS expansion
    now_ms = int(time.time() * 1000)
    with tenant_context(proj, "main", source_id="__shared__"):
        for i in range(len(mids) - 1):
            db.execute(
                "INSERT OR REPLACE INTO waypoints(src_id, dst_id, user_id, weight, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                (mids[i], mids[i + 1], uid, 0.9, now_ms, now_ms),
            )
        db.commit()

        # Verify expand_via_waypoints batches queries (1 query per BFS level)
        # First test a branching graph: 4 seeds each pointing to 2 targets -> 1 query reaches max_exp=6
        for i in range(4):
            db.execute(
                "INSERT OR REPLACE INTO waypoints(src_id, dst_id, user_id, weight, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                (mids[i], mids[4 + i], uid, 0.9, now_ms, now_ms),
            )
            if 8 + i < len(mids):
                db.execute(
                    "INSERT OR REPLACE INTO waypoints(src_id, dst_id, user_id, weight, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                    (mids[i], mids[8 + i], uid, 0.85, now_ms, now_ms),
                )
        db.commit()

        fetch_calls: List[str] = []
        orig_fetchall = db.fetchall

        def _spy_fetchall(sql: str, params: tuple = ()):
            fetch_calls.append(sql)
            return orig_fetchall(sql, params)

        monkeypatch.setattr(db, "fetchall", _spy_fetchall)
        exp = await expand_via_waypoints(mids[:4], max_exp=6)
        assert len(exp) >= 6
        wp_queries = [s for s in fetch_calls if "waypoints" in s.lower()]
        assert all(" in (" in s.lower() for s in wp_queries)
        assert len(wp_queries) == 1, f"Expected 1 batched BFS query for level 0, got {len(wp_queries)}: {wp_queries}"
        monkeypatch.setattr(db, "fetchall", orig_fetchall)

    # Verify direct helpers skip DB queries when passed preloaded data
    get_mem_calls = 0
    get_vecs_calls = 0
    orig_get_mem = q.get_mem
    orig_get_vecs = hsg.store.getVectorsById

    def _spy_get_mem(mid: str):
        nonlocal get_mem_calls
        get_mem_calls += 1
        return orig_get_mem(mid)

    async def _spy_get_vecs(mid: str):
        nonlocal get_vecs_calls
        get_vecs_calls += 1
        return await orig_get_vecs(mid)

    monkeypatch.setattr(q, "get_mem", _spy_get_mem)
    monkeypatch.setattr(hsg.store, "getVectorsById", _spy_get_vecs)

    tag_sc = await compute_tag_match_score(
        mids[0], {"kubernetes", "rollout"}, mem_tags='["kubernetes","rollout"]'
    )
    assert tag_sc == pytest.approx(1.0)
    assert get_mem_calls == 0

    mvf_sc = await calc_multi_vec_fusion_score(
        mids[0],
        {"semantic": [1.0, 0.0]},
        {"semantic_dimension_weight": 1.0},
        sector_sims={"semantic": 0.75},
    )
    assert mvf_sc == pytest.approx(0.75)
    assert get_vecs_calls == 0

    # Spy on db.commit and on_query_hit(defer_commit=...) during hsg_query
    commit_calls = 0
    defer_flags: List[bool] = []
    in_tx_during_on_hit: List[bool] = []
    orig_commit = db.commit
    orig_on_hit = decay_mod.on_query_hit
    t_conn, _, _, _ = tenant_manager.get_tenant_connection(proj, "main", source_id="__shared__")

    def _spy_commit():
        nonlocal commit_calls
        commit_calls += 1
        return orig_commit()

    async def _spy_on_hit(
        mem_id,
        sector,
        reembed_fn=None,
        defer_commit=False,
        mem=None,
        pending_updates=None,
    ):
        defer_flags.append(bool(defer_commit))
        in_tx_during_on_hit.append(bool(getattr(t_conn, "in_transaction", False)))
        return await orig_on_hit(
            mem_id,
            sector,
            reembed_fn,
            defer_commit=defer_commit,
            mem=mem,
            pending_updates=pending_updates,
        )

    monkeypatch.setattr(db, "commit", _spy_commit)
    monkeypatch.setattr(hsg, "on_query_hit", _spy_on_hit)

    hits = await hsg_query(
        "Kubernetes deployment rollout guide readiness probes",
        k=8,
        f={"user_id": uid, "source_id": "__shared__"},
    )
    assert len(hits) == 8
    assert get_mem_calls == 0, f"Expected 0 q.get_mem calls during hsg_query, got {get_mem_calls}"
    assert get_vecs_calls == 0, f"Expected 0 getVectorsById calls during hsg_query, got {get_vecs_calls}"
    assert commit_calls == 0, f"Expected 0 per-hit db.commit calls with explicit BEGIN/COMMIT, got {commit_calls}"
    assert len(defer_flags) == 8 and all(defer_flags)
    assert len(in_tx_during_on_hit) == 8 and not any(in_tx_during_on_hit), (
        "M3 regression: on_query_hit must run outside SQLite BEGIN write transaction!"
    )

    # Confirm salience reinforcement persisted to SQLite
    with tenant_context(proj, "main", source_id="__shared__"):
        row = orig_get_mem(hits[0]["id"])
        assert row is not None
        assert float(row["salience"]) > 0.3
