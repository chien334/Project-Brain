# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""SQLite FTS5 full-text search index over `document_units`.

Provides a fail-safe, multi-DB-aware FTS5 layer for fast candidate retrieval
in `discover_relevant_documents()`, `_lookup_shared_doc_unit_matches()`, and
`search_document_history()`.

Automatically disables itself (returning ``False`` / ``[]`` / ``None``) when:
- PostgreSQL is active
- The SQLite build does not include ``ENABLE_FTS5``
- The target connection does not contain ``document_units`` (e.g., Master DB)
- An unexpected SQLite operational error occurs (e.g., read-only DB)
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from ..core.tenant_manager import is_multi_db_enabled, tenant_manager

logger = logging.getLogger(__name__)

FTS_TABLE_NAME = "document_units_fts"
DEFAULT_FTS_CANDIDATE_DOCS = 120
MIN_FTS_CANDIDATE_DOCS = 20
MAX_FTS_CANDIDATE_DOCS = 1000
_IN_BATCH_SIZE = 400
_MAX_QUERY_TOKENS = 24
_MAX_ENSURED_CACHE = 512

_CREATE_FTS_SQL = f"""
CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE_NAME} USING fts5(
    project_id UNINDEXED,
    branch UNINDEXED,
    source_id UNINDEXED,
    doc_key,
    version UNINDEXED,
    unit_index UNINDEXED,
    filename,
    title,
    unit_title,
    markdown_text,
    tokenize='unicode61 remove_diacritics 2'
);
"""

_CJK_RUN_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\uff66-\uff9f]+"
)
_LATIN_TOKEN_RE = re.compile(
    r"[A-Za-z0-9\u00c0-\u024f\u1e00-\u1eff]+",
    re.UNICODE,
)
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")

_QUERY_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "with", "this", "that", "from", "are", "was", "were",
        "have", "has", "had", "not", "but", "you", "your", "can", "will", "would",
        "could", "should", "how", "what", "when", "where", "why", "who", "which",
        "about", "into", "does", "did", "all", "any", "been", "being", "than",
        "then", "them", "they", "their", "there", "these", "those", "some", "more",
        "cua", "của", "và", "các", "cho", "trong", "với", "này", "là", "có",
        "được", "không", "tôi", "về", "những", "một", "đến", "khi", "như",
    }
)

_LOCK = threading.Lock()
_FTS5_AVAILABLE: Optional[bool] = None
_ENSURED_CONNS: Dict[Tuple[int, str], bool] = {}
_ENSURED_PATHS: Set[str] = set()


def get_fts_candidate_docs_limit() -> int:
    """Return `PB_DISCOVER_FTS_CANDIDATE_DOCS` clamped to `[20, 1000]`."""
    raw = os.getenv("PB_DISCOVER_FTS_CANDIDATE_DOCS", str(DEFAULT_FTS_CANDIDATE_DOCS))
    try:
        val = int(str(raw).strip())
    except Exception:
        val = DEFAULT_FTS_CANDIDATE_DOCS
    return max(MIN_FTS_CANDIDATE_DOCS, min(val, MAX_FTS_CANDIDATE_DOCS))


def _check_sqlite_fts5_compile() -> bool:
    global _FTS5_AVAILABLE
    if _FTS5_AVAILABLE is not None:
        return _FTS5_AVAILABLE
    with _LOCK:
        if _FTS5_AVAILABLE is not None:
            return _FTS5_AVAILABLE
        try:
            probe = sqlite3.connect(":memory:")
            try:
                probe.execute("CREATE VIRTUAL TABLE _fts5_probe USING fts5(x)")
            finally:
                probe.close()
            _FTS5_AVAILABLE = True
        except Exception:
            _FTS5_AVAILABLE = False
        return _FTS5_AVAILABLE


def is_fts5_available(db_obj: Any = None) -> bool:
    """Return True if SQLite FTS5 is available and `db_obj` is not PostgreSQL."""
    if db_obj is not None and getattr(db_obj, "is_postgres", False):
        return False
    return _check_sqlite_fts5_compile()


def _normalize_source_id(source_id: Optional[str]) -> str:
    clean = str(source_id or "").strip()
    return clean if clean else "__default__"


def _ctx_source_arg(source_id: Optional[str]) -> Optional[str]:
    norm = _normalize_source_id(source_id)
    if norm in ("__default__", "__shared__"):
        return None
    return norm


def _escape_like(term: str) -> str:
    return (
        str(term or "")
        .replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


def _conn_file_path(conn: sqlite3.Connection) -> str:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for row in rows:
            if row and len(row) >= 3 and row[1] == "main":
                return str(row[2] or "")
    except Exception:
        pass
    return ""


def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ? LIMIT 1",
            (table_name,),
        ).fetchone()
        return row is not None
    except Exception:
        return False


def _resolve_sqlite_conn(
    db_obj: Any,
    project_id: Optional[str] = None,
    branch: Optional[str] = None,
    source_id: Optional[str] = None,
    *,
    allow_provision: bool = False,
) -> Optional[sqlite3.Connection]:
    """Resolve the active raw `sqlite3.Connection`, returning None for Postgres/missing DB."""
    if not _check_sqlite_fts5_compile():
        return None

    if isinstance(db_obj, sqlite3.Connection):
        return db_obj

    if db_obj is not None and getattr(db_obj, "is_postgres", False):
        return None

    if project_id is not None:
        eff_branch = str(branch or "main").strip() or "main"
        ctx_src = _ctx_source_arg(source_id)
        try:
            if not allow_provision and is_multi_db_enabled():
                if not tenant_manager.has_branch(project_id, eff_branch, source_id=ctx_src):
                    return None
            t_conn, t_is_pg, _, _ = tenant_manager.get_tenant_connection(
                project_id,
                eff_branch,
                source_id=ctx_src,
            )
            if t_is_pg or not isinstance(t_conn, sqlite3.Connection):
                return None
            return t_conn
        except Exception as exc:
            logger.debug("doc_fts connection resolution failed for %s:%s: %s", project_id, eff_branch, exc)
            return None

    raw_conn = getattr(db_obj, "conn", None) if db_obj is not None else None
    if isinstance(raw_conn, sqlite3.Connection):
        return raw_conn
    return None


def _invalidate_conn_cache(conn: sqlite3.Connection) -> None:
    cid = id(conn)
    path = _conn_file_path(conn)
    with _LOCK:
        for k in [k for k in _ENSURED_CONNS if k[0] == cid]:
            _ENSURED_CONNS.pop(k, None)
        if path:
            _ENSURED_PATHS.discard(path)


def ensure_doc_units_fts(
    db_obj: Any,
    *,
    project_id: Optional[str] = None,
    branch: Optional[str] = None,
    source_id: Optional[str] = None,
    allow_provision: bool = False,
) -> bool:
    """Create `document_units_fts` once per SQLite DB connection/file."""
    conn = _resolve_sqlite_conn(
        db_obj,
        project_id=project_id,
        branch=branch,
        source_id=source_id,
        allow_provision=allow_provision,
    )
    if conn is None:
        return False

    path = _conn_file_path(conn)
    cache_key = (id(conn), path)
    with _LOCK:
        if cache_key in _ENSURED_CONNS:
            return True
        if path and path in _ENSURED_PATHS:
            _ENSURED_CONNS[cache_key] = True
            return True

    try:
        # Never create FTS5 on Master DB or connections lacking `document_units`
        if not _has_table(conn, "document_units"):
            return False
        conn.execute(_CREATE_FTS_SQL)
        conn.commit()
    except Exception as exc:
        logger.debug("ensure_doc_units_fts disabled for DB (%s): %s", path or "memory", exc)
        return False

    with _LOCK:
        if len(_ENSURED_CONNS) >= _MAX_ENSURED_CACHE:
            _ENSURED_CONNS.clear()
        _ENSURED_CONNS[cache_key] = True
        if path:
            _ENSURED_PATHS.add(path)
    return True


def _extract_query_terms(query: str) -> Tuple[List[str], List[str]]:
    """Split query into `(fts_terms, cjk_terms)` for hybrid Unicode/CJK FTS5 lookup."""
    clean = str(query or "").strip()
    if not clean:
        return [], []

    cjk_terms: List[str] = []
    seen_cjk: Set[str] = set()
    for match in _CJK_RUN_RE.finditer(clean):
        run = match.group(0)
        if not run:
            continue
        if run not in seen_cjk:
            seen_cjk.add(run)
            cjk_terms.append(run)
        if len(run) >= 3:
            for size in (2,):
                for idx in range(len(run) - size + 1):
                    sub = run[idx : idx + size]
                    if sub not in seen_cjk:
                        seen_cjk.add(sub)
                        cjk_terms.append(sub)
                    if len(cjk_terms) >= 8:
                        break
                if len(cjk_terms) >= 8:
                    break
        if len(cjk_terms) >= 8:
            break

    # Extract exact identifier / filename tokens AND camelCase-split subtokens
    raw_tokens: List[str] = []
    for m in _LATIN_TOKEN_RE.finditer(clean):
        tok = m.group(0)
        if not tok:
            continue
        raw_tokens.append(tok)
        split = _CAMEL_BOUNDARY_RE.sub(r"\1 \2", tok)
        if split != tok:
            for sub in split.split():
                if sub and sub != tok:
                    raw_tokens.append(sub)

    non_single = [t for t in raw_tokens if len(t) >= 2]
    pool = non_single if non_single else raw_tokens

    non_stop = [t for t in pool if t.lower() not in _QUERY_STOPWORDS]
    final_pool = non_stop if non_stop else pool

    fts_terms: List[str] = []
    seen_low: Set[str] = set()
    for tok in final_pool:
        low = tok.lower()
        if low in seen_low:
            continue
        seen_low.add(low)
        fts_terms.append(tok)
        if len(fts_terms) >= _MAX_QUERY_TOKENS:
            break

    return fts_terms, cjk_terms


def _quote_fts_token(token: str) -> str:
    escaped = str(token).replace('"', '""')
    return f'"{escaped}"'


def _build_fts_match_expr(fts_terms: Sequence[str]) -> str:
    """Build a safe, injection-proof FTS5 MATCH query string."""
    clauses: List[str] = []
    seen: Set[str] = set()
    for tok in fts_terms:
        low = tok.lower()
        if low in seen:
            continue
        seen.add(low)
        quoted = _quote_fts_token(tok)
        # Prefix match on longer tokens & stems for filenames/identifiers
        clause = f"{quoted}*" if len(tok) >= 3 else quoted
        clauses.append(clause)
        # Vietnamese `đ` is not folded by Unicode combining-diacritic stripping (`remove_diacritics 2`).
        if low.startswith("d") and len(tok) >= 3 and "đ" not in low:
            vi_tok = "đ" + tok[1:]
            vi_low = vi_tok.lower()
            if vi_low not in seen:
                seen.add(vi_low)
                clauses.append(f"{_quote_fts_token(vi_tok)}*")
        if len(clauses) >= _MAX_QUERY_TOKENS + 6:
            break
    return " OR ".join(clauses)


def sync_doc_version_fts(
    db_obj: Any,
    project_id: str,
    branch: str,
    source_id: Optional[str],
    doc_key: str,
    version: str,
    filename: Optional[str],
    title: Optional[str],
    units: Sequence[Dict[str, Any]],
) -> bool:
    """Replace FTS5 rows for an active document version (fail-safe)."""
    norm_src = _normalize_source_id(source_id)
    proj = str(project_id or "").strip()
    br = str(branch or "main").strip() or "main"
    dk = str(doc_key or "").strip()
    ver = str(version or "").strip()
    if not proj or not dk or not ver:
        return False

    conn = _resolve_sqlite_conn(
        db_obj,
        project_id=proj,
        branch=br,
        source_id=norm_src,
        allow_provision=False,
    )
    if conn is None:
        return False
    if not ensure_doc_units_fts(conn):
        return False

    fname_val = str(filename or "")
    title_val = str(title or "")
    rows_to_insert = [
        (
            proj,
            br,
            norm_src,
            dk,
            ver,
            int(u.get("unit_index") or 0),
            fname_val,
            title_val,
            str(u.get("unit_title") or ""),
            str(u.get("markdown_text") or ""),
        )
        for u in (units or [])
    ]

    try:
        conn.execute(
            f"DELETE FROM {FTS_TABLE_NAME} "
            "WHERE project_id = ? AND branch = ? AND source_id = ? "
            "AND doc_key = ? AND version = ?",
            (proj, br, norm_src, dk, ver),
        )
        if rows_to_insert:
            conn.executemany(
                f"INSERT INTO {FTS_TABLE_NAME}("
                "project_id, branch, source_id, doc_key, version, unit_index, "
                "filename, title, unit_title, markdown_text"
                ") VALUES (?,?,?,?,?,?,?,?,?,?)",
                rows_to_insert,
            )
        conn.commit()
        return True
    except sqlite3.OperationalError as exc:
        _invalidate_conn_cache(conn)
        logger.debug("sync_doc_version_fts failed for %s@%s: %s", dk, ver, exc)
        return False
    except Exception as exc:
        logger.debug("sync_doc_version_fts failed for %s@%s: %s", dk, ver, exc)
        return False


def delete_doc_version_fts(
    db_obj: Any,
    project_id: str,
    branch: str,
    source_id: Optional[str],
    doc_key: str,
    version: Optional[str] = None,
) -> bool:
    """Remove deleted/archived/superseded rows from `document_units_fts` (fail-safe)."""
    norm_src = _normalize_source_id(source_id)
    proj = str(project_id or "").strip()
    br = str(branch or "main").strip() or "main"
    dk = str(doc_key or "").strip()
    if not proj or not dk:
        return False

    conn = _resolve_sqlite_conn(
        db_obj,
        project_id=proj,
        branch=br,
        source_id=norm_src,
        allow_provision=False,
    )
    if conn is None:
        return False
    if not ensure_doc_units_fts(conn):
        return False

    try:
        if version is not None and str(version).strip():
            conn.execute(
                f"DELETE FROM {FTS_TABLE_NAME} "
                "WHERE project_id = ? AND branch = ? AND source_id = ? "
                "AND doc_key = ? AND version = ?",
                (proj, br, norm_src, dk, str(version).strip()),
            )
        else:
            conn.execute(
                f"DELETE FROM {FTS_TABLE_NAME} "
                "WHERE project_id = ? AND branch = ? AND source_id = ? "
                "AND doc_key = ?",
                (proj, br, norm_src, dk),
            )
        conn.commit()
        return True
    except sqlite3.OperationalError as exc:
        _invalidate_conn_cache(conn)
        logger.debug("delete_doc_version_fts failed for %s: %s", dk, exc)
        return False
    except Exception as exc:
        logger.debug("delete_doc_version_fts failed for %s: %s", dk, exc)
        return False


def ensure_fts_populated(
    db_obj: Any,
    project_id: str,
    branch: str,
    source_id: Optional[str] = None,
) -> bool:
    """Lazily backfill `document_units_fts` once if empty while active docs exist."""
    proj = str(project_id or "").strip()
    br = str(branch or "main").strip() or "main"
    if not proj:
        return False

    conn = _resolve_sqlite_conn(
        db_obj,
        project_id=proj,
        branch=br,
        source_id=source_id,
        allow_provision=False,
    )
    if conn is None:
        return False
    if not ensure_doc_units_fts(conn):
        return False

    norm_src_filter = (
        _normalize_source_id(source_id)
        if source_id is not None and str(source_id).strip()
        else None
    )

    try:
        with _LOCK:
            if norm_src_filter is not None:
                missing_sources: List[str] = []
                has_fts = conn.execute(
                    f"SELECT 1 FROM {FTS_TABLE_NAME} "
                    "WHERE project_id = ? AND branch = ? AND source_id = ? LIMIT 1",
                    (proj, br, norm_src_filter),
                ).fetchone()
                if has_fts is None:
                    has_active = conn.execute(
                        "SELECT 1 FROM document_versions "
                        "WHERE project_id = ? AND branch = ? "
                        "AND COALESCE(source_id, '__default__') = ? "
                        "AND status = 'active' LIMIT 1",
                        (proj, br, norm_src_filter),
                    ).fetchone()
                    if has_active is not None:
                        missing_sources.append(norm_src_filter)
            else:
                active_src_rows = conn.execute(
                    "SELECT DISTINCT COALESCE(source_id, '__default__') "
                    "FROM document_versions "
                    "WHERE project_id = ? AND branch = ? AND status = 'active'",
                    (proj, br),
                ).fetchall()
                missing_sources = []
                for srow in active_src_rows:
                    sid = _normalize_source_id(srow[0] if srow else None)
                    has_fts = conn.execute(
                        f"SELECT 1 FROM {FTS_TABLE_NAME} "
                        "WHERE project_id = ? AND branch = ? AND source_id = ? LIMIT 1",
                        (proj, br, sid),
                    ).fetchone()
                    if has_fts is None:
                        missing_sources.append(sid)

            if not missing_sources:
                return True

            # Single set-based INSERT ... SELECT backfill per missing source bucket (active versions only)
            for sid in missing_sources:
                conn.execute(
                    f"INSERT INTO {FTS_TABLE_NAME}("
                    "project_id, branch, source_id, doc_key, version, unit_index, "
                    "filename, title, unit_title, markdown_text"
                    ") "
                    "SELECT du.project_id, du.branch, COALESCE(du.source_id, '__default__'), "
                    "du.doc_key, du.version, du.unit_index, "
                    "COALESCE(dv.filename, ''), COALESCE(dv.title, ''), "
                    "COALESCE(du.unit_title, ''), COALESCE(du.markdown_text, '') "
                    "FROM document_units du "
                    "JOIN document_versions dv "
                    "  ON dv.project_id = du.project_id "
                    " AND COALESCE(dv.source_id, '__default__') = COALESCE(du.source_id, '__default__') "
                    " AND dv.branch = du.branch "
                    " AND dv.doc_key = du.doc_key "
                    " AND dv.version = du.version "
                    "WHERE du.project_id = ? AND du.branch = ? "
                    "  AND COALESCE(du.source_id, '__default__') = ? "
                    "  AND dv.status = 'active'",
                    (proj, br, sid),
                )
            conn.commit()
        return True
    except sqlite3.OperationalError as exc:
        _invalidate_conn_cache(conn)
        logger.debug("ensure_fts_populated failed for %s:%s: %s", proj, br, exc)
        return False
    except Exception as exc:
        logger.debug("ensure_fts_populated failed for %s:%s: %s", proj, br, exc)
        return False


def _search_cjk_like_units(
    conn: sqlite3.Connection,
    proj: str,
    br: str,
    cjk_terms: Sequence[str],
    *,
    limit: int,
    allowed_set: Optional[Set[str]] = None,
    shared_only: bool = False,
    source_id: Optional[str] = None,
    doc_key: Optional[str] = None,
    include_superseded: bool = False,
) -> List[Dict[str, Any]]:
    """Bounded SQL LIKE fallback for CJK terms that `unicode61` does not segment."""
    if not cjk_terms:
        return []

    like_clauses: List[str] = []
    like_params: List[Any] = []
    for ct in cjk_terms[:6]:
        pat = f"%{_escape_like(ct)}%"
        like_clauses.append(
            "(du.unit_title LIKE ? ESCAPE '\\' "
            "OR du.markdown_text LIKE ? ESCAPE '\\' "
            "OR COALESCE(dv.filename, '') LIKE ? ESCAPE '\\' "
            "OR COALESCE(dv.title, '') LIKE ? ESCAPE '\\')"
        )
        like_params.extend([pat, pat, pat, pat])

    clauses = [
        "du.project_id = ?",
        "du.branch = ?",
        "dv.status != 'archived'" if include_superseded else "dv.status = 'active'",
        f"({' OR '.join(like_clauses)})",
    ]
    params: List[Any] = [proj, br, *like_params]

    if shared_only:
        clauses.append("(dv.scope = 'project_shared' OR COALESCE(du.source_id, '__default__') = '__shared__')")
    elif source_id is not None and str(source_id).strip():
        clauses.append("COALESCE(du.source_id, '__default__') = ?")
        params.append(_normalize_source_id(source_id))

    if doc_key:
        clauses.append("du.doc_key = ?")
        params.append(str(doc_key).strip())

    if allowed_set is not None and len(allowed_set) <= _IN_BATCH_SIZE:
        sorted_allowed = sorted(allowed_set)
        ph = ",".join("?" for _ in sorted_allowed)
        clauses.append(f"du.doc_key IN ({ph})")
        params.extend(sorted_allowed)

    sql_limit = max(limit * 3, 60)
    params.append(sql_limit)

    sql = (
        "SELECT du.doc_key, du.version, COALESCE(dv.filename, '') AS filename, "
        "COALESCE(dv.title, '') AS title, COALESCE(du.source_id, '__default__') AS source_id, "
        "du.branch, du.unit_index, COALESCE(du.unit_title, '') AS unit_title, "
        "COALESCE(du.markdown_text, '') AS markdown_text, dv.status, dv.approval_status, "
        "COALESCE(dv.doc_role, 'general') AS doc_role, "
        "COALESCE(dv.folder_path, '/') AS folder_path, dv.created_at, du.id AS unit_id, "
        "du.unit_type, du.unit_sha256 "
        "FROM document_units du "
        "JOIN document_versions dv "
        "  ON dv.project_id = du.project_id "
        " AND COALESCE(dv.source_id, '__default__') = COALESCE(du.source_id, '__default__') "
        " AND dv.branch = du.branch "
        " AND dv.doc_key = du.doc_key "
        " AND dv.version = du.version "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY dv.created_at DESC, du.unit_index ASC "
        "LIMIT ?"
    )
    rows = conn.execute(sql, tuple(params)).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        dk = str(r[0] or "")
        if allowed_set is not None and dk not in allowed_set:
            continue
        out.append(
            {
                "doc_key": dk,
                "version": str(r[1] or ""),
                "filename": str(r[2] or ""),
                "title": str(r[3] or ""),
                "source_id": str(r[4] or "__default__"),
                "branch": str(r[5] or br),
                "unit_index": int(r[6] or 0),
                "unit_title": str(r[7] or ""),
                "markdown_text": str(r[8] or ""),
                "status": str(r[9] or "active"),
                "approval_status": str(r[10] or "auto_approved"),
                "doc_role": str(r[11] or "general"),
                "folder_path": str(r[12] or "/"),
                "created_at": r[13],
                "id": r[14],
                "unit_type": r[15],
                "unit_sha256": r[16],
                "bm25_score": -1.0,
            }
        )
        if len(out) >= limit:
            break
    return out


def search_candidate_doc_keys_or_none(
    db_obj: Any,
    project_id: str,
    branch: str,
    query: str,
    *,
    limit: Optional[int] = None,
    allowed_doc_keys: Optional[Sequence[str]] = None,
    shared_only: bool = False,
    source_id: Optional[str] = None,
) -> Optional[List[str]]:
    """Return top candidate `doc_key`s from FTS5, or ``None`` if FTS5 is unavailable/failed."""
    eff_limit = (
        max(1, min(int(limit), MAX_FTS_CANDIDATE_DOCS))
        if limit is not None
        else get_fts_candidate_docs_limit()
    )
    proj = str(project_id or "").strip()
    br = str(branch or "main").strip() or "main"
    if not proj:
        return None

    allowed_set: Optional[Set[str]] = None
    if allowed_doc_keys is not None:
        allowed_set = {str(k).strip() for k in allowed_doc_keys if str(k).strip()}
        if not allowed_set:
            return []

    conn = _resolve_sqlite_conn(
        db_obj,
        project_id=proj,
        branch=br,
        source_id=source_id,
        allow_provision=False,
    )
    if conn is None:
        return None
    if not ensure_fts_populated(conn, proj, br, source_id="__shared__" if shared_only else source_id):
        return None

    fts_terms, cjk_terms = _extract_query_terms(query)
    if not fts_terms and not cjk_terms:
        return []

    ordered_keys: List[str] = []
    seen_keys: Set[str] = set()

    try:
        # CJK queries supplement FTS5 via bounded SQL LIKE
        if cjk_terms:
            cjk_rows = _search_cjk_like_units(
                conn,
                proj,
                br,
                cjk_terms,
                limit=eff_limit,
                allowed_set=allowed_set,
                shared_only=shared_only,
                source_id=source_id,
                include_superseded=False,
            )
            for row in cjk_rows:
                dk = row["doc_key"]
                if dk and dk not in seen_keys:
                    seen_keys.add(dk)
                    ordered_keys.append(dk)

        match_expr = _build_fts_match_expr(fts_terms)
        if match_expr:
            clauses = [
                f"{FTS_TABLE_NAME} MATCH ?",
                f"{FTS_TABLE_NAME}.project_id = ?",
                f"{FTS_TABLE_NAME}.branch = ?",
                "dv.status = 'active'",
            ]
            params: List[Any] = [match_expr, proj, br]

            if shared_only:
                clauses.append(
                    f"({FTS_TABLE_NAME}.source_id = '__shared__' OR dv.scope = 'project_shared')"
                )
            elif source_id is not None and str(source_id).strip():
                clauses.append(f"{FTS_TABLE_NAME}.source_id = ?")
                params.append(_normalize_source_id(source_id))

            use_sql_in = allowed_set is not None and len(allowed_set) <= _IN_BATCH_SIZE
            if use_sql_in and allowed_set is not None:
                sorted_allowed = sorted(allowed_set)
                ph = ",".join("?" for _ in sorted_allowed)
                clauses.append(f"{FTS_TABLE_NAME}.doc_key IN ({ph})")
                params.extend(sorted_allowed)

            # Fetch extra unit rows because multiple units can belong to the same doc_key
            fetch_units = min(max(eff_limit * 6, 300), 4000)
            params.append(fetch_units)

            sql = (
                f"SELECT {FTS_TABLE_NAME}.doc_key, "
                f"bm25({FTS_TABLE_NAME}, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 10.0, 8.0, 6.0, 1.0) AS score "
                f"FROM {FTS_TABLE_NAME} "
                "JOIN document_versions dv "
                f"  ON dv.project_id = {FTS_TABLE_NAME}.project_id "
                f" AND COALESCE(dv.source_id, '__default__') = {FTS_TABLE_NAME}.source_id "
                f" AND dv.branch = {FTS_TABLE_NAME}.branch "
                f" AND dv.doc_key = {FTS_TABLE_NAME}.doc_key "
                f" AND dv.version = {FTS_TABLE_NAME}.version "
                f"WHERE {' AND '.join(clauses)} "
                "ORDER BY score ASC "
                "LIMIT ?"
            )
            for row in conn.execute(sql, tuple(params)).fetchall():
                dk = str(row[0] or "").strip()
                if not dk:
                    continue
                if allowed_set is not None and dk not in allowed_set:
                    continue
                if dk not in seen_keys:
                    seen_keys.add(dk)
                    ordered_keys.append(dk)
                    if len(ordered_keys) >= eff_limit:
                        break
    except sqlite3.OperationalError as exc:
        logger.debug("search_candidate_doc_keys failed for %s:%s (%s): %s", proj, br, query, exc)
        return None
    except Exception as exc:
        logger.debug("search_candidate_doc_keys error for %s:%s: %s", proj, br, exc)
        return None

    return ordered_keys[:eff_limit]


def search_candidate_doc_keys(
    db_obj: Any,
    project_id: str,
    branch: str,
    query: str,
    limit: Optional[int] = None,
    allowed_doc_keys: Optional[Sequence[str]] = None,
    shared_only: bool = False,
    source_id: Optional[str] = None,
) -> List[str]:
    """Return top candidate `doc_key`s from FTS5 (empty list on failure/unavailability)."""
    res = search_candidate_doc_keys_or_none(
        db_obj,
        project_id,
        branch,
        query,
        limit=limit,
        allowed_doc_keys=allowed_doc_keys,
        shared_only=shared_only,
        source_id=source_id,
    )
    return res if res is not None else []


def search_unit_matches_fts_or_none(
    db_obj: Any,
    project_id: str,
    branch: str,
    query: str,
    *,
    limit: int = 20,
    shared_only: bool = False,
    source_id: Optional[str] = None,
    doc_key: Optional[str] = None,
) -> Optional[List[Dict[str, Any]]]:
    """Return BM25-ranked active unit matches from FTS5 + `document_versions`, or ``None`` if unavailable."""
    eff_limit = max(1, min(int(limit or 20), 1000))
    proj = str(project_id or "").strip()
    br = str(branch or "main").strip() or "main"
    if not proj:
        return None

    conn = _resolve_sqlite_conn(
        db_obj,
        project_id=proj,
        branch=br,
        source_id="__shared__" if shared_only else source_id,
        allow_provision=False,
    )
    if conn is None:
        return None
    if not ensure_fts_populated(
        conn,
        proj,
        br,
        source_id="__shared__" if shared_only else source_id,
    ):
        return None

    fts_terms, cjk_terms = _extract_query_terms(query)
    if not fts_terms and not cjk_terms:
        return []

    results: List[Dict[str, Any]] = []
    seen_units: Set[Tuple[str, str, str, str, int]] = set()

    try:
        if cjk_terms:
            cjk_rows = _search_cjk_like_units(
                conn,
                proj,
                br,
                cjk_terms,
                limit=eff_limit,
                shared_only=shared_only,
                source_id=source_id,
                doc_key=doc_key,
                include_superseded=False,
            )
            for row in cjk_rows:
                sig = (row["source_id"], row["branch"], row["doc_key"], row["version"], row["unit_index"])
                if sig not in seen_units:
                    seen_units.add(sig)
                    results.append(row)

        match_expr = _build_fts_match_expr(fts_terms)
        if match_expr and len(results) < eff_limit:
            clauses = [
                f"{FTS_TABLE_NAME} MATCH ?",
                f"{FTS_TABLE_NAME}.project_id = ?",
                f"{FTS_TABLE_NAME}.branch = ?",
                "dv.status = 'active'",
            ]
            params: List[Any] = [match_expr, proj, br]

            if shared_only:
                clauses.append(
                    f"({FTS_TABLE_NAME}.source_id = '__shared__' OR dv.scope = 'project_shared')"
                )
            elif source_id is not None and str(source_id).strip():
                clauses.append(f"{FTS_TABLE_NAME}.source_id = ?")
                params.append(_normalize_source_id(source_id))

            if doc_key:
                clauses.append(f"{FTS_TABLE_NAME}.doc_key = ?")
                params.append(str(doc_key).strip())

            params.append(eff_limit)

            sql = (
                f"SELECT {FTS_TABLE_NAME}.doc_key, {FTS_TABLE_NAME}.version, "
                f"{FTS_TABLE_NAME}.filename, {FTS_TABLE_NAME}.title, "
                f"{FTS_TABLE_NAME}.source_id, {FTS_TABLE_NAME}.branch, "
                f"{FTS_TABLE_NAME}.unit_index, {FTS_TABLE_NAME}.unit_title, "
                f"{FTS_TABLE_NAME}.markdown_text, "
                f"bm25({FTS_TABLE_NAME}, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 10.0, 8.0, 6.0, 1.0) AS score, "
                "dv.status, dv.approval_status, COALESCE(dv.doc_role, 'general') AS doc_role, "
                "COALESCE(dv.folder_path, '/') AS folder_path, dv.created_at, "
                "du.id AS unit_id, du.unit_type, du.unit_sha256 "
                f"FROM {FTS_TABLE_NAME} "
                "JOIN document_versions dv "
                f"  ON dv.project_id = {FTS_TABLE_NAME}.project_id "
                f" AND COALESCE(dv.source_id, '__default__') = {FTS_TABLE_NAME}.source_id "
                f" AND dv.branch = {FTS_TABLE_NAME}.branch "
                f" AND dv.doc_key = {FTS_TABLE_NAME}.doc_key "
                f" AND dv.version = {FTS_TABLE_NAME}.version "
                "LEFT JOIN document_units du "
                f"  ON du.project_id = {FTS_TABLE_NAME}.project_id "
                f" AND COALESCE(du.source_id, '__default__') = {FTS_TABLE_NAME}.source_id "
                f" AND du.branch = {FTS_TABLE_NAME}.branch "
                f" AND du.doc_key = {FTS_TABLE_NAME}.doc_key "
                f" AND du.version = {FTS_TABLE_NAME}.version "
                f" AND du.unit_index = {FTS_TABLE_NAME}.unit_index "
                f"WHERE {' AND '.join(clauses)} "
                "ORDER BY score ASC "
                "LIMIT ?"
            )
            for r in conn.execute(sql, tuple(params)).fetchall():
                sig = (str(r[4] or "__default__"), str(r[5] or br), str(r[0] or ""), str(r[1] or ""), int(r[6] or 0))
                if sig in seen_units:
                    continue
                seen_units.add(sig)
                results.append(
                    {
                        "doc_key": sig[2],
                        "version": sig[3],
                        "filename": str(r[2] or ""),
                        "title": str(r[3] or ""),
                        "source_id": sig[0],
                        "branch": sig[1],
                        "unit_index": sig[4],
                        "unit_title": str(r[7] or ""),
                        "markdown_text": str(r[8] or ""),
                        "bm25_score": float(r[9] or 0.0),
                        "status": str(r[10] or "active"),
                        "approval_status": str(r[11] or "auto_approved"),
                        "doc_role": str(r[12] or "general"),
                        "folder_path": str(r[13] or "/"),
                        "created_at": r[14],
                        "id": r[15],
                        "unit_type": r[16],
                        "unit_sha256": r[17],
                    }
                )
                if len(results) >= eff_limit:
                    break
    except sqlite3.OperationalError as exc:
        logger.debug("search_unit_matches_fts failed for %s:%s (%s): %s", proj, br, query, exc)
        return None
    except Exception as exc:
        logger.debug("search_unit_matches_fts error for %s:%s: %s", proj, br, exc)
        return None

    return results[:eff_limit]


def search_unit_matches_fts(
    db_obj: Any,
    project_id: str,
    branch: str,
    query: str,
    limit: int = 20,
    shared_only: bool = False,
    source_id: Optional[str] = None,
    doc_key: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Return BM25-ranked active unit matches from FTS5 (empty list if unavailable)."""
    res = search_unit_matches_fts_or_none(
        db_obj,
        project_id,
        branch,
        query,
        limit=limit,
        shared_only=shared_only,
        source_id=source_id,
        doc_key=doc_key,
    )
    return res if res is not None else []
