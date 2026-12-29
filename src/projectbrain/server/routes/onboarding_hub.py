# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Authenticated Project Onboarding Kit & Handover Pack Routes.

Implements spec §3.5, INV-12, and Plan §2.12:
- ``GET /pm/projects/{project_id}/onboarding-kit``
- ``GET /pm/projects/{project_id}/handover-pack``

Every response from these endpoints sets ``Cache-Control: no-store``.
"""

from __future__ import annotations

import secrets
import time
from typing import Any, Dict, Optional, Set, Tuple

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from ...gateway.config import get_gateway_settings
from ...gateway.db_tx import atomic_txn, fetchone
from ...gateway.onboarding import (
    build_handover_pack,
    build_onboarding_bundle,
    normalize_branch,
    normalize_client_type,
    normalize_handover_role,
    normalize_project_id,
    normalize_source_id,
)
from ...gateway import role_catalog
from ...gateway.schema import ensure_gateway_schema
from .auth import (
    _hash_token,
    _intersect_scopes,
    _log_audit,
    ensure_auth_schema,
    is_project_allowed,
    require_authenticated_user,
)

router = APIRouter(prefix="/pm/projects", tags=["onboarding"])

_NO_STORE_HEADERS: Dict[str, str] = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
}
_BLOCKED_PERSONAS: frozenset[str] = frozenset({"auditor", "client"})
_TOKEN_DENIED_PERSONAS: frozenset[str] = frozenset({"trainee", "auditor", "client"})
_DEFAULT_MAX_KEY_TTL_DAYS = 30
_HARD_MAX_NON_ADMIN_KEY_TTL_DAYS = 90
_MAX_ADMIN_KEY_TTL_DAYS = 3650


def _no_store_error(
    status_code: int, detail: str, *, error_code: Optional[str] = None
) -> HTTPException:
    headers = dict(_NO_STORE_HEADERS)
    if error_code:
        headers["X-Error-Code"] = error_code
    return HTTPException(status_code=status_code, detail=detail, headers=headers)


def _require_active_user(request: Request) -> Dict[str, Any]:
    ensure_auth_schema()
    ensure_gateway_schema()
    try:
        actor = require_authenticated_user(request)
    except HTTPException as exc:
        raise _no_store_error(exc.status_code, str(exc.detail)) from exc

    status = str(actor.get("status") or "active").strip().lower()
    if status == "disabled":
        raise _no_store_error(401, "Invalid or expired token.")
    if status == "suspended":
        raise _no_store_error(403, "Account is suspended.")
    return actor


def _actor_persona_info(actor: Dict[str, Any]) -> Tuple[str, str, Set[str], Set[str]]:
    base_role = str(actor.get("role") or "reader").strip().lower()
    primary = str(actor.get("primary_persona") or "").strip().lower()
    active = str(actor.get("active_persona") or primary).strip().lower()
    personas = {p for p in (primary, active) if p}
    caps = {str(c).strip() for c in (actor.get("capabilities") or []) if str(c).strip()}
    return base_role, active or primary, personas, caps


def _assert_project_access(
    actor: Dict[str, Any],
    project_id: str,
    request: Request,
    event_prefix: str,
) -> str:
    try:
        clean_pid = normalize_project_id(project_id)
    except ValueError as exc:
        raise _no_store_error(400, str(exc), error_code="invalid_project_id") from exc

    base_role, _, _, _ = _actor_persona_info(actor)
    if base_role != "admin" and not is_project_allowed(
        clean_pid, actor.get("allowed_projects")
    ):
        _log_audit(
            f"{event_prefix}_project_denied",
            "denied",
            actor_username=actor.get("username"),
            request=request,
            details={"project_id": clean_pid},
        )
        raise _no_store_error(
            403,
            f"Access denied for project '{clean_pid}'.",
            error_code="project_access_denied",
        )
    return clean_pid


def _lookup_max_key_ttl_days(project_id: str, *, is_admin: bool) -> int:
    raw_cap = _DEFAULT_MAX_KEY_TTL_DAYS
    try:
        row = fetchone(
            "SELECT max_key_ttl_days FROM project_policies WHERE project_id = ?",
            (project_id,),
        )
        if row and row.get("max_key_ttl_days") is not None:
            parsed = int(row["max_key_ttl_days"])
            if parsed > 0:
                raw_cap = parsed
    except Exception:
        raw_cap = _DEFAULT_MAX_KEY_TTL_DAYS

    if is_admin:
        return max(1, min(raw_cap, _MAX_ADMIN_KEY_TTL_DAYS))
    return max(1, min(raw_cap, _HARD_MAX_NON_ADMIN_KEY_TTL_DAYS))


def _resolve_ttl_days(
    requested_ttl: Optional[int],
    project_id: str,
    *,
    is_admin: bool,
) -> Tuple[int, int]:
    ceiling = _lookup_max_key_ttl_days(project_id, is_admin=is_admin)
    if requested_ttl is None:
        return min(_DEFAULT_MAX_KEY_TTL_DAYS, ceiling), ceiling
    if isinstance(requested_ttl, bool) or requested_ttl < 1:
        raise _no_store_error(
            400,
            "ttl_days must be a positive integer.",
            error_code="invalid_key_ttl",
        )
    if requested_ttl > ceiling:
        raise _no_store_error(
            403,
            f"ttl_days ({requested_ttl}) exceeds project max_key_ttl_days ({ceiling}).",
            error_code="ttl_exceeds_project_ceiling",
        )
    return int(requested_ttl), ceiling


def _resolve_actor_role_and_tools(actor: Dict[str, Any]) -> Tuple[str, str]:
    """Resolve caller's authoritative ``role_preset`` and effective MCP ``allowed_tools``.

    Reads ``mcp_accounts`` directly and never widens non-admin accounts to ``"*"``.
    If the caller authenticated with a narrower scoped PAT, intersects with the
    credential's ``allowed_tools`` so an onboarding kit cannot elevate scope.
    """
    username = str(actor.get("username") or "").strip()
    base_role = str(actor.get("role") or "reader").strip().lower()
    acct = (
        fetchone(
            "SELECT role, role_preset, allowed_tools FROM mcp_accounts WHERE username = ?",
            (username,),
        )
        if username
        else None
    )
    eff_base_role = str((acct or {}).get("role") or base_role).strip().lower()
    role_preset = (
        str((acct or {}).get("role_preset") or "").strip().lower()
        or str(actor.get("role_preset") or "").strip().lower()
        or str(actor.get("primary_persona") or "").strip().lower()
        or ("admin" if eff_base_role == "admin" else ("trainee" if eff_base_role == "reader" else "developer"))
    )

    if role_preset == "auditor":
        return role_preset, "__none__"

    raw_acct_tools = (acct or {}).get("allowed_tools")
    if raw_acct_tools is not None and str(raw_acct_tools).strip():
        acct_tools = str(raw_acct_tools).strip()
    else:
        try:
            spec = role_catalog.resolve_role_spec(role_preset)
            acct_tools = str(spec.get("allowed_tools") or ("*" if eff_base_role == "admin" else "__none__")).strip()
        except Exception:
            acct_tools = "*" if eff_base_role == "admin" else "__none__"

    actor_tools_raw = actor.get("allowed_tools")
    if actor_tools_raw is not None and str(actor_tools_raw).strip():
        eff_tools = _intersect_scopes(acct_tools, str(actor_tools_raw).strip())
    else:
        eff_tools = acct_tools

    return role_preset, eff_tools


def _mint_scoped_pat(
    *,
    actor: Dict[str, Any],
    project_id: str,
    client_type: str,
    ttl_days: int,
    allowed_tools: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    now = int(time.time())
    raw_key = f"pb_pat_{secrets.token_hex(16)}"
    key_prefix = f"{raw_key[:11]}..."
    token_hash = _hash_token(raw_key)
    key_id = f"key_{secrets.token_hex(8)}"
    expires_at = now + (int(ttl_days) * 86400)
    username = str(actor["username"])
    role_scope = str(actor.get("role") or "collaborator")
    if allowed_tools is None:
        _, eff_allowed_tools = _resolve_actor_role_and_tools(actor)
    else:
        eff_allowed_tools = allowed_tools
    name = f"onboarding-kit:{project_id}:{client_type}"[:120]

    with atomic_txn():
        from ...core.db import db

        db.execute(
            """
            INSERT INTO auth_api_keys (
                key_id, key_prefix, token_hash, name, username, role_scope,
                allowed_tools, allowed_projects, expires_at, last_used_at, created_at, revoked_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL)
            """,
            (
                key_id,
                key_prefix,
                token_hash,
                name,
                username,
                role_scope,
                eff_allowed_tools,
                project_id,
                expires_at,
                now,
            ),
        )

    meta: Dict[str, Any] = {
        "key_id": key_id,
        "key_prefix": key_prefix,
        "name": name,
        "username": username,
        "role_scope": role_scope,
        "allowed_tools": eff_allowed_tools,
        "allowed_mcp_tools": role_catalog.parse_mcp_tools(eff_allowed_tools),
        "allowed_projects": project_id,
        "ttl_days": int(ttl_days),
        "expires_at": expires_at,
        "created_at": now,
    }
    return raw_key, meta


@router.get("/{project_id}/onboarding-kit")
async def get_onboarding_kit(
    project_id: str,
    request: Request,
    client_type: str = Query(default="cli"),
    include_token: bool = Query(default=False),
    ttl_days: Optional[int] = Query(default=None),
    source_id: Optional[str] = Query(default=None),
) -> JSONResponse:
    """Return a project-scoped CodeVista + Project-Brain MCP onboarding kit."""
    actor = _require_active_user(request)
    base_role, eff_persona, personas, caps = _actor_persona_info(actor)
    is_admin = base_role == "admin"

    if not is_admin and (
        bool(personas & _BLOCKED_PERSONAS) or "portal:only" in caps
    ):
        _log_audit(
            "onboarding_kit_denied",
            "denied",
            actor_username=actor.get("username"),
            request=request,
            details={"project_id": project_id, "persona": eff_persona},
        )
        raise _no_store_error(
            403,
            "Onboarding kit is not available for auditor or client accounts.",
            error_code="onboarding_kit_forbidden",
        )

    clean_pid = _assert_project_access(actor, project_id, request, "onboarding_kit")

    try:
        norm_client = normalize_client_type(client_type)
        clean_source = normalize_source_id(source_id)
    except ValueError as exc:
        raise _no_store_error(400, str(exc), error_code="invalid_parameter") from exc

    is_trainee = (not is_admin) and (
        "trainee" in personas or (base_role == "reader" and "onboarding:read" in caps)
    )
    if include_token:
        if (not is_admin) and (
            is_trainee
            or bool(personas & _TOKEN_DENIED_PERSONAS)
            or base_role == "reader"
            or "portal:only" in caps
        ):
            _log_audit(
                "onboarding_kit_token_denied",
                "denied",
                actor_username=actor.get("username"),
                request=request,
                details={
                    "project_id": clean_pid,
                    "persona": eff_persona,
                    "role": base_role,
                },
            )
            raise _no_store_error(
                403,
                "Issuing an embedded PAT token in the onboarding kit is forbidden for this role.",
                error_code="onboarding_token_forbidden",
            )

    max_ttl_days = _lookup_max_key_ttl_days(clean_pid, is_admin=is_admin)
    eff_role_preset, eff_allowed_tools = _resolve_actor_role_and_tools(actor)
    raw_token: Optional[str] = None
    issued_key_meta: Optional[Dict[str, Any]] = None
    eff_ttl_days: Optional[int] = None

    if include_token:
        eff_ttl_days, max_ttl_days = _resolve_ttl_days(
            ttl_days, clean_pid, is_admin=is_admin
        )
        raw_token, issued_key_meta = _mint_scoped_pat(
            actor=actor,
            project_id=clean_pid,
            client_type=norm_client,
            ttl_days=eff_ttl_days,
            allowed_tools=eff_allowed_tools,
        )
        _log_audit(
            "onboarding_kit_token_issued",
            "success",
            actor_username=actor.get("username"),
            target_username=actor.get("username"),
            request=request,
            details={
                "project_id": clean_pid,
                "client_type": norm_client,
                "source_id": clean_source,
                "key_id": issued_key_meta["key_id"],
                "key_prefix": issued_key_meta["key_prefix"],
                "ttl_days": eff_ttl_days,
                "expires_at": issued_key_meta["expires_at"],
            },
        )
    elif ttl_days is not None and (isinstance(ttl_days, bool) or ttl_days < 1):
        raise _no_store_error(
            400,
            "ttl_days must be a positive integer.",
            error_code="invalid_key_ttl",
        )

    settings = get_gateway_settings()
    bundle = build_onboarding_bundle(
        server_url=settings.public_base_url,
        gateway_url=settings.public_gateway_url,
        project_id=clean_pid,
        client_type=norm_client,
        token=raw_token,
        source_id=clean_source,
        allow_device_flow=settings.allow_device_flow,
    )
    bundle["max_key_ttl_days"] = max_ttl_days
    bundle["role_preset"] = eff_role_preset
    bundle["allowed_tools"] = eff_allowed_tools
    bundle["allowed_mcp_tools"] = role_catalog.parse_mcp_tools(eff_allowed_tools)
    bundle["can_issue_token"] = bool(
        is_admin
        or (
            not is_trainee
            and not bool(personas & _TOKEN_DENIED_PERSONAS)
            and base_role != "reader"
            and "portal:only" not in caps
        )
    )
    if issued_key_meta is not None:
        bundle["issued_key"] = issued_key_meta
        bundle["ttl_days"] = eff_ttl_days

    return JSONResponse(content=bundle, status_code=200, headers=_NO_STORE_HEADERS)


@router.get("/{project_id}/handover-pack")
async def get_handover_pack(
    project_id: str,
    request: Request,
    role: str = Query(default="developer"),
    branch: str = Query(default="main"),
) -> JSONResponse:
    """Return a role-tailored Onboarding & Handover Pack for the project."""
    actor = _require_active_user(request)
    base_role, eff_persona, personas, caps = _actor_persona_info(actor)
    is_admin = base_role == "admin"

    if not is_admin and (
        bool(personas & _BLOCKED_PERSONAS) or "portal:only" in caps
    ):
        _log_audit(
            "handover_pack_denied",
            "denied",
            actor_username=actor.get("username"),
            request=request,
            details={"project_id": project_id, "persona": eff_persona},
        )
        raise _no_store_error(
            403,
            "Handover pack is not available for auditor or client accounts.",
            error_code="handover_pack_forbidden",
        )

    is_trainee = (not is_admin) and (
        "trainee" in personas or (base_role == "reader" and "onboarding:read" in caps)
    )
    if not is_admin and base_role == "reader" and "onboarding:read" not in caps:
        _log_audit(
            "handover_pack_denied",
            "denied",
            actor_username=actor.get("username"),
            request=request,
            details={"project_id": project_id, "reason": "missing_onboarding_read"},
        )
        raise _no_store_error(
            403,
            "Missing 'onboarding:read' capability.",
            error_code="handover_pack_forbidden",
        )

    clean_pid = _assert_project_access(actor, project_id, request, "handover_pack")

    try:
        norm_role = normalize_handover_role(role)
        clean_branch = normalize_branch(branch)
    except ValueError as exc:
        raise _no_store_error(400, str(exc), error_code="invalid_parameter") from exc

    pack = build_handover_pack(
        clean_pid,
        norm_role,
        branch=clean_branch,
        actor=actor,
        enforce_trainee_scope=is_trainee,
    )
    pack["can_download_markdown"] = not is_trainee

    return JSONResponse(content=pack, status_code=200, headers=_NO_STORE_HEADERS)
