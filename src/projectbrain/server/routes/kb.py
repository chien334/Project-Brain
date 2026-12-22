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

from ...ai.runtime_settings import sanitize_secret
from ...core.tenant_manager import (
    _effective_root_branch,
    is_multi_db_enabled,
    parse_tenant_spec,
    tenant_manager,
)
from ...graphify_engine import doc_governance, doc_scope_engine, doc_versioning
from ...graphify_engine.blind_spot_analyzer import (
    analyze_blind_spots,
    synthesize_module_doc,
    validate_module_name,
)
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
    source_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    eff_source = source_id.strip() if isinstance(source_id, str) and source_id.strip() else None
    account = auth._require_capability(
        request,
        min_role=min_role,
        capability=capability,
        project_id=project_id,
        source_id=eff_source,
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


class KBSynthesizeModuleDocRequest(BaseModel):
    project_id: str = "project-brain"
    branch: str = "main"
    source_id: Optional[str] = None
    module_name: str
    doc_key: Optional[str] = None
    save_to_doc_hub: bool = True
    initial_status: str = "draft"
    auto_approve: bool = False
    max_symbols: int = Field(default=40, ge=1, le=200)
    working_set_id: Optional[str] = None
    doc_keys: Optional[List[str]] = None


def _resolve_kb_doc_acl_scope(
    project_id: str,
    *,
    account: Optional[Dict[str, Any]],
    branch: str,
    source_id: Optional[str],
    working_set_id: Optional[str] = None,
    doc_keys: Optional[List[str]] = None,
) -> Tuple[Optional[List[str]], List[str]]:
    """Enforce M9 Document ACL (`effective_doc_keys = requested ∩ authorized`) when scoped or ACL-enabled."""
    eff_ws = working_set_id.strip() if working_set_id and working_set_id.strip() else None
    clean_keys = [k.strip() for k in (doc_keys or []) if str(k).strip()] or None
    has_acl = False
    try:
        eff_root = _effective_root_branch()
        if not is_multi_db_enabled() or tenant_manager.has_branch(project_id, eff_root):
            policy = doc_governance.get_governance_policy(project_id)
            if bool(policy.get("enforce_doc_acl")):
                has_acl = True
            elif len(doc_scope_engine.list_document_access_rules(project_id, include_expired=False)) > 0:
                has_acl = True
    except Exception:
        has_acl = False

    should_scope = bool(account is not None or eff_ws is not None or clean_keys or has_acl)
    if not should_scope:
        return None, []
    if is_multi_db_enabled() and not tenant_manager.has_branch(project_id, branch, source_id=source_id):
        eff_root = _effective_root_branch()
        if not tenant_manager.has_branch(project_id, eff_root):
            if eff_ws is not None:
                raise doc_scope_engine.NotFoundError(
                    f"Working set '{eff_ws}' not found in project '{project_id}'"
                )
            return ([] if clean_keys is not None else None), []

    scope = doc_scope_engine.resolve_effective_doc_scope(
        project_id,
        username=str((account or {}).get("username") or "anonymous").strip() or "anonymous",
        role=str((account or {}).get("role") or "collaborator").strip().lower() or "collaborator",
        persona=str((account or {}).get("primary_persona") or "developer").strip().lower() or "developer",
        branch=branch,
        source_id=source_id,
        working_set_id=eff_ws,
        doc_keys=clean_keys,
        use_active_working_set=False,
        approved_only=False,
    )
    return scope.get("allowed_doc_keys"), list(scope.get("denied_doc_keys") or [])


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
    _authorize_kb(
        request,
        min_role="collaborator",
        capability="export:download",
        project_id=req.project_id,
    )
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
    _authorize_kb(
        request,
        min_role="reader",
        capability="export:download",
        project_id=project_id,
    )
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
    account = _authorize_kb(
        request,
        min_role="reader",
        capability="export:download",
        project_id=project_id,
    )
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


@router.get("/blind-spots")
async def get_kb_blind_spots(
    project_id: str = Query("project-brain", description="Project identifier"),
    branch: str = Query("main", description="Branch name"),
    source_id: Optional[str] = Query(None, description="Optional sub-source identifier"),
    min_doc_mentions: int = Query(2, ge=0, le=1000),
    top_god_nodes: int = Query(15, ge=0, le=200),
    working_set_id: Optional[str] = Query(None, description="Optional M9 working set ID"),
    doc_keys: Optional[str] = Query(None, description="Optional comma-separated doc keys"),
    request: Request = None,
):
    """Audit documented vs. blind-spot code modules, God Nodes, and static stack risks without executing code."""
    eff_root = _effective_root_branch()
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        project_id or "project-brain",
        default_branch=(branch.strip() if branch and branch.strip() else eff_root),
        default_source=source_id,
    )
    eff_source = source_id.strip() if source_id and source_id.strip() else parsed_src
    eff_branch = (
        branch.strip()
        if (branch and branch.strip() and (branch.strip() != "main" or ":" not in (project_id or "")))
        else (parsed_br or eff_root)
    )
    account = _authorize_kb(
        request,
        min_role="reader",
        project_id=base_proj,
        source_id=eff_source,
    )
    parsed_doc_keys = (
        [k.strip() for k in doc_keys.split(",") if k.strip()]
        if doc_keys is not None and doc_keys.strip()
        else None
    )

    try:
        allowed_doc_keys, denied_doc_keys = _resolve_kb_doc_acl_scope(
            base_proj,
            account=account,
            branch=eff_branch,
            source_id=eff_source,
            working_set_id=working_set_id,
            doc_keys=parsed_doc_keys,
        )
        store = _get_store()
        try:
            return analyze_blind_spots(
                project_id=base_proj,
                branch=eff_branch,
                source_id=eff_source,
                min_doc_mentions=min_doc_mentions,
                top_god_nodes=top_god_nodes,
                store=store,
                allowed_doc_keys=allowed_doc_keys,
                denied_doc_keys=denied_doc_keys,
            )
        finally:
            store.close()
    except doc_governance.GovernancePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except doc_governance.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except (doc_governance.ValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("GET /kb/blind-spots failed for %s", base_proj)
        raise HTTPException(status_code=500, detail=sanitize_secret(exc) or "Blind-spot analysis failed.")


@router.post("/synthesize-module-doc")
async def synthesize_kb_module_doc(
    req: KBSynthesizeModuleDocRequest,
    request: Request = None,
):
    """Synthesize a structured Architecture & Business Flow Markdown spec for an AST module."""
    _check_read_only()
    eff_root = _effective_root_branch()
    base_proj, parsed_src, parsed_br = parse_tenant_spec(
        req.project_id or "project-brain",
        default_branch=(req.branch.strip() if req.branch and req.branch.strip() else eff_root),
        default_source=req.source_id,
    )
    eff_source = req.source_id.strip() if req.source_id and req.source_id.strip() else parsed_src
    eff_branch = (
        req.branch.strip()
        if (req.branch and req.branch.strip() and (req.branch.strip() != "main" or ":" not in (req.project_id or "")))
        else (parsed_br or eff_root)
    )

    eff_status = "approved" if req.auto_approve else str(req.initial_status or "draft").strip().lower()
    if eff_status not in ("draft", "approved", "active"):
        raise HTTPException(
            status_code=400,
            detail="Invalid initial_status: must be 'draft', 'approved', or 'active'",
        )

    if eff_status != "draft":
        account = _authorize_kb(
            request,
            min_role="collaborator",
            capability="doc:approve",
            project_id=base_proj,
            source_id=eff_source,
        )
    else:
        account = _authorize_kb(
            request,
            min_role="collaborator",
            project_id=base_proj,
            source_id=eff_source,
        )

    try:
        clean_mod = validate_module_name(req.module_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    actor_username = str((account or {}).get("username") or "system").strip() or "system"
    actor_role = str((account or {}).get("role") or "system").strip().lower() or "system"
    actor_persona = str((account or {}).get("primary_persona") or "developer").strip().lower() or "developer"
    auth_method = str((account or {}).get("auth_method") or "internal").strip().lower() or "internal"

    try:
        allowed_doc_keys, denied_doc_keys = _resolve_kb_doc_acl_scope(
            base_proj,
            account=account,
            branch=eff_branch,
            source_id=eff_source,
            working_set_id=req.working_set_id,
            doc_keys=req.doc_keys,
        )
        store = _get_store()
        try:
            return await synthesize_module_doc(
                project_id=base_proj,
                module_name=clean_mod,
                branch=eff_branch,
                source_id=eff_source,
                doc_key=req.doc_key,
                save_to_doc_hub=req.save_to_doc_hub,
                initial_status=eff_status,
                max_symbols=req.max_symbols,
                actor_username=actor_username,
                actor_role=actor_role,
                actor_persona=actor_persona,
                auth_method=auth_method,
                store=store,
                allowed_doc_keys=allowed_doc_keys,
                denied_doc_keys=denied_doc_keys,
            )
        finally:
            store.close()
    except doc_governance.GovernancePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except doc_governance.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except (doc_governance.ConflictError, doc_versioning.ConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except doc_versioning.QuotaExceededError as exc:
        raise HTTPException(status_code=413, detail=str(exc))
    except (doc_governance.ValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("POST /kb/synthesize-module-doc failed for %s/%s", base_proj, clean_mod)
        raise HTTPException(status_code=500, detail=sanitize_secret(exc) or "Module doc synthesis failed.")
