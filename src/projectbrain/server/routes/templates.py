# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Dynamic Uploaded Template Hub REST Routes (`/templates/*`) for Project-Brain (Pillar 3).

Provides project-scoped and global (`__global__`) template management:
  GET    /templates
  POST   /templates/upload
  POST   /templates
  GET    /templates/samples
  GET    /templates/samples/{kind}
  GET    /templates/{template_id}
  PUT    /templates/{template_id}
  POST   /templates/{template_id}/set-default
  POST   /templates/{template_id}/clone
  GET    /templates/{template_id}/download
  POST   /templates/{template_id}/render-export
  DELETE /templates/{template_id}
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from ...core.tenant_manager import parse_tenant_spec
from ...graphify_engine import template_hub
from ...graphify_engine.template_hub import (
    TemplateHubError,
    TemplateNotFoundError,
    TemplatePermissionError,
    TemplateValidationError,
)
from ..security_guards import sanitize_download_filename, validate_upload_bytes
from . import auth

logger = logging.getLogger("server.routes.templates")

router = APIRouter(prefix="/templates", tags=["templates"])

_RESTRICTED_WRITE_PERSONAS = frozenset({"client", "auditor", "trainee"})
_RESTRICTED_WRITE_MEMBERSHIPS = frozenset({"kb_reader", "doc_reader"})
_SENSITIVE_TEMPLATE_KEYS = (
    "file_storage_key",
    "file_path",
    "blob_path",
    "storage_path",
    "abs_path",
)


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class CreateMarkdownTemplateRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = "__global__"
    template_key: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    markdown_template: str = Field(..., min_length=1)
    target_persona: str = "ba"
    category: str = "ba"
    doc_role: str = "spec"
    description: str = ""
    variables: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    is_default: bool = False


class UpdateTemplateRequest(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    project_id: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    target_persona: Optional[str] = None
    doc_role: Optional[str] = None
    markdown_template: Optional[str] = None
    template_schema_json: Optional[Dict[str, Any]] = Field(
        default=None, alias="schema_json"
    )
    tags: Optional[List[str]] = None
    is_active: Optional[bool] = None
    is_default: Optional[bool] = None


class SetDefaultTemplateRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    target_persona: Optional[str] = None
    doc_role: Optional[str] = None


class CloneTemplateRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: str = Field(..., min_length=1)
    new_template_key: str = Field(..., min_length=1)
    new_title: Optional[str] = None


class RenderExportRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_id: Optional[str] = None
    title: str = ""
    variables: Optional[Dict[str, Any]] = None
    markdown_content: str = ""
    rows: Optional[List[Dict[str, Any]]] = None
    sections: Optional[Dict[str, str]] = None
    output_format: str = "native"


# ---------------------------------------------------------------------------
# Security, Auth & Sanitization Helpers
# ---------------------------------------------------------------------------


def _check_read_only() -> None:
    """Raise 403 Forbidden if server is running in Read-Only mode."""
    if os.getenv("PB_READ_ONLY", "false").lower() in ("true", "1", "yes") or os.getenv(
        "OM_READ_ONLY", "false"
    ).lower() in ("true", "1", "yes"):
        raise HTTPException(
            status_code=403,
            detail="Operation not permitted: Server is running in Read-Only mode.",
        )


def _get_max_template_bytes() -> int:
    def _parse_mb(env_name: str, default: int) -> int:
        raw = os.getenv(env_name, "").strip()
        try:
            return max(1, int(raw)) if raw else default
        except ValueError:
            return default

    tpl_mb = _parse_mb("PB_TEMPLATE_MAX_MB", 15)
    global_mb = _parse_mb("PB_MAX_UPLOAD_MB", 50)
    return min(tpl_mb, global_mb) * 1024 * 1024


def _hub_project_filter(project_id: Optional[str]) -> Optional[str]:
    raw = str(project_id or "").strip()
    if not raw:
        return None
    if raw == "__global__":
        return "__global__"
    return parse_tenant_spec(raw)[0]


def _normalize_target_project(project_id: Optional[str]) -> str:
    raw = str(project_id or "").strip()
    if not raw or raw == "__global__":
        return "__global__"
    return parse_tenant_spec(raw)[0]


def _is_admin_account(account: Optional[Dict[str, Any]]) -> bool:
    if not account:
        return False
    return str(account.get("role") or "").strip().lower() in (
        "admin",
        "superadmin",
        "owner",
        "system_admin",
    )


def _extract_actor(account: Optional[Dict[str, Any]]) -> Dict[str, str]:
    if not account:
        return {
            "username": "system",
            "role": "collaborator",
            "persona": "ba",
        }
    return {
        "username": str(account.get("username") or "system").strip() or "system",
        "role": str(account.get("role") or "collaborator").strip().lower(),
        "persona": str(account.get("primary_persona") or "ba").strip().lower(),
    }


def _authorize_templates(
    request: Optional[Request],
    *,
    min_role: str = "reader",
    capability: Optional[str] = None,
    project_id: Optional[str] = None,
    is_write: bool = False,
    require_admin_if_global: bool = False,
) -> Optional[Dict[str, Any]]:
    raw_proj = str(project_id or "").strip()
    is_global = (not raw_proj) or (raw_proj == "__global__")
    scope_proj = None if is_global else parse_tenant_spec(raw_proj)[0]

    eff_min_role = "admin" if (require_admin_if_global and is_global) else min_role
    account = auth._require_capability(
        request,
        min_role=eff_min_role,
        capability=capability,
        project_id=scope_proj,
    )

    if account is not None:
        role = str(account.get("role") or "").strip().lower()
        caps = set(account.get("capabilities") or [])
        persona = str(account.get("primary_persona") or "").strip().lower()
        membership = str(account.get("project_membership_role") or "").strip().lower()

        if role != "admin" and ("portal:only" in caps or persona == "client"):
            detail = "Permission denied: Client portal-only accounts cannot access Template Hub endpoints."
            auth._record_capability_denial(
                account,
                request,
                project_id=scope_proj,
                source_id=None,
                reason="portal_only_blocked",
                detail=detail,
            )
            raise HTTPException(status_code=403, detail=detail)

        if is_write and role != "admin":
            if (
                persona in _RESTRICTED_WRITE_PERSONAS
                or membership in _RESTRICTED_WRITE_MEMBERSHIPS
            ):
                detail = (
                    "Permission denied: Read-only or restricted accounts cannot "
                    "create, modify, or delete templates."
                )
                auth._record_capability_denial(
                    account,
                    request,
                    project_id=scope_proj,
                    source_id=None,
                    reason="restricted_template_write",
                    detail=detail,
                )
                raise HTTPException(status_code=403, detail=detail)
            if require_admin_if_global and is_global:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "error": "global_template_admin_only",
                        "message": "Only administrators can create or modify global templates.",
                    },
                )

    return account


def _sanitize_template_payload(record: Dict[str, Any]) -> Dict[str, Any]:
    """Defense-in-depth strip ensuring internal storage keys or raw paths never leak."""
    clean = dict(record)
    for key in _SENSITIVE_TEMPLATE_KEYS:
        clean.pop(key, None)
    return clean


def _safe_download_headers(filename: str) -> Dict[str, str]:
    safe_name = sanitize_download_filename(filename or "template.bin")
    return {
        "Content-Disposition": f'attachment; filename="{safe_name}"',
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox",
    }


def _sanitized_500_response(exc: Exception, context: str) -> JSONResponse:
    correlation_id = uuid.uuid4().hex[:12]
    logger.exception(
        "Unhandled error in templates route '%s' [correlation_id=%s]: %s",
        context,
        correlation_id,
        exc,
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal server error.",
            "correlation_id": correlation_id,
        },
    )


def _handle_template_error(exc: Exception, context: str) -> JSONResponse:
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, TemplateNotFoundError):
        detail: Any = (
            {"error": exc.code, "message": str(exc)} if exc.code else str(exc)
        )
        raise HTTPException(status_code=404, detail=detail)
    if isinstance(exc, TemplatePermissionError):
        status = exc.status_code if exc.status_code in (403, 409) else 403
        detail = {"error": exc.code, "message": str(exc)} if exc.code else str(exc)
        raise HTTPException(status_code=status, detail=detail)
    if isinstance(exc, TemplateValidationError):
        status = exc.status_code if exc.status_code in (400, 409, 422) else 400
        detail = {"error": exc.code, "message": str(exc)} if exc.code else str(exc)
        raise HTTPException(status_code=status, detail=detail)
    if isinstance(exc, TemplateHubError):
        status = exc.status_code if 400 <= exc.status_code < 500 else 400
        detail = {"error": exc.code, "message": str(exc)} if exc.code else str(exc)
        raise HTTPException(status_code=status, detail=detail)
    return _sanitized_500_response(exc, context)


def _parse_tags_json(raw: Optional[str]) -> List[str]:
    text = str(raw or "").strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise TemplateValidationError(
            "tags_json must be a valid JSON array of strings.",
            code="invalid_tags_json",
        ) from exc
    if not isinstance(parsed, list):
        raise TemplateValidationError(
            "tags_json must be a JSON array of strings.",
            code="invalid_tags_json",
        )
    return [str(t).strip() for t in parsed if str(t).strip()]


def _parse_optional_header_row(raw: Optional[str]) -> Optional[int]:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        val = int(text)
    except ValueError as exc:
        raise TemplateValidationError(
            "header_row must be a positive integer.",
            code="invalid_header_row",
        ) from exc
    if val < 1:
        raise TemplateValidationError(
            "header_row must be >= 1.",
            code="invalid_header_row",
        )
    return val


async def _read_upload_bounded(file: UploadFile, max_bytes: int) -> bytes:
    chunks: List[bytes] = []
    total = 0
    while True:
        chunk = await file.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "file_too_large",
                    "message": f"Template exceeds maximum allowed size ({max_bytes // (1024 * 1024)} MB).",
                },
            )
        chunks.append(chunk)
    return b"".join(chunks)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("")
async def list_templates_route(
    project_id: Optional[str] = None,
    category: Optional[str] = None,
    doc_role: Optional[str] = None,
    format_type: Optional[str] = None,
    target_persona: Optional[str] = None,
    include_global: bool = True,
    active_only: bool = True,
    q: Optional[str] = None,
    request: Request = None,
):
    _authorize_templates(
        request,
        min_role="reader",
        project_id=project_id,
        is_write=False,
    )
    eff_proj = _normalize_target_project(project_id)
    try:
        templates = template_hub.list_hub_templates(
            project_id=eff_proj,
            category=category,
            doc_role=doc_role,
            format_type=format_type,
            target_persona=target_persona,
            include_global=include_global,
            active_only=active_only,
            q=q,
        )
        sanitized = [_sanitize_template_payload(t) for t in templates]
        return {
            "project_id": eff_proj,
            "total": len(sanitized),
            "templates": sanitized,
        }
    except Exception as exc:
        return _handle_template_error(exc, "list_templates")


@router.post("/upload", status_code=201)
async def upload_template_route(
    file: UploadFile = File(...),
    project_id: str = Form("__global__"),
    template_key: Optional[str] = Form(None),
    title: str = Form(""),
    target_persona: str = Form("ba"),
    category: str = Form("ba"),
    doc_role: str = Form("spec"),
    description: str = Form(""),
    tags_json: str = Form("[]"),
    is_default: bool = Form(False),
    sheet_name: Optional[str] = Form(None),
    header_row: Optional[str] = Form(None),
    request: Request = None,
):
    _check_read_only()
    target_proj = _normalize_target_project(project_id)
    account = _authorize_templates(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=target_proj,
        is_write=True,
        require_admin_if_global=True,
    )
    actor = _extract_actor(account)
    if target_proj == "__global__" and account is None:
        # Anonymous fallback when PB_REQUIRE_REST_AUTH=false
        actor["role"] = "admin"

    try:
        tags = _parse_tags_json(tags_json)
        parsed_header_row = _parse_optional_header_row(header_row)
        max_bytes = _get_max_template_bytes()
        raw_bytes = await _read_upload_bounded(file, max_bytes)
        filename = str(file.filename or "").strip()

        if not filename:
            raise TemplateValidationError(
                "Template filename is required.", code="missing_filename"
            )
        if not raw_bytes:
            raise TemplateValidationError(
                "Uploaded template file is empty.", code="empty_file"
            )

        # Explicit pre-flight macro check + byte/magic/ZIP guard before worker dispatch.
        template_hub._assert_no_office_macros(filename, raw_bytes)
        ext = os.path.splitext(filename)[1].lower()
        if ext not in template_hub.ALLOWED_TEMPLATE_EXTENSIONS:
            raise TemplateValidationError(
                f"Unsupported template extension '{ext or '(none)'}'. "
                f"Allowed: {', '.join(sorted(template_hub.ALLOWED_TEMPLATE_EXTENSIONS))}",
                code="unsupported_extension",
            )
        try:
            validate_upload_bytes(filename, raw_bytes)
        except HTTPException as val_exc:
            detail = val_exc.detail
            if isinstance(detail, dict):
                msg = str(detail.get("message") or detail.get("error") or detail)
                code = str(detail.get("error") or "invalid_upload")
            else:
                msg = str(detail)
                code = "invalid_upload"
            raise TemplateValidationError(msg, code=code, status_code=400) from val_exc

        tpl, warnings = await asyncio.to_thread(
            template_hub.upload_template_file,
            target_proj,
            filename,
            raw_bytes,
            title=title,
            template_key=template_key,
            target_persona=target_persona,
            category=category,
            doc_role=doc_role,
            description=description,
            tags=tags,
            is_default=is_default,
            sheet_name=sheet_name,
            header_row=parsed_header_row,
            actor_username=actor["username"],
            actor_role=actor["role"],
        )
        clean_tpl = _sanitize_template_payload(tpl)
        return {
            "template": clean_tpl,
            "schema_json": clean_tpl.get("schema_json") or {},
            "sample_preview_md": clean_tpl.get("sample_preview_md") or "",
            "warnings": warnings,
        }
    except Exception as exc:
        return _handle_template_error(exc, "upload_template")


@router.post("", status_code=201)
async def create_markdown_template_route(
    req: CreateMarkdownTemplateRequest,
    request: Request = None,
):
    _check_read_only()
    target_proj = _normalize_target_project(req.project_id)
    account = _authorize_templates(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=target_proj,
        is_write=True,
        require_admin_if_global=True,
    )
    actor = _extract_actor(account)
    if target_proj == "__global__" and account is None:
        actor["role"] = "admin"

    try:
        tpl = template_hub.create_markdown_template(
            project_id=target_proj,
            template_key=req.template_key,
            title=req.title,
            markdown_template=req.markdown_template,
            target_persona=req.target_persona,
            category=req.category,
            doc_role=req.doc_role,
            description=req.description,
            variables=req.variables,
            tags=req.tags,
            is_default=req.is_default,
            actor_username=actor["username"],
            actor_role=actor["role"],
        )
        return {"template": _sanitize_template_payload(tpl)}
    except Exception as exc:
        return _handle_template_error(exc, "create_markdown_template")


def _reauthorize_for_resolved_template(
    request: Optional[Request],
    tpl: Dict[str, Any],
    *,
    scope_proj: Optional[str],
    min_role: str,
    capability: Optional[str] = None,
    is_write: bool = False,
) -> Optional[Dict[str, Any]]:
    """Re-authorize caller against the resolved template's owning project when not `__global__`."""
    actual_proj = str(tpl.get("project_id") or "__global__").strip() or "__global__"
    if actual_proj != "__global__" and scope_proj != actual_proj:
        return _authorize_templates(
            request,
            min_role=min_role,
            capability=capability,
            project_id=actual_proj,
            is_write=is_write,
            require_admin_if_global=False,
        )
    return None


@router.get("/samples")
async def list_starter_templates_route(
    project_id: Optional[str] = None,
    request: Request = None,
):
    _authorize_templates(
        request,
        min_role="reader",
        project_id=project_id,
        is_write=False,
    )
    try:
        return {"samples": template_hub.list_starter_templates()}
    except Exception as exc:
        return _handle_template_error(exc, "list_starter_templates")


@router.get("/samples/{kind}")
async def download_starter_template_route(
    kind: str,
    project_id: Optional[str] = None,
    request: Request = None,
):
    _authorize_templates(
        request,
        min_role="reader",
        project_id=project_id,
        is_write=False,
    )
    try:
        content_bytes, media_type, filename = await asyncio.to_thread(
            template_hub.generate_starter_template_bytes, kind
        )
        return StreamingResponse(
            io.BytesIO(content_bytes),
            media_type=media_type,
            headers=_safe_download_headers(filename),
        )
    except Exception as exc:
        return _handle_template_error(exc, "download_starter_template")


@router.get("/{template_id}")
async def get_template_route(
    template_id: str,
    project_id: Optional[str] = None,
    request: Request = None,
):
    _authorize_templates(
        request,
        min_role="reader",
        project_id=project_id,
        is_write=False,
    )
    scope_proj = _hub_project_filter(project_id)
    try:
        tpl = template_hub.get_hub_template(template_id, project_id=scope_proj)
        _reauthorize_for_resolved_template(
            request,
            tpl,
            scope_proj=scope_proj,
            min_role="reader",
            is_write=False,
        )
        return {"template": _sanitize_template_payload(tpl)}
    except Exception as exc:
        return _handle_template_error(exc, "get_template")


@router.put("/{template_id}")
async def update_template_route(
    template_id: str,
    req: UpdateTemplateRequest,
    project_id: Optional[str] = None,
    request: Request = None,
):
    _check_read_only()
    eff_proj_arg = req.project_id if req.project_id is not None else project_id
    account = _authorize_templates(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=eff_proj_arg,
        is_write=True,
        require_admin_if_global=False,
    )
    actor = _extract_actor(account)
    scope_proj = _hub_project_filter(eff_proj_arg)

    try:
        existing = template_hub.get_hub_template(template_id, project_id=scope_proj)
        reauth_account = _reauthorize_for_resolved_template(
            request,
            existing,
            scope_proj=scope_proj,
            min_role="collaborator",
            capability="doc:write",
            is_write=True,
        )
        if reauth_account is not None:
            account = reauth_account
            actor = _extract_actor(account)
        if existing.get("is_builtin") and not _is_admin_account(account):
            raise TemplatePermissionError(
                "Built-in template cannot be modified by non-admin users.",
                code="builtin_template_protected",
            )
        if existing.get("project_id") == "__global__" and not _is_admin_account(account):
            raise TemplatePermissionError(
                "Only administrators can modify global templates.",
                code="global_template_admin_only",
            )

        patch = req.model_dump(exclude_unset=True, by_alias=True, exclude={"project_id"})
        target_proj = existing.get("project_id")
        tpl = template_hub.update_hub_template(
            template_id,
            patch,
            project_id=target_proj,
            actor_username=actor["username"],
            actor_role=actor["role"],
        )
        return {"template": _sanitize_template_payload(tpl)}
    except Exception as exc:
        return _handle_template_error(exc, "update_template")


@router.post("/{template_id}/set-default")
async def set_default_template_route(
    template_id: str,
    req: SetDefaultTemplateRequest,
    request: Request = None,
):
    _check_read_only()
    target_proj = _normalize_target_project(req.project_id)
    account = _authorize_templates(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=target_proj,
        is_write=True,
        require_admin_if_global=True,
    )
    actor = _extract_actor(account)
    if target_proj == "__global__" and account is None:
        actor["role"] = "admin"

    try:
        tpl = template_hub.set_default_template(
            template_id,
            target_proj,
            target_persona=req.target_persona,
            doc_role=req.doc_role,
            actor_username=actor["username"],
            actor_role=actor["role"],
        )
        return {"template": _sanitize_template_payload(tpl)}
    except Exception as exc:
        return _handle_template_error(exc, "set_default_template")


@router.post("/{template_id}/clone", status_code=201)
async def clone_template_route(
    template_id: str,
    req: CloneTemplateRequest,
    request: Request = None,
):
    _check_read_only()
    target_proj = _normalize_target_project(req.project_id)
    account = _authorize_templates(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=target_proj,
        is_write=True,
        require_admin_if_global=True,
    )
    actor = _extract_actor(account)

    try:
        # Enforce tenant isolation on source template: non-admins may only clone
        # __global__ templates or templates already belonging to target_proj.
        if not _is_admin_account(account):
            template_hub.get_hub_template(template_id, project_id=target_proj)
        else:
            template_hub.get_hub_template(template_id, project_id=None)

        tpl = template_hub.clone_template(
            template_id,
            target_proj,
            req.new_template_key,
            new_title=req.new_title,
            actor_username=actor["username"],
        )
        return {"template": _sanitize_template_payload(tpl)}
    except Exception as exc:
        return _handle_template_error(exc, "clone_template")


@router.get("/{template_id}/download")
async def download_template_route(
    template_id: str,
    project_id: Optional[str] = None,
    request: Request = None,
):
    _authorize_templates(
        request,
        min_role="reader",
        capability="export:download",
        project_id=project_id,
        is_write=False,
    )
    scope_proj = _hub_project_filter(project_id)
    try:
        tpl = template_hub.get_hub_template(template_id, project_id=scope_proj)
        _reauthorize_for_resolved_template(
            request,
            tpl,
            scope_proj=scope_proj,
            min_role="reader",
            capability="export:download",
            is_write=False,
        )
        content_bytes, media_type, filename = await asyncio.to_thread(
            template_hub.read_template_bytes, tpl
        )
        return StreamingResponse(
            io.BytesIO(content_bytes),
            media_type=media_type,
            headers=_safe_download_headers(filename),
        )
    except Exception as exc:
        return _handle_template_error(exc, "download_template")


@router.post("/{template_id}/render-export")
async def render_export_template_route(
    template_id: str,
    req: RenderExportRequest,
    request: Request = None,
):
    _authorize_templates(
        request,
        min_role="reader",
        capability="export:download",
        project_id=req.project_id,
        is_write=False,
    )
    scope_proj = _hub_project_filter(req.project_id)
    try:
        tpl = template_hub.get_hub_template(template_id, project_id=scope_proj)
        _reauthorize_for_resolved_template(
            request,
            tpl,
            scope_proj=scope_proj,
            min_role="reader",
            capability="export:download",
            is_write=False,
        )
        content_bytes, media_type, filename = await asyncio.to_thread(
            template_hub.render_template_export,
            tpl,
            title=req.title,
            variables=req.variables,
            markdown_content=req.markdown_content,
            rows=req.rows,
            sections=req.sections,
            output_format=req.output_format,
        )
        return StreamingResponse(
            io.BytesIO(content_bytes),
            media_type=media_type,
            headers=_safe_download_headers(filename),
        )
    except Exception as exc:
        return _handle_template_error(exc, "render_export_template")


@router.delete("/{template_id}")
async def delete_template_route(
    template_id: str,
    project_id: Optional[str] = None,
    request: Request = None,
):
    _check_read_only()
    account = _authorize_templates(
        request,
        min_role="collaborator",
        capability="doc:write",
        project_id=project_id,
        is_write=True,
        require_admin_if_global=False,
    )
    actor = _extract_actor(account)
    scope_proj = _hub_project_filter(project_id)

    try:
        existing = template_hub.get_hub_template(template_id, project_id=scope_proj)
        reauth_account = _reauthorize_for_resolved_template(
            request,
            existing,
            scope_proj=scope_proj,
            min_role="collaborator",
            capability="doc:write",
            is_write=True,
        )
        if reauth_account is not None:
            account = reauth_account
            actor = _extract_actor(account)
        if existing.get("is_builtin"):
            raise TemplatePermissionError(
                "Built-in global template cannot be deleted.",
                code="builtin_template_protected",
            )
        if existing.get("project_id") == "__global__" and not _is_admin_account(account):
            raise TemplatePermissionError(
                "Only administrators can delete global templates.",
                code="global_template_admin_only",
            )

        res = template_hub.delete_hub_template(
            template_id,
            project_id=existing.get("project_id"),
            actor_username=actor["username"],
            actor_role=actor["role"],
        )
        return res
    except Exception as exc:
        return _handle_template_error(exc, "delete_template")
