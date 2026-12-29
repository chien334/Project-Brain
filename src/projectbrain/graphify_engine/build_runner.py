# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Async Graph Build Job Runner with SSE Streaming, Replay & Duplicate Lock.

Implements the Phase 1 live graph build orchestration engine (GES Live Graph &
Workflows — P1-07):
- Dual-dialect SQLite/PostgreSQL job persistence in ``graph_build_jobs`` (Migration 018)
  using ``?`` placeholders and ``gateway.db_tx.atomic_txn()``.
- Duplicate active build lock on ``(project_id, source_id, branch)`` via per-key
  ``asyncio.Lock`` + PostgreSQL ``pg_advisory_xact_lock`` / SQLite ``BEGIN IMMEDIATE``,
  raising ``BuildLockConflictError(active_job_id=...)`` (HTTP 409).
- Global concurrency cap via ``asyncio.Semaphore(PB_MAX_CONCURRENT_GRAPH_BUILDS)`` (1..8).
- Single & multi-repo batch queueing (1..20 items sharing ``batch_group_id``).
- 5-phase background pipeline running CPU/IO-heavy extraction in ``asyncio.to_thread``:
  ``scanning`` -> ``extracting_ast`` -> ``splitting_docs`` -> ``persisting`` ->
  ``auto_linking`` -> terminal (``done`` | ``failed`` | ``cancelled``).
- Bounded SSE replay ring buffer (500 events), monotonic integer ``seq`` IDs,
  ``Last-Event-ID`` replay, 15s ``: keepalive`` heartbeats, and DB terminal synthesis.
- Full DLP masking (``gateway.dlp.mask_text``) and host absolute path redaction on
  all log messages, ``current_file``, preview nodes, and ``error_detail`` (INV-WF-10).
- Cooperative cancellation (no partial ``GraphDelta`` persisted) and startup crash
  recovery via ``recover_stale_build_jobs()``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import time
import uuid
import weakref
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Sequence, Set, Tuple

from ..core.config import pb_getenv
from ..core.db import db
from ..core.tenant_manager import tenant_manager
from ..gateway.db_tx import atomic_txn, execute_rowcount, fetchall, fetchone
from ..gateway.dlp import mask_text
from ..memory.hsg import invalidate_query_cache, invalidate_source_query_cache
from .cross_source_linker import CrossSourceLinker
from .doc_versioning import TEXT_DOC_EXTENSIONS, derive_doc_key, ingest_document_versioned
from .extractor import GraphifyExtractor
from .legacy_encoding import decode_legacy_bytes
from .models import GraphDelta, GraphEdge, GraphHyperedge, GraphNode
from .store import get_graph_store
from .workspace_guard import (
    ProjectWorkspaceNotBoundError,
    WorkspacePathError,
    WorkspaceRootUnconfiguredError,
    collect_project_safe_files,
    collect_safe_files,
    get_allowed_workspace_roots,
    get_project_workspace_binding,
    resolve_project_safe_dir,
    resolve_safe_dir,
)

_ORIG_COLLECT_SAFE_FILES = collect_safe_files

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_RING_BUFFER_MAX = 500
_LOGS_TAIL_MAX = 200
_SSE_KEEPALIVE_SEC = 15.0
_PREVIEW_INTERVAL_SEC = 1.5
_MAX_BATCH_ITEMS = 20
_MAX_DOC_BYTES = 2 * 1024 * 1024  # 2 MiB guard (spec §3.1.4)
_SUBSCRIBER_QUEUE_MAX = 256

_VALID_MODES: frozenset[str] = frozenset({"full", "delta", "git_dirty"})
_ACTIVE_STATUSES: Tuple[str, ...] = ("queued", "running", "cancelling")
_TERMINAL_STATUSES: frozenset[str] = frozenset({"done", "failed", "cancelled"})

_PHASE_LABELS: Dict[str, str] = {
    "queued": "Queued for build",
    "scanning": "Scanning repository files...",
    "extracting_ast": "Extracting AST symbols and relations...",
    "splitting_docs": "Splitting documents into Document Hub...",
    "persisting": "Persisting graph snapshot...",
    "auto_linking": "Auto-linking cross-source contracts...",
    "done": "Build complete",
    "failed": "Build failed",
    "cancelled": "Build cancelled",
}

_TIER0_KINDS: frozenset[str] = frozenset(
    {
        "module",
        "file",
        "class",
        "controller",
        "service",
        "server",
        "client",
        "interface",
        "router",
        "component",
        "struct",
        "schema",
        "model",
        "package",
    }
)
_TIER1_KINDS: frozenset[str] = frozenset(
    {
        "function",
        "method",
        "endpoint",
        "route",
        "api",
        "handler",
        "async_function",
    }
)

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_JOB_COLUMNS_SELECT = (
    "job_id, project_id, source_id, branch, root_id, rel_path, mode, "
    "auto_split_docs, auto_link_sources, cluster_communities, batch_group_id, "
    "status, phase, progress_pct, total_files, processed_files, current_file, "
    "nodes_count, edges_count, docs_split_count, docs_ingested_count, "
    "cross_links_count, skipped_symlinks, skipped_sensitive, error_code, "
    "error_detail, logs_tail_json, preview_snapshot_json, requested_by, "
    "requested_role, requested_persona, cancel_requested_at, cancel_requested_by, "
    "started_at, finished_at, created_at, updated_at"
)

_JOB_SUMMARY_COLUMNS_SELECT = (
    "job_id, project_id, source_id, branch, root_id, rel_path, mode, "
    "auto_split_docs, auto_link_sources, cluster_communities, batch_group_id, "
    "status, phase, progress_pct, total_files, processed_files, current_file, "
    "nodes_count, edges_count, docs_split_count, docs_ingested_count, "
    "cross_links_count, skipped_symlinks, skipped_sensitive, error_code, "
    "error_detail, requested_by, requested_role, requested_persona, "
    "cancel_requested_at, cancel_requested_by, started_at, finished_at, "
    "created_at, updated_at"
)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class BuildLockConflictError(RuntimeError):
    """Raised when an active build already holds the lock for (project, source, branch)."""

    active_job_id: str
    status_code: int = 409

    def __init__(self, message: str = "", active_job_id: str = "") -> None:
        self.active_job_id = str(active_job_id or "")
        super().__init__(
            message or f"An active graph build job is already running: {self.active_job_id}"
        )


class BuildJobNotFoundError(LookupError):
    """Raised when a requested graph build job does not exist (HTTP 404)."""


class BuildJobForbiddenError(PermissionError):
    """Raised when a graph build job does not belong to the caller's project (HTTP 403)."""


class BuildJobAlreadyTerminalError(RuntimeError):
    """Raised when attempting to cancel a job that already finished (HTTP 409)."""

    status_code: int = 409


class _BuildCancelledError(Exception):
    """Internal control-flow signal raised upon cooperative cancellation."""


# ---------------------------------------------------------------------------
# Dynamic Config Helpers
# ---------------------------------------------------------------------------


def _parse_int_env(name: str, default: int, *, low: int, high: int) -> int:
    raw = pb_getenv(name)
    if raw is None or str(raw).strip() == "":
        val = default
    else:
        try:
            val = int(str(raw).strip())
        except (TypeError, ValueError):
            val = default
    return max(low, min(high, val))


def _get_max_concurrent_builds() -> int:
    return _parse_int_env("PB_MAX_CONCURRENT_GRAPH_BUILDS", 2, low=1, high=8)


def _get_preview_max_nodes() -> int:
    return _parse_int_env("PB_GRAPH_PREVIEW_MAX_NODES", 300, low=50, high=350)


def _get_preview_max_edges() -> int:
    return _parse_int_env("PB_GRAPH_PREVIEW_MAX_EDGES", 500, low=50, high=500)


def _get_parse_batch_size() -> int:
    return _parse_int_env("PB_GRAPH_BUILD_BATCH_SIZE", 40, low=5, high=200)


# ---------------------------------------------------------------------------
# DLP Masking & Path Sanitization Helpers (INV-WF-04 / INV-WF-10)
# ---------------------------------------------------------------------------


def _mask_str(
    value: Any,
    *,
    redact_paths: Sequence[str] = (),
    max_len: int = 2000,
) -> str:
    """Redact host paths and mask secrets/tokens via ``gateway.dlp.mask_text``."""
    raw = "" if value is None else str(value)
    if not raw:
        return ""
    raw = _CONTROL_CHAR_RE.sub("", raw)

    # Replace longest host paths first so nested sub-paths redact cleanly.
    candidates: List[str] = []
    for p in redact_paths:
        if not p:
            continue
        p_str = str(p).rstrip("/\\")
        if len(p_str) >= 2:
            candidates.append(p_str)
            posix_p = p_str.replace("\\", "/")
            if posix_p != p_str:
                candidates.append(posix_p)
    for cand in sorted(set(candidates), key=len, reverse=True):
        if cand in raw:
            raw = raw.replace(cand, "<workspace>")

    try:
        masked, _ = mask_text(raw)
    except Exception:
        masked = raw

    if max_len > 0 and len(masked) > max_len:
        return masked[: max(0, max_len - 3)] + "..."
    return masked


def _sanitize_rel_file(
    path_value: Any,
    *,
    base_dir: Optional[Path] = None,
    redact_paths: Sequence[str] = (),
) -> str:
    """Return a relative POSIX path with host topology and secrets stripped."""
    if path_value is None:
        return ""
    rel_str = ""
    if isinstance(path_value, Path) or (
        base_dir is not None and isinstance(path_value, str) and path_value.strip()
    ):
        cand = path_value if isinstance(path_value, Path) else Path(path_value)
        if base_dir is not None:
            try:
                rel_str = cand.resolve(strict=False).relative_to(base_dir.resolve(strict=False)).as_posix()
            except Exception:
                rel_str = ""
        if not rel_str:
            raw = str(path_value).replace("\\", "/")
            if raw.startswith("/") or _WIN_DRIVE_RE.match(raw):
                rel_str = Path(raw).name
            else:
                rel_str = raw
    else:
        raw = str(path_value).replace("\\", "/")
        if raw.startswith("/") or _WIN_DRIVE_RE.match(raw):
            rel_str = Path(raw).name
        else:
            rel_str = raw

    # Collapse any accidental leading './' or stray slashes.
    parts = [seg for seg in rel_str.replace("\\", "/").split("/") if seg not in ("", ".")]
    parts = [seg for seg in parts if seg != ".."]
    cleaned = "/".join(parts)
    return _mask_str(cleaned, redact_paths=redact_paths, max_len=512)


def _new_job_id() -> str:
    return f"gbj_{uuid.uuid4().hex[:16]}"


def _new_batch_group_id() -> str:
    return f"gbg_{uuid.uuid4().hex[:16]}"


def _normalize_source_id(source_id: Optional[str]) -> str:
    cleaned = str(source_id or "").strip()
    return cleaned or "__default__"


def _collect_redact_paths(*paths: Any) -> List[str]:
    """Collect host absolute paths (including configured workspace roots) for log/error redaction."""
    out: List[str] = []
    seen: Set[str] = set()
    for item in paths:
        if item is None:
            continue
        s = str(item).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    try:
        for root in get_allowed_workspace_roots():
            s = str(root.path).strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    except Exception:
        pass
    return out


def _resolve_canonical_root_id(project_id: str, resolved_root_id: str) -> str:
    """Resolve the underlying configured root_id (`primary`, `extra_1`, ...) for DB persistence."""
    rid = str(resolved_root_id or "").strip()
    if rid and rid != "project":
        return rid
    binding = get_project_workspace_binding(project_id)
    if binding:
        bound_rid = str(binding.get("workspace_root_id") or "").strip()
        if bound_rid:
            return bound_rid
    return "primary"


def redact_job_rel_path_for_caller(
    job: Dict[str, Any],
    project_id: Optional[str] = None,
    *,
    is_admin: bool = False,
    scope_kind: str = "source",
) -> Dict[str, Any]:
    """Strip bound project/scope prefixes from a job dict for non-admin callers (`INV-JAIL-05`).

    Admin callers receive canonical root-relative `(root_id, rel_path)` unchanged.
    Non-admin callers receive `root_id="project"` and `rel_path` strictly relative
    to their jailed project scope (never exposing parent program or sibling prefixes).
    """
    if not isinstance(job, dict):
        return job
    out = dict(job)
    if is_admin:
        return out

    proj = str(project_id or out.get("project_id") or "").strip()
    out["root_id"] = "project"
    raw_rel = str(out.get("rel_path") or "").strip().replace("\\", "/").strip("/")
    if not raw_rel:
        out["rel_path"] = ""
        return out

    binding = get_project_workspace_binding(proj) if proj else None
    prefixes: List[str] = []
    if binding:
        ordered_keys = (
            ("source_rel_path", "workspace_rel_path")
            if scope_kind == "source"
            else (
                ("docs_rel_path", "workspace_rel_path")
                if scope_kind == "docs"
                else ("workspace_rel_path",)
            )
        )
        for key in ordered_keys:
            val = str(binding.get(key) or "").strip().replace("\\", "/").strip("/")
            if val and val not in prefixes:
                prefixes.append(val)

    for pref in prefixes:
        if raw_rel == pref:
            out["rel_path"] = ""
            return out
        if raw_rel.startswith(pref + "/"):
            out["rel_path"] = raw_rel[len(pref) + 1 :]
            return out

    # Fallback when binding changed or is absent: never expose parent/sibling path segments.
    if "/" in raw_rel:
        out["rel_path"] = raw_rel.rsplit("/", 1)[-1]
    else:
        out["rel_path"] = raw_rel
    return out


def _persist_source_build_binding(
    *,
    project_id: str,
    source_id: str,
    branch: str,
    workspace_root_id: str,
    workspace_rel_path: str,
    default_mode: str,
    auto_split_docs: bool,
    auto_link_sources: bool,
    last_job_id: str,
    last_built_at: Optional[int] = None,
    mark_synced: bool = False,
) -> Optional[Dict[str, Any]]:
    """Persist saved CodeGraph build binding metadata in ``master_project_sources`` (`INV-BLD-01`)."""
    eff_source = _normalize_source_id(source_id)
    if eff_source in ("__default__", "__shared__"):
        return None

    eff_root_id = str(workspace_root_id or "primary").strip() or "primary"
    eff_rel = str(workspace_rel_path or "").strip()
    eff_subpath = eff_rel or "."
    eff_mode = str(default_mode or "delta").strip().lower()
    if eff_mode not in _VALID_MODES:
        eff_mode = "delta"

    existing = tenant_manager.get_project_source(project_id, eff_source)
    if existing is None:
        tenant_manager.register_project_source(
            project_id,
            eff_source,
            display_name=eff_source,
            workspace_subpath=eff_subpath,
            root_branch=branch,
            workspace_root_id=eff_root_id,
            workspace_rel_path=eff_rel,
            default_mode=eff_mode,
            auto_split_docs=bool(auto_split_docs),
            auto_link_sources=bool(auto_link_sources),
        )

    update_fields: Dict[str, Any] = {
        "workspace_subpath": eff_subpath,
        "workspace_root_id": eff_root_id,
        "workspace_rel_path": eff_rel,
        "root_branch": branch,
        "default_mode": eff_mode,
        "auto_split_docs": bool(auto_split_docs),
        "auto_link_sources": bool(auto_link_sources),
        "last_job_id": last_job_id,
    }
    if last_built_at is not None:
        update_fields["last_built_at"] = int(last_built_at)
    if mark_synced:
        update_fields["last_sync_status"] = "synced"

    return tenant_manager.update_project_source(project_id, eff_source, **update_fields)


def _format_sse_frame(seq: int, event_type: str, data_json: str) -> str:
    return f"id: {seq}\nevent: {event_type}\ndata: {data_json}\n\n"


def _item_to_dict(item: Any) -> Dict[str, Any]:
    if isinstance(item, dict):
        return item
    if hasattr(item, "to_dict"):
        return item.to_dict()
    if hasattr(item, "model_dump"):
        return item.model_dump()
    if hasattr(item, "dict"):
        return item.dict()
    return {}


def _infer_node_kind(node: Dict[str, Any]) -> str:
    meta = node.get("metadata") if isinstance(node.get("metadata"), dict) else {}
    for candidate in (
        node.get("kind"),
        node.get("node_type"),
        meta.get("kind"),
        meta.get("node_type"),
        meta.get("symbol_kind"),
        meta.get("type"),
    ):
        if candidate and str(candidate).strip():
            return str(candidate).strip().lower()

    nid = str(node.get("id") or "").lower()
    label = str(node.get("label") or "")
    label_low = label.lower()
    if nid.startswith(("cls_", "class_")) or label_low.endswith(("controller", "service")):
        if label_low.endswith("controller"):
            return "controller"
        if label_low.endswith("service"):
            return "service"
        return "class"
    if nid.startswith(("file_", "mod_", "module_")):
        return "file"
    if nid.startswith(("fn_", "func_", "method_")):
        return "function"

    ftype = str(node.get("file_type") or "").strip().lower()
    if ftype in ("document", "config"):
        return ftype
    return "symbol"


def _node_rank_tier(kind: str) -> int:
    if kind in _TIER0_KINDS:
        return 0
    if kind in _TIER1_KINDS:
        return 1
    return 2


def build_preview_snapshot(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    *,
    max_nodes: int = 300,
    max_edges: int = 500,
    job_id: str,
    source_id: str,
    is_partial: bool = True,
) -> Dict[str, Any]:
    """Build a bounded, degree-ranked preview snapshot (<= 350 nodes, <= 500 edges)."""
    eff_max_nodes = max(1, min(int(max_nodes), 350))
    eff_max_edges = max(0, min(int(max_edges), 500))
    eff_source_id = _normalize_source_id(source_id)

    node_map: Dict[str, Dict[str, Any]] = {}
    for raw_n in nodes or []:
        nd = _item_to_dict(raw_n)
        nid = str(nd.get("id") or "").strip()
        if not nid:
            continue
        node_map[nid] = nd

    dedup_edges: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    degree: Dict[str, int] = {nid: 0 for nid in node_map}
    for raw_e in edges or []:
        ed = _item_to_dict(raw_e)
        src = str(ed.get("source") or "").strip()
        dst = str(ed.get("target") or "").strip()
        if not src or not dst:
            continue
        rel = str(ed.get("relation") or "related_to").strip() or "related_to"
        key = (src, dst, rel)
        if key not in dedup_edges:
            dedup_edges[key] = ed
            if src in degree:
                degree[src] += 1
            if dst in degree and dst != src:
                degree[dst] += 1

    ranked_ids: List[Tuple[int, int, str, str]] = []
    for nid, nd in node_map.items():
        kind = _infer_node_kind(nd)
        tier = _node_rank_tier(kind)
        ranked_ids.append((tier, -degree.get(nid, 0), nid, kind))
    ranked_ids.sort()

    selected = ranked_ids[:eff_max_nodes]
    kept_ids: Set[str] = {item[2] for item in selected}

    kept_nodes: List[Dict[str, Any]] = []
    for _, _, nid, kind in selected:
        nd = node_map[nid]
        meta = nd.get("metadata") if isinstance(nd.get("metadata"), dict) else {}
        node_src = _normalize_source_id(nd.get("source_id") or meta.get("source_id") or eff_source_id)
        safe_file = _sanitize_rel_file(nd.get("source_file"))
        safe_label = _mask_str(nd.get("label") or nid, max_len=200)
        kept_nodes.append(
            {
                "id": nid,
                "label": safe_label,
                "kind": kind,
                "file_type": str(nd.get("file_type") or "code"),
                "source_file": safe_file,
                "source_id": node_src,
                "degree": degree.get(nid, 0),
            }
        )

    candidate_edges: List[Tuple[int, str, str, str, Dict[str, Any]]] = []
    for (src, dst, rel), ed in dedup_edges.items():
        if src in kept_ids and dst in kept_ids:
            score = -(degree.get(src, 0) + degree.get(dst, 0))
            candidate_edges.append((score, src, dst, rel, ed))
    candidate_edges.sort(key=lambda item: (item[0], item[1], item[2], item[3]))

    kept_edges: List[Dict[str, Any]] = []
    for idx, (_, src, dst, rel, ed) in enumerate(candidate_edges[:eff_max_edges], start=1):
        eid = str(ed.get("id") or f"e{idx}")
        kept_edges.append(
            {
                "id": eid,
                "source": src,
                "target": dst,
                "relation": rel,
            }
        )

    return {
        "job_id": str(job_id),
        "source_id": eff_source_id,
        "is_partial": bool(is_partial),
        "total_nodes": len(node_map),
        "total_edges": len(dedup_edges),
        "shown_nodes": len(kept_nodes),
        "shown_edges": len(kept_edges),
        "nodes": kept_nodes,
        "edges": kept_edges,
    }


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (list, dict)):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _format_job_row(row: Dict[str, Any], *, include_preview: bool = True) -> Dict[str, Any]:
    job_id = str(row.get("job_id") or "")
    out: Dict[str, Any] = {
        "job_id": job_id,
        "project_id": str(row.get("project_id") or ""),
        "source_id": str(row.get("source_id") or "__default__"),
        "branch": str(row.get("branch") or "main"),
        "root_id": str(row.get("root_id") or ""),
        "rel_path": str(row.get("rel_path") or ""),
        "mode": str(row.get("mode") or "full"),
        "auto_split_docs": bool(int(row.get("auto_split_docs") or 0)),
        "auto_link_sources": bool(int(row.get("auto_link_sources") or 0)),
        "cluster_communities": bool(int(row.get("cluster_communities") or 0)),
        "batch_group_id": row.get("batch_group_id"),
        "status": str(row.get("status") or "queued"),
        "phase": str(row.get("phase") or "queued"),
        "progress_pct": int(row.get("progress_pct") or 0),
        "total_files": int(row.get("total_files") or 0),
        "processed_files": int(row.get("processed_files") or 0),
        "current_file": _sanitize_rel_file(row.get("current_file")) if row.get("current_file") else None,
        "nodes_count": int(row.get("nodes_count") or 0),
        "edges_count": int(row.get("edges_count") or 0),
        "docs_split_count": int(row.get("docs_split_count") or 0),
        "docs_ingested_count": int(row.get("docs_ingested_count") or 0),
        "cross_links_count": int(row.get("cross_links_count") or 0),
        "skipped_symlinks": int(row.get("skipped_symlinks") or 0),
        "skipped_sensitive": int(row.get("skipped_sensitive") or 0),
        "error_code": row.get("error_code"),
        "error_detail": _mask_str(row.get("error_detail")) if row.get("error_detail") else None,
        "requested_by": str(row.get("requested_by") or ""),
        "requested_role": str(row.get("requested_role") or ""),
        "requested_persona": str(row.get("requested_persona") or ""),
        "cancel_requested_at": row.get("cancel_requested_at"),
        "cancel_requested_by": row.get("cancel_requested_by"),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "stream_url": f"/graphify/build-jobs/{job_id}/stream",
    }
    if include_preview:
        raw_logs = row.get("logs_tail_json")
        out["logs_tail"] = _safe_json_loads(raw_logs, [])
        raw_prev = row.get("preview_snapshot_json")
        out["preview_snapshot"] = _safe_json_loads(raw_prev, None)
    return out


# ---------------------------------------------------------------------------
# Dual-Dialect DB Helpers (Master DB, `?` placeholders, atomic_txn)
# ---------------------------------------------------------------------------


def _pg_advisory_lock_for_key(lock_key: str) -> None:
    """Acquire a transaction-scoped advisory lock on PostgreSQL Master DB."""
    if not db.is_postgres or db.conn is None:
        return
    with db.conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (lock_key,))


def _insert_job_with_lock(
    *,
    job_id: str,
    project_id: str,
    source_id: str,
    branch: str,
    root_id: str,
    rel_path: str,
    mode: str,
    auto_split_docs: bool,
    auto_link_sources: bool,
    cluster_communities: bool,
    batch_group_id: Optional[str],
    actor_username: str,
    actor_role: str,
    actor_persona: str,
) -> Dict[str, Any]:
    now_sec = int(time.time())
    lock_key = f"gbj:{project_id}:{source_id}:{branch}"
    with atomic_txn():
        _pg_advisory_lock_for_key(lock_key)
        existing = fetchone(
            """
            SELECT job_id, status FROM graph_build_jobs
            WHERE project_id = ? AND source_id = ? AND branch = ?
              AND status IN ('queued', 'running', 'cancelling')
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (project_id, source_id, branch),
        )
        if existing is not None:
            active_id = str(existing.get("job_id") or "")
            raise BuildLockConflictError(
                f"Active graph build job '{active_id}' already exists for "
                f"{project_id}@{source_id}:{branch}",
                active_job_id=active_id,
            )

        db.execute(
            """
            INSERT INTO graph_build_jobs (
                job_id, project_id, source_id, branch, root_id, rel_path, mode,
                auto_split_docs, auto_link_sources, cluster_communities, batch_group_id,
                status, phase, progress_pct, total_files, processed_files, current_file,
                nodes_count, edges_count, docs_split_count, docs_ingested_count,
                cross_links_count, skipped_symlinks, skipped_sensitive,
                error_code, error_detail, logs_tail_json, preview_snapshot_json,
                requested_by, requested_role, requested_persona,
                cancel_requested_at, cancel_requested_by, started_at, finished_at,
                created_at, updated_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?
            )
            """,
            (
                job_id,
                project_id,
                source_id,
                branch,
                root_id,
                rel_path,
                mode,
                1 if auto_split_docs else 0,
                1 if auto_link_sources else 0,
                1 if cluster_communities else 0,
                batch_group_id,
                "queued",
                "queued",
                0,
                0,
                0,
                None,
                0,
                0,
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                "[]",
                None,
                actor_username,
                actor_role,
                actor_persona,
                None,
                None,
                None,
                None,
                now_sec,
                now_sec,
            ),
        )
        row = fetchone(
            f"SELECT {_JOB_COLUMNS_SELECT} FROM graph_build_jobs WHERE job_id = ?",
            (job_id,),
        )
    return _format_job_row(row or {"job_id": job_id, "project_id": project_id, "source_id": source_id, "branch": branch})


def _update_job_fields(
    job_id: str,
    fields: Dict[str, Any],
    *,
    only_statuses: Optional[Sequence[str]] = None,
) -> int:
    if not fields:
        return 0
    allowed_cols = {
        "status",
        "phase",
        "progress_pct",
        "total_files",
        "processed_files",
        "current_file",
        "nodes_count",
        "edges_count",
        "docs_split_count",
        "docs_ingested_count",
        "cross_links_count",
        "skipped_symlinks",
        "skipped_sensitive",
        "error_code",
        "error_detail",
        "logs_tail_json",
        "preview_snapshot_json",
        "cancel_requested_at",
        "cancel_requested_by",
        "started_at",
        "finished_at",
        "updated_at",
    }
    updates = {k: v for k, v in fields.items() if k in allowed_cols}
    if not updates:
        return 0
    updates["updated_at"] = int(time.time())

    set_clauses = [f"{col} = ?" for col in updates]
    params: List[Any] = list(updates.values())
    where = "WHERE job_id = ?"
    params.append(job_id)

    if only_statuses:
        placeholders = ",".join("?" for _ in only_statuses)
        where += f" AND status IN ({placeholders})"
        params.extend(only_statuses)

    sql = f"UPDATE graph_build_jobs SET {', '.join(set_clauses)} {where}"
    with atomic_txn():
        return execute_rowcount(sql, tuple(params))


def _upsert_project_metadata_safe(project_id: str, author: str) -> None:
    """Best-effort upsert into legacy ``projects`` table without failing the build."""
    try:
        ts = int(time.time())
        with atomic_txn():
            db.execute(
                """
                INSERT INTO projects (
                    id, name, description, created_at, updated_at, sync_ip, sync_author
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (id) DO UPDATE SET
                    updated_at = excluded.updated_at,
                    sync_author = excluded.sync_author
                """,
                (project_id, project_id, f"Project {project_id}", ts, ts, "127.0.0.1", author),
            )
    except Exception:
        logger.debug("build_runner: skipped best-effort projects metadata upsert for %s", project_id, exc_info=True)


def _merge_deltas(base: GraphDelta, part: GraphDelta) -> Tuple[int, int]:
    """Merge ``part`` into ``base`` in-place, deduplicating nodes, edges, hyperedges, and files."""
    nodes_by_id: Dict[str, GraphNode] = {n.id: n for n in base.nodes}
    for n in part.nodes:
        nodes_by_id[n.id] = n
    base.nodes = list(nodes_by_id.values())

    edges_by_key: Dict[Tuple[str, str, str], GraphEdge] = {
        (e.source, e.target, e.relation): e for e in base.edges
    }
    for e in part.edges:
        edges_by_key[(e.source, e.target, e.relation)] = e
    base.edges = list(edges_by_key.values())

    hyp_by_id: Dict[str, GraphHyperedge] = {h.id: h for h in base.hyperedges}
    for h in part.hyperedges:
        hyp_by_id[h.id] = h
    base.hyperedges = list(hyp_by_id.values())

    files_by_path: Dict[str, Dict[str, Any]] = {}
    for sf in base.synced_files:
        fp = sf.get("file_path") if isinstance(sf, dict) else str(sf)
        if fp:
            files_by_path[fp] = sf if isinstance(sf, dict) else {"file_path": fp}
    for sf in part.synced_files:
        fp = sf.get("file_path") if isinstance(sf, dict) else str(sf)
        if fp:
            files_by_path[fp] = sf if isinstance(sf, dict) else {"file_path": fp}
    base.synced_files = list(files_by_path.values())

    if part.deleted_files:
        seen_del = set(base.deleted_files)
        for df in part.deleted_files:
            if df not in seen_del:
                base.deleted_files.append(df)
                seen_del.add(df)

    return len(base.nodes), len(base.edges)


# ---------------------------------------------------------------------------
# In-Memory Job Stream State
# ---------------------------------------------------------------------------


@dataclass
class _JobStreamState:
    job_id: str
    lock_key: Tuple[str, str, str]
    loop: asyncio.AbstractEventLoop
    next_seq: int = 1
    events: deque[Tuple[int, str, str]] = field(
        default_factory=lambda: deque(maxlen=_RING_BUFFER_MAX)
    )
    logs_tail: deque[Dict[str, Any]] = field(
        default_factory=lambda: deque(maxlen=_LOGS_TAIL_MAX)
    )
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    done_event: asyncio.Event = field(default_factory=asyncio.Event)
    subscribers: List[asyncio.Queue[Optional[Tuple[int, str, str]]]] = field(
        default_factory=list
    )
    terminal_emitted: bool = False
    latest_preview_json: Optional[str] = None
    redact_paths: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# GraphBuildRunner
# ---------------------------------------------------------------------------


class GraphBuildRunner:
    """In-process async queue, lock coordinator, 5-phase builder, and SSE broker."""

    def __init__(self) -> None:
        self._state_lock = threading.Lock()
        self._jobs: Dict[str, _JobStreamState] = {}
        self._active_by_key: Dict[Tuple[str, str, str], str] = {}
        self._tasks: Set[asyncio.Task[Any]] = set()
        self._loop_semaphores: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, Tuple[int, asyncio.Semaphore]
        ] = weakref.WeakKeyDictionary()
        self._loop_key_locks: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, Dict[Tuple[str, str, str], asyncio.Lock]
        ] = weakref.WeakKeyDictionary()

    def _get_semaphore(self, loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
        limit = _get_max_concurrent_builds()
        existing = self._loop_semaphores.get(loop)
        if existing is None or existing[0] != limit:
            sem = asyncio.Semaphore(limit)
            self._loop_semaphores[loop] = (limit, sem)
            return sem
        return existing[1]

    def _get_key_lock(
        self, loop: asyncio.AbstractEventLoop, key: Tuple[str, str, str]
    ) -> asyncio.Lock:
        locks = self._loop_key_locks.get(loop)
        if locks is None:
            locks = {}
            self._loop_key_locks[loop] = locks
        lock = locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            locks[key] = lock
        return lock

    def _emit_event(
        self,
        state: _JobStreamState,
        event_type: str,
        payload: Dict[str, Any],
    ) -> int:
        if state.terminal_emitted and event_type not in _TERMINAL_STATUSES:
            return state.next_seq - 1

        seq = state.next_seq
        state.next_seq += 1
        ts = int(time.time())

        enriched = dict(payload)
        enriched["job_id"] = state.job_id
        enriched["seq"] = seq
        enriched["ts"] = ts

        data_json = json.dumps(enriched, ensure_ascii=False, separators=(",", ":"))
        frame = (seq, event_type, data_json)
        state.events.append(frame)

        if event_type == "log":
            state.logs_tail.append(
                {
                    "seq": seq,
                    "ts": ts,
                    "level": enriched.get("level", "info"),
                    "message": enriched.get("message", ""),
                }
            )
        elif event_type == "graph_preview":
            state.latest_preview_json = data_json

        is_terminal = event_type in _TERMINAL_STATUSES
        if is_terminal:
            state.terminal_emitted = True

        # Notify subscribers without awaiting (safe on asyncio's event loop).
        for sub_q in list(state.subscribers):
            if sub_q.full():
                try:
                    sub_q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                sub_q.put_nowait(frame)
            except asyncio.QueueFull:
                pass
            if is_terminal:
                if sub_q.full():
                    try:
                        sub_q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    sub_q.put_nowait(None)
                except asyncio.QueueFull:
                    pass

        return seq

    def _emit_log(
        self,
        state: _JobStreamState,
        level: str,
        message: str,
    ) -> None:
        safe_msg = _mask_str(message, redact_paths=state.redact_paths, max_len=1000)
        self._emit_event(state, "log", {"level": level, "message": safe_msg})

    def _emit_phase(
        self,
        state: _JobStreamState,
        phase: str,
        progress_pct: int,
        label: Optional[str] = None,
    ) -> None:
        self._emit_event(
            state,
            "phase",
            {
                "phase": phase,
                "label": label or _PHASE_LABELS.get(phase, phase),
                "progress_pct": max(0, min(100, int(progress_pct))),
            },
        )

    def _emit_progress(
        self,
        state: _JobStreamState,
        *,
        phase: str,
        progress_pct: int,
        processed_files: int,
        total_files: int,
        current_file: Optional[str],
        start_mono: float,
        nodes_count: int,
        edges_count: int,
        docs_split_count: int,
        docs_ingested_count: int,
        cross_links_count: int = 0,
    ) -> None:
        pct = max(0, min(100, int(progress_pct)))
        elapsed = max(0.001, time.monotonic() - start_mono)
        files_per_sec = round(processed_files / elapsed, 2) if processed_files > 0 else 0.0
        remaining = max(0, total_files - processed_files)
        eta_seconds = (
            int(round(remaining / files_per_sec))
            if remaining > 0 and files_per_sec > 0
            else 0
        )
        safe_cur = (
            _sanitize_rel_file(current_file, redact_paths=state.redact_paths)
            if current_file
            else None
        )
        self._emit_event(
            state,
            "progress",
            {
                "phase": phase,
                "progress_pct": pct,
                "percent": pct,
                "processed_files": processed_files,
                "parsed_files": processed_files,
                "total_files": total_files,
                "current_file": safe_cur,
                "files_per_sec": files_per_sec,
                "eta_seconds": eta_seconds,
                "nodes_count": nodes_count,
                "edges_count": edges_count,
                "docs_split_count": docs_split_count,
                "docs_ingested_count": docs_ingested_count,
                "cross_links_count": cross_links_count,
            },
        )

    def _release_active_key(self, state: _JobStreamState) -> None:
        with self._state_lock:
            if self._active_by_key.get(state.lock_key) == state.job_id:
                self._active_by_key.pop(state.lock_key, None)

    def _logs_tail_json(self, state: _JobStreamState) -> str:
        return json.dumps(list(state.logs_tail), ensure_ascii=False, separators=(",", ":"))

    async def submit_job(
        self,
        *,
        project_id: str,
        source_id: str,
        root_id: str,
        rel_path: str,
        branch: str = "main",
        mode: str = "full",
        auto_split_docs: bool = True,
        auto_link_sources: bool = True,
        cluster_communities: bool = False,
        batch_group_id: Optional[str] = None,
        actor_username: str,
        actor_role: str,
        actor_persona: str,
        is_admin: bool = False,
        target_update: bool = True,
    ) -> Dict[str, Any]:
        """Validate, lock, persist, and enqueue an asynchronous graph build job."""
        eff_project = str(project_id or "").strip()
        if not eff_project:
            raise ValueError("project_id is required")
        eff_source = _normalize_source_id(source_id)
        eff_branch = str(branch or "main").strip() or "main"
        eff_mode = str(mode or "full").strip().lower()
        if eff_mode not in _VALID_MODES:
            raise ValueError(f"Unsupported build mode '{eff_mode}'; expected one of {sorted(_VALID_MODES)}")
        eff_root_id = str(root_id or "").strip()
        eff_rel_path = "" if rel_path is None else str(rel_path).strip()

        # Fail fast via per-project jailed workspace guard (503 before 403, INV-JAIL-01..03).
        ws_root, target_dir, canon_root_rel = await asyncio.to_thread(
            resolve_project_safe_dir,
            eff_project,
            eff_root_id,
            eff_rel_path,
            is_admin=bool(is_admin),
            scope_kind="source",
        )
        try:
            rel_obj = target_dir.relative_to(ws_root.path)
            jailed_rel = "" if str(rel_obj) == "." else rel_obj.as_posix()
        except ValueError:
            jailed_rel = eff_rel_path

        canon_root_id = _resolve_canonical_root_id(eff_project, ws_root.root_id)
        exec_root_id = ws_root.root_id

        loop = asyncio.get_running_loop()
        lock_key = (eff_project, eff_source, eff_branch)
        key_lock = self._get_key_lock(loop, lock_key)

        async with key_lock:
            job_id = _new_job_id()
            job_row = await asyncio.to_thread(
                _insert_job_with_lock,
                job_id=job_id,
                project_id=eff_project,
                source_id=eff_source,
                branch=eff_branch,
                root_id=canon_root_id,
                rel_path=canon_root_rel,
                mode=eff_mode,
                auto_split_docs=bool(auto_split_docs),
                auto_link_sources=bool(auto_link_sources),
                cluster_communities=bool(cluster_communities),
                batch_group_id=batch_group_id,
                actor_username=str(actor_username or "system"),
                actor_role=str(actor_role or "system"),
                actor_persona=str(actor_persona or "system"),
            )

            # Persist saved build binding on submit (best-effort, INV-BLD-01).
            if target_update and eff_source not in ("__default__", "__shared__"):
                try:
                    await asyncio.to_thread(
                        _persist_source_build_binding,
                        project_id=eff_project,
                        source_id=eff_source,
                        branch=eff_branch,
                        workspace_root_id=canon_root_id,
                        workspace_rel_path=canon_root_rel,
                        default_mode=eff_mode,
                        auto_split_docs=bool(auto_split_docs),
                        auto_link_sources=bool(auto_link_sources),
                        last_job_id=job_id,
                        last_built_at=None,
                        mark_synced=False,
                    )
                except Exception:
                    logger.debug(
                        "build_runner: skipped submit-time source build binding update for %s@%s",
                        eff_project,
                        eff_source,
                        exc_info=True,
                    )

            state = _JobStreamState(
                job_id=job_id,
                lock_key=lock_key,
                loop=loop,
                redact_paths=_collect_redact_paths(target_dir, ws_root.path),
            )
            with self._state_lock:
                self._jobs[job_id] = state
                self._active_by_key[lock_key] = job_id

            self._emit_phase(state, "queued", 0)
            self._emit_log(
                state,
                "info",
                f"Queued {eff_mode} graph build for {eff_project}@{eff_source}:{eff_branch}",
            )

            task = loop.create_task(
                self._execute_job(
                    state=state,
                    project_id=eff_project,
                    source_id=eff_source,
                    branch=eff_branch,
                    root_id=exec_root_id,
                    rel_path=jailed_rel,
                    canon_root_id=canon_root_id,
                    canon_rel_path=canon_root_rel,
                    mode=eff_mode,
                    auto_split_docs=bool(auto_split_docs),
                    auto_link_sources=bool(auto_link_sources),
                    cluster_communities=bool(cluster_communities),
                    actor_username=str(actor_username or "system"),
                    actor_role=str(actor_role or "system"),
                    actor_persona=str(actor_persona or "system"),
                    is_admin=bool(is_admin),
                    target_update=bool(target_update),
                ),
                name=f"graph-build-{job_id}",
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

        return redact_job_rel_path_for_caller(
            job_row,
            eff_project,
            is_admin=bool(is_admin),
        )

    async def start_build_job(
        self,
        *,
        project_id: str,
        source_id: str,
        root_id: str,
        rel_path: str,
        branch: str = "main",
        mode: str = "full",
        auto_split_docs: bool = True,
        auto_link_sources: bool = True,
        cluster_communities: bool = False,
        batch_group_id: Optional[str] = None,
        actor_username: str,
        actor_role: str,
        actor_persona: str,
        is_admin: bool = False,
        target_update: bool = True,
    ) -> Dict[str, Any]:
        """Alias of :meth:`submit_job` enforcing per-project jailed source resolution."""
        return await self.submit_job(
            project_id=project_id,
            source_id=source_id,
            root_id=root_id,
            rel_path=rel_path,
            branch=branch,
            mode=mode,
            auto_split_docs=auto_split_docs,
            auto_link_sources=auto_link_sources,
            cluster_communities=cluster_communities,
            batch_group_id=batch_group_id,
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            is_admin=is_admin,
            target_update=target_update,
        )

    async def submit_batch(
        self,
        *,
        project_id: str,
        items: List[Dict[str, Any]],
        actor_username: str,
        actor_role: str,
        actor_persona: str,
        is_admin: bool = False,
        target_update: bool = True,
    ) -> Dict[str, Any]:
        """Validate and enqueue 1..20 build jobs sharing a single ``batch_group_id``."""
        if not isinstance(items, list) or len(items) < 1 or len(items) > _MAX_BATCH_ITEMS:
            raise ValueError(f"Batch must contain between 1 and {_MAX_BATCH_ITEMS} items")

        batch_group_id = _new_batch_group_id()
        accepted: List[Dict[str, Any]] = []
        rejected: List[Dict[str, Any]] = []

        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                rejected.append(
                    {
                        "index": idx,
                        "error_code": "invalid_item",
                        "error_detail": "Batch item must be an object",
                    }
                )
                continue
            item_source_id = _normalize_source_id(item.get("source_id"))
            item_branch = str(item.get("branch") or "main").strip() or "main"
            try:
                job = await self.submit_job(
                    project_id=project_id,
                    source_id=item_source_id,
                    root_id=str(item.get("root_id") or ""),
                    rel_path=str(item.get("rel_path") or ""),
                    branch=item_branch,
                    mode=str(item.get("mode") or "full"),
                    auto_split_docs=bool(item.get("auto_split_docs", True)),
                    auto_link_sources=bool(item.get("auto_link_sources", True)),
                    cluster_communities=bool(
                        item.get("cluster_communities", item.get("cluster", False))
                    ),
                    batch_group_id=batch_group_id,
                    actor_username=actor_username,
                    actor_role=actor_role,
                    actor_persona=actor_persona,
                    is_admin=bool(is_admin),
                    target_update=bool(item.get("target_update", target_update)),
                )
                accepted.append(job)
            except BuildLockConflictError as exc:
                rejected.append(
                    {
                        "index": idx,
                        "source_id": item_source_id,
                        "branch": item_branch,
                        "error_code": "build_lock_conflict",
                        "active_job_id": exc.active_job_id,
                        "error_detail": _mask_str(exc),
                    }
                )
            except (WorkspaceRootUnconfiguredError, WorkspacePathError, ValueError) as exc:
                err_code = (
                    "workspace_root_unconfigured"
                    if isinstance(exc, WorkspaceRootUnconfiguredError)
                    else getattr(exc, "code", "invalid_request")
                )
                rejected.append(
                    {
                        "index": idx,
                        "source_id": item_source_id,
                        "branch": item_branch,
                        "error_code": err_code,
                        "error_detail": _mask_str(exc),
                    }
                )

        return {
            "batch_group_id": batch_group_id,
            "jobs": accepted,
            "accepted": accepted,
            "rejected": rejected,
        }

    async def cancel_job(
        self,
        job_id: str,
        *,
        project_id: str,
        actor_username: str,
        reason: str = "",
    ) -> Dict[str, Any]:
        """Request cooperative cancellation (or immediate cancel if still queued)."""
        row = await asyncio.to_thread(self.get_job, job_id)
        if row is None:
            raise BuildJobNotFoundError(f"Graph build job not found: {job_id}")
        if row["project_id"] != str(project_id or "").strip():
            raise BuildJobForbiddenError(f"Graph build job '{job_id}' does not belong to project '{project_id}'")

        cur_status = row["status"]
        if cur_status in _TERMINAL_STATUSES:
            raise BuildJobAlreadyTerminalError(
                f"Graph build job '{job_id}' is already in terminal state '{cur_status}'"
            )

        now_sec = int(time.time())
        safe_reason = _mask_str(reason or f"cancelled_by:{actor_username}", max_len=500)

        with self._state_lock:
            state = self._jobs.get(job_id)

        if cur_status == "queued":
            updated = await asyncio.to_thread(
                _update_job_fields,
                job_id,
                {
                    "status": "cancelled",
                    "phase": "cancelled",
                    "cancel_requested_at": now_sec,
                    "cancel_requested_by": str(actor_username or ""),
                    "finished_at": now_sec,
                    "error_code": "cancelled",
                    "error_detail": safe_reason,
                    "logs_tail_json": self._logs_tail_json(state) if state is not None else "[]",
                },
                only_statuses=("queued",),
            )
            if updated == 1:
                if state is not None:
                    state.cancel_event.set()
                    self._emit_log(state, "warning", f"Build cancelled while queued: {safe_reason}")
                    self._emit_event(
                        state,
                        "cancelled",
                        {
                            "status": "cancelled",
                            "duration_ms": 0,
                            "nodes_count": int(row.get("nodes_count") or 0),
                            "edges_count": int(row.get("edges_count") or 0),
                            "docs_split_count": int(row.get("docs_split_count") or 0),
                            "docs_ingested_count": int(row.get("docs_ingested_count") or 0),
                            "cross_links_count": int(row.get("cross_links_count") or 0),
                            "skipped_symlinks": int(row.get("skipped_symlinks") or 0),
                            "skipped_sensitive": int(row.get("skipped_sensitive") or 0),
                            "error_code": "cancelled",
                            "error_detail": safe_reason,
                        },
                    )
                    self._release_active_key(state)
                    state.done_event.set()
                return {"job_id": job_id, "status": "cancelled"}

        # Transition running -> cancelling (or re-read if already transitioned above).
        updated_running = await asyncio.to_thread(
            _update_job_fields,
            job_id,
            {
                "status": "cancelling",
                "cancel_requested_at": now_sec,
                "cancel_requested_by": str(actor_username or ""),
                "error_detail": safe_reason,
            },
            only_statuses=("queued", "running"),
        )
        if state is not None:
            state.cancel_event.set()
            if updated_running == 1:
                self._emit_log(state, "warning", f"Cancellation requested: {safe_reason}")

        latest = await asyncio.to_thread(self.get_job, job_id)
        latest_status = (latest or {}).get("status") or "cancelling"
        if updated_running == 0 and latest_status in _TERMINAL_STATUSES and latest_status != "cancelled":
            raise BuildJobAlreadyTerminalError(
                f"Graph build job '{job_id}' is already in terminal state '{latest_status}'"
            )
        return {"job_id": job_id, "status": "cancelled" if latest_status == "cancelled" else "cancelling"}

    def list_jobs(
        self,
        *,
        project_id: str,
        source_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 20,
        is_admin: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        """Return recent build job summaries for ``project_id`` (no raw secrets/paths)."""
        eff_limit = max(1, min(int(limit or 20), 100))
        eff_project = str(project_id or "").strip()
        clauses = ["project_id = ?"]
        params: List[Any] = [eff_project]
        if source_id and str(source_id).strip():
            clauses.append("source_id = ?")
            params.append(str(source_id).strip())
        if status and str(status).strip():
            clauses.append("status = ?")
            params.append(str(status).strip().lower())
        params.append(eff_limit)

        sql = (
            f"SELECT {_JOB_SUMMARY_COLUMNS_SELECT} FROM graph_build_jobs "
            f"WHERE {' AND '.join(clauses)} "
            f"ORDER BY created_at DESC LIMIT ?"
        )
        rows = fetchall(sql, tuple(params))
        formatted = [_format_job_row(r, include_preview=False) for r in rows]
        if is_admin is False:
            return [
                redact_job_rel_path_for_caller(item, eff_project, is_admin=False)
                for item in formatted
            ]
        return formatted

    def get_job(
        self,
        job_id: str,
        *,
        is_admin: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        """Return full metadata for a single build job, or ``None`` if absent."""
        row = fetchone(
            f"SELECT {_JOB_COLUMNS_SELECT} FROM graph_build_jobs WHERE job_id = ?",
            (str(job_id or "").strip(),),
        )
        if row is None:
            return None
        formatted = _format_job_row(row, include_preview=True)
        if is_admin is False:
            return redact_job_rel_path_for_caller(
                formatted,
                formatted.get("project_id"),
                is_admin=False,
            )
        return formatted

    async def subscribe(
        self,
        job_id: str,
        *,
        last_event_id: int = 0,
    ) -> AsyncIterator[str]:
        """Yield SSE frames with ``Last-Event-ID`` replay and 15s keepalive heartbeats."""
        cursor_seq = max(0, int(last_event_id or 0))
        loop = asyncio.get_running_loop()

        with self._state_lock:
            state = self._jobs.get(job_id)

        if state is None or state.loop is not loop:
            # Evicted or completed in a prior process — synthesize replay from DB row.
            row = await asyncio.to_thread(self.get_job, job_id)
            if row is None:
                return
            synth_seq = cursor_seq
            if cursor_seq == 0:
                for log_entry in (row.get("logs_tail") or []):
                    if not isinstance(log_entry, dict):
                        continue
                    l_seq = int(log_entry.get("seq") or (synth_seq + 1))
                    synth_seq = max(synth_seq, l_seq)
                    payload = {
                        "job_id": job_id,
                        "seq": l_seq,
                        "ts": int(log_entry.get("ts") or row.get("updated_at") or time.time()),
                        "level": log_entry.get("level", "info"),
                        "message": _mask_str(log_entry.get("message", "")),
                    }
                    yield _format_sse_frame(l_seq, "log", json.dumps(payload, ensure_ascii=False))
                preview = row.get("preview_snapshot")
                if isinstance(preview, dict):
                    synth_seq += 1
                    p_payload = dict(preview)
                    p_payload["job_id"] = job_id
                    p_payload["seq"] = synth_seq
                    p_payload["ts"] = int(row.get("updated_at") or time.time())
                    yield _format_sse_frame(synth_seq, "graph_preview", json.dumps(p_payload, ensure_ascii=False))

            status = row["status"]
            if status in _TERMINAL_STATUSES:
                synth_seq += 1
                started = row.get("started_at") or row.get("created_at") or 0
                finished = row.get("finished_at") or row.get("updated_at") or started
                dur_ms = max(0, int((int(finished) - int(started)) * 1000))
                term_payload = {
                    "job_id": job_id,
                    "seq": synth_seq,
                    "ts": int(finished or time.time()),
                    "status": status,
                    "duration_ms": dur_ms,
                    "nodes_count": int(row.get("nodes_count") or 0),
                    "edges_count": int(row.get("edges_count") or 0),
                    "docs_split_count": int(row.get("docs_split_count") or 0),
                    "docs_ingested_count": int(row.get("docs_ingested_count") or 0),
                    "cross_links_count": int(row.get("cross_links_count") or 0),
                    "skipped_symlinks": int(row.get("skipped_symlinks") or 0),
                    "skipped_sensitive": int(row.get("skipped_sensitive") or 0),
                    "error_code": row.get("error_code"),
                    "error_detail": _mask_str(row.get("error_detail")) if row.get("error_detail") else None,
                }
                yield _format_sse_frame(synth_seq, status, json.dumps(term_payload, ensure_ascii=False))
            return

        # Atomically snapshot buffered replay and subscribe on the event loop thread.
        sub_q: asyncio.Queue[Optional[Tuple[int, str, str]]] = asyncio.Queue(
            maxsize=_SUBSCRIBER_QUEUE_MAX
        )
        replay = [item for item in state.events if item[0] > cursor_seq]
        already_done = state.terminal_emitted
        if not already_done:
            state.subscribers.append(sub_q)

        last_yielded_seq = cursor_seq
        try:
            for seq, evt_type, data_json in replay:
                last_yielded_seq = seq
                yield _format_sse_frame(seq, evt_type, data_json)
                if evt_type in _TERMINAL_STATUSES:
                    return

            if already_done:
                # Buffer may have evicted older events; avoid re-emitting terminal if client already passed it.
                if not replay:
                    latest_buf_seq = state.events[-1][0] if state.events else 0
                    if latest_buf_seq > 0 and cursor_seq >= latest_buf_seq:
                        return
                    row = await asyncio.to_thread(self.get_job, job_id)
                    if row is not None and row["status"] in _TERMINAL_STATUSES:
                        synth_seq = max(last_yielded_seq + 1, state.next_seq)
                        term_payload = {
                            "job_id": job_id,
                            "seq": synth_seq,
                            "ts": int(row.get("finished_at") or time.time()),
                            "status": row["status"],
                            "duration_ms": 0,
                            "nodes_count": int(row.get("nodes_count") or 0),
                            "edges_count": int(row.get("edges_count") or 0),
                            "docs_split_count": int(row.get("docs_split_count") or 0),
                            "docs_ingested_count": int(row.get("docs_ingested_count") or 0),
                            "cross_links_count": int(row.get("cross_links_count") or 0),
                            "skipped_symlinks": int(row.get("skipped_symlinks") or 0),
                            "skipped_sensitive": int(row.get("skipped_sensitive") or 0),
                            "error_code": row.get("error_code"),
                            "error_detail": row.get("error_detail"),
                        }
                        yield _format_sse_frame(
                            synth_seq, row["status"], json.dumps(term_payload, ensure_ascii=False)
                        )
                return

            while True:
                try:
                    item = await asyncio.wait_for(sub_q.get(), timeout=_SSE_KEEPALIVE_SEC)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    return
                seq, evt_type, data_json = item
                if seq <= last_yielded_seq:
                    continue
                last_yielded_seq = seq
                yield _format_sse_frame(seq, evt_type, data_json)
                if evt_type in _TERMINAL_STATUSES:
                    return
        finally:
            if sub_q in state.subscribers:
                state.subscribers.remove(sub_q)

    def recover_stale_build_jobs(self) -> int:
        """Mark leftover queued/running/cancelling jobs as failed on server startup."""
        now_sec = int(time.time())
        with atomic_txn():
            count = execute_rowcount(
                """
                UPDATE graph_build_jobs
                SET status = 'failed',
                    phase = 'failed',
                    error_code = 'server_restarted',
                    error_detail = 'interrupted_by_server_restart',
                    finished_at = ?,
                    updated_at = ?
                WHERE status IN ('queued', 'running', 'cancelling')
                """,
                (now_sec, now_sec),
            )
        if count:
            with self._state_lock:
                self._active_by_key.clear()
            logger.warning("build_runner: recovered %d stale graph build job(s) after restart", count)
        return int(count)

    async def wait_for_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Wait for an in-process job to finish and return its final DB row."""
        with self._state_lock:
            state = self._jobs.get(job_id)
        if state is not None and state.loop is asyncio.get_running_loop():
            await state.done_event.wait()
        return await asyncio.to_thread(self.get_job, job_id)

    # -----------------------------------------------------------------------
    # 5-Phase Async Pipeline Execution
    # -----------------------------------------------------------------------

    def _check_cancel(self, state: _JobStreamState) -> None:
        if state.cancel_event.is_set():
            raise _BuildCancelledError("Cancelled by user")

    async def _finalize_terminal(
        self,
        state: _JobStreamState,
        *,
        status: str,
        start_mono: float,
        nodes_count: int,
        edges_count: int,
        docs_split_count: int,
        docs_ingested_count: int,
        cross_links_count: int,
        skipped_symlinks: int,
        skipped_sensitive: int,
        error_code: Optional[str] = None,
        error_detail: Optional[str] = None,
    ) -> None:
        now_sec = int(time.time())
        duration_ms = max(0, int((time.monotonic() - start_mono) * 1000))
        safe_detail = (
            _mask_str(error_detail, redact_paths=state.redact_paths, max_len=1000)
            if error_detail
            else None
        )
        progress_pct = 100 if status == "done" else None

        fields: Dict[str, Any] = {
            "status": status,
            "phase": status,
            "nodes_count": nodes_count,
            "edges_count": edges_count,
            "docs_split_count": docs_split_count,
            "docs_ingested_count": docs_ingested_count,
            "cross_links_count": cross_links_count,
            "skipped_symlinks": skipped_symlinks,
            "skipped_sensitive": skipped_sensitive,
            "error_code": error_code,
            "error_detail": safe_detail,
            "logs_tail_json": self._logs_tail_json(state),
            "finished_at": now_sec,
        }
        if progress_pct is not None:
            fields["progress_pct"] = progress_pct
        if state.latest_preview_json is not None:
            fields["preview_snapshot_json"] = state.latest_preview_json

        await asyncio.to_thread(_update_job_fields, state.job_id, fields)
        self._emit_phase(state, status, 100 if status == "done" else 0)
        if status == "done":
            self._emit_log(
                state,
                "info",
                f"Build finished in {duration_ms}ms: "
                f"{nodes_count} nodes, {edges_count} edges, "
                f"{docs_ingested_count}/{docs_split_count} docs, {cross_links_count} cross-links",
            )
        elif status == "cancelled":
            self._emit_log(state, "warning", f"Build cancelled: {safe_detail or 'cancelled'}")
        else:
            self._emit_log(state, "error", f"Build failed ({error_code}): {safe_detail or 'error'}")

        self._emit_event(
            state,
            status,
            {
                "status": status,
                "duration_ms": duration_ms,
                "nodes_count": nodes_count,
                "edges_count": edges_count,
                "docs_split_count": docs_split_count,
                "docs_ingested_count": docs_ingested_count,
                "cross_links_count": cross_links_count,
                "skipped_symlinks": skipped_symlinks,
                "skipped_sensitive": skipped_sensitive,
                "error_code": error_code,
                "error_detail": safe_detail,
            },
        )

    async def _execute_job(
        self,
        *,
        state: _JobStreamState,
        project_id: str,
        source_id: str,
        branch: str,
        root_id: str,
        rel_path: str,
        mode: str,
        auto_split_docs: bool,
        auto_link_sources: bool,
        cluster_communities: bool,
        actor_username: str,
        actor_role: str,
        actor_persona: str,
        canon_root_id: Optional[str] = None,
        canon_rel_path: Optional[str] = None,
        is_admin: bool = False,
        target_update: bool = True,
    ) -> None:
        start_mono = time.monotonic()
        total_files = 0
        processed_files = 0
        nodes_count = 0
        edges_count = 0
        docs_split_count = 0
        docs_ingested_count = 0
        cross_links_count = 0
        skipped_symlinks = 0
        skipped_sensitive = 0
        dir_path: Optional[Path] = None

        sem = self._get_semaphore(state.loop)
        try:
            async with sem:
                if state.cancel_event.is_set():
                    # If cancelled while queued, ensure state is closed cleanly without overwriting DB if cancel_job already updated it.
                    if not state.terminal_emitted:
                        await self._finalize_terminal(
                            state,
                            status="cancelled",
                            start_mono=start_mono,
                            nodes_count=0,
                            edges_count=0,
                            docs_split_count=0,
                            docs_ingested_count=0,
                            cross_links_count=0,
                            skipped_symlinks=0,
                            skipped_sensitive=0,
                            error_code="cancelled",
                            error_detail="cancelled_while_queued",
                        )
                    return

                started_sec = int(time.time())
                await asyncio.to_thread(
                    _update_job_fields,
                    state.job_id,
                    {
                        "status": "running",
                        "phase": "scanning",
                        "progress_pct": 2,
                        "started_at": started_sec,
                    },
                    only_statuses=("queued",),
                )

                # -----------------------------------------------------------
                # Phase 1: scanning (0% -> 10%)
                # -----------------------------------------------------------
                self._check_cancel(state)
                self._emit_phase(state, "scanning", 2)
                ws_root, dir_path, resolved_canon_rel = await asyncio.to_thread(
                    resolve_project_safe_dir,
                    project_id,
                    root_id,
                    rel_path,
                    is_admin=bool(is_admin),
                    scope_kind="source",
                )
                eff_canon_root_id = canon_root_id or _resolve_canonical_root_id(
                    project_id, ws_root.root_id
                )
                eff_canon_rel = (
                    resolved_canon_rel
                    if resolved_canon_rel is not None
                    else (canon_rel_path if canon_rel_path is not None else rel_path)
                )
                state.redact_paths = _collect_redact_paths(dir_path, ws_root.path)

                if collect_safe_files is not _ORIG_COLLECT_SAFE_FILES:
                    scan_res = await asyncio.to_thread(
                        collect_safe_files,
                        eff_canon_root_id,
                        eff_canon_rel,
                        include_docs=auto_split_docs,
                    )
                else:
                    scan_res = await asyncio.to_thread(
                        collect_project_safe_files,
                        project_id,
                        root_id,
                        rel_path,
                        is_admin=bool(is_admin),
                        scope_kind="source",
                        include_docs=auto_split_docs,
                    )
                code_files: List[Path] = list(scan_res.get("code_files") or [])
                doc_files: List[Path] = list(scan_res.get("doc_files") or []) if auto_split_docs else []
                skipped_symlinks = int(scan_res.get("skipped_symlinks") or 0)
                skipped_sensitive = int(scan_res.get("skipped_sensitive") or 0)
                total_files = len(code_files) + len(doc_files)

                await asyncio.to_thread(
                    _update_job_fields,
                    state.job_id,
                    {
                        "phase": "scanning",
                        "progress_pct": 10,
                        "total_files": total_files,
                        "skipped_symlinks": skipped_symlinks,
                        "skipped_sensitive": skipped_sensitive,
                        "logs_tail_json": self._logs_tail_json(state),
                    },
                )
                self._emit_log(
                    state,
                    "info",
                    f"Scanned {len(code_files)} code files and {len(doc_files)} docs "
                    f"(skipped {skipped_symlinks} symlinks, {skipped_sensitive} sensitive)",
                )
                self._emit_progress(
                    state,
                    phase="scanning",
                    progress_pct=10,
                    processed_files=0,
                    total_files=total_files,
                    current_file=None,
                    start_mono=start_mono,
                    nodes_count=0,
                    edges_count=0,
                    docs_split_count=0,
                    docs_ingested_count=0,
                )

                # -----------------------------------------------------------
                # Phase 2: extracting_ast (10% -> 65%)
                # -----------------------------------------------------------
                self._check_cancel(state)
                self._emit_phase(state, "extracting_ast", 10)
                await asyncio.to_thread(
                    _update_job_fields,
                    state.job_id,
                    {"phase": "extracting_ast", "progress_pct": 10},
                    only_statuses=("running", "cancelling"),
                )

                extractor = GraphifyExtractor()
                merged_delta = GraphDelta(project_id=project_id, branch=branch)
                max_prev_nodes = _get_preview_max_nodes()
                max_prev_edges = _get_preview_max_edges()
                last_preview_mono = 0.0

                if mode == "git_dirty" and scan_res.get("git_branch"):
                    self._check_cancel(state)
                    self._emit_log(state, "info", "Running git_dirty incremental AST extraction")
                    part_delta = await asyncio.to_thread(
                        extractor.extract_workspace,
                        dir_path,
                        project_id=project_id,
                        branch=branch,
                        git_dirty_only=True,
                        include_docs=False,
                        use_cache=True,
                    )
                    nodes_count, edges_count = _merge_deltas(merged_delta, part_delta)
                    processed_files = len(part_delta.synced_files) or len(code_files)
                    snap = build_preview_snapshot(
                        [n.to_dict() for n in merged_delta.nodes],
                        [e.to_dict() for e in merged_delta.edges],
                        max_nodes=max_prev_nodes,
                        max_edges=max_prev_edges,
                        job_id=state.job_id,
                        source_id=source_id,
                        is_partial=True,
                    )
                    self._emit_event(state, "graph_preview", snap)
                    self._emit_progress(
                        state,
                        phase="extracting_ast",
                        progress_pct=65,
                        processed_files=processed_files,
                        total_files=total_files,
                        current_file=None,
                        start_mono=start_mono,
                        nodes_count=nodes_count,
                        edges_count=edges_count,
                        docs_split_count=0,
                        docs_ingested_count=0,
                    )
                elif code_files:
                    batch_size = _get_parse_batch_size()
                    batches = [
                        code_files[i : i + batch_size]
                        for i in range(0, len(code_files), batch_size)
                    ]
                    for b_idx, batch in enumerate(batches, start=1):
                        self._check_cancel(state)
                        rel_batch = [
                            _sanitize_rel_file(p, base_dir=dir_path, redact_paths=state.redact_paths)
                            for p in batch
                        ]
                        rel_batch = [rp for rp in rel_batch if rp]
                        cur_file = rel_batch[-1] if rel_batch else None

                        part_delta = await asyncio.to_thread(
                            extractor.extract_workspace,
                            dir_path,
                            project_id=project_id,
                            branch=branch,
                            scoped_paths=rel_batch,
                            include_docs=False,
                            use_cache=True,
                        )
                        prev_nodes = nodes_count
                        nodes_count, edges_count = _merge_deltas(merged_delta, part_delta)
                        processed_files += len(batch)
                        pct = 10 + int(55 * (processed_files / max(1, len(code_files))))
                        pct = min(65, pct)

                        self._emit_log(
                            state,
                            "info",
                            f"Parsed batch {b_idx}/{len(batches)} "
                            f"({len(batch)} files, +{max(0, nodes_count - prev_nodes)} nodes)",
                        )
                        self._emit_progress(
                            state,
                            phase="extracting_ast",
                            progress_pct=pct,
                            processed_files=processed_files,
                            total_files=total_files,
                            current_file=cur_file,
                            start_mono=start_mono,
                            nodes_count=nodes_count,
                            edges_count=edges_count,
                            docs_split_count=0,
                            docs_ingested_count=0,
                        )

                        now_mono = time.monotonic()
                        if (
                            b_idx == 1
                            or b_idx == len(batches)
                            or (now_mono - last_preview_mono) >= _PREVIEW_INTERVAL_SEC
                        ):
                            snap = build_preview_snapshot(
                                [n.to_dict() for n in merged_delta.nodes],
                                [e.to_dict() for e in merged_delta.edges],
                                max_nodes=max_prev_nodes,
                                max_edges=max_prev_edges,
                                job_id=state.job_id,
                                source_id=source_id,
                                is_partial=True,
                            )
                            self._emit_event(state, "graph_preview", snap)
                            last_preview_mono = now_mono

                        await asyncio.to_thread(
                            _update_job_fields,
                            state.job_id,
                            {
                                "phase": "extracting_ast",
                                "progress_pct": pct,
                                "processed_files": processed_files,
                                "current_file": cur_file,
                                "nodes_count": nodes_count,
                                "edges_count": edges_count,
                                "logs_tail_json": self._logs_tail_json(state),
                                "preview_snapshot_json": state.latest_preview_json,
                            },
                            only_statuses=("running", "cancelling"),
                        )
                else:
                    self._emit_log(state, "info", "No code files detected for AST extraction")

                # -----------------------------------------------------------
                # Phase 3: splitting_docs (65% -> 80%)
                # -----------------------------------------------------------
                self._check_cancel(state)
                if auto_split_docs and doc_files:
                    self._emit_phase(state, "splitting_docs", 65)
                    await asyncio.to_thread(
                        _update_job_fields,
                        state.job_id,
                        {"phase": "splitting_docs", "progress_pct": 65},
                        only_statuses=("running", "cancelling"),
                    )
                    doc_source_arg = None if source_id == "__default__" else source_id
                    doc_scope = "project_shared" if source_id == "__shared__" else "source"

                    for d_idx, doc_path in enumerate(doc_files, start=1):
                        self._check_cancel(state)
                        rel_doc = _sanitize_rel_file(
                            doc_path, base_dir=dir_path, redact_paths=state.redact_paths
                        )
                        docs_split_count += 1
                        processed_files += 1
                        try:
                            if doc_path.is_symlink():
                                self._emit_log(state, "warning", f"Skipped symlink doc: {rel_doc}")
                                continue
                            resolved_doc = doc_path.resolve(strict=True)
                            if not resolved_doc.is_relative_to(ws_root.path):
                                self._emit_log(state, "warning", f"Skipped out-of-root doc: {rel_doc}")
                                continue
                            st = resolved_doc.stat()
                            if st.st_size > _MAX_DOC_BYTES:
                                self._emit_log(
                                    state,
                                    "warning",
                                    f"Skipped oversized doc (>2 MiB): {rel_doc}",
                                )
                                continue

                            raw_bytes = await asyncio.to_thread(resolved_doc.read_bytes)
                            if not raw_bytes or not raw_bytes.strip():
                                continue

                            suffix = resolved_doc.suffix.lower()
                            markdown_content: Optional[str] = None
                            file_bytes: Optional[bytes] = raw_bytes
                            if suffix in TEXT_DOC_EXTENSIONS:
                                if b"\x00" in raw_bytes:
                                    self._emit_log(
                                        state,
                                        "warning",
                                        f"Skipped binary text doc: {rel_doc}",
                                    )
                                    continue
                                decoded, _ = decode_legacy_bytes(raw_bytes)
                                if not decoded or not decoded.strip():
                                    continue
                                markdown_content = decoded
                                file_bytes = None

                            key_seed = rel_doc.replace("/", "_") if "/" in rel_doc else resolved_doc.name
                            doc_key = derive_doc_key(key_seed)

                            await ingest_document_versioned(
                                filename=resolved_doc.name,
                                file_bytes=file_bytes,
                                markdown_content=markdown_content,
                                project_id=project_id,
                                branch=branch,
                                author=actor_username,
                                tags=["graph_build", source_id],
                                doc_key=doc_key,
                                source_id=doc_source_arg,
                                scope=doc_scope,
                                created_by_username=actor_username,
                                actor_role=actor_role,
                                actor_persona=actor_persona,
                            )
                            docs_ingested_count += 1
                            self._emit_log(state, "info", f"Ingested doc into Hub: {rel_doc}")
                        except _BuildCancelledError:
                            raise
                        except Exception as doc_exc:
                            self._emit_log(
                                state,
                                "warning",
                                f"Skipped doc '{rel_doc}': {_mask_str(doc_exc, redact_paths=state.redact_paths, max_len=240)}",
                            )

                        pct = 65 + int(15 * (d_idx / max(1, len(doc_files))))
                        self._emit_progress(
                            state,
                            phase="splitting_docs",
                            progress_pct=min(80, pct),
                            processed_files=processed_files,
                            total_files=total_files,
                            current_file=rel_doc,
                            start_mono=start_mono,
                            nodes_count=nodes_count,
                            edges_count=edges_count,
                            docs_split_count=docs_split_count,
                            docs_ingested_count=docs_ingested_count,
                        )
                else:
                    self._emit_log(
                        state,
                        "info",
                        "Document splitting disabled" if not auto_split_docs else "No docs found to split",
                    )

                # -----------------------------------------------------------
                # Phase 4: persisting (80% -> 92%)
                # Never commit partial GraphDelta if cancelled before this point!
                # -----------------------------------------------------------
                self._check_cancel(state)
                self._emit_phase(state, "persisting", 80)
                await asyncio.to_thread(
                    _update_job_fields,
                    state.job_id,
                    {
                        "phase": "persisting",
                        "progress_pct": 80,
                        "docs_split_count": docs_split_count,
                        "docs_ingested_count": docs_ingested_count,
                        "logs_tail_json": self._logs_tail_json(state),
                    },
                    only_statuses=("running", "cancelling"),
                )

                is_subsource = source_id not in ("__default__", "__shared__")
                if is_subsource:
                    try:
                        if target_update:
                            await asyncio.to_thread(
                                _persist_source_build_binding,
                                project_id=project_id,
                                source_id=source_id,
                                branch=branch,
                                workspace_root_id=eff_canon_root_id,
                                workspace_rel_path=eff_canon_rel,
                                default_mode=mode,
                                auto_split_docs=bool(auto_split_docs),
                                auto_link_sources=bool(auto_link_sources),
                                last_job_id=state.job_id,
                                last_built_at=None,
                                mark_synced=False,
                            )
                        else:
                            existing_src = await asyncio.to_thread(
                                tenant_manager.get_project_source,
                                project_id,
                                source_id,
                            )
                            if existing_src is None:
                                await asyncio.to_thread(
                                    tenant_manager.register_project_source,
                                    project_id,
                                    source_id,
                                    display_name=source_id,
                                    workspace_subpath=eff_canon_rel or ".",
                                    root_branch=branch,
                                )
                    except Exception as reg_exc:
                        self._emit_log(
                            state,
                            "warning",
                            f"Source registration skipped: {_mask_str(reg_exc, redact_paths=state.redact_paths, max_len=240)}",
                        )

                if cluster_communities and merged_delta.nodes:
                    self._check_cancel(state)
                    try:
                        merged_delta = await asyncio.to_thread(extractor.cluster_graph, merged_delta)
                        self._emit_log(state, "info", "Computed graph community clusters")
                    except Exception as cl_exc:
                        self._emit_log(
                            state,
                            "warning",
                            f"Community clustering skipped: {_mask_str(cl_exc, redact_paths=state.redact_paths, max_len=240)}",
                        )

                # Final cancellation barrier immediately before GraphStore commit.
                self._check_cancel(state)

                upgrade_mode = "full_replace" if mode == "full" else "delta"
                is_partial_sync = mode != "full"
                graph_target = (
                    project_id if source_id == "__default__" else f"{project_id}@{source_id}"
                )
                synced_files_list = [
                    sf["file_path"] if isinstance(sf, dict) else str(sf)
                    for sf in merged_delta.synced_files
                ]

                store = get_graph_store(
                    project_id=project_id,
                    source_id=(None if source_id == "__default__" else source_id),
                )
                try:
                    await asyncio.to_thread(
                        store.sync_branch_delta,
                        project_id=graph_target,
                        branch_name=branch,
                        delta=merged_delta,
                        partial=is_partial_sync,
                        synced_files=synced_files_list,
                        deleted_files=merged_delta.deleted_files,
                        author=actor_username,
                        base_branch=None,
                        source_id=source_id,
                        upgrade_mode=upgrade_mode,
                    )
                finally:
                    if hasattr(store, "close"):
                        try:
                            store.close()
                        except Exception:
                            pass

                await asyncio.to_thread(_upsert_project_metadata_safe, project_id, actor_username)
                try:
                    invalidate_source_query_cache(project_id, source_id)
                    invalidate_query_cache()
                except Exception:
                    logger.debug("build_runner: cache invalidation skipped", exc_info=True)

                nodes_count = len(merged_delta.nodes)
                edges_count = len(merged_delta.edges)
                final_snap = build_preview_snapshot(
                    [n.to_dict() for n in merged_delta.nodes],
                    [e.to_dict() for e in merged_delta.edges],
                    max_nodes=max_prev_nodes,
                    max_edges=max_prev_edges,
                    job_id=state.job_id,
                    source_id=source_id,
                    is_partial=False,
                )
                self._emit_event(state, "graph_preview", final_snap)
                self._emit_progress(
                    state,
                    phase="persisting",
                    progress_pct=92,
                    processed_files=processed_files,
                    total_files=total_files,
                    current_file=None,
                    start_mono=start_mono,
                    nodes_count=nodes_count,
                    edges_count=edges_count,
                    docs_split_count=docs_split_count,
                    docs_ingested_count=docs_ingested_count,
                )
                await asyncio.to_thread(
                    _update_job_fields,
                    state.job_id,
                    {
                        "phase": "persisting",
                        "progress_pct": 92,
                        "nodes_count": nodes_count,
                        "edges_count": edges_count,
                        "preview_snapshot_json": state.latest_preview_json,
                        "logs_tail_json": self._logs_tail_json(state),
                    },
                    only_statuses=("running", "cancelling"),
                )

                # -----------------------------------------------------------
                # Phase 5: auto_linking (92% -> 99%) -> done (100%)
                # -----------------------------------------------------------
                if auto_link_sources and not state.cancel_event.is_set():
                    self._emit_phase(state, "auto_linking", 92)
                    await asyncio.to_thread(
                        _update_job_fields,
                        state.job_id,
                        {"phase": "auto_linking", "progress_pct": 92},
                        only_statuses=("running", "cancelling"),
                    )
                    try:
                        ws_map = {source_id: dir_path} if is_subsource else None
                        link_res = await asyncio.to_thread(
                            CrossSourceLinker().auto_link_project,
                            project_id,
                            source_id=(source_id if is_subsource else None),
                            branch=branch,
                            workspace_map=ws_map,
                        )
                        if isinstance(link_res, dict):
                            cross_links_count = int(link_res.get("relations_upserted") or 0)
                        self._emit_log(
                            state,
                            "info",
                            f"Cross-source auto-linking completed ({cross_links_count} relations)",
                        )
                    except Exception as link_exc:
                        self._emit_log(
                            state,
                            "warning",
                            f"Auto-linking skipped: {_mask_str(link_exc, redact_paths=state.redact_paths, max_len=240)}",
                        )
                    self._emit_progress(
                        state,
                        phase="auto_linking",
                        progress_pct=99,
                        processed_files=processed_files,
                        total_files=total_files,
                        current_file=None,
                        start_mono=start_mono,
                        nodes_count=nodes_count,
                        edges_count=edges_count,
                        docs_split_count=docs_split_count,
                        docs_ingested_count=docs_ingested_count,
                        cross_links_count=cross_links_count,
                    )

                if is_subsource and target_update:
                    try:
                        await asyncio.to_thread(
                            _persist_source_build_binding,
                            project_id=project_id,
                            source_id=source_id,
                            branch=branch,
                            workspace_root_id=eff_canon_root_id,
                            workspace_rel_path=eff_canon_rel,
                            default_mode=mode,
                            auto_split_docs=bool(auto_split_docs),
                            auto_link_sources=bool(auto_link_sources),
                            last_job_id=state.job_id,
                            last_built_at=int(time.time() * 1000),
                            mark_synced=True,
                        )
                    except Exception as bind_exc:
                        self._emit_log(
                            state,
                            "warning",
                            f"Source build binding update skipped: {_mask_str(bind_exc, redact_paths=state.redact_paths, max_len=240)}",
                        )

                await self._finalize_terminal(
                    state,
                    status="done",
                    start_mono=start_mono,
                    nodes_count=nodes_count,
                    edges_count=edges_count,
                    docs_split_count=docs_split_count,
                    docs_ingested_count=docs_ingested_count,
                    cross_links_count=cross_links_count,
                    skipped_symlinks=skipped_symlinks,
                    skipped_sensitive=skipped_sensitive,
                )
        except _BuildCancelledError:
            await self._finalize_terminal(
                state,
                status="cancelled",
                start_mono=start_mono,
                nodes_count=nodes_count,
                edges_count=edges_count,
                docs_split_count=docs_split_count,
                docs_ingested_count=docs_ingested_count,
                cross_links_count=cross_links_count,
                skipped_symlinks=skipped_symlinks,
                skipped_sensitive=skipped_sensitive,
                error_code="cancelled",
                error_detail="cancelled_by_request",
            )
        except WorkspaceRootUnconfiguredError as exc:
            await self._finalize_terminal(
                state,
                status="failed",
                start_mono=start_mono,
                nodes_count=nodes_count,
                edges_count=edges_count,
                docs_split_count=docs_split_count,
                docs_ingested_count=docs_ingested_count,
                cross_links_count=cross_links_count,
                skipped_symlinks=skipped_symlinks,
                skipped_sensitive=skipped_sensitive,
                error_code="workspace_root_unconfigured",
                error_detail=str(exc),
            )
        except WorkspacePathError as exc:
            await self._finalize_terminal(
                state,
                status="failed",
                start_mono=start_mono,
                nodes_count=nodes_count,
                edges_count=edges_count,
                docs_split_count=docs_split_count,
                docs_ingested_count=docs_ingested_count,
                cross_links_count=cross_links_count,
                skipped_symlinks=skipped_symlinks,
                skipped_sensitive=skipped_sensitive,
                error_code=exc.code,
                error_detail=str(exc),
            )
        except Exception as exc:
            logger.exception("build_runner: job %s failed", state.job_id)
            await self._finalize_terminal(
                state,
                status="failed",
                start_mono=start_mono,
                nodes_count=nodes_count,
                edges_count=edges_count,
                docs_split_count=docs_split_count,
                docs_ingested_count=docs_ingested_count,
                cross_links_count=cross_links_count,
                skipped_symlinks=skipped_symlinks,
                skipped_sensitive=skipped_sensitive,
                error_code="build_failed",
                error_detail=f"{type(exc).__name__}: {exc}",
            )
        finally:
            self._release_active_key(state)
            state.done_event.set()


# ---------------------------------------------------------------------------
# Singleton & Internal Workflow Engine Entrypoint
# ---------------------------------------------------------------------------

_RUNNER_LOCK = threading.Lock()
_DEFAULT_RUNNER: Optional[GraphBuildRunner] = None


def get_build_runner() -> GraphBuildRunner:
    """Return the process-wide ``GraphBuildRunner`` singleton."""
    global _DEFAULT_RUNNER
    if _DEFAULT_RUNNER is None:
        with _RUNNER_LOCK:
            if _DEFAULT_RUNNER is None:
                _DEFAULT_RUNNER = GraphBuildRunner()
    return _DEFAULT_RUNNER


async def start_build_job(
    *,
    project_id: str,
    source_id: str,
    root_id: str,
    rel_path: str,
    branch: str = "main",
    mode: str = "full",
    auto_split_docs: bool = True,
    auto_link_sources: bool = True,
    cluster_communities: bool = False,
    batch_group_id: Optional[str] = None,
    actor_username: str,
    actor_role: str,
    actor_persona: str,
    is_admin: bool = False,
    target_update: bool = True,
) -> Dict[str, Any]:
    """Module-level wrapper for :meth:`GraphBuildRunner.submit_job`."""
    runner = get_build_runner()
    return await runner.submit_job(
        project_id=project_id,
        source_id=source_id,
        root_id=root_id,
        rel_path=rel_path,
        branch=branch,
        mode=mode,
        auto_split_docs=auto_split_docs,
        auto_link_sources=auto_link_sources,
        cluster_communities=cluster_communities,
        batch_group_id=batch_group_id,
        actor_username=actor_username,
        actor_role=actor_role,
        actor_persona=actor_persona,
        is_admin=is_admin,
        target_update=target_update,
    )


async def run_graph_build_job_internal(
    *,
    project_id: str,
    source_id: str,
    root_id: str,
    rel_path: str,
    branch: str = "main",
    mode: str = "full",
    auto_split_docs: bool = True,
    auto_link_sources: bool = True,
    cluster_communities: bool = False,
    actor_username: str,
    actor_role: str,
    actor_persona: str,
    wait_for_completion: bool = True,
    is_admin: Optional[bool] = None,
    target_update: bool = True,
) -> Dict[str, Any]:
    """Reusable entrypoint for Phase 2 Workflow Engine ``server.graphify.build_source``."""
    eff_is_admin = (
        str(actor_role or "").strip().lower() == "admin"
        if is_admin is None
        else bool(is_admin)
    )
    runner = get_build_runner()
    submitted = await runner.submit_job(
        project_id=project_id,
        source_id=source_id,
        root_id=root_id,
        rel_path=rel_path,
        branch=branch,
        mode=mode,
        auto_split_docs=auto_split_docs,
        auto_link_sources=auto_link_sources,
        cluster_communities=cluster_communities,
        actor_username=actor_username,
        actor_role=actor_role,
        actor_persona=actor_persona,
        is_admin=eff_is_admin,
        target_update=target_update,
    )
    if not wait_for_completion:
        return submitted
    final = await runner.wait_for_job(submitted["job_id"])
    return (
        redact_job_rel_path_for_caller(final, project_id, is_admin=eff_is_admin)
        if final is not None
        else submitted
    )


__all__ = [
    "BuildJobAlreadyTerminalError",
    "BuildJobForbiddenError",
    "BuildJobNotFoundError",
    "BuildLockConflictError",
    "GraphBuildRunner",
    "ProjectWorkspaceNotBoundError",
    "build_preview_snapshot",
    "get_build_runner",
    "redact_job_rel_path_for_caller",
    "run_graph_build_job_internal",
    "start_build_job",
]
