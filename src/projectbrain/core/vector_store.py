# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass
from typing import List, Optional, Dict, Any, Tuple, Union
import logging
import os
import re
import sqlite3
import struct
import threading
import numpy as np

from .db import (
    db,
    DB,
    bump_conn_vectors_epoch,
    get_conn_change_state,
)
from .tenant_manager import tenant_manager
from .types import MemRow

logger = logging.getLogger("vector_store")

_VECTOR_CACHE_LOCK = threading.RLock()
_VECTOR_MATRIX_CACHE: "OrderedDict[Tuple[Any, str], _SectorMatrixCacheEntry]" = OrderedDict()
_LIKE_REGEX_CACHE: Dict[str, re.Pattern] = {}


def _is_vector_cache_enabled() -> bool:
    raw = os.getenv("PB_VECTOR_CACHE_ENABLED", "true").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _get_vector_cache_max_entries() -> int:
    raw = os.getenv("PB_VECTOR_CACHE_MAX_ENTRIES", "64").strip()
    try:
        val = int(raw) if raw else 64
    except (TypeError, ValueError):
        val = 64
    return max(4, min(512, val))


def _escape_like_pattern(pattern: str) -> str:
    """Escape literal backslashes and underscores for SQL `LIKE ... ESCAPE '\\'`."""
    collapsed = re.sub(r"%+", "%", pattern)
    return collapsed.replace("\\", "\\\\").replace("_", "\\_")


def _compile_like_regex(pattern: str) -> re.Pattern:
    rx = _LIKE_REGEX_CACHE.get(pattern)
    if rx is not None:
        return rx
    collapsed = re.sub(r"%+", "%", pattern)
    parts = ["^"]
    for ch in collapsed:
        if ch == "%":
            parts.append(".*")
        else:
            parts.append(re.escape(ch))
    parts.append("$")
    rx = re.compile("".join(parts), re.IGNORECASE)
    if len(_LIKE_REGEX_CACHE) >= 256:
        _LIKE_REGEX_CACHE.clear()
    _LIKE_REGEX_CACHE[pattern] = rx
    return rx


def _get_sqlite_data_version(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute("PRAGMA data_version").fetchone()
        return int(row[0]) if row else -1
    except Exception:
        return -1


def _get_sqlite_file_identity(conn: sqlite3.Connection) -> Tuple[str, str]:
    """Return stable cache identity `('file', abs_path)` or `('mem', str(id(conn)))`."""
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for r in rows:
            name = r[1] if not hasattr(r, "keys") else r["name"]
            if name == "main":
                fpath = (r[2] if not hasattr(r, "keys") else r["file"]) or ""
                if fpath and fpath != ":memory:":
                    return ("file", os.path.abspath(fpath))
                break
    except Exception:
        pass
    return ("mem", str(id(conn)))


@dataclass(frozen=True)
class _DimBlock:
    dim: int
    mat_norm: np.ndarray
    ids: Tuple[str, ...]
    user_index: Dict[str, np.ndarray]


@dataclass(frozen=True)
class _SectorMatrixCacheEntry:
    db_key: Any
    sector: str
    blocks: Tuple[_DimBlock, ...]
    total_rows: int
    conn_id: int
    data_version: int
    last_conn_total_changes: int
    last_non_vec_changes: int
    db_vectors_epoch: int


def _build_dim_blocks(rows: List[Any]) -> Tuple[Tuple[_DimBlock, ...], int]:
    """Build immutable L2-normalized float32 matrix blocks grouped by vector dim."""
    if not rows:
        return (), 0

    grouped_blobs: Dict[int, List[bytes]] = {}
    grouped_ids: Dict[int, List[str]] = {}
    grouped_users: Dict[int, List[Optional[str]]] = {}

    for r in rows:
        raw_v = r["v"] if isinstance(r, dict) or hasattr(r, "keys") else r[2]
        if raw_v is None:
            continue
        b = bytes(raw_v)
        actual_dim = len(b) // 4
        if len(b) != actual_dim * 4:
            b = b[: actual_dim * 4]
        rid = r["id"] if isinstance(r, dict) or hasattr(r, "keys") else r[0]
        uid = r["user_id"] if isinstance(r, dict) or hasattr(r, "keys") else r[1]
        grouped_blobs.setdefault(actual_dim, []).append(b)
        grouped_ids.setdefault(actual_dim, []).append(rid)
        grouped_users.setdefault(actual_dim, []).append(uid)

    blocks: List[_DimBlock] = []
    total_rows = 0
    for dim, blobs in grouped_blobs.items():
        n = len(blobs)
        if n == 0:
            continue
        total_rows += n
        if dim > 0:
            mat = np.frombuffer(b"".join(blobs), dtype=np.float32).reshape(n, dim).copy()
            norms = np.linalg.norm(mat, axis=1, keepdims=True)
            safe_norms = np.maximum(norms, np.float32(1e-12))
            mat_norm = (mat / safe_norms).astype(np.float32, copy=False)
        else:
            mat_norm = np.zeros((n, 0), dtype=np.float32)
        mat_norm.flags.writeable = False

        ids_tuple = tuple(grouped_ids[dim])
        users_list = grouped_users[dim]
        uid_buckets: Dict[str, List[int]] = {}
        for idx, uid in enumerate(users_list):
            if uid is not None:
                uid_buckets.setdefault(uid, []).append(idx)
        user_index: Dict[str, np.ndarray] = {}
        for uid, idx_list in uid_buckets.items():
            arr = np.asarray(idx_list, dtype=np.int32)
            arr.flags.writeable = False
            user_index[uid] = arr

        blocks.append(_DimBlock(dim=dim, mat_norm=mat_norm, ids=ids_tuple, user_index=user_index))

    return tuple(blocks), total_rows


def _search_blocks(
    blocks: Tuple[_DimBlock, ...],
    q_u: Optional[np.ndarray],
    q_dim: int,
    k: int,
    filter: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    if k <= 0 or not blocks:
        return []

    uid_filter = filter.get("user_id") if filter else None
    uids_filter = filter.get("user_ids") if filter else None
    like_rx = (
        _compile_like_regex(uid_filter)
        if isinstance(uid_filter, str) and "%" in uid_filter
        else None
    )
    uids_set = (
        set(uids_filter)
        if uids_filter is not None and not uid_filter
        else None
    )

    candidates: List[Tuple[float, str]] = []
    for block in blocks:
        if q_u is not None and block.dim != q_dim:
            continue
        n_block = len(block.ids)
        if n_block == 0:
            continue

        row_idx: Optional[np.ndarray] = None
        if uid_filter:
            if like_rx is not None:
                matched_arrays = [
                    arr
                    for u_key, arr in block.user_index.items()
                    if like_rx.match(u_key)
                ]
                if not matched_arrays:
                    continue
                row_idx = (
                    matched_arrays[0]
                    if len(matched_arrays) == 1
                    else np.concatenate(matched_arrays)
                )
            else:
                row_idx = block.user_index.get(uid_filter)
                if row_idx is None or len(row_idx) == 0:
                    continue
        elif uids_set is not None:
            matched_arrays = [
                block.user_index[u_key]
                for u_key in uids_set
                if u_key in block.user_index
            ]
            if not matched_arrays:
                continue
            row_idx = (
                matched_arrays[0]
                if len(matched_arrays) == 1
                else np.concatenate(matched_arrays)
            )

        if q_u is None or block.dim == 0:
            if row_idx is None:
                for rid in block.ids[:k]:
                    candidates.append((0.0, rid))
            else:
                for i in row_idx[:k]:
                    candidates.append((0.0, block.ids[int(i)]))
            continue

        if row_idx is None or len(row_idx) == n_block:
            sims = block.mat_norm @ q_u
            n_cand = len(sims)
            if n_cand > k:
                top_local = np.argpartition(sims, -k)[-k:]
                order = top_local[np.argsort(sims[top_local])[::-1]]
            else:
                order = np.argsort(sims)[::-1]
            for pos in order:
                candidates.append((float(sims[int(pos)]), block.ids[int(pos)]))
        else:
            sims = block.mat_norm[row_idx] @ q_u
            n_cand = len(sims)
            if n_cand > k:
                top_local = np.argpartition(sims, -k)[-k:]
                order = top_local[np.argsort(sims[top_local])[::-1]]
            else:
                order = np.argsort(sims)[::-1]
            for pos in order:
                orig_i = int(row_idx[int(pos)])
                candidates.append((float(sims[int(pos)]), block.ids[orig_i]))

    if len(candidates) > k or len(blocks) > 1:
        candidates.sort(key=lambda item: item[0], reverse=True)
        candidates = candidates[:k]
    return [{"id": rid, "similarity": sim} for sim, rid in candidates]


def invalidate_vector_cache(
    sector: Optional[str] = None,
    db_key: Optional[Any] = None,
) -> int:
    """Invalidate cached NumPy vector matrices matching optional `db_key` and/or `sector`."""
    removed = 0
    with _VECTOR_CACHE_LOCK:
        if sector is None and db_key is None:
            removed = len(_VECTOR_MATRIX_CACHE)
            _VECTOR_MATRIX_CACHE.clear()
            return removed
        keys_to_drop = [
            key
            for key in _VECTOR_MATRIX_CACHE
            if (db_key is None or key[0] == db_key)
            and (sector is None or key[1] == sector)
        ]
        for key in keys_to_drop:
            _VECTOR_MATRIX_CACHE.pop(key, None)
            removed += 1
    return removed


class VectorRow:
    def __init__(self, id: str, sector: str, vector: List[float], dim: int):
        self.id = id
        self.sector = sector
        self.vector = vector
        self.dim = dim


class VectorStore(ABC):
    @abstractmethod
    async def storeVector(self, id: str, sector: str, vector: List[float], dim: int, user_id: Optional[str] = None): pass

    @abstractmethod
    async def getVectorsById(self, id: str) -> List[VectorRow]: pass

    @abstractmethod
    async def getVector(self, id: str, sector: str) -> Optional[VectorRow]: pass

    @abstractmethod
    async def getVectorsBySector(self, sector: str) -> List[VectorRow]: pass

    @abstractmethod
    async def deleteVectors(self, id: str): pass

    @abstractmethod
    async def search(self, vector: List[float], sector: str, k: int, filter: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]: pass


class SQLiteVectorStore(VectorStore):
    def __init__(self, table_name: str = "vectors"):
        self.table = table_name

    def invalidate_cache(
        self,
        sector: Optional[str] = None,
        db_key: Optional[Any] = None,
    ) -> int:
        return invalidate_vector_cache(sector=sector, db_key=db_key)

    def _resolve_single_sqlite_conn(
        self,
        sector: str,
        filter: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[sqlite3.Connection], Optional[Any]]:
        """Resolve `(sqlite_conn, db_key)` when the query maps cleanly to a single SQLite DB."""
        db.connect()
        probe_sql = f"SELECT id, user_id, v, dim FROM {self.table} WHERE sector=?"
        probe_params: List[Any] = [sector]
        if filter and filter.get("user_id"):
            uid = filter["user_id"]
            if "%" in uid:
                probe_sql += " AND user_id LIKE ? ESCAPE '\\'"
                probe_params.append(_escape_like_pattern(uid))
            else:
                probe_sql += " AND user_id=?"
                probe_params.append(uid)

        route = db._analyze_route(probe_sql, tuple(probe_params))
        conn: Optional[sqlite3.Connection] = None
        is_pg = False
        if route.mode == "master":
            conn = db.conn
            is_pg = db.is_postgres
        elif route.mode == "single" and route.targets:
            proj, br = route.targets[0]
            existing_br = db._resolve_existing_branch(
                proj, br, route.source_id, route.root_only
            )
            if existing_br is None:
                conn = db.conn
                is_pg = db.is_postgres
            else:
                conn, is_pg, _, _ = tenant_manager.get_tenant_connection(
                    proj, existing_br, source_id=route.source_id
                )
        else:
            return None, None

        if is_pg or conn is None or not isinstance(conn, sqlite3.Connection):
            return None, None

        file_ident = _get_sqlite_file_identity(conn)
        return conn, (file_ident, self.table)

    def _get_or_build_matrix_entry(
        self,
        conn: sqlite3.Connection,
        db_key: Any,
        sector: str,
    ) -> _SectorMatrixCacheEntry:
        cache_key = (db_key, sector)
        cur_cid = id(conn)
        cur_dv = _get_sqlite_data_version(conn)
        cur_total_changes = int(getattr(conn, "total_changes", 0) or 0)
        cur_vec_epoch, cur_non_vec = get_conn_change_state(cur_cid)

        with _VECTOR_CACHE_LOCK:
            entry = _VECTOR_MATRIX_CACHE.get(cache_key)
            if entry is not None:
                dv_ok = entry.data_version == cur_dv and cur_dv >= 0
                if entry.conn_id == cur_cid:
                    expected_total = entry.last_conn_total_changes + (
                        cur_non_vec - entry.last_non_vec_changes
                    )
                    changes_ok = (
                        cur_total_changes == expected_total
                        and cur_vec_epoch == entry.db_vectors_epoch
                    )
                else:
                    # Different sqlite3.Connection on the same file: rebuild to catch
                    # any untracked raw SQL writes made on the new connection.
                    changes_ok = False
                if dv_ok and changes_ok:
                    _VECTOR_MATRIX_CACHE.move_to_end(cache_key)
                    return entry
                _VECTOR_MATRIX_CACHE.pop(cache_key, None)

        sql = f"SELECT id, user_id, v, dim FROM {self.table} WHERE sector=?"
        rows = conn.execute(sql, (sector,)).fetchall()
        blocks, total_rows = _build_dim_blocks(rows)

        # Re-read state right after fetch to bind entry snapshot cleanly
        post_dv = _get_sqlite_data_version(conn)
        post_total_changes = int(getattr(conn, "total_changes", 0) or 0)
        post_vec_epoch, post_non_vec = get_conn_change_state(cur_cid)
        new_entry = _SectorMatrixCacheEntry(
            db_key=db_key,
            sector=sector,
            blocks=blocks,
            total_rows=total_rows,
            conn_id=cur_cid,
            data_version=post_dv,
            last_conn_total_changes=post_total_changes,
            last_non_vec_changes=post_non_vec,
            db_vectors_epoch=post_vec_epoch,
        )

        max_entries = _get_vector_cache_max_entries()
        with _VECTOR_CACHE_LOCK:
            _VECTOR_MATRIX_CACHE[cache_key] = new_entry
            _VECTOR_MATRIX_CACHE.move_to_end(cache_key)
            while len(_VECTOR_MATRIX_CACHE) > max_entries:
                _VECTOR_MATRIX_CACHE.popitem(last=False)
        return new_entry

    async def storeVector(self, id: str, sector: str, vector: List[float], dim: int, user_id: Optional[str] = None):
        blob = np.asarray(vector, dtype=np.float32).tobytes()
        sql = f"INSERT OR REPLACE INTO {self.table}(id, sector, user_id, v, dim) VALUES (?, ?, ?, ?, ?)"
        db.execute(sql, (id, sector, user_id, blob, dim))
        db.commit()
        _, db_key = self._resolve_single_sqlite_conn(sector, {"user_id": user_id} if user_id else None)
        bump_conn_vectors_epoch()
        invalidate_vector_cache(sector=sector, db_key=db_key)

    async def getVectorsById(self, id: str) -> List[VectorRow]:
        sql = f"SELECT * FROM {self.table} WHERE id=?"
        rows = db.fetchall(sql, (id,))
        res = []
        for r in rows:
            raw_v = bytes(r["v"])
            cnt = len(raw_v) // 4
            vec = list(struct.unpack(f"{cnt}f", raw_v))
            res.append(VectorRow(r["id"], r["sector"], vec, r["dim"]))
        return res

    async def getVector(self, id: str, sector: str) -> Optional[VectorRow]:
        sql = f"SELECT * FROM {self.table} WHERE id=? AND sector=?"
        r = db.fetchone(sql, (id, sector))
        if not r:
            return None
        raw_v = bytes(r["v"])
        cnt = len(raw_v) // 4
        vec = list(struct.unpack(f"{cnt}f", raw_v))
        return VectorRow(r["id"], r["sector"], vec, r["dim"])

    async def getVectorsBySector(self, sector: str) -> List[VectorRow]:
        sql = f"SELECT * FROM {self.table} WHERE sector=?"
        rows = db.fetchall(sql, (sector,))
        res = []
        for r in rows:
            raw_v = bytes(r["v"])
            cnt = len(raw_v) // 4
            vec = list(struct.unpack(f"{cnt}f", raw_v))
            res.append(VectorRow(r["id"], r["sector"], vec, r["dim"]))
        return res

    async def deleteVector(self, id: str, sector: Optional[str] = None):
        if sector is None:
            await self.deleteVectors(id)
            return
        db.execute(f"DELETE FROM {self.table} WHERE id=? AND sector=?", (id, sector))
        db.commit()
        bump_conn_vectors_epoch()
        invalidate_vector_cache(sector=sector)

    async def deleteVectors(self, id: str):
        db.execute(f"DELETE FROM {self.table} WHERE id=?", (id,))
        db.commit()
        bump_conn_vectors_epoch()
        invalidate_vector_cache()

    async def deleteByUser(self, user_id: str):
        if user_id and "%" in user_id:
            db.execute(
                f"DELETE FROM {self.table} WHERE user_id LIKE ? ESCAPE '\\'",
                (_escape_like_pattern(user_id),),
            )
        else:
            db.execute(f"DELETE FROM {self.table} WHERE user_id=?", (user_id,))
        db.commit()
        bump_conn_vectors_epoch()
        invalidate_vector_cache()

    async def clear(self, sector: Optional[str] = None):
        if sector is not None:
            db.execute(f"DELETE FROM {self.table} WHERE sector=?", (sector,))
            db.commit()
            bump_conn_vectors_epoch()
            invalidate_vector_cache(sector=sector)
        else:
            db.execute(f"DELETE FROM {self.table}")
            db.commit()
            bump_conn_vectors_epoch()
            invalidate_vector_cache()

    async def search(self, vector: List[float], sector: str, k: int, filter: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        if k <= 0:
            return []
        query_vec = np.asarray(vector, dtype=np.float32)
        q_dim = int(query_vec.shape[0]) if query_vec.ndim == 1 else 0
        q_norm = float(np.linalg.norm(query_vec))
        q_u = (query_vec / np.float32(q_norm)).astype(np.float32, copy=False) if q_norm > 0.0 else None

        if _is_vector_cache_enabled():
            conn, db_key = self._resolve_single_sqlite_conn(sector, filter)
            if conn is not None and db_key is not None:
                entry = self._get_or_build_matrix_entry(conn, db_key, sector)
                return _search_blocks(entry.blocks, q_u, q_dim, k, filter=filter)

        # Fallback path (cache disabled, multi-tenant fanout, or non-SQLite connection)
        filter_sql = ""
        params = [sector]
        if filter and filter.get("user_id"):
            uid = filter["user_id"]
            if "%" in uid:
                filter_sql += " AND user_id LIKE ? ESCAPE '\\'"
                params.append(_escape_like_pattern(uid))
            else:
                filter_sql += " AND user_id=?"
                params.append(uid)

        sql = f"SELECT id, user_id, v, dim FROM {self.table} WHERE sector=? {filter_sql}"
        rows = db.fetchall(sql, tuple(params))
        blocks, _ = _build_dim_blocks(rows)
        return _search_blocks(blocks, q_u, q_dim, k, filter=None if (filter and filter.get("user_id")) else filter)
import os

def get_vector_store() -> VectorStore:
    backend = os.getenv("PROJECTBRAIN_VECTOR_STORE", "sqlite")

    if backend == "postgres":
        dsn = os.getenv("PROJECTBRAIN_PG_DSN", "postgresql://user:pass@localhost:5432/db")
        from .vector.postgres import PostgresVectorStore
        logger.info(f"Using PostgresVectorStore at {dsn}")
        return PostgresVectorStore(dsn)

    elif backend == "valkey" or backend == "redis":
        url = os.getenv("PROJECTBRAIN_REDIS_URL", "redis://localhost:6379/0")
        from .vector.valkey import ValkeyVectorStore
        logger.info(f"Using ValkeyVectorStore at {url}")
        return ValkeyVectorStore(url)

    else:
        logger.info("Using SQLiteVectorStore")
        return SQLiteVectorStore()

vector_store = get_vector_store()
