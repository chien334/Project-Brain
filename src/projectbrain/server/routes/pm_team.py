# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Hierarchical IAM & PM delegated team management routes (``/pm/team/*``).

Implements spec §3.3, INV-01, INV-02, INV-03, INV-04, INV-05, and Plan §2.12:
- ``GET    /pm/team/presets``
- ``GET    /pm/team/users``
- ``POST   /pm/team/users`` (201)
- ``PATCH  /pm/team/users/{username}``
- ``PATCH  /pm/team/users/{username}/status``
- ``POST   /pm/team/users/{username}/offboard``
- ``POST   /pm/team/users/{username}/reset-password``
- ``GET    /pm/team/users/{username}/permissions``
- ``PUT    /pm/team/users/{username}/permissions``
- ``GET    /pm/team/users/{username}/keys``
- ``POST   /pm/team/users/{username}/keys`` (201)
- ``DELETE /pm/team/users/{username}/keys/{key_id}``
- ``GET    /pm/team/usage``
- ``GET    /pm/team/audit-logs``
- ``GET    /pm/team/live-sessions``
- ``POST   /pm/team/live-sessions/{request_id}/cancel``
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from ...core.db import db
from ...gateway.config import is_odc_local_only
from ...gateway.db_tx import atomic_txn, execute_rowcount, fetchall, fetchone
from ...gateway.oauth_service import issue_gateway_key
from ...gateway.offboarding import offboard_user
from ...gateway import role_catalog
from ...gateway.presets import (
    ODC_ROLE_PRESETS,
    PM_ASSIGNABLE_PRESETS,
    PolicyViolation,
    get_preset,
    validate_pm_role_assignment,
    validate_pm_target_scope,
    validate_quota_ceiling,
)
from ...gateway.schema import ensure_gateway_schema
from ...gateway.project_memberships import (
    VALID_MEMBERSHIP_ROLES,
    build_effective_memberships_map,
    delete_membership,
    ensure_project_memberships_schema,
    list_memberships_for_project,
    list_memberships_for_user,
    resolve_membership_role,
    sync_account_allowed_projects,
    upsert_membership,
)
from ...gateway.upstream_pool import live_sessions
from .auth import (
    PERSONA_CAPABILITIES,
    PERSONA_DEFAULT_ROUTES,
    _USERNAME_RE,
    _hash_password,
    _hash_token,
    _intersect_scopes,
    _log_audit,
    _normalize_email,
    _validate_password,
    ensure_auth_schema,
    require_authenticated_user,
)

logger = logging.getLogger("projectbrain.pm_team")

router = APIRouter(prefix="/pm/team", tags=["pm-team"])

_HARD_DENY_LLM_PRESETS = frozenset({"auditor", "client"})
_DEFAULT_MAX_KEY_TTL_DAYS = 30
_HARD_MAX_NON_ADMIN_KEY_TTL_DAYS = 90
_MAX_ADMIN_KEY_TTL_DAYS = 3650
_NO_STORE_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}
_ADMIN_PRESET_ORDER: Tuple[str, ...] = (
    "admin",
    "pm",
    "tech_lead",
    "ba",
    "developer",
    "dev_fe",
    "dev_be",
    "qc",
    "trainee",
    "auditor",
)
_ANTI_SPAM_RANGES: Tuple[Tuple[str, int, int], ...] = (
    ("max_concurrent_requests", 1, 32),
    ("max_queued_requests", 0, 100),
    ("min_request_interval_ms", 0, 60000),
)


# ---------------------------------------------------------------------------
# Request Schemas (Plan §2.12)
# ---------------------------------------------------------------------------


class TeamUserCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str
    password: str
    display_name: str = ""
    email: Optional[str] = None
    role_preset: str
    allowed_projects: List[str]
    allowed_tools: Optional[str] = None
    mcp_tools: Optional[List[str]] = None
    rpm_limit: Optional[int] = None
    tpm_limit: Optional[int] = None
    daily_token_limit: Optional[int] = None
    max_concurrent_requests: Optional[int] = None
    max_queued_requests: Optional[int] = None
    min_request_interval_ms: Optional[int] = None
    allowed_models: Optional[List[str]] = None
    custom_capabilities: Optional[List[str]] = None
    reset_capabilities_to_role: bool = False
    issue_pat: bool = False
    pat_ttl_days: Optional[int] = None


class TeamUserPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: Optional[str] = None
    email: Optional[str] = None
    role_preset: Optional[str] = None
    allowed_projects: Optional[List[str]] = None
    primary_project_id: Optional[str] = None
    allowed_tools: Optional[str] = None
    mcp_tools: Optional[List[str]] = None
    reset_mcp_tools_to_role: bool = False
    llm_enabled: Optional[bool] = None
    rpm_limit: Optional[int] = None
    tpm_limit: Optional[int] = None
    daily_token_limit: Optional[int] = None
    max_concurrent_requests: Optional[int] = None
    max_queued_requests: Optional[int] = None
    min_request_interval_ms: Optional[int] = None
    allowed_models: Optional[List[str]] = None
    custom_capabilities: Optional[List[str]] = None
    reset_capabilities_to_role: bool = False
    notes: Optional[str] = None


class TeamStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str  # "active" | "suspended"


class TeamResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_password: str
    revoke_sessions: bool = True


class TeamKeyProvisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key_type: str = "pat"
    project_id: Optional[str] = None
    ttl_days: Optional[int] = None
    name: str = "pm-issued"


class TeamOffboardRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = ""


class TeamUserPermissionsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capabilities: Optional[List[str]] = None
    custom_capabilities: Optional[List[str]] = None
    role_preset: Optional[str] = None
    reset_to_role_default: bool = False
    reset_capabilities_to_role: bool = False
    allowed_tools: Optional[str] = None
    mcp_tools: Optional[List[str]] = None
    reset_mcp_tools_to_role: bool = False


class ProjectMembershipUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    membership_role: str


# ---------------------------------------------------------------------------
# Authorization & Scope Helpers (INV-01, INV-02, INV-04)
# ---------------------------------------------------------------------------


def _check_read_only() -> None:
    """Raise 403 Forbidden if server is running in Read-Only mode."""
    if (
        os.getenv("PB_READ_ONLY", "false").strip().lower() in ("true", "1", "yes")
        or os.getenv("OM_READ_ONLY", "false").strip().lower() in ("true", "1", "yes")
    ):
        raise HTTPException(
            status_code=403,
            detail="Operation not permitted: Server is running in Read-Only mode.",
        )


def _parse_project_set(raw_projects: Any) -> Set[str]:
    if raw_projects is None:
        return set()
    if isinstance(raw_projects, (list, tuple, set)):
        return {str(p).strip() for p in raw_projects if isinstance(p, str) and p.strip()}
    return {item.strip() for item in str(raw_projects).split(",") if item.strip()}


def _clean_project_list(items: List[str]) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for raw in items:
        if not isinstance(raw, str):
            raise HTTPException(status_code=400, detail="allowed_projects entries must be strings.")
        pid = raw.strip()
        if not pid:
            continue
        if pid not in seen:
            seen.add(pid)
            out.append(pid)
    return out


def _safe_json_list(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except ValueError:
            return []
    return []


def _is_scope_subset(requested: str, ceiling: str) -> bool:
    """Return True iff ``requested`` MCP tool scope does not exceed ``ceiling``."""
    req = (requested or "").strip() or "__none__"
    cap = (ceiling or "*").strip() or "*"
    if cap == "*":
        return True
    if req == "__none__":
        return True
    if cap == "__none__":
        return req == "__none__"
    if req == "*":
        return False
    req_set = {x.strip() for x in req.split(",") if x.strip()}
    cap_set = {x.strip() for x in cap.split(",") if x.strip()}
    if "*" in req_set:
        return False
    return req_set.issubset(cap_set)


def _validate_anti_spam_ranges(req: BaseModel, fields_set: Set[str]) -> None:
    for field_name, min_val, max_val in _ANTI_SPAM_RANGES:
        if field_name not in fields_set:
            continue
        val = getattr(req, field_name)
        if val is None:
            continue
        if (
            isinstance(val, bool)
            or not isinstance(val, int)
            or val < min_val
            or val > max_val
        ):
            raise HTTPException(
                status_code=400,
                detail=f"Field '{field_name}' must be an integer between {min_val} and {max_val}.",
            )


def _raise_policy(
    exc: PolicyViolation,
    *,
    actor: Optional[Dict[str, Any]] = None,
    target_username: Optional[str] = None,
    request: Optional[Request] = None,
    already_logged: bool = False,
) -> None:
    if not already_logged:
        _log_audit(
            exc.code,
            "denied",
            actor_username=(actor or {}).get("username"),
            target_username=target_username,
            request=request,
            details={"code": exc.code, "status_code": exc.status_code, "detail": exc.detail},
        )
    raise HTTPException(
        status_code=exc.status_code,
        detail=f"{exc.code}: {exc.detail}",
        headers={"X-Error-Code": exc.code},
    ) from exc


def _require_team_actor(request: Request) -> Dict[str, Any]:
    """Require an active Admin or PM holding ``iam:manage_team``.

    Rejects the default seed token when ``PB_ODC_LOCAL_ONLY`` is active,
    denies ``kb_reader`` / ``doc_reader`` memberships on all ``/pm/team/*``
    routes (INV-MEM-02), and requires non-admin PMs to hold an explicit
    non-empty managed project scope.
    """
    ensure_auth_schema()
    ensure_gateway_schema()
    ensure_project_memberships_schema()
    actor = require_authenticated_user(request)

    status = (actor.get("status") or "active").strip().lower()
    if status == "disabled":
        raise HTTPException(status_code=401, detail="Invalid or expired credentials.")
    if status == "suspended":
        raise HTTPException(status_code=403, detail="Account is suspended.")

    eff_role = (actor.get("role") or "reader").strip().lower()
    eff_persona = (actor.get("primary_persona") or "").strip().lower()
    is_admin = eff_role == "admin"
    caps = set(actor.get("capabilities") or [])

    if not is_admin:
        # Explicitly deny kb_reader / doc_reader targeting a project on /pm/team/*
        qp_pid = (request.query_params.get("project_id") or "").strip()
        if qp_pid:
            qp_mrole = resolve_membership_role(actor, qp_pid)
            if qp_mrole in ("kb_reader", "doc_reader"):
                _log_audit(
                    f"{qp_mrole}_restricted",
                    "denied",
                    actor_username=actor.get("username"),
                    request=request,
                    details={"project_id": qp_pid, "membership_role": qp_mrole},
                )
                raise HTTPException(
                    status_code=403,
                    detail=f"{qp_mrole}_restricted: '{qp_mrole}' members cannot access /pm/team routes.",
                    headers={"X-Error-Code": f"{qp_mrole}_restricted"},
                )

    if not is_admin and ("iam:manage_team" not in caps or eff_persona != "pm"):
        _log_audit(
            "role_escalation_denied",
            "denied",
            actor_username=actor.get("username"),
            request=request,
            details={"reason": "missing_iam_manage_team_or_pm_persona", "persona": eff_persona},
        )
        raise HTTPException(
            status_code=403,
            detail="role_escalation_denied: Requires admin or PM with 'iam:manage_team'.",
            headers={"X-Error-Code": "role_escalation_denied"},
        )

    if is_odc_local_only() and actor.get("has_default_token"):
        _log_audit(
            "default_seed_token_blocked",
            "denied",
            actor_username=actor.get("username"),
            request=request,
            details={"route": str(request.url.path)},
        )
        raise HTTPException(
            status_code=403,
            detail=(
                "default_seed_token_blocked: Default seed token cannot be used on "
                "/pm/team endpoints while PB_ODC_LOCAL_ONLY=true. Rotate the admin token first."
            ),
            headers={"X-Error-Code": "default_seed_token_blocked"},
        )

    raw_projects = (actor.get("allowed_projects") or "").strip()
    if is_admin:
        if not raw_projects or raw_projects == "*":
            actor_projects: Set[str] = set()
        else:
            actor_projects = _parse_project_set(raw_projects)
    else:
        raw_actor_projects = _parse_project_set(raw_projects)
        if not raw_actor_projects or "*" in raw_actor_projects or "__none__" in raw_actor_projects:
            _raise_policy(
                PolicyViolation(
                    403,
                    "pm_cross_project_denied",
                    "PM must hold an explicit non-empty project scope without '*' or '__none__'.",
                ),
                actor=actor,
                request=request,
            )
        actor_memberships = build_effective_memberships_map(actor)
        actor_projects = {
            pid
            for pid in raw_actor_projects
            if actor_memberships.get(pid, "member") not in ("kb_reader", "doc_reader")
        }
        if not actor_projects:
            has_doc_reader = any(
                actor_memberships.get(pid) == "doc_reader" for pid in raw_actor_projects
            )
            deny_code = "doc_reader_restricted" if has_doc_reader else "kb_reader_restricted"
            _raise_policy(
                PolicyViolation(
                    403,
                    deny_code,
                    "Read-only project members ('kb_reader'/'doc_reader') cannot access /pm/team.",
                ),
                actor=actor,
                request=request,
            )

    return {
        **actor,
        "is_admin": is_admin,
        "actor_persona": eff_persona or ("admin" if is_admin else "pm"),
        "actor_projects": actor_projects,
    }


def _require_project_membership_manager(
    request: Request, project_id: str
) -> Tuple[Dict[str, Any], str, bool]:
    """Require Admin, PM (with ``iam:manage_team`` on ``project_id``), or project ``lead``.

    Explicitly denies ``kb_reader``, ``doc_reader``, unrelated projects, and non-managers
    with HTTP 403. Returns ``(actor_dict, clean_project_id, can_grant_lead)``.
    """
    ensure_auth_schema()
    ensure_gateway_schema()
    ensure_project_memberships_schema()
    actor = require_authenticated_user(request)

    status = (actor.get("status") or "active").strip().lower()
    if status == "disabled":
        raise HTTPException(status_code=401, detail="Invalid or expired credentials.")
    if status == "suspended":
        raise HTTPException(status_code=403, detail="Account is suspended.")

    if is_odc_local_only() and actor.get("has_default_token"):
        _log_audit(
            "default_seed_token_blocked",
            "denied",
            actor_username=actor.get("username"),
            request=request,
            details={"route": str(request.url.path)},
        )
        raise HTTPException(
            status_code=403,
            detail=(
                "default_seed_token_blocked: Default seed token cannot be used on "
                "/pm/team endpoints while PB_ODC_LOCAL_ONLY=true. Rotate the admin token first."
            ),
            headers={"X-Error-Code": "default_seed_token_blocked"},
        )

    clean_pid = (project_id or "").strip()
    if (
        not clean_pid
        or clean_pid in ("*", "__none__", ".", "..")
        or "," in clean_pid
        or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in clean_pid)
    ):
        raise HTTPException(status_code=400, detail=f"Invalid project_id: '{project_id}'.")

    eff_role = (actor.get("role") or "reader").strip().lower()
    eff_persona = (actor.get("primary_persona") or "").strip().lower()
    is_admin = eff_role == "admin"
    caps = set(actor.get("capabilities") or [])

    if is_admin:
        raw_projects = (actor.get("allowed_projects") or "").strip()
        actor_projects: Set[str] = (
            set() if (not raw_projects or raw_projects == "*") else _parse_project_set(raw_projects)
        )
        return (
            {
                **actor,
                "is_admin": True,
                "actor_persona": eff_persona or "admin",
                "actor_projects": actor_projects,
            },
            clean_pid,
            True,
        )

    caller_mrole = resolve_membership_role(actor, clean_pid)
    if caller_mrole is None:
        _raise_policy(
            PolicyViolation(
                403,
                "pm_cross_project_denied",
                f"Caller is not authorized for project '{clean_pid}'.",
            ),
            actor=actor,
            request=request,
        )

    if caller_mrole in ("kb_reader", "doc_reader"):
        _raise_policy(
            PolicyViolation(
                403,
                f"{caller_mrole}_restricted",
                f"'{caller_mrole}' members cannot view or manage project memberships.",
            ),
            actor=actor,
            request=request,
        )

    is_pm_manager = bool(
        eff_persona == "pm" and "iam:manage_team" in caps and caller_mrole in ("lead", "member")
    )
    is_project_lead = caller_mrole == "lead"

    if not (is_pm_manager or is_project_lead):
        _raise_policy(
            PolicyViolation(
                403,
                "role_escalation_denied",
                f"Requires Admin, PM with 'iam:manage_team', or project 'lead' on '{clean_pid}'.",
            ),
            actor=actor,
            request=request,
        )

    actor_memberships = build_effective_memberships_map(actor)
    if is_pm_manager:
        raw_projects = _parse_project_set(actor.get("allowed_projects"))
        managed_projects = {
            pid
            for pid in raw_projects
            if pid not in ("*", "__none__")
            and actor_memberships.get(pid, "member") in ("lead", "member")
        }
    else:
        managed_projects = {
            pid
            for pid, role in actor_memberships.items()
            if pid not in ("*", "__none__") and role == "lead"
        }

    return (
        {
            **actor,
            "is_admin": False,
            "actor_persona": eff_persona or "lead",
            "actor_projects": managed_projects,
            "caller_membership_role": caller_mrole,
        },
        clean_pid,
        is_pm_manager,
    )


def _resolve_preset_spec(role_preset: str) -> Dict[str, Any]:
    """Return live role definition spec from ``role_definitions`` (plus legacy ``client``)."""
    return role_catalog.resolve_role_spec(role_preset)


def _resolve_target_preset(account_row: Dict[str, Any], profile_row: Optional[Dict[str, Any]]) -> str:
    raw = (account_row.get("role_preset") or "").strip().lower()
    if raw:
        return raw
    if profile_row and profile_row.get("primary_persona"):
        cand = str(profile_row["primary_persona"]).strip().lower()
        if cand:
            return cand
    base_role = (account_row.get("role") or "reader").strip().lower()
    if base_role == "admin":
        return "admin"
    if base_role == "reader":
        return "client"
    return "developer"


def _load_target_bundle(username: str) -> Optional[Dict[str, Any]]:
    acct = fetchone(
        """
        SELECT username, role, allowed_tools, allowed_projects, email, display_name,
               status, managed_by, role_preset, primary_project_id,
               disabled_at, disabled_by, disabled_reason,
               last_login_at, created_at, updated_at
        FROM mcp_accounts
        WHERE username = ?
        """,
        (username,),
    )
    if not acct:
        return None
    prof = fetchone(
        "SELECT username, primary_persona, allowed_personas_json, capabilities_json, "
        "default_route, updated_at FROM account_persona_profiles WHERE username = ?",
        (username,),
    )
    llm = fetchone(
        "SELECT username, llm_enabled, allowed_models_json, rpm_limit, tpm_limit, "
        "daily_token_limit, max_concurrent_requests, max_queued_requests, "
        "min_request_interval_ms, notes, updated_by, created_at, updated_at "
        "FROM user_llm_policies WHERE username = ?",
        (username,),
    )
    return {"account": acct, "profile": prof, "llm_policy": llm}


def _default_restrictive_project_policy(project_id: str) -> Dict[str, Any]:
    return {
        "project_id": project_id,
        "allow_all_models": 0,
        "allowed_models_json": "[]",
        "max_rpm_limit": None,
        "max_tpm_limit": None,
        "max_daily_token_limit": None,
        "project_daily_token_limit": None,
        "max_concurrent_requests": 2,
        "max_concurrent_per_user": None,
        "max_queued_per_user": None,
        "min_request_interval_ms": None,
        "max_key_ttl_days": _DEFAULT_MAX_KEY_TTL_DAYS,
        "block_secrets": 1,
    }


def _load_project_policy(project_id: str) -> Dict[str, Any]:
    row = fetchone(
        "SELECT * FROM project_policies WHERE project_id = ?",
        (project_id,),
    )
    if row is not None:
        return row
    return _default_restrictive_project_policy(project_id)


def _format_project_policy_summary(policy: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "project_id": policy.get("project_id"),
        "allow_all_models": bool(policy.get("allow_all_models")),
        "allowed_models": _safe_json_list(policy.get("allowed_models_json")),
        "max_rpm_limit": policy.get("max_rpm_limit"),
        "max_tpm_limit": policy.get("max_tpm_limit"),
        "max_daily_token_limit": policy.get("max_daily_token_limit"),
        "project_daily_token_limit": policy.get("project_daily_token_limit"),
        "max_concurrent_requests": policy.get("max_concurrent_requests"),
        "max_concurrent_per_user": policy.get("max_concurrent_per_user"),
        "max_queued_per_user": policy.get("max_queued_per_user"),
        "min_request_interval_ms": policy.get("min_request_interval_ms"),
        "max_key_ttl_days": int(policy.get("max_key_ttl_days") or _DEFAULT_MAX_KEY_TTL_DAYS),
    }


def _effective_max_key_ttl_days(project_ids: Set[str], *, is_admin: bool) -> int:
    caps: List[int] = []
    for pid in sorted(project_ids):
        if pid in ("*", "__none__"):
            continue
        pol = _load_project_policy(pid)
        raw_days = pol.get("max_key_ttl_days")
        if raw_days is not None and int(raw_days) > 0:
            caps.append(int(raw_days))
    base_cap = min(caps) if caps else _DEFAULT_MAX_KEY_TTL_DAYS
    if is_admin:
        return max(1, min(base_cap, _MAX_ADMIN_KEY_TTL_DAYS))
    return max(1, min(base_cap, _HARD_MAX_NON_ADMIN_KEY_TTL_DAYS))


def _resolve_validated_key_ttl_days(
    requested_days: Optional[int], project_ids: Set[str], *, is_admin: bool
) -> int:
    ceiling = _effective_max_key_ttl_days(project_ids, is_admin=is_admin)
    if requested_days is None:
        return min(_DEFAULT_MAX_KEY_TTL_DAYS, ceiling)
    if isinstance(requested_days, bool) or requested_days < 1:
        raise PolicyViolation(400, "invalid_key_ttl", "ttl_days must be a positive integer.")
    if is_admin:
        if requested_days > _MAX_ADMIN_KEY_TTL_DAYS:
            raise PolicyViolation(
                400,
                "invalid_key_ttl",
                f"ttl_days cannot exceed {_MAX_ADMIN_KEY_TTL_DAYS}.",
            )
        return int(requested_days)
    if requested_days > ceiling:
        raise PolicyViolation(
            403,
            "key_ttl_exceeds_ceiling",
            f"Requested key TTL ({requested_days} days) exceeds ceiling ({ceiling} days).",
        )
    return int(requested_days)


def _assert_pm_project_access(
    actor: Dict[str, Any], project_id: str, request: Request
) -> str:
    clean = (project_id or "").strip()
    if not clean:
        raise HTTPException(status_code=400, detail="project_id is required.")
    if not actor["is_admin"] and clean not in actor["actor_projects"]:
        _raise_policy(
            PolicyViolation(
                403,
                "pm_cross_project_denied",
                f"Caller is not authorized for project '{clean}'.",
            ),
            actor=actor,
            request=request,
        )
    return clean


def _assert_actor_can_mutate_target(
    actor: Dict[str, Any],
    bundle: Dict[str, Any],
    request: Request,
    *,
    allow_self: bool = False,
) -> Tuple[str, Set[str]]:
    acct = bundle["account"]
    target_username = str(acct["username"])
    target_preset = _resolve_target_preset(acct, bundle.get("profile"))
    target_projects = _parse_project_set(acct.get("allowed_projects"))

    if not actor["is_admin"]:
        if not allow_self and target_username == actor["username"]:
            _raise_policy(
                PolicyViolation(
                    403,
                    "self_modify_denied",
                    "PM cannot modify their own account via /pm/team.",
                ),
                actor=actor,
                target_username=target_username,
                request=request,
            )
        try:
            role_catalog.validate_role_assignment(
                actor["role"], actor["actor_persona"], target_preset
            )
            if (acct.get("role") or "").strip().lower() == "admin":
                raise PolicyViolation(
                    403, "role_escalation_denied", "PM cannot modify an admin account."
                )
            validate_pm_target_scope(
                actor["actor_projects"], target_projects, strict_subset=True
            )
        except PolicyViolation as exc:
            _raise_policy(exc, actor=actor, target_username=target_username, request=request)

    return target_preset, target_projects


def _count_other_active_admins(exclude_username: str) -> int:
    row = fetchone(
        """
        SELECT COUNT(*) AS cnt
        FROM mcp_accounts
        WHERE role = 'admin'
          AND COALESCE(NULLIF(status, ''), 'active') = 'active'
          AND username != ?
        """,
        (exclude_username,),
    )
    return int((row or {}).get("cnt") or 0)


def _compute_capability_summary(
    acct: Dict[str, Any],
    profile: Optional[Dict[str, Any]],
    role_preset: str,
    *,
    role_specs: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    spec: Optional[Dict[str, Any]] = None
    if role_specs is not None:
        spec = role_specs.get(role_preset)
    if spec is None:
        try:
            spec = _resolve_preset_spec(role_preset)
        except PolicyViolation:
            spec = None

    default_caps = (
        list(dict.fromkeys(spec.get("capabilities") or [])) if spec is not None else []
    )
    if profile is not None:
        parsed_caps = list(dict.fromkeys(_safe_json_list(profile.get("capabilities_json"))))
        effective_caps = parsed_caps if parsed_caps else list(default_caps)
    else:
        effective_caps = list(default_caps)

    default_set = set(default_caps)
    effective_set = set(effective_caps)
    added_caps = [c for c in effective_caps if c not in default_set]
    removed_caps = [c for c in default_caps if c not in effective_set]

    is_mcp_customized = False
    if spec is not None:
        default_allowed_tools = (
            "__none__"
            if role_preset in _HARD_DENY_LLM_PRESETS
            else (str(spec.get("allowed_tools") or "*").strip() or "*")
        )
        raw_acct_tools = acct.get("allowed_tools")
        effective_allowed_tools = (
            "__none__"
            if role_preset in _HARD_DENY_LLM_PRESETS
            else (
                str(raw_acct_tools).strip()
                if (raw_acct_tools is not None and str(raw_acct_tools).strip())
                else default_allowed_tools
            )
        )
        d_norm = default_allowed_tools.strip() or "__none__"
        e_norm = effective_allowed_tools.strip() or "__none__"
        if d_norm == e_norm:
            is_mcp_customized = False
        elif d_norm == "*":
            is_mcp_customized = not role_catalog.ALL_MCP_TOOL_IDS.issubset(
                set(role_catalog.parse_mcp_tools(e_norm))
            )
        elif e_norm == "*":
            is_mcp_customized = not role_catalog.ALL_MCP_TOOL_IDS.issubset(
                set(role_catalog.parse_mcp_tools(d_norm))
            )
        else:
            is_mcp_customized = set(role_catalog.parse_mcp_tools(d_norm)) != set(
                role_catalog.parse_mcp_tools(e_norm)
            )

    return {
        "effective_capabilities": effective_caps,
        "added_capabilities": added_caps,
        "removed_capabilities": removed_caps,
        "is_customized": bool(added_caps or removed_caps or is_mcp_customized),
    }


def _format_user_response(
    acct: Dict[str, Any],
    profile: Optional[Dict[str, Any]],
    llm_policy: Optional[Dict[str, Any]],
    actor: Dict[str, Any],
    *,
    pm_assignable_ids: Optional[Set[str]] = None,
    role_specs: Optional[Dict[str, Dict[str, Any]]] = None,
    explicit_memberships: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    username = str(acct["username"])
    role_preset = _resolve_target_preset(acct, profile)
    target_projects = _parse_project_set(acct.get("allowed_projects"))
    is_admin = bool(actor["is_admin"])
    actor_projects: Set[str] = actor["actor_projects"]

    if explicit_memberships is None:
        try:
            explicit_map: Dict[str, str] = {
                str(r["project_id"]): str(r["membership_role"])
                for r in list_memberships_for_user(username)
                if r.get("project_id") and r.get("membership_role") in VALID_MEMBERSHIP_ROLES
            }
        except Exception:
            explicit_map = {}
    else:
        explicit_map = explicit_memberships

    if is_admin:
        visible_projects = sorted(target_projects)
        external_count = 0
        primary_project = acct.get("primary_project_id")
        can_manage = True
        scoped_memberships: Dict[str, str] = {}
        for pid in visible_projects:
            if pid not in ("*", "__none__"):
                scoped_memberships[pid] = explicit_map.get(pid, "member")
        for pid, mrole in sorted(explicit_map.items()):
            if pid not in ("*", "__none__"):
                scoped_memberships[pid] = mrole
    else:
        shared = sorted(target_projects.intersection(actor_projects))
        visible_projects = shared
        external_count = len(target_projects.difference(actor_projects))
        raw_primary = acct.get("primary_project_id")
        primary_project = raw_primary if (raw_primary in actor_projects) else (shared[0] if shared else None)
        is_pm_role = (
            role_preset in pm_assignable_ids
            if pm_assignable_ids is not None
            else role_catalog.is_pm_assignable_role(role_preset)
        )
        can_manage = bool(
            username != actor["username"]
            and is_pm_role
            and (acct.get("role") or "").strip().lower() != "admin"
            and target_projects.issubset(actor_projects)
        )
        # Strictly mask project_memberships to actor_projects (INV-MEM-05: never leak foreign projects).
        scoped_memberships = {}
        for pid in visible_projects:
            if pid in actor_projects and pid not in ("*", "__none__"):
                scoped_memberships[pid] = explicit_map.get(pid, "member")
        for pid, mrole in sorted(explicit_map.items()):
            if pid in actor_projects and pid not in ("*", "__none__"):
                scoped_memberships[pid] = mrole

    llm_obj: Optional[Dict[str, Any]] = None
    if llm_policy is not None:
        raw_models = llm_policy.get("allowed_models_json")
        llm_obj = {
            "llm_enabled": bool(llm_policy.get("llm_enabled")),
            "allowed_models": None if raw_models is None else _safe_json_list(raw_models),
            "rpm_limit": llm_policy.get("rpm_limit"),
            "tpm_limit": llm_policy.get("tpm_limit"),
            "daily_token_limit": llm_policy.get("daily_token_limit"),
            "max_concurrent_requests": llm_policy.get("max_concurrent_requests"),
            "max_queued_requests": llm_policy.get("max_queued_requests"),
            "min_request_interval_ms": llm_policy.get("min_request_interval_ms"),
            "notes": llm_policy.get("notes"),
            "updated_by": llm_policy.get("updated_by"),
            "updated_at": llm_policy.get("updated_at"),
        }

    cap_summary = _compute_capability_summary(
        acct, profile, role_preset, role_specs=role_specs
    )

    return {
        "username": username,
        "display_name": acct.get("display_name"),
        "email": acct.get("email"),
        "role": acct.get("role"),
        "role_preset": role_preset,
        "status": (acct.get("status") or "active").strip().lower(),
        "managed_by": acct.get("managed_by"),
        "primary_project_id": primary_project,
        "allowed_projects": visible_projects,
        "project_memberships": scoped_memberships,
        "external_projects_count": external_count,
        "can_manage": can_manage,
        "allowed_tools": acct.get("allowed_tools"),
        "mcp_tools": role_catalog.parse_mcp_tools(acct.get("allowed_tools")),
        "effective_capabilities": cap_summary["effective_capabilities"],
        "added_capabilities": cap_summary["added_capabilities"],
        "removed_capabilities": cap_summary["removed_capabilities"],
        "is_customized": cap_summary["is_customized"],
        "llm_policy": llm_obj,
        "disabled_at": acct.get("disabled_at"),
        "disabled_by": acct.get("disabled_by"),
        "disabled_reason": acct.get("disabled_reason"),
        "last_login_at": acct.get("last_login_at"),
        "created_at": acct.get("created_at"),
        "updated_at": acct.get("updated_at"),
    }


def _issue_pat_in_txn(
    *,
    username: str,
    name: str,
    role_scope: str,
    allowed_tools: str,
    allowed_projects: str,
    ttl_days: int,
    now: int,
) -> Tuple[str, Dict[str, Any]]:
    raw_key = f"pb_pat_{secrets.token_hex(16)}"
    key_prefix = f"{raw_key[:11]}..."
    token_hash = _hash_token(raw_key)
    key_id = f"key_{secrets.token_hex(8)}"
    expires_at = now + (int(ttl_days) * 86400)
    clean_name = (name or "pm-issued").strip()[:120] or "pm-issued"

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
            clean_name,
            username,
            role_scope,
            allowed_tools,
            allowed_projects,
            expires_at,
            now,
        ),
    )
    meta = {
        "key_id": key_id,
        "key_prefix": key_prefix,
        "name": clean_name,
        "username": username,
        "role_scope": role_scope,
        "allowed_tools": allowed_tools,
        "allowed_projects": allowed_projects,
        "expires_at": expires_at,
        "last_used_at": None,
        "created_at": now,
        "revoked_at": None,
    }
    return raw_key, meta


# ---------------------------------------------------------------------------
# Endpoints (Plan §2.12, Spec §3.3)
# ---------------------------------------------------------------------------


@router.get("/presets")
async def list_assignable_presets(
    request: Request,
    project_id: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """List assignable live role definitions, permission catalog, and optional project ceiling."""
    actor = _require_team_actor(request)
    is_admin = bool(actor["is_admin"])
    eff_policy: Optional[Dict[str, Any]] = None
    if project_id is not None and project_id.strip():
        clean_pid = _assert_pm_project_access(actor, project_id, request)
        eff_policy = _format_project_policy_summary(_load_project_policy(clean_pid))

    roles = role_catalog.list_roles(pm_assignable_only=not is_admin)
    perm_catalog = role_catalog.get_permission_catalog(exclude_admin_only=not is_admin)
    perm_groups = role_catalog.get_permission_groups(exclude_admin_only=not is_admin)
    mcp_catalog = role_catalog.get_mcp_tool_catalog(exclude_admin_only=not is_admin)
    mcp_groups = role_catalog.get_mcp_tool_groups(exclude_admin_only=not is_admin)

    out: Dict[str, Any] = {
        "status": "success",
        "presets": roles,
        "roles": roles,
        "permission_catalog": perm_catalog,
        "permission_groups": perm_groups,
        "mcp_tool_catalog": mcp_catalog,
        "mcp_tool_groups": mcp_groups,
    }
    if is_admin:
        out["legacy_roles"] = [role_catalog.resolve_role_spec("client")]
    if eff_policy is not None:
        out["project_policy"] = eff_policy
    return out


@router.get("/users")
async def list_team_users(
    request: Request,
    project_id: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """List accounts strictly scoped to the caller's authorized project(s)."""
    actor = _require_team_actor(request)
    filter_pid: Optional[str] = None
    if project_id is not None and project_id.strip():
        filter_pid = _assert_pm_project_access(actor, project_id, request)

    accounts = fetchall(
        """
        SELECT username, role, allowed_tools, allowed_projects, email, display_name,
               status, managed_by, role_preset, primary_project_id,
               disabled_at, disabled_by, disabled_reason,
               last_login_at, created_at, updated_at
        FROM mcp_accounts
        ORDER BY username ASC
        """
    )
    prof_rows = fetchall(
        "SELECT username, primary_persona, capabilities_json, default_route FROM account_persona_profiles"
    )
    prof_map = {str(r["username"]): r for r in prof_rows if r.get("username")}
    llm_rows = fetchall("SELECT * FROM user_llm_policies")
    llm_map = {str(r["username"]): r for r in llm_rows if r.get("username")}
    mem_rows = fetchall("SELECT username, project_id, membership_role FROM project_memberships")
    explicit_mem_by_user: Dict[str, Dict[str, str]] = {}
    for mr in mem_rows:
        mu = str(mr.get("username") or "").strip()
        mp = str(mr.get("project_id") or "").strip()
        mrole = str(mr.get("membership_role") or "").strip().lower()
        if mu and mp and mrole in VALID_MEMBERSHIP_ROLES:
            explicit_mem_by_user.setdefault(mu, {})[mp] = mrole

    users_out: List[Dict[str, Any]] = []
    actor_projects: Set[str] = actor["actor_projects"]
    all_roles = role_catalog.list_roles(pm_assignable_only=False)
    role_specs: Dict[str, Dict[str, Any]] = {
        str(r["role_id"]): r for r in all_roles if r.get("role_id")
    }
    role_specs["client"] = role_catalog.resolve_role_spec("client")
    pm_assignable_ids: Optional[Set[str]] = (
        None
        if actor["is_admin"]
        else {r["role_id"] for r in role_catalog.list_roles(pm_assignable_only=True)}
    )

    for acct in accounts:
        uname = str(acct["username"])
        target_projects = _parse_project_set(acct.get("allowed_projects"))
        if actor["is_admin"]:
            if filter_pid is not None:
                if (
                    filter_pid not in target_projects
                    and "*" not in target_projects
                    and acct.get("primary_project_id") != filter_pid
                ):
                    continue
        else:
            # Never expose admin, wildcard, empty, or cross-project accounts to PM (INV-01.3)
            if (acct.get("role") or "").strip().lower() == "admin":
                continue
            if not target_projects or "*" in target_projects or "__none__" in target_projects:
                continue
            shared = target_projects.intersection(actor_projects)
            if not shared:
                continue
            if filter_pid is not None and filter_pid not in shared:
                continue
        users_out.append(
            _format_user_response(
                acct,
                prof_map.get(uname),
                llm_map.get(uname),
                actor,
                pm_assignable_ids=pm_assignable_ids,
                role_specs=role_specs,
                explicit_memberships=explicit_mem_by_user.get(uname, {}),
            )
        )

    return {"status": "success", "users": users_out}


@router.post("/users", status_code=201)
async def create_team_user(req: TeamUserCreateRequest, request: Request) -> JSONResponse:
    """Create a managed ODC account strictly within caller role and project ceilings."""
    actor = _require_team_actor(request)
    _check_read_only()
    is_admin = bool(actor["is_admin"])
    fields_set = getattr(req, "model_fields_set", set())

    username = (req.username or "").strip()
    if not _USERNAME_RE.fullmatch(username):
        raise HTTPException(
            status_code=400,
            detail="Username must be 3-48 characters using letters, numbers, '_', '.', or '-'.",
        )
    _validate_password(req.password)
    email = _normalize_email(req.email)
    display_name = (req.display_name or "").strip() or None

    try:
        role_catalog.validate_role_assignment(
            actor["role"], actor["actor_persona"], req.role_preset
        )
        spec = _resolve_preset_spec(req.role_preset)
    except PolicyViolation as exc:
        _raise_policy(exc, actor=actor, target_username=username, request=request)

    req_projects = _clean_project_list(req.allowed_projects)
    if not req_projects:
        raise HTTPException(status_code=400, detail="allowed_projects must be a non-empty list.")
    target_projects = set(req_projects)

    if not is_admin:
        try:
            validate_pm_target_scope(
                actor["actor_projects"], target_projects, strict_subset=True
            )
        except PolicyViolation as exc:
            _raise_policy(exc, actor=actor, target_username=username, request=request)
    else:
        if "__none__" in target_projects:
            raise HTTPException(status_code=400, detail="allowed_projects cannot contain '__none__'.")

    role_preset = spec["role_preset"]
    base_role = spec["base_role"]
    preset_tools = str(spec.get("allowed_tools") or "__none__")

    if role_preset in _HARD_DENY_LLM_PRESETS:
        eff_tools = "__none__"
    elif req.mcp_tools is not None or req.allowed_tools is not None:
        raw_tools_input: Any = req.mcp_tools if req.mcp_tools is not None else req.allowed_tools
        try:
            validated_tools = role_catalog.validate_mcp_tools(
                raw_tools_input,
                actor_is_admin=is_admin,
                role_id=role_preset,
            )
        except PolicyViolation as exc:
            _raise_policy(exc, actor=actor, target_username=username, request=request)
        eff_tools = role_catalog.format_mcp_tools(validated_tools)
    else:
        # Inherit the target role template's tailored MCP toolset directly.
        # Do NOT intersect with the PM's own toolset (e.g. PM managing QC/Dev/Tech Lead).
        eff_tools = preset_tools

    # Validate quota & model ceiling (INV-04)
    hard_deny_llm = role_preset in _HARD_DENY_LLM_PRESETS
    explicit_policy_check: Dict[str, Any] = {}
    for field_name in (
        "rpm_limit",
        "tpm_limit",
        "daily_token_limit",
        "max_concurrent_requests",
        "max_queued_requests",
        "min_request_interval_ms",
    ):
        if field_name in fields_set:
            explicit_policy_check[field_name] = getattr(req, field_name)
    if "allowed_models" in fields_set:
        explicit_policy_check["allowed_models"] = req.allowed_models

    proj_policies = [
        _load_project_policy(pid)
        for pid in req_projects
        if pid not in ("*", "__none__")
    ]
    if not is_admin:
        for proj_pol in proj_policies:
            try:
                validate_quota_ceiling(explicit_policy_check, proj_pol)
            except PolicyViolation as exc:
                _raise_policy(exc, actor=actor, target_username=username, request=request)
    else:
        # Still reject negative/invalid quota numbers for admin
        for proj_pol in (proj_policies or [{}]):
            unbounded = {
                "allow_all_models": 1,
                "max_rpm_limit": None,
                "max_tpm_limit": None,
                "max_daily_token_limit": None,
                "max_concurrent_requests": None,
                "max_concurrent_per_user": None,
                "max_queued_per_user": None,
                "min_request_interval_ms": None,
            }
            try:
                validate_quota_ceiling(explicit_policy_check, unbounded)
            except PolicyViolation as exc:
                _raise_policy(exc, actor=actor, target_username=username, request=request)
    _validate_anti_spam_ranges(req, fields_set)

    def _inherit_quota(u_field: str, *p_fields: str) -> Optional[int]:
        if u_field in fields_set:
            return getattr(req, u_field)
        if not is_admin and proj_policies:
            caps = [
                int(p[pf])
                for p in proj_policies
                for pf in p_fields
                if p.get(pf) is not None
            ]
            return min(caps) if caps else None
        return None

    def _inherit_floor(u_field: str, p_field: str) -> Optional[int]:
        if u_field in fields_set:
            return getattr(req, u_field)
        if not is_admin and proj_policies:
            floors = [int(p[p_field]) for p in proj_policies if p.get(p_field) is not None]
            return max(floors) if floors else None
        return None

    rpm_limit = None if hard_deny_llm else _inherit_quota("rpm_limit", "max_rpm_limit")
    tpm_limit = None if hard_deny_llm else _inherit_quota("tpm_limit", "max_tpm_limit")
    daily_token_limit = (
        None if hard_deny_llm else _inherit_quota("daily_token_limit", "max_daily_token_limit")
    )
    max_concurrent = (
        None
        if hard_deny_llm
        else _inherit_quota(
            "max_concurrent_requests", "max_concurrent_per_user", "max_concurrent_requests"
        )
    )
    max_queued = (
        None
        if hard_deny_llm
        else _inherit_quota("max_queued_requests", "max_queued_per_user")
    )
    min_interval_ms = (
        None
        if hard_deny_llm
        else _inherit_floor("min_request_interval_ms", "min_request_interval_ms")
    )
    allowed_models_json = (
        json.dumps([])
        if hard_deny_llm
        else (json.dumps(req.allowed_models) if req.allowed_models is not None else None)
    )
    llm_enabled = 0 if hard_deny_llm else (1 if spec["llm_enabled"] else 0)

    pat_ttl_days: Optional[int] = None
    if req.issue_pat:
        if hard_deny_llm and not is_admin:
            _raise_policy(
                PolicyViolation(403, "llm_forbidden", "Cannot issue PAT for this role."),
                actor=actor,
                target_username=username,
                request=request,
            )
        try:
            pat_ttl_days = _resolve_validated_key_ttl_days(
                req.pat_ttl_days, target_projects, is_admin=is_admin
            )
        except PolicyViolation as exc:
            _raise_policy(exc, actor=actor, target_username=username, request=request)

    now = int(time.time())
    pw_hash = _hash_password(req.password)
    primary_token = f"pb_tok_{secrets.token_hex(12)}"
    allowed_projects_str = ",".join(req_projects)
    primary_project_id = None if req_projects[0] == "*" else req_projects[0]
    raw_pat: Optional[str] = None
    pat_meta: Optional[Dict[str, Any]] = None

    apply_custom_caps = (
        "custom_capabilities" in fields_set
        and req.custom_capabilities is not None
        and not req.reset_capabilities_to_role
    )
    custom_perms_result: Optional[Dict[str, Any]] = None
    try:
        with atomic_txn():
            existing_user = fetchone(
                "SELECT username FROM mcp_accounts WHERE LOWER(username) = LOWER(?)",
                (username,),
            )
            if existing_user:
                raise HTTPException(status_code=409, detail=f"Username '{username}' is already taken.")
            if email:
                existing_email = fetchone(
                    "SELECT username FROM mcp_accounts WHERE LOWER(email) = LOWER(?)",
                    (email,),
                )
                if existing_email:
                    raise HTTPException(status_code=409, detail="Email address is already in use.")

            db.execute(
                """
                INSERT INTO mcp_accounts (
                    username, token, role, allowed_tools, allowed_projects,
                    email, display_name, password_hash, status,
                    failed_login_count, locked_until,
                    managed_by, role_preset, primary_project_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', 0, 0, ?, ?, ?, ?, ?)
                """,
                (
                    username,
                    primary_token,
                    base_role,
                    eff_tools,
                    allowed_projects_str,
                    email,
                    display_name,
                    pw_hash,
                    actor["username"],
                    role_preset,
                    primary_project_id,
                    now,
                    now,
                ),
            )
            init_persona = (
                role_preset
                if role_preset in PERSONA_CAPABILITIES
                else ("admin" if base_role == "admin" else ("trainee" if base_role == "reader" else "developer"))
            )
            db.execute(
                """
                INSERT INTO account_persona_profiles (
                    username, primary_persona, allowed_personas_json,
                    capabilities_json, default_route, ui_preferences_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, '{}', ?)
                ON CONFLICT (username) DO UPDATE SET
                    primary_persona = EXCLUDED.primary_persona,
                    allowed_personas_json = EXCLUDED.allowed_personas_json,
                    capabilities_json = EXCLUDED.capabilities_json,
                    default_route = EXCLUDED.default_route,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    username,
                    init_persona,
                    json.dumps([init_persona]),
                    json.dumps(list(spec["capabilities"])),
                    spec["default_route"],
                    now,
                ),
            )
            db.execute(
                """
                INSERT INTO user_llm_policies (
                    username, llm_enabled, allowed_models_json, rpm_limit, tpm_limit,
                    daily_token_limit, max_concurrent_requests, max_queued_requests,
                    min_request_interval_ms, notes, updated_by, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)
                ON CONFLICT (username) DO UPDATE SET
                    llm_enabled = EXCLUDED.llm_enabled,
                    allowed_models_json = EXCLUDED.allowed_models_json,
                    rpm_limit = EXCLUDED.rpm_limit,
                    tpm_limit = EXCLUDED.tpm_limit,
                    daily_token_limit = EXCLUDED.daily_token_limit,
                    max_concurrent_requests = EXCLUDED.max_concurrent_requests,
                    max_queued_requests = EXCLUDED.max_queued_requests,
                    min_request_interval_ms = EXCLUDED.min_request_interval_ms,
                    updated_by = EXCLUDED.updated_by,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    username,
                    llm_enabled,
                    allowed_models_json,
                    rpm_limit,
                    tpm_limit,
                    daily_token_limit,
                    max_concurrent,
                    max_queued,
                    min_interval_ms,
                    actor["username"],
                    now,
                    now,
                ),
            )
            if apply_custom_caps:
                custom_perms_result = role_catalog.set_user_custom_permissions(
                    username,
                    capabilities=req.custom_capabilities,
                    role_preset=None,
                    reset_to_role_default=False,
                    actor_username=str(actor["username"]),
                    actor_is_admin=is_admin,
                    actor_projects=actor["actor_projects"],
                    actor_capabilities=set(actor.get("capabilities") or ()),
                )
            if req.issue_pat and pat_ttl_days is not None:
                raw_pat, pat_meta = _issue_pat_in_txn(
                    username=username,
                    name="onboarding-pat",
                    role_scope=base_role,
                    allowed_tools=eff_tools,
                    allowed_projects=allowed_projects_str,
                    ttl_days=pat_ttl_days,
                    now=now,
                )
    except PolicyViolation as exc:
        _raise_policy(exc, actor=actor, target_username=username, request=request)

    if custom_perms_result is not None:
        _log_audit(
            "user_permissions_customized",
            "success",
            actor_username=actor["username"],
            target_username=username,
            request=request,
            details={
                "role_preset": custom_perms_result["role_preset"],
                "added_capabilities": custom_perms_result["added_capabilities"],
                "removed_capabilities": custom_perms_result["removed_capabilities"],
                "source": "pm_team_create",
            },
        )

    _log_audit(
        "team_user_created",
        "success",
        actor_username=actor["username"],
        target_username=username,
        request=request,
        details={
            "role_preset": role_preset,
            "allowed_projects": req_projects,
            "issue_pat": bool(req.issue_pat),
            "pat_key_id": pat_meta["key_id"] if pat_meta else None,
        },
    )

    bundle = _load_target_bundle(username)
    assert bundle is not None
    body: Dict[str, Any] = {
        "status": "success",
        "user": _format_user_response(
            bundle["account"], bundle["profile"], bundle["llm_policy"], actor
        ),
    }
    if raw_pat is not None and pat_meta is not None:
        body["api_key"] = raw_pat
        body["key"] = pat_meta
    return JSONResponse(content=body, status_code=201, headers=_NO_STORE_HEADERS)


@router.patch("/users/{username}")
async def patch_team_user(
    username: str, req: TeamUserPatchRequest, request: Request
) -> Dict[str, Any]:
    """Update a managed user's profile, preset, project scope, or LLM policy."""
    actor = _require_team_actor(request)
    _check_read_only()
    is_admin = bool(actor["is_admin"])
    fields_set = getattr(req, "model_fields_set", set())

    bundle = _load_target_bundle(username)
    if bundle is None:
        raise HTTPException(status_code=404, detail=f"Account '{username}' not found.")

    acct = bundle["account"]
    old_llm = bundle.get("llm_policy") or {}
    current_preset, current_projects = _assert_actor_can_mutate_target(actor, bundle, request)

    new_preset = current_preset
    new_spec: Optional[Dict[str, Any]] = None
    if req.role_preset is not None:
        try:
            role_catalog.validate_role_assignment(
                actor["role"], actor["actor_persona"], req.role_preset
            )
            new_spec = _resolve_preset_spec(req.role_preset)
        except PolicyViolation as exc:
            _raise_policy(exc, actor=actor, target_username=username, request=request)
        new_preset = new_spec["role_preset"]
        if (
            (acct.get("role") or "").strip().lower() == "admin"
            and new_spec["base_role"] != "admin"
            and (acct.get("status") or "active").strip().lower() == "active"
            and _count_other_active_admins(username) == 0
        ):
            _raise_policy(
                PolicyViolation(
                    400, "last_admin_protected", "Cannot demote the last active admin account."
                ),
                actor=actor,
                target_username=username,
                request=request,
            )

    if "allowed_projects" in fields_set and req.allowed_projects is not None:
        new_project_list = _clean_project_list(req.allowed_projects)
        if not new_project_list:
            raise HTTPException(status_code=400, detail="allowed_projects must be non-empty.")
        new_projects = set(new_project_list)
        if not is_admin:
            try:
                validate_pm_target_scope(
                    actor["actor_projects"], new_projects, strict_subset=True
                )
            except PolicyViolation as exc:
                _raise_policy(exc, actor=actor, target_username=username, request=request)
        elif "__none__" in new_projects:
            raise HTTPException(status_code=400, detail="allowed_projects cannot contain '__none__'.")
        eff_projects_str = ",".join(new_project_list)
    else:
        new_project_list = sorted(current_projects)
        new_projects = current_projects
        eff_projects_str = str(acct.get("allowed_projects") or "")

    eff_primary_project = acct.get("primary_project_id")
    if "primary_project_id" in fields_set:
        cand_primary = (req.primary_project_id or "").strip() or None
        if cand_primary is not None and "*" not in new_projects and cand_primary not in new_projects:
            raise HTTPException(
                status_code=400,
                detail="primary_project_id must be included in allowed_projects.",
            )
        eff_primary_project = cand_primary
    elif eff_primary_project and "*" not in new_projects and eff_primary_project not in new_projects:
        eff_primary_project = new_project_list[0] if new_project_list else None

    eff_spec = new_spec or _resolve_preset_spec(new_preset)
    has_explicit_tools = (
        ("mcp_tools" in fields_set and req.mcp_tools is not None)
        or ("allowed_tools" in fields_set and req.allowed_tools is not None)
    )
    tools_changed = False
    if new_preset in _HARD_DENY_LLM_PRESETS:
        eff_tools = "__none__"
        tools_changed = str(acct.get("allowed_tools") or "") != "__none__"
    elif req.reset_mcp_tools_to_role or (
        bool(req.reset_capabilities_to_role) and not has_explicit_tools
    ):
        eff_tools = str(eff_spec["allowed_tools"] or "__none__")
        tools_changed = True
    elif has_explicit_tools:
        raw_tools_input = (
            req.mcp_tools
            if ("mcp_tools" in fields_set and req.mcp_tools is not None)
            else req.allowed_tools
        )
        try:
            validated_tools = role_catalog.validate_mcp_tools(
                raw_tools_input,
                actor_is_admin=is_admin,
                role_id=new_preset,
            )
        except PolicyViolation as exc:
            _raise_policy(exc, actor=actor, target_username=username, request=request)
        eff_tools = role_catalog.format_mcp_tools(validated_tools)
        tools_changed = True
    elif new_spec is not None and new_preset != current_preset:
        eff_tools = str(new_spec["allowed_tools"] or "__none__")
        tools_changed = True
    else:
        raw_existing_tools = acct.get("allowed_tools")
        eff_tools = (
            str(raw_existing_tools).strip()
            if (raw_existing_tools is not None and str(raw_existing_tools).strip())
            else str(eff_spec["allowed_tools"] or "__none__")
        )

    # Validate explicit quota/model updates (including explicit None bypass checks)
    policy_check: Dict[str, Any] = {}
    for field_name in (
        "rpm_limit",
        "tpm_limit",
        "daily_token_limit",
        "max_concurrent_requests",
        "max_queued_requests",
        "min_request_interval_ms",
    ):
        if field_name in fields_set:
            policy_check[field_name] = getattr(req, field_name)
    if "allowed_models" in fields_set:
        policy_check["allowed_models"] = req.allowed_models

    proj_policies = [
        _load_project_policy(pid)
        for pid in new_project_list
        if pid not in ("*", "__none__")
    ]
    if policy_check:
        if not is_admin:
            for proj_pol in proj_policies:
                try:
                    validate_quota_ceiling(policy_check, proj_pol)
                except PolicyViolation as exc:
                    _raise_policy(exc, actor=actor, target_username=username, request=request)
        else:
            unbounded = {
                "allow_all_models": 1,
                "max_rpm_limit": None,
                "max_tpm_limit": None,
                "max_daily_token_limit": None,
                "max_concurrent_requests": None,
                "max_concurrent_per_user": None,
                "max_queued_per_user": None,
                "min_request_interval_ms": None,
            }
            try:
                validate_quota_ceiling(policy_check, unbounded)
            except PolicyViolation as exc:
                _raise_policy(exc, actor=actor, target_username=username, request=request)
    _validate_anti_spam_ranges(req, fields_set)

    hard_deny_llm = new_preset in _HARD_DENY_LLM_PRESETS
    new_email = acct.get("email")
    if "email" in fields_set:
        new_email = _normalize_email(req.email)
    new_display_name = acct.get("display_name")
    if "display_name" in fields_set:
        new_display_name = (req.display_name or "").strip() or None

    eff_llm_enabled = (
        0
        if hard_deny_llm
        else (
            (1 if req.llm_enabled else 0)
            if ("llm_enabled" in fields_set and req.llm_enabled is not None)
            else int(old_llm.get("llm_enabled", 1 if eff_spec["llm_enabled"] else 0))
        )
    )
    eff_rpm = (
        None
        if hard_deny_llm
        else (req.rpm_limit if "rpm_limit" in fields_set else old_llm.get("rpm_limit"))
    )
    eff_tpm = (
        None
        if hard_deny_llm
        else (req.tpm_limit if "tpm_limit" in fields_set else old_llm.get("tpm_limit"))
    )
    eff_daily = (
        None
        if hard_deny_llm
        else (
            req.daily_token_limit
            if "daily_token_limit" in fields_set
            else old_llm.get("daily_token_limit")
        )
    )
    eff_concurrent = (
        None
        if hard_deny_llm
        else (
            req.max_concurrent_requests
            if "max_concurrent_requests" in fields_set
            else old_llm.get("max_concurrent_requests")
        )
    )
    eff_queued = (
        None
        if hard_deny_llm
        else (
            req.max_queued_requests
            if "max_queued_requests" in fields_set
            else old_llm.get("max_queued_requests")
        )
    )
    eff_interval_ms = (
        None
        if hard_deny_llm
        else (
            req.min_request_interval_ms
            if "min_request_interval_ms" in fields_set
            else old_llm.get("min_request_interval_ms")
        )
    )
    if hard_deny_llm:
        eff_models_json: Optional[str] = json.dumps([])
    elif "allowed_models" in fields_set:
        eff_models_json = (
            None if req.allowed_models is None else json.dumps(req.allowed_models)
        )
    else:
        eff_models_json = old_llm.get("allowed_models_json")

    eff_notes = req.notes if "notes" in fields_set else old_llm.get("notes")
    now = int(time.time())

    apply_custom_caps = (
        ("custom_capabilities" in fields_set and req.custom_capabilities is not None)
        or bool(req.reset_capabilities_to_role)
    )
    custom_perms_result: Optional[Dict[str, Any]] = None
    try:
        with atomic_txn():
            if "email" in fields_set and new_email:
                clash = fetchone(
                    "SELECT username FROM mcp_accounts WHERE LOWER(email) = LOWER(?) AND username != ?",
                    (new_email, username),
                )
                if clash:
                    raise HTTPException(status_code=409, detail="Email address is already in use.")

            db.execute(
                """
                UPDATE mcp_accounts
                SET role = ?, role_preset = ?, allowed_tools = ?, allowed_projects = ?,
                    primary_project_id = ?, email = ?, display_name = ?, updated_at = ?
                WHERE username = ?
                """,
                (
                    eff_spec["base_role"],
                    new_preset,
                    eff_tools,
                    eff_projects_str,
                    eff_primary_project,
                    new_email,
                    new_display_name,
                    now,
                    username,
                ),
            )
            if new_spec is not None and (
                new_preset != current_preset or bundle.get("profile") is None
            ):
                eff_persona = (
                    new_preset
                    if new_preset in PERSONA_CAPABILITIES
                    else (
                        "admin"
                        if eff_spec["base_role"] == "admin"
                        else ("trainee" if eff_spec["base_role"] == "reader" else "developer")
                    )
                )
                db.execute(
                    """
                    INSERT INTO account_persona_profiles (
                        username, primary_persona, allowed_personas_json,
                        capabilities_json, default_route, ui_preferences_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, '{}', ?)
                    ON CONFLICT (username) DO UPDATE SET
                        primary_persona = EXCLUDED.primary_persona,
                        allowed_personas_json = EXCLUDED.allowed_personas_json,
                        capabilities_json = EXCLUDED.capabilities_json,
                        default_route = EXCLUDED.default_route,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        username,
                        eff_persona,
                        json.dumps([eff_persona]),
                        json.dumps(list(new_spec["capabilities"])),
                        new_spec["default_route"],
                        now,
                    ),
                )
            if tools_changed:
                db.execute(
                    """
                    UPDATE auth_api_keys
                    SET allowed_tools = ?
                    WHERE username = ? AND revoked_at IS NULL
                    """,
                    (eff_tools, username),
                )
            if apply_custom_caps:
                custom_perms_result = role_catalog.set_user_custom_permissions(
                    username,
                    capabilities=(
                        None if req.reset_capabilities_to_role else req.custom_capabilities
                    ),
                    role_preset=None,
                    reset_to_role_default=bool(req.reset_capabilities_to_role),
                    allowed_tools=None,
                    mcp_tools=None,
                    reset_mcp_tools_to_role=bool(req.reset_mcp_tools_to_role),
                    actor_username=str(actor["username"]),
                    actor_is_admin=is_admin,
                    actor_projects=actor["actor_projects"],
                    actor_capabilities=set(actor.get("capabilities") or ()),
                )
            db.execute(
                """
                INSERT INTO user_llm_policies (
                    username, llm_enabled, allowed_models_json, rpm_limit, tpm_limit,
                    daily_token_limit, max_concurrent_requests, max_queued_requests,
                    min_request_interval_ms, notes, updated_by, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (username) DO UPDATE SET
                    llm_enabled = EXCLUDED.llm_enabled,
                    allowed_models_json = EXCLUDED.allowed_models_json,
                    rpm_limit = EXCLUDED.rpm_limit,
                    tpm_limit = EXCLUDED.tpm_limit,
                    daily_token_limit = EXCLUDED.daily_token_limit,
                    max_concurrent_requests = EXCLUDED.max_concurrent_requests,
                    max_queued_requests = EXCLUDED.max_queued_requests,
                    min_request_interval_ms = EXCLUDED.min_request_interval_ms,
                    notes = EXCLUDED.notes,
                    updated_by = EXCLUDED.updated_by,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    username,
                    eff_llm_enabled,
                    eff_models_json,
                    eff_rpm,
                    eff_tpm,
                    eff_daily,
                    eff_concurrent,
                    eff_queued,
                    eff_interval_ms,
                    eff_notes,
                    actor["username"],
                    int(old_llm.get("created_at") or now),
                    now,
                ),
            )
    except PolicyViolation as exc:
        _raise_policy(exc, actor=actor, target_username=username, request=request)

    if custom_perms_result is not None:
        _log_audit(
            "user_permissions_customized",
            "success",
            actor_username=actor["username"],
            target_username=username,
            request=request,
            details={
                "role_preset": custom_perms_result["role_preset"],
                "reset_to_role_default": bool(req.reset_capabilities_to_role),
                "added_capabilities": custom_perms_result["added_capabilities"],
                "removed_capabilities": custom_perms_result["removed_capabilities"],
                "source": "pm_team_patch",
            },
        )

    _log_audit(
        "team_user_updated",
        "success",
        actor_username=actor["username"],
        target_username=username,
        request=request,
        details={"role_preset": new_preset, "fields": sorted(fields_set)},
    )

    updated = _load_target_bundle(username)
    assert updated is not None
    return {
        "status": "success",
        "user": _format_user_response(
            updated["account"], updated["profile"], updated["llm_policy"], actor
        ),
    }


@router.patch("/users/{username}/status")
async def set_team_user_status(
    username: str, req: TeamStatusRequest, request: Request
) -> Dict[str, Any]:
    """Toggle account status between ``active`` and ``suspended`` (admin-only reactivate of ``disabled``)."""
    actor = _require_team_actor(request)
    _check_read_only()
    new_status = (req.status or "").strip().lower()
    if new_status not in ("active", "suspended"):
        raise HTTPException(
            status_code=400,
            detail="Invalid status. Must be 'active' or 'suspended'. Use /offboard for 'disabled'.",
        )

    bundle = _load_target_bundle(username)
    if bundle is None:
        raise HTTPException(status_code=404, detail=f"Account '{username}' not found.")

    acct = bundle["account"]
    _assert_actor_can_mutate_target(actor, bundle, request)

    current_status = (acct.get("status") or "active").strip().lower()
    if current_status == "disabled" and new_status == "active" and not actor["is_admin"]:
        _raise_policy(
            PolicyViolation(
                403,
                "disabled_reactivation_denied",
                "Only administrators may reactivate permanently offboarded ('disabled') accounts.",
            ),
            actor=actor,
            target_username=username,
            request=request,
        )

    if (
        new_status == "suspended"
        and (acct.get("role") or "").strip().lower() == "admin"
        and current_status == "active"
        and _count_other_active_admins(username) == 0
    ):
        _raise_policy(
            PolicyViolation(
                400, "last_admin_protected", "Cannot suspend the last active admin account."
            ),
            actor=actor,
            target_username=username,
            request=request,
        )

    now = int(time.time())
    sessions_revoked = 0
    refresh_revoked = 0
    with atomic_txn():
        if new_status == "suspended":
            db.execute(
                "UPDATE mcp_accounts SET status = 'suspended', updated_at = ? WHERE username = ?",
                (now, username),
            )
            sessions_revoked = execute_rowcount(
                "UPDATE auth_sessions SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL",
                (now, username),
            )
            refresh_revoked = execute_rowcount(
                "UPDATE oauth_refresh_tokens SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL",
                (now, username),
            )
        else:
            db.execute(
                """
                UPDATE mcp_accounts
                SET status = 'active', failed_login_count = 0, locked_until = 0,
                    disabled_at = NULL, disabled_by = NULL, disabled_reason = NULL,
                    updated_at = ?
                WHERE username = ?
                """,
                (now, username),
            )

    _log_audit(
        "team_user_status_changed",
        "success",
        actor_username=actor["username"],
        target_username=username,
        request=request,
        details={
            "previous_status": current_status,
            "status": new_status,
            "sessions_revoked": sessions_revoked,
            "refresh_tokens_revoked": refresh_revoked,
        },
    )
    return {
        "status": "success",
        "username": username,
        "account_status": new_status,
        "sessions_revoked": sessions_revoked,
        "refresh_tokens_revoked": refresh_revoked,
    }


@router.post("/users/{username}/offboard")
async def offboard_team_user(
    username: str, req: TeamOffboardRequest, request: Request
) -> Dict[str, Any]:
    """Execute 1-Click Offboarding Kill Switch for ``username`` (INV-05)."""
    actor = _require_team_actor(request)
    _check_read_only()
    try:
        counts = offboard_user(
            username,
            actor_username=actor["username"],
            actor_role=actor["role"],
            actor_persona=actor["actor_persona"],
            actor_projects=actor["actor_projects"],
            reason=req.reason,
            is_admin=bool(actor["is_admin"]),
        )
    except PolicyViolation as exc:
        # offboard_user already writes the denied audit record
        _raise_policy(exc, actor=actor, target_username=username, request=request, already_logged=True)

    return {"status": "success", "username": username, **counts}


@router.post("/users/{username}/reset-password")
async def reset_team_password(
    username: str, req: TeamResetPasswordRequest, request: Request
) -> Dict[str, Any]:
    """Reset a managed user's password and optionally revoke active sessions/refresh tokens."""
    actor = _require_team_actor(request)
    _check_read_only()
    _validate_password(req.new_password)

    bundle = _load_target_bundle(username)
    if bundle is None:
        raise HTTPException(status_code=404, detail=f"Account '{username}' not found.")
    _assert_actor_can_mutate_target(actor, bundle, request)

    now = int(time.time())
    pw_hash = _hash_password(req.new_password)
    sessions_revoked = 0
    refresh_revoked = 0

    with atomic_txn():
        db.execute(
            """
            UPDATE mcp_accounts
            SET password_hash = ?, failed_login_count = 0, locked_until = 0, updated_at = ?
            WHERE username = ?
            """,
            (pw_hash, now, username),
        )
        if req.revoke_sessions:
            sessions_revoked = execute_rowcount(
                "UPDATE auth_sessions SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL",
                (now, username),
            )
            refresh_revoked = execute_rowcount(
                "UPDATE oauth_refresh_tokens SET revoked_at = ? WHERE username = ? AND revoked_at IS NULL",
                (now, username),
            )

    _log_audit(
        "team_user_password_reset",
        "success",
        actor_username=actor["username"],
        target_username=username,
        request=request,
        details={
            "revoke_sessions": bool(req.revoke_sessions),
            "sessions_revoked": sessions_revoked,
            "refresh_tokens_revoked": refresh_revoked,
        },
    )
    return {
        "status": "success",
        "username": username,
        "sessions_revoked": sessions_revoked,
        "refresh_tokens_revoked": refresh_revoked,
    }


@router.get("/users/{username}/permissions")
async def get_team_user_permissions(username: str, request: Request) -> Dict[str, Any]:
    """Return effective permissions and template diff for a user in caller's scope."""
    actor = _require_team_actor(request)
    bundle = _load_target_bundle(username)
    if bundle is None:
        raise HTTPException(status_code=404, detail=f"Account '{username}' not found.")

    acct = bundle["account"]
    target_preset = _resolve_target_preset(acct, bundle.get("profile"))
    target_projects = _parse_project_set(acct.get("allowed_projects"))
    if not actor["is_admin"]:
        try:
            role_catalog.validate_role_assignment(
                actor["role"], actor["actor_persona"], target_preset
            )
            if (acct.get("role") or "").strip().lower() == "admin":
                raise PolicyViolation(
                    403,
                    "role_escalation_denied",
                    "PM cannot view an admin account's permissions.",
                )
            validate_pm_target_scope(
                actor["actor_projects"], target_projects, strict_subset=False
            )
        except PolicyViolation as exc:
            _raise_policy(exc, actor=actor, target_username=username, request=request)

    return {"status": "success", **role_catalog.get_user_permissions(username)}


@router.put("/users/{username}/permissions")
async def put_team_user_permissions(
    username: str, req: TeamUserPermissionsUpdateRequest, request: Request
) -> Dict[str, Any]:
    """Customize or reset a managed user's effective capabilities and MCP tools."""
    actor = _require_team_actor(request)
    _check_read_only()
    is_admin = bool(actor["is_admin"])
    bundle = _load_target_bundle(username)
    if bundle is None:
        raise HTTPException(status_code=404, detail=f"Account '{username}' not found.")

    _assert_actor_can_mutate_target(actor, bundle, request)

    eff_reset = bool(req.reset_to_role_default or req.reset_capabilities_to_role)
    eff_caps = (
        None
        if eff_reset
        else (req.capabilities if req.capabilities is not None else req.custom_capabilities)
    )
    try:
        result = role_catalog.set_user_custom_permissions(
            username,
            capabilities=eff_caps,
            role_preset=req.role_preset,
            reset_to_role_default=eff_reset,
            allowed_tools=req.allowed_tools,
            mcp_tools=req.mcp_tools,
            reset_mcp_tools_to_role=bool(req.reset_mcp_tools_to_role),
            actor_username=str(actor["username"]),
            actor_is_admin=is_admin,
            actor_projects=actor["actor_projects"],
            actor_capabilities=set(actor.get("capabilities") or ()),
        )
    except PolicyViolation as exc:
        _raise_policy(exc, actor=actor, target_username=username, request=request)

    _log_audit(
        "user_permissions_customized",
        "success",
        actor_username=actor["username"],
        target_username=username,
        request=request,
        details={
            "role_preset": result["role_preset"],
            "reset_to_role_default": eff_reset,
            "reset_mcp_tools_to_role": bool(req.reset_mcp_tools_to_role),
            "added_capabilities": result["added_capabilities"],
            "removed_capabilities": result["removed_capabilities"],
            "added_mcp_tools": result["added_mcp_tools"],
            "removed_mcp_tools": result["removed_mcp_tools"],
            "is_customized": result["is_customized"],
            "source": "pm_team_put_permissions",
        },
    )
    return {"status": "success", **result}


@router.get("/users/{username}/keys")
async def list_team_user_keys(username: str, request: Request) -> Dict[str, Any]:
    """List gateway and PAT key metadata (never hashes or plaintext tokens)."""
    actor = _require_team_actor(request)
    bundle = _load_target_bundle(username)
    if bundle is None:
        raise HTTPException(status_code=404, detail=f"Account '{username}' not found.")

    acct = bundle["account"]
    target_preset = _resolve_target_preset(acct, bundle.get("profile"))
    target_projects = _parse_project_set(acct.get("allowed_projects"))
    if not actor["is_admin"]:
        try:
            role_catalog.validate_role_assignment(
                actor["role"], actor["actor_persona"], target_preset
            )
            if (acct.get("role") or "").strip().lower() == "admin":
                raise PolicyViolation(
                    403, "role_escalation_denied", "PM cannot view an admin account's keys."
                )
            validate_pm_target_scope(
                actor["actor_projects"], target_projects, strict_subset=False
            )
        except PolicyViolation as exc:
            _raise_policy(exc, actor=actor, target_username=username, request=request)

    gw_rows = fetchall(
        """
        SELECT key_id, key_alias, key_prefix, username, project_id,
               device_id, client_type, issued_by,
               expires_at, last_used_at, revoked_at, created_at
        FROM gateway_keys
        WHERE username = ?
        ORDER BY created_at DESC
        """,
        (username,),
    )
    pat_rows = fetchall(
        """
        SELECT key_id, key_prefix, name, username, role_scope,
               allowed_tools, allowed_projects,
               expires_at, last_used_at, revoked_at, created_at
        FROM auth_api_keys
        WHERE username = ?
        ORDER BY created_at DESC
        """,
        (username,),
    )

    if not actor["is_admin"]:
        actor_projects: Set[str] = actor["actor_projects"]
        gw_rows = [
            r for r in gw_rows if r.get("project_id") and str(r["project_id"]) in actor_projects
        ]
        pat_rows = [
            r
            for r in pat_rows
            if _parse_project_set(r.get("allowed_projects"))
            and "*" not in _parse_project_set(r.get("allowed_projects"))
            and _parse_project_set(r.get("allowed_projects")).issubset(actor_projects)
        ]

    return {
        "status": "success",
        "username": username,
        "gateway_keys": gw_rows,
        "api_keys": pat_rows,
    }


@router.post("/users/{username}/keys", status_code=201)
async def provision_team_key(
    username: str, req: TeamKeyProvisionRequest, request: Request
) -> JSONResponse:
    """Provision a scoped expiring ``pb_pat_*`` or ``pb_gw_*`` key; plaintext returned once."""
    actor = _require_team_actor(request)
    _check_read_only()
    is_admin = bool(actor["is_admin"])
    bundle = _load_target_bundle(username)
    if bundle is None:
        raise HTTPException(status_code=404, detail=f"Account '{username}' not found.")

    acct = bundle["account"]
    target_preset, target_projects = _assert_actor_can_mutate_target(actor, bundle, request)

    if (acct.get("status") or "active").strip().lower() != "active":
        raise HTTPException(status_code=400, detail="Cannot provision keys for an inactive account.")

    norm_type = (req.key_type or "pat").strip().lower()
    if norm_type == "gateway":
        norm_type = "gw"
    if norm_type not in ("pat", "gw"):
        raise HTTPException(status_code=400, detail="key_type must be 'pat' or 'gw'.")

    if norm_type == "gw" and target_preset in _HARD_DENY_LLM_PRESETS:
        _raise_policy(
            PolicyViolation(
                403, "llm_forbidden", "Role is not permitted to receive LLM gateway keys."
            ),
            actor=actor,
            target_username=username,
            request=request,
        )

    eff_project_id = (req.project_id or "").strip() or None
    if not eff_project_id:
        primary = acct.get("primary_project_id")
        if primary and str(primary).strip():
            eff_project_id = str(primary).strip()
        elif len(target_projects) == 1 and "*" not in target_projects:
            eff_project_id = next(iter(target_projects))
        else:
            raise HTTPException(status_code=400, detail="project_id is required.")

    if not is_admin:
        if eff_project_id not in actor["actor_projects"] or eff_project_id not in target_projects:
            _raise_policy(
                PolicyViolation(
                    403,
                    "pm_cross_project_denied",
                    f"Project '{eff_project_id}' is outside authorized scope.",
                ),
                actor=actor,
                target_username=username,
                request=request,
            )

    try:
        ttl_days = _resolve_validated_key_ttl_days(
            req.ttl_days, {eff_project_id}, is_admin=is_admin
        )
    except PolicyViolation as exc:
        _raise_policy(exc, actor=actor, target_username=username, request=request)

    now = int(time.time())
    if norm_type == "gw":
        raw_key, key_meta = issue_gateway_key(
            username,
            project_id=eff_project_id,
            ttl_seconds=ttl_days * 86400,
            issued_by=actor["username"],
            client_type="pm_issued",
            key_alias=None,
        )
    else:
        raw_target_tools = acct.get("allowed_tools")
        if target_preset == "auditor":
            eff_tools = "__none__"
        elif raw_target_tools is not None and str(raw_target_tools).strip():
            eff_tools = str(raw_target_tools).strip()
        else:
            eff_tools = str(
                _resolve_preset_spec(target_preset).get("allowed_tools") or "__none__"
            )
        with atomic_txn():
            raw_key, key_meta = _issue_pat_in_txn(
                username=username,
                name=req.name,
                role_scope=str(acct.get("role") or "reader"),
                allowed_tools=eff_tools,
                allowed_projects=eff_project_id,
                ttl_days=ttl_days,
                now=now,
            )

    _log_audit(
        "team_key_provisioned",
        "success",
        actor_username=actor["username"],
        target_username=username,
        request=request,
        details={
            "key_id": key_meta["key_id"],
            "key_type": norm_type,
            "project_id": eff_project_id,
            "ttl_days": ttl_days,
            "expires_at": key_meta["expires_at"],
        },
    )
    return JSONResponse(
        content={
            "status": "success",
            "key_type": norm_type,
            "api_key": raw_key,
            "key": key_meta,
        },
        status_code=201,
        headers=_NO_STORE_HEADERS,
    )


@router.delete("/users/{username}/keys/{key_id}")
async def revoke_team_key(
    username: str, key_id: str, request: Request
) -> Dict[str, Any]:
    """Revoke a single ``gateway_keys`` or ``auth_api_keys`` credential immediately."""
    actor = _require_team_actor(request)
    _check_read_only()
    is_admin = bool(actor["is_admin"])
    bundle = _load_target_bundle(username)
    if bundle is None:
        raise HTTPException(status_code=404, detail=f"Account '{username}' not found.")

    acct = bundle["account"]
    target_preset = _resolve_target_preset(acct, bundle.get("profile"))
    target_projects = _parse_project_set(acct.get("allowed_projects"))

    # INV-01.4 exception: PM may revoke a single key scoped to their own project
    # even for a shared Tier-3 developer, without touching other projects.
    if not is_admin:
        if username == actor["username"]:
            _raise_policy(
                PolicyViolation(403, "self_modify_denied", "PM cannot revoke own key via /pm/team."),
                actor=actor,
                target_username=username,
                request=request,
            )
        try:
            role_catalog.validate_role_assignment(
                actor["role"], actor["actor_persona"], target_preset
            )
            if (acct.get("role") or "").strip().lower() == "admin":
                raise PolicyViolation(
                    403, "role_escalation_denied", "PM cannot revoke an admin account's key."
                )
            validate_pm_target_scope(
                actor["actor_projects"], target_projects, strict_subset=False
            )
        except PolicyViolation as exc:
            _raise_policy(exc, actor=actor, target_username=username, request=request)

    gw_row = fetchone(
        "SELECT key_id, project_id, revoked_at FROM gateway_keys WHERE key_id = ? AND username = ?",
        (key_id, username),
    )
    pat_row = (
        None
        if gw_row is not None
        else fetchone(
            "SELECT key_id, allowed_projects, revoked_at FROM auth_api_keys "
            "WHERE key_id = ? AND username = ?",
            (key_id, username),
        )
    )
    if gw_row is None and pat_row is None:
        raise HTTPException(status_code=404, detail="Key not found.")

    if not is_admin:
        actor_projects: Set[str] = actor["actor_projects"]
        if gw_row is not None:
            kp = str(gw_row.get("project_id") or "").strip()
            if not kp or kp not in actor_projects:
                _raise_policy(
                    PolicyViolation(
                        403,
                        "pm_cross_project_denied",
                        "Gateway key is not scoped to caller's managed projects.",
                    ),
                    actor=actor,
                    target_username=username,
                    request=request,
                )
        elif pat_row is not None:
            k_projects = _parse_project_set(pat_row.get("allowed_projects"))
            try:
                validate_pm_target_scope(actor_projects, k_projects, strict_subset=True)
            except PolicyViolation as exc:
                _raise_policy(exc, actor=actor, target_username=username, request=request)

    now = int(time.time())
    key_table = "gateway_keys" if gw_row is not None else "auth_api_keys"
    key_kind = "gw" if gw_row is not None else "pat"
    with atomic_txn():
        revoked_count = execute_rowcount(
            f"UPDATE {key_table} SET revoked_at = ? "
            "WHERE key_id = ? AND username = ? AND revoked_at IS NULL",
            (now, key_id, username),
        )

    _log_audit(
        "team_key_revoked",
        "success",
        actor_username=actor["username"],
        target_username=username,
        request=request,
        details={"key_id": key_id, "key_type": key_kind, "revoked": revoked_count > 0},
    )
    return {
        "status": "success",
        "username": username,
        "key_id": key_id,
        "key_type": key_kind,
        "revoked": True,
    }


@router.get("/usage")
async def team_usage(
    request: Request,
    project_id: str = Query(...),
    days: int = Query(default=7),
) -> Dict[str, Any]:
    """Return daily token usage, request counts, blocked DLP counts, and top models."""
    actor = _require_team_actor(request)
    clean_pid = _assert_pm_project_access(actor, project_id, request)
    eff_days = max(1, min(365, int(days)))
    start_date = (datetime.now(timezone.utc) - timedelta(days=eff_days - 1)).strftime(
        "%Y-%m-%d"
    )

    rows = fetchall(
        """
        SELECT usage_date, username, project_id, model_alias,
               request_count, blocked_count, error_count,
               prompt_tokens, completion_tokens, total_tokens, updated_at
        FROM gateway_usage_daily
        WHERE project_id = ? AND usage_date >= ?
        ORDER BY usage_date DESC, total_tokens DESC
        """,
        (clean_pid, start_date),
    )

    totals = {
        "request_count": 0,
        "blocked_count": 0,
        "error_count": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
    }
    by_day: Dict[str, Dict[str, int]] = {}
    by_model: Dict[str, Dict[str, int]] = {}
    by_user: Dict[str, Dict[str, int]] = {}

    for r in rows:
        req_c = int(r.get("request_count") or 0)
        blk_c = int(r.get("blocked_count") or 0)
        err_c = int(r.get("error_count") or 0)
        p_tok = int(r.get("prompt_tokens") or 0)
        c_tok = int(r.get("completion_tokens") or 0)
        t_tok = int(r.get("total_tokens") or 0)

        totals["request_count"] += req_c
        totals["blocked_count"] += blk_c
        totals["error_count"] += err_c
        totals["prompt_tokens"] += p_tok
        totals["completion_tokens"] += c_tok
        totals["total_tokens"] += t_tok

        for bucket_map, key in (
            (by_day, str(r.get("usage_date") or "")),
            (by_model, str(r.get("model_alias") or "")),
            (by_user, str(r.get("username") or "")),
        ):
            entry = bucket_map.setdefault(
                key,
                {
                    "request_count": 0,
                    "blocked_count": 0,
                    "error_count": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                },
            )
            entry["request_count"] += req_c
            entry["blocked_count"] += blk_c
            entry["error_count"] += err_c
            entry["prompt_tokens"] += p_tok
            entry["completion_tokens"] += c_tok
            entry["total_tokens"] += t_tok

    top_models = sorted(
        [{"model_alias": k, **v} for k, v in by_model.items()],
        key=lambda x: x["total_tokens"],
        reverse=True,
    )
    return {
        "status": "success",
        "project_id": clean_pid,
        "days": eff_days,
        "start_date": start_date,
        "totals": totals,
        "by_day": [{"usage_date": k, **v} for k, v in sorted(by_day.items())],
        "top_models": top_models,
        "by_user": [
            {"username": k, **v}
            for k, v in sorted(by_user.items(), key=lambda x: x[1]["total_tokens"], reverse=True)
        ],
        "rows": rows,
    }


@router.get("/audit-logs")
async def team_audit_logs(
    request: Request,
    project_id: str = Query(...),
    limit: int = Query(default=100),
) -> Dict[str, Any]:
    """Return gateway and team-scoped auth audit logs strictly for ``project_id``."""
    actor = _require_team_actor(request)
    clean_pid = _assert_pm_project_access(actor, project_id, request)
    eff_limit = max(1, min(500, int(limit)))

    gw_logs = fetchall(
        """
        SELECT id, trace_id, actor_username, role_preset, project_id, key_alias,
               session_id, client_type, client_ip, endpoint, model_alias, upstream_id,
               prompt_tokens, completion_tokens, total_tokens, latency_ms, queue_wait_ms,
               status, http_status, dlp_findings_count, dlp_rules_json,
               input_json, output_json, error_message, created_at
        FROM gateway_audit_logs
        WHERE project_id = ?
        ORDER BY created_at DESC
        LIMIT ?
        """,
        (clean_pid, eff_limit),
    )

    # Identify strictly managed accounts within this project for scoped auth audit logs
    project_accounts = fetchall(
        "SELECT username, role, role_preset, allowed_projects FROM mcp_accounts"
    )
    scoped_users: Set[str] = set()
    admin_users: Set[str] = set()
    actor_projects: Set[str] = actor["actor_projects"]
    for acct in project_accounts:
        uname = str(acct["username"])
        if (acct.get("role") or "").strip().lower() == "admin":
            admin_users.add(uname)
        tp = _parse_project_set(acct.get("allowed_projects"))
        if clean_pid not in tp or "*" in tp or "__none__" in tp:
            continue
        if actor["is_admin"]:
            scoped_users.add(uname)
        else:
            if (acct.get("role") or "").strip().lower() != "admin" and tp.issubset(actor_projects):
                scoped_users.add(uname)

    raw_auth_logs = fetchall(
        """
        SELECT id, event_type, actor_username, target_username,
               ip_address, user_agent, status, details, created_at
        FROM auth_audit_logs
        ORDER BY created_at DESC
        LIMIT ?
        """,
        (eff_limit * 5,),
    )
    auth_logs: List[Dict[str, Any]] = []
    for row in raw_auth_logs:
        details_raw = row.get("details")
        detail_pid: Optional[str] = None
        if isinstance(details_raw, str) and clean_pid in details_raw:
            try:
                parsed = json.loads(details_raw)
                if isinstance(parsed, dict) and parsed.get("project_id") == clean_pid:
                    detail_pid = clean_pid
            except ValueError:
                detail_pid = None

        target_u = str(row.get("target_username") or "")
        actor_u = str(row.get("actor_username") or "")
        if not actor["is_admin"] and target_u in admin_users and actor_u != actor["username"]:
            continue
        if detail_pid == clean_pid or (
            target_u in scoped_users
            and (actor["is_admin"] or actor_u in scoped_users or actor_u == actor["username"])
        ):
            auth_logs.append(row)
            if len(auth_logs) >= eff_limit:
                break

    return {
        "status": "success",
        "project_id": clean_pid,
        "gateway_logs": gw_logs,
        "auth_logs": auth_logs,
    }


@router.get("/live-sessions")
async def team_live_sessions(
    request: Request,
    project_id: Optional[str] = Query(default=None),
    username: Optional[str] = Query(default=None),
) -> JSONResponse:
    """Return live queued/running gateway sessions strictly scoped to caller's projects."""
    actor = _require_team_actor(request)
    is_admin = bool(actor["is_admin"])

    if project_id is not None and project_id.strip():
        clean_pid = _assert_pm_project_access(actor, project_id, request)
        allowed_projects: Optional[Set[str]] = {clean_pid}
    elif is_admin:
        allowed_projects = None
    else:
        allowed_projects = set(actor["actor_projects"])

    clean_username = (
        username.strip() if (username is not None and username.strip()) else None
    )
    snap = live_sessions.snapshot(
        allowed_projects=allowed_projects,
        username=clean_username,
    )

    if not is_admin:
        # Never leak foreign-project user buckets or global spam counters on upstreams.
        active_by_up: Dict[str, Dict[str, int]] = {}
        queued_by_up: Dict[str, Dict[str, int]] = {}
        for sess in snap.get("sessions", []):
            uid = str(sess.get("upstream_id") or "")
            uname = str(sess.get("username") or "")
            if not uid or not uname:
                continue
            target = active_by_up if sess.get("state") == "running" else queued_by_up
            bucket = target.setdefault(uid, {})
            bucket[uname] = bucket.get(uname, 0) + 1

        sanitized_upstreams: List[Dict[str, Any]] = []
        for up in snap.get("upstreams", []):
            uid = str(up.get("upstream_id") or "")
            item = dict(up)
            item["active_by_user"] = active_by_up.get(uid, {})
            item["queued_by_user"] = queued_by_up.get(uid, {})
            item["spam_rejected_total"] = 0
            sanitized_upstreams.append(item)
        snap["upstreams"] = sanitized_upstreams

    return JSONResponse(
        content={"status": "success", **snap},
        headers=_NO_STORE_HEADERS,
    )


@router.post("/live-sessions/{request_id}/cancel")
async def team_cancel_live_session(request_id: str, request: Request) -> JSONResponse:
    """Cancel a live gateway session if it belongs to a project managed by the caller."""
    actor = _require_team_actor(request)
    _check_read_only()
    clean_rid = (request_id or "").strip()
    if not clean_rid or len(clean_rid) > 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in clean_rid):
        raise HTTPException(
            status_code=400,
            detail="Field 'request_id' must be 1-128 printable characters.",
        )

    sessions = live_sessions.snapshot().get("sessions", [])
    match = next((s for s in sessions if s.get("request_id") == clean_rid), None)
    if match is None:
        raise HTTPException(
            status_code=404,
            detail=f"Live session '{clean_rid}' not found.",
        )

    if not actor["is_admin"]:
        session_pid = str(match.get("project_id") or "").strip()
        if not session_pid or session_pid not in actor["actor_projects"]:
            _raise_policy(
                PolicyViolation(
                    403,
                    "pm_cross_project_denied",
                    f"Live session '{clean_rid}' is outside caller's managed projects.",
                ),
                actor=actor,
                target_username=match.get("username"),
                request=request,
            )

    cancelled = live_sessions.cancel_request(clean_rid)
    _log_audit(
        "pm_gateway_session_cancelled",
        "success",
        actor_username=actor["username"],
        target_username=match.get("username"),
        request=request,
        details={
            "request_id": clean_rid,
            "project_id": match.get("project_id"),
            "cancelled": bool(cancelled),
        },
    )
    return JSONResponse(
        content={
            "status": "success",
            "cancelled": bool(cancelled),
            "request_id": clean_rid,
        },
        headers=_NO_STORE_HEADERS,
    )


# ---------------------------------------------------------------------------
# Project-Scoped Membership Management (Spec §5.2, INV-MEM-01..05)
# ---------------------------------------------------------------------------


@router.get("/projects/{project_id:path}/memberships")
async def get_project_memberships_endpoint(
    project_id: str,
    request: Request,
) -> Dict[str, Any]:
    """List project memberships for ``project_id`` (Admin, project PM, or project ``lead``)."""
    actor, clean_pid, _can_grant_lead = _require_project_membership_manager(request, project_id)
    members = list_memberships_for_project(clean_pid)

    if not actor["is_admin"]:
        actor_projects: Set[str] = actor["actor_projects"]
        filtered: List[Dict[str, Any]] = []
        for entry in members:
            if str(entry.get("role") or "").strip().lower() == "admin":
                continue
            item = dict(entry)
            raw_primary = item.get("primary_project_id")
            if raw_primary and str(raw_primary) not in actor_projects:
                item["primary_project_id"] = None
            filtered.append(item)
        members = filtered

    return {
        "status": "success",
        "project_id": clean_pid,
        "memberships": members,
    }


@router.put("/projects/{project_id:path}/memberships/{username}")
async def upsert_project_membership_endpoint(
    project_id: str,
    username: str,
    req: ProjectMembershipUpsertRequest,
    request: Request,
) -> Dict[str, Any]:
    """Grant or update a user's scoped membership role on ``project_id``."""
    actor, clean_pid, can_grant_lead = _require_project_membership_manager(request, project_id)
    _check_read_only()
    target_username = (username or "").strip()
    if not target_username:
        raise HTTPException(status_code=400, detail="username is required.")

    membership_role = (req.membership_role or "").strip().lower()
    if membership_role not in VALID_MEMBERSHIP_ROLES:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Invalid membership_role '{req.membership_role}'. "
                "Allowed values: lead, member, kb_reader, doc_reader."
            ),
        )

    bundle = _load_target_bundle(target_username)
    if bundle is None:
        raise HTTPException(status_code=404, detail=f"Account '{target_username}' not found.")

    acct = bundle["account"]
    target_role = (acct.get("role") or "reader").strip().lower()
    target_preset = _resolve_target_preset(acct, bundle.get("profile"))

    if not actor["is_admin"]:
        if target_username == actor["username"]:
            _raise_policy(
                PolicyViolation(
                    403,
                    "self_modify_denied",
                    "Cannot modify your own project membership via /pm/team.",
                ),
                actor=actor,
                target_username=target_username,
                request=request,
            )
        if target_role == "admin":
            _raise_policy(
                PolicyViolation(
                    403,
                    "role_escalation_denied",
                    "Non-admin cannot modify project memberships for a global admin account.",
                ),
                actor=actor,
                target_username=target_username,
                request=request,
            )
        if membership_role == "lead" and not can_grant_lead:
            _raise_policy(
                PolicyViolation(
                    403,
                    "role_escalation_denied",
                    "Only Admin or a PM holding 'iam:manage_team' on this project may grant 'lead'.",
                ),
                actor=actor,
                target_username=target_username,
                request=request,
            )
        if not can_grant_lead and target_preset == "pm":
            _raise_policy(
                PolicyViolation(
                    403,
                    "role_escalation_denied",
                    "Project lead cannot modify a PM account's project membership.",
                ),
                actor=actor,
                target_username=target_username,
                request=request,
            )

    try:
        saved = upsert_membership(
            target_username,
            clean_pid,
            membership_role,
            granted_by=str(actor["username"]),
            sync_allowed_projects=True,
        )
        sync_account_allowed_projects(target_username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    _log_audit(
        "project_membership_upserted",
        "success",
        actor_username=actor["username"],
        target_username=target_username,
        request=request,
        details={
            "project_id": clean_pid,
            "membership_role": membership_role,
        },
    )
    return {
        "status": "success",
        "project_id": clean_pid,
        "username": target_username,
        "membership": saved,
    }


@router.delete("/projects/{project_id:path}/memberships/{username}")
async def delete_project_membership_endpoint(
    project_id: str,
    username: str,
    request: Request,
) -> Dict[str, Any]:
    """Revoke a user's scoped membership on ``project_id`` and synchronize ``allowed_projects``."""
    actor, clean_pid, can_grant_lead = _require_project_membership_manager(request, project_id)
    _check_read_only()
    target_username = (username or "").strip()
    if not target_username:
        raise HTTPException(status_code=400, detail="username is required.")

    bundle = _load_target_bundle(target_username)
    if bundle is None:
        raise HTTPException(status_code=404, detail=f"Account '{target_username}' not found.")

    acct = bundle["account"]
    target_role = (acct.get("role") or "reader").strip().lower()
    target_preset = _resolve_target_preset(acct, bundle.get("profile"))

    if not actor["is_admin"]:
        if target_username == actor["username"]:
            _raise_policy(
                PolicyViolation(
                    403,
                    "self_modify_denied",
                    "Cannot revoke your own project membership via /pm/team.",
                ),
                actor=actor,
                target_username=target_username,
                request=request,
            )
        if target_role == "admin":
            _raise_policy(
                PolicyViolation(
                    403,
                    "role_escalation_denied",
                    "Non-admin cannot revoke project membership of a global admin account.",
                ),
                actor=actor,
                target_username=target_username,
                request=request,
            )
        if not can_grant_lead and target_preset == "pm":
            _raise_policy(
                PolicyViolation(
                    403,
                    "role_escalation_denied",
                    "Project lead cannot revoke a PM account's project membership.",
                ),
                actor=actor,
                target_username=target_username,
                request=request,
            )

    try:
        revoked = delete_membership(
            target_username,
            clean_pid,
            revoked_by=str(actor["username"]),
            sync_allowed_projects=True,
        )
        sync_account_allowed_projects(target_username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    _log_audit(
        "project_membership_revoked",
        "success",
        actor_username=actor["username"],
        target_username=target_username,
        request=request,
        details={
            "project_id": clean_pid,
            "revoked": bool(revoked),
        },
    )
    return {
        "status": "success",
        "project_id": clean_pid,
        "username": target_username,
        "revoked": bool(revoked),
    }
