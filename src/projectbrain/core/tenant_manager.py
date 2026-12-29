# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""3-Tier Physical Isolation Manager (MasterDB -> ProjectDB -> BranchSchema).

Architecture:
1. Master Control-Plane DB (`MasterDB`): Global IAM/auth, migrations, stats,
   and project/branch catalog (`master_projects`, `master_branches`, `projects`).
2. Dedicated Physical Project Database (`1 Project = 1 Database`):
   - PostgreSQL: `CREATE DATABASE "pb_proj_<slug>_<hash8>" ENCODING 'UTF8'`
   - SQLite: `<master_db_dir>/pb_projects/pb_proj_<slug>_<hash8>/`
3. Dedicated Branch Schema (`1 Branch = 1 Schema`):
   - Root branch (`main` / `PB_ROOT_BRANCH`) -> `pb_root` (`pb_root.sqlite`)
   - Feature branch (`branch != root`) -> `pb_br_<slug>_<hash8>` (`pb_br_<slug>_<hash8>.sqlite`)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple
from urllib.parse import urlsplit, urlunsplit

import psycopg2
import psycopg2.extensions
from psycopg2 import sql as psql
from psycopg2.extras import RealDictCursor

from .config import env

logger = logging.getLogger("tenant_manager")
logger.setLevel(logging.INFO)

_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_PROJECT_DB_PREFIX_RE = re.compile(r"^[a-z][a-z0-9_]{0,19}_$")
_DEFAULT_PROJECT_DB_PREFIX = "pb_proj_"
_MAX_MEMORY_HINTS = 50000
_NON_SUBSOURCE_IDS = frozenset({"", "__default__", "__shared__"})

_SOURCE_METADATA_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("source_id", "TEXT DEFAULT '__default__'"),
    ("scope", "TEXT DEFAULT 'source'"),
    ("doc_role", "TEXT DEFAULT 'general'"),
)

_DOC_V2_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("title", "TEXT"),
    ("author", "TEXT DEFAULT 'system'"),
    ("created_by_username", "TEXT DEFAULT 'system'"),
    ("change_summary", "TEXT DEFAULT ''"),
    ("tags_json", "TEXT DEFAULT '[]'"),
    ("folder_path", "TEXT DEFAULT '/'"),
    ("owner", "TEXT"),
    ("approval_status", "TEXT DEFAULT 'auto_approved'"),
    ("approved_by", "TEXT"),
    ("approved_at", "BIGINT"),
    ("rollback_from_version", "TEXT"),
    ("content_mime", "TEXT DEFAULT 'text/markdown'"),
    ("raw_blob_path", "TEXT"),
    ("language", "TEXT DEFAULT 'en'"),
    ("translation_source_ref", "TEXT"),
    ("supersedes_doc_keys_json", "TEXT DEFAULT '[]'"),
    ("archived_at", "BIGINT"),
    ("updated_at", "BIGINT DEFAULT 0"),
)

_SHARED_BINDING_V2_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("resolution_mode", "TEXT DEFAULT 'latest_active'"),
    ("baseline_tag", "TEXT"),
)

_RCA_V2_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("severity", "TEXT DEFAULT 'medium'"),
    ("status", "TEXT DEFAULT 'open'"),
    ("resolved_at", "BIGINT"),
    ("uat_execution_id", "TEXT"),
)

_GOVERNANCE_POLICY_V2_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("enforce_doc_acl", "INTEGER NOT NULL DEFAULT 0"),
)

_M8V2_RULE_APP_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("episode_id", "TEXT"),
    ("score", "REAL"),
)

_MASTER_PROJECT_WORKSPACE_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("parent_program", "TEXT"),
    ("workspace_root_id", "TEXT DEFAULT 'primary'"),
    ("workspace_rel_path", "TEXT"),
    ("source_rel_path", "TEXT"),
    ("docs_rel_path", "TEXT"),
    ("strict_fixed_doc_folders", "INTEGER NOT NULL DEFAULT 1"),
    ("sync_uploads_to_disk", "INTEGER NOT NULL DEFAULT 1"),
    ("folder_mapping_json", "TEXT NOT NULL DEFAULT '{}'"),
)

_MASTER_SOURCE_BUILD_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("workspace_root_id", "TEXT DEFAULT 'primary'"),
    ("workspace_rel_path", "TEXT"),
    ("default_mode", "TEXT DEFAULT 'delta'"),
    ("auto_split_docs", "INTEGER NOT NULL DEFAULT 1"),
    ("auto_link_sources", "INTEGER NOT NULL DEFAULT 1"),
    ("last_job_id", "TEXT"),
    ("last_built_at", "BIGINT"),
)

_TEMPLATE_HUB_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("format_type", "TEXT NOT NULL DEFAULT 'markdown'"),
    ("category", "TEXT NOT NULL DEFAULT 'general'"),
    ("original_filename", "TEXT DEFAULT ''"),
    ("file_storage_key", "TEXT DEFAULT ''"),
    ("file_sha256", "TEXT DEFAULT ''"),
    ("file_size_bytes", "BIGINT NOT NULL DEFAULT 0"),
    ("schema_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("sample_preview_md", "TEXT NOT NULL DEFAULT ''"),
    ("is_default", "INTEGER NOT NULL DEFAULT 0"),
    ("is_active", "INTEGER NOT NULL DEFAULT 1"),
    ("version", "INTEGER NOT NULL DEFAULT 1"),
    ("tags_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("updated_by", "TEXT NOT NULL DEFAULT 'system'"),
)

_current_tenant: ContextVar[Optional[Tuple[str, str]]] = ContextVar(
    "pb_current_tenant", default=None
)
_current_source: ContextVar[Optional[str]] = ContextVar(
    "pb_current_source", default=None
)


def _effective_root_branch(explicit_root: Optional[str] = None) -> str:
    """Resolve canonical root branch honoring PB_ROOT_BRANCH / env.root_branch."""
    if explicit_root and str(explicit_root).strip():
        return str(explicit_root).strip()
    env_root = os.getenv("PB_ROOT_BRANCH") or os.getenv("OM_ROOT_BRANCH")
    if env_root and env_root.strip():
        return env_root.strip()
    cfg_root = getattr(env, "root_branch", None)
    if cfg_root and str(cfg_root).strip():
        return str(cfg_root).strip()
    return "main"


def is_multi_db_enabled() -> bool:
    """Return whether 3-tier multi-DB/multi-schema tenant routing is active."""
    cur_env = os.getenv("PB_MULTI_DB_ENABLED")
    if cur_env is None:
        cur_env = os.getenv("OM_MULTI_DB_ENABLED")
    init_env = getattr(env, "_initial_multi_db_env", None)
    if cur_env is not None and cur_env != init_env:
        val = str(cur_env).strip().lower()
        if val in ("0", "false", "no", "off"):
            return False
        if val in ("1", "true", "yes", "on"):
            return True
    return bool(getattr(env, "multi_db_enabled", True))


def resolve_effective_master_url() -> str:
    """Resolve active Master DB URL, honoring test monkeypatches on PB_DB_PATH/env.database_url."""
    cfg_url = getattr(env, "database_url", "") or ""
    init_url = getattr(env, "_initial_db_url", cfg_url)
    if cfg_url and cfg_url != init_url:
        return cfg_url

    cur_pb = os.getenv("PB_DB_PATH")
    init_pb = getattr(env, "_initial_pb_db_path", None)
    if cur_pb and cur_pb != init_pb:
        return f"sqlite:///{cur_pb}"

    cur_om = os.getenv("OM_DB_PATH")
    init_om = getattr(env, "_initial_om_db_path", None)
    if cur_om and cur_om != init_om:
        return f"sqlite:///{cur_om}"

    return cfg_url


def sanitize_project_db_name(project_id: str) -> str:
    """Compute deterministic PostgreSQL-safe database identifier <= 60 bytes.

    Reads ``PB_PROJECT_DB_PREFIX`` (default ``pb_proj_``), validated against
    ``^[a-z][a-z0-9_]{0,19}_$`` with fallback to ``pb_proj_``.

    Format: ``{prefix}{clean_proj[:min(36, max_slug)]}_{hash8}``.
    """
    raw_prefix = os.getenv("PB_PROJECT_DB_PREFIX")
    if raw_prefix is None:
        raw_prefix = getattr(env, "project_db_prefix", _DEFAULT_PROJECT_DB_PREFIX)
    prefix = str(raw_prefix or "").strip()
    if not _PROJECT_DB_PREFIX_RE.fullmatch(prefix):
        if prefix:
            logger.warning(
                "Invalid PB_PROJECT_DB_PREFIX %r; falling back to %r",
                prefix[:64],
                _DEFAULT_PROJECT_DB_PREFIX,
            )
        prefix = _DEFAULT_PROJECT_DB_PREFIX

    raw = (project_id or "default").strip() or "default"
    clean_proj = re.sub(r"[^a-z0-9_]", "_", raw.lower()).strip("_")
    if not clean_proj:
        clean_proj = "proj"
    hash8 = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    max_slug = max(1, 60 - len(prefix) - 1 - len(hash8))
    clean_proj = clean_proj[: min(36, max_slug)].rstrip("_") or "proj"
    db_name = f"{prefix}{clean_proj}_{hash8}"
    if len(db_name.encode("utf-8")) > 60:
        db_name = db_name[:60]
    if not _IDENT_RE.match(db_name):
        raise ValueError(f"Sanitized project DB name '{db_name}' violates identifier rules")
    return db_name


def sanitize_branch_schema_for_project(
    branch_name: str, root_branch: str = "main"
) -> str:
    """Compute deterministic branch schema name within a project DB (<= 60 bytes).

    Returns `'pb_root'` for the root branch, else `pb_br_{clean_branch[:36]}_{hash8}`.
    """
    eff_root = (root_branch or "main").strip() or "main"
    raw_branch = (branch_name or "").strip()
    if not raw_branch or raw_branch == eff_root:
        return "pb_root"

    clean_branch = re.sub(r"[^a-z0-9_]", "_", raw_branch.lower()).strip("_")
    if not clean_branch:
        clean_branch = "branch"
    clean_branch = clean_branch[:36].rstrip("_") or "branch"
    hash8 = hashlib.sha256(raw_branch.encode("utf-8")).hexdigest()[:8]
    schema_name = f"pb_br_{clean_branch}_{hash8}"
    if len(schema_name.encode("utf-8")) > 60:
        schema_name = schema_name[:60]
    if not _IDENT_RE.match(schema_name):
        raise ValueError(f"Sanitized branch schema '{schema_name}' violates identifier rules")
    return schema_name


def _normalize_subsource_id(source_id: Optional[str]) -> Optional[str]:
    """Return canonical sub-source ID, or None for default/shared/empty targets."""
    if source_id is None:
        return None
    cleaned = str(source_id).strip()
    if cleaned in _NON_SUBSOURCE_IDS:
        return None
    return cleaned


def _source_dir_slug(source_id: str) -> str:
    """Compute filesystem-safe deterministic directory slug `{src_slug}_{h6}` for a sub-source."""
    raw_src = str(source_id).strip()
    src_slug = re.sub(r"[^a-z0-9_]", "_", raw_src.lower()).strip("_")
    if not src_slug:
        src_slug = "src"
    src_slug = src_slug[:18].rstrip("_") or "src"
    h6 = hashlib.sha256(raw_src.encode("utf-8")).hexdigest()[:6]
    return f"{src_slug}_{h6}"


def sanitize_source_schema_name(
    source_id: Optional[str], branch_name: str, root_branch: str = "main"
) -> str:
    """Compute deterministic schema name <= 60 chars for a project source and branch.

    Returns `pb_root` / `pb_br_*` when `source_id` is None / "" / "__default__" / "__shared__",
    else `pb_src_{src_slug[:18]}_{h6}_root` or `pb_src_{src_slug[:18]}_{h6}_br_{br_slug[:18]}_{br_h6}`.
    """
    eff_source = _normalize_subsource_id(source_id)
    if eff_source is None:
        return sanitize_branch_schema_for_project(branch_name, root_branch)

    eff_root = (root_branch or "main").strip() or "main"
    raw_branch = (branch_name or "").strip()

    src_slug = re.sub(r"[^a-z0-9_]", "_", eff_source.lower()).strip("_")
    if not src_slug:
        src_slug = "src"
    src_slug = src_slug[:18].rstrip("_") or "src"
    h6 = hashlib.sha256(eff_source.encode("utf-8")).hexdigest()[:6]

    if not raw_branch or raw_branch == eff_root:
        schema_name = f"pb_src_{src_slug}_{h6}_root"
    else:
        br_slug = re.sub(r"[^a-z0-9_]", "_", raw_branch.lower()).strip("_")
        if not br_slug:
            br_slug = "branch"
        br_slug = br_slug[:18].rstrip("_") or "branch"
        br_h6 = hashlib.sha256(raw_branch.encode("utf-8")).hexdigest()[:6]
        schema_name = f"pb_src_{src_slug}_{h6}_br_{br_slug}_{br_h6}"
        if len(schema_name.encode("utf-8")) > 60:
            excess = len(schema_name.encode("utf-8")) - 60
            if len(br_slug) > excess:
                br_slug = br_slug[:-excess].rstrip("_") or "b"
            else:
                src_slug = src_slug[: max(1, len(src_slug) - excess)].rstrip("_") or "s"
            schema_name = f"pb_src_{src_slug}_{h6}_br_{br_slug}_{br_h6}"

    if len(schema_name.encode("utf-8")) > 60:
        schema_name = schema_name[:60]
    if not _IDENT_RE.match(schema_name):
        raise ValueError(f"Sanitized source schema '{schema_name}' violates identifier rules")
    return schema_name


def parse_tenant_spec(
    raw_id: Optional[str],
    default_branch: str = "main",
    default_source: Optional[str] = None,
) -> Tuple[str, Optional[str], str]:
    """Parse composite tenant spec into `(project_id, source_id, branch)`.

    Examples:
        - `"proj"` -> `("proj", default_source, default_branch)`
        - `"proj:br"` -> `("proj", default_source, "br")`
        - `"proj@src"` -> `("proj", "src", default_branch)`
        - `"proj@src:br"` -> `("proj", "src", "br")`
        - `"proj@__shared__"` -> `("proj", "__shared__", default_branch)`
    """
    eff_default_br = (default_branch or "main").strip() or "main"
    eff_default_src = (
        str(default_source).strip() or None
        if default_source is not None
        else None
    )
    if raw_id is None:
        return ("default", eff_default_src, eff_default_br)
    raw = str(raw_id).strip()
    if not raw or raw == "default":
        return ("default", eff_default_src, eff_default_br)

    if ":" in raw:
        left, branch_part = raw.split(":", 1)
        br = branch_part.strip() or eff_default_br
    else:
        left = raw
        br = eff_default_br

    if "@" in left:
        proj_part, src_part = left.split("@", 1)
        proj = proj_part.strip() or "default"
        src = src_part.strip() or eff_default_src
    else:
        proj = left.strip() or "default"
        src = eff_default_src

    return (proj, src, br)


def parse_tenant_from_user_id(
    user_id: Optional[str], default_branch: str = "main"
) -> Tuple[str, str]:
    """Parse composite `user_id` into `(project_id, branch)`, stripping any `@source`.

    Examples:
        - `"demo/app:feat-v3"` -> `("demo/app", "feat-v3")`
        - `"demo/app@web:feat-v3"` -> `("demo/app", "feat-v3")`
        - `"demo/app:%"` -> `("demo/app", "%")`
        - `"demo/app"` -> `("demo/app", "main")`
        - `None` / `""` / `"default"` -> `("default", "main")`
    """
    proj, _, br = parse_tenant_spec(user_id, default_branch=default_branch)
    return (proj, br)


def get_current_tenant() -> Optional[Tuple[str, str]]:
    """Return active `(project_id, branch)` from ContextVar, if set."""
    return _current_tenant.get()


def get_current_source() -> Optional[str]:
    """Return active `source_id` from ContextVar, if set."""
    return _current_source.get()


def _resolve_effective_subsource(
    project_id_spec: Optional[str], source_id: Optional[str] = None
) -> Optional[str]:
    """Resolve effective sub-source ID from explicit arg, ContextVar, or `@source` spec."""
    if source_id is not None:
        return _normalize_subsource_id(source_id)
    ctx_src = get_current_source()
    if ctx_src is not None:
        return _normalize_subsource_id(ctx_src)
    if project_id_spec:
        _, parsed_src, _ = parse_tenant_spec(project_id_spec)
        return _normalize_subsource_id(parsed_src)
    return None


@contextmanager
def tenant_context(
    project_id: Optional[str],
    branch: Optional[str] = "main",
    source_id: Optional[str] = None,
) -> Iterator[Optional[Tuple[str, str]]]:
    """Context manager scoping DB operations to `(project_id, branch)` and optional `source_id`."""
    if project_id is None:
        token = _current_tenant.set(None)
        src_token = _current_source.set(None)
    else:
        raw_proj = str(project_id).strip()
        eff_branch_default = (branch or "main").strip() or "main"
        parsed_proj, parsed_src, parsed_br = parse_tenant_spec(
            raw_proj, default_branch=eff_branch_default, default_source=None
        )
        proj = parsed_proj
        if ":" in raw_proj and (branch is None or branch == "main"):
            br = parsed_br
        else:
            br = eff_branch_default
        eff_src = (
            (str(source_id).strip() or None)
            if source_id is not None
            else parsed_src
        )
        token = _current_tenant.set((proj, br))
        src_token = _current_source.set(eff_src)
    try:
        yield _current_tenant.get()
    finally:
        _current_source.reset(src_token)
        _current_tenant.reset(token)


def _replace_pg_dbname(master_url: str, db_name: str) -> str:
    """Replace database path component in PostgreSQL DSN preserving auth, host, port, and query."""
    parts = urlsplit(master_url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{db_name}", parts.query, parts.fragment))


def _mask_url(url: str) -> str:
    """Redact credentials from PostgreSQL URL for safe metadata storage & topology display."""
    if not url or not url.startswith(("postgresql://", "postgres://")):
        return url
    try:
        parts = urlsplit(url)
        if parts.password is None:
            return url
        host_port = parts.hostname or ""
        if parts.port:
            host_port = f"{host_port}:{parts.port}"
        user_part = f"{parts.username}:***@" if parts.username else ""
        return urlunsplit((parts.scheme, f"{user_part}{host_port}", parts.path, parts.query, ""))
    except Exception:
        return "postgresql://***"


def _adapt_ddl_for_postgres(stmt: str) -> str:
    """Adapt SQLite-oriented ANSI DDL statement to PostgreSQL types."""
    out = re.sub(
        r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b",
        "SERIAL PRIMARY KEY",
        stmt,
        flags=re.IGNORECASE,
    )
    out = re.sub(r"\bAUTOINCREMENT\b", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bBLOB\b", "BYTEA", out, flags=re.IGNORECASE)
    out = re.sub(r"\bREAL\b", "DOUBLE PRECISION", out, flags=re.IGNORECASE)
    out = re.sub(
        r"(\b(?:ts|last_updated|valid_from|valid_to|occurred_start|occurred_end|[a-z0-9_]+_at|[a-z0-9_]+_ms)\s+)INTEGER\b",
        r"\1BIGINT",
        out,
        flags=re.IGNORECASE,
    )
    return out


def apply_sqlite_pragmas(conn: sqlite3.Connection) -> None:
    """Apply performance-tuned SQLite PRAGMAs reading env vars dynamically.

    - ``PB_SQLITE_CACHE_KB``: default ``-65536`` (negative = KiB, so 64 MB;
      positive = page count).
    - ``PB_SQLITE_MMAP_MB``: default ``256`` (``0`` disables mmap).
    """
    raw_cache = os.getenv("PB_SQLITE_CACHE_KB", "-65536")
    try:
        cache_kb = int(str(raw_cache).strip()) if str(raw_cache).strip() else -65536
    except (TypeError, ValueError):
        cache_kb = -65536

    raw_mmap = os.getenv("PB_SQLITE_MMAP_MB", "256")
    try:
        mmap_mb = int(str(raw_mmap).strip()) if str(raw_mmap).strip() else 256
    except (TypeError, ValueError):
        mmap_mb = 256
    mmap_bytes = max(0, mmap_mb) * 1024 * 1024

    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(f"PRAGMA cache_size={cache_kb}")
    try:
        conn.execute(f"PRAGMA mmap_size={mmap_bytes}")
    except Exception as exc:
        logger.debug("SQLite mmap_size pragma skipped: %s", exc)
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=OFF")


_PERF_INDEX_STATEMENTS: Tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_vectors_sector_user ON vectors(sector, user_id)",
    "CREATE INDEX IF NOT EXISTS idx_doc_units_proj_branch_doc_ver ON document_units(project_id, branch, doc_key, version)",
    "CREATE INDEX IF NOT EXISTS idx_memories_segment_col ON memories(segment)",
)


_TENANT_COMMON_STATEMENTS: Tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS memories (
        id TEXT PRIMARY KEY,
        content TEXT,
        primary_sector TEXT,
        sectors TEXT,
        tags TEXT,
        vector BLOB,
        norm_vector BLOB,
        compressed_vec BLOB,
        simhash TEXT,
        meta TEXT,
        user_id TEXT,
        segment INTEGER DEFAULT 0,
        created_at BIGINT,
        updated_at BIGINT,
        last_seen_at BIGINT,
        salience REAL,
        decay_lambda REAL,
        version INTEGER,
        mean_dim INTEGER,
        mean_vec BLOB,
        feedback_score REAL DEFAULT 0,
        source_id TEXT DEFAULT '__default__',
        scope TEXT DEFAULT 'source',
        doc_role TEXT DEFAULT 'general'
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_memories_sector ON memories(primary_sector)",
    "CREATE INDEX IF NOT EXISTS idx_memories_segment ON memories(simhash)",
    "CREATE INDEX IF NOT EXISTS idx_memories_segment_col ON memories(segment)",
    "CREATE INDEX IF NOT EXISTS idx_memories_ts ON memories(last_seen_at)",
    "CREATE INDEX IF NOT EXISTS idx_memories_user ON memories(user_id)",
    """
    CREATE TABLE IF NOT EXISTS vectors (
        id TEXT,
        v BLOB,
        dim INTEGER,
        sector TEXT,
        user_id TEXT,
        PRIMARY KEY (id, sector),
        FOREIGN KEY(id) REFERENCES memories(id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_vectors_user ON vectors(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_vectors_sector_user ON vectors(sector, user_id)",
    """
    CREATE TABLE IF NOT EXISTS users (
        user_id TEXT PRIMARY KEY,
        summary TEXT,
        reflection_count INTEGER,
        created_at BIGINT,
        updated_at BIGINT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS waypoints (
        src_id TEXT,
        dst_id TEXT,
        dst_sector TEXT,
        user_id TEXT,
        weight REAL,
        created_at BIGINT,
        updated_at BIGINT,
        PRIMARY KEY (src_id, dst_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_waypoints_src ON waypoints(src_id)",
    "CREATE INDEX IF NOT EXISTS idx_waypoints_dst ON waypoints(dst_id)",
    """
    CREATE TABLE IF NOT EXISTS temporal_facts (
        id TEXT PRIMARY KEY,
        user_id TEXT,
        subject TEXT NOT NULL,
        predicate TEXT NOT NULL,
        object TEXT NOT NULL,
        valid_from BIGINT NOT NULL,
        valid_to BIGINT,
        confidence REAL,
        last_updated BIGINT,
        metadata TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_temporal_subject ON temporal_facts(subject)",
    """
    CREATE TABLE IF NOT EXISTS temporal_edges (
        id TEXT PRIMARY KEY,
        source_id TEXT NOT NULL,
        target_id TEXT NOT NULL,
        relation_type TEXT NOT NULL,
        valid_from BIGINT NOT NULL,
        valid_to BIGINT,
        weight REAL NOT NULL,
        metadata TEXT,
        FOREIGN KEY(source_id) REFERENCES temporal_facts(id),
        FOREIGN KEY(target_id) REFERENCES temporal_facts(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_overlay_tombstones (
        project_id TEXT NOT NULL,
        branch TEXT NOT NULL,
        target_type TEXT NOT NULL,
        target_key TEXT NOT NULL,
        created_at BIGINT,
        PRIMARY KEY (project_id, branch, target_type, target_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_mem_tomb_proj_branch ON memory_overlay_tombstones(project_id, branch)",
    """
    CREATE TABLE IF NOT EXISTS document_versions (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        branch TEXT NOT NULL,
        doc_key TEXT NOT NULL,
        version TEXT NOT NULL,
        parent_version TEXT,
        base_branch TEXT,
        filename TEXT NOT NULL,
        file_sha256 TEXT NOT NULL,
        total_units INTEGER DEFAULT 0,
        reused_units INTEGER DEFAULT 0,
        new_units INTEGER DEFAULT 0,
        deleted_units INTEGER DEFAULT 0,
        status TEXT DEFAULT 'active',
        created_at BIGINT NOT NULL,
        source_id TEXT DEFAULT '__default__',
        scope TEXT DEFAULT 'source',
        doc_role TEXT DEFAULT 'general',
        title TEXT,
        author TEXT DEFAULT 'system',
        created_by_username TEXT DEFAULT 'system',
        change_summary TEXT DEFAULT '',
        tags_json TEXT DEFAULT '[]',
        folder_path TEXT DEFAULT '/',
        owner TEXT,
        approval_status TEXT DEFAULT 'auto_approved',
        approved_by TEXT,
        approved_at BIGINT,
        rollback_from_version TEXT,
        content_mime TEXT DEFAULT 'text/markdown',
        raw_blob_path TEXT,
        language TEXT DEFAULT 'en',
        translation_source_ref TEXT,
        supersedes_doc_keys_json TEXT DEFAULT '[]',
        archived_at BIGINT,
        updated_at BIGINT DEFAULT 0,
        UNIQUE(project_id, source_id, branch, doc_key, version)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_doc_versions_lookup ON document_versions(project_id, branch, doc_key, status)",
    "CREATE INDEX IF NOT EXISTS idx_doc_versions_scope_status ON document_versions(project_id, source_id, branch, status, approval_status, doc_key)",
    """
    CREATE TABLE IF NOT EXISTS document_units (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        branch TEXT NOT NULL,
        doc_key TEXT NOT NULL,
        version TEXT NOT NULL,
        unit_index INTEGER NOT NULL,
        unit_type TEXT NOT NULL,
        unit_title TEXT,
        unit_sha256 TEXT NOT NULL,
        markdown_text TEXT NOT NULL,
        memory_ids_json TEXT DEFAULT '[]',
        source_id TEXT DEFAULT '__default__',
        scope TEXT DEFAULT 'source',
        doc_role TEXT DEFAULT 'general'
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_doc_units_lookup ON document_units(project_id, doc_key, unit_sha256)",
    "CREATE INDEX IF NOT EXISTS idx_doc_units_version ON document_units(project_id, source_id, branch, doc_key, version, unit_index)",
    "CREATE INDEX IF NOT EXISTS idx_doc_units_proj_branch_doc_ver ON document_units(project_id, branch, doc_key, version)",
    """
    CREATE TABLE IF NOT EXISTS project_doc_folders (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL DEFAULT '__default__',
        branch TEXT NOT NULL DEFAULT 'main',
        folder_path TEXT NOT NULL,
        label TEXT,
        doc_group TEXT,
        is_standard INTEGER NOT NULL DEFAULT 0,
        physical_root_id TEXT,
        physical_rel_path TEXT,
        created_by TEXT NOT NULL DEFAULT 'system',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        UNIQUE(project_id, source_id, branch, folder_path)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_proj_doc_folders_lookup ON project_doc_folders(project_id, source_id, branch, folder_path)",
    """
    CREATE TABLE IF NOT EXISTS project_nodes (
        project_id TEXT NOT NULL,
        id TEXT NOT NULL,
        kind TEXT NOT NULL,
        name TEXT NOT NULL,
        qualified_name TEXT NOT NULL,
        file_path TEXT NOT NULL,
        language TEXT NOT NULL,
        start_line INTEGER NOT NULL,
        end_line INTEGER NOT NULL,
        docstring TEXT,
        signature TEXT,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (project_id, id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_project_nodes_search ON project_nodes(project_id, name)",
    """
    CREATE TABLE IF NOT EXISTS project_edges (
        project_id TEXT NOT NULL,
        id INTEGER NOT NULL,
        source TEXT NOT NULL,
        target TEXT NOT NULL,
        kind TEXT NOT NULL,
        metadata TEXT,
        line INTEGER,
        col INTEGER,
        PRIMARY KEY (project_id, id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_project_edges_source ON project_edges(project_id, source)",
    """
    CREATE TABLE IF NOT EXISTS v3_script_cache (
        cache_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        intent_id TEXT NOT NULL,
        platform TEXT NOT NULL,
        build_version TEXT NOT NULL,
        screen_hash TEXT DEFAULT '',
        ui_fingerprint_json TEXT DEFAULT '{}',
        udcp_commands_json TEXT NOT NULL,
        hit_count INTEGER DEFAULT 0,
        fallback_count INTEGER DEFAULT 0,
        fallback_rate DOUBLE PRECISION DEFAULT 0.0,
        invalidated INTEGER DEFAULT 0,
        invalidation_reason TEXT,
        self_heal_history_json TEXT DEFAULT '[]',
        ttl_seconds INTEGER DEFAULT 2592000,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS v3_telemetry_artifacts (
        artifact_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        step_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        device_id TEXT DEFAULT '',
        build_version TEXT DEFAULT '',
        artifact_type TEXT NOT NULL,
        ntp_timestamp_ms BIGINT NOT NULL,
        duration_ms BIGINT DEFAULT 0,
        uri TEXT NOT NULL,
        sha256 TEXT DEFAULT '',
        size_bytes BIGINT DEFAULT 0,
        summary_metrics_json TEXT DEFAULT '{}',
        retention_days INTEGER DEFAULT 30,
        expires_at BIGINT NOT NULL,
        created_at BIGINT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS udcp_script_cache (
        cache_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        intent_id TEXT NOT NULL,
        platform TEXT NOT NULL,
        build_version TEXT NOT NULL,
        screen_hash TEXT DEFAULT '',
        ui_fingerprint_json TEXT DEFAULT '{}',
        udcp_commands_json TEXT NOT NULL,
        hit_count INTEGER DEFAULT 0,
        fallback_count INTEGER DEFAULT 0,
        fallback_rate DOUBLE PRECISION DEFAULT 0.0,
        invalidated INTEGER DEFAULT 0,
        invalidation_reason TEXT,
        self_heal_history_json TEXT DEFAULT '[]',
        ttl_seconds INTEGER DEFAULT 2592000,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_udcp_cache_lookup ON udcp_script_cache(project_id, intent_id, platform, build_version)",
    "CREATE INDEX IF NOT EXISTS idx_udcp_cache_screen ON udcp_script_cache(project_id, intent_id, screen_hash)",
    """
    CREATE TABLE IF NOT EXISTS telemetry_artifacts (
        artifact_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        step_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        device_id TEXT DEFAULT '',
        build_version TEXT DEFAULT '',
        artifact_type TEXT NOT NULL,
        ntp_timestamp_ms BIGINT NOT NULL,
        duration_ms BIGINT DEFAULT 0,
        uri TEXT NOT NULL,
        sha256 TEXT DEFAULT '',
        size_bytes BIGINT DEFAULT 0,
        summary_metrics_json TEXT DEFAULT '{}',
        retention_days INTEGER DEFAULT 30,
        expires_at BIGINT NOT NULL,
        created_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_telemetry_run_step_ts ON telemetry_artifacts(run_id, step_id, ntp_timestamp_ms)",
    "CREATE INDEX IF NOT EXISTS idx_telemetry_run_ts ON telemetry_artifacts(run_id, ntp_timestamp_ms)",
    "CREATE INDEX IF NOT EXISTS idx_telemetry_expires ON telemetry_artifacts(expires_at)",
    """
    CREATE TABLE IF NOT EXISTS plugin_project_configs (
        project_id TEXT NOT NULL,
        plugin_id TEXT NOT NULL,
        enabled INTEGER DEFAULT 1,
        priority INTEGER,
        config_json TEXT DEFAULT '{}',
        updated_at BIGINT,
        PRIMARY KEY (project_id, plugin_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_plugin_project_configs_proj ON plugin_project_configs(project_id)",
)

_V2_PROJECT_ROOT_STATEMENTS: Tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS v3_rca_incidents (
        incident_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        signature_hash TEXT NOT NULL,
        fault_domain TEXT NOT NULL,
        normalized_signature TEXT NOT NULL,
        ticket_refs_json TEXT DEFAULT '[]',
        occurrence_count INTEGER DEFAULT 1,
        last_run_id TEXT,
        self_heal_hint TEXT,
        metadata_json TEXT DEFAULT '{}',
        first_seen_at BIGINT NOT NULL,
        last_seen_at BIGINT NOT NULL,
        severity TEXT DEFAULT 'medium',
        status TEXT DEFAULT 'open',
        resolved_at BIGINT,
        uat_execution_id TEXT,
        UNIQUE(project_id, signature_hash)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_v3_rca_project_hash ON v3_rca_incidents(project_id, signature_hash)",
    "CREATE INDEX IF NOT EXISTS idx_v3_rca_proj_status ON v3_rca_incidents(project_id, status, severity)",
    """
    CREATE TABLE IF NOT EXISTS document_reviews (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL DEFAULT '__default__',
        branch TEXT NOT NULL DEFAULT 'main',
        doc_key TEXT NOT NULL,
        version TEXT NOT NULL,
        reviewer_username TEXT NOT NULL,
        reviewer_persona TEXT DEFAULT 'tech_lead',
        decision TEXT NOT NULL DEFAULT 'pending',
        comment TEXT DEFAULT '',
        created_at BIGINT NOT NULL,
        decided_at BIGINT,
        UNIQUE(project_id, source_id, branch, doc_key, version, reviewer_username)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_doc_reviews_lookup ON document_reviews(project_id, doc_key, version, decision)",
    """
    CREATE TABLE IF NOT EXISTS document_comments (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL DEFAULT '__default__',
        branch TEXT NOT NULL DEFAULT 'main',
        doc_key TEXT NOT NULL,
        version TEXT NOT NULL,
        unit_index INTEGER,
        parent_comment_id TEXT,
        author_username TEXT NOT NULL,
        author_persona TEXT DEFAULT 'developer',
        visibility TEXT NOT NULL DEFAULT 'internal',
        body TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open',
        resolved_by TEXT,
        resolved_at BIGINT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_doc_comments_doc_scope ON document_comments(project_id, source_id, branch, doc_key, version, visibility, status)",
    """
    CREATE TABLE IF NOT EXISTS document_baselines (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        release_tag TEXT NOT NULL,
        title TEXT NOT NULL,
        description TEXT DEFAULT '',
        client_summary TEXT DEFAULT '',
        branch TEXT NOT NULL DEFAULT 'main',
        status TEXT NOT NULL DEFAULT 'draft',
        readiness_score DOUBLE PRECISION,
        created_by TEXT NOT NULL DEFAULT 'system',
        frozen_by TEXT,
        frozen_at BIGINT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        UNIQUE(project_id, release_tag)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_doc_baselines_proj ON document_baselines(project_id, status)",
    """
    CREATE TABLE IF NOT EXISTS document_baseline_items (
        id TEXT PRIMARY KEY,
        baseline_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL DEFAULT '__default__',
        branch TEXT NOT NULL DEFAULT 'main',
        doc_key TEXT NOT NULL,
        version TEXT NOT NULL,
        doc_role TEXT DEFAULT 'general',
        file_sha256 TEXT,
        approval_status TEXT DEFAULT 'approved',
        pinned_at BIGINT NOT NULL,
        UNIQUE(baseline_id, source_id, branch, doc_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_baseline_items_doc_lookup ON document_baseline_items(project_id, source_id, branch, doc_key, version)",
    """
    CREATE TABLE IF NOT EXISTS governance_audit_logs (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL DEFAULT '__default__',
        branch TEXT NOT NULL DEFAULT 'main',
        entity_type TEXT NOT NULL DEFAULT 'document',
        entity_key TEXT NOT NULL,
        version TEXT,
        action TEXT NOT NULL,
        actor_username TEXT NOT NULL DEFAULT 'system',
        actor_role TEXT NOT NULL DEFAULT 'system',
        actor_persona TEXT DEFAULT 'developer',
        auth_method TEXT DEFAULT 'internal',
        credential_id TEXT,
        ip_address TEXT,
        user_agent TEXT,
        status TEXT NOT NULL DEFAULT 'success',
        summary TEXT DEFAULT '',
        before_state_json TEXT DEFAULT '{}',
        after_state_json TEXT DEFAULT '{}',
        prev_hash TEXT NOT NULL DEFAULT '',
        entry_hash TEXT NOT NULL DEFAULT '',
        created_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_gov_audit_doc ON governance_audit_logs(project_id, entity_type, entity_key, created_at)",
    """
    CREATE TABLE IF NOT EXISTS requirements (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        branch TEXT NOT NULL DEFAULT 'main',
        req_code TEXT NOT NULL,
        title TEXT NOT NULL,
        description TEXT DEFAULT '',
        gherkin_ac TEXT DEFAULT '',
        req_type TEXT NOT NULL DEFAULT 'functional',
        priority TEXT NOT NULL DEFAULT 'P1',
        status TEXT NOT NULL DEFAULT 'draft',
        source_id TEXT NOT NULL DEFAULT '__shared__',
        doc_key TEXT,
        doc_version TEXT,
        unit_index INTEGER,
        unit_sha256 TEXT,
        parent_req_id TEXT,
        superseded_by TEXT,
        owner TEXT,
        tags_json TEXT DEFAULT '[]',
        created_by TEXT NOT NULL DEFAULT 'system',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        UNIQUE(project_id, branch, req_code)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_requirements_proj_status ON requirements(project_id, branch, status, priority)",
    "CREATE INDEX IF NOT EXISTS idx_requirements_doc_anchor ON requirements(project_id, doc_key, doc_version, unit_index)",
    """
    CREATE TABLE IF NOT EXISTS requirement_revisions (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        requirement_id TEXT NOT NULL,
        revision_no INTEGER NOT NULL,
        doc_key TEXT,
        doc_version TEXT,
        unit_index INTEGER,
        unit_sha256 TEXT,
        title TEXT NOT NULL,
        gherkin_ac TEXT DEFAULT '',
        change_reason TEXT DEFAULT '',
        changed_by TEXT NOT NULL DEFAULT 'system',
        created_at BIGINT NOT NULL,
        UNIQUE(project_id, requirement_id, revision_no)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS requirement_links (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        requirement_id TEXT NOT NULL,
        target_type TEXT NOT NULL,
        target_source_id TEXT NOT NULL DEFAULT '__default__',
        target_branch TEXT NOT NULL DEFAULT 'main',
        target_ref TEXT NOT NULL,
        target_label TEXT DEFAULT '',
        link_origin TEXT NOT NULL DEFAULT 'manual',
        verification_status TEXT NOT NULL DEFAULT 'unverified',
        confidence DOUBLE PRECISION DEFAULT 1.0,
        metadata_json TEXT DEFAULT '{}',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        UNIQUE(project_id, requirement_id, target_type, target_source_id, target_branch, target_ref)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_req_links_req ON requirement_links(project_id, requirement_id, target_type)",
    """
    CREATE TABLE IF NOT EXISTS uat_cycles (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        cycle_code TEXT NOT NULL,
        title TEXT NOT NULL,
        cycle_type TEXT NOT NULL DEFAULT 'uat',
        parent_cycle_id TEXT,
        release_tag TEXT,
        branch TEXT NOT NULL DEFAULT 'main',
        source_id TEXT NOT NULL DEFAULT '__default__',
        doc_key TEXT,
        doc_version TEXT,
        status TEXT NOT NULL DEFAULT 'planned',
        owner_username TEXT NOT NULL DEFAULT 'system',
        signoff_by TEXT,
        signoff_notes TEXT DEFAULT '',
        signoff_at BIGINT,
        client_signoff_by TEXT,
        client_signoff_at BIGINT,
        client_signoff_status TEXT,
        client_signoff_notes TEXT DEFAULT '',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        UNIQUE(project_id, cycle_code)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_uat_cycles_proj ON uat_cycles(project_id, release_tag, status)",
    """
    CREATE TABLE IF NOT EXISTS uat_executions (
        id TEXT PRIMARY KEY,
        cycle_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        requirement_id TEXT,
        test_intent_id TEXT,
        title TEXT NOT NULL,
        priority TEXT NOT NULL DEFAULT 'P1',
        steps_json TEXT DEFAULT '[]',
        expected_result TEXT DEFAULT '',
        actual_result TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        severity TEXT DEFAULT 'medium',
        retest_count INTEGER NOT NULL DEFAULT 0,
        fix_commit_sha TEXT,
        executed_by TEXT,
        executed_at BIGINT,
        evidence_artifact_ids_json TEXT DEFAULT '[]',
        rca_incident_id TEXT,
        external_ticket_ref TEXT,
        notes TEXT DEFAULT '',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_uat_exec_cycle_rca ON uat_executions(project_id, cycle_id, status, rca_incident_id)",
    "CREATE INDEX IF NOT EXISTS idx_uat_exec_req ON uat_executions(project_id, requirement_id)",
    """
    CREATE TABLE IF NOT EXISTS release_waivers (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        release_tag TEXT NOT NULL,
        blocker_type TEXT NOT NULL,
        blocker_ref TEXT NOT NULL,
        severity TEXT NOT NULL DEFAULT 'high',
        reason TEXT NOT NULL,
        mitigation_plan TEXT DEFAULT '',
        approved_by TEXT NOT NULL,
        co_approved_by TEXT,
        expires_at BIGINT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_release_waivers_tag ON release_waivers(project_id, release_tag, status)",
    """
    CREATE TABLE IF NOT EXISTS ai_feedback_records (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL DEFAULT '__default__',
        branch TEXT NOT NULL DEFAULT 'main',
        source_surface TEXT NOT NULL,
        feedback_type TEXT NOT NULL,
        severity TEXT NOT NULL DEFAULT 'medium',
        doc_key TEXT,
        doc_version TEXT,
        unit_index INTEGER,
        requirement_id TEXT,
        comment_id TEXT,
        query_text TEXT DEFAULT '',
        ai_original_answer TEXT DEFAULT '',
        ai_provider_used TEXT DEFAULT '',
        ai_model_used TEXT DEFAULT '',
        source_memory_ids_json TEXT DEFAULT '[]',
        user_correction_text TEXT NOT NULL,
        rationale TEXT DEFAULT '',
        submitted_by_username TEXT NOT NULL,
        submitted_by_persona TEXT NOT NULL DEFAULT 'developer',
        submitted_by_role TEXT NOT NULL DEFAULT 'collaborator',
        responsible_owner TEXT,
        visibility TEXT NOT NULL DEFAULT 'internal',
        status TEXT NOT NULL DEFAULT 'pending_review',
        reviewed_by_username TEXT,
        reviewed_at BIGINT,
        review_notes TEXT DEFAULT '',
        learned_rule_id TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_feedback_proj_status ON ai_feedback_records(project_id, status, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_feedback_submitter ON ai_feedback_records(project_id, submitted_by_username)",
    "CREATE INDEX IF NOT EXISTS idx_feedback_doc_anchor ON ai_feedback_records(project_id, doc_key, doc_version)",
    """
    CREATE TABLE IF NOT EXISTS learned_knowledge_rules (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL DEFAULT '__shared__',
        branch TEXT NOT NULL DEFAULT 'main',
        feedback_id TEXT NOT NULL,
        rule_code TEXT NOT NULL,
        scope_type TEXT NOT NULL DEFAULT 'project',
        target_doc_key TEXT,
        target_doc_version TEXT,
        target_unit_sha256 TEXT,
        target_persona TEXT,
        trigger_pattern TEXT NOT NULL,
        wrong_pattern_summary TEXT DEFAULT '',
        verified_correction TEXT NOT NULL,
        visibility TEXT NOT NULL DEFAULT 'internal',
        contributed_by_username TEXT NOT NULL,
        contributed_by_persona TEXT NOT NULL DEFAULT 'developer',
        responsible_owner TEXT,
        approved_by_username TEXT NOT NULL,
        approved_at BIGINT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        superseded_by_rule_id TEXT,
        hsg_memory_id TEXT,
        times_applied INTEGER NOT NULL DEFAULT 0,
        positive_confirmations INTEGER NOT NULL DEFAULT 0,
        re_reported_errors INTEGER NOT NULL DEFAULT 0,
        last_applied_at BIGINT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        UNIQUE(project_id, rule_code)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_learned_rules_active ON learned_knowledge_rules(project_id, status, source_id, visibility)",
    "CREATE INDEX IF NOT EXISTS idx_learned_rules_doc ON learned_knowledge_rules(project_id, target_doc_key)",
    "CREATE INDEX IF NOT EXISTS idx_learned_rules_contributor ON learned_knowledge_rules(project_id, contributed_by_username)",
    """
    CREATE TABLE IF NOT EXISTS learned_rule_applications (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        rule_id TEXT NOT NULL,
        source_surface TEXT NOT NULL,
        query_hash TEXT NOT NULL,
        actor_username TEXT,
        outcome TEXT NOT NULL DEFAULT 'applied',
        created_at BIGINT NOT NULL,
        episode_id TEXT,
        score REAL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_rule_apps_rule ON learned_rule_applications(project_id, rule_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_rule_apps_episode ON learned_rule_applications(project_id, episode_id)",
    """
    CREATE TABLE IF NOT EXISTS learned_rule_votes (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        rule_id TEXT NOT NULL,
        actor_username TEXT NOT NULL,
        outcome TEXT NOT NULL,
        notes TEXT DEFAULT '',
        updated_at BIGINT NOT NULL,
        UNIQUE(project_id, rule_id, actor_username)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_rule_votes_rule ON learned_rule_votes(project_id, rule_id, outcome)",
    """
    CREATE TABLE IF NOT EXISTS document_access_rules (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        subject_type TEXT NOT NULL,
        subject_value TEXT NOT NULL,
        target_type TEXT NOT NULL,
        target_value TEXT NOT NULL,
        effect TEXT NOT NULL DEFAULT 'allow',
        access_level TEXT NOT NULL DEFAULT 'read',
        granted_by_username TEXT NOT NULL DEFAULT 'system',
        notes TEXT DEFAULT '',
        expires_at BIGINT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        UNIQUE(project_id, subject_type, subject_value, target_type, target_value, effect)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_doc_acl_proj_subj ON document_access_rules(project_id, subject_type, subject_value, effect)",
    "CREATE INDEX IF NOT EXISTS idx_doc_acl_proj_target ON document_access_rules(project_id, target_type, target_value)",
    """
    CREATE TABLE IF NOT EXISTS document_working_sets (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        owner_username TEXT NOT NULL,
        name TEXT NOT NULL,
        description TEXT DEFAULT '',
        source_id TEXT,
        branch TEXT NOT NULL DEFAULT 'main',
        is_active INTEGER NOT NULL DEFAULT 0,
        is_shared INTEGER NOT NULL DEFAULT 0,
        max_docs_limit INTEGER NOT NULL DEFAULT 50,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        UNIQUE(project_id, owner_username, name)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_working_sets_owner ON document_working_sets(project_id, owner_username, is_active)",
    """
    CREATE TABLE IF NOT EXISTS document_working_set_items (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        working_set_id TEXT NOT NULL,
        doc_key TEXT NOT NULL,
        source_id TEXT NOT NULL DEFAULT '__default__',
        branch TEXT NOT NULL DEFAULT 'main',
        pinned_version TEXT,
        relevance_score DOUBLE PRECISION DEFAULT 0.0,
        added_reason TEXT DEFAULT '',
        added_at BIGINT NOT NULL,
        UNIQUE(working_set_id, source_id, doc_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_ws_items_set ON document_working_set_items(project_id, working_set_id)",
    """
    CREATE TABLE IF NOT EXISTS ai_episodes (
        episode_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL DEFAULT '__default__',
        branch TEXT NOT NULL DEFAULT 'main',
        query_hash TEXT NOT NULL,
        retrieved_memory_ids TEXT NOT NULL DEFAULT '[]',
        applied_rule_ids TEXT NOT NULL DEFAULT '[]',
        provider_used TEXT NOT NULL DEFAULT 'local_rag',
        model_used TEXT NOT NULL DEFAULT '',
        fallback_reason TEXT,
        outcome TEXT NOT NULL DEFAULT 'ok',
        source_surface TEXT NOT NULL DEFAULT 'rag',
        actor_username TEXT,
        visibility TEXT NOT NULL DEFAULT 'internal',
        created_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_ai_episodes_proj_ts ON ai_episodes(project_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_ai_episodes_query_hash ON ai_episodes(project_id, query_hash)",
    "CREATE INDEX IF NOT EXISTS idx_ai_episodes_outcome ON ai_episodes(project_id, outcome, created_at)",
    """
    CREATE TABLE IF NOT EXISTS mistake_episodes (
        mistake_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL DEFAULT '__default__',
        branch TEXT NOT NULL DEFAULT 'main',
        episode_id TEXT,
        signal_source TEXT NOT NULL,
        claim_type TEXT NOT NULL DEFAULT 'agent_claim',
        source_surface TEXT NOT NULL DEFAULT 'mcp_tool',
        doc_key TEXT,
        subject TEXT NOT NULL,
        facet TEXT NOT NULL,
        summary TEXT NOT NULL,
        method_and_evidence TEXT DEFAULT '',
        rejected_alternative TEXT DEFAULT '',
        source_memory_ids TEXT NOT NULL DEFAULT '[]',
        severity TEXT NOT NULL DEFAULT 'medium',
        visibility TEXT NOT NULL DEFAULT 'internal',
        status TEXT NOT NULL DEFAULT 'open',
        actor_username TEXT,
        dedup_hash TEXT,
        occurred_at BIGINT NOT NULL,
        created_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_mistake_ep_proj_status ON mistake_episodes(project_id, status, occurred_at)",
    "CREATE INDEX IF NOT EXISTS idx_mistake_ep_subject_facet ON mistake_episodes(project_id, subject, facet)",
    "CREATE INDEX IF NOT EXISTS idx_mistake_ep_dedup ON mistake_episodes(project_id, dedup_hash)",
    """
    CREATE TABLE IF NOT EXISTS mistake_observations (
        observation_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL DEFAULT '__shared__',
        branch TEXT NOT NULL DEFAULT 'main',
        subject TEXT NOT NULL,
        facet TEXT NOT NULL,
        statement TEXT NOT NULL,
        proof_count INTEGER NOT NULL DEFAULT 1,
        source_episode_ids TEXT NOT NULL DEFAULT '[]',
        source_memory_ids TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'active',
        visibility TEXT NOT NULL DEFAULT 'internal',
        severity TEXT NOT NULL DEFAULT 'medium',
        proposed_rule_id TEXT,
        simhash TEXT,
        occurred_start BIGINT NOT NULL,
        occurred_end BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_mistake_obs_proj_status ON mistake_observations(project_id, status, updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_mistake_obs_subj_facet ON mistake_observations(project_id, subject, facet, status)",
    """
    CREATE TABLE IF NOT EXISTS mistake_observation_history (
        history_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        observation_id TEXT NOT NULL,
        previous_statement TEXT,
        new_statement TEXT NOT NULL,
        relation TEXT NOT NULL,
        trigger_mistake_id TEXT NOT NULL,
        recorded_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_mistake_obs_hist_obs ON mistake_observation_history(project_id, observation_id, recorded_at)",
    """
    CREATE TABLE IF NOT EXISTS project_living_pages (
        page_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL DEFAULT '__shared__',
        branch TEXT NOT NULL DEFAULT 'main',
        slug TEXT NOT NULL,
        title TEXT NOT NULL,
        content_md TEXT NOT NULL DEFAULT '',
        blocks_json TEXT NOT NULL DEFAULT '[]',
        based_on_observation_ids TEXT NOT NULL DEFAULT '[]',
        version INTEGER NOT NULL DEFAULT 1,
        visibility TEXT NOT NULL DEFAULT 'internal',
        updated_at BIGINT NOT NULL,
        UNIQUE(project_id, source_id, branch, slug)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_living_pages_proj_slug ON project_living_pages(project_id, slug, updated_at)",
    """
    CREATE TABLE IF NOT EXISTS qc_testcase_sets (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        branch TEXT NOT NULL DEFAULT 'main',
        source_id TEXT NOT NULL DEFAULT '__default__',
        title TEXT NOT NULL,
        author_member TEXT NOT NULL,
        source_type TEXT NOT NULL DEFAULT 'upload',
        source_filename TEXT DEFAULT '',
        source_ref TEXT DEFAULT '',
        template_id TEXT,
        testcases_json TEXT NOT NULL DEFAULT '[]',
        testcase_count INTEGER NOT NULL DEFAULT 0,
        header_mapping_json TEXT NOT NULL DEFAULT '{}',
        metadata_json TEXT NOT NULL DEFAULT '{}',
        created_by TEXT NOT NULL DEFAULT 'system',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_qc_tc_sets_proj_branch ON qc_testcase_sets(project_id, branch, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_qc_tc_sets_member ON qc_testcase_sets(project_id, author_member)",
    """
    CREATE TABLE IF NOT EXISTS qc_testcase_comparisons (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        branch TEXT NOT NULL DEFAULT 'main',
        source_id TEXT NOT NULL DEFAULT '__default__',
        title TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'completed',
        similarity_threshold REAL NOT NULL DEFAULT 0.65,
        match_strategy TEXT NOT NULL DEFAULT 'hybrid_deterministic',
        members_json TEXT NOT NULL DEFAULT '[]',
        summary_metrics_json TEXT NOT NULL DEFAULT '{}',
        clusters_json TEXT NOT NULL DEFAULT '[]',
        resolutions_json TEXT NOT NULL DEFAULT '{}',
        merged_set_id TEXT,
        target_cycle_id TEXT,
        created_by TEXT NOT NULL DEFAULT 'system',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_qc_cmp_proj_branch ON qc_testcase_comparisons(project_id, branch, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_qc_cmp_status ON qc_testcase_comparisons(project_id, status)",
    """
    CREATE TABLE IF NOT EXISTS translation_glossary (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        source_term TEXT NOT NULL,
        target_term TEXT NOT NULL DEFAULT '',
        source_lang TEXT NOT NULL DEFAULT 'auto',
        target_lang TEXT NOT NULL DEFAULT 'vi',
        do_not_translate INTEGER NOT NULL DEFAULT 0,
        context_note TEXT NOT NULL DEFAULT '',
        domain_role TEXT NOT NULL DEFAULT 'general',
        case_sensitive INTEGER NOT NULL DEFAULT 0,
        is_active INTEGER NOT NULL DEFAULT 1,
        created_by TEXT NOT NULL DEFAULT 'system',
        updated_by TEXT NOT NULL DEFAULT 'system',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        UNIQUE(project_id, source_lang, target_lang, source_term, domain_role)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_trans_glossary_lookup ON translation_glossary(project_id, source_lang, target_lang, is_active)",
    """
    CREATE TABLE IF NOT EXISTS translation_jobs (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        branch TEXT NOT NULL DEFAULT 'main',
        source_id TEXT NOT NULL DEFAULT '__default__',
        input_type TEXT NOT NULL,
        source_lang TEXT NOT NULL DEFAULT 'auto',
        detected_source_lang TEXT,
        target_lang TEXT NOT NULL,
        tone_preset TEXT NOT NULL DEFAULT 'technical_spec',
        glossary_terms_applied INTEGER NOT NULL DEFAULT 0,
        source_filename TEXT DEFAULT '',
        source_doc_key TEXT,
        source_doc_version TEXT,
        saved_doc_key TEXT,
        saved_doc_version TEXT,
        output_mode TEXT NOT NULL DEFAULT 'replace',
        output_format TEXT NOT NULL DEFAULT 'md',
        output_artifact_key TEXT DEFAULT '',
        output_sha256 TEXT DEFAULT '',
        output_size_bytes BIGINT NOT NULL DEFAULT 0,
        source_char_count INTEGER NOT NULL DEFAULT 0,
        translated_char_count INTEGER NOT NULL DEFAULT 0,
        chunk_count INTEGER NOT NULL DEFAULT 1,
        continuations_used INTEGER NOT NULL DEFAULT 0,
        provider_used TEXT NOT NULL DEFAULT '',
        model_used TEXT NOT NULL DEFAULT '',
        fallback_reason TEXT,
        is_partial_offline INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'completed',
        error_detail TEXT,
        source_preview TEXT NOT NULL DEFAULT '',
        translated_preview TEXT NOT NULL DEFAULT '',
        warnings_json TEXT NOT NULL DEFAULT '[]',
        created_by TEXT NOT NULL DEFAULT 'system',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_trans_jobs_proj_created ON translation_jobs(project_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_trans_jobs_doc ON translation_jobs(project_id, source_doc_key, source_doc_version)",
)

_ROOT_ONLY_STATEMENTS: Tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS memory_branch_links (
        project_id TEXT NOT NULL,
        branch TEXT NOT NULL,
        base_branch TEXT NOT NULL,
        updated_at BIGINT,
        source_id TEXT DEFAULT '__default__',
        scope TEXT DEFAULT 'source',
        doc_role TEXT DEFAULT 'general',
        PRIMARY KEY (project_id, branch)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cross_source_relations (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        src_source_id TEXT NOT NULL,
        src_branch TEXT DEFAULT 'main',
        src_version TEXT,
        src_node_id TEXT DEFAULT '',
        src_file_path TEXT,
        dst_source_id TEXT NOT NULL,
        dst_branch TEXT DEFAULT 'main',
        dst_version TEXT,
        dst_node_id TEXT DEFAULT '',
        dst_doc_key TEXT,
        relation_type TEXT NOT NULL,
        origin TEXT DEFAULT 'manual',
        confidence TEXT DEFAULT 'high',
        confidence_score DOUBLE PRECISION DEFAULT 1.0,
        contract_key TEXT DEFAULT '',
        contract_metadata_json TEXT DEFAULT '{}',
        status TEXT DEFAULT 'active',
        is_bidirectional INTEGER DEFAULT 0,
        created_by TEXT DEFAULT 'system',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        UNIQUE(project_id, src_source_id, src_branch, dst_source_id, dst_branch, relation_type, contract_key, src_node_id, dst_node_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_cross_src_rel_proj_src ON cross_source_relations(project_id, src_source_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_cross_src_rel_proj_dst ON cross_source_relations(project_id, dst_source_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_cross_src_rel_contract ON cross_source_relations(project_id, contract_key)",
    """
    CREATE TABLE IF NOT EXISTS cross_source_contract_artifacts (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL,
        branch TEXT DEFAULT 'main',
        contract_kind TEXT NOT NULL,
        role TEXT NOT NULL,
        normalized_key TEXT NOT NULL,
        node_id TEXT DEFAULT '',
        file_path TEXT,
        symbol_name TEXT,
        signature_hash TEXT,
        metadata_json TEXT DEFAULT '{}',
        sync_generation INTEGER DEFAULT 0,
        updated_at BIGINT NOT NULL,
        UNIQUE(project_id, source_id, branch, contract_kind, role, normalized_key, node_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_cross_src_artifacts_lookup ON cross_source_contract_artifacts(project_id, contract_kind, normalized_key)",
    "CREATE INDEX IF NOT EXISTS idx_cross_src_artifacts_src ON cross_source_contract_artifacts(project_id, source_id, branch)",
    *_V2_PROJECT_ROOT_STATEMENTS,
)

_MASTER_CATALOG_STATEMENTS: Tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS master_projects (
        project_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        description TEXT,
        db_name TEXT UNIQUE NOT NULL,
        root_branch TEXT DEFAULT 'main',
        root_schema TEXT DEFAULT 'pb_root',
        backend_type TEXT NOT NULL,
        db_descriptor TEXT,
        status TEXT DEFAULT 'active',
        parent_program TEXT,
        workspace_root_id TEXT DEFAULT 'primary',
        workspace_rel_path TEXT,
        source_rel_path TEXT,
        docs_rel_path TEXT,
        strict_fixed_doc_folders INTEGER NOT NULL DEFAULT 1,
        sync_uploads_to_disk INTEGER NOT NULL DEFAULT 1,
        folder_mapping_json TEXT NOT NULL DEFAULT '{}',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_master_projects_db_name ON master_projects(db_name)",
    """
    CREATE TABLE IF NOT EXISTS master_branches (
        project_id TEXT NOT NULL,
        branch_name TEXT NOT NULL,
        db_name TEXT NOT NULL,
        schema_name TEXT NOT NULL,
        base_branch TEXT DEFAULT 'main',
        is_root INTEGER DEFAULT 0,
        has_graph_schema INTEGER DEFAULT 1,
        has_doc_schema INTEGER DEFAULT 1,
        author TEXT DEFAULT 'system',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (project_id, branch_name)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_master_branches_proj_schema ON master_branches(project_id, schema_name)",
    "CREATE INDEX IF NOT EXISTS idx_master_branches_db_name ON master_branches(db_name)",
    """
    CREATE TABLE IF NOT EXISTS master_project_sources (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL,
        display_name TEXT,
        source_type TEXT DEFAULT 'service',
        tech_stack_json TEXT DEFAULT '[]',
        repo_url TEXT,
        workspace_subpath TEXT,
        workspace_root_id TEXT DEFAULT 'primary',
        workspace_rel_path TEXT,
        default_mode TEXT DEFAULT 'delta',
        auto_split_docs INTEGER NOT NULL DEFAULT 1,
        auto_link_sources INTEGER NOT NULL DEFAULT 1,
        last_job_id TEXT,
        last_built_at BIGINT,
        root_branch TEXT DEFAULT 'main',
        root_schema TEXT NOT NULL,
        current_version TEXT DEFAULT '1.0.0',
        sync_generation INTEGER DEFAULT 0,
        last_commit_sha TEXT,
        last_sync_status TEXT DEFAULT 'pending',
        inherit_shared_docs INTEGER DEFAULT 1,
        status TEXT DEFAULT 'active',
        metadata_json TEXT DEFAULT '{}',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        UNIQUE(project_id, source_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_master_project_sources_proj ON master_project_sources(project_id)",
    "CREATE INDEX IF NOT EXISTS idx_master_project_sources_proj_src ON master_project_sources(project_id, source_id)",
    """
    CREATE TABLE IF NOT EXISTS master_source_branches (
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL,
        branch_name TEXT NOT NULL,
        db_name TEXT NOT NULL,
        schema_name TEXT NOT NULL,
        base_branch TEXT DEFAULT 'main',
        is_root INTEGER DEFAULT 0,
        has_graph_schema INTEGER DEFAULT 1,
        has_doc_schema INTEGER DEFAULT 1,
        source_version TEXT,
        sync_generation INTEGER DEFAULT 0,
        commit_sha TEXT,
        author TEXT DEFAULT 'system',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (project_id, source_id, branch_name)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_master_source_branches_proj_src ON master_source_branches(project_id, source_id)",
    "CREATE INDEX IF NOT EXISTS idx_master_source_branches_schema ON master_source_branches(project_id, schema_name)",
    """
    CREATE TABLE IF NOT EXISTS master_source_upgrades (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL,
        branch_name TEXT NOT NULL,
        from_version TEXT,
        to_version TEXT NOT NULL,
        sync_generation INTEGER DEFAULT 1,
        upgrade_mode TEXT DEFAULT 'delta',
        nodes_delta INTEGER DEFAULT 0,
        edges_delta INTEGER DEFAULT 0,
        docs_updated INTEGER DEFAULT 0,
        affected_relations INTEGER DEFAULT 0,
        drifted_relations INTEGER DEFAULT 0,
        commit_sha TEXT,
        actor TEXT DEFAULT 'system',
        created_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_master_source_upgrades_proj_src ON master_source_upgrades(project_id, source_id, created_at)",
    """
    CREATE TABLE IF NOT EXISTS master_shared_doc_bindings (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        doc_key TEXT NOT NULL,
        target_source_id TEXT NOT NULL DEFAULT '*',
        pinned_version TEXT,
        binding_role TEXT DEFAULT 'reference',
        priority DOUBLE PRECISION DEFAULT 1.0,
        status TEXT DEFAULT 'active',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        resolution_mode TEXT DEFAULT 'latest_active',
        baseline_tag TEXT,
        UNIQUE(project_id, doc_key, target_source_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_master_shared_doc_bindings_proj ON master_shared_doc_bindings(project_id, target_source_id)",
    """
    CREATE TABLE IF NOT EXISTS project_memberships (
        username TEXT NOT NULL,
        project_id TEXT NOT NULL,
        membership_role TEXT NOT NULL DEFAULT 'member',
        granted_by TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (username, project_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_proj_memberships_project ON project_memberships(project_id, membership_role)",
    "CREATE INDEX IF NOT EXISTS idx_proj_memberships_user ON project_memberships(username)",
    """
    CREATE TABLE IF NOT EXISTS project_doc_build_targets (
        target_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        display_name TEXT NOT NULL,
        workspace_root_id TEXT NOT NULL DEFAULT 'primary',
        workspace_rel_path TEXT NOT NULL,
        branch TEXT NOT NULL DEFAULT 'main',
        folder_mode TEXT NOT NULL DEFAULT 'taxonomy',
        selected_groups_json TEXT NOT NULL DEFAULT '[]',
        last_synced_at BIGINT,
        last_file_count INTEGER NOT NULL DEFAULT 0,
        last_summary_json TEXT NOT NULL DEFAULT '{}',
        created_by TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_pdbt_project_updated ON project_doc_build_targets(project_id, updated_at)",
    """
    CREATE TABLE IF NOT EXISTS doc_build_jobs (
        job_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        target_id TEXT,
        source_id TEXT NOT NULL DEFAULT '__default__',
        branch TEXT NOT NULL DEFAULT 'main',
        root_id TEXT NOT NULL,
        rel_path TEXT NOT NULL,
        folder_mode TEXT NOT NULL DEFAULT 'taxonomy',
        selected_groups_json TEXT NOT NULL DEFAULT '[]',
        initial_status TEXT,
        status TEXT NOT NULL DEFAULT 'queued',
        phase TEXT NOT NULL DEFAULT 'queued',
        progress_pct INTEGER NOT NULL DEFAULT 0,
        total_files INTEGER NOT NULL DEFAULT 0,
        processed_files INTEGER NOT NULL DEFAULT 0,
        current_file TEXT,
        imported_count INTEGER NOT NULL DEFAULT 0,
        updated_count INTEGER NOT NULL DEFAULT 0,
        skipped_unchanged_count INTEGER NOT NULL DEFAULT 0,
        error_count INTEGER NOT NULL DEFAULT 0,
        skipped_symlinks INTEGER NOT NULL DEFAULT 0,
        skipped_sensitive INTEGER NOT NULL DEFAULT 0,
        folders_created_json TEXT NOT NULL DEFAULT '[]',
        group_summary_json TEXT NOT NULL DEFAULT '{}',
        error_code TEXT,
        error_detail TEXT,
        logs_tail_json TEXT NOT NULL DEFAULT '[]',
        requested_by TEXT NOT NULL,
        requested_role TEXT NOT NULL,
        requested_persona TEXT NOT NULL,
        cancel_requested_at BIGINT,
        cancel_requested_by TEXT,
        started_at BIGINT,
        finished_at BIGINT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_dbj_project_created ON doc_build_jobs(project_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_dbj_status_created ON doc_build_jobs(status, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_dbj_lock_lookup ON doc_build_jobs(project_id, branch, status)",
)


class ProjectDatabaseManager:
    """Manages Master DB catalog, per-project physical DBs, and per-branch schemas."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._master_db: Optional[Any] = None
        self._bound_master_url: Optional[str] = None
        self._bound_env_db_path: Optional[str] = None
        self._bound_master_conn_id: Optional[int] = None
        self._master_catalog_ensured_conn_id: Optional[int] = None

        self._sqlite_conns: Dict[Tuple[str, str], sqlite3.Connection] = {}
        self._pg_conns: Dict[Tuple[str, str], Any] = {}
        self._provisioned_projects: Dict[str, Dict[str, Any]] = {}
        self._provisioned_branches: Set[Tuple[str, str]] = set()
        self._project_root_branches: Dict[str, str] = {}
        self._source_root_branches: Dict[Tuple[str, str], str] = {}
        self._memory_id_hints: OrderedDict[str, Tuple[str, str]] = OrderedDict()
        self._memory_source_hints: OrderedDict[str, str] = OrderedDict()

    def bind_master_db(self, master_db: Any) -> None:
        """Bind Master DB facade instance and synchronize connection caches."""
        self._master_db = master_db
        self.sync_binding(master_db)

    def _resolve_master_db(self) -> Any:
        if self._master_db is None:
            from .db import db as core_db

            self._master_db = core_db
        return self._master_db

    def _close_cached_connections(self) -> None:
        for conn in list(self._sqlite_conns.values()):
            try:
                conn.close()
            except Exception:
                pass
        for conn in list(self._pg_conns.values()):
            try:
                conn.close()
            except Exception:
                pass
        self._sqlite_conns.clear()
        self._pg_conns.clear()
        self._provisioned_projects.clear()
        self._provisioned_branches.clear()
        self._project_root_branches.clear()
        self._source_root_branches.clear()
        self._memory_id_hints.clear()
        self._memory_source_hints.clear()
        self._master_catalog_ensured_conn_id = None
        try:
            from .db import clear_ensured_ddl_cache, reset_conn_change_tracking

            clear_ensured_ddl_cache()
            reset_conn_change_tracking()
        except Exception:
            pass
        try:
            from .vector_store import invalidate_vector_cache

            invalidate_vector_cache()
        except Exception:
            pass

    def reset(self) -> None:
        """Close all cached tenant connections and clear provisioning/routing caches."""
        with self._lock:
            self._close_cached_connections()
            self._bound_master_url = None
            self._bound_env_db_path = None
            self._bound_master_conn_id = None

    def sync_binding(self, master_db: Optional[Any] = None) -> None:
        """Detect changes to active Master DB URL, env DB path, or db.conn and reset stale caches."""
        with self._lock:
            mdb = master_db or self._master_db
            cur_url = resolve_effective_master_url()
            cur_env_path = os.getenv("PB_DB_PATH") or os.getenv("OM_DB_PATH")
            cur_conn = getattr(mdb, "conn", None) if mdb is not None else None
            cur_conn_id = id(cur_conn) if cur_conn is not None else None

            changed = False
            if self._bound_master_url is not None and cur_url != self._bound_master_url:
                changed = True
            elif self._bound_env_db_path is not None and cur_env_path != self._bound_env_db_path:
                changed = True
            elif self._bound_master_conn_id is not None and cur_conn_id != self._bound_master_conn_id:
                changed = True

            if changed:
                self._close_cached_connections()

            self._bound_master_url = cur_url
            self._bound_env_db_path = cur_env_path
            self._bound_master_conn_id = cur_conn_id

    def _get_master_context(self) -> Tuple[Any, Any, bool, str]:
        """Return `(master_db, master_conn, is_postgres, master_url)` with fresh binding check."""
        mdb = self._resolve_master_db()
        self.sync_binding(mdb)
        master_url = resolve_effective_master_url()
        cur_conn = getattr(mdb, "conn", None)
        if cur_conn is not None:
            if isinstance(cur_conn, sqlite3.Connection):
                if master_url.startswith(("postgresql://", "postgres://")):
                    mdb.conn = None
                    mdb.is_postgres = False
                    self._close_cached_connections()
                elif master_url.startswith("sqlite:///"):
                    raw_target = master_url[len("sqlite:///"):]
                    if raw_target and raw_target != ":memory:" and not raw_target.startswith("file::memory:"):
                        try:
                            target_resolved = str(Path(raw_target).expanduser().resolve())
                            db_rows = cur_conn.execute("PRAGMA database_list").fetchall()
                            main_file = ""
                            for r in db_rows:
                                row_name = r["name"] if hasattr(r, "keys") else r[1]
                                row_file = r["file"] if hasattr(r, "keys") else r[2]
                                if row_name == "main":
                                    main_file = str(row_file or "")
                                    break
                            if main_file and str(Path(main_file).expanduser().resolve()) != target_resolved:
                                mdb.conn = None
                                self._close_cached_connections()
                        except Exception:
                            pass
            elif isinstance(cur_conn, psycopg2.extensions.connection) and master_url.startswith("sqlite:///"):
                try:
                    cur_conn.close()
                except Exception:
                    pass
                mdb.conn = None
                mdb.is_postgres = False
                self._close_cached_connections()
        if getattr(mdb, "conn", None) is None:
            mdb.connect()
            self.sync_binding(mdb)
        master_url = resolve_effective_master_url()
        if isinstance(mdb.conn, sqlite3.Connection):
            is_pg = False
        else:
            is_pg = bool(getattr(mdb, "is_postgres", False)) or master_url.startswith(
                ("postgresql://", "postgres://")
            )
        return mdb, mdb.conn, is_pg, master_url

    def _master_execute(self, sql: str, params: tuple = ()) -> None:
        _, conn, is_pg, _ = self._get_master_context()
        if is_pg:
            pg_sql = sql.replace("?", "%s")
            with conn.cursor() as cur:
                if params:
                    cur.execute(pg_sql, tuple(params))
                else:
                    cur.execute(pg_sql)
        else:
            conn.execute(sql, params)
            try:
                conn.commit()
            except Exception:
                pass

    def _master_fetchall(self, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
        _, conn, is_pg, _ = self._get_master_context()
        if is_pg:
            pg_sql = sql.replace("?", "%s")
            try:
                cur_ctx = conn.cursor(cursor_factory=RealDictCursor)
            except TypeError:
                cur_ctx = conn.cursor()
            with cur_ctx as cur:
                if params:
                    cur.execute(pg_sql, tuple(params))
                else:
                    cur.execute(pg_sql)
                rows = cur.fetchall()
                return self._normalize_pg_rows(rows, cur.description)
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def _master_fetchone(self, sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
        rows = self._master_fetchall(sql, params)
        return rows[0] if rows else None

    @staticmethod
    def _normalize_pg_rows(rows: Any, description: Any) -> List[Dict[str, Any]]:
        if not rows:
            return []
        first = rows[0]
        if isinstance(first, dict):
            return [dict(r) for r in rows]
        if hasattr(first, "keys"):
            return [dict(r) for r in rows]
        cols = [d[0] for d in description] if description else []
        out: List[Dict[str, Any]] = []
        for r in rows:
            if cols:
                out.append({cols[i]: r[i] for i in range(min(len(cols), len(r)))})
            else:
                out.append({"col_0": r[0]} if r else {})
        return out

    def _master_table_exists(self, table_name: str) -> bool:
        _, _, is_pg, _ = self._get_master_context()
        try:
            if is_pg:
                row = self._master_fetchone(
                    "SELECT 1 AS ok FROM information_schema.tables "
                    "WHERE table_schema = current_schema() AND table_name = ?",
                    (table_name,),
                )
            else:
                row = self._master_fetchone(
                    "SELECT 1 AS ok FROM sqlite_master WHERE type='table' AND name=?",
                    (table_name,),
                )
            return bool(row)
        except Exception:
            return False

    def ensure_master_catalog(self) -> None:
        """Ensure Master DB catalog tables and idempotent upgrade columns exist."""
        with self._lock:
            _, conn, is_pg, _ = self._get_master_context()
            conn_id = id(conn)
            if self._master_catalog_ensured_conn_id == conn_id:
                return
            for stmt in _MASTER_CATALOG_STATEMENTS:
                sql = _adapt_ddl_for_postgres(stmt.strip()) if is_pg else stmt.strip()
                self._master_execute(sql)
            self._ensure_doc_v2_columns_on_conn(conn, is_pg=is_pg)
            self._ensure_workspace_and_build_columns_on_conn(conn, is_pg=is_pg)
            self._ensure_template_hub_columns_on_conn(conn, is_pg=is_pg)
            self._master_catalog_ensured_conn_id = conn_id

    def _resolve_sqlite_projects_root(self, master_url: str) -> Optional[Path]:
        if not master_url.startswith("sqlite:///"):
            return None
        raw_path = master_url[len("sqlite:///"):]
        if not raw_path or raw_path == ":memory:" or raw_path.startswith("file::memory:"):
            return None
        master_dir = Path(raw_path).expanduser().resolve().parent
        return master_dir / "pb_projects"

    def _open_sqlite_tenant_conn(
        self, sqlite_target: str, include_root: bool
    ) -> sqlite3.Connection:
        if sqlite_target != ":memory:":
            Path(sqlite_target).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            sqlite_target, check_same_thread=False, isolation_level=None
        )
        conn.row_factory = sqlite3.Row
        apply_sqlite_pragmas(conn)
        self._init_tenant_tables_sqlite(conn, include_root=include_root)
        return conn

    def _ensure_source_columns_sqlite(
        self,
        conn: sqlite3.Connection,
        tables: Tuple[str, ...] = ("memories", "document_versions", "document_units"),
    ) -> None:
        for tbl in tables:
            try:
                rows = conn.execute(f"PRAGMA table_info({tbl})").fetchall()
                existing_cols = {
                    (r["name"] if hasattr(r, "keys") else r[1])
                    for r in rows
                }
                if not existing_cols:
                    continue
                for col_name, col_def in _SOURCE_METADATA_COLUMNS:
                    if col_name not in existing_cols:
                        conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col_name} {col_def}")
            except Exception as exc:
                logger.debug("SQLite column upgrader skipped for %s: %s", tbl, exc)

    def _ensure_source_columns_pg(
        self,
        cur: Any,
        tables: Tuple[str, ...] = ("memories", "document_versions", "document_units"),
    ) -> None:
        for tbl in tables:
            for col_name, col_def in _SOURCE_METADATA_COLUMNS:
                cur.execute(
                    f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS {col_name} {col_def};"
                )

    def _ensure_source_columns_on_conn(
        self,
        conn: Any,
        is_pg: bool,
        tables: Tuple[str, ...] = ("document_versions", "document_units"),
    ) -> None:
        if is_pg:
            with conn.cursor() as cur:
                self._ensure_source_columns_pg(cur, tables=tables)
        else:
            self._ensure_source_columns_sqlite(conn, tables=tables)

    @staticmethod
    def _sqlite_table_columns(conn: sqlite3.Connection, table_name: str) -> Set[str]:
        rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        return {
            (r["name"] if hasattr(r, "keys") else r[1])
            for r in rows
        }

    def _rebuild_sqlite_document_versions_unique(self, conn: sqlite3.Connection) -> None:
        """Rebuild SQLite `document_versions` table if legacy 4-col UNIQUE lacks `source_id`."""
        idx_rows = conn.execute("PRAGMA index_list(document_versions)").fetchall()
        has_5col_unique = False
        has_4col_legacy_unique = False
        for ir in idx_rows:
            is_unique = ir["unique"] if hasattr(ir, "keys") else ir[2]
            if not is_unique:
                continue
            idx_name = ir["name"] if hasattr(ir, "keys") else ir[1]
            info_rows = conn.execute(f'PRAGMA index_info("{idx_name}")').fetchall()
            ordered_cols = tuple(
                (r["name"] if hasattr(r, "keys") else r[2])
                for r in sorted(
                    info_rows,
                    key=lambda x: x["seqno"] if hasattr(x, "keys") else x[0],
                )
            )
            if ordered_cols == ("project_id", "source_id", "branch", "doc_key", "version"):
                has_5col_unique = True
            elif ordered_cols == ("project_id", "branch", "doc_key", "version"):
                has_4col_legacy_unique = True

        if has_5col_unique or not has_4col_legacy_unique:
            return

        existing_cols = self._sqlite_table_columns(conn, "document_versions")
        target_cols = (
            "id",
            "project_id",
            "branch",
            "doc_key",
            "version",
            "parent_version",
            "base_branch",
            "filename",
            "file_sha256",
            "total_units",
            "reused_units",
            "new_units",
            "deleted_units",
            "status",
            "created_at",
            "source_id",
            "scope",
            "doc_role",
            *(c for c, _ in _DOC_V2_COLUMNS),
        )
        copy_cols = [c for c in target_cols if c in existing_cols]
        select_exprs = [
            "COALESCE(NULLIF(source_id, ''), '__default__')" if c == "source_id" else c
            for c in copy_cols
        ]

        started_tx = False
        if not getattr(conn, "in_transaction", False):
            conn.execute("BEGIN IMMEDIATE")
            started_tx = True
        try:
            conn.execute("DROP TABLE IF EXISTS document_versions__v2_rebuild")
            conn.execute(
                """
                CREATE TABLE document_versions__v2_rebuild (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    branch TEXT NOT NULL,
                    doc_key TEXT NOT NULL,
                    version TEXT NOT NULL,
                    parent_version TEXT,
                    base_branch TEXT,
                    filename TEXT NOT NULL,
                    file_sha256 TEXT NOT NULL,
                    total_units INTEGER DEFAULT 0,
                    reused_units INTEGER DEFAULT 0,
                    new_units INTEGER DEFAULT 0,
                    deleted_units INTEGER DEFAULT 0,
                    status TEXT DEFAULT 'active',
                    created_at BIGINT NOT NULL,
                    source_id TEXT DEFAULT '__default__',
                    scope TEXT DEFAULT 'source',
                    doc_role TEXT DEFAULT 'general',
                    title TEXT,
                    author TEXT DEFAULT 'system',
                    created_by_username TEXT DEFAULT 'system',
                    change_summary TEXT DEFAULT '',
                    tags_json TEXT DEFAULT '[]',
                    folder_path TEXT DEFAULT '/',
                    owner TEXT,
                    approval_status TEXT DEFAULT 'auto_approved',
                    approved_by TEXT,
                    approved_at BIGINT,
                    rollback_from_version TEXT,
                    content_mime TEXT DEFAULT 'text/markdown',
                    raw_blob_path TEXT,
                    language TEXT DEFAULT 'en',
                    translation_source_ref TEXT,
                    supersedes_doc_keys_json TEXT DEFAULT '[]',
                    archived_at BIGINT,
                    updated_at BIGINT DEFAULT 0,
                    UNIQUE(project_id, source_id, branch, doc_key, version)
                )
                """
            )
            conn.execute(
                f"INSERT INTO document_versions__v2_rebuild ({', '.join(copy_cols)}) "
                f"SELECT {', '.join(select_exprs)} FROM document_versions"
            )
            conn.execute("DROP TABLE document_versions")
            conn.execute(
                "ALTER TABLE document_versions__v2_rebuild RENAME TO document_versions"
            )
            if started_tx:
                conn.execute("COMMIT")
        except Exception:
            if started_tx and getattr(conn, "in_transaction", False):
                conn.execute("ROLLBACK")
            raise

    def _ensure_doc_v2_columns_sqlite(self, conn: sqlite3.Connection) -> None:
        # 1. document_versions: source cols + 18 v2 cols + 5-col UNIQUE upgrade + indexes
        try:
            dv_cols = self._sqlite_table_columns(conn, "document_versions")
            if dv_cols:
                for col_name, col_def in (*_SOURCE_METADATA_COLUMNS, *_DOC_V2_COLUMNS):
                    if col_name not in dv_cols:
                        conn.execute(
                            f"ALTER TABLE document_versions ADD COLUMN {col_name} {col_def}"
                        )
                        dv_cols.add(col_name)
                self._rebuild_sqlite_document_versions_unique(conn)
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_doc_versions_lookup "
                    "ON document_versions(project_id, branch, doc_key, status)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_doc_versions_scope_status "
                    "ON document_versions(project_id, source_id, branch, status, approval_status, doc_key)"
                )
        except Exception as exc:
            logger.debug("SQLite doc v2 upgrader skipped for document_versions: %s", exc)

        # 2. document_units: source cols + composite version index
        try:
            du_cols = self._sqlite_table_columns(conn, "document_units")
            if du_cols:
                for col_name, col_def in _SOURCE_METADATA_COLUMNS:
                    if col_name not in du_cols:
                        conn.execute(
                            f"ALTER TABLE document_units ADD COLUMN {col_name} {col_def}"
                        )
                        du_cols.add(col_name)
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_doc_units_version "
                    "ON document_units(project_id, source_id, branch, doc_key, version, unit_index)"
                )
        except Exception as exc:
            logger.debug("SQLite doc v2 upgrader skipped for document_units: %s", exc)

        # 3. master_shared_doc_bindings: resolution_mode & baseline_tag
        try:
            sb_cols = self._sqlite_table_columns(conn, "master_shared_doc_bindings")
            if sb_cols:
                for col_name, col_def in _SHARED_BINDING_V2_COLUMNS:
                    if col_name not in sb_cols:
                        conn.execute(
                            f"ALTER TABLE master_shared_doc_bindings ADD COLUMN {col_name} {col_def}"
                        )
        except Exception as exc:
            logger.debug(
                "SQLite doc v2 upgrader skipped for master_shared_doc_bindings: %s", exc
            )

        # 4. v3_rca_incidents: severity, status, resolved_at, uat_execution_id
        try:
            rca_cols = self._sqlite_table_columns(conn, "v3_rca_incidents")
            if rca_cols:
                for col_name, col_def in _RCA_V2_COLUMNS:
                    if col_name not in rca_cols:
                        conn.execute(
                            f"ALTER TABLE v3_rca_incidents ADD COLUMN {col_name} {col_def}"
                        )
        except Exception as exc:
            logger.debug("SQLite doc v2 upgrader skipped for v3_rca_incidents: %s", exc)

        # 5. project_governance_policies: enforce_doc_acl (M9)
        try:
            pgp_cols = self._sqlite_table_columns(conn, "project_governance_policies")
            if pgp_cols:
                for col_name, col_def in _GOVERNANCE_POLICY_V2_COLUMNS:
                    if col_name not in pgp_cols:
                        conn.execute(
                            f"ALTER TABLE project_governance_policies ADD COLUMN {col_name} {col_def}"
                        )
        except Exception as exc:
            logger.debug(
                "SQLite doc v2 upgrader skipped for project_governance_policies: %s", exc
            )

    def _ensure_doc_v2_columns_pg(self, cur: Any) -> None:
        for col_name, col_def in (*_SOURCE_METADATA_COLUMNS, *_DOC_V2_COLUMNS):
            cur.execute(
                f"ALTER TABLE IF EXISTS document_versions ADD COLUMN IF NOT EXISTS {col_name} {col_def};"
            )
        cur.execute(
            "ALTER TABLE IF EXISTS document_versions "
            "DROP CONSTRAINT IF EXISTS document_versions_project_id_branch_doc_key_version_key;"
        )
        try:
            cur.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_doc_versions_proj_src_br_key_ver "
                "ON document_versions(project_id, source_id, branch, doc_key, version);"
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_doc_versions_scope_status "
                "ON document_versions(project_id, source_id, branch, status, approval_status, doc_key);"
            )
        except Exception as exc:
            logger.debug("PG document_versions index upgrader skipped: %s", exc)

        for col_name, col_def in _SOURCE_METADATA_COLUMNS:
            cur.execute(
                f"ALTER TABLE IF EXISTS document_units ADD COLUMN IF NOT EXISTS {col_name} {col_def};"
            )
        try:
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_doc_units_version "
                "ON document_units(project_id, source_id, branch, doc_key, version, unit_index);"
            )
        except Exception as exc:
            logger.debug("PG document_units index upgrader skipped: %s", exc)

        for col_name, col_def in _SHARED_BINDING_V2_COLUMNS:
            cur.execute(
                f"ALTER TABLE IF EXISTS master_shared_doc_bindings ADD COLUMN IF NOT EXISTS {col_name} {col_def};"
            )
        for col_name, col_def in _RCA_V2_COLUMNS:
            cur.execute(
                f"ALTER TABLE IF EXISTS v3_rca_incidents ADD COLUMN IF NOT EXISTS {col_name} {col_def};"
            )
        for col_name, col_def in _GOVERNANCE_POLICY_V2_COLUMNS:
            cur.execute(
                f"ALTER TABLE IF EXISTS project_governance_policies ADD COLUMN IF NOT EXISTS {col_name} {col_def};"
            )

    def _ensure_doc_v2_columns_on_conn(self, conn: Any, is_pg: bool) -> None:
        """Idempotently add DMS v2 columns, upgrade UNIQUE constraint, and add v2 indexes."""
        if is_pg:
            with conn.cursor() as cur:
                self._ensure_doc_v2_columns_pg(cur)
        else:
            self._ensure_doc_v2_columns_sqlite(conn)

    @staticmethod
    def _split_ddl_tables_and_indexes(
        statements: Tuple[str, ...],
    ) -> Tuple[List[str], List[str]]:
        table_stmts: List[str] = []
        index_stmts: List[str] = []
        for raw in statements:
            stmt = raw.strip()
            if stmt.upper().startswith("CREATE INDEX") or stmt.upper().startswith(
                "CREATE UNIQUE INDEX"
            ):
                index_stmts.append(stmt)
            else:
                table_stmts.append(stmt)
        return table_stmts, index_stmts

    def _ensure_m8v2_columns_sqlite(self, conn: sqlite3.Connection) -> None:
        try:
            lra_cols = self._sqlite_table_columns(conn, "learned_rule_applications")
            if lra_cols:
                for col_name, col_def in _M8V2_RULE_APP_COLUMNS:
                    if col_name not in lra_cols:
                        conn.execute(
                            f"ALTER TABLE learned_rule_applications ADD COLUMN {col_name} {col_def}"
                        )
                        lra_cols.add(col_name)
        except Exception as exc:
            logger.debug(
                "SQLite M8 v2 column upgrader skipped for learned_rule_applications: %s",
                exc,
            )

    def _ensure_m8v2_columns_pg(self, cur: Any) -> None:
        for col_name, col_def in _M8V2_RULE_APP_COLUMNS:
            cur.execute(
                _adapt_ddl_for_postgres(
                    f"ALTER TABLE IF EXISTS learned_rule_applications "
                    f"ADD COLUMN IF NOT EXISTS {col_name} {col_def};"
                )
            )

    def _ensure_m8v2_columns_on_conn(self, conn: Any, is_pg: bool) -> None:
        """Idempotently add M8 v2 columns (`episode_id`, `score`) to `learned_rule_applications`."""
        if is_pg:
            with conn.cursor() as cur:
                self._ensure_m8v2_columns_pg(cur)
        else:
            self._ensure_m8v2_columns_sqlite(conn)

    def _ensure_workspace_and_build_columns_sqlite(self, conn: sqlite3.Connection) -> None:
        """Idempotently add workspace isolation & build-binding columns on SQLite Master DB."""
        for tbl, col_defs in (
            ("master_projects", _MASTER_PROJECT_WORKSPACE_COLUMNS),
            ("master_project_sources", _MASTER_SOURCE_BUILD_COLUMNS),
        ):
            try:
                existing_cols = self._sqlite_table_columns(conn, tbl)
                if not existing_cols:
                    continue
                for col_name, col_def in col_defs:
                    if col_name not in existing_cols:
                        conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col_name} {col_def}")
                        existing_cols.add(col_name)
            except Exception as exc:
                logger.debug(
                    "SQLite workspace/build column upgrader skipped for %s: %s",
                    tbl,
                    exc,
                )

    def _ensure_workspace_and_build_columns_pg(self, cur: Any) -> None:
        """Idempotently add workspace isolation & build-binding columns on PostgreSQL Master DB."""
        for tbl, col_defs in (
            ("master_projects", _MASTER_PROJECT_WORKSPACE_COLUMNS),
            ("master_project_sources", _MASTER_SOURCE_BUILD_COLUMNS),
        ):
            for col_name, col_def in col_defs:
                cur.execute(
                    _adapt_ddl_for_postgres(
                        f"ALTER TABLE IF EXISTS {tbl} "
                        f"ADD COLUMN IF NOT EXISTS {col_name} {col_def};"
                    )
                )

    def _ensure_workspace_and_build_columns_on_conn(self, conn: Any, is_pg: bool) -> None:
        """Idempotently add workspace isolation & build-binding columns to Master catalog tables."""
        if is_pg:
            with conn.cursor() as cur:
                self._ensure_workspace_and_build_columns_pg(cur)
        else:
            self._ensure_workspace_and_build_columns_sqlite(conn)

    def _ensure_template_hub_columns_sqlite(self, conn: sqlite3.Connection) -> None:
        """Idempotently add Template Hub columns & default index to SQLite `document_templates`."""
        try:
            existing_cols = self._sqlite_table_columns(conn, "document_templates")
            if not existing_cols:
                return
            for col_name, col_def in _TEMPLATE_HUB_COLUMNS:
                if col_name not in existing_cols:
                    conn.execute(
                        f"ALTER TABLE document_templates ADD COLUMN {col_name} {col_def}"
                    )
                    existing_cols.add(col_name)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_doc_tpl_default "
                "ON document_templates(project_id, target_persona, doc_role, is_default)"
            )
        except Exception as exc:
            logger.debug(
                "SQLite Template Hub column upgrader skipped for document_templates: %s",
                exc,
            )

    def _ensure_template_hub_columns_pg(self, cur: Any) -> None:
        """Idempotently add Template Hub columns & default index to PostgreSQL `document_templates`."""
        for col_name, col_def in _TEMPLATE_HUB_COLUMNS:
            cur.execute(
                _adapt_ddl_for_postgres(
                    f"ALTER TABLE IF EXISTS document_templates "
                    f"ADD COLUMN IF NOT EXISTS {col_name} {col_def};"
                )
            )
        cur.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_name = %s",
            ("document_templates",),
        )
        if cur.fetchone():
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_doc_tpl_default "
                "ON document_templates(project_id, target_persona, doc_role, is_default);"
            )

    def _ensure_template_hub_columns_on_conn(self, conn: Any, is_pg: bool) -> None:
        """Idempotently extend Master DB `document_templates` with Template Hub v2 columns."""
        if is_pg:
            with conn.cursor() as cur:
                self._ensure_template_hub_columns_pg(cur)
        else:
            self._ensure_template_hub_columns_sqlite(conn)

    def _ensure_v2_project_root_tables_sqlite(self, conn: sqlite3.Connection) -> None:
        table_stmts, index_stmts = self._split_ddl_tables_and_indexes(
            _V2_PROJECT_ROOT_STATEMENTS
        )
        for stmt in table_stmts:
            conn.execute(stmt)
        try:
            rca_cols = self._sqlite_table_columns(conn, "v3_rca_incidents")
            if rca_cols:
                for col_name, col_def in _RCA_V2_COLUMNS:
                    if col_name not in rca_cols:
                        conn.execute(
                            f"ALTER TABLE v3_rca_incidents ADD COLUMN {col_name} {col_def}"
                        )
        except Exception as exc:
            logger.debug("SQLite root v2 RCA column upgrader skipped: %s", exc)
        self._ensure_m8v2_columns_sqlite(conn)
        for stmt in index_stmts:
            conn.execute(stmt)

    def _ensure_v2_project_root_tables_pg(self, cur: Any) -> None:
        table_stmts, index_stmts = self._split_ddl_tables_and_indexes(
            _V2_PROJECT_ROOT_STATEMENTS
        )
        for stmt in table_stmts:
            cur.execute(_adapt_ddl_for_postgres(stmt))
        for col_name, col_def in _RCA_V2_COLUMNS:
            cur.execute(
                f"ALTER TABLE IF EXISTS v3_rca_incidents ADD COLUMN IF NOT EXISTS {col_name} {col_def};"
            )
        self._ensure_m8v2_columns_pg(cur)
        for stmt in index_stmts:
            cur.execute(_adapt_ddl_for_postgres(stmt))

    def _ensure_v2_project_root_tables_on_conn(self, conn: Any, is_pg: bool) -> None:
        """Idempotently create all v3.1 project-root tables (incl. M9 ACL/working-sets) + unified v3_rca_incidents."""
        if is_pg:
            with conn.cursor() as cur:
                self._ensure_v2_project_root_tables_pg(cur)
        else:
            self._ensure_v2_project_root_tables_sqlite(conn)

    def _ensure_perf_indexes_on_conn(self, conn: Any, is_pg: bool) -> None:
        """Idempotently create high-impact retrieval indexes on vectors, document_units, and memories."""
        for stmt in _PERF_INDEX_STATEMENTS:
            try:
                if is_pg:
                    with conn.cursor() as cur:
                        cur.execute(stmt)
                else:
                    conn.execute(stmt)
            except Exception as exc:
                logger.debug("Perf index skipped (%s): %s", stmt, exc)

    def _init_tenant_tables_sqlite(
        self, conn: sqlite3.Connection, include_root: bool
    ) -> None:
        common_tables, common_indexes = self._split_ddl_tables_and_indexes(
            _TENANT_COMMON_STATEMENTS
        )
        for stmt in common_tables:
            conn.execute(stmt)
        self._ensure_source_columns_sqlite(
            conn, tables=("memories", "document_versions", "document_units")
        )
        self._ensure_doc_v2_columns_sqlite(conn)
        for stmt in common_indexes:
            conn.execute(stmt)
        self._ensure_perf_indexes_on_conn(conn, is_pg=False)
        if include_root:
            root_tables, root_indexes = self._split_ddl_tables_and_indexes(
                _ROOT_ONLY_STATEMENTS
            )
            for stmt in root_tables:
                conn.execute(stmt)
            self._ensure_source_columns_sqlite(conn, tables=("memory_branch_links",))
            self._ensure_v2_project_root_tables_sqlite(conn)
            for stmt in root_indexes:
                conn.execute(stmt)

    @staticmethod
    def _ensure_pg_trgm_extension(conn: Any, cur: Any, db_name: str) -> None:
        """Optionally enable pg_trgm in the project DB (non-fatal if DB user lacks privilege)."""
        use_sp = isinstance(cur, psycopg2.extensions.cursor) and not bool(
            getattr(conn, "autocommit", False)
        )
        if use_sp:
            cur.execute("SAVEPOINT pb_pg_trgm_ext_sp;")
        try:
            cur.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;")
            if use_sp:
                cur.execute("RELEASE SAVEPOINT pb_pg_trgm_ext_sp;")
        except Exception as exc:
            if use_sp:
                try:
                    cur.execute("ROLLBACK TO SAVEPOINT pb_pg_trgm_ext_sp;")
                    cur.execute("RELEASE SAVEPOINT pb_pg_trgm_ext_sp;")
                except Exception:
                    pass
            logger.debug(
                "Optional pg_trgm extension bootstrap skipped for DB '%s': %s",
                db_name,
                exc,
            )

    def _init_tenant_tables_pg(self, cur: Any, include_root: bool) -> None:
        common_tables, common_indexes = self._split_ddl_tables_and_indexes(
            _TENANT_COMMON_STATEMENTS
        )
        for stmt in common_tables:
            cur.execute(_adapt_ddl_for_postgres(stmt))
        self._ensure_source_columns_pg(
            cur, tables=("memories", "document_versions", "document_units")
        )
        self._ensure_doc_v2_columns_pg(cur)
        for stmt in common_indexes:
            cur.execute(_adapt_ddl_for_postgres(stmt))
        if include_root:
            root_tables, root_indexes = self._split_ddl_tables_and_indexes(
                _ROOT_ONLY_STATEMENTS
            )
            for stmt in root_tables:
                cur.execute(_adapt_ddl_for_postgres(stmt))
            self._ensure_source_columns_pg(cur, tables=("memory_branch_links",))
            self._ensure_v2_project_root_tables_pg(cur)
            for stmt in root_indexes:
                cur.execute(_adapt_ddl_for_postgres(stmt))

    @staticmethod
    def _is_pg_conn_alive(conn: Any) -> bool:
        if conn is None:
            return False
        closed = getattr(conn, "closed", 0)
        return not bool(closed)

    def _open_pg_conn(self, dsn: str) -> Any:
        conn = psycopg2.connect(dsn)
        conn.autocommit = True
        return conn

    def _get_or_open_pg_tenant_conn(self, db_name: str, schema_name: str, master_url: str) -> Any:
        key = (db_name, schema_name)
        conn = self._pg_conns.get(key)
        if not self._is_pg_conn_alive(conn):
            proj_url = _replace_pg_dbname(master_url, db_name)
            conn = self._open_pg_conn(proj_url)
            self._pg_conns[key] = conn
        return conn

    def _create_pg_views_for_branch(self, cur: Any, schema_name: str) -> None:
        schema_ident = psql.Identifier(schema_name)
        v_docs = psql.SQL(
            """
            CREATE OR REPLACE VIEW {s}.v_resolved_document_versions AS
            SELECT id, project_id, branch, doc_key, version, parent_version, base_branch,
                   filename, file_sha256, total_units, reused_units, new_units, deleted_units,
                   status, created_at, 'branch' AS resolved_tier,
                   source_id, scope, doc_role, title, author, created_by_username,
                   change_summary, tags_json, folder_path, owner, approval_status,
                   approved_by, approved_at, rollback_from_version, content_mime,
                   raw_blob_path, language, translation_source_ref,
                   supersedes_doc_keys_json, archived_at, updated_at
            FROM {s}.document_versions
            WHERE status = 'active'
            UNION ALL
            SELECT r.id, r.project_id, r.branch, r.doc_key, r.version, r.parent_version, r.base_branch,
                   r.filename, r.file_sha256, r.total_units, r.reused_units, r.new_units, r.deleted_units,
                   r.status, r.created_at, 'root' AS resolved_tier,
                   r.source_id, r.scope, r.doc_role, r.title, r.author, r.created_by_username,
                   r.change_summary, r.tags_json, r.folder_path, r.owner, r.approval_status,
                   r.approved_by, r.approved_at, r.rollback_from_version, r.content_mime,
                   r.raw_blob_path, r.language, r.translation_source_ref,
                   r.supersedes_doc_keys_json, r.archived_at, r.updated_at
            FROM pb_root.document_versions r
            WHERE r.status = 'active'
              AND NOT EXISTS (
                  SELECT 1 FROM {s}.document_versions b
                  WHERE b.project_id = r.project_id
                    AND b.source_id = r.source_id
                    AND b.doc_key = r.doc_key
                    AND b.status = 'active'
              )
              AND NOT EXISTS (
                  SELECT 1 FROM {s}.memory_overlay_tombstones t
                  WHERE t.project_id = r.project_id
                    AND t.target_type = 'doc'
                    AND t.target_key = r.doc_key
              );
            """
        ).format(s=schema_ident)
        v_units = psql.SQL(
            """
            CREATE OR REPLACE VIEW {s}.v_resolved_document_units AS
            SELECT u.id, u.project_id, u.branch, u.doc_key, u.version, u.unit_index, u.unit_type,
                   u.unit_title, u.unit_sha256, u.markdown_text, u.memory_ids_json,
                   'branch' AS resolved_tier,
                   u.source_id, u.scope, u.doc_role
            FROM {s}.document_units u
            INNER JOIN {s}.document_versions dv
              ON dv.project_id = u.project_id
             AND dv.source_id = u.source_id
             AND dv.branch = u.branch
             AND dv.doc_key = u.doc_key
             AND dv.version = u.version
            WHERE dv.status = 'active'
            UNION ALL
            SELECT u.id, u.project_id, u.branch, u.doc_key, u.version, u.unit_index, u.unit_type,
                   u.unit_title, u.unit_sha256, u.markdown_text, u.memory_ids_json,
                   'root' AS resolved_tier,
                   u.source_id, u.scope, u.doc_role
            FROM pb_root.document_units u
            INNER JOIN pb_root.document_versions r
              ON r.project_id = u.project_id
             AND r.source_id = u.source_id
             AND r.branch = u.branch
             AND r.doc_key = u.doc_key
             AND r.version = u.version
            WHERE r.status = 'active'
              AND NOT EXISTS (
                  SELECT 1 FROM {s}.document_versions b
                  WHERE b.project_id = r.project_id
                    AND b.source_id = r.source_id
                    AND b.doc_key = r.doc_key
                    AND b.status = 'active'
              )
              AND NOT EXISTS (
                  SELECT 1 FROM {s}.memory_overlay_tombstones t
                  WHERE t.project_id = r.project_id
                    AND t.target_type = 'doc'
                    AND t.target_key = r.doc_key
              );
            """
        ).format(s=schema_ident)
        cur.execute(v_docs)
        cur.execute(v_units)

    def ensure_project_database(
        self,
        project_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        root_branch: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Provision physical project database (PostgreSQL DB or SQLite dir) + `pb_root`."""
        with self._lock:
            _, _, is_pg, master_url = self._get_master_context()
            eff_root = _effective_root_branch(root_branch)

            raw_proj = (project_id or "default").strip() or "default"
            extra_branch: Optional[str] = None
            parsed_src: Optional[str] = None
            proj, parsed_src, parsed_br = parse_tenant_spec(
                raw_proj, default_branch=eff_root
            )
            if ":" in raw_proj and parsed_br != eff_root and parsed_br != "%":
                extra_branch = parsed_br

            if (
                proj in self._provisioned_projects
                and name is None
                and description is None
                and extra_branch is None
            ):
                return dict(self._provisioned_projects[proj])

            self.ensure_master_catalog()
            if root_branch is None and proj not in self._provisioned_projects:
                existing_proj = self._master_fetchone(
                    "SELECT root_branch FROM master_projects WHERE project_id = ?", (proj,)
                )
                if existing_proj and existing_proj.get("root_branch"):
                    eff_root = str(existing_proj["root_branch"])
            db_name = sanitize_project_db_name(proj)
            proj_name = (name or proj).strip() or proj
            proj_desc = description if description is not None else f"Project {proj_name}"
            now_ms = int(time.time() * 1000)
            now_sec = int(now_ms // 1000)

            sqlite_dir_str: Optional[str] = None
            root_sqlite_str: Optional[str] = None
            graph_sqlite_str: Optional[str] = None

            if is_pg:
                backend_type = "postgresql"
                descriptor = _mask_url(_replace_pg_dbname(master_url, db_name))

                admin_conn = self._open_pg_conn(master_url)
                try:
                    with admin_conn.cursor() as cur:
                        cur.execute(
                            "SELECT 1 FROM pg_database WHERE datname = %s", (db_name,)
                        )
                        exists = bool(cur.fetchone())
                        if not exists:
                            cur.execute(
                                psql.SQL("CREATE DATABASE {} ENCODING 'UTF8';").format(
                                    psql.Identifier(db_name)
                                )
                            )
                finally:
                    try:
                        admin_conn.close()
                    except Exception:
                        pass

                root_conn = self._get_or_open_pg_tenant_conn(db_name, "pb_root", master_url)
                with root_conn.cursor() as cur:
                    self._ensure_pg_trgm_extension(root_conn, cur, db_name)
                    cur.execute("CREATE SCHEMA IF NOT EXISTS pb_root;")
                    cur.execute("SET search_path TO pb_root, public;")
                    self._init_tenant_tables_pg(cur, include_root=True)
            else:
                backend_type = "sqlite"
                projects_root = self._resolve_sqlite_projects_root(master_url)
                if projects_root is None:
                    descriptor = f":memory:{db_name}"
                    root_sqlite_str = ":memory:"
                    graph_sqlite_str = ":memory:"
                    if (db_name, "pb_root") not in self._sqlite_conns:
                        self._sqlite_conns[(db_name, "pb_root")] = (
                            self._open_sqlite_tenant_conn(":memory:", include_root=True)
                        )
                else:
                    proj_dir = projects_root / db_name
                    proj_dir.mkdir(parents=True, exist_ok=True)
                    sqlite_dir_str = str(proj_dir)
                    root_sqlite_path = proj_dir / "pb_root.sqlite"
                    graph_sqlite_path = proj_dir / "graph.sqlite"
                    root_sqlite_str = str(root_sqlite_path)
                    graph_sqlite_str = str(graph_sqlite_path)
                    descriptor = sqlite_dir_str
                    if (db_name, "pb_root") not in self._sqlite_conns:
                        self._sqlite_conns[(db_name, "pb_root")] = (
                            self._open_sqlite_tenant_conn(
                                root_sqlite_str, include_root=True
                            )
                        )

            self._master_execute(
                """
                INSERT INTO master_projects (
                    project_id, name, description, db_name, root_branch, root_schema,
                    backend_type, db_descriptor, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (project_id) DO UPDATE SET
                    name = excluded.name,
                    description = COALESCE(excluded.description, master_projects.description),
                    root_branch = excluded.root_branch,
                    backend_type = excluded.backend_type,
                    db_descriptor = excluded.db_descriptor,
                    status = 'active',
                    updated_at = excluded.updated_at
                """.replace("excluded.", "EXCLUDED." if is_pg else "excluded."),
                (
                    proj,
                    proj_name,
                    proj_desc,
                    db_name,
                    eff_root,
                    "pb_root",
                    backend_type,
                    descriptor,
                    "active",
                    now_ms,
                    now_ms,
                ),
            )

            if self._master_table_exists("projects"):
                self._master_execute(
                    """
                    INSERT INTO projects (id, name, description, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT (id) DO UPDATE SET
                        name = excluded.name,
                        description = COALESCE(excluded.description, projects.description),
                        updated_at = excluded.updated_at
                    """.replace("excluded.", "EXCLUDED." if is_pg else "excluded."),
                    (proj, proj_name, proj_desc, now_sec, now_sec),
                )

            self._master_execute(
                """
                INSERT INTO master_branches (
                    project_id, branch_name, db_name, schema_name, base_branch,
                    is_root, has_graph_schema, has_doc_schema, author, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (project_id, branch_name) DO UPDATE SET
                    db_name = excluded.db_name,
                    schema_name = excluded.schema_name,
                    is_root = excluded.is_root,
                    updated_at = excluded.updated_at
                """.replace("excluded.", "EXCLUDED." if is_pg else "excluded."),
                (
                    proj,
                    eff_root,
                    db_name,
                    "pb_root",
                    eff_root,
                    1,
                    1,
                    1,
                    "system",
                    now_ms,
                    now_ms,
                ),
            )

            info: Dict[str, Any] = {
                "project_id": proj,
                "name": proj_name,
                "description": proj_desc,
                "db_name": db_name,
                "root_branch": eff_root,
                "root_schema": "pb_root",
                "backend_type": backend_type,
                "db_descriptor": descriptor,
                "sqlite_dir": sqlite_dir_str,
                "root_sqlite_path": root_sqlite_str,
                "graph_sqlite_path": graph_sqlite_str,
                "status": "active",
            }
            self._provisioned_projects[proj] = info
            self._project_root_branches[proj] = eff_root
            self._provisioned_branches.add((proj, "pb_root"))

            if extra_branch:
                if _normalize_subsource_id(parsed_src):
                    self.ensure_source_branch_schema(
                        proj,
                        str(parsed_src),
                        extra_branch,
                        base_branch=eff_root,
                    )
                else:
                    self.ensure_branch_schema(
                        proj, extra_branch, base_branch=eff_root, record_lineage=False
                    )

            return dict(info)

    def ensure_branch_schema(
        self,
        project_id: str,
        branch_name: str,
        base_branch: str = "main",
        author: str = "system",
        has_graph: bool = True,
        has_doc: bool = True,
        *,
        record_lineage: bool = True,
        preserve_existing_base: bool = False,
    ) -> Dict[str, Any]:
        """Provision a dedicated schema (`pb_br_*`) or SQLite DB inside the project DB."""
        with self._lock:
            proj = parse_tenant_from_user_id(project_id)[0]
            proj_info = self.ensure_project_database(proj)
            _, _, is_pg, master_url = self._get_master_context()

            eff_root = proj_info["root_branch"]
            br = (branch_name or eff_root).strip() or eff_root
            eff_base = (base_branch or eff_root).strip() or eff_root
            db_name = proj_info["db_name"]
            schema_name = sanitize_branch_schema_for_project(br, eff_root)
            is_root = 1 if schema_name == "pb_root" else 0
            now_ms = int(time.time() * 1000)

            if preserve_existing_base:
                existing_row = self._master_fetchone(
                    "SELECT base_branch FROM master_branches WHERE project_id = ? AND branch_name = ?",
                    (proj, br),
                )
                if existing_row and existing_row.get("base_branch"):
                    eff_base = str(existing_row["base_branch"])

            sqlite_path_str: Optional[str] = proj_info.get("root_sqlite_path")

            if schema_name != "pb_root":
                if is_pg:
                    br_conn = self._get_or_open_pg_tenant_conn(
                        db_name, schema_name, master_url
                    )
                    if (proj, schema_name) not in self._provisioned_branches:
                        with br_conn.cursor() as cur:
                            cur.execute(
                                psql.SQL("CREATE SCHEMA IF NOT EXISTS {};").format(
                                    psql.Identifier(schema_name)
                                )
                            )
                            cur.execute(
                                psql.SQL("SET search_path TO {}, public;").format(
                                    psql.Identifier(schema_name)
                                )
                            )
                            self._init_tenant_tables_pg(cur, include_root=False)
                            self._create_pg_views_for_branch(cur, schema_name)
                else:
                    sqlite_dir = proj_info.get("sqlite_dir")
                    if sqlite_dir:
                        sqlite_path_str = str(Path(sqlite_dir) / f"{schema_name}.sqlite")
                    else:
                        sqlite_path_str = ":memory:"
                    if (db_name, schema_name) not in self._sqlite_conns:
                        self._sqlite_conns[(db_name, schema_name)] = (
                            self._open_sqlite_tenant_conn(
                                sqlite_path_str, include_root=False
                            )
                        )

            self._provisioned_branches.add((proj, schema_name))

            if record_lineage and not is_root and eff_base and eff_base != br:
                self._upsert_root_branch_link(proj, br, eff_base, db_name, is_pg, master_url, now_ms)

            self._master_execute(
                """
                INSERT INTO master_branches (
                    project_id, branch_name, db_name, schema_name, base_branch,
                    is_root, has_graph_schema, has_doc_schema, author, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (project_id, branch_name) DO UPDATE SET
                    db_name = excluded.db_name,
                    schema_name = excluded.schema_name,
                    base_branch = excluded.base_branch,
                    has_graph_schema = excluded.has_graph_schema,
                    has_doc_schema = excluded.has_doc_schema,
                    author = excluded.author,
                    updated_at = excluded.updated_at
                """.replace("excluded.", "EXCLUDED." if is_pg else "excluded."),
                (
                    proj,
                    br,
                    db_name,
                    schema_name,
                    eff_base,
                    is_root,
                    1 if has_graph else 0,
                    1 if has_doc else 0,
                    author or "system",
                    now_ms,
                    now_ms,
                ),
            )

            return {
                "project_id": proj,
                "branch_name": br,
                "db_name": db_name,
                "schema_name": schema_name,
                "base_branch": eff_base,
                "is_root": bool(is_root),
                "sqlite_path": sqlite_path_str if not is_pg else None,
            }

    def _upsert_root_branch_link(
        self,
        proj: str,
        branch_name: str,
        base_branch: str,
        db_name: str,
        is_pg: bool,
        master_url: str,
        now_ms: int,
    ) -> None:
        sql = (
            "INSERT INTO memory_branch_links (project_id, branch, base_branch, updated_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT (project_id, branch) DO UPDATE SET "
            "base_branch = excluded.base_branch, updated_at = excluded.updated_at"
        )
        if is_pg:
            root_conn = self._get_or_open_pg_tenant_conn(db_name, "pb_root", master_url)
            with root_conn.cursor() as cur:
                cur.execute("SET search_path TO pb_root, public;")
                cur.execute(
                    sql.replace("?", "%s").replace("excluded.", "EXCLUDED."),
                    (proj, branch_name, base_branch, now_ms),
                )
        else:
            root_conn = self._sqlite_conns.get((db_name, "pb_root"))
            if root_conn is not None:
                root_conn.execute(sql, (proj, branch_name, base_branch, now_ms))

    def get_project_root_branch(self, project_id: str) -> str:
        """Return cached or persisted `root_branch` for `project_id`, falling back to global default."""
        with self._lock:
            eff_root = _effective_root_branch()
            proj = parse_tenant_from_user_id(project_id, default_branch=eff_root)[0]
            try:
                self._get_master_context()
            except Exception:
                pass
            if proj in self._provisioned_projects:
                rb = str(self._provisioned_projects[proj].get("root_branch") or "").strip()
                if rb:
                    self._project_root_branches[proj] = rb
                    return rb
            cached = self._project_root_branches.get(proj)
            if cached:
                return cached
            try:
                if self._master_table_exists("master_projects"):
                    row = self._master_fetchone(
                        "SELECT root_branch FROM master_projects WHERE project_id = ? LIMIT 1",
                        (proj,),
                    )
                    if row and row.get("root_branch"):
                        rb = str(row["root_branch"]).strip()
                        if rb:
                            self._project_root_branches[proj] = rb
                            return rb
            except Exception:
                pass
            return eff_root

    def _get_source_root_branch(
        self, proj: str, source_id: str, fallback_root: str
    ) -> str:
        cached = self._source_root_branches.get((proj, source_id))
        if cached:
            return cached
        if self._master_table_exists("master_project_sources"):
            row = self._master_fetchone(
                "SELECT root_branch FROM master_project_sources WHERE project_id = ? AND source_id = ?",
                (proj, source_id),
            )
            if row and row.get("root_branch"):
                rb = str(row["root_branch"]).strip() or fallback_root
                self._source_root_branches[(proj, source_id)] = rb
                return rb
        return fallback_root

    def get_tenant_connection(
        self,
        project_id: str,
        branch_name: str = "main",
        *,
        source_id: Optional[str] = None,
        record_lineage: bool = False,
    ) -> Tuple[Any, bool, str, str]:
        """Ensure project DB + branch/source schema exist and return `(conn, is_postgres, db_name, schema_name)`."""
        with self._lock:
            _, _, is_pg, master_url = self._get_master_context()
            eff_root = _effective_root_branch()
            proj = parse_tenant_from_user_id(project_id, default_branch=eff_root)[0]
            eff_source = _resolve_effective_subsource(project_id, source_id)

            if proj in self._provisioned_projects:
                proj_root = self._provisioned_projects[proj]["root_branch"]
            else:
                proj_root = self.get_project_root_branch(proj)

            br = (branch_name or proj_root).strip() or proj_root

            db_name = sanitize_project_db_name(proj)

            if eff_source is not None:
                src_root = self._get_source_root_branch(proj, eff_source, proj_root)
                schema_name = sanitize_source_schema_name(eff_source, br, src_root)
                if (proj, schema_name) not in self._provisioned_branches or proj not in self._provisioned_projects:
                    info = self.ensure_source_branch_schema(
                        proj,
                        eff_source,
                        br,
                        base_branch=src_root,
                    )
                    db_name = info["db_name"]
                    schema_name = info["schema_name"]

                if is_pg:
                    conn = self._get_or_open_pg_tenant_conn(db_name, schema_name, master_url)
                    with conn.cursor() as cur:
                        cur.execute(
                            psql.SQL("SET search_path TO {}, public;").format(
                                psql.Identifier(schema_name)
                            )
                        )
                    return conn, True, db_name, schema_name

                conn = self._sqlite_conns.get((db_name, schema_name))
                if conn is None:
                    info = self.ensure_source_branch_schema(
                        proj,
                        eff_source,
                        br,
                        base_branch=src_root,
                    )
                    conn = self._sqlite_conns[(info["db_name"], info["schema_name"])]
                    return conn, False, info["db_name"], info["schema_name"]
                return conn, False, db_name, schema_name

            schema_name = sanitize_branch_schema_for_project(br, proj_root)

            if (proj, schema_name) not in self._provisioned_branches or proj not in self._provisioned_projects:
                info = self.ensure_branch_schema(
                    proj,
                    br,
                    base_branch=proj_root,
                    record_lineage=record_lineage,
                    preserve_existing_base=True,
                )
                db_name = info["db_name"]
                schema_name = info["schema_name"]

            if is_pg:
                conn = self._get_or_open_pg_tenant_conn(db_name, schema_name, master_url)
                with conn.cursor() as cur:
                    cur.execute(
                        psql.SQL("SET search_path TO {}, public;").format(
                            psql.Identifier(schema_name)
                        )
                    )
                return conn, True, db_name, schema_name

            conn = self._sqlite_conns.get((db_name, schema_name))
            if conn is None:
                info = self.ensure_branch_schema(
                    proj,
                    br,
                    base_branch=proj_root,
                    record_lineage=record_lineage,
                    preserve_existing_base=True,
                )
                conn = self._sqlite_conns[(info["db_name"], info["schema_name"])]
                return conn, False, info["db_name"], info["schema_name"]
            return conn, False, db_name, schema_name

    def has_branch(
        self,
        project_id: str,
        branch_name: str = "main",
        *,
        source_id: Optional[str] = None,
    ) -> bool:
        """Check whether `(project_id, branch_name)` (or sub-source branch) has already been provisioned."""
        with self._lock:
            self._get_master_context()
            eff_root = _effective_root_branch()
            proj = parse_tenant_from_user_id(project_id, default_branch=eff_root)[0]
            eff_source = _resolve_effective_subsource(project_id, source_id)
            proj_root = (
                self._provisioned_projects[proj]["root_branch"]
                if proj in self._provisioned_projects
                else self.get_project_root_branch(proj)
            )
            br = (branch_name or proj_root).strip() or proj_root
            if eff_source is not None:
                src_root = self._get_source_root_branch(proj, eff_source, proj_root)
                schema_name = sanitize_source_schema_name(eff_source, br, src_root)
                if (proj, schema_name) in self._provisioned_branches:
                    db_name = sanitize_project_db_name(proj)
                    if (db_name, schema_name) in self._sqlite_conns or (
                        db_name,
                        schema_name,
                    ) in self._pg_conns:
                        return True
                if not self._master_table_exists("master_source_branches"):
                    return False
                row = self._master_fetchone(
                    "SELECT 1 AS ok FROM master_source_branches "
                    "WHERE project_id = ? AND source_id = ? AND branch_name = ?",
                    (proj, eff_source, br),
                )
                return bool(row)

            schema_name = sanitize_branch_schema_for_project(br, proj_root)
            if (proj, schema_name) in self._provisioned_branches:
                db_name = sanitize_project_db_name(proj)
                if (db_name, schema_name) in self._sqlite_conns or (
                    db_name,
                    schema_name,
                ) in self._pg_conns:
                    return True
            if not self._master_table_exists("master_branches"):
                return False
            row = self._master_fetchone(
                "SELECT 1 AS ok FROM master_branches WHERE project_id = ? AND branch_name = ?",
                (proj, br),
            )
            return bool(row)

    def list_project_branches(
        self, project_id: str, source_id: Optional[str] = None
    ) -> List[str]:
        """Return registered branch names for `project_id` (or sub-source) from catalog."""
        with self._lock:
            self._get_master_context()
            proj = parse_tenant_from_user_id(project_id)[0]
            eff_source = _normalize_subsource_id(source_id)
            if eff_source is not None:
                if not self._master_table_exists("master_source_branches"):
                    return []
                rows = self._master_fetchall(
                    "SELECT branch_name FROM master_source_branches "
                    "WHERE project_id = ? AND source_id = ? ORDER BY is_root DESC, created_at ASC",
                    (proj, eff_source),
                )
                return [str(r["branch_name"]) for r in rows if r.get("branch_name")]

            if not self._master_table_exists("master_branches"):
                return []
            rows = self._master_fetchall(
                "SELECT branch_name FROM master_branches "
                "WHERE project_id = ? ORDER BY is_root DESC, created_at ASC",
                (proj,),
            )
            return [str(r["branch_name"]) for r in rows if r.get("branch_name")]

    def list_all_registered_branches(self) -> List[Tuple[str, str]]:
        """Return all registered `(project_id, branch_name)` pairs from `master_branches`."""
        with self._lock:
            self._get_master_context()
            if not self._master_table_exists("master_branches"):
                return []
            rows = self._master_fetchall(
                "SELECT project_id, branch_name FROM master_branches "
                "ORDER BY project_id ASC, is_root DESC, created_at ASC"
            )
            return [
                (str(r["project_id"]), str(r["branch_name"]))
                for r in rows
                if r.get("project_id") and r.get("branch_name")
            ]

    def list_all_registered_root_branches(self) -> List[Tuple[str, str]]:
        """Return only canonical root `(project_id, root_branch)` pairs (skipping pb_br_* / pb_src_*)."""
        with self._lock:
            self._get_master_context()
            out: List[Tuple[str, str]] = []
            seen_projs: Set[str] = set()
            if self._master_table_exists("master_branches"):
                rows = self._master_fetchall(
                    "SELECT project_id, branch_name FROM master_branches "
                    "WHERE is_root = 1 ORDER BY project_id ASC, created_at ASC"
                )
                for r in rows:
                    pid = str(r.get("project_id") or "")
                    br = str(r.get("branch_name") or "")
                    if pid and br and pid not in seen_projs:
                        seen_projs.add(pid)
                        out.append((pid, br))
            if self._master_table_exists("master_projects"):
                prows = self._master_fetchall(
                    "SELECT project_id, root_branch FROM master_projects ORDER BY project_id ASC"
                )
                for r in prows:
                    pid = str(r.get("project_id") or "")
                    br = str(r.get("root_branch") or _effective_root_branch())
                    if pid and pid not in seen_projs:
                        seen_projs.add(pid)
                        out.append((pid, br))
            return out

    def list_all_registered_branch_targets(self) -> List[Tuple[str, Optional[str], str]]:
        """Return all registered `(project_id, source_id_or_none, branch_name)` targets across root & sub-sources."""
        with self._lock:
            self._get_master_context()
            targets: List[Tuple[str, Optional[str], str]] = []
            if self._master_table_exists("master_branches"):
                rows = self._master_fetchall(
                    "SELECT project_id, branch_name FROM master_branches "
                    "ORDER BY project_id ASC, is_root DESC, created_at ASC"
                )
                for r in rows:
                    if r.get("project_id") and r.get("branch_name"):
                        targets.append((str(r["project_id"]), None, str(r["branch_name"])))
            if self._master_table_exists("master_source_branches"):
                srows = self._master_fetchall(
                    "SELECT project_id, source_id, branch_name FROM master_source_branches "
                    "ORDER BY project_id ASC, source_id ASC, is_root DESC, created_at ASC"
                )
                for r in srows:
                    if r.get("project_id") and r.get("source_id") and r.get("branch_name"):
                        targets.append(
                            (
                                str(r["project_id"]),
                                str(r["source_id"]),
                                str(r["branch_name"]),
                            )
                        )
            return targets

    def remember_memory_id(
        self,
        memory_id: Optional[str],
        project_id: str,
        branch_name: str,
        source_id: Optional[str] = None,
    ) -> None:
        """Cache `memory_id -> (project_id, branch_name)` (and source hint) for O(1) ID routing."""
        if not memory_id:
            return
        mid = str(memory_id).strip()
        if not mid:
            return
        with self._lock:
            self._memory_id_hints[mid] = (project_id, branch_name)
            self._memory_id_hints.move_to_end(mid)
            eff_src = _normalize_subsource_id(source_id)
            if eff_src is not None:
                self._memory_source_hints[mid] = eff_src
                self._memory_source_hints.move_to_end(mid)
            else:
                self._memory_source_hints.pop(mid, None)
            while len(self._memory_id_hints) > _MAX_MEMORY_HINTS:
                evicted_mid, _ = self._memory_id_hints.popitem(last=False)
                self._memory_source_hints.pop(evicted_mid, None)
            while len(self._memory_source_hints) > _MAX_MEMORY_HINTS:
                self._memory_source_hints.popitem(last=False)

    def lookup_memory_hint(self, memory_id: Optional[str]) -> Optional[Tuple[str, str]]:
        """Return cached `(project_id, branch_name)` for `memory_id`, if known."""
        if not memory_id:
            return None
        mid = str(memory_id).strip()
        if not mid:
            return None
        with self._lock:
            hint = self._memory_id_hints.get(mid)
            if hint is not None:
                self._memory_id_hints.move_to_end(mid)
            return hint

    def lookup_memory_source_hint(self, memory_id: Optional[str]) -> Optional[str]:
        """Return cached sub-source ID for `memory_id`, if known."""
        if not memory_id:
            return None
        mid = str(memory_id).strip()
        if not mid:
            return None
        with self._lock:
            src = self._memory_source_hints.get(mid)
            if src is not None:
                self._memory_source_hints.move_to_end(mid)
            return src

    def get_project_graph_target(
        self, project_id: str, source_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Return GraphStore target descriptor for `project_id` (and optional sub-source)."""
        with self._lock:
            proj = parse_tenant_from_user_id(project_id)[0]
            eff_source = _resolve_effective_subsource(project_id, source_id)
            info = self.ensure_project_database(proj)
            _, _, is_pg, master_url = self._get_master_context()
            if eff_source is not None:
                src_root = self._get_source_root_branch(
                    proj, eff_source, info["root_branch"]
                )
                root_schema = sanitize_source_schema_name(
                    eff_source, src_root, src_root
                )
                sqlite_path: Optional[str] = None
                if not is_pg:
                    sqlite_dir = info.get("sqlite_dir")
                    if sqlite_dir:
                        src_dir = (
                            Path(sqlite_dir)
                            / "sources"
                            / _source_dir_slug(eff_source)
                        )
                        src_dir.mkdir(parents=True, exist_ok=True)
                        sqlite_path = str(src_dir / "graph.sqlite")
                    else:
                        sqlite_path = ":memory:"
                return {
                    "is_postgres": is_pg,
                    "db_name": info["db_name"],
                    "dsn": _replace_pg_dbname(master_url, info["db_name"]) if is_pg else None,
                    "sqlite_path": sqlite_path,
                    "root_schema": root_schema,
                    "source_id": eff_source,
                }
            return {
                "is_postgres": is_pg,
                "db_name": info["db_name"],
                "dsn": _replace_pg_dbname(master_url, info["db_name"]) if is_pg else None,
                "sqlite_path": info["graph_sqlite_path"] if not is_pg else None,
                "root_schema": "pb_root",
            }

    def drop_branch_schema(self, project_id: str, branch_name: str) -> Dict[str, Any]:
        """Drop a non-root branch schema (or branch SQLite file) and remove catalog metadata."""
        with self._lock:
            _, _, is_pg, master_url = self._get_master_context()
            self.ensure_master_catalog()
            proj = parse_tenant_from_user_id(project_id)[0]
            proj_row = self._master_fetchone(
                "SELECT db_name, root_branch, db_descriptor FROM master_projects WHERE project_id = ?",
                (proj,),
            )
            eff_root = (
                str(proj_row["root_branch"])
                if proj_row and proj_row.get("root_branch")
                else _effective_root_branch()
            )
            br = (branch_name or "").strip()
            schema_name = sanitize_branch_schema_for_project(br, eff_root)
            if schema_name == "pb_root":
                raise ValueError("Cannot drop canonical root schema 'pb_root'")

            db_name = (
                str(proj_row["db_name"])
                if proj_row and proj_row.get("db_name")
                else sanitize_project_db_name(proj)
            )

            for cache_dict in (self._sqlite_conns, self._pg_conns):
                cached = cache_dict.pop((db_name, schema_name), None)
                if cached is not None:
                    try:
                        cached.close()
                    except Exception:
                        pass

            self._provisioned_branches.discard((proj, schema_name))
            stale_mids = [
                mid
                for mid, (p, b) in self._memory_id_hints.items()
                if p == proj and b == br
            ]
            for mid in stale_mids:
                self._memory_id_hints.pop(mid, None)

            if is_pg:
                proj_url = _replace_pg_dbname(master_url, db_name)
                conn = self._open_pg_conn(proj_url)
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            psql.SQL("DROP SCHEMA IF EXISTS {} CASCADE;").format(
                                psql.Identifier(schema_name)
                            )
                        )
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass

                root_conn = self._get_or_open_pg_tenant_conn(db_name, "pb_root", master_url)
                with root_conn.cursor() as cur:
                    cur.execute("SET search_path TO pb_root, public;")
                    cur.execute(
                        "DELETE FROM memory_branch_links WHERE project_id = %s AND branch = %s",
                        (proj, br),
                    )
            else:
                projects_root = self._resolve_sqlite_projects_root(master_url)
                if projects_root is not None:
                    proj_dir = projects_root / db_name
                    for suffix in ("", "-wal", "-shm"):
                        p = proj_dir / f"{schema_name}.sqlite{suffix}"
                        if p.exists():
                            try:
                                p.unlink()
                            except Exception:
                                pass
                root_conn = self._sqlite_conns.get((db_name, "pb_root"))
                if root_conn is not None:
                    root_conn.execute(
                        "DELETE FROM memory_branch_links WHERE project_id = ? AND branch = ?",
                        (proj, br),
                    )

            self._master_execute(
                "DELETE FROM master_branches WHERE project_id = ? AND branch_name = ?",
                (proj, br),
            )
            return {
                "status": "dropped",
                "project_id": proj,
                "branch_name": br,
                "db_name": db_name,
                "schema_name": schema_name,
            }

    def drop_project_database(self, project_id: str) -> Dict[str, Any]:
        """Drop a project's physical database/directory and remove all Master catalog entries."""
        with self._lock:
            _, _, is_pg, master_url = self._get_master_context()
            self.ensure_master_catalog()
            proj = parse_tenant_from_user_id(project_id)[0]
            proj_row = self._master_fetchone(
                "SELECT db_name FROM master_projects WHERE project_id = ?", (proj,)
            )
            db_name = (
                str(proj_row["db_name"])
                if proj_row and proj_row.get("db_name")
                else sanitize_project_db_name(proj)
            )

            for cache_dict in (self._sqlite_conns, self._pg_conns):
                for key in [k for k in cache_dict if k[0] == db_name]:
                    conn = cache_dict.pop(key, None)
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass

            self._provisioned_projects.pop(proj, None)
            self._project_root_branches.pop(proj, None)
            for key in [k for k in self._provisioned_branches if k[0] == proj]:
                self._provisioned_branches.discard(key)
            for key in [k for k in self._source_root_branches if k[0] == proj]:
                self._source_root_branches.pop(key, None)
            for mid in [m for m, (p, _) in self._memory_id_hints.items() if p == proj]:
                self._memory_id_hints.pop(mid, None)
                self._memory_source_hints.pop(mid, None)

            if is_pg:
                admin_conn = self._open_pg_conn(master_url)
                try:
                    with admin_conn.cursor() as cur:
                        try:
                            cur.execute(
                                "SELECT pg_terminate_backend(pid) "
                                "FROM pg_stat_activity "
                                "WHERE datname = %s AND pid <> pg_backend_pid()",
                                (db_name,),
                            )
                        except Exception:
                            pass
                        cur.execute(
                            psql.SQL("DROP DATABASE IF EXISTS {};").format(
                                psql.Identifier(db_name)
                            )
                        )
                finally:
                    try:
                        admin_conn.close()
                    except Exception:
                        pass
            else:
                projects_root = self._resolve_sqlite_projects_root(master_url)
                if projects_root is not None:
                    proj_dir = projects_root / db_name
                    if proj_dir.exists():
                        shutil.rmtree(proj_dir, ignore_errors=True)

            self._master_execute(
                "DELETE FROM master_branches WHERE project_id = ?", (proj,)
            )
            for tbl in (
                "master_source_branches",
                "master_project_sources",
                "master_source_upgrades",
                "master_shared_doc_bindings",
                "project_governance_policies",
                "document_templates",
                "project_memberships",
                "project_doc_build_targets",
                "doc_build_jobs",
            ):
                if self._master_table_exists(tbl):
                    self._master_execute(
                        f"DELETE FROM {tbl} WHERE project_id = ?", (proj,)
                    )
            self._master_execute(
                "DELETE FROM master_projects WHERE project_id = ?", (proj,)
            )
            if self._master_table_exists("projects"):
                self._master_execute("DELETE FROM projects WHERE id = ?", (proj,))

            # Best-effort cleanup of project-jailed template & translation blob directories
            for env_var, default_rel in (
                ("PB_TEMPLATES_DIR", ".projectbrain/template_blobs"),
                ("PB_TRANSLATION_ARTIFACTS_DIR", ".projectbrain/translation_blobs"),
            ):
                try:
                    raw_base = (os.getenv(env_var) or "").strip()
                    base_root = (
                        Path(raw_base).resolve()
                        if raw_base
                        else (Path.cwd() / default_rel).resolve()
                    )
                    if not base_root.exists() or not base_root.is_dir():
                        continue
                    raw_slug = proj.strip() if isinstance(proj, str) else ""
                    if not raw_slug or "\x00" in raw_slug or raw_slug in (".", ".."):
                        continue
                    slug = re.sub(r"[^A-Za-z0-9._-]", "_", raw_slug)
                    while ".." in slug:
                        slug = slug.replace("..", "_")
                    slug = slug.strip("._ ")[:128]
                    if not slug or slug in (".", ".."):
                        continue
                    target_raw = base_root / slug
                    if target_raw.is_symlink() or not target_raw.exists():
                        continue
                    target_resolved = target_raw.resolve()
                    if (
                        target_resolved != base_root
                        and target_resolved.is_relative_to(base_root)
                        and target_resolved.is_dir()
                    ):
                        shutil.rmtree(target_resolved, ignore_errors=True)
                except Exception as exc:
                    logger.debug(
                        "Blob directory cleanup skipped for %s (%s): %s",
                        proj,
                        env_var,
                        exc,
                    )

            return {
                "status": "dropped",
                "project_id": proj,
                "db_name": db_name,
            }

    # ------------------------------------------------------------------
    # Multi-Source Project Hub, Shared Doc Bindings & Cross-Source Graph
    # ------------------------------------------------------------------

    @staticmethod
    def _safe_json_loads(raw: Any, default: Any) -> Any:
        if raw is None:
            return default
        if isinstance(raw, (list, dict)):
            return raw
        try:
            parsed = json.loads(str(raw))
            return parsed if parsed is not None else default
        except Exception:
            return default

    def _format_source_row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(row)
        out["inherit_shared_docs"] = bool(row.get("inherit_shared_docs", 1))
        out["sync_generation"] = int(row.get("sync_generation") or 0)
        out["tech_stack"] = self._safe_json_loads(row.get("tech_stack_json"), [])
        out["metadata"] = self._safe_json_loads(row.get("metadata_json"), {})
        out["workspace_root_id"] = (
            str(row.get("workspace_root_id") or "primary").strip() or "primary"
        )
        ws_rel = row.get("workspace_rel_path")
        out["workspace_rel_path"] = (
            str(ws_rel).strip() if ws_rel is not None and str(ws_rel).strip() else None
        )
        out["default_mode"] = str(row.get("default_mode") or "delta").strip() or "delta"
        out["auto_split_docs"] = bool(
            1 if row.get("auto_split_docs") is None else row.get("auto_split_docs")
        )
        out["auto_link_sources"] = bool(
            1 if row.get("auto_link_sources") is None else row.get("auto_link_sources")
        )
        out["last_job_id"] = row.get("last_job_id")
        out["last_built_at"] = row.get("last_built_at")
        return out

    @staticmethod
    def _format_workspace_binding_row(row: Dict[str, Any]) -> Dict[str, Any]:
        ws_rel = row.get("workspace_rel_path")
        ws_rel_clean = (
            str(ws_rel).strip() if ws_rel is not None and str(ws_rel).strip() else None
        )
        src_rel = row.get("source_rel_path")
        src_rel_clean = (
            str(src_rel).strip() if src_rel is not None and str(src_rel).strip() else None
        )
        docs_rel = row.get("docs_rel_path")
        docs_rel_clean = (
            str(docs_rel).strip()
            if docs_rel is not None and str(docs_rel).strip()
            else None
        )
        parent_prog = row.get("parent_program")
        parent_prog_clean = (
            str(parent_prog).strip()
            if parent_prog is not None and str(parent_prog).strip()
            else None
        )
        root_id = str(row.get("workspace_root_id") or "primary").strip() or "primary"
        strict_raw = row.get("strict_fixed_doc_folders")
        strict_int = 1 if strict_raw is None else (1 if int(strict_raw) else 0)
        sync_raw = row.get("sync_uploads_to_disk")
        sync_int = 1 if sync_raw is None else (1 if int(sync_raw) else 0)
        raw_fm = row.get("folder_mapping_json")
        fm_dict: Dict[str, str] = {}
        fm_json_str = "{}"
        if isinstance(raw_fm, dict):
            fm_dict = {str(k): str(v) for k, v in raw_fm.items() if isinstance(k, str) and isinstance(v, str)}
            fm_json_str = json.dumps(fm_dict, ensure_ascii=False, separators=(",", ":"))
        elif isinstance(raw_fm, str) and raw_fm.strip():
            try:
                parsed_fm = json.loads(raw_fm)
                if isinstance(parsed_fm, dict):
                    fm_dict = {
                        str(k): str(v)
                        for k, v in parsed_fm.items()
                        if isinstance(k, str) and isinstance(v, str)
                    }
                    fm_json_str = json.dumps(fm_dict, ensure_ascii=False, separators=(",", ":"))
            except Exception:
                fm_dict = {}
                fm_json_str = "{}"
        workspace_bound = bool(ws_rel_clean and ws_rel_clean not in (".", "..", "/"))
        return {
            "project_id": str(row["project_id"]),
            "name": row.get("name") or str(row["project_id"]),
            "parent_program": parent_prog_clean,
            "workspace_root_id": root_id,
            "workspace_rel_path": ws_rel_clean,
            "source_rel_path": src_rel_clean,
            "docs_rel_path": docs_rel_clean,
            "strict_fixed_doc_folders": strict_int,
            "sync_uploads_to_disk": sync_int,
            "folder_mapping_json": fm_json_str,
            "folder_mapping": fm_dict,
            "workspace_bound": workspace_bound,
            "updated_at": row.get("updated_at"),
        }

    def _format_doc_build_target_row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(row)
        out["workspace_root_id"] = (
            str(row.get("workspace_root_id") or "primary").strip() or "primary"
        )
        out["branch"] = str(row.get("branch") or "main").strip() or "main"
        out["folder_mode"] = str(row.get("folder_mode") or "taxonomy").strip() or "taxonomy"
        out["selected_groups_json"] = str(row.get("selected_groups_json") or "[]")
        out["selected_groups"] = self._safe_json_loads(out["selected_groups_json"], [])
        out["last_file_count"] = int(row.get("last_file_count") or 0)
        out["last_summary_json"] = str(row.get("last_summary_json") or "{}")
        out["last_summary"] = self._safe_json_loads(out["last_summary_json"], {})
        return out

    def get_project_workspace_binding(self, project_id: str) -> Optional[Dict[str, Any]]:
        """Return workspace binding metadata for `project_id`, or None if unregistered in `master_projects`."""
        with self._lock:
            self._get_master_context()
            if not self._master_table_exists("master_projects"):
                return None
            self.ensure_master_catalog()
            proj = parse_tenant_from_user_id(project_id)[0]
            row = self._master_fetchone(
                "SELECT project_id, name, parent_program, workspace_root_id, "
                "workspace_rel_path, source_rel_path, docs_rel_path, "
                "strict_fixed_doc_folders, sync_uploads_to_disk, folder_mapping_json, updated_at "
                "FROM master_projects WHERE project_id = ?",
                (proj,),
            )
            if not row:
                return None
            return self._format_workspace_binding_row(row)

    def update_project_workspace_binding(
        self, project_id: str, **fields: Any
    ) -> Optional[Dict[str, Any]]:
        """Update workspace binding fields on an existing `master_projects` row."""
        with self._lock:
            self._get_master_context()
            self.ensure_master_catalog()
            proj = parse_tenant_from_user_id(project_id)[0]
            existing = self.get_project_workspace_binding(proj)
            if existing is None:
                return None

            set_clauses: List[str] = []
            params: List[Any] = []

            nullable_str_cols = (
                "parent_program",
                "workspace_rel_path",
                "source_rel_path",
                "docs_rel_path",
            )
            for key, val in fields.items():
                if key in nullable_str_cols:
                    clean_val = (
                        str(val).strip()
                        if val is not None and str(val).strip()
                        else None
                    )
                    set_clauses.append(f"{key} = ?")
                    params.append(clean_val)
                elif key == "workspace_root_id":
                    clean_root = (
                        str(val).strip()
                        if val is not None and str(val).strip()
                        else "primary"
                    )
                    set_clauses.append("workspace_root_id = ?")
                    params.append(clean_root)
                elif key in ("strict_fixed_doc_folders", "sync_uploads_to_disk"):
                    if val is not None:
                        set_clauses.append(f"{key} = ?")
                        params.append(1 if int(bool(val)) else 0)
                elif key in ("folder_mapping_json", "folder_mapping"):
                    if key == "folder_mapping" and "folder_mapping_json" in fields:
                        continue
                    from ..graphify_engine.doc_taxonomy import normalize_custom_folder_mapping

                    clean_fm = normalize_custom_folder_mapping(val)
                    set_clauses.append("folder_mapping_json = ?")
                    params.append(json.dumps(clean_fm, ensure_ascii=False, separators=(",", ":")))

            if not set_clauses:
                return existing

            now_ms = int(time.time() * 1000)
            set_clauses.append("updated_at = ?")
            params.append(now_ms)
            params.append(proj)

            self._master_execute(
                f"UPDATE master_projects SET {', '.join(set_clauses)} WHERE project_id = ?",
                tuple(params),
            )
            return self.get_project_workspace_binding(proj)

    def upsert_doc_build_target(
        self,
        project_id: str,
        display_name: str,
        workspace_rel_path: str,
        *,
        target_id: Optional[str] = None,
        workspace_root_id: str = "primary",
        branch: str = "main",
        folder_mode: str = "taxonomy",
        selected_groups: Optional[Any] = None,
        selected_groups_json: Optional[str] = None,
        created_by: Optional[str] = None,
        last_synced_at: Optional[int] = None,
        last_file_count: Optional[int] = None,
        last_summary: Optional[Any] = None,
        last_summary_json: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Insert or update a saved document build/sync target in `project_doc_build_targets`."""
        with self._lock:
            _, _, is_pg, _ = self._get_master_context()
            self.ensure_master_catalog()
            proj = parse_tenant_from_user_id(project_id)[0]
            disp = str(display_name or "").strip()
            rel = str(workspace_rel_path or "").strip()
            if not disp or not rel:
                raise ValueError("display_name and workspace_rel_path are required")

            tid = (target_id or "").strip() or f"dbt_{uuid.uuid4().hex[:16]}"
            existing = self._master_fetchone(
                "SELECT project_id, last_synced_at, last_file_count, last_summary_json "
                "FROM project_doc_build_targets WHERE target_id = ?",
                (tid,),
            )
            if existing is not None and str(existing.get("project_id") or "") != proj:
                raise ValueError("target_id belongs to a different project")

            eff_root_id = str(workspace_root_id or "primary").strip() or "primary"
            eff_branch = str(branch or "main").strip() or "main"
            eff_mode = str(folder_mode or "taxonomy").strip() or "taxonomy"

            if selected_groups_json is not None:
                groups_json = str(selected_groups_json)
            elif selected_groups is not None:
                groups_json = (
                    selected_groups
                    if isinstance(selected_groups, str)
                    else json.dumps(selected_groups)
                )
            else:
                groups_json = "[]"

            eff_synced_at = (
                last_synced_at
                if last_synced_at is not None
                else (existing.get("last_synced_at") if existing else None)
            )
            eff_file_count = (
                int(last_file_count)
                if last_file_count is not None
                else (int(existing.get("last_file_count") or 0) if existing else 0)
            )
            if last_summary_json is not None:
                eff_summary_json = str(last_summary_json)
            elif last_summary is not None:
                eff_summary_json = (
                    last_summary
                    if isinstance(last_summary, str)
                    else json.dumps(last_summary)
                )
            elif existing and existing.get("last_summary_json"):
                eff_summary_json = str(existing["last_summary_json"])
            else:
                eff_summary_json = "{}"

            now_ms = int(time.time() * 1000)
            self._master_execute(
                """
                INSERT INTO project_doc_build_targets (
                    target_id, project_id, display_name, workspace_root_id,
                    workspace_rel_path, branch, folder_mode, selected_groups_json,
                    last_synced_at, last_file_count, last_summary_json,
                    created_by, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (target_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    workspace_root_id = excluded.workspace_root_id,
                    workspace_rel_path = excluded.workspace_rel_path,
                    branch = excluded.branch,
                    folder_mode = excluded.folder_mode,
                    selected_groups_json = excluded.selected_groups_json,
                    last_synced_at = excluded.last_synced_at,
                    last_file_count = excluded.last_file_count,
                    last_summary_json = excluded.last_summary_json,
                    updated_at = excluded.updated_at
                """.replace("excluded.", "EXCLUDED." if is_pg else "excluded."),
                (
                    tid,
                    proj,
                    disp,
                    eff_root_id,
                    rel,
                    eff_branch,
                    eff_mode,
                    groups_json,
                    eff_synced_at,
                    eff_file_count,
                    eff_summary_json,
                    created_by,
                    now_ms,
                    now_ms,
                ),
            )
            row = self.get_doc_build_target(tid, proj)
            if row is not None:
                return row
            return self._format_doc_build_target_row(
                {
                    "target_id": tid,
                    "project_id": proj,
                    "display_name": disp,
                    "workspace_root_id": eff_root_id,
                    "workspace_rel_path": rel,
                    "branch": eff_branch,
                    "folder_mode": eff_mode,
                    "selected_groups_json": groups_json,
                    "last_synced_at": eff_synced_at,
                    "last_file_count": eff_file_count,
                    "last_summary_json": eff_summary_json,
                    "created_by": created_by,
                    "created_at": now_ms,
                    "updated_at": now_ms,
                }
            )

    def update_doc_build_target_sync_stats(
        self,
        target_id: str,
        project_id: str,
        *,
        last_synced_at: int,
        last_file_count: int,
        last_summary: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        """Update last sync timestamp, file count, and summary JSON on a saved doc build target."""
        with self._lock:
            self._get_master_context()
            self.ensure_master_catalog()
            proj = parse_tenant_from_user_id(project_id)[0]
            tid = (target_id or "").strip()
            if not tid:
                return None
            existing = self.get_doc_build_target(tid, proj)
            if existing is None:
                return None
            if last_summary is None:
                summary_json = existing.get("last_summary_json", "{}")
            elif isinstance(last_summary, str):
                summary_json = last_summary
            else:
                summary_json = json.dumps(last_summary)
            now_ms = int(time.time() * 1000)
            self._master_execute(
                "UPDATE project_doc_build_targets "
                "SET last_synced_at = ?, last_file_count = ?, last_summary_json = ?, updated_at = ? "
                "WHERE target_id = ? AND project_id = ?",
                (int(last_synced_at), int(last_file_count), summary_json, now_ms, tid, proj),
            )
            return self.get_doc_build_target(tid, proj)

    def list_doc_build_targets(self, project_id: str) -> List[Dict[str, Any]]:
        """List saved document build targets for `project_id`."""
        with self._lock:
            self._get_master_context()
            if not self._master_table_exists("project_doc_build_targets"):
                return []
            proj = parse_tenant_from_user_id(project_id)[0]
            rows = self._master_fetchall(
                "SELECT * FROM project_doc_build_targets "
                "WHERE project_id = ? ORDER BY updated_at DESC, created_at DESC",
                (proj,),
            )
            return [self._format_doc_build_target_row(r) for r in rows]

    def get_doc_build_target(
        self, target_id: str, project_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Fetch a single saved document build target by `target_id` (optionally scoped to `project_id`)."""
        with self._lock:
            self._get_master_context()
            if not self._master_table_exists("project_doc_build_targets"):
                return None
            tid = (target_id or "").strip()
            if not tid:
                return None
            if project_id is not None and str(project_id).strip():
                proj = parse_tenant_from_user_id(project_id)[0]
                row = self._master_fetchone(
                    "SELECT * FROM project_doc_build_targets "
                    "WHERE target_id = ? AND project_id = ?",
                    (tid, proj),
                )
            else:
                row = self._master_fetchone(
                    "SELECT * FROM project_doc_build_targets WHERE target_id = ?",
                    (tid,),
                )
            return self._format_doc_build_target_row(row) if row else None

    def delete_doc_build_target(self, target_id: str, project_id: str) -> bool:
        """Delete a saved document build target row by `(target_id, project_id)`."""
        with self._lock:
            self._get_master_context()
            if not self._master_table_exists("project_doc_build_targets"):
                return False
            tid = (target_id or "").strip()
            if not tid:
                return False
            proj = parse_tenant_from_user_id(project_id)[0]
            existing = self.get_doc_build_target(tid, proj)
            if existing is None:
                return False
            self._master_execute(
                "DELETE FROM project_doc_build_targets WHERE target_id = ? AND project_id = ?",
                (tid, proj),
            )
            return True

    def _format_relation_row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(row)
        out["is_bidirectional"] = bool(row.get("is_bidirectional", 0))
        out["confidence_score"] = float(
            row["confidence_score"] if row.get("confidence_score") is not None else 1.0
        )
        out["contract_metadata"] = self._safe_json_loads(
            row.get("contract_metadata_json"), {}
        )
        return out

    def _get_project_root_conn(self, project_id: str) -> Tuple[Any, bool, str]:
        """Return `(conn, is_pg, clean_project_id)` targeting Project DB `pb_root` (or Master if single-DB)."""
        proj = parse_tenant_from_user_id(project_id)[0]
        if not is_multi_db_enabled():
            _, conn, is_pg, _ = self._get_master_context()
            return conn, is_pg, proj
        proj_info = self.ensure_project_database(proj)
        eff_root = str(proj_info.get("root_branch") or _effective_root_branch())
        conn, is_pg, _, _ = self.get_tenant_connection(
            proj, eff_root, source_id="__default__"
        )
        return conn, is_pg, proj

    def _project_root_execute(
        self, project_id: str, sql: str, params: tuple = ()
    ) -> int:
        conn, is_pg, _ = self._get_project_root_conn(project_id)
        if is_pg:
            pg_sql = sql.replace("?", "%s").replace("excluded.", "EXCLUDED.")
            with conn.cursor() as cur:
                if params:
                    cur.execute(pg_sql, tuple(params))
                else:
                    cur.execute(pg_sql)
                return int(getattr(cur, "rowcount", 0) or 0)
        res = conn.execute(sql, params)
        try:
            conn.commit()
        except Exception:
            pass
        return int(getattr(res, "rowcount", 0) or 0)

    def _project_root_fetchall(
        self, project_id: str, sql: str, params: tuple = ()
    ) -> List[Dict[str, Any]]:
        conn, is_pg, _ = self._get_project_root_conn(project_id)
        if is_pg:
            pg_sql = sql.replace("?", "%s")
            try:
                cur_ctx = conn.cursor(cursor_factory=RealDictCursor)
            except TypeError:
                cur_ctx = conn.cursor()
            with cur_ctx as cur:
                if params:
                    cur.execute(pg_sql, tuple(params))
                else:
                    cur.execute(pg_sql)
                rows = cur.fetchall()
                return self._normalize_pg_rows(rows, cur.description)
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def _project_root_fetchone(
        self, project_id: str, sql: str, params: tuple = ()
    ) -> Optional[Dict[str, Any]]:
        rows = self._project_root_fetchall(project_id, sql, params)
        return rows[0] if rows else None

    def _project_exists_in_catalog(self, proj: str) -> bool:
        if proj in self._provisioned_projects:
            return True
        if not self._master_table_exists("master_projects"):
            return False
        row = self._master_fetchone(
            "SELECT 1 AS ok FROM master_projects WHERE project_id = ?", (proj,)
        )
        return bool(row)

    def ensure_source_branch_schema(
        self,
        project_id: str,
        source_id: str,
        branch_name: str,
        base_branch: str = "main",
        author: str = "system",
        has_graph: bool = True,
        has_doc: bool = True,
        source_version: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Provision a dedicated schema (`pb_src_*`) or SQLite DB for `(project_id, source_id, branch_name)`."""
        with self._lock:
            proj = parse_tenant_from_user_id(project_id)[0]
            eff_src = _normalize_subsource_id(source_id)
            if eff_src is None:
                return self.ensure_branch_schema(
                    proj,
                    branch_name,
                    base_branch=base_branch,
                    author=author,
                    has_graph=has_graph,
                    has_doc=has_doc,
                )

            proj_info = self.ensure_project_database(proj)
            _, _, is_pg, master_url = self._get_master_context()
            self.ensure_master_catalog()

            src_row = self._master_fetchone(
                "SELECT root_branch, current_version, sync_generation "
                "FROM master_project_sources WHERE project_id = ? AND source_id = ?",
                (proj, eff_src),
            )
            eff_root = (
                str(src_row["root_branch"]).strip()
                if src_row and src_row.get("root_branch")
                else self._get_source_root_branch(
                    proj, eff_src, str(proj_info.get("root_branch") or "main")
                )
            )
            self._source_root_branches[(proj, eff_src)] = eff_root

            br = (branch_name or eff_root).strip() or eff_root
            eff_base = (base_branch or eff_root).strip() or eff_root
            db_name = proj_info["db_name"]
            schema_name = sanitize_source_schema_name(eff_src, br, eff_root)
            root_schema_for_src = sanitize_source_schema_name(
                eff_src, eff_root, eff_root
            )
            is_root = 1 if (br == eff_root or schema_name == root_schema_for_src) else 0
            now_ms = int(time.time() * 1000)

            eff_ver = (
                source_version
                if source_version is not None
                else (
                    str(src_row["current_version"])
                    if src_row and src_row.get("current_version")
                    else "1.0.0"
                )
            )
            sync_gen = int(src_row.get("sync_generation") or 0) if src_row else 0

            sqlite_path_str: Optional[str] = None
            if is_pg:
                br_conn = self._get_or_open_pg_tenant_conn(
                    db_name, schema_name, master_url
                )
                if (proj, schema_name) not in self._provisioned_branches:
                    with br_conn.cursor() as cur:
                        cur.execute(
                            psql.SQL("CREATE SCHEMA IF NOT EXISTS {};").format(
                                psql.Identifier(schema_name)
                            )
                        )
                        cur.execute(
                            psql.SQL("SET search_path TO {}, public;").format(
                                psql.Identifier(schema_name)
                            )
                        )
                        self._init_tenant_tables_pg(cur, include_root=False)
            else:
                sqlite_dir = proj_info.get("sqlite_dir")
                if sqlite_dir:
                    src_dir = Path(sqlite_dir) / "sources" / _source_dir_slug(eff_src)
                    src_dir.mkdir(parents=True, exist_ok=True)
                    sqlite_path_str = str(src_dir / f"{schema_name}.sqlite")
                else:
                    sqlite_path_str = ":memory:"
                if (db_name, schema_name) not in self._sqlite_conns:
                    self._sqlite_conns[(db_name, schema_name)] = (
                        self._open_sqlite_tenant_conn(
                            sqlite_path_str, include_root=False
                        )
                    )

            self._provisioned_branches.add((proj, schema_name))

            self._master_execute(
                """
                INSERT INTO master_source_branches (
                    project_id, source_id, branch_name, db_name, schema_name, base_branch,
                    is_root, has_graph_schema, has_doc_schema, source_version, sync_generation,
                    commit_sha, author, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (project_id, source_id, branch_name) DO UPDATE SET
                    db_name = excluded.db_name,
                    schema_name = excluded.schema_name,
                    base_branch = excluded.base_branch,
                    is_root = excluded.is_root,
                    has_graph_schema = excluded.has_graph_schema,
                    has_doc_schema = excluded.has_doc_schema,
                    source_version = COALESCE(excluded.source_version, master_source_branches.source_version),
                    author = excluded.author,
                    updated_at = excluded.updated_at
                """.replace("excluded.", "EXCLUDED." if is_pg else "excluded."),
                (
                    proj,
                    eff_src,
                    br,
                    db_name,
                    schema_name,
                    eff_base,
                    is_root,
                    1 if has_graph else 0,
                    1 if has_doc else 0,
                    eff_ver,
                    sync_gen,
                    None,
                    author or "system",
                    now_ms,
                    now_ms,
                ),
            )

            return {
                "project_id": proj,
                "source_id": eff_src,
                "branch_name": br,
                "db_name": db_name,
                "schema_name": schema_name,
                "base_branch": eff_base,
                "is_root": bool(is_root),
                "has_graph_schema": bool(has_graph),
                "has_doc_schema": bool(has_doc),
                "source_version": eff_ver,
                "sync_generation": sync_gen,
                "sqlite_path": sqlite_path_str if not is_pg else None,
            }

    def register_project_source(
        self,
        project_id: str,
        source_id: str,
        display_name: Optional[str] = None,
        source_type: str = "service",
        tech_stack: Optional[Any] = None,
        repo_url: Optional[str] = None,
        workspace_subpath: Optional[str] = None,
        root_branch: str = "main",
        current_version: str = "1.0.0",
        inherit_shared_docs: bool = True,
        metadata: Optional[Dict[str, Any]] = None,
        workspace_root_id: Optional[str] = None,
        workspace_rel_path: Optional[str] = None,
        default_mode: Optional[str] = None,
        auto_split_docs: Optional[bool] = None,
        auto_link_sources: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Register (or update) a sub-source within `project_id` and provision its root schema."""
        with self._lock:
            proj = parse_tenant_from_user_id(project_id)[0]
            eff_src = _normalize_subsource_id(source_id)
            if eff_src is None:
                raise ValueError(
                    "Invalid sub-source id: cannot be empty, '__default__', or '__shared__'"
                )

            proj_info = self.ensure_project_database(proj)
            _, _, is_pg, _ = self._get_master_context()
            self.ensure_master_catalog()

            eff_root = (
                (root_branch or "").strip()
                or str(proj_info.get("root_branch") or _effective_root_branch())
            )
            root_schema = sanitize_source_schema_name(eff_src, eff_root, eff_root)
            self._source_root_branches[(proj, eff_src)] = eff_root

            if tech_stack is None:
                tech_stack_json = "[]"
            elif isinstance(tech_stack, str):
                tech_stack_json = tech_stack
            else:
                tech_stack_json = json.dumps(tech_stack)

            if metadata is None:
                metadata_json = "{}"
            elif isinstance(metadata, str):
                metadata_json = metadata
            else:
                metadata_json = json.dumps(metadata)

            disp = (display_name or eff_src).strip() or eff_src
            eff_type = (source_type or "service").strip() or "service"
            eff_ver = (current_version or "1.0.0").strip() or "1.0.0"
            inherit_int = 1 if inherit_shared_docs else 0
            eff_ws_root = (
                str(workspace_root_id).strip()
                if workspace_root_id is not None and str(workspace_root_id).strip()
                else None
            )
            eff_ws_rel = (
                str(workspace_rel_path).strip()
                if workspace_rel_path is not None and str(workspace_rel_path).strip()
                else None
            )
            eff_def_mode = (
                str(default_mode).strip()
                if default_mode is not None and str(default_mode).strip()
                else None
            )
            eff_split_int = (
                (1 if auto_split_docs else 0) if auto_split_docs is not None else None
            )
            eff_link_int = (
                (1 if auto_link_sources else 0) if auto_link_sources is not None else None
            )
            now_ms = int(time.time() * 1000)
            rec_id = (
                f"src_{hashlib.sha256(f'{proj}::{eff_src}'.encode('utf-8')).hexdigest()[:16]}"
            )

            ws_root_update = (
                "excluded.workspace_root_id"
                if eff_ws_root is not None
                else "master_project_sources.workspace_root_id"
            )
            def_mode_update = (
                "excluded.default_mode"
                if eff_def_mode is not None
                else "master_project_sources.default_mode"
            )
            split_update = (
                "excluded.auto_split_docs"
                if eff_split_int is not None
                else "master_project_sources.auto_split_docs"
            )
            link_update = (
                "excluded.auto_link_sources"
                if eff_link_int is not None
                else "master_project_sources.auto_link_sources"
            )

            self._master_execute(
                f"""
                INSERT INTO master_project_sources (
                    id, project_id, source_id, display_name, source_type, tech_stack_json,
                    repo_url, workspace_subpath, workspace_root_id, workspace_rel_path,
                    default_mode, auto_split_docs, auto_link_sources,
                    root_branch, root_schema, current_version,
                    sync_generation, last_commit_sha, last_sync_status, inherit_shared_docs,
                    status, metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (project_id, source_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    source_type = excluded.source_type,
                    tech_stack_json = excluded.tech_stack_json,
                    repo_url = COALESCE(excluded.repo_url, master_project_sources.repo_url),
                    workspace_subpath = COALESCE(excluded.workspace_subpath, master_project_sources.workspace_subpath),
                    workspace_root_id = {ws_root_update},
                    workspace_rel_path = COALESCE(excluded.workspace_rel_path, master_project_sources.workspace_rel_path),
                    default_mode = {def_mode_update},
                    auto_split_docs = {split_update},
                    auto_link_sources = {link_update},
                    root_branch = excluded.root_branch,
                    root_schema = excluded.root_schema,
                    current_version = COALESCE(excluded.current_version, master_project_sources.current_version),
                    inherit_shared_docs = excluded.inherit_shared_docs,
                    status = 'active',
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at
                """.replace("excluded.", "EXCLUDED." if is_pg else "excluded."),
                (
                    rec_id,
                    proj,
                    eff_src,
                    disp,
                    eff_type,
                    tech_stack_json,
                    repo_url,
                    workspace_subpath,
                    eff_ws_root or "primary",
                    eff_ws_rel,
                    eff_def_mode or "delta",
                    1 if eff_split_int is None else eff_split_int,
                    1 if eff_link_int is None else eff_link_int,
                    eff_root,
                    root_schema,
                    eff_ver,
                    0,
                    None,
                    "pending",
                    inherit_int,
                    "active",
                    metadata_json,
                    now_ms,
                    now_ms,
                ),
            )

            branch_info = self.ensure_source_branch_schema(
                proj,
                eff_src,
                eff_root,
                base_branch=eff_root,
                author="system",
                has_graph=True,
                has_doc=True,
                source_version=eff_ver,
            )

            src_obj = self.get_project_source(proj, eff_src)
            if src_obj is not None:
                src_obj["db_name"] = branch_info["db_name"]
                src_obj["sqlite_path"] = branch_info.get("sqlite_path")
                return src_obj
            return {
                "id": rec_id,
                "project_id": proj,
                "source_id": eff_src,
                "display_name": disp,
                "source_type": eff_type,
                "tech_stack": self._safe_json_loads(tech_stack_json, []),
                "tech_stack_json": tech_stack_json,
                "repo_url": repo_url,
                "workspace_subpath": workspace_subpath,
                "root_branch": eff_root,
                "root_schema": root_schema,
                "current_version": eff_ver,
                "sync_generation": 0,
                "last_commit_sha": None,
                "last_sync_status": "pending",
                "inherit_shared_docs": bool(inherit_int),
                "status": "active",
                "metadata": self._safe_json_loads(metadata_json, {}),
                "metadata_json": metadata_json,
                "created_at": now_ms,
                "updated_at": now_ms,
                "db_name": branch_info["db_name"],
                "sqlite_path": branch_info.get("sqlite_path"),
            }

    def list_project_sources(self, project_id: str) -> List[Dict[str, Any]]:
        """List registered sub-sources for `project_id`."""
        with self._lock:
            self._get_master_context()
            if not self._master_table_exists("master_project_sources"):
                return []
            proj = parse_tenant_from_user_id(project_id)[0]
            rows = self._master_fetchall(
                "SELECT * FROM master_project_sources "
                "WHERE project_id = ? ORDER BY created_at ASC, source_id ASC",
                (proj,),
            )
            return [self._format_source_row(r) for r in rows]

    def get_project_source(
        self, project_id: str, source_id: str
    ) -> Optional[Dict[str, Any]]:
        """Fetch a single registered sub-source descriptor for `(project_id, source_id)`."""
        with self._lock:
            self._get_master_context()
            if not self._master_table_exists("master_project_sources"):
                return None
            proj = parse_tenant_from_user_id(project_id)[0]
            src = (source_id or "").strip()
            if not src:
                return None
            row = self._master_fetchone(
                "SELECT * FROM master_project_sources WHERE project_id = ? AND source_id = ?",
                (proj, src),
            )
            if not row:
                return None
            formatted = self._format_source_row(row)
            if self._master_table_exists("master_source_branches"):
                branches = self._master_fetchall(
                    "SELECT * FROM master_source_branches "
                    "WHERE project_id = ? AND source_id = ? ORDER BY is_root DESC, created_at ASC",
                    (proj, src),
                )
                formatted["branches"] = [dict(b) for b in branches]
            return formatted

    def update_project_source(
        self, project_id: str, source_id: str, **fields: Any
    ) -> Optional[Dict[str, Any]]:
        """Update mutable attributes on a registered sub-source."""
        with self._lock:
            self.ensure_master_catalog()
            proj = parse_tenant_from_user_id(project_id)[0]
            src = (source_id or "").strip()
            existing = self.get_project_source(proj, src)
            if existing is None:
                return None

            set_clauses: List[str] = []
            params: List[Any] = []

            direct_cols = {
                "display_name",
                "source_type",
                "tech_stack_json",
                "repo_url",
                "workspace_subpath",
                "workspace_root_id",
                "workspace_rel_path",
                "default_mode",
                "last_job_id",
                "last_built_at",
                "root_branch",
                "root_schema",
                "current_version",
                "sync_generation",
                "last_commit_sha",
                "last_sync_status",
                "status",
                "metadata_json",
            }
            for key, val in fields.items():
                if key == "tech_stack":
                    set_clauses.append("tech_stack_json = ?")
                    params.append(
                        val if isinstance(val, str) else json.dumps(val or [])
                    )
                elif key == "metadata":
                    set_clauses.append("metadata_json = ?")
                    params.append(
                        val if isinstance(val, str) else json.dumps(val or {})
                    )
                elif key in ("inherit_shared_docs", "auto_split_docs", "auto_link_sources"):
                    set_clauses.append(f"{key} = ?")
                    params.append(1 if val else 0)
                elif key == "default_build_mode" and "default_mode" not in fields:
                    set_clauses.append("default_mode = ?")
                    params.append(val)
                elif key in direct_cols:
                    set_clauses.append(f"{key} = ?")
                    params.append(val)

            if not set_clauses:
                return existing

            now_ms = int(time.time() * 1000)
            set_clauses.append("updated_at = ?")
            params.append(now_ms)
            params.extend([proj, src])

            self._master_execute(
                f"UPDATE master_project_sources SET {', '.join(set_clauses)} "
                "WHERE project_id = ? AND source_id = ?",
                tuple(params),
            )
            if "root_branch" in fields and fields["root_branch"]:
                self._source_root_branches[(proj, src)] = str(fields["root_branch"]).strip()
            return self.get_project_source(proj, src)

    def drop_project_source(self, project_id: str, source_id: str) -> Dict[str, Any]:
        """Drop a single sub-source's SQLite subdir / PG schemas and catalog entries, leaving siblings & pb_root intact."""
        with self._lock:
            _, _, is_pg, master_url = self._get_master_context()
            self.ensure_master_catalog()
            proj = parse_tenant_from_user_id(project_id)[0]
            eff_src = _normalize_subsource_id(source_id)
            if eff_src is None:
                raise ValueError(
                    "Cannot drop canonical root/shared scope; provide an explicit sub-source id"
                )

            proj_row = self._master_fetchone(
                "SELECT db_name, root_branch FROM master_projects WHERE project_id = ?",
                (proj,),
            )
            db_name = (
                str(proj_row["db_name"])
                if proj_row and proj_row.get("db_name")
                else sanitize_project_db_name(proj)
            )
            proj_root = (
                str(proj_row["root_branch"])
                if proj_row and proj_row.get("root_branch")
                else _effective_root_branch()
            )
            src_root = self._get_source_root_branch(proj, eff_src, proj_root)
            src_prefix = f"pb_src_{_source_dir_slug(eff_src)}_"

            schemas_to_drop: Set[str] = {
                sanitize_source_schema_name(eff_src, src_root, src_root)
            }
            if self._master_table_exists("master_source_branches"):
                branch_rows = self._master_fetchall(
                    "SELECT schema_name FROM master_source_branches "
                    "WHERE project_id = ? AND source_id = ?",
                    (proj, eff_src),
                )
                for br_row in branch_rows:
                    if br_row.get("schema_name"):
                        schemas_to_drop.add(str(br_row["schema_name"]))

            for _, s_name in list(self._provisioned_branches):
                if s_name.startswith(src_prefix):
                    schemas_to_drop.add(s_name)

            for cache_dict in (self._sqlite_conns, self._pg_conns):
                for key in list(cache_dict.keys()):
                    if key[0] == db_name and (
                        key[1] in schemas_to_drop or key[1].startswith(src_prefix)
                    ):
                        schemas_to_drop.add(key[1])
                        conn = cache_dict.pop(key, None)
                        if conn is not None:
                            try:
                                conn.close()
                            except Exception:
                                pass

            for s_name in schemas_to_drop:
                self._provisioned_branches.discard((proj, s_name))
            self._source_root_branches.pop((proj, eff_src), None)

            stale_mids = [
                mid
                for mid, src_val in self._memory_source_hints.items()
                if src_val == eff_src
                and self._memory_id_hints.get(mid, (None, None))[0] == proj
            ]
            for mid in stale_mids:
                self._memory_source_hints.pop(mid, None)
                self._memory_id_hints.pop(mid, None)

            if is_pg:
                proj_url = _replace_pg_dbname(master_url, db_name)
                try:
                    conn = self._open_pg_conn(proj_url)
                    try:
                        with conn.cursor() as cur:
                            try:
                                cur.execute(
                                    "SELECT schema_name FROM information_schema.schemata "
                                    "WHERE schema_name LIKE %s",
                                    (f"{src_prefix}%",),
                                )
                                for row in cur.fetchall() or []:
                                    if row and row[0]:
                                        schemas_to_drop.add(str(row[0]))
                            except Exception:
                                pass
                            for s_name in sorted(schemas_to_drop):
                                cur.execute(
                                    psql.SQL("DROP SCHEMA IF EXISTS {} CASCADE;").format(
                                        psql.Identifier(s_name)
                                    )
                                )
                            try:
                                cur.execute(
                                    "SELECT 1 FROM information_schema.tables "
                                    "WHERE table_schema = 'pb_root' AND table_name = 'cross_source_relations'"
                                )
                                if cur.fetchone():
                                    cur.execute(
                                        "DELETE FROM pb_root.cross_source_relations "
                                        "WHERE project_id = %s AND (src_source_id = %s OR dst_source_id = %s)",
                                        (proj, eff_src, eff_src),
                                    )
                            except Exception:
                                pass
                            try:
                                cur.execute(
                                    "SELECT 1 FROM information_schema.tables "
                                    "WHERE table_schema = 'pb_root' AND table_name = 'cross_source_contract_artifacts'"
                                )
                                if cur.fetchone():
                                    cur.execute(
                                        "DELETE FROM pb_root.cross_source_contract_artifacts "
                                        "WHERE project_id = %s AND source_id = %s",
                                        (proj, eff_src),
                                    )
                            except Exception:
                                pass
                    finally:
                        try:
                            conn.close()
                        except Exception:
                            pass
                except Exception as exc:
                    logger.debug(
                        "PG cleanup warning dropping source %s@%s: %s",
                        proj,
                        eff_src,
                        exc,
                    )
            else:
                projects_root = self._resolve_sqlite_projects_root(master_url)
                root_conn = self._sqlite_conns.get((db_name, "pb_root"))
                opened_temp_root = False
                if projects_root is not None:
                    proj_dir = projects_root / db_name
                    src_dir = proj_dir / "sources" / _source_dir_slug(eff_src)
                    if src_dir.exists():
                        shutil.rmtree(src_dir, ignore_errors=True)
                    root_db_path = proj_dir / "pb_root.sqlite"
                    if root_conn is None and root_db_path.is_file():
                        root_conn = self._open_sqlite_tenant_conn(
                            str(root_db_path), include_root=True
                        )
                        opened_temp_root = True
                if root_conn is not None:
                    try:
                        has_rel = bool(
                            root_conn.execute(
                                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cross_source_relations'"
                            ).fetchone()
                        )
                        if has_rel:
                            root_conn.execute(
                                "DELETE FROM cross_source_relations "
                                "WHERE project_id = ? AND (src_source_id = ? OR dst_source_id = ?)",
                                (proj, eff_src, eff_src),
                            )
                        has_art = bool(
                            root_conn.execute(
                                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cross_source_contract_artifacts'"
                            ).fetchone()
                        )
                        if has_art:
                            root_conn.execute(
                                "DELETE FROM cross_source_contract_artifacts "
                                "WHERE project_id = ? AND source_id = ?",
                                (proj, eff_src),
                            )
                        root_conn.commit()
                    finally:
                        if opened_temp_root:
                            root_conn.close()

            if self._master_table_exists("master_source_branches"):
                self._master_execute(
                    "DELETE FROM master_source_branches WHERE project_id = ? AND source_id = ?",
                    (proj, eff_src),
                )
            if self._master_table_exists("master_project_sources"):
                self._master_execute(
                    "DELETE FROM master_project_sources WHERE project_id = ? AND source_id = ?",
                    (proj, eff_src),
                )
            if self._master_table_exists("master_source_upgrades"):
                self._master_execute(
                    "DELETE FROM master_source_upgrades WHERE project_id = ? AND source_id = ?",
                    (proj, eff_src),
                )
            if self._master_table_exists("master_shared_doc_bindings"):
                self._master_execute(
                    "DELETE FROM master_shared_doc_bindings WHERE project_id = ? AND target_source_id = ?",
                    (proj, eff_src),
                )

            return {
                "status": "dropped",
                "deleted": True,
                "project_id": proj,
                "source_id": eff_src,
                "db_name": db_name,
                "schemas_dropped": sorted(schemas_to_drop),
            }

    def record_source_upgrade(
        self,
        project_id: str,
        source_id: str,
        branch_name: str,
        to_version: str,
        *,
        from_version: Optional[str] = None,
        upgrade_mode: str = "delta",
        nodes_delta: int = 0,
        edges_delta: int = 0,
        docs_updated: int = 0,
        affected_relations: int = 0,
        drifted_relations: int = 0,
        commit_sha: Optional[str] = None,
        actor: str = "system",
    ) -> Dict[str, Any]:
        """Record an independent source upgrade/sync event and advance `sync_generation`."""
        with self._lock:
            proj = parse_tenant_from_user_id(project_id)[0]
            eff_src = _normalize_subsource_id(source_id) or (
                str(source_id or "").strip() or "__default__"
            )
            self._get_master_context()
            self.ensure_master_catalog()

            src_row = self._master_fetchone(
                "SELECT root_branch, current_version, sync_generation "
                "FROM master_project_sources WHERE project_id = ? AND source_id = ?",
                (proj, eff_src),
            )
            eff_from = (
                from_version
                if from_version is not None
                else (src_row.get("current_version") if src_row else None)
            )
            prev_gen = int(src_row.get("sync_generation") or 0) if src_row else 0
            next_gen = prev_gen + 1
            eff_br = (
                (branch_name or "").strip()
                or (str(src_row["root_branch"]).strip() if src_row and src_row.get("root_branch") else "")
                or _effective_root_branch()
            )
            eff_to = (to_version or "").strip() or (eff_from or "1.0.0")
            eff_mode = (upgrade_mode or "delta").strip() or "delta"
            eff_actor = (actor or "system").strip() or "system"
            now_ms = int(time.time() * 1000)
            upg_id = f"upg_{uuid.uuid4().hex[:16]}"

            self._master_execute(
                """
                INSERT INTO master_source_upgrades (
                    id, project_id, source_id, branch_name, from_version, to_version,
                    sync_generation, upgrade_mode, nodes_delta, edges_delta, docs_updated,
                    affected_relations, drifted_relations, commit_sha, actor, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    upg_id,
                    proj,
                    eff_src,
                    eff_br,
                    eff_from,
                    eff_to,
                    next_gen,
                    eff_mode,
                    int(nodes_delta or 0),
                    int(edges_delta or 0),
                    int(docs_updated or 0),
                    int(affected_relations or 0),
                    int(drifted_relations or 0),
                    commit_sha,
                    eff_actor,
                    now_ms,
                ),
            )

            if src_row is not None:
                self._master_execute(
                    """
                    UPDATE master_project_sources
                    SET current_version = ?,
                        sync_generation = ?,
                        last_commit_sha = COALESCE(?, last_commit_sha),
                        last_sync_status = 'synced',
                        updated_at = ?
                    WHERE project_id = ? AND source_id = ?
                    """,
                    (eff_to, next_gen, commit_sha, now_ms, proj, eff_src),
                )

            if self._master_table_exists("master_source_branches"):
                self._master_execute(
                    """
                    UPDATE master_source_branches
                    SET source_version = ?,
                        sync_generation = ?,
                        commit_sha = COALESCE(?, commit_sha),
                        updated_at = ?
                    WHERE project_id = ? AND source_id = ? AND branch_name = ?
                    """,
                    (eff_to, next_gen, commit_sha, now_ms, proj, eff_src, eff_br),
                )

            return {
                "id": upg_id,
                "project_id": proj,
                "source_id": eff_src,
                "branch_name": eff_br,
                "from_version": eff_from,
                "to_version": eff_to,
                "sync_generation": next_gen,
                "upgrade_mode": eff_mode,
                "nodes_delta": int(nodes_delta or 0),
                "edges_delta": int(edges_delta or 0),
                "docs_updated": int(docs_updated or 0),
                "affected_relations": int(affected_relations or 0),
                "drifted_relations": int(drifted_relations or 0),
                "commit_sha": commit_sha,
                "actor": eff_actor,
                "created_at": now_ms,
            }

    def list_source_upgrades(
        self,
        project_id: str,
        source_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """List recorded upgrade/sync events for a project (or specific source)."""
        with self._lock:
            self._get_master_context()
            if not self._master_table_exists("master_source_upgrades"):
                return []
            proj = parse_tenant_from_user_id(project_id)[0]
            eff_limit = max(1, min(int(limit or 50), 1000))
            if source_id is not None and str(source_id).strip():
                rows = self._master_fetchall(
                    "SELECT * FROM master_source_upgrades "
                    "WHERE project_id = ? AND source_id = ? "
                    "ORDER BY created_at DESC LIMIT ?",
                    (proj, str(source_id).strip(), eff_limit),
                )
            else:
                rows = self._master_fetchall(
                    "SELECT * FROM master_source_upgrades "
                    "WHERE project_id = ? ORDER BY created_at DESC LIMIT ?",
                    (proj, eff_limit),
                )
            return [dict(r) for r in rows]

    def bind_shared_doc(
        self,
        project_id: str,
        doc_key: str,
        target_source_id: str = "*",
        pinned_version: Optional[str] = None,
        binding_role: str = "reference",
        priority: float = 1.0,
        resolution_mode: Optional[str] = None,
        baseline_tag: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Bind a project-shared document to `'*'` or a specific sub-source (with optional pinned version)."""
        with self._lock:
            proj = parse_tenant_from_user_id(project_id)[0]
            dkey = (doc_key or "").strip()
            if not dkey:
                raise ValueError("doc_key is required")
            target_src = (target_source_id or "*").strip() or "*"
            role = (binding_role or "reference").strip() or "reference"
            prio = float(priority if priority is not None else 1.0)
            eff_res_mode = (resolution_mode or "").strip() or "latest_active"
            eff_baseline = (
                str(baseline_tag).strip() or None if baseline_tag is not None else None
            )
            _, _, is_pg, _ = self._get_master_context()
            self.ensure_master_catalog()
            now_ms = int(time.time() * 1000)
            bind_id = (
                f"bind_{hashlib.sha256(f'{proj}::{dkey}::{target_src}'.encode('utf-8')).hexdigest()[:16]}"
            )

            self._master_execute(
                """
                INSERT INTO master_shared_doc_bindings (
                    id, project_id, doc_key, target_source_id, pinned_version,
                    binding_role, priority, status, created_at, updated_at,
                    resolution_mode, baseline_tag
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (project_id, doc_key, target_source_id) DO UPDATE SET
                    pinned_version = excluded.pinned_version,
                    binding_role = excluded.binding_role,
                    priority = excluded.priority,
                    status = 'active',
                    updated_at = excluded.updated_at,
                    resolution_mode = excluded.resolution_mode,
                    baseline_tag = excluded.baseline_tag
                """.replace("excluded.", "EXCLUDED." if is_pg else "excluded."),
                (
                    bind_id,
                    proj,
                    dkey,
                    target_src,
                    pinned_version,
                    role,
                    prio,
                    "active",
                    now_ms,
                    now_ms,
                    eff_res_mode,
                    eff_baseline,
                ),
            )
            row = self._master_fetchone(
                "SELECT * FROM master_shared_doc_bindings "
                "WHERE project_id = ? AND doc_key = ? AND target_source_id = ?",
                (proj, dkey, target_src),
            )
            return dict(row) if row else {
                "id": bind_id,
                "project_id": proj,
                "doc_key": dkey,
                "target_source_id": target_src,
                "pinned_version": pinned_version,
                "binding_role": role,
                "priority": prio,
                "status": "active",
                "created_at": now_ms,
                "updated_at": now_ms,
                "resolution_mode": eff_res_mode,
                "baseline_tag": eff_baseline,
            }

    def list_shared_doc_bindings(
        self,
        project_id: str,
        target_source_id: Optional[str] = None,
        include_wildcard: bool = False,
    ) -> List[Dict[str, Any]]:
        """List shared document bindings for `project_id`, optionally filtered by `target_source_id`."""
        with self._lock:
            self._get_master_context()
            if not self._master_table_exists("master_shared_doc_bindings"):
                return []
            proj = parse_tenant_from_user_id(project_id)[0]
            if target_source_id is not None and str(target_source_id).strip():
                t_src = str(target_source_id).strip()
                if include_wildcard and t_src != "*":
                    rows = self._master_fetchall(
                        "SELECT * FROM master_shared_doc_bindings "
                        "WHERE project_id = ? AND (target_source_id = ? OR target_source_id = '*') "
                        "ORDER BY priority DESC, doc_key ASC",
                        (proj, t_src),
                    )
                else:
                    rows = self._master_fetchall(
                        "SELECT * FROM master_shared_doc_bindings "
                        "WHERE project_id = ? AND target_source_id = ? "
                        "ORDER BY priority DESC, doc_key ASC",
                        (proj, t_src),
                    )
            else:
                rows = self._master_fetchall(
                    "SELECT * FROM master_shared_doc_bindings "
                    "WHERE project_id = ? ORDER BY priority DESC, doc_key ASC, target_source_id ASC",
                    (proj,),
                )
            return [dict(r) for r in rows]

    def upsert_cross_source_relation(
        self,
        project_id: str,
        src_source_id: str,
        dst_source_id: str,
        relation_type: str,
        src_branch: str = "main",
        src_version: Optional[str] = None,
        src_node_id: str = "",
        src_file_path: Optional[str] = None,
        dst_branch: str = "main",
        dst_version: Optional[str] = None,
        dst_node_id: str = "",
        dst_doc_key: Optional[str] = None,
        origin: str = "manual",
        confidence: str = "high",
        confidence_score: float = 1.0,
        contract_key: str = "",
        contract_metadata: Optional[Any] = None,
        contract_metadata_json: Optional[str] = None,
        status: str = "active",
        is_bidirectional: bool = False,
        created_by: str = "system",
        relation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Insert or update a typed cross-source relation edge in Project DB `pb_root`."""
        with self._lock:
            proj = parse_tenant_from_user_id(project_id)[0]
            s_src = str(src_source_id or "").strip()
            d_src = str(dst_source_id or "").strip()
            rel_type = str(relation_type or "").strip()
            if not s_src or not d_src or not rel_type:
                raise ValueError(
                    "src_source_id, dst_source_id, and relation_type are required"
                )

            s_br = str(src_branch or "main").strip() or "main"
            d_br = str(dst_branch or "main").strip() or "main"
            s_node = str(src_node_id or "").strip()
            d_node = str(dst_node_id or "").strip()
            c_key = str(contract_key or "").strip()
            eff_origin = str(origin or "manual").strip() or "manual"
            eff_conf = str(confidence or "high").strip() or "high"
            eff_score = float(confidence_score if confidence_score is not None else 1.0)
            eff_status = str(status or "active").strip() or "active"
            eff_bidir = 1 if is_bidirectional else 0
            eff_actor = str(created_by or "system").strip() or "system"

            if contract_metadata_json is not None:
                meta_json = str(contract_metadata_json)
            elif contract_metadata is not None:
                meta_json = (
                    contract_metadata
                    if isinstance(contract_metadata, str)
                    else json.dumps(contract_metadata)
                )
            else:
                meta_json = "{}"

            existing = self._project_root_fetchone(
                proj,
                "SELECT * FROM cross_source_relations WHERE "
                "project_id = ? AND src_source_id = ? AND src_branch = ? "
                "AND dst_source_id = ? AND dst_branch = ? AND relation_type = ? "
                "AND contract_key = ? AND src_node_id = ? AND dst_node_id = ?",
                (proj, s_src, s_br, d_src, d_br, rel_type, c_key, s_node, d_node),
            )
            if existing is not None and eff_origin != "manual":
                existing_status = str(existing.get("status") or "")
                existing_origin = str(existing.get("origin") or "")
                if existing_status in ("pinned", "rejected"):
                    eff_status = existing_status
                if existing_origin == "manual":
                    eff_origin = existing_origin

            now_ms = int(time.time() * 1000)
            rel_id = (
                (relation_id or "").strip()
                or (str(existing["id"]) if existing and existing.get("id") else None)
                or f"rel_{uuid.uuid4().hex[:16]}"
            )

            self._project_root_execute(
                proj,
                """
                INSERT INTO cross_source_relations (
                    id, project_id, src_source_id, src_branch, src_version, src_node_id,
                    src_file_path, dst_source_id, dst_branch, dst_version, dst_node_id,
                    dst_doc_key, relation_type, origin, confidence, confidence_score,
                    contract_key, contract_metadata_json, status, is_bidirectional,
                    created_by, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (
                    project_id, src_source_id, src_branch, dst_source_id, dst_branch,
                    relation_type, contract_key, src_node_id, dst_node_id
                ) DO UPDATE SET
                    src_version = COALESCE(excluded.src_version, cross_source_relations.src_version),
                    src_file_path = COALESCE(excluded.src_file_path, cross_source_relations.src_file_path),
                    dst_version = COALESCE(excluded.dst_version, cross_source_relations.dst_version),
                    dst_doc_key = COALESCE(excluded.dst_doc_key, cross_source_relations.dst_doc_key),
                    origin = excluded.origin,
                    confidence = excluded.confidence,
                    confidence_score = excluded.confidence_score,
                    contract_metadata_json = excluded.contract_metadata_json,
                    status = excluded.status,
                    is_bidirectional = excluded.is_bidirectional,
                    updated_at = excluded.updated_at
                """,
                (
                    rel_id,
                    proj,
                    s_src,
                    s_br,
                    src_version,
                    s_node,
                    src_file_path,
                    d_src,
                    d_br,
                    dst_version,
                    d_node,
                    dst_doc_key,
                    rel_type,
                    eff_origin,
                    eff_conf,
                    eff_score,
                    c_key,
                    meta_json,
                    eff_status,
                    eff_bidir,
                    eff_actor,
                    now_ms,
                    now_ms,
                ),
            )
            row = self._project_root_fetchone(
                proj,
                "SELECT * FROM cross_source_relations WHERE "
                "project_id = ? AND src_source_id = ? AND src_branch = ? "
                "AND dst_source_id = ? AND dst_branch = ? AND relation_type = ? "
                "AND contract_key = ? AND src_node_id = ? AND dst_node_id = ?",
                (proj, s_src, s_br, d_src, d_br, rel_type, c_key, s_node, d_node),
            )
            return self._format_relation_row(row) if row else {
                "id": rel_id,
                "project_id": proj,
                "src_source_id": s_src,
                "src_branch": s_br,
                "src_version": src_version,
                "src_node_id": s_node,
                "src_file_path": src_file_path,
                "dst_source_id": d_src,
                "dst_branch": d_br,
                "dst_version": dst_version,
                "dst_node_id": d_node,
                "dst_doc_key": dst_doc_key,
                "relation_type": rel_type,
                "origin": eff_origin,
                "confidence": eff_conf,
                "confidence_score": eff_score,
                "contract_key": c_key,
                "contract_metadata_json": meta_json,
                "contract_metadata": self._safe_json_loads(meta_json, {}),
                "status": eff_status,
                "is_bidirectional": bool(eff_bidir),
                "created_by": eff_actor,
                "created_at": now_ms,
                "updated_at": now_ms,
            }

    def list_cross_source_relations(
        self,
        project_id: str,
        source_id: Optional[str] = None,
        branch: Optional[str] = None,
        relation_type: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """List cross-source relation edges stored in Project DB `pb_root`."""
        with self._lock:
            self._get_master_context()
            proj = parse_tenant_from_user_id(project_id)[0]
            if is_multi_db_enabled() and not self._project_exists_in_catalog(proj):
                return []

            clauses = ["project_id = ?"]
            params: List[Any] = [proj]

            clean_src = (
                str(source_id).strip()
                if source_id is not None and str(source_id).strip() not in ("", "*")
                else None
            )
            clean_br = (
                str(branch).strip()
                if branch is not None and str(branch).strip()
                else None
            )

            if clean_src and clean_br:
                clauses.append(
                    "((src_source_id = ? AND src_branch = ?) OR (dst_source_id = ? AND dst_branch = ?))"
                )
                params.extend([clean_src, clean_br, clean_src, clean_br])
            elif clean_src:
                clauses.append("(src_source_id = ? OR dst_source_id = ?)")
                params.extend([clean_src, clean_src])
            elif clean_br:
                clauses.append("(src_branch = ? OR dst_branch = ?)")
                params.extend([clean_br, clean_br])

            if relation_type is not None and str(relation_type).strip():
                clauses.append("relation_type = ?")
                params.append(str(relation_type).strip())
            if status is not None and str(status).strip():
                clauses.append("status = ?")
                params.append(str(status).strip())

            try:
                rows = self._project_root_fetchall(
                    proj,
                    f"SELECT * FROM cross_source_relations WHERE {' AND '.join(clauses)} "
                    "ORDER BY updated_at DESC, created_at DESC",
                    tuple(params),
                )
                return [self._format_relation_row(r) for r in rows]
            except Exception as exc:
                logger.debug("list_cross_source_relations warning for %s: %s", proj, exc)
                return []

    def _resolve_project_for_relation(
        self, relation_id: str, project_id: Optional[str]
    ) -> Optional[str]:
        if project_id is not None and str(project_id).strip():
            return parse_tenant_from_user_id(project_id)[0]
        active = get_current_tenant()
        candidate_projs: List[str] = []
        if active is not None and active[0]:
            candidate_projs.append(active[0])
        if self._master_table_exists("master_projects"):
            for r in self._master_fetchall("SELECT project_id FROM master_projects"):
                pid = str(r.get("project_id") or "")
                if pid and pid not in candidate_projs:
                    candidate_projs.append(pid)
        for pid in candidate_projs:
            try:
                hit = self._project_root_fetchone(
                    pid,
                    "SELECT id FROM cross_source_relations WHERE id = ?",
                    (relation_id,),
                )
                if hit is not None:
                    return pid
            except Exception:
                continue
        if not is_multi_db_enabled():
            return "default"
        return None

    def update_cross_source_relation(
        self,
        relation_id: str,
        project_id: Optional[str] = None,
        **fields: Any,
    ) -> Optional[Dict[str, Any]]:
        """Update fields on an existing cross-source relation edge."""
        with self._lock:
            rid = (relation_id or "").strip()
            if not rid:
                return None
            self._get_master_context()
            proj = self._resolve_project_for_relation(rid, project_id)
            if not proj:
                return None
            if is_multi_db_enabled() and not self._project_exists_in_catalog(proj):
                return None

            existing = self._project_root_fetchone(
                proj,
                "SELECT * FROM cross_source_relations WHERE id = ? AND project_id = ?",
                (rid, proj),
            )
            if existing is None:
                return None

            set_clauses: List[str] = []
            params: List[Any] = []
            direct_cols = {
                "src_branch",
                "src_version",
                "src_node_id",
                "src_file_path",
                "dst_branch",
                "dst_version",
                "dst_node_id",
                "dst_doc_key",
                "relation_type",
                "origin",
                "confidence",
                "confidence_score",
                "contract_key",
                "contract_metadata_json",
                "status",
            }
            for key, val in fields.items():
                if key == "contract_metadata":
                    set_clauses.append("contract_metadata_json = ?")
                    params.append(
                        val if isinstance(val, str) else json.dumps(val or {})
                    )
                elif key == "is_bidirectional":
                    set_clauses.append("is_bidirectional = ?")
                    params.append(1 if val else 0)
                elif key in direct_cols:
                    set_clauses.append(f"{key} = ?")
                    params.append(val)

            if not set_clauses:
                return self._format_relation_row(existing)

            now_ms = int(time.time() * 1000)
            set_clauses.append("updated_at = ?")
            params.append(now_ms)
            params.extend([rid, proj])

            self._project_root_execute(
                proj,
                f"UPDATE cross_source_relations SET {', '.join(set_clauses)} "
                "WHERE id = ? AND project_id = ?",
                tuple(params),
            )
            updated = self._project_root_fetchone(
                proj,
                "SELECT * FROM cross_source_relations WHERE id = ? AND project_id = ?",
                (rid, proj),
            )
            return self._format_relation_row(updated) if updated else None

    def delete_cross_source_relation(
        self, relation_id: str, project_id: Optional[str] = None
    ) -> bool:
        """Delete a cross-source relation edge by ID."""
        with self._lock:
            rid = (relation_id or "").strip()
            if not rid:
                return False
            self._get_master_context()
            proj = self._resolve_project_for_relation(rid, project_id)
            if not proj:
                return False
            if is_multi_db_enabled() and not self._project_exists_in_catalog(proj):
                return False
            rc = self._project_root_execute(
                proj,
                "DELETE FROM cross_source_relations WHERE id = ? AND project_id = ?",
                (rid, proj),
            )
            return rc > 0

    def _query_branch_counts(
        self,
        proj: str,
        branch_name: str,
        db_name: str,
        schema_name: str,
        is_pg: bool,
        master_url: str,
        root_branch: str = "main",
        source_id: Optional[str] = None,
    ) -> Dict[str, int]:
        mem_cnt = 0
        doc_cnt = 0
        node_cnt = 0

        eff_source = _normalize_subsource_id(source_id)
        try:
            conn, _, _, _ = self.get_tenant_connection(
                proj, branch_name, source_id=eff_source if eff_source else "__default__"
            )
            is_root_schema = (
                schema_name == "pb_root"
                if eff_source is None
                else schema_name
                == sanitize_source_schema_name(eff_source, root_branch, root_branch)
            )
            if is_pg:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) FROM memories")
                    r = cur.fetchone()
                    mem_cnt = int(r[0]) if r else 0
                    cur.execute("SELECT COUNT(*) FROM document_versions")
                    r = cur.fetchone()
                    doc_cnt = int(r[0]) if r else 0
                    try:
                        if is_root_schema:
                            cur.execute(
                                psql.SQL(
                                    "SELECT COUNT(*) FROM {}.nodes WHERE project_id = %s"
                                ).format(psql.Identifier(schema_name)),
                                (proj,),
                            )
                        else:
                            cur.execute(
                                psql.SQL(
                                    "SELECT COUNT(*) FROM {}.v_resolved_nodes WHERE project_id = %s"
                                ).format(psql.Identifier(schema_name)),
                                (proj,),
                            )
                        r = cur.fetchone()
                        node_cnt = int(r[0]) if r else 0
                    except Exception:
                        try:
                            cur.execute(
                                "SELECT COUNT(*) FROM project_nodes WHERE project_id = %s",
                                (proj,),
                            )
                            r = cur.fetchone()
                            node_cnt = int(r[0]) if r else 0
                        except Exception:
                            node_cnt = 0
            else:
                r = conn.execute("SELECT COUNT(*) AS c FROM memories").fetchone()
                mem_cnt = int(r["c"]) if r else 0
                r = conn.execute("SELECT COUNT(*) AS c FROM document_versions").fetchone()
                doc_cnt = int(r["c"]) if r else 0

                projects_root = self._resolve_sqlite_projects_root(master_url)
                if projects_root is not None:
                    if eff_source is not None:
                        graph_file = (
                            projects_root
                            / db_name
                            / "sources"
                            / _source_dir_slug(eff_source)
                            / "graph.sqlite"
                        )
                    else:
                        graph_file = projects_root / db_name / "graph.sqlite"
                    if graph_file.exists():
                        gconn = sqlite3.connect(str(graph_file))
                        gconn.row_factory = sqlite3.Row
                        try:
                            has_root_nodes = bool(
                                gconn.execute(
                                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='root_nodes'"
                                ).fetchone()
                            )
                            if has_root_nodes:
                                if is_root_schema:
                                    gr = gconn.execute(
                                        "SELECT COUNT(*) FROM root_nodes WHERE project_id = ?",
                                        (proj,),
                                    ).fetchone()
                                    node_cnt = int(gr[0]) if gr else 0
                                else:
                                    from ..graphify_engine.store import SqliteOverlayGraphStore

                                    gstore = SqliteOverlayGraphStore(
                                        conn=gconn,
                                        root_branch=root_branch or "main",
                                        project_scoped_schemas=True,
                                    )
                                    stats = gstore.get_stats(proj, branch_name)
                                    node_cnt = int(stats.get("node_count", 0) or 0)
                        except Exception:
                            node_cnt = 0
                        finally:
                            gconn.close()
                if node_cnt == 0:
                    try:
                        pr = conn.execute(
                            "SELECT COUNT(*) AS c FROM project_nodes WHERE project_id = ?",
                            (proj,),
                        ).fetchone()
                        node_cnt = int(pr["c"]) if pr else 0
                    except Exception:
                        pass
        except Exception as exc:
            logger.debug(
                "Topology count query warning for %s:%s (%s)", proj, branch_name, exc
            )

        return {
            "memories": mem_cnt,
            "documents": doc_cnt,
            "graph_nodes": node_cnt,
        }

    def _query_project_hub_counts(
        self, proj: str, proj_root: str
    ) -> Tuple[int, int]:
        """Return `(shared_doc_count, relation_count)` from Project DB `pb_root`."""
        shared_doc_cnt = 0
        relation_cnt = 0
        try:
            row_doc = self._project_root_fetchone(
                proj,
                "SELECT COUNT(*) AS c FROM document_versions "
                "WHERE project_id = ? AND status = 'active' "
                "AND (scope = 'project_shared' OR source_id = '__shared__')",
                (proj,),
            )
            if row_doc:
                shared_doc_cnt = int(
                    row_doc.get("c")
                    if row_doc.get("c") is not None
                    else next(iter(row_doc.values()), 0)
                )
        except Exception:
            shared_doc_cnt = 0

        try:
            row_rel = self._project_root_fetchone(
                proj,
                "SELECT COUNT(*) AS c FROM cross_source_relations WHERE project_id = ?",
                (proj,),
            )
            if row_rel:
                relation_cnt = int(
                    row_rel.get("c")
                    if row_rel.get("c") is not None
                    else next(iter(row_rel.values()), 0)
                )
        except Exception:
            relation_cnt = 0

        return shared_doc_cnt, relation_cnt

    def analyze_cross_source_impact(
        self,
        project_id: str,
        target: str,
        source_id: Optional[str] = None,
        branch: str = "main",
        relation_depth: int = 2,
    ) -> Dict[str, Any]:
        """Compute cross-source blast radius for `target` across `cross_source_relations` and shared doc bindings."""
        base_proj, parsed_src, parsed_br = parse_tenant_spec(
            project_id, default_branch=branch or "main", default_source=source_id
        )
        eff_source = (
            str(source_id).strip()
            if isinstance(source_id, str) and source_id.strip()
            else (parsed_src if parsed_src != "__default__" else None)
        )
        if eff_source == "__default__":
            eff_source = None
        eff_branch = branch if branch != "main" else parsed_br
        max_depth = max(0, int(relation_depth))

        all_rels = self.list_cross_source_relations(base_proj, branch=eff_branch)
        all_bindings = self.list_shared_doc_bindings(base_proj)
        active_rels = [r for r in all_rels if r.get("status") != "rejected"]
        t_low = (target or "").strip().lower()

        def _rel_matches_target(rel: Dict[str, Any]) -> bool:
            if not t_low:
                return True
            haystack = " ".join(
                str(rel.get(k) or "")
                for k in (
                    "contract_key",
                    "src_node_id",
                    "dst_node_id",
                    "src_file_path",
                    "dst_doc_key",
                    "relation_type",
                    "contract_metadata_json",
                )
            ).lower()
            return t_low in haystack

        direct_relations: List[Dict[str, Any]] = []
        seed_sources: Set[str] = set()
        if eff_source:
            seed_sources.add(eff_source)

        for rel in active_rels:
            src_s = str(rel.get("src_source_id") or "")
            dst_s = str(rel.get("dst_source_id") or "")
            if _rel_matches_target(rel):
                if eff_source is None or eff_source in (src_s, dst_s):
                    direct_relations.append(rel)
                    if src_s:
                        seed_sources.add(src_s)
                    if dst_s:
                        seed_sources.add(dst_s)

        visited_sources: Set[str] = set(seed_sources)
        propagated_relations: List[Dict[str, Any]] = []
        seen_rel_ids: Set[str] = set()
        queue = deque([(s, 0) for s in sorted(seed_sources)])

        while queue:
            curr_src, depth = queue.popleft()
            if depth >= max_depth:
                continue
            for rel in active_rels:
                src_s = str(rel.get("src_source_id") or "")
                dst_s = str(rel.get("dst_source_id") or "")
                if curr_src not in (src_s, dst_s):
                    continue
                if (
                    depth == 0
                    and direct_relations
                    and rel not in direct_relations
                    and eff_source is None
                ):
                    continue
                rid = (
                    rel.get("id")
                    or f"{src_s}->{dst_s}:{rel.get('relation_type')}:{rel.get('contract_key')}"
                )
                if rid not in seen_rel_ids:
                    seen_rel_ids.add(rid)
                    propagated_relations.append({**rel, "hop": depth + 1})
                other_s = dst_s if curr_src == src_s else src_s
                if other_s and other_s not in visited_sources:
                    visited_sources.add(other_s)
                    queue.append((other_s, depth + 1))

        drifted_relations = [
            r
            for r in (propagated_relations or direct_relations)
            if r.get("status") == "drifted"
        ]
        matching_bindings = [
            b
            for b in all_bindings
            if (
                b.get("target_source_id") in (visited_sources | {"*"})
                or (t_low and t_low in str(b.get("doc_key") or "").lower())
            )
        ]

        return {
            "status": "ok",
            "project_id": base_proj,
            "target": target,
            "source_id": eff_source,
            "branch": eff_branch,
            "relation_depth": max_depth,
            "affected_sources": sorted(visited_sources),
            "direct_relations": direct_relations,
            "propagated_relations": propagated_relations,
            "drifted_relations": drifted_relations,
            "shared_doc_bindings": matching_bindings,
        }

    def get_master_topology(self) -> Dict[str, Any]:
        """Return Master DB -> Project DBs -> Branch & Source Schemas topology with live row counts."""
        with self._lock:
            _, _, is_pg, master_url = self._get_master_context()
            self.ensure_master_catalog()

            projects = self._master_fetchall(
                "SELECT * FROM master_projects ORDER BY created_at ASC, project_id ASC"
            )
            branches = self._master_fetchall(
                "SELECT * FROM master_branches ORDER BY project_id ASC, is_root DESC, created_at ASC"
            )
            sources = (
                self._master_fetchall(
                    "SELECT * FROM master_project_sources ORDER BY project_id ASC, created_at ASC, source_id ASC"
                )
                if self._master_table_exists("master_project_sources")
                else []
            )
            source_branches = (
                self._master_fetchall(
                    "SELECT * FROM master_source_branches ORDER BY project_id ASC, source_id ASC, is_root DESC, created_at ASC"
                )
                if self._master_table_exists("master_source_branches")
                else []
            )

            branches_by_proj: Dict[str, List[Dict[str, Any]]] = {}
            for b in branches:
                branches_by_proj.setdefault(str(b["project_id"]), []).append(b)

            sources_by_proj: Dict[str, List[Dict[str, Any]]] = {}
            for s in sources:
                sources_by_proj.setdefault(str(s["project_id"]), []).append(s)

            src_branches_by_key: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
            for sb in source_branches:
                src_branches_by_key.setdefault(
                    (str(sb["project_id"]), str(sb["source_id"])), []
                ).append(sb)

            project_nodes: List[Dict[str, Any]] = []
            for p in projects:
                pid = str(p["project_id"])
                db_name = str(p["db_name"])
                proj_root = str(p.get("root_branch") or "main")
                proj_branches: List[Dict[str, Any]] = []
                for b in branches_by_proj.get(pid, []):
                    br_name = str(b["branch_name"])
                    schema_name = str(b["schema_name"])
                    counts = self._query_branch_counts(
                        pid,
                        br_name,
                        db_name,
                        schema_name,
                        is_pg,
                        master_url,
                        root_branch=proj_root,
                    )
                    proj_branches.append(
                        {
                            "branch_name": br_name,
                            "schema_name": schema_name,
                            "base_branch": b.get("base_branch"),
                            "is_root": bool(b.get("is_root")),
                            "has_graph_schema": bool(b.get("has_graph_schema", 1)),
                            "has_doc_schema": bool(b.get("has_doc_schema", 1)),
                            "author": b.get("author") or "system",
                            "updated_at": b.get("updated_at"),
                            "counts": counts,
                        }
                    )

                proj_sources: List[Dict[str, Any]] = []
                for s in sources_by_proj.get(pid, []):
                    sid = str(s["source_id"])
                    src_root = str(s.get("root_branch") or proj_root)
                    formatted_src = self._format_source_row(s)
                    s_branches_out: List[Dict[str, Any]] = []
                    for sb in src_branches_by_key.get((pid, sid), []):
                        sb_name = str(sb["branch_name"])
                        sb_schema = str(sb["schema_name"])
                        sb_counts = self._query_branch_counts(
                            pid,
                            sb_name,
                            db_name,
                            sb_schema,
                            is_pg,
                            master_url,
                            root_branch=src_root,
                            source_id=sid,
                        )
                        s_branches_out.append(
                            {
                                "branch_name": sb_name,
                                "schema_name": sb_schema,
                                "base_branch": sb.get("base_branch"),
                                "is_root": bool(sb.get("is_root")),
                                "has_graph_schema": bool(sb.get("has_graph_schema", 1)),
                                "has_doc_schema": bool(sb.get("has_doc_schema", 1)),
                                "source_version": sb.get("source_version"),
                                "sync_generation": int(sb.get("sync_generation") or 0),
                                "author": sb.get("author") or "system",
                                "updated_at": sb.get("updated_at"),
                                "counts": sb_counts,
                            }
                        )
                    formatted_src["branches"] = s_branches_out
                    proj_sources.append(formatted_src)

                shared_doc_cnt, relation_cnt = self._query_project_hub_counts(
                    pid, proj_root
                )
                ws_binding = self._format_workspace_binding_row(p)

                project_nodes.append(
                    {
                        "project_id": pid,
                        "name": p.get("name") or pid,
                        "description": p.get("description"),
                        "db_name": db_name,
                        "root_branch": proj_root,
                        "root_schema": p.get("root_schema") or "pb_root",
                        "backend_type": p.get("backend_type"),
                        "db_descriptor": p.get("db_descriptor"),
                        "status": p.get("status") or "active",
                        "parent_program": ws_binding["parent_program"],
                        "workspace_root_id": ws_binding["workspace_root_id"],
                        "workspace_rel_path": ws_binding["workspace_rel_path"],
                        "source_rel_path": ws_binding["source_rel_path"],
                        "docs_rel_path": ws_binding["docs_rel_path"],
                        "strict_fixed_doc_folders": ws_binding["strict_fixed_doc_folders"],
                        "sync_uploads_to_disk": ws_binding["sync_uploads_to_disk"],
                        "folder_mapping_json": ws_binding["folder_mapping_json"],
                        "folder_mapping": ws_binding["folder_mapping"],
                        "workspace_bound": ws_binding["workspace_bound"],
                        "created_at": p.get("created_at"),
                        "updated_at": p.get("updated_at"),
                        "branches": proj_branches,
                        "sources": proj_sources,
                        "shared_doc_count": shared_doc_cnt,
                        "relation_count": relation_cnt,
                    }
                )

            return {
                "master": {
                    "backend": "postgresql" if is_pg else "sqlite",
                    "url": _mask_url(master_url),
                    "multi_db_enabled": is_multi_db_enabled(),
                    "projects_count": len(project_nodes),
                    "branches_count": len(branches),
                    "sources_count": len(sources),
                },
                "projects": project_nodes,
            }


tenant_manager = ProjectDatabaseManager()


def get_project_root_branch(project_id: str) -> str:
    """Module-level wrapper delegating to `tenant_manager.get_project_root_branch`."""
    return tenant_manager.get_project_root_branch(project_id)


def _ensure_doc_v2_columns_on_conn(conn: Any, is_pg: bool) -> None:
    """Module-level wrapper for idempotent DMS v2 column & UNIQUE constraint upgrades."""
    tenant_manager._ensure_doc_v2_columns_on_conn(conn, is_pg)


def _ensure_v2_project_root_tables_on_conn(conn: Any, is_pg: bool) -> None:
    """Module-level wrapper for idempotent v3.1 project-root table upgrades."""
    tenant_manager._ensure_v2_project_root_tables_on_conn(conn, is_pg)


def _ensure_workspace_and_build_columns_on_conn(conn: Any, is_pg: bool) -> None:
    """Module-level wrapper for idempotent workspace isolation & build-binding column upgrades."""
    tenant_manager._ensure_workspace_and_build_columns_on_conn(conn, is_pg)


def _ensure_template_hub_columns_on_conn(conn: Any, is_pg: bool) -> None:
    """Module-level wrapper for idempotent Template Hub column & index upgrades."""
    tenant_manager._ensure_template_hub_columns_on_conn(conn, is_pg)


def analyze_cross_source_impact(
    project_id: str,
    target: str,
    source_id: Optional[str] = None,
    branch: str = "main",
    relation_depth: int = 2,
) -> Dict[str, Any]:
    """Module-level wrapper delegating to `tenant_manager.analyze_cross_source_impact`."""
    return tenant_manager.analyze_cross_source_impact(
        project_id=project_id,
        target=target,
        source_id=source_id,
        branch=branch,
        relation_depth=relation_depth,
    )
