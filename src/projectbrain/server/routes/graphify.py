# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Graphify REST API Routes for Hybrid Graphify Engine.

Provides endpoints for branch delta synchronization, multi-tier querying,
structural diffing (O(Delta) branch-vs-root and branch-vs-branch), atomic promotion,
subgraph retrieval, and branch lifecycle management.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, ConfigDict

from ...core.config import pb_getenv
from ...core.db import db
from ...core.tenant_manager import parse_tenant_spec, tenant_manager
from ...graphify_engine.build_runner import (
    BuildJobAlreadyTerminalError,
    BuildJobForbiddenError,
    BuildJobNotFoundError,
    BuildLockConflictError,
    get_build_runner,
    redact_job_rel_path_for_caller,
)
from ...graphify_engine.cross_source_linker import CrossSourceLinker
from ...graphify_engine.extractor import GraphifyExtractor
from ...graphify_engine.hybrid_resolver import HybridResolver
from ...graphify_engine.models import (
    BranchDiffResult,
    GraphDelta,
    GraphEdge,
    GraphHyperedge,
    GraphNode,
)
from ...graphify_engine.store import get_graph_store
from ...graphify_engine.workspace_guard import (
    ProjectWorkspaceNotBoundError,
    WorkspacePathError,
    WorkspaceRootUnconfiguredError,
    browse_project_directory,
    get_project_scoped_roots,
    preview_project_directory,
)
from ...memory.hsg import (
    hsg_query,
    invalidate_query_cache,
    invalidate_source_query_cache,
    resolve_cross_source_relations_summary,
)

logger = logging.getLogger("server.routes.graphify")

router = APIRouter(prefix="/graphify", tags=["graphify"])


def _get_store():
    """Retrieve GraphStore instance configured with shared database path if SQLite."""
    db_path = (
        os.getenv("PB_GRAPH_DB_PATH")
        or os.getenv("OM_GRAPH_DB_PATH")
        or os.getenv("PB_DB_PATH")
        or os.getenv("OM_DB_PATH")
    )
    if not db_path:
        try:
            from ...core.config import env
            db_url = getattr(env, "database_url", "")
            if db_url.startswith("sqlite:///"):
                db_path = db_url.replace("sqlite:///", "")
        except Exception:
            pass
    return get_graph_store(db_path=db_path)


def _check_read_only() -> None:
    if os.getenv("PB_READ_ONLY", "false").lower() in ("true", "1", "yes") or os.getenv("OM_READ_ONLY", "false").lower() in ("true", "1", "yes"):
        raise HTTPException(
            status_code=403,
            detail="Operation not permitted: Server is running in Read-Only mode."
        )


def _resolve_project_db_name(project_id: str) -> str:
    """Resolve the physical Project DB identifier registered in Master catalog (or deterministic fallback)."""
    from ...core.tenant_manager import (
        _effective_root_branch,
        parse_tenant_from_user_id,
        sanitize_project_db_name,
        tenant_manager,
    )

    clean_proj = parse_tenant_from_user_id(project_id, default_branch=_effective_root_branch())[0]
    try:
        row = tenant_manager._master_fetchone(
            "SELECT db_name FROM master_projects WHERE project_id = ?",
            (clean_proj,),
        )
        if row and row.get("db_name"):
            return str(row["db_name"])
    except Exception:
        pass
    return sanitize_project_db_name(clean_proj)


def _validate_local_path(local_path: Optional[str]) -> Optional[str]:
    """Validate that local_path is within the workspace root to prevent path traversal."""
    if not local_path:
        return None
    try:
        resolved = Path(local_path).resolve()
        resolved.relative_to(Path.cwd().resolve())
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid or out-of-workspace local_path")
    return str(resolved)


def _upsert_project_metadata(
    project_id: str,
    project_name: Optional[str] = None,
    author: Optional[str] = None,
    client_ip: Optional[str] = None,
    project_path: Optional[str] = None,
) -> None:
    """Ensure project metadata exists in the legacy projects table for dashboard listing."""
    try:
        db.connect()
        ts = int(time.time())
        name = project_name or project_id
        cursor = db.conn.cursor()
        if db.is_postgres:
            cursor.execute(
                """
                INSERT INTO projects (id, name, description, created_at, updated_at, sync_ip, sync_author, project_path)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    name = EXCLUDED.name,
                    updated_at = EXCLUDED.updated_at,
                    sync_ip = EXCLUDED.sync_ip,
                    sync_author = EXCLUDED.sync_author
                """,
                (project_id, name, f"Project {name}", ts, ts, client_ip or "127.0.0.1", author or "system", project_path)
            )
        else:
            cursor.execute(
                """
                INSERT INTO projects (id, name, description, created_at, updated_at, sync_ip, sync_author, project_path)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (id) DO UPDATE SET
                    name = excluded.name,
                    updated_at = excluded.updated_at,
                    sync_ip = excluded.sync_ip,
                    sync_author = excluded.sync_author
                """,
                (project_id, name, f"Project {name}", ts, ts, client_ip or "127.0.0.1", author or "system", project_path)
            )
        db.conn.commit()
        cursor.close()
    except Exception as e:
        logger.warning(f"Failed to upsert project metadata for {project_id}: {e}")
        if db.conn:
            try:
                db.conn.rollback()
            except Exception:
                pass


class SyncBranchRequest(BaseModel):
    project_id: str
    branch: str = "main"
    base_branch: Optional[str] = None
    nodes: List[GraphNode] = Field(default_factory=list)
    edges: List[GraphEdge] = Field(default_factory=list)
    hyperedges: List[GraphHyperedge] = Field(default_factory=list)
    node_tombstones: List[str] = Field(default_factory=list)
    edge_tombstones: List[Dict[str, Any]] = Field(default_factory=list)
    hyperedge_tombstones: List[str] = Field(default_factory=list)
    synced_files: List[Any] = Field(default_factory=list)
    partial: bool = False
    synced_files_filter: Optional[List[str]] = Field(default=None, alias="synced_files_list")
    deleted_files: Optional[List[str]] = None
    author: str = "system"
    cluster: bool = False
    project_path: Optional[str] = None
    device: Optional[str] = None
    workers: Optional[int] = None
    semantic_engine: Optional[str] = None
    source_id: Optional[str] = None
    source_version: Optional[str] = None
    upgrade_mode: str = "delta"
    auto_link_sources: bool = True

    model_config = ConfigDict(populate_by_name=True, extra="allow")


SyncRequest = SyncBranchRequest


class PromoteRequest(BaseModel):
    project_id: str
    branch: str
    target_branch: Optional[str] = None
    source_id: Optional[str] = None
    include_documents: bool = True
    dry_run: bool = False


class QueryRequest(BaseModel):
    project_id: str
    query: str
    branch: str = "main"
    local_delta: Optional[Dict[str, Any]] = None
    local_path: Optional[str] = None
    mode: str = "bfs"
    min_confidence: str = "AMBIGUOUS"
    budget: int = 2500
    source_id: Optional[str] = None
    include_shared_docs: bool = True
    expand_relations: bool = True
    relation_depth: int = 1
    relation_types: Optional[List[str]] = None


class HybridQueryRequest(BaseModel):
    query: str
    project_id: str = "default"
    branch: str = "main"
    source_id: Optional[str] = None
    include_memories: bool = True
    memory_limit: int = 10
    include_shared_docs: bool = True
    expand_relations: bool = True
    relation_depth: int = 1
    relation_types: Optional[List[str]] = None
    mode: str = "bfs"
    budget: int = 2500
    min_confidence: str = "AMBIGUOUS"
    local_delta: Optional[Dict[str, Any]] = None
    local_path: Optional[str] = None


class LocalDiffRequest(BaseModel):
    project_id: str
    branch: str = "main"
    source_id: Optional[str] = None
    local_delta: Optional[Dict[str, Any]] = None
    local_path: Optional[str] = None
    scoped_only: bool = True


def _supports_kwarg(fn: Any, kw: str) -> bool:
    try:
        sig = inspect.signature(fn)
        return kw in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD
            for p in sig.parameters.values()
        )
    except Exception:
        return False


def _prepare_local_path(
    local_path: Optional[str],
    local_delta: Optional[Dict[str, Any]],
) -> Tuple[Optional[str], Optional[str]]:
    """Materialize temporary local_delta JSON or validate local_path."""
    if local_delta:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump(local_delta, tf)
            return tf.name, tf.name
    if local_path:
        return _validate_local_path(local_path), None
    return None, None


def _normalize_graph_route_spec(
    project_id: str,
    branch: str = "main",
    source_id: Optional[str] = None,
) -> Tuple[str, str, Optional[str]]:
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        project_id,
        default_branch=branch,
        default_source=source_id,
    )
    eff_branch = parsed_br or branch or "main"
    eff_src = source_id if source_id is not None else parsed_src
    if eff_src is not None:
        eff_src = str(eff_src).strip() or None
    if eff_src is not None and eff_src.lower() in ("__default__", "all", "*"):
        eff_src = None
    return base_proj, eff_branch, eff_src


def _normalize_read_source_spec(
    project_id: str,
    branch: str = "main",
    source_id: Optional[str] = None,
) -> Tuple[str, str, Optional[str], bool]:
    """Normalize read route `(base_proj, eff_branch, eff_src, explicit_default)`."""
    raw_arg = str(source_id).strip() if source_id is not None else None
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        project_id,
        default_branch=branch,
        default_source=raw_arg,
    )
    eff_branch = parsed_br or branch or "main"
    raw_src = raw_arg if (raw_arg is not None and "@" not in str(project_id or "")) else parsed_src
    cleaned = str(raw_src).strip() if raw_src is not None else ""
    explicit_default = cleaned == "__default__"
    if not cleaned or cleaned.lower() in ("__default__", "all", "*"):
        return base_proj, eff_branch, None, explicit_default
    return base_proj, eff_branch, cleaned, False


def _route_project_spec(base_proj: str, eff_src: Optional[str], fn: Any) -> str:
    """Route to `f'{base_proj}@{eff_src}'` when a child source is targeted on a multi-source store."""
    if eff_src and _supports_kwarg(fn, "source_id"):
        return base_proj if "@" in base_proj else f"{base_proj}@{eff_src}"
    return base_proj


def _list_registered_child_sources(base_proj: str) -> List[Dict[str, Any]]:
    """Return registered child sources for `base_proj` from Master catalog (excluding root/shared)."""
    try:
        rows = tenant_manager.list_project_sources(base_proj) or []
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for r in rows:
        sid = str(r.get("source_id") or "").strip()
        if not sid or sid in ("__default__", "__shared__") or sid in seen:
            continue
        seen.add(sid)
        out.append(r)
    return out


def _tag_graph_items_with_source(
    items: List[Dict[str, Any]],
    source_id: str,
) -> List[Dict[str, Any]]:
    tagged: List[Dict[str, Any]] = []
    for item in items or []:
        if isinstance(item, dict):
            copy = dict(item)
            copy.setdefault("source_id", source_id)
            tagged.append(copy)
        else:
            tagged.append(item)
    return tagged


def _filter_graph_nodes_and_edges(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    query: Optional[str] = None,
    kinds: Optional[str] = None,
    limit: int = 500,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    filtered_nodes = list(nodes or [])
    if kinds and str(kinds).strip():
        allowed_kinds = {
            k.strip().lower() for k in str(kinds).split(",") if k.strip()
        }
        if allowed_kinds:
            filtered_nodes = [
                n
                for n in filtered_nodes
                if str(n.get("file_type") or n.get("kind") or "").strip().lower() in allowed_kinds
            ]
    if query and str(query).strip():
        ql = str(query).strip().lower()
        filtered_nodes = [
            n
            for n in filtered_nodes
            if ql in str(n.get("label") or "").lower()
            or ql in str(n.get("source_file") or "").lower()
            or ql in str(n.get("id") or "").lower()
        ]
    if limit > 0:
        filtered_nodes = filtered_nodes[:limit]
    kept_ids = {str(n.get("id")) for n in filtered_nodes if n.get("id") is not None}
    filtered_edges = [
        e
        for e in (edges or [])
        if str(e.get("source")) in kept_ids and str(e.get("target")) in kept_ids
    ]
    return filtered_nodes, filtered_edges


def _call_subgraph(
    store: Any,
    base_proj: str,
    eff_branch: str,
    *,
    files: Optional[List[str]] = None,
    limit: int = 1000,
    eff_src: Optional[str] = None,
) -> Dict[str, Any]:
    fn = store.get_resolved_subgraph
    target_proj = _route_project_spec(base_proj, eff_src, fn)
    kwargs: Dict[str, Any] = {
        "project_id": target_proj,
        "branch_name": eff_branch,
        "files": files,
        "limit": limit,
    }
    if eff_src is not None and _supports_kwarg(fn, "source_id"):
        kwargs["source_id"] = eff_src
    res = fn(**kwargs)
    if isinstance(res, dict):
        res = dict(res)
        src_tag = eff_src or str(res.get("source_id") or "__default__")
        res["nodes"] = _tag_graph_items_with_source(res.get("nodes") or [], src_tag)
        res["edges"] = _tag_graph_items_with_source(res.get("edges") or [], src_tag)
        res.setdefault("source_id", src_tag)
    return res


def _aggregate_child_subgraphs(
    store: Any,
    base_proj: str,
    eff_branch: str,
    child_sources: List[Dict[str, Any]],
    *,
    files: Optional[List[str]] = None,
    limit: int = 1000,
) -> Dict[str, Any]:
    per_source_limit = max(25, limit // max(1, len(child_sources))) if limit > 0 else 1000
    agg_nodes: List[Dict[str, Any]] = []
    agg_edges: List[Dict[str, Any]] = []
    agg_hyperedges: List[Dict[str, Any]] = []
    seen_node_keys: set = set()
    included_sources: List[str] = []

    for src_meta in child_sources:
        sid = str(src_meta.get("source_id") or "").strip()
        if not sid:
            continue
        try:
            sub = _call_subgraph(
                store,
                base_proj,
                eff_branch,
                files=files,
                limit=per_source_limit,
                eff_src=sid,
            )
        except Exception as exc:
            logger.debug("Skipping child source %s@%s during subgraph aggregation: %s", base_proj, sid, exc)
            continue
        c_nodes = sub.get("nodes") or []
        c_edges = sub.get("edges") or []
        c_hyperedges = sub.get("hyperedges") or []
        if c_nodes or c_edges:
            included_sources.append(sid)
        for n in c_nodes:
            if limit > 0 and len(agg_nodes) >= limit:
                break
            nk = (sid, str(n.get("id") or ""))
            if nk in seen_node_keys:
                continue
            seen_node_keys.add(nk)
            n_copy = dict(n)
            n_copy["source_id"] = sid
            agg_nodes.append(n_copy)
        for e in c_edges:
            e_copy = dict(e)
            e_copy["source_id"] = sid
            agg_edges.append(e_copy)
        for h in c_hyperedges:
            h_copy = dict(h) if isinstance(h, dict) else h
            if isinstance(h_copy, dict):
                h_copy["source_id"] = sid
            agg_hyperedges.append(h_copy)

    kept_ids = {str(n.get("id")) for n in agg_nodes if n.get("id") is not None}
    agg_edges = [
        e for e in agg_edges
        if str(e.get("source")) in kept_ids and str(e.get("target")) in kept_ids
    ]
    return {
        "project_id": base_proj,
        "branch": eff_branch,
        "source_id": "all",
        "aggregated_sources": True,
        "sources_included": included_sources,
        "nodes": agg_nodes,
        "edges": agg_edges,
        "hyperedges": agg_hyperedges,
    }


@router.post("/sync")
async def sync_graph(req: SyncBranchRequest, request: Request = None):
    _check_read_only()
    from .auth import _require_capability

    base_proj, eff_branch, eff_source_id = _normalize_graph_route_spec(
        req.project_id,
        branch=req.branch,
        source_id=req.source_id,
    )
    _require_capability(
        request,
        min_role="collaborator",
        capability="graph:build",
        project_id=base_proj,
        source_id=eff_source_id,
    )
    try:
        # Build GraphDelta instance
        delta = GraphDelta(
            project_id=base_proj,
            branch=eff_branch,
            nodes=req.nodes,
            edges=req.edges,
            hyperedges=req.hyperedges,
            node_tombstones=req.node_tombstones,
            edge_tombstones=req.edge_tombstones,
            hyperedge_tombstones=req.hyperedge_tombstones,
            synced_files=req.synced_files,
        )

        # Optional community clustering via GraphifyExtractor
        if (req.cluster or bool(getattr(req, "recluster", False))) and delta.nodes:
            try:
                extractor = GraphifyExtractor(
                    device=req.device or "auto",
                    workers=req.workers,
                    semantic_engine=req.semantic_engine or "auto",
                )
                delta = extractor.cluster_graph(
                    delta,
                    device=req.device or "auto",
                    workers=req.workers,
                    semantic_engine=req.semantic_engine or "auto",
                )
            except Exception as ce:
                logger.warning(f"Community clustering failed or skipped: {ce}")

        # Determine synced and deleted file lists
        synced_files = req.synced_files_filter
        if not synced_files and req.synced_files:
            synced_files = [
                sf["file_path"] if isinstance(sf, dict) else str(sf)
                for sf in req.synced_files
            ]

        store = _get_store()
        try:
            sync_fn = store.sync_branch_delta
            sync_kwargs: Dict[str, Any] = {
                "project_id": base_proj,
                "branch_name": eff_branch,
                "delta": delta,
                "partial": req.partial,
                "synced_files": synced_files,
                "deleted_files": req.deleted_files,
                "author": req.author,
                "base_branch": req.base_branch,
            }
            try:
                sig = inspect.signature(sync_fn)
                accepts_kw = any(
                    p.kind == inspect.Parameter.VAR_KEYWORD
                    for p in sig.parameters.values()
                )
                if eff_source_id is not None and ("source_id" in sig.parameters or accepts_kw):
                    sync_kwargs["source_id"] = eff_source_id
                if "upgrade_mode" in sig.parameters or accepts_kw:
                    sync_kwargs["upgrade_mode"] = req.upgrade_mode
            except Exception:
                pass

            res = sync_fn(**sync_kwargs)
        finally:
            store.close()

        if req.base_branch and req.base_branch != eff_branch:
            try:
                from ...core.db import register_memory_branch
                register_memory_branch(base_proj, eff_branch, req.base_branch)
                invalidate_query_cache()
            except Exception as me:
                logger.debug(f"Memory branch registration skipped for {base_proj}:{eff_branch}: {me}")

        # Ensure project exists in legacy projects catalog
        client_ip = request.client.host if request and request.client else "127.0.0.1"
        _upsert_project_metadata(
            project_id=base_proj,
            author=req.author,
            client_ip=client_ip,
            project_path=req.project_path,
        )

        # Auto-link cross-source contracts when multi-source tracking is active
        link_res: Optional[Dict[str, Any]] = None
        if req.auto_link_sources:
            try:
                reg_sources = tenant_manager.list_project_sources(base_proj)
                has_rels = bool(tenant_manager.list_cross_source_relations(base_proj))
                if eff_source_id is not None or len(reg_sources) > 1 or has_rels:
                    ws_map = (
                        {eff_source_id: req.project_path}
                        if (eff_source_id and req.project_path)
                        else None
                    )
                    linker = CrossSourceLinker()
                    link_res = linker.auto_link_project(
                        project_id=base_proj,
                        source_id=eff_source_id,
                        branch=eff_branch,
                        workspace_map=ws_map,
                    )
                    if isinstance(res, dict):
                        res["auto_link"] = {
                            "relations_upserted": link_res.get("relations_upserted", 0),
                            "drifted_count": link_res.get("drifted_count", 0),
                            "stale_count": link_res.get("stale_count", 0),
                        }
            except Exception as le:
                logger.debug(f"Cross-source auto-linking skipped for {base_proj}: {le}")

        # Record independent source upgrade event when requested
        if (
            (req.source_version or req.upgrade_mode == "full_replace")
            and eff_source_id is not None
            and eff_source_id != "__shared__"
        ):
            try:
                nodes_delta = (
                    int(res.get("upserted_nodes", len(delta.nodes)))
                    if isinstance(res, dict)
                    else len(delta.nodes)
                )
                edges_delta = (
                    int(res.get("upserted_edges", len(delta.edges)))
                    if isinstance(res, dict)
                    else len(delta.edges)
                )
                affected_rels = len(link_res.get("relations", [])) if link_res else 0
                drifted_rels = int(link_res.get("drifted_count", 0)) if link_res else 0
                upg = tenant_manager.record_source_upgrade(
                    base_proj,
                    eff_source_id,
                    eff_branch,
                    to_version=req.source_version or "1.0.0",
                    upgrade_mode=req.upgrade_mode,
                    nodes_delta=nodes_delta,
                    edges_delta=edges_delta,
                    affected_relations=affected_rels,
                    drifted_relations=drifted_rels,
                    actor=req.author or "system",
                )
                if isinstance(res, dict):
                    res["upgrade"] = upg
            except Exception as ue:
                logger.debug(f"Source upgrade recording skipped for {base_proj}@{eff_source_id}: {ue}")

        invalidate_source_query_cache(base_proj, eff_source_id)
        invalidate_query_cache()

        if isinstance(res, dict) and not res.get("db_name"):
            res["db_name"] = _resolve_project_db_name(base_proj)
        if isinstance(res, dict) and eff_source_id is not None and not res.get("source_id"):
            res["source_id"] = eff_source_id

        return res
    except Exception as e:
        logger.error(f"Failed to sync graph for {req.project_id}:{req.branch}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Graph synchronization failed: {str(e)}")


def _enforce_graph_read_access(
    request: Optional[Request],
    project_id: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Allow kb_reader/member/lead/admin on read-only Graph routes; deny doc_reader with 403.

    Preserves unauthenticated legacy access when PB_REQUIRE_REST_AUTH=false and no
    Authorization credential is supplied.
    """
    if request is None:
        return None
    from ...gateway.project_memberships import resolve_membership_role
    from .auth import (
        _is_rest_auth_required,
        _record_capability_denial,
        get_authenticated_account,
        is_admin_account,
    )

    account = get_authenticated_account(request)
    if not account:
        if _is_rest_auth_required():
            raise HTTPException(status_code=401, detail="Authentication required.")
        return None
    if is_admin_account(account):
        return account
    if _is_client_portal_account(account):
        detail = "Permission denied: Client portal-only accounts cannot access graph data."
        _record_capability_denial(
            account,
            request,
            project_id=project_id,
            source_id=None,
            reason="client_portal_blocked",
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)

    eff_proj = str(project_id or "").strip()
    if eff_proj:
        m_role = resolve_membership_role(account, eff_proj)
        if m_role is None:
            detail = f"Permission denied: Account is not authorized for project '{eff_proj}'."
            _record_capability_denial(
                account,
                request,
                project_id=eff_proj,
                source_id=None,
                reason="project_not_allowed",
                detail=detail,
            )
            raise HTTPException(status_code=403, detail=detail)
        if m_role == "doc_reader":
            detail = "doc_reader_restricted: Graph access is disabled for doc_reader membership."
            _record_capability_denial(
                account,
                request,
                project_id=eff_proj,
                source_id=None,
                reason="doc_reader_restricted",
                detail=detail,
            )
            raise HTTPException(status_code=403, detail=detail)
    return account


@router.get("/subgraph")
async def get_subgraph(
    project_id: str,
    branch: str = "main",
    files: Optional[str] = None,
    limit: int = 1000,
    source_id: Optional[str] = None,
    request: Request = None,
):
    base_proj, eff_branch, eff_src, explicit_default = _normalize_read_source_spec(
        project_id, branch=branch, source_id=source_id
    )
    _enforce_graph_read_access(request, base_proj)
    try:
        file_list = [f.strip() for f in files.split(",") if f.strip()] if files else None
        store = _get_store()
        try:
            if eff_src is not None:
                return _call_subgraph(
                    store,
                    base_proj,
                    eff_branch,
                    files=file_list,
                    limit=limit,
                    eff_src=eff_src,
                )
            root_sub = _call_subgraph(
                store,
                base_proj,
                eff_branch,
                files=file_list,
                limit=limit,
                eff_src=None,
            )
            if not explicit_default and not (root_sub.get("nodes") or []):
                child_sources = _list_registered_child_sources(base_proj)
                if child_sources:
                    return _aggregate_child_subgraphs(
                        store,
                        base_proj,
                        eff_branch,
                        child_sources,
                        files=file_list,
                        limit=limit,
                    )
            return root_sub
        finally:
            store.close()
    except Exception as e:
        logger.error(f"Failed to get subgraph for {project_id}:{branch}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to retrieve subgraph: {str(e)}")


@router.get("/graph")
async def get_graph(
    project_id: str,
    branch: str = "main",
    source_id: Optional[str] = None,
    query: Optional[str] = None,
    kinds: Optional[str] = None,
    files: Optional[str] = None,
    limit: int = 500,
    format: str = "raw",
    request: Request = None,
):
    """Retrieve codegraph nodes/edges for a project or specific source (multi-source aware)."""
    base_proj, eff_branch, eff_src, explicit_default = _normalize_read_source_spec(
        project_id, branch=branch, source_id=source_id
    )
    _enforce_graph_read_access(request, base_proj)
    try:
        file_list = [f.strip() for f in files.split(",") if f.strip()] if files else None
        store = _get_store()
        try:
            if format == "visjs" and hasattr(store, "to_legacy_visjs") and eff_src is not None:
                fn = store.to_legacy_visjs
                target_proj = _route_project_spec(base_proj, eff_src, fn)
                kwargs: Dict[str, Any] = {
                    "project_id": target_proj,
                    "branch_name": eff_branch,
                    "query": query,
                    "kinds": kinds,
                    "limit": limit,
                }
                if _supports_kwarg(fn, "source_id"):
                    kwargs["source_id"] = eff_src
                res = fn(**kwargs)
                if isinstance(res, dict):
                    res = dict(res)
                    res["source_id"] = eff_src
                    res["nodes"] = _tag_graph_items_with_source(res.get("nodes") or [], eff_src)
                return res

            fetch_limit = max(limit * 4, 2000) if (query or kinds) else limit
            if eff_src is not None:
                sub = _call_subgraph(
                    store,
                    base_proj,
                    eff_branch,
                    files=file_list,
                    limit=fetch_limit,
                    eff_src=eff_src,
                )
            else:
                sub = _call_subgraph(
                    store,
                    base_proj,
                    eff_branch,
                    files=file_list,
                    limit=fetch_limit,
                    eff_src=None,
                )
                if not explicit_default and not (sub.get("nodes") or []):
                    child_sources = _list_registered_child_sources(base_proj)
                    if child_sources:
                        sub = _aggregate_child_subgraphs(
                            store,
                            base_proj,
                            eff_branch,
                            child_sources,
                            files=file_list,
                            limit=fetch_limit,
                        )

            nodes, edges = _filter_graph_nodes_and_edges(
                sub.get("nodes") or [],
                sub.get("edges") or [],
                query=query,
                kinds=kinds,
                limit=limit,
            )
            out = dict(sub)
            out["project_id"] = base_proj
            out["branch"] = eff_branch
            out["nodes"] = nodes
            out["edges"] = edges
            out["node_count"] = len(nodes)
            out["edge_count"] = len(edges)
            return out
        finally:
            store.close()
    except Exception as e:
        logger.error(f"Failed to get graph for {project_id}:{branch}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to retrieve graph: {str(e)}")


@router.get("/search")
async def search_graph(
    project_id: str,
    q: str = "",
    branch: str = "main",
    source_id: Optional[str] = None,
    limit: int = 50,
    request: Request = None,
):
    """Search graph nodes for a project or specific source (aggregates child sources on multi-source projects)."""
    base_proj, eff_branch, eff_src, explicit_default = _normalize_read_source_spec(
        project_id, branch=branch, source_id=source_id
    )
    _enforce_graph_read_access(request, base_proj)
    try:
        clean_q = str(q or "").strip()
        terms = [t for t in re.split(r"[\s,]+", clean_q) if t] if clean_q else []
        if not terms:
            return {
                "project_id": base_proj,
                "branch": eff_branch,
                "source_id": eff_src or ("__default__" if explicit_default else "all"),
                "query": clean_q,
                "total": 0,
                "nodes": [],
                "results": [],
            }

        def _search_one(store_obj: Any, src: Optional[str], max_hits: int) -> List[Dict[str, Any]]:
            src_tag = src or "__default__"
            if hasattr(store_obj, "search_nodes"):
                fn = store_obj.search_nodes
                target_proj = _route_project_spec(base_proj, src, fn)
                kwargs: Dict[str, Any] = {
                    "project_id": target_proj,
                    "terms": terms,
                    "branch_name": eff_branch,
                    "limit": max_hits,
                }
                if src is not None and _supports_kwarg(fn, "source_id"):
                    kwargs["source_id"] = src
                hits = fn(**kwargs) or []
                return _tag_graph_items_with_source(hits, src_tag)
            sub = _call_subgraph(store_obj, base_proj, eff_branch, limit=5000, eff_src=src)
            matched, _ = _filter_graph_nodes_and_edges(
                sub.get("nodes") or [], [], query=clean_q, limit=max_hits
            )
            return _tag_graph_items_with_source(matched, src_tag)

        store = _get_store()
        try:
            aggregated = False
            searched_sources: List[str] = []
            if eff_src is not None:
                nodes = _search_one(store, eff_src, limit)
            else:
                nodes = _search_one(store, None, limit)
                if not explicit_default and not nodes:
                    child_sources = _list_registered_child_sources(base_proj)
                    if child_sources:
                        aggregated = True
                        all_hits: List[Dict[str, Any]] = []
                        per_src_limit = max(10, limit)
                        for src_meta in child_sources:
                            sid = str(src_meta.get("source_id") or "").strip()
                            if not sid:
                                continue
                            try:
                                c_hits = _search_one(store, sid, per_src_limit)
                                searched_sources.append(sid)
                                all_hits.extend(c_hits)
                            except Exception as exc:
                                logger.debug("Search skipped child source %s@%s: %s", base_proj, sid, exc)
                        all_hits.sort(
                            key=lambda n: (
                                -float(n.get("_match_score") or 0),
                                len(str(n.get("label") or "")),
                            )
                        )
                        nodes = all_hits[:limit]

            payload: Dict[str, Any] = {
                "project_id": base_proj,
                "branch": eff_branch,
                "source_id": eff_src or ("all" if aggregated else "__default__"),
                "query": clean_q,
                "total": len(nodes),
                "nodes": nodes,
                "results": nodes,
            }
            if aggregated:
                payload["aggregated_sources"] = True
                payload["sources_searched"] = searched_sources
            return payload
        finally:
            store.close()
    except Exception as e:
        logger.error(f"Failed to search graph for {project_id}:{branch}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to search graph: {str(e)}")


_DIFF_BRANCH_SEG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_DIFF_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]*$")


def _validate_diff_branch_name(value: Optional[str], field_name: str = "branch") -> None:
    if value is None:
        return
    raw = str(value)
    if (
        not raw
        or len(raw) > 128
        or ".." in raw
        or "\\" in raw
        or "\x00" in raw
        or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in raw)
        or raw.startswith("/")
        or raw.endswith("/")
        or "//" in raw
    ):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {field_name}: must be a safe branch/ref name without traversal or control characters.",
        )
    segments = raw.split("/")
    if not segments or any(not _DIFF_BRANCH_SEG_RE.match(seg) for seg in segments):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {field_name}: must contain only safe alphanumeric branch segments.",
        )


def _validate_diff_project_id(value: str, field_name: str = "project_id") -> None:
    raw = str(value or "")
    if (
        not raw
        or len(raw) > 128
        or ".." in raw
        or "/" in raw
        or "\\" in raw
        or "\x00" in raw
        or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in raw)
        or not _DIFF_PROJECT_ID_RE.match(raw)
    ):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {field_name}: must be a safe project identifier.",
        )


def _project_exists_for_diff(base_proj: str, store: Any, raw_project_id: Optional[str] = None) -> bool:
    try:
        store_projects = store.list_projects() or []
        for sp in store_projects:
            s = str(sp or "")
            if s == base_proj or s.startswith(f"{base_proj}@") or s.startswith(f"{base_proj}::"):
                return True
    except Exception:
        pass
    try:
        mp = tenant_manager._master_fetchone(
            "SELECT 1 FROM master_projects WHERE project_id = ?",
            (base_proj,),
        )
        if mp is not None:
            return True
    except Exception:
        pass
    try:
        db.connect()
        row = db.fetchone(
            "SELECT 1 FROM projects WHERE id = ? OR id = ?",
            (base_proj, raw_project_id or base_proj),
        )
        if row is not None:
            return True
    except Exception:
        pass
    return False


@router.get("/diff")
async def diff_graph(
    project_id: str,
    branch: Optional[str] = None,
    base_branch: Optional[str] = None,
    target_branch: Optional[str] = None,
    file_filter: Optional[str] = None,
    community: Optional[int] = None,
    source_id: Optional[str] = None,
    request: Request = None,
):
    base_proj, parsed_br, eff_src, _ = _normalize_read_source_spec(
        project_id, branch=branch or "main", source_id=source_id
    )
    _enforce_graph_read_access(request, base_proj)
    _validate_diff_project_id(base_proj, "project_id")
    if branch is not None:
        _validate_diff_branch_name(branch, "branch")
    if base_branch is not None:
        _validate_diff_branch_name(base_branch, "base_branch")
    if target_branch is not None:
        _validate_diff_branch_name(target_branch, "target_branch")
    if parsed_br:
        _validate_diff_branch_name(parsed_br, "branch")
    try:
        store = _get_store()
        try:
            if not _project_exists_for_diff(base_proj, store, raw_project_id=project_id):
                raise HTTPException(
                    status_code=404,
                    detail=f"Project '{base_proj}' not found.",
                )
            effective_base = base_branch or store.root_branch
            if target_branch:
                fn = store.diff_branches
                target_proj = _route_project_spec(base_proj, eff_src, fn)
                kwargs: Dict[str, Any] = {
                    "project_id": target_proj,
                    "base_branch": effective_base,
                    "target_branch": target_branch,
                    "file_filter": file_filter,
                    "community": community,
                }
                if eff_src is not None and _supports_kwarg(fn, "source_id"):
                    kwargs["source_id"] = eff_src
                res = fn(**kwargs)
            else:
                fn = store.diff_branch_vs_root
                target_proj = _route_project_spec(base_proj, eff_src, fn)
                diff_target = branch or target_branch or store.root_branch
                kwargs = {
                    "project_id": target_proj,
                    "branch_name": diff_target,
                    "file_filter": file_filter,
                    "community": community,
                }
                if eff_src is not None and _supports_kwarg(fn, "source_id"):
                    kwargs["source_id"] = eff_src
                res = fn(**kwargs)
        finally:
            store.close()

        if hasattr(res, "to_dict"):
            return res.to_dict()
        elif hasattr(res, "model_dump"):
            return res.model_dump()
        return res
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to compute diff for {project_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to diff graph: {str(e)}")


@router.post("/promote")
async def promote_branch(req: PromoteRequest, request: Request = None):
    _check_read_only()
    try:
        from .auth import _require_capability

        base_proj, eff_branch, eff_source_id = _normalize_graph_route_spec(
            req.project_id,
            branch=req.branch,
            source_id=req.source_id,
        )
        account = _require_capability(
            request,
            min_role="collaborator",
            capability="code:sync",
            project_id=base_proj,
            source_id=eff_source_id,
        )
        if account:
            actor_username = str(account.get("username") or "system")
            actor_role = str(account.get("role") or "collaborator")
            actor_persona = str(account.get("primary_persona") or "developer")
            auth_method = str(account.get("auth_method") or "internal")
        else:
            actor_username = "system"
            actor_role = "system"
            actor_persona = "developer"
            auth_method = "internal"

        store = _get_store()
        try:
            promote_fn = store.promote_branch_to_root
            sig = inspect.signature(promote_fn)
            accepts_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            )
            src_kwargs: Dict[str, Any] = {}
            if eff_source_id is not None and (
                "source_id" in sig.parameters or accepts_kw
            ):
                src_kwargs["source_id"] = eff_source_id

            effective_target = (
                req.target_branch.strip()
                if (req.target_branch and req.target_branch.strip())
                else store.root_branch
            )

            if req.dry_run:
                dry_kwargs: Dict[str, Any] = dict(src_kwargs)
                if "dry_run" in sig.parameters or accepts_kw:
                    dry_kwargs["dry_run"] = True
                res = promote_fn(
                    project_id=base_proj,
                    branch_name=eff_branch,
                    target_branch=req.target_branch,
                    **dry_kwargs,
                )
                if (
                    req.include_documents
                    and not store.is_root_branch(eff_branch)
                    and eff_branch != effective_target
                ):
                    from ...graphify_engine.doc_versioning import promote_branch_documents

                    doc_dry = await promote_branch_documents(
                        project_id=base_proj,
                        source_branch=eff_branch,
                        target_branch=effective_target,
                        source_id=eff_source_id,
                        dry_run=True,
                        actor_username=actor_username,
                        actor_role=actor_role,
                        actor_persona=actor_persona,
                        auth_method=auth_method,
                    )
                    if isinstance(res, dict):
                        res["documents"] = doc_dry
                return res

            if req.include_documents and ("pre_drop_callback" in sig.parameters or accepts_kw):
                from ...graphify_engine.doc_versioning import (
                    promote_branch_documents,
                    rollback_promoted_documents,
                )

                loop = asyncio.get_running_loop()

                def _pre_drop_cb() -> Dict[str, Any]:
                    fut = asyncio.run_coroutine_threadsafe(
                        promote_branch_documents(
                            project_id=base_proj,
                            source_branch=eff_branch,
                            target_branch=effective_target,
                            source_id=eff_source_id,
                            dry_run=False,
                            actor_username=actor_username,
                            actor_role=actor_role,
                            actor_persona=actor_persona,
                            auth_method=auth_method,
                        ),
                        loop,
                    )
                    return fut.result()

                def _rollback_cb(pre_drop_result: Any) -> None:
                    if not isinstance(pre_drop_result, dict):
                        return
                    snapshot = pre_drop_result.get("promotion_snapshot")
                    if not snapshot:
                        return
                    fut = asyncio.run_coroutine_threadsafe(
                        rollback_promoted_documents(snapshot),
                        loop,
                    )
                    fut.result()

                call_kwargs: Dict[str, Any] = dict(src_kwargs)
                call_kwargs["pre_drop_callback"] = _pre_drop_cb
                if "rollback_callback" in sig.parameters or accepts_kw:
                    call_kwargs["rollback_callback"] = _rollback_cb
                if "dry_run" in sig.parameters or accepts_kw:
                    call_kwargs["dry_run"] = False

                def _run_promote() -> Dict[str, Any]:
                    return promote_fn(
                        project_id=base_proj,
                        branch_name=eff_branch,
                        target_branch=req.target_branch,
                        **call_kwargs,
                    )

                res = await asyncio.to_thread(_run_promote)
                if isinstance(res, dict) and isinstance(res.get("pre_drop_result"), dict):
                    doc_summary = {
                        k: v
                        for k, v in res["pre_drop_result"].items()
                        if k != "promotion_snapshot"
                    }
                    res["documents"] = doc_summary
                    res["pre_drop_result"] = doc_summary
            else:
                call_kwargs = dict(src_kwargs)
                if "dry_run" in sig.parameters or accepts_kw:
                    call_kwargs["dry_run"] = False
                res = promote_fn(
                    project_id=base_proj,
                    branch_name=eff_branch,
                    target_branch=req.target_branch,
                    **call_kwargs,
                )

            invalidate_source_query_cache(base_proj, eff_source_id)
            invalidate_query_cache()
            return res
        finally:
            store.close()
    except HTTPException:
        raise
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        correlation_id = uuid.uuid4().hex[:12]
        logger.error(
            f"Failed to promote branch {req.branch} for {req.project_id} "
            f"[correlation_id={correlation_id}]: {e}",
            exc_info=True,
        )
        return JSONResponse(
            status_code=500,
            content={
                "detail": "Branch promotion failed.",
                "correlation_id": correlation_id,
            },
        )


@router.post("/query")
async def query_graph(req: QueryRequest, request: Request = None):
    base_proj, eff_branch, eff_src = _normalize_graph_route_spec(
        req.project_id, branch=req.branch, source_id=req.source_id
    )
    _enforce_graph_read_access(request, base_proj)
    local_path, temp_path = _prepare_local_path(req.local_path, req.local_delta)
    try:
        store = _get_store()
        try:
            resolver = HybridResolver(store=store)
            res = resolver.query(
                project_id=base_proj,
                query_text=req.query,
                branch=eff_branch,
                local_path=local_path,
                mode=req.mode,
                min_confidence=req.min_confidence,
                budget=req.budget,
                source_id=eff_src,
                include_shared_docs=req.include_shared_docs,
                expand_relations=req.expand_relations,
                relation_depth=req.relation_depth,
                relation_types=req.relation_types,
            )
            return res
        finally:
            store.close()
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to execute hybrid query for {req.project_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Hybrid graph query failed: {str(e)}")
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass


@router.post("/hybrid-query")
async def hybrid_query_graph_and_memory(req: HybridQueryRequest, request: Request = None):
    """Combined cross-source Graphify + HSG memory query endpoint."""
    base_proj, eff_branch, eff_src = _normalize_graph_route_spec(
        req.project_id, branch=req.branch, source_id=req.source_id
    )
    _enforce_graph_read_access(request, base_proj)
    local_path, temp_path = _prepare_local_path(req.local_path, req.local_delta)
    try:
        store = _get_store()
        try:
            resolver = HybridResolver(store=store)
            graph_res = resolver.query(
                project_id=base_proj,
                query_text=req.query,
                branch=eff_branch,
                local_path=local_path,
                mode=req.mode,
                min_confidence=req.min_confidence,
                budget=req.budget,
                source_id=eff_src,
                include_shared_docs=req.include_shared_docs,
                expand_relations=req.expand_relations,
                relation_depth=req.relation_depth,
                relation_types=req.relation_types,
            )
        finally:
            store.close()

        memories: List[Dict[str, Any]] = []
        if req.include_memories and int(req.memory_limit or 0) > 0:
            mem_filters = {
                "user_id": base_proj,
                "branch": eff_branch,
                "source_id": eff_src,
                "include_shared_docs": req.include_shared_docs,
                "relation_depth": req.relation_depth if req.expand_relations else 0,
                "relation_types": req.relation_types,
            }
            memories = await hsg_query(req.query, k=int(req.memory_limit), f=mem_filters)

        cross_source_relations = (
            graph_res.get("cross_source_relations")
            if graph_res.get("cross_source_relations") is not None
            else resolve_cross_source_relations_summary(
                base_proj,
                source_id=eff_src,
                branch=eff_branch,
                relation_depth=req.relation_depth,
                relation_types=req.relation_types,
                expand_relations=req.expand_relations,
                include_shared_docs=req.include_shared_docs,
            )
        )
        return {
            "status": "ok",
            "project_id": base_proj,
            "branch": eff_branch,
            "source_id": eff_src,
            "graph": graph_res,
            "matched_nodes": graph_res.get("nodes", []),
            "edges": graph_res.get("edges", []),
            "memories": memories,
            "cross_source_relations": cross_source_relations,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to execute hybrid-query for {req.project_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Hybrid query failed: {str(e)}")
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass


@router.post("/local-diff")
async def local_diff(req: LocalDiffRequest, request: Request = None):
    base_proj, eff_branch, eff_src, _ = _normalize_read_source_spec(
        req.project_id, branch=req.branch, source_id=req.source_id
    )
    _enforce_graph_read_access(request, base_proj)
    local_path, temp_path = _prepare_local_path(req.local_path, req.local_delta)

    try:
        store = _get_store()
        try:
            resolver = HybridResolver(store=store)
            target_proj = f"{base_proj}@{eff_src}" if eff_src else base_proj
            res = resolver.diff_local_vs_remote(
                project_id=target_proj,
                branch=eff_branch,
                local_path=local_path,
                scoped_only=req.scoped_only,
            )
            return res
        finally:
            store.close()
            if temp_path and os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except Exception:
                    pass
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to compute local diff for {req.project_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Local graph diff failed: {str(e)}")


@router.get("/branches")
async def list_branches(project_id: str, source_id: Optional[str] = None, request: Request = None):
    base_proj, _, eff_src, _ = _normalize_read_source_spec(
        project_id, source_id=source_id
    )
    _enforce_graph_read_access(request, base_proj)
    try:
        store = _get_store()
        try:
            fn = store.list_branches
            target_proj = _route_project_spec(base_proj, eff_src, fn)
            if eff_src is not None and _supports_kwarg(fn, "source_id"):
                branches = fn(target_proj, source_id=eff_src)
            else:
                branches = fn(target_proj)
            db_name = next(
                (str(b["db_name"]) for b in branches if isinstance(b, dict) and b.get("db_name")),
                None,
            ) or _resolve_project_db_name(base_proj)
            payload: Dict[str, Any] = {
                "project_id": base_proj if eff_src else project_id,
                "db_name": db_name,
                "branches": branches,
            }
            if eff_src is not None:
                payload["source_id"] = eff_src
            return payload
        finally:
            store.close()
    except Exception as e:
        logger.error(f"Failed to list branches for {project_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to list branches: {str(e)}")


@router.delete("/branches")
async def delete_branch(
    project_id: str = Query(...),
    branch: str = Query(...),
    source_id: Optional[str] = Query(default=None),
    request: Request = None,
):
    _check_read_only()
    from .auth import _require_capability

    base_proj, eff_branch, eff_src, _ = _normalize_read_source_spec(
        project_id, branch=branch, source_id=source_id
    )
    _require_capability(
        request,
        min_role="collaborator",
        capability="graph:build",
        project_id=base_proj,
        source_id=eff_src,
    )
    try:
        store = _get_store()
        try:
            fn = store.delete_branch
            target_proj = _route_project_spec(base_proj, eff_src, fn)
            if eff_src is not None and _supports_kwarg(fn, "source_id"):
                success = fn(target_proj, eff_branch, source_id=eff_src)
            else:
                success = fn(target_proj, eff_branch)
            res: Dict[str, Any] = {
                "status": "deleted" if success else "not_found",
                "project_id": base_proj if eff_src else project_id,
                "branch": eff_branch,
            }
            if eff_src is not None:
                res["source_id"] = eff_src
            return res
        finally:
            store.close()
    except Exception as e:
        logger.error(f"Failed to delete branch {branch} for {project_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to delete branch: {str(e)}")


@router.get("/stats")
async def get_stats(
    project_id: str,
    branch: str = "main",
    source_id: Optional[str] = None,
    request: Request = None,
):
    base_proj, eff_branch, eff_src, explicit_default = _normalize_read_source_spec(
        project_id, branch=branch, source_id=source_id
    )
    _enforce_graph_read_access(request, base_proj)
    try:
        store = _get_store()
        try:
            fn = store.get_stats
            if eff_src is not None:
                target_proj = _route_project_spec(base_proj, eff_src, fn)
                if _supports_kwarg(fn, "source_id"):
                    stats = fn(target_proj, eff_branch, source_id=eff_src)
                else:
                    stats = fn(target_proj, eff_branch)
                if isinstance(stats, dict):
                    stats = dict(stats)
                    stats["project_id"] = base_proj
                    stats["source_id"] = eff_src
                return stats

            stats = fn(base_proj, eff_branch)
            if isinstance(stats, dict):
                stats = dict(stats)
                if not explicit_default and int(stats.get("node_count") or 0) == 0:
                    child_sources = _list_registered_child_sources(base_proj)
                    if child_sources:
                        total_nodes = 0
                        total_edges = 0
                        total_hyperedges = 0
                        breakdown: List[Dict[str, Any]] = []
                        for src_meta in child_sources:
                            sid = str(src_meta.get("source_id") or "").strip()
                            if not sid:
                                continue
                            try:
                                c_target = _route_project_spec(base_proj, sid, fn)
                                if _supports_kwarg(fn, "source_id"):
                                    c_stats = fn(c_target, eff_branch, source_id=sid)
                                else:
                                    c_stats = fn(c_target, eff_branch)
                            except Exception as exc:
                                logger.debug("Stats skipped child source %s@%s: %s", base_proj, sid, exc)
                                c_stats = {}
                            nc = int((c_stats or {}).get("node_count") or 0)
                            ec = int((c_stats or {}).get("edge_count") or 0)
                            hc = int((c_stats or {}).get("hyperedge_count") or 0)
                            total_nodes += nc
                            total_edges += ec
                            total_hyperedges += hc
                            breakdown.append(
                                {
                                    "source_id": sid,
                                    "display_name": str(src_meta.get("display_name") or sid),
                                    "source_type": str(src_meta.get("source_type") or "repo"),
                                    "node_count": nc,
                                    "edge_count": ec,
                                    "hyperedge_count": hc,
                                }
                            )
                        stats["node_count"] = total_nodes
                        stats["edge_count"] = total_edges
                        stats["hyperedge_count"] = total_hyperedges
                        stats["source_id"] = "all"
                        stats["aggregated_sources"] = True
                        stats["sources_breakdown"] = breakdown
            return stats
        finally:
            store.close()
    except Exception as e:
        logger.error(f"Failed to get stats for {project_id}:{branch}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to get stats: {str(e)}")


async def collect_hardware_status(
    ocr_device: Optional[str] = None,
    graphify_device: Optional[str] = None,
    semantic_engine: Optional[str] = None,
) -> Dict[str, Any]:
    """Collect unified hardware, OCR, Graphify GPU/CPU, and Local AI readiness status."""
    from ...graphify_engine.gpu_accelerator import GraphGPUAccelerator
    from ...ocr_runtime import ComputeDeviceManager, UnifiedOCREngine

    ocr_engine = UnifiedOCREngine()
    ocr_status = ocr_engine.get_full_status()
    if inspect.isawaitable(ocr_status):
        ocr_status = await ocr_status

    if ocr_device is not None and isinstance(ocr_status, dict):
        cfg = ocr_status.get("config")
        selected_ocr_engine = str((cfg or {}).get("ocr_engine") or "auto")
        ocr_status = dict(ocr_status)
        ocr_status["resolved_device"] = ComputeDeviceManager.resolve_device(
            requested=ocr_device,
            engine=selected_ocr_engine,
            hardware=ocr_status.get("hardware"),
        )
        if isinstance(cfg, dict):
            ocr_status["config"] = {**cfg, "ocr_device": ocr_device}

    graphify_status = GraphGPUAccelerator.get_status()
    if inspect.isawaitable(graphify_status):
        graphify_status = await graphify_status

    if isinstance(graphify_status, dict) and (
        graphify_device is not None or semantic_engine is not None
    ):
        graphify_status = dict(graphify_status)
        cfg = dict(graphify_status.get("config") or {})
        if graphify_device is not None:
            graphify_status["resolved_backend"] = GraphGPUAccelerator.resolve_compute_backend(
                device=graphify_device
            )
            cfg["graphify_device"] = graphify_device
        if semantic_engine is not None:
            cfg["graphify_semantic_engine"] = semantic_engine
        graphify_status["config"] = cfg

    return {
        "status": "ok",
        "ocr": ocr_status,
        "graphify": graphify_status,
    }


@router.get("/hardware")
async def get_graphify_hardware(
    ocr_device: Optional[str] = Query(default=None),
    graphify_device: Optional[str] = Query(default=None),
    semantic_engine: Optional[str] = Query(default=None),
):
    """Report OCR and Graphify GPU/MPS/CUDA/CPU hardware and Local AI readiness."""
    try:
        return await collect_hardware_status(
            ocr_device=ocr_device,
            graphify_device=graphify_device,
            semantic_engine=semantic_engine,
        )
    except Exception as e:
        logger.error(f"Failed to inspect hardware status: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to inspect hardware status: {str(e)}")


# ---------------------------------------------------------------------------
# Phase 1: Live Graph Builder, Server Workspace Browser & SSE Build Jobs
# ---------------------------------------------------------------------------

_GRAPH_BUILDER_ALLOWED_PRESETS = frozenset({"admin", "pm", "tech_lead"})
_GRAPH_BUILDER_DISALLOWED_PRESETS = frozenset(
    {"developer", "dev_fe", "dev_be", "ba", "qc", "trainee", "auditor", "client"}
)
_QUERY_TOKEN_PARAMS = ("token", "access_token", "api_key")
_BUILD_SOURCE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_VALID_BUILD_MODES = frozenset({"full", "delta", "git_dirty"})


class WorkspacePreviewRequest(BaseModel):
    root_id: str = "primary"
    rel_path: str = ""
    project_id: Optional[str] = None
    include_docs: bool = True
    auto_split_docs: bool = True


class BuildJobBatchItem(BaseModel):
    source_id: str
    root_id: str = "primary"
    rel_path: str = ""
    branch: str = "main"
    mode: str = "full"
    auto_split_docs: bool = True
    auto_link_sources: bool = True
    cluster_communities: bool = False
    cluster: Optional[bool] = None
    target_update: bool = True


class BuildJobCreateRequest(BaseModel):
    project_id: str
    source_id: Optional[str] = None
    root_id: str = "primary"
    rel_path: str = ""
    branch: str = "main"
    mode: str = "full"
    auto_split_docs: bool = True
    auto_link_sources: bool = True
    cluster_communities: bool = False
    cluster: Optional[bool] = None
    target_update: bool = True
    items: Optional[List[BuildJobBatchItem]] = None


class CancelBuildJobRequest(BaseModel):
    reason: str = ""


def _reject_query_token_params(request: Optional[Request]) -> None:
    """Enforce INV-WF-12: reject bearer/API tokens passed in URL query string."""
    if request is None:
        return
    if any(param in request.query_params for param in _QUERY_TOKEN_PARAMS):
        raise HTTPException(
            status_code=400,
            detail={
                "error": "query_token_forbidden",
                "message": "Use Authorization header instead of query token.",
            },
        )


def _is_client_portal_account(account: Dict[str, Any]) -> bool:
    role = str(account.get("role") or "").strip().lower()
    if role == "admin":
        return False
    caps = {str(c).strip() for c in (account.get("capabilities") or ())}
    persona = str(account.get("primary_persona") or "").strip().lower()
    preset = str(account.get("role_preset") or "").strip().lower()
    return "portal:only" in caps or persona == "client" or preset == "client"


def _authenticate_header_or_cookie(request: Optional[Request]) -> Dict[str, Any]:
    """Authenticate caller without enforcing project_id (for job_id-addressed routes)."""
    from .auth import _resolve_token, ensure_auth_schema, extract_bearer_token

    ensure_auth_schema()
    token = extract_bearer_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")
    account = _resolve_token(token, allow_suspended=True, touch_timestamps=True)
    if not account or account.get("status") == "disabled":
        raise HTTPException(status_code=401, detail="Invalid or expired token.")
    if account.get("status") == "suspended":
        raise HTTPException(status_code=403, detail="Account is suspended.")
    return account


def _require_graph_builder(
    request: Optional[Request],
    project_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Require authenticated admin/pm/tech_lead (or explicit graph:build) scoped to project_id."""
    from .auth import _ROLE_RANK, _record_capability_denial, _require_capability

    eff_project = project_id.strip() if isinstance(project_id, str) and project_id.strip() else None
    account = _require_capability(
        request,
        min_role="collaborator",
        capability="graph:build",
        project_id=eff_project,
        require_auth=True,
    )
    if account is None:
        raise HTTPException(status_code=401, detail="Authentication required.")

    role = str(
        account.get("effective_project_role") or account.get("role") or "reader"
    ).strip().lower()
    raw_caps = account.get("effective_project_capabilities")
    if raw_caps is None:
        raw_caps = account.get("capabilities") or ()
    caps = {str(c).strip() for c in raw_caps}
    preset = str(account.get("role_preset") or "").strip().lower()
    persona = str(account.get("primary_persona") or "").strip().lower()
    membership_role = str(account.get("project_membership_role") or "").strip().lower()

    if _is_client_portal_account(account):
        detail = "Permission denied: Client portal-only accounts cannot build graphs."
        _record_capability_denial(
            account,
            request,
            project_id=eff_project,
            source_id=None,
            reason="client_portal_blocked",
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)

    has_explicit_cap = "graph:build" in caps
    is_allowed_preset = (
        role == "admin"
        or membership_role == "lead"
        or preset in _GRAPH_BUILDER_ALLOWED_PRESETS
        or (not preset and persona in _GRAPH_BUILDER_ALLOWED_PRESETS)
    )
    if (
        membership_role in ("kb_reader", "doc_reader")
        or _ROLE_RANK.get(role, 0) < _ROLE_RANK.get("collaborator", 2)
        or (role != "admin" and not has_explicit_cap)
        or (
            role != "admin"
            and membership_role != "lead"
            and (preset in _GRAPH_BUILDER_DISALLOWED_PRESETS or not is_allowed_preset)
        )
    ):
        reason = (
            f"{membership_role}_restricted"
            if membership_role in ("kb_reader", "doc_reader")
            else "missing_graph_build_role"
        )
        detail = "Permission denied: Requires admin, pm, or tech_lead role with 'graph:build' capability."
        _record_capability_denial(
            account,
            request,
            project_id=eff_project,
            source_id=None,
            reason=reason,
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)

    return account


def _require_graph_viewer(
    request: Optional[Request],
    project_id: str,
) -> Dict[str, Any]:
    """Require authenticated internal member authorized to read the given project_id."""
    from .auth import _record_capability_denial, _require_capability

    eff_project = str(project_id or "").strip()
    account = _require_capability(
        request,
        min_role="reader",
        project_id=eff_project,
        require_auth=True,
    )
    if account is None:
        raise HTTPException(status_code=401, detail="Authentication required.")

    if _is_client_portal_account(account):
        detail = "Permission denied: Client portal-only accounts cannot access graph build jobs."
        _record_capability_denial(
            account,
            request,
            project_id=eff_project,
            source_id=None,
            reason="client_portal_blocked",
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)

    eff_role = str(
        account.get("effective_project_role") or account.get("role") or ""
    ).strip().lower()
    membership_role = str(account.get("project_membership_role") or "").strip().lower()
    if eff_role != "admin" and membership_role in ("kb_reader", "doc_reader"):
        reason = f"{membership_role}_restricted"
        detail = f"{reason}: Graph build jobs are disabled for {membership_role} membership."
        _record_capability_denial(
            account,
            request,
            project_id=eff_project,
            source_id=None,
            reason=reason,
            detail=detail,
        )
        raise HTTPException(status_code=403, detail=detail)

    return account


def _actor_fields(account: Dict[str, Any]) -> Tuple[str, str, str]:
    actor_username = str(account.get("username") or "system")
    actor_role = str(account.get("role") or "collaborator")
    actor_persona = str(account.get("active_persona") or account.get("primary_persona") or "developer")
    return actor_username, actor_role, actor_persona


def _map_workspace_error(exc: Exception, *, is_admin: bool = False) -> HTTPException:
    # INV-JAIL-01: 503 workspace_root_unconfigured ALWAYS precedes 403 binding/escape checks.
    if isinstance(exc, WorkspaceRootUnconfiguredError):
        return HTTPException(
            status_code=503,
            detail={
                "error": "workspace_root_unconfigured",
                "message": str(exc) or "PB_PROJECT_WORKSPACE_ROOT is not configured on this server.",
            },
        )
    if isinstance(exc, ProjectWorkspaceNotBoundError):
        return HTTPException(
            status_code=403,
            detail={
                "error": "project_workspace_not_bound",
                "message": str(exc) or "Project workspace is not bound.",
            },
        )
    if isinstance(exc, WorkspacePathError):
        status = (
            403
            if exc.code in ("symlink_escape_blocked", "path_outside_root", "project_workspace_not_bound")
            or (exc.code == "unknown_root" and not is_admin)
            else 400
        )
        return HTTPException(
            status_code=status,
            detail={
                "error": exc.code,
                "message": str(exc),
            },
        )
    return HTTPException(status_code=400, detail={"error": "invalid_request", "message": str(exc)})


def _normalize_build_mode(raw_mode: Optional[str]) -> str:
    mode = str(raw_mode or "full").strip().lower()
    if mode == "incremental":
        return "delta"
    if mode not in _VALID_BUILD_MODES:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_mode",
                "message": f"Unsupported build mode '{mode}'. Expected one of: full, delta, git_dirty.",
            },
        )
    return mode


def _validate_build_source_id(raw_source_id: Optional[str]) -> str:
    cleaned = str(raw_source_id or "").strip()
    if not cleaned:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_source_id", "message": "source_id is required."},
        )
    if cleaned == "__default__":
        return cleaned
    if not _BUILD_SOURCE_ID_RE.match(cleaned):
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_source_id",
                "message": "source_id must match ^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$.",
            },
        )
    return cleaned


@router.get("/workspace-roots")
async def list_workspace_roots(
    request: Request,
    project_id: Optional[str] = Query(default=None),
):
    """List vetted server-side workspace root aliases (never leaks raw OS paths)."""
    from .auth import is_admin_account

    base_proj = ""
    if project_id and project_id.strip():
        base_proj, _, _ = _normalize_graph_route_spec(project_id)
    account = _require_graph_builder(request, base_proj or None)
    caller_is_admin = is_admin_account(account)
    try:
        roots = await asyncio.to_thread(
            get_project_scoped_roots,
            base_proj,
            is_admin=caller_is_admin,
            scope_kind="source",
            include_all_for_admin=caller_is_admin,
        )
    except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
        raise _map_workspace_error(exc, is_admin=caller_is_admin)
    server_mode = str(pb_getenv("PB_SERVER_MODE") or "standard").strip().lower() or "standard"
    engagement_name = str(pb_getenv("PB_ENGAGEMENT_NAME") or "").strip()
    return {
        "roots": [
            {
                "root_id": r.root_id,
                "label": r.label,
                "is_primary": r.is_primary,
                "available": True,
            }
            for r in roots
        ],
        "server_mode": server_mode,
        "engagement_name": engagement_name,
    }


@router.get("/workspace-browse")
async def browse_workspace(
    request: Request,
    root_id: str = Query(default="primary"),
    rel_path: Optional[str] = Query(default=None),
    path: Optional[str] = Query(default=None),
    project_id: str = Query(default="default"),
    branch: str = Query(default="main"),
):
    """Browse immediate safe child directories under the project-jailed source root."""
    from .auth import is_admin_account

    base_proj, _, _ = _normalize_graph_route_spec(project_id)
    account = _require_graph_builder(request, base_proj)
    caller_is_admin = is_admin_account(account)
    eff_rel = rel_path if rel_path is not None else (path or "")
    try:
        return await asyncio.to_thread(
            browse_project_directory,
            project_id=base_proj,
            root_id=root_id,
            rel_path=eff_rel,
            branch=branch,
            is_admin=caller_is_admin,
            scope_kind="source",
        )
    except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
        raise _map_workspace_error(exc, is_admin=caller_is_admin)


@router.post("/workspace-preview")
async def preview_workspace(req: WorkspacePreviewRequest, request: Request):
    """Run a fast fail-closed dry-run scan on a candidate server directory."""
    from .auth import is_admin_account

    base_proj = _normalize_graph_route_spec(req.project_id)[0] if (req.project_id and req.project_id.strip()) else ""
    account = _require_graph_builder(request, base_proj or None)
    caller_is_admin = is_admin_account(account)
    try:
        return await asyncio.to_thread(
            preview_project_directory,
            project_id=base_proj,
            root_id=req.root_id,
            rel_path=req.rel_path,
            is_admin=caller_is_admin,
            scope_kind="source",
            include_docs=req.include_docs,
            auto_split_docs=req.auto_split_docs,
        )
    except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
        raise _map_workspace_error(exc, is_admin=caller_is_admin)


@router.post("/build-jobs", status_code=202)
async def create_build_job(req: BuildJobCreateRequest, request: Request):
    """Enqueue a single or multi-repo batch (1..20) async CodeGraph build job."""
    from .auth import is_admin_account

    account = _require_graph_builder(request, req.project_id)
    _check_read_only()

    caller_is_admin = is_admin_account(account)
    base_proj, _, _ = _normalize_graph_route_spec(req.project_id)
    actor_username, actor_role, actor_persona = _actor_fields(account)
    runner = get_build_runner()

    if req.items is not None:
        if len(req.items) < 1 or len(req.items) > 20:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_batch_size",
                    "message": "Batch items must contain between 1 and 20 repositories.",
                },
            )
        normalized_items: List[Dict[str, Any]] = []
        for item in req.items:
            eff_source = _validate_build_source_id(item.source_id)
            eff_mode = _normalize_build_mode(item.mode)
            eff_cluster = bool(
                item.cluster_communities if item.cluster is None else (item.cluster_communities or item.cluster)
            )
            normalized_items.append(
                {
                    "source_id": eff_source,
                    "root_id": item.root_id,
                    "rel_path": item.rel_path,
                    "branch": (item.branch or "main").strip() or "main",
                    "mode": eff_mode,
                    "auto_split_docs": bool(item.auto_split_docs),
                    "auto_link_sources": bool(item.auto_link_sources),
                    "cluster_communities": eff_cluster,
                    "target_update": bool(item.target_update),
                }
            )
        try:
            batch_res = await runner.submit_batch(
                project_id=base_proj,
                items=normalized_items,
                actor_username=actor_username,
                actor_role=actor_role,
                actor_persona=actor_persona,
                is_admin=caller_is_admin,
                target_update=bool(req.target_update),
            )
            return JSONResponse(status_code=202, content=batch_res)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_request", "message": str(exc)},
            )

    eff_source = _validate_build_source_id(req.source_id)
    eff_mode = _normalize_build_mode(req.mode)
    eff_cluster = bool(
        req.cluster_communities if req.cluster is None else (req.cluster_communities or req.cluster)
    )
    eff_branch = (req.branch or "main").strip() or "main"

    try:
        job = await runner.submit_job(
            project_id=base_proj,
            source_id=eff_source,
            root_id=req.root_id,
            rel_path=req.rel_path,
            branch=eff_branch,
            mode=eff_mode,
            auto_split_docs=bool(req.auto_split_docs),
            auto_link_sources=bool(req.auto_link_sources),
            cluster_communities=eff_cluster,
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            is_admin=caller_is_admin,
            target_update=bool(req.target_update),
        )
        return JSONResponse(status_code=202, content=job)
    except (WorkspaceRootUnconfiguredError, WorkspacePathError) as exc:
        raise _map_workspace_error(exc, is_admin=caller_is_admin)
    except BuildLockConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "build_lock_conflict",
                "active_job_id": exc.active_job_id,
                "message": str(exc),
            },
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_request", "message": str(exc)},
        )


@router.get("/build-jobs")
async def list_build_jobs(
    request: Request,
    project_id: str = Query(...),
    source_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
):
    """List recent graph build jobs for a project (read-only for authorized project members)."""
    from .auth import is_admin_account

    viewer_acct = _require_graph_viewer(request, project_id)
    base_proj, _, _ = _normalize_graph_route_spec(project_id)
    runner = get_build_runner()
    jobs = await asyncio.to_thread(
        runner.list_jobs,
        project_id=base_proj,
        source_id=source_id,
        status=status,
        limit=limit,
        is_admin=is_admin_account(viewer_acct),
    )
    return {"jobs": jobs, "project_id": base_proj}


@router.get("/build-jobs/{job_id}")
async def get_build_job(job_id: str, request: Request):
    """Fetch full status metadata for a single build job."""
    from .auth import is_admin_account

    account = _authenticate_header_or_cookie(request)
    if _is_client_portal_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot access graph build jobs.",
        )
    runner = get_build_runner()
    job = await asyncio.to_thread(runner.get_job, job_id)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "build_job_not_found", "message": f"Build job not found: {job_id}"},
        )
    viewer_acct = _require_graph_viewer(request, job["project_id"])
    return redact_job_rel_path_for_caller(
        job,
        job["project_id"],
        is_admin=is_admin_account(viewer_acct),
    )


@router.get("/build-jobs/{job_id}/stream")
async def stream_build_job(job_id: str, request: Request):
    """Stream live build progress & incremental preview snapshots via SSE (header auth only)."""
    _reject_query_token_params(request)
    account = _authenticate_header_or_cookie(request)
    if _is_client_portal_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot access graph build streams.",
        )
    runner = get_build_runner()
    job = await asyncio.to_thread(runner.get_job, job_id)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "build_job_not_found", "message": f"Build job not found: {job_id}"},
        )
    _require_graph_viewer(request, job["project_id"])

    raw_last_id = (request.headers.get("Last-Event-ID") or "").strip()
    last_seq = 0
    if raw_last_id:
        try:
            last_seq = max(0, int(raw_last_id))
        except ValueError:
            last_seq = 0

    return StreamingResponse(
        runner.subscribe(job_id, last_event_id=last_seq),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.post("/build-jobs/{job_id}/cancel")
async def cancel_build_job(
    job_id: str,
    request: Request,
    req: Optional[CancelBuildJobRequest] = None,
):
    """Cooperatively cancel a queued or running graph build job."""
    account = _authenticate_header_or_cookie(request)
    if _is_client_portal_account(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot cancel graph build jobs.",
        )
    runner = get_build_runner()
    job = await asyncio.to_thread(runner.get_job, job_id)
    if job is None:
        role = str(account.get("role") or "reader").strip().lower()
        caps = {str(c).strip() for c in (account.get("capabilities") or ())}
        preset = str(account.get("role_preset") or "").strip().lower()
        persona = str(account.get("primary_persona") or "").strip().lower()
        is_allowed_preset = (
            role == "admin"
            or preset in _GRAPH_BUILDER_ALLOWED_PRESETS
            or (not preset and persona in _GRAPH_BUILDER_ALLOWED_PRESETS)
        )
        if (
            role != "admin"
            and (
                "graph:build" not in caps
                or preset in _GRAPH_BUILDER_DISALLOWED_PRESETS
                or not is_allowed_preset
            )
        ):
            raise HTTPException(
                status_code=403,
                detail="Permission denied: Requires admin, pm, or tech_lead role with 'graph:build' capability.",
            )
        raise HTTPException(
            status_code=404,
            detail={"error": "build_job_not_found", "message": f"Build job not found: {job_id}"},
        )
    builder_acct = _require_graph_builder(request, job["project_id"])
    _check_read_only()

    actor_username, _, _ = _actor_fields(builder_acct)
    reason = req.reason if req is not None else ""
    try:
        return await runner.cancel_job(
            job_id,
            project_id=job["project_id"],
            actor_username=actor_username,
            reason=reason,
        )
    except BuildJobNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail={"error": "build_job_not_found", "message": str(exc)},
        )
    except BuildJobForbiddenError as exc:
        raise HTTPException(
            status_code=403,
            detail={"error": "build_job_forbidden", "message": str(exc)},
        )
    except BuildJobAlreadyTerminalError as exc:
        raise HTTPException(
            status_code=409,
            detail={"error": "build_job_already_terminal", "message": str(exc)},
        )
