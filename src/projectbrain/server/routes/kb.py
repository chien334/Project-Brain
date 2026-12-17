"""Knowledge Base REST API Routes for Unified Code-Doc Knowledge Base Engine.

Provides endpoints for complete KB synthesis (/kb/build), cross-layer traceability (/kb/trace),
repository-wide coverage analytics (/kb/coverage), and multimodal artifact exports (/kb/export).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ...graphify_engine.doc_synthesizer import ProjectDocSynthesizer
from ...graphify_engine.kb_linker import UnifiedKBBuilder
from ...graphify_engine.store import GraphStore, get_graph_store
from ...graphify_engine.v31_contracts import get_audit_hook
from ..security_guards import (
    resolve_project_jailed_path,
    sanitize_download_filename,
    sanitize_project_slug,
)
from . import auth

logger = logging.getLogger("server.routes.kb")

router = APIRouter(prefix="/kb", tags=["kb"])

_ALLOWED_EXPORT_EXTENSIONS: frozenset[str] = frozenset({".docx", ".xlsx", ".pptx", ".md"})
_EXPORT_MEDIA_TYPES: Dict[str, str] = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".md": "text/markdown; charset=utf-8",
}


def _get_store() -> GraphStore:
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


def _get_db_path() -> Optional[str]:
    """Retrieve raw database path for SQLite isolation."""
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
    return db_path


def _check_read_only() -> None:
    """Raise 403 Forbidden if server is configured in Read-Only mode."""
    if (
        os.getenv("PB_READ_ONLY", "false").lower() in ("true", "1", "yes")
        or os.getenv("OM_READ_ONLY", "false").lower() in ("true", "1", "yes")
    ):
        raise HTTPException(
            status_code=403,
            detail="Operation not permitted: Server is running in Read-Only mode.",
        )


def _validate_safe_path(
    path_str: Optional[str],
    field_name: str = "workspace_path",
    allow_none: bool = False,
) -> Optional[Path]:
    """Validate that path resolves strictly inside workspace root (cwd) to prevent path traversal (SEC-02)."""
    if path_str is None:
        if allow_none:
            return None
        return Path.cwd().resolve()

    clean_str = str(path_str).strip()
    if clean_str in ("", "."):
        return Path.cwd().resolve()

    try:
        resolved = Path(clean_str).resolve()
        cwd = Path.cwd().resolve()
        resolved.relative_to(cwd)
        return resolved
    except Exception:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid or out-of-workspace {field_name}: path traversal detected",
        )


def _is_portal_only(account: Optional[Dict[str, Any]]) -> bool:
    if not account:
        return False
    role = str(account.get("role") or "").strip().lower()
    if role == "admin":
        return False
    caps = set(account.get("capabilities") or ())
    persona = str(account.get("primary_persona") or "").strip().lower()
    return ("portal:only" in caps) or (persona == "client")


def _authorize_kb(
    request: Optional[Request],
    *,
    min_role: str = "reader",
    capability: Optional[str] = None,
    project_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    account = auth._require_capability(
        request,
        min_role=min_role,
        capability=capability,
        project_id=project_id,
    )
    if _is_portal_only(account):
        raise HTTPException(
            status_code=403,
            detail="Permission denied: Client portal-only accounts cannot access internal KB exports.",
        )
    return account


def _resolve_kb_exports_dir(workspace_root: Path, project_id: str) -> Tuple[str, Path]:
    """Resolve `docs/kb/<sanitized_project_id>/exports` strictly inside the project jail."""
    slug = sanitize_project_slug(project_id)
    kb_base = workspace_root / "docs" / "kb"
    exports_dir = resolve_project_jailed_path(
        kb_base,
        project_id,
        "exports",
        allow_subdirs=False,
    )
    return slug, exports_dir


def _resolve_kb_export_file(workspace_root: Path, project_id: str, filename: str) -> Path:
    """Resolve a strict basename inside `docs/kb/<sanitized_project_id>/exports`."""
    if not isinstance(filename, str) or not filename.strip():
        raise HTTPException(status_code=400, detail="filename is required")
    clean_name = filename.strip()
    if clean_name.startswith("."):
        raise HTTPException(status_code=400, detail="Dotfiles are not permitted in KB exports")

    slug, _ = _resolve_kb_exports_dir(workspace_root, project_id)
    kb_project_root = workspace_root / "docs" / "kb" / slug
    target = resolve_project_jailed_path(
        kb_project_root,
        "exports",
        clean_name,
        allow_subdirs=False,
    )
    if target.suffix.lower() not in _ALLOWED_EXPORT_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported KB export extension '{target.suffix or '(none)'}'",
        )
    if not target.exists() or not target.is_file() or target.is_symlink():
        raise HTTPException(status_code=404, detail=f"Export file '{clean_name}' not found")
    return target


class KBBuildRequest(BaseModel):
    project_id: str = "project-brain"
    branch: str = "main"
    workspace_path: str = "."
    persist_memory: bool = True
    output_dir: Optional[str] = None
    generate_office_exports: bool = True
    device: Optional[str] = None
    workers: Optional[int] = None
    semantic_engine: Optional[str] = None
    ocr_engine: Optional[str] = None
    ocr_device: Optional[str] = None


class KBExportRequest(BaseModel):
    project_id: str = "project-brain"
    branch: str = "main"
    workspace_path: str = "."
    output_dir: Optional[str] = None
    formats: List[str] = Field(default_factory=lambda: ["wiki", "docx", "xlsx", "pptx"])


@router.post("/build")
async def build_kb(req: KBBuildRequest):
    """Trigger full end-to-end Knowledge Base synthesis, chunking, linking, and HSG memory ingestion."""
    _check_read_only()
    resolved_workspace = _validate_safe_path(req.workspace_path, "workspace_path")
    resolved_output = _validate_safe_path(req.output_dir, "output_dir", allow_none=True)

    store = _get_store()
    db_path = _get_db_path()
    try:
        eff_device = req.device or "auto"
        eff_ocr_device = req.ocr_device or "auto"
        eff_ocr_engine = req.ocr_engine or "auto"
        eff_semantic_engine = req.semantic_engine or "auto"
        builder = UnifiedKBBuilder(
            workspace_path=resolved_workspace,
            device=eff_device,
            ocr_device=eff_ocr_device,
            ocr_engine=eff_ocr_engine,
        )
        res = await builder.build_unified_kb(
            project_id=req.project_id,
            branch=req.branch,
            persist_memory=req.persist_memory,
            output_dir=str(resolved_output) if resolved_output else None,
            generate_office_exports=req.generate_office_exports,
            store=store,
            db_path=db_path,
            device=eff_device,
            ocr_device=eff_ocr_device,
            ocr_engine=eff_ocr_engine,
            workers=req.workers,
            semantic_engine=eff_semantic_engine,
        )
        return res
    finally:
        store.close()


@router.get("/trace")
async def trace_code_and_docs(
    project_id: str = "project-brain",
    target: str = Query(..., description="Target symbol name, route, file path, or doc heading"),
    branch: str = "main",
    workspace_path: str = ".",
):
    """Inspect cross-layer traceability connecting AST code nodes, documentation chunks, and verified tests."""
    resolved_workspace = _validate_safe_path(workspace_path, "workspace_path")
    store = _get_store()
    try:
        builder = UnifiedKBBuilder(workspace_path=resolved_workspace)
        builder.store = store
        res = builder.trace_code_and_docs(
            project_id=project_id,
            target=target,
            branch=branch,
        )
        return res.model_dump()
    finally:
        store.close()


@router.get("/coverage")
async def get_kb_coverage(
    project_id: str = "project-brain",
    branch: str = "main",
    workspace_path: str = ".",
):
    """Fetch repository-wide documentation and test coverage metrics, gap statistics, and drift alerts."""
    resolved_workspace = _validate_safe_path(workspace_path, "workspace_path")
    store = _get_store()
    try:
        builder = UnifiedKBBuilder(workspace_path=resolved_workspace)
        builder.store = store
        res = builder.get_kb_coverage_report(
            project_id=project_id,
            branch=branch,
        )
        return res.model_dump()
    finally:
        store.close()


@router.post("/export")
async def export_kb_artifacts(req: KBExportRequest, request: Request = None):
    """Generate on-demand Markdown Wiki and multimodal Office suite artifacts from current GraphStore."""
    _check_read_only()
    _authorize_kb(request, min_role="collaborator", project_id=req.project_id)
    resolved_workspace = _validate_safe_path(req.workspace_path, "workspace_path")

    if req.output_dir is not None and str(req.output_dir).strip() != "":
        resolved_output = _validate_safe_path(req.output_dir, "output_dir")
        wiki_dir = resolved_output / "wiki" if "wiki" not in resolved_output.parts else resolved_output
        exports_dir = resolved_output / "exports" if "exports" not in resolved_output.parts else resolved_output
    else:
        slug, exports_dir = _resolve_kb_exports_dir(resolved_workspace, req.project_id)
        kb_base = resolved_workspace / "docs" / "kb"
        wiki_dir = resolve_project_jailed_path(
            kb_base,
            req.project_id,
            "wiki",
            allow_subdirs=False,
        )
        resolved_output = (kb_base / slug).resolve()

    store = _get_store()
    try:
        subgraph = store.get_resolved_subgraph(req.project_id, req.branch, limit=100000)
    finally:
        store.close()

    synthesizer = ProjectDocSynthesizer(workspace_path=resolved_workspace)
    resolved_output.mkdir(parents=True, exist_ok=True)

    artifacts: List[Dict[str, Any]] = []
    target_formats = [f.lower().strip() for f in req.formats] if req.formats else ["wiki", "docx", "xlsx", "pptx"]

    cross_source_relations: Optional[List[Dict[str, Any]]] = None
    try:
        from ...core.tenant_manager import tenant_manager
        if getattr(tenant_manager, "_master_db", None) is not None:
            raw_rels = tenant_manager.list_cross_source_relations(req.project_id)
            cross_source_relations = [r for r in raw_rels if r.get("status") != "rejected"]
    except Exception as exc:
        logger.debug("Cross-source relations lookup skipped in /kb/export for %s: %s", req.project_id, exc)

    if "wiki" in target_formats:
        wiki_pages = synthesizer.synthesize_wiki(
            subgraph,
            output_dir=wiki_dir,
            cross_source_relations=cross_source_relations,
        )
        artifacts.append({"format": "wiki", "count": len(wiki_pages), "dir": str(wiki_dir)})

    if "docx" in target_formats:
        exports_dir.mkdir(parents=True, exist_ok=True)
        docx_file = exports_dir / "ProjectBrain_Architecture_Spec.docx"
        r = synthesizer.export_docx_specification(subgraph, output_path=docx_file)
        artifacts.append(r.model_dump())

    if "xlsx" in target_formats:
        exports_dir.mkdir(parents=True, exist_ok=True)
        xlsx_file = exports_dir / "ProjectBrain_Traceability_Matrix.xlsx"
        linker_index = {
            "links": [
                e
                for e in subgraph.get("edges", [])
                if e.get("relation")
                in (
                    "documents_symbol",
                    "documented_in",
                    "conceptually_related_to",
                    "verifies_symbol",
                    "verifies_requirement",
                    "specifies_endpoint",
                )
            ],
            "chunks": [n for n in subgraph.get("nodes", []) if n.get("file_type") == "document"],
            "coverage": {},
        }
        r = synthesizer.export_xlsx_traceability_matrix(subgraph, output_path=xlsx_file, linker_index=linker_index)
        artifacts.append(r.model_dump())

    if "pptx" in target_formats:
        exports_dir.mkdir(parents=True, exist_ok=True)
        pptx_file = exports_dir / "ProjectBrain_Architecture_Deck.pptx"
        r = synthesizer.export_pptx_architecture_deck(subgraph, output_path=pptx_file)
        artifacts.append(r.model_dump())

    return {
        "status": "success",
        "project_id": req.project_id,
        "branch": req.branch,
        "output_dir": str(resolved_output),
        "exports_dir": str(exports_dir),
        "formats": target_formats,
        "artifacts": artifacts,
    }


@router.get("/exports/list")
async def list_kb_exports(
    project_id: str = Query(..., description="Project identifier"),
    workspace_path: str = Query(default="."),
    request: Request = None,
):
    """List downloadable KB export artifacts strictly inside `docs/kb/<sanitized_project_id>/exports`."""
    _authorize_kb(request, min_role="reader", project_id=project_id)
    resolved_workspace = _validate_safe_path(workspace_path, "workspace_path")
    slug, exports_dir = _resolve_kb_exports_dir(resolved_workspace, project_id)

    files: List[Dict[str, Any]] = []
    if exports_dir.exists() and exports_dir.is_dir():
        for entry in sorted(exports_dir.iterdir(), key=lambda p: p.name):
            if entry.is_symlink() or not entry.is_file():
                continue
            if entry.name.startswith("."):
                continue
            ext = entry.suffix.lower()
            if ext not in _ALLOWED_EXPORT_EXTENSIONS:
                continue
            stat_res = entry.stat()
            files.append(
                {
                    "filename": entry.name,
                    "extension": ext,
                    "size_bytes": int(stat_res.st_size),
                    "modified_at": int(stat_res.st_mtime * 1000),
                }
            )

    return {
        "project_id": project_id,
        "sanitized_project_id": slug,
        "exports_dir": f"docs/kb/{slug}/exports",
        "files": files,
        "exports": files,
        "total": len(files),
    }


@router.get("/exports/download")
async def download_kb_export(
    project_id: str = Query(..., description="Project identifier"),
    filename: str = Query(..., description="Strict basename inside project exports directory"),
    workspace_path: str = Query(default="."),
    request: Request = None,
):
    """Download a project-jailed KB export artifact with safe Content-Disposition and CSP sandbox headers."""
    account = _authorize_kb(request, min_role="reader", project_id=project_id)
    resolved_workspace = _validate_safe_path(workspace_path, "workspace_path")
    target = _resolve_kb_export_file(resolved_workspace, project_id, filename)

    ext = target.suffix.lower()
    media_type = _EXPORT_MEDIA_TYPES.get(ext, "application/octet-stream")
    safe_name = sanitize_download_filename(target.name)

    try:
        hook = get_audit_hook()
        if hook is not None:
            hook.record_audit(
                project_id=project_id,
                entity_type="export",
                entity_key=safe_name,
                action="download_kb_export",
                actor_username=(account or {}).get("username") or "system",
                actor_role=(account or {}).get("role") or "system",
                actor_persona=(account or {}).get("primary_persona") or "pm",
                auth_method=(account or {}).get("auth_method") or "internal",
                summary=f"Downloaded KB export '{safe_name}'",
            )
    except Exception:
        pass

    return Response(
        content=target.read_bytes(),
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
            "Cache-Control": "no-store",
        },
    )
