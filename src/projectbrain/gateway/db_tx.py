# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Dual-dialect atomic transaction helpers for GES ODC Gateway Master DB."""

from __future__ import annotations

import logging
import re
import threading
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

from ..core.db import db

logger = logging.getLogger("gateway.db_tx")

_SQLITE_WRITE_LOCK = threading.Lock()
_PG_TXN_LOCK = threading.Lock()
_txn_state = threading.local()

_FOR_UPDATE_RE = re.compile(r"\bFOR\s+(?:NO\s+KEY\s+)?UPDATE\b", re.IGNORECASE)


def _exec_ctl(conn: Any, is_pg: bool, sql: str) -> None:
    """Execute transaction-control DDL directly on the Master DB connection.

    Bypasses DB._analyze_route() because core/db.py routes bare
    BEGIN/COMMIT/ROLLBACK statements to the default tenant DB in multi-DB mode.
    """
    if is_pg:
        with conn.cursor() as cur:
            cur.execute(sql)
    else:
        conn.execute(sql)


def _sqlite_in_txn(conn: Any) -> bool:
    return bool(getattr(conn, "in_transaction", True))


@contextmanager
def atomic_txn() -> Iterator[None]:
    """Run Master DB statements inside a true atomic transaction.

    - PostgreSQL (opened with autocommit=True): explicit BEGIN / COMMIT / ROLLBACK
      guarded by _PG_TXN_LOCK for thread safety on the shared psycopg2 connection.
    - SQLite (opened with isolation_level=None): BEGIN IMMEDIATE / COMMIT / ROLLBACK
      serialized under _SQLITE_WRITE_LOCK.
    - Nested calls on the same thread use SQL SAVEPOINTs instead of re-acquiring
      the non-reentrant process lock or prematurely ending the outer transaction.
    """
    depth = int(getattr(_txn_state, "depth", 0) or 0)

    if depth == 0:
        while True:
            db.connect()
            is_pg = bool(db.is_postgres)
            lock = _PG_TXN_LOCK if is_pg else _SQLITE_WRITE_LOCK
            lock.acquire()
            try:
                db.connect()
                if bool(db.is_postgres) == is_pg:
                    break
            except Exception:
                lock.release()
                raise
            lock.release()

        conn = db.conn
        try:
            _exec_ctl(conn, is_pg, "BEGIN" if is_pg else "BEGIN IMMEDIATE")
        except Exception:
            lock.release()
            raise

        _txn_state.depth = 1
        _txn_state.conn = conn
        _txn_state.is_postgres = is_pg
        _txn_state.lock = lock
        try:
            yield
        except BaseException:
            try:
                if is_pg or _sqlite_in_txn(conn):
                    _exec_ctl(conn, is_pg, "ROLLBACK")
            except Exception as rb_exc:
                logger.debug("atomic_txn rollback failed: %s", rb_exc)
            raise
        else:
            if is_pg or _sqlite_in_txn(conn):
                _exec_ctl(conn, is_pg, "COMMIT")
        finally:
            _txn_state.depth = 0
            _txn_state.conn = None
            _txn_state.is_postgres = False
            _txn_state.lock = None
            lock.release()
    else:
        conn = _txn_state.conn
        if db.conn is not conn:
            raise RuntimeError("Database connection changed inside active atomic_txn()")
        is_pg = bool(_txn_state.is_postgres)
        new_depth = depth + 1
        sp_name = f"pb_gw_sp_{new_depth}"
        _exec_ctl(conn, is_pg, f"SAVEPOINT {sp_name}")
        _txn_state.depth = new_depth
        try:
            yield
        except BaseException:
            try:
                if is_pg or _sqlite_in_txn(conn):
                    _exec_ctl(conn, is_pg, f"ROLLBACK TO SAVEPOINT {sp_name}")
                    _exec_ctl(conn, is_pg, f"RELEASE SAVEPOINT {sp_name}")
            except Exception as rb_exc:
                logger.debug("atomic_txn savepoint rollback failed (%s): %s", sp_name, rb_exc)
            raise
        else:
            if is_pg or _sqlite_in_txn(conn):
                _exec_ctl(conn, is_pg, f"RELEASE SAVEPOINT {sp_name}")
        finally:
            _txn_state.depth = depth


def execute_rowcount(sql: str, params: tuple = ()) -> int:
    """Execute SQL via db.execute() and return affected row count across dialects."""
    res = db.execute(sql, params)
    if db.is_postgres:
        return int(getattr(db, "_last_rowcount", 0) or 0)
    return int(getattr(res, "rowcount", 0) or 0)


def fetchone(sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
    """Fetch a single row as a dict from the active database."""
    return db.fetchone(sql, params)


def fetchall(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    """Fetch all matching rows as a list of dicts from the active database."""
    return db.fetchall(sql, params)


def select_for_update(sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
    """Row-locked single-row read for concurrent state transitions.

    - PostgreSQL: appends FOR UPDATE (must be called inside atomic_txn()).
    - SQLite: delegates to plain fetchone() (writes serialized by BEGIN IMMEDIATE).
    """
    db.connect()
    if db.is_postgres:
        if int(getattr(_txn_state, "depth", 0) or 0) <= 0:
            raise RuntimeError("select_for_update() must run inside atomic_txn() on PostgreSQL")
        eff_sql = sql.strip()
        if eff_sql.endswith(";"):
            eff_sql = eff_sql[:-1].rstrip()
        if not _FOR_UPDATE_RE.search(eff_sql):
            eff_sql = f"{eff_sql} FOR UPDATE"
        return fetchone(eff_sql, params)
    return fetchone(sql, params)
