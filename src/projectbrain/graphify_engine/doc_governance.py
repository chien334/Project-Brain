# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""M2 Document Governance Workflow Engine for Project-Brain v3.1.0.

Implements:
- `GovernanceAuditHook(AuditHook)`: append-only SHA-256 hash-chained audit log
  (`governance_audit_logs`) with chain verification (`verify_audit_chain`) and querying.
- Project governance policies (`project_governance_policies`, Master DB) with Q1
  mandatory approval + backward-compatibility guard (`should_require_doc_approval`).
- Canonical `(status, approval_status)` document lifecycle state machine & reviews
  (`document_reviews`) with optimistic locking (`expected_state` -> 409),
  `prevent_self_approval` (403), default seed-token block (403), and ADR superseding.
- Unit-level comments (`document_comments`) with strict `internal` vs `client_visible`
  isolation and parent-comment validation.
- Release baselines (`document_baselines`, `document_baseline_items`) with freeze
  immutability (409) and CR Scope Creep delta comparison (`compare_baselines`).
- Document templates (`document_templates`, Master DB with `__global__` fallback) and
  governance notifications feed (`get_notifications_feed`).
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import os
import re
import threading
import time
import uuid
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple, Union

from ..core.db import db
from ..core.tenant_manager import (
    _effective_root_branch,
    is_multi_db_enabled,
    parse_tenant_spec,
    tenant_context,
    tenant_manager,
)
from .v31_contracts import (
    AuditHook,
    NoOpAuditHook,
    get_audit_hook,
    register_audit_hook,
)

logger = logging.getLogger(__name__)


class ConflictError(Exception):
    """Raised on version/state conflicts, optimistic lock mismatches, or frozen mutations (HTTP 409)."""

    status_code: int = 409


class GovernancePermissionError(PermissionError):
    """Raised when governance policy forbids an action, e.g. self-approval or seed token (HTTP 403)."""

    status_code: int = 403


class NotFoundError(LookupError):
    """Raised when a governed document, comment, baseline, or template is missing (HTTP 404)."""

    status_code: int = 404


class ValidationError(ValueError):
    """Raised when governance input validation fails (HTTP 400)."""

    status_code: int = 400


DEFAULT_GOVERNED_ROLES: Tuple[str, ...] = (
    "prd",
    "srs",
    "brd",
    "adr",
    "api_contract",
    "release_notes",
    "test_plan",
    "architecture",
    "spec",
)

VALID_DOC_ACTIONS: Tuple[str, ...] = (
    "submit_review",
    "approve",
    "request_changes",
    "reject",
    "publish",
    "deprecate",
    "archive",
    "restore",
)

VALID_COMMENT_VISIBILITIES: Tuple[str, ...] = ("internal", "client_visible")
VALID_BASELINE_STATUSES: Tuple[str, ...] = ("draft", "frozen", "released", "deprecated")
MAX_CLIENT_COMMENT_LENGTH: int = 4000

_TEMPLATE_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")
_AUDIT_LOCK = threading.RLock()


def _canonical_json(data: Optional[Dict[str, Any]]) -> str:
    return json.dumps(data or {}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw))
    except Exception:
        return default


def _normalize_project_id(project_id: str) -> str:
    raw = str(project_id or "").strip()
    if not raw:
        raise ValidationError("project_id is required")
    if raw == "__global__":
        return "__global__"
    proj, _, _ = parse_tenant_spec(raw, default_branch=_effective_root_branch())
    return proj


def _resolve_doc_scope(
    project_id: str,
    branch: Optional[str] = "main",
    source_id: Optional[str] = None,
) -> Tuple[str, str, str]:
    raw_proj = str(project_id or "").strip()
    if not raw_proj:
        raise ValidationError("project_id is required")
    raw_br = str(branch or "").strip() or _effective_root_branch()
    arg_src = str(source_id).strip() or None if source_id is not None else None
    proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_proj,
        default_branch=raw_br,
        default_source=arg_src,
    )
    if arg_src is not None and "@" not in raw_proj:
        parsed_src = arg_src
    eff_branch = raw_br if (":" in raw_proj and branch is not None and branch != "main") else parsed_br
    eff_source = parsed_src if parsed_src else "__default__"
    return proj, eff_branch, eff_source


def _ctx_source_arg(eff_source: str) -> Optional[str]:
    if not eff_source or eff_source == "__default__":
        return None
    return eff_source


def _env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def compute_audit_entry_hash(
    *,
    prev_hash: str,
    project_id: str,
    entity_type: str,
    entity_key: str,
    action: str,
    actor_username: str,
    status: str,
    created_at: int,
    after_state_json: str,
) -> str:
    """Compute canonical SHA-256 chain hash for a `governance_audit_logs` record."""
    payload = "|".join(
        [
            str(prev_hash),
            str(project_id),
            str(entity_type),
            str(entity_key),
            str(action),
            str(actor_username),
            str(status),
            str(created_at),
            str(after_state_json),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class GovernanceAuditHook(AuditHook):
    """M2 append-only SHA-256 hash-chained `AuditHook` implementation."""

    def record_audit(
        self,
        *,
        project_id: str,
        entity_type: str,
        entity_key: str,
        action: str,
        actor_username: str = "system",
        actor_role: str = "system",
        actor_persona: str = "developer",
        auth_method: str = "internal",
        source_id: str = "__default__",
        branch: str = "main",
        version: Optional[str] = None,
        status: str = "success",
        summary: str = "",
        before_state: Optional[Dict[str, Any]] = None,
        after_state: Optional[Dict[str, Any]] = None,
        credential_id: Optional[str] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> str:
        proj = _normalize_project_id(project_id)
        eff_source = str(source_id or "__default__").strip() or "__default__"
        eff_branch = str(branch or "main").strip() or "main"
        before_json = _canonical_json(before_state)
        after_json = _canonical_json(after_state)
        audit_id = f"aud_{uuid.uuid4().hex}"

        with _AUDIT_LOCK:
            db.connect()
            latest = db.fetchone(
                "SELECT created_at, entry_hash FROM governance_audit_logs "
                "WHERE project_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
                (proj,),
            )
            prev_hash = str(latest["entry_hash"]) if latest and latest.get("entry_hash") else "GENESIS"
            now_ms = int(time.time() * 1000)
            if latest and latest.get("created_at") is not None:
                now_ms = max(now_ms, int(latest["created_at"]) + 1)

            entry_hash = compute_audit_entry_hash(
                prev_hash=prev_hash,
                project_id=proj,
                entity_type=entity_type,
                entity_key=entity_key,
                action=action,
                actor_username=actor_username,
                status=status,
                created_at=now_ms,
                after_state_json=after_json,
            )

            db.execute(
                """
                INSERT INTO governance_audit_logs (
                    id, project_id, source_id, branch, entity_type, entity_key,
                    version, action, actor_username, actor_role, actor_persona,
                    auth_method, credential_id, ip_address, user_agent, status,
                    summary, before_state_json, after_state_json,
                    prev_hash, entry_hash, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    audit_id,
                    proj,
                    eff_source,
                    eff_branch,
                    entity_type,
                    entity_key,
                    version,
                    action,
                    actor_username,
                    actor_role,
                    actor_persona,
                    auth_method,
                    credential_id,
                    ip_address,
                    user_agent,
                    status,
                    summary or "",
                    before_json,
                    after_json,
                    prev_hash,
                    entry_hash,
                    now_ms,
                ),
            )
            db.commit()
        return audit_id


HashChainedAuditService = GovernanceAuditHook

audit_hook = GovernanceAuditHook()
register_audit_hook(audit_hook)


def _emit_audit(
    *,
    project_id: str,
    entity_type: str,
    entity_key: str,
    action: str,
    actor_username: str = "system",
    actor_role: str = "system",
    actor_persona: str = "developer",
    auth_method: str = "internal",
    source_id: str = "__default__",
    branch: str = "main",
    version: Optional[str] = None,
    status: str = "success",
    summary: str = "",
    before_state: Optional[Dict[str, Any]] = None,
    after_state: Optional[Dict[str, Any]] = None,
    credential_id: Optional[str] = None,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> str:
    hook = get_audit_hook()
    target_hook = audit_hook if isinstance(hook, NoOpAuditHook) else hook
    return target_hook.record_audit(
        project_id=project_id,
        entity_type=entity_type,
        entity_key=entity_key,
        action=action,
        actor_username=actor_username,
        actor_role=actor_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        source_id=source_id,
        branch=branch,
        version=version,
        status=status,
        summary=summary,
        before_state=before_state,
        after_state=after_state,
        credential_id=credential_id,
        ip_address=ip_address,
        user_agent=user_agent,
    )


def verify_audit_chain(project_id: str) -> Dict[str, Any]:
    """Verify full SHA-256 hash chain of `governance_audit_logs` for `project_id`."""
    proj = _normalize_project_id(project_id)
    db.connect()
    rows = db.fetchall(
        "SELECT id, project_id, entity_type, entity_key, action, actor_username, "
        "status, after_state_json, prev_hash, entry_hash, created_at "
        "FROM governance_audit_logs WHERE project_id = ? "
        "ORDER BY created_at ASC, id ASC",
        (proj,),
    )
    total = len(rows)
    expected_prev = "GENESIS"
    for row in rows:
        if str(row.get("prev_hash") or "") != expected_prev:
            return {"valid": False, "total_entries": total, "broken_at_id": row.get("id")}
        expected_hash = compute_audit_entry_hash(
            prev_hash=expected_prev,
            project_id=str(row.get("project_id") or ""),
            entity_type=str(row.get("entity_type") or ""),
            entity_key=str(row.get("entity_key") or ""),
            action=str(row.get("action") or ""),
            actor_username=str(row.get("actor_username") or ""),
            status=str(row.get("status") or ""),
            created_at=int(row.get("created_at") or 0),
            after_state_json=str(row.get("after_state_json") or "{}"),
        )
        if str(row.get("entry_hash") or "") != expected_hash:
            return {"valid": False, "total_entries": total, "broken_at_id": row.get("id")}
        expected_prev = expected_hash
    return {"valid": True, "total_entries": total, "broken_at_id": None}


def list_audit_logs(
    project_id: str,
    entity_type: Optional[str] = None,
    entity_key: Optional[str] = None,
    action: Optional[str] = None,
    limit: int = 100,
    *,
    source_id: Optional[str] = None,
    branch: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Query `governance_audit_logs` for a project with optional filters."""
    proj = _normalize_project_id(project_id)
    db.connect()
    clauses = ["project_id = ?"]
    params: List[Any] = [proj]
    if entity_type:
        clauses.append("entity_type = ?")
        params.append(entity_type)
    if entity_key:
        clauses.append("entity_key = ?")
        params.append(entity_key)
    if action:
        clauses.append("action = ?")
        params.append(action)
    if source_id:
        clauses.append("source_id = ?")
        params.append(source_id)
    if branch:
        clauses.append("branch = ?")
        params.append(branch)
    safe_limit = max(1, min(int(limit or 100), 1000))
    params.append(safe_limit)
    rows = db.fetchall(
        f"SELECT * FROM governance_audit_logs WHERE {' AND '.join(clauses)} "
        "ORDER BY created_at DESC, id DESC LIMIT ?",
        tuple(params),
    )
    out: List[Dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["before_state"] = _safe_json_loads(item.get("before_state_json"), {})
        item["after_state"] = _safe_json_loads(item.get("after_state_json"), {})
        out.append(item)
    return out


# =====================================================================
# Project Governance Policies (Master DB, Q1 + Backward Compat Guard)
# =====================================================================


def _fetch_policy_row(project_id: str) -> Optional[Dict[str, Any]]:
    proj = _normalize_project_id(project_id)
    db.connect()
    return db.fetchone(
        "SELECT * FROM project_governance_policies WHERE project_id = ?",
        (proj,),
    )


def _format_policy(project_id: str, row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if row is None:
        env_default = _env_flag("PB_REQUIRE_DOC_APPROVAL") or _env_flag("PB_REQUIRE_REST_AUTH")
        return {
            "project_id": project_id,
            "exists": False,
            "require_doc_approval": env_default,
            "governed_roles": list(DEFAULT_GOVERNED_ROLES),
            "prevent_self_approval": True,
            "require_learning_approval": True,
            "enforce_doc_acl": False,
            "updated_by": "system",
            "updated_at": 0,
        }
    roles = _safe_json_loads(row.get("governed_roles_json"), list(DEFAULT_GOVERNED_ROLES))
    if not isinstance(roles, list):
        roles = list(DEFAULT_GOVERNED_ROLES)
    return {
        "project_id": project_id,
        "exists": True,
        "require_doc_approval": bool(int(row.get("require_doc_approval") or 0)),
        "governed_roles": [str(r).strip().lower() for r in roles if str(r).strip()],
        "prevent_self_approval": bool(int(row.get("prevent_self_approval") if row.get("prevent_self_approval") is not None else 1)),
        "require_learning_approval": bool(int(row.get("require_learning_approval") if row.get("require_learning_approval") is not None else 1)),
        "enforce_doc_acl": bool(int(row.get("enforce_doc_acl") or 0)),
        "updated_by": str(row.get("updated_by") or "system"),
        "updated_at": int(row.get("updated_at") or 0),
    }


def get_governance_policy(project_id: str) -> Dict[str, Any]:
    """Return effective governance policy from Master DB `project_governance_policies`."""
    proj = _normalize_project_id(project_id)
    row = _fetch_policy_row(proj)
    return _format_policy(proj, row)


def upsert_governance_policy(
    project_id: str,
    *,
    require_doc_approval: Optional[bool] = None,
    governed_roles: Optional[Iterable[str]] = None,
    prevent_self_approval: Optional[bool] = None,
    require_learning_approval: Optional[bool] = None,
    enforce_doc_acl: Optional[bool] = None,
    actor_username: str = "system",
    actor_role: str = "admin",
    actor_persona: str = "pm",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """Create or update a project's row in Master DB `project_governance_policies`."""
    proj = _normalize_project_id(project_id)
    existing = _fetch_policy_row(proj)
    before_policy = _format_policy(proj, existing) if existing else None

    if existing is not None:
        cur_req_doc = bool(int(existing.get("require_doc_approval") or 0))
        cur_roles = _safe_json_loads(existing.get("governed_roles_json"), list(DEFAULT_GOVERNED_ROLES))
        cur_self = bool(int(existing.get("prevent_self_approval") if existing.get("prevent_self_approval") is not None else 1))
        cur_learn = bool(int(existing.get("require_learning_approval") if existing.get("require_learning_approval") is not None else 1))
        cur_enforce_acl = bool(int(existing.get("enforce_doc_acl") or 0))
    else:
        cur_req_doc = True
        cur_roles = list(DEFAULT_GOVERNED_ROLES)
        cur_self = True
        cur_learn = True
        cur_enforce_acl = False

    new_req_doc = cur_req_doc if require_doc_approval is None else bool(require_doc_approval)
    if governed_roles is not None:
        new_roles = [str(r).strip().lower() for r in governed_roles if str(r).strip()]
    else:
        new_roles = [str(r).strip().lower() for r in cur_roles if str(r).strip()]
    new_self = cur_self if prevent_self_approval is None else bool(prevent_self_approval)
    new_learn = cur_learn if require_learning_approval is None else bool(require_learning_approval)
    new_enforce_acl = cur_enforce_acl if enforce_doc_acl is None else bool(enforce_doc_acl)

    now_ms = int(time.time() * 1000)
    roles_json = json.dumps(new_roles, ensure_ascii=False)

    db.execute(
        """
        INSERT INTO project_governance_policies (
            project_id, require_doc_approval, governed_roles_json,
            prevent_self_approval, require_learning_approval, enforce_doc_acl,
            updated_by, updated_at
        ) VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT (project_id) DO UPDATE SET
            require_doc_approval = excluded.require_doc_approval,
            governed_roles_json = excluded.governed_roles_json,
            prevent_self_approval = excluded.prevent_self_approval,
            require_learning_approval = excluded.require_learning_approval,
            enforce_doc_acl = excluded.enforce_doc_acl,
            updated_by = excluded.updated_by,
            updated_at = excluded.updated_at
        """,
        (
            proj,
            1 if new_req_doc else 0,
            roles_json,
            1 if new_self else 0,
            1 if new_learn else 0,
            1 if new_enforce_acl else 0,
            actor_username,
            now_ms,
        ),
    )
    db.commit()

    after_policy = get_governance_policy(proj)
    _emit_audit(
        project_id=proj,
        entity_type="governance_policy",
        entity_key=proj,
        action="upsert_policy",
        actor_username=actor_username,
        actor_role=actor_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        before_state=before_policy,
        after_state=after_policy,
        summary=f"Updated governance policy for {proj}",
    )
    return after_policy


def auto_seed_governance_policy_if_needed(
    project_id: str,
    *,
    auth_method: str = "internal",
    is_authenticated: bool = False,
    actor_username: str = "system",
) -> Optional[Dict[str, Any]]:
    """Q1 auto-seed: seed `require_doc_approval=1` only when auth/env flags are active."""
    proj = _normalize_project_id(project_id)
    if _fetch_policy_row(proj) is not None:
        return get_governance_policy(proj)
    should_seed = (
        _env_flag("PB_REQUIRE_REST_AUTH")
        or _env_flag("PB_REQUIRE_DOC_APPROVAL")
        or auth_method == "session"
        or is_authenticated
    )
    if not should_seed:
        return None
    return upsert_governance_policy(
        proj,
        require_doc_approval=True,
        actor_username=actor_username,
        auth_method=auth_method,
    )


def should_require_doc_approval(
    project_id: str,
    *,
    scope: str = "source",
    doc_role: str = "general",
    auth_method: str = "internal",
    is_authenticated: bool = False,
) -> bool:
    """Evaluate Q1 mandatory approval policy with legacy unauthenticated test compatibility."""
    proj = _normalize_project_id(project_id)
    row = _fetch_policy_row(proj)
    if row is not None:
        roles_raw = _safe_json_loads(row.get("governed_roles_json"), list(DEFAULT_GOVERNED_ROLES))
        governed_roles = {str(r).strip().lower() for r in roles_raw if str(r).strip()}
    else:
        governed_roles = set(DEFAULT_GOVERNED_ROLES)

    norm_scope = str(scope or "").strip()
    norm_role = str(doc_role or "").strip().lower()
    is_governed_target = (norm_scope == "project_shared") or (norm_role in governed_roles)
    if not is_governed_target:
        return False

    if _env_flag("PB_REQUIRE_DOC_APPROVAL"):
        return True

    if row is not None:
        return bool(int(row.get("require_doc_approval") or 0))

    if auth_method == "session":
        return True
    if _env_flag("PB_REQUIRE_REST_AUTH") and is_authenticated:
        return True
    return False


# =====================================================================
# Document Lifecycle State Machine & Reviews
# =====================================================================


def get_canonical_lifecycle_state(
    status: Optional[str], approval_status: Optional[str]
) -> str:
    """Map `(status, approval_status)` pair to canonical lifecycle state name."""
    st = str(status or "draft").strip().lower()
    ap = str(approval_status or "auto_approved").strip().lower()
    if st == "draft":
        if ap in ("in_review", "changes_requested", "rejected"):
            return ap
        return "draft"
    if st == "approved":
        return "approved"
    if st == "active":
        return "active"
    if st in ("superseded", "deprecated", "archived"):
        return st
    return st


def _matches_expected_state(
    doc: Dict[str, Any], expected_state: Union[str, Dict[str, Any]]
) -> bool:
    cur_status = str(doc.get("status") or "").strip().lower()
    cur_approval = str(doc.get("approval_status") or "").strip().lower()
    cur_lifecycle = get_canonical_lifecycle_state(cur_status, cur_approval)

    if isinstance(expected_state, dict):
        exp_st = expected_state.get("status")
        exp_ap = expected_state.get("approval_status")
        if exp_st is not None and str(exp_st).strip().lower() != cur_status:
            return False
        if exp_ap is not None and str(exp_ap).strip().lower() != cur_approval:
            return False
        return True

    raw = str(expected_state or "").strip().lower()
    if not raw:
        return True
    if ":" in raw:
        exp_st, exp_ap = [p.strip() for p in raw.split(":", 1)]
        return exp_st == cur_status and exp_ap == cur_approval
    return raw == cur_lifecycle


def _fetch_doc_version_row(
    proj: str, eff_source: str, eff_branch: str, doc_key: str, version: str
) -> Optional[Dict[str, Any]]:
    db.connect()
    with tenant_context(proj, eff_branch, source_id=_ctx_source_arg(eff_source)):
        return db.fetchone(
            "SELECT * FROM document_versions "
            "WHERE project_id = ? AND source_id = ? AND branch = ? "
            "AND doc_key = ? AND version = ?",
            (proj, eff_source, eff_branch, doc_key, version),
        )


def _upsert_document_review(
    *,
    proj: str,
    eff_source: str,
    eff_branch: str,
    doc_key: str,
    version: str,
    reviewer_username: str,
    reviewer_persona: str,
    decision: str,
    comment: str,
    now_ms: int,
) -> str:
    existing = db.fetchone(
        "SELECT id FROM document_reviews "
        "WHERE project_id = ? AND source_id = ? AND branch = ? "
        "AND doc_key = ? AND version = ? AND reviewer_username = ?",
        (proj, eff_source, eff_branch, doc_key, version, reviewer_username),
    )
    review_id = str(existing["id"]) if existing and existing.get("id") else f"rev_{uuid.uuid4().hex}"
    decided_at = None if decision == "pending" else now_ms
    db.execute(
        """
        INSERT INTO document_reviews (
            id, project_id, source_id, branch, doc_key, version,
            reviewer_username, reviewer_persona, decision, comment,
            created_at, decided_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT (project_id, source_id, branch, doc_key, version, reviewer_username)
        DO UPDATE SET
            reviewer_persona = excluded.reviewer_persona,
            decision = excluded.decision,
            comment = excluded.comment,
            decided_at = excluded.decided_at
        """,
        (
            review_id,
            proj,
            eff_source,
            eff_branch,
            doc_key,
            version,
            reviewer_username,
            reviewer_persona,
            decision,
            comment or "",
            now_ms,
            decided_at,
        ),
    )
    return review_id


def _invoke_optional_callback(
    fn: Callable[..., Any], doc_row: Dict[str, Any], context: Dict[str, Any]
) -> Any:
    try:
        sig = inspect.signature(fn)
        params = sig.parameters
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return fn(**context, doc=doc_row)
        accepted = {k: v for k, v in context.items() if k in params}
        if "doc" in params:
            accepted["doc"] = doc_row
        if accepted:
            return fn(**accepted)
        if len(params) == 1:
            return fn(doc_row)
        return fn()
    except TypeError:
        return fn(doc_row)


def transition_document_version(
    project_id: str,
    doc_key: str,
    version: str,
    action: str,
    *,
    branch: str = "main",
    source_id: Optional[str] = None,
    expected_state: Optional[Union[str, Dict[str, Any]]] = None,
    actor_username: str = "system",
    actor_role: str = "collaborator",
    actor_persona: str = "tech_lead",
    auth_method: str = "internal",
    has_default_token: bool = False,
    comment: str = "",
    reviewers: Optional[List[str]] = None,
    supersedes_doc_keys: Optional[List[str]] = None,
    activate_fn: Optional[Callable[..., Any]] = None,
    purge_fn: Optional[Callable[..., Any]] = None,
    credential_id: Optional[str] = None,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute a governed document lifecycle transition with optimistic locking and audit."""
    act = str(action or "").strip().lower()
    if act not in VALID_DOC_ACTIONS:
        raise ValidationError(
            f"Unsupported action '{action}'. Must be one of: {', '.join(VALID_DOC_ACTIONS)}"
        )
    d_key = str(doc_key or "").strip()
    d_ver = str(version or "").strip()
    if not d_key or not d_ver:
        raise ValidationError("doc_key and version are required")

    proj, eff_branch, eff_source = _resolve_doc_scope(
        project_id, branch=branch, source_id=source_id
    )
    doc = _fetch_doc_version_row(proj, eff_source, eff_branch, d_key, d_ver)
    if doc is None:
        raise NotFoundError(
            f"Document version not found: ({proj}, {eff_source}, {eff_branch}, {d_key}, {d_ver})"
        )

    cur_status = str(doc.get("status") or "draft").strip().lower()
    cur_approval = str(doc.get("approval_status") or "auto_approved").strip().lower()
    old_lifecycle = get_canonical_lifecycle_state(cur_status, cur_approval)
    before_state = {
        "status": cur_status,
        "approval_status": cur_approval,
        "lifecycle_state": old_lifecycle,
    }

    if expected_state is not None and not _matches_expected_state(doc, expected_state):
        raise ConflictError(
            f"Optimistic lock conflict: expected '{expected_state}', "
            f"actual '{old_lifecycle}' (status={cur_status}, approval_status={cur_approval})"
        )

    # Seed-token guard on sensitive governance actions (Q1/AC-SEC-03)
    if has_default_token and act in ("approve", "publish", "archive"):
        _emit_audit(
            project_id=proj,
            entity_type="document",
            entity_key=d_key,
            action=act,
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            auth_method=auth_method,
            source_id=eff_source,
            branch=eff_branch,
            version=d_ver,
            status="denied",
            summary=f"Denied {act}: default seed token must be rotated",
            before_state=before_state,
            after_state=before_state,
            credential_id=credential_id,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        raise GovernancePermissionError(
            f"Cannot perform '{act}' using an unrotated default seed token"
        )

    now_ms = int(time.time() * 1000)
    review_id: Optional[str] = None
    superseded_doc_keys: List[str] = []
    superseded_versions: List[str] = []
    callback_result: Any = None

    new_status = cur_status
    new_approval = cur_approval
    approved_by = doc.get("approved_by")
    approved_at = doc.get("approved_at")
    archived_at = doc.get("archived_at")

    if act == "submit_review":
        if cur_status != "draft" or cur_approval not in ("draft", "changes_requested", "rejected"):
            raise ConflictError(
                f"Cannot submit_review from state '{old_lifecycle}'"
            )
        new_status = "draft"
        new_approval = "in_review"
        if reviewers:
            for rev_user in reviewers:
                clean_rev = str(rev_user or "").strip()
                if clean_rev:
                    _upsert_document_review(
                        proj=proj,
                        eff_source=eff_source,
                        eff_branch=eff_branch,
                        doc_key=d_key,
                        version=d_ver,
                        reviewer_username=clean_rev,
                        reviewer_persona="tech_lead",
                        decision="pending",
                        comment="",
                        now_ms=now_ms,
                    )

    elif act in ("approve", "request_changes", "reject"):
        if cur_status != "draft" or cur_approval != "in_review":
            raise ConflictError(
                f"Document must be in 'in_review' state before '{act}' (actual: '{old_lifecycle}')"
            )
        if act == "approve":
            policy = get_governance_policy(proj)
            creator = str(doc.get("created_by_username") or "").strip()
            if policy["prevent_self_approval"] and creator and actor_username.strip() == creator:
                _emit_audit(
                    project_id=proj,
                    entity_type="document",
                    entity_key=d_key,
                    action=act,
                    actor_username=actor_username,
                    actor_role=actor_role,
                    actor_persona=actor_persona,
                    auth_method=auth_method,
                    source_id=eff_source,
                    branch=eff_branch,
                    version=d_ver,
                    status="denied",
                    summary=f"Denied self-approval by {actor_username}",
                    before_state=before_state,
                    after_state=before_state,
                    credential_id=credential_id,
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                raise GovernancePermissionError(
                    f"Self-approval is forbidden: '{actor_username}' created this document version"
                )
            new_status = "approved"
            new_approval = "approved"
            approved_by = actor_username
            approved_at = now_ms
            review_decision = "approved"
        elif act == "request_changes":
            new_status = "draft"
            new_approval = "changes_requested"
            review_decision = "changes_requested"
        else:
            new_status = "draft"
            new_approval = "rejected"
            review_decision = "rejected"

        review_id = _upsert_document_review(
            proj=proj,
            eff_source=eff_source,
            eff_branch=eff_branch,
            doc_key=d_key,
            version=d_ver,
            reviewer_username=actor_username,
            reviewer_persona=actor_persona,
            decision=review_decision,
            comment=comment,
            now_ms=now_ms,
        )

    elif act == "publish":
        if cur_status != "approved" or cur_approval != "approved":
            raise ConflictError(
                f"Document must be in 'approved' state before 'publish' (actual: '{old_lifecycle}')"
            )
        new_status = "active"
        new_approval = "approved"

        # Merge stored supersedes_doc_keys_json with optional explicit parameter
        stored_supersedes = _safe_json_loads(doc.get("supersedes_doc_keys_json"), [])
        if not isinstance(stored_supersedes, list):
            stored_supersedes = []
        merged_supersedes: List[str] = []
        for k in [*stored_supersedes, *(supersedes_doc_keys or [])]:
            clean_k = str(k or "").strip()
            if clean_k and clean_k != d_key and clean_k not in merged_supersedes:
                merged_supersedes.append(clean_k)

        with tenant_context(proj, eff_branch, source_id=_ctx_source_arg(eff_source)):
            prior_active = db.fetchall(
                "SELECT version FROM document_versions "
                "WHERE project_id = ? AND source_id = ? AND branch = ? "
                "AND doc_key = ? AND version != ? AND status = 'active'",
                (proj, eff_source, eff_branch, d_key, d_ver),
            )
            superseded_versions = [str(r["version"]) for r in prior_active if r.get("version")]
            if superseded_versions:
                db.execute(
                    "UPDATE document_versions SET status = 'superseded', updated_at = ? "
                    "WHERE project_id = ? AND source_id = ? AND branch = ? "
                    "AND doc_key = ? AND version != ? AND status = 'active'",
                    (now_ms, proj, eff_source, eff_branch, d_key, d_ver),
                )

            if supersedes_doc_keys is not None:
                db.execute(
                    "UPDATE document_versions SET supersedes_doc_keys_json = ? "
                    "WHERE project_id = ? AND source_id = ? AND branch = ? "
                    "AND doc_key = ? AND version = ?",
                    (
                        json.dumps(merged_supersedes, ensure_ascii=False),
                        proj,
                        eff_source,
                        eff_branch,
                        d_key,
                        d_ver,
                    ),
                )

            for target_k in merged_supersedes:
                active_other = db.fetchall(
                    "SELECT version FROM document_versions "
                    "WHERE project_id = ? AND source_id = ? AND branch = ? "
                    "AND doc_key = ? AND status = 'active'",
                    (proj, eff_source, eff_branch, target_k),
                )
                if active_other:
                    db.execute(
                        "UPDATE document_versions SET status = 'superseded', updated_at = ? "
                        "WHERE project_id = ? AND source_id = ? AND branch = ? "
                        "AND doc_key = ? AND status = 'active'",
                        (now_ms, proj, eff_source, eff_branch, target_k),
                    )
                    superseded_doc_keys.append(target_k)

    elif act == "deprecate":
        if cur_status != "active":
            raise ConflictError(
                f"Only 'active' documents can be deprecated (actual: '{old_lifecycle}')"
            )
        new_status = "deprecated"

    elif act == "archive":
        if cur_status == "archived":
            raise ConflictError("Document version is already archived")
        if is_version_in_frozen_baseline(
            proj, d_key, d_ver, source_id=eff_source, branch=eff_branch
        ):
            raise ConflictError(
                f"Cannot archive ({d_key}, {d_ver}): pinned in a frozen or released baseline"
            )
        new_status = "archived"
        archived_at = now_ms

    elif act == "restore":
        if cur_status not in ("archived", "deprecated"):
            raise ConflictError(
                f"Only 'archived' or 'deprecated' documents can be restored (actual: '{old_lifecycle}')"
            )
        new_status = "draft"
        new_approval = "draft"
        archived_at = None

    with tenant_context(proj, eff_branch, source_id=_ctx_source_arg(eff_source)):
        db.execute(
            "UPDATE document_versions "
            "SET status = ?, approval_status = ?, approved_by = ?, approved_at = ?, "
            "archived_at = ?, updated_at = ? "
            "WHERE project_id = ? AND source_id = ? AND branch = ? AND doc_key = ? AND version = ?",
            (
                new_status,
                new_approval,
                approved_by,
                approved_at,
                archived_at,
                now_ms,
                proj,
                eff_source,
                eff_branch,
                d_key,
                d_ver,
            ),
        )
        db.commit()

    updated_doc = _fetch_doc_version_row(proj, eff_source, eff_branch, d_key, d_ver) or dict(doc)

    if act == "publish" and activate_fn is not None:
        callback_result = _invoke_optional_callback(
            activate_fn,
            updated_doc,
            {
                "project_id": proj,
                "source_id": eff_source,
                "branch": eff_branch,
                "doc_key": d_key,
                "version": d_ver,
                "actor_username": actor_username,
            },
        )
    elif act == "archive" and purge_fn is not None:
        callback_result = _invoke_optional_callback(
            purge_fn,
            updated_doc,
            {
                "project_id": proj,
                "source_id": eff_source,
                "branch": eff_branch,
                "doc_key": d_key,
                "version": d_ver,
                "actor_username": actor_username,
            },
        )

    new_lifecycle = get_canonical_lifecycle_state(new_status, new_approval)
    after_state: Dict[str, Any] = {
        "status": new_status,
        "approval_status": new_approval,
        "lifecycle_state": new_lifecycle,
    }
    if superseded_versions:
        after_state["superseded_versions"] = superseded_versions
    if superseded_doc_keys:
        after_state["superseded_doc_keys"] = superseded_doc_keys

    audit_id = _emit_audit(
        project_id=proj,
        entity_type="document",
        entity_key=d_key,
        action=act,
        actor_username=actor_username,
        actor_role=actor_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        source_id=eff_source,
        branch=eff_branch,
        version=d_ver,
        status="success",
        summary=comment or f"Transition {old_lifecycle} -> {new_lifecycle}",
        before_state=before_state,
        after_state=after_state,
        credential_id=credential_id,
        ip_address=ip_address,
        user_agent=user_agent,
    )

    return {
        "status": "ok",
        "project_id": proj,
        "source_id": eff_source,
        "branch": eff_branch,
        "doc_key": d_key,
        "version": d_ver,
        "action": act,
        "old_state": old_lifecycle,
        "new_state": new_lifecycle,
        "doc_status": new_status,
        "approval_status": new_approval,
        "review_id": review_id,
        "superseded_versions": superseded_versions,
        "superseded_doc_keys": superseded_doc_keys,
        "activation_result": callback_result,
        "audit_id": audit_id,
        "document": updated_doc,
    }


def list_document_reviews(
    project_id: str,
    *,
    doc_key: Optional[str] = None,
    version: Optional[str] = None,
    source_id: Optional[str] = None,
    branch: Optional[str] = None,
    decision: Optional[str] = None,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    """List review records from `document_reviews` for a project."""
    proj = _normalize_project_id(project_id)
    db.connect()
    clauses = ["project_id = ?"]
    params: List[Any] = [proj]
    if doc_key:
        clauses.append("doc_key = ?")
        params.append(doc_key)
    if version:
        clauses.append("version = ?")
        params.append(version)
    if source_id:
        clauses.append("source_id = ?")
        params.append(source_id)
    if branch:
        clauses.append("branch = ?")
        params.append(branch)
    if decision:
        clauses.append("decision = ?")
        params.append(decision)
    safe_limit = max(1, min(int(limit or 100), 1000))
    params.append(safe_limit)
    return db.fetchall(
        f"SELECT * FROM document_reviews WHERE {' AND '.join(clauses)} "
        "ORDER BY created_at DESC LIMIT ?",
        tuple(params),
    )


def get_approval_queue(
    project_id: str,
    *,
    branch: str = "main",
    source_id: Optional[str] = None,
    doc_roles: Optional[List[str]] = None,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    """Return documents currently awaiting review (`status='draft' AND approval_status='in_review'`)."""
    proj, eff_branch, eff_source = _resolve_doc_scope(
        project_id, branch=branch, source_id=source_id
    )
    db.connect()
    clauses = ["project_id = ?", "branch = ?", "status = 'draft'", "approval_status = 'in_review'"]
    params: List[Any] = [proj, eff_branch]
    if source_id is not None:
        clauses.append("source_id = ?")
        params.append(eff_source)
    safe_limit = max(1, min(int(limit or 100), 500))
    with tenant_context(proj, eff_branch, source_id=_ctx_source_arg(eff_source)):
        rows = db.fetchall(
            f"SELECT * FROM document_versions WHERE {' AND '.join(clauses)} "
            "ORDER BY updated_at DESC, created_at DESC LIMIT ?",
            (*params, safe_limit),
        )
    if doc_roles:
        role_set = {str(r).strip().lower() for r in doc_roles if str(r).strip()}
        rows = [r for r in rows if str(r.get("doc_role") or "").strip().lower() in role_set]
    return rows


# =====================================================================
# Unit-Level Comments (document_comments) with Visibility Isolation
# =====================================================================


def create_comment(
    project_id: str,
    doc_key: str,
    version: str,
    body: str,
    *,
    source_id: str = "__default__",
    branch: str = "main",
    unit_index: Optional[int] = None,
    visibility: str = "internal",
    parent_comment_id: Optional[str] = None,
    author_username: str = "system",
    author_persona: str = "developer",
    actor_role: str = "collaborator",
    auth_method: str = "internal",
    is_client: bool = False,
) -> Dict[str, Any]:
    """Create a document/unit comment with strict client visibility & parent validation."""
    proj, eff_branch, eff_source = _resolve_doc_scope(
        project_id, branch=branch, source_id=source_id
    )
    d_key = str(doc_key or "").strip()
    d_ver = str(version or "").strip()
    if not d_key or not d_ver:
        raise ValidationError("doc_key and version are required")

    clean_body = str(body or "").strip()
    if not clean_body:
        raise ValidationError("Comment body cannot be empty")

    if is_client:
        eff_visibility = "client_visible"
        if len(clean_body) > MAX_CLIENT_COMMENT_LENGTH:
            raise ValidationError(
                f"Client comment body exceeds {MAX_CLIENT_COMMENT_LENGTH} characters"
            )
        # If the document version row exists, ensure clients cannot comment on drafts/archived
        doc_row = _fetch_doc_version_row(proj, eff_source, eff_branch, d_key, d_ver)
        if doc_row is not None:
            if (
                str(doc_row.get("status") or "").lower() != "active"
                or str(doc_row.get("approval_status") or "").lower()
                not in ("approved", "auto_approved")
            ):
                raise GovernancePermissionError(
                    "Clients may only comment on active, approved document versions"
                )
    else:
        eff_visibility = str(visibility or "internal").strip().lower()
        if eff_visibility not in VALID_COMMENT_VISIBILITIES:
            raise ValidationError(
                f"Invalid visibility '{visibility}'. Must be one of: {', '.join(VALID_COMMENT_VISIBILITIES)}"
            )

    db.connect()
    clean_parent = str(parent_comment_id).strip() if parent_comment_id else None
    if clean_parent:
        parent_row = db.fetchone(
            "SELECT * FROM document_comments WHERE id = ? AND project_id = ?",
            (clean_parent, proj),
        )
        if parent_row is None:
            raise NotFoundError(
                f"Parent comment '{clean_parent}' not found in project '{proj}'"
            )
        if (
            str(parent_row.get("doc_key") or "") != d_key
            or str(parent_row.get("version") or "") != d_ver
        ):
            raise ValidationError(
                "Parent comment does not belong to the same (project_id, doc_key, version)"
            )
        if is_client and str(parent_row.get("visibility") or "") != "client_visible":
            raise GovernancePermissionError(
                "Clients cannot reply to internal comments"
            )

    comment_id = f"cmt_{uuid.uuid4().hex}"
    now_ms = int(time.time() * 1000)
    db.execute(
        """
        INSERT INTO document_comments (
            id, project_id, source_id, branch, doc_key, version,
            unit_index, parent_comment_id, author_username, author_persona,
            visibility, body, status, resolved_by, resolved_at, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            comment_id,
            proj,
            eff_source,
            eff_branch,
            d_key,
            d_ver,
            unit_index,
            clean_parent,
            author_username,
            author_persona,
            eff_visibility,
            clean_body,
            "open",
            None,
            None,
            now_ms,
            now_ms,
        ),
    )
    db.commit()

    created = db.fetchone(
        "SELECT * FROM document_comments WHERE id = ? AND project_id = ?",
        (comment_id, proj),
    )
    _emit_audit(
        project_id=proj,
        entity_type="comment",
        entity_key=d_key,
        action="create_comment",
        actor_username=author_username,
        actor_role=actor_role,
        actor_persona=author_persona,
        auth_method=auth_method,
        source_id=eff_source,
        branch=eff_branch,
        version=d_ver,
        after_state={
            "comment_id": comment_id,
            "visibility": eff_visibility,
            "unit_index": unit_index,
            "parent_comment_id": clean_parent,
        },
        summary=f"Comment {comment_id} ({eff_visibility}) on {d_key}@{d_ver}",
    )
    return dict(created) if created else {"id": comment_id, "project_id": proj}


def list_comments(
    project_id: str,
    doc_key: str,
    version: Optional[str] = None,
    *,
    source_id: Optional[str] = None,
    branch: Optional[str] = None,
    unit_index: Optional[int] = None,
    status: Optional[str] = None,
    visibility: Optional[str] = None,
    client_only: bool = False,
    limit: int = 200,
) -> List[Dict[str, Any]]:
    """List comments for a document/version, enforcing `visibility='client_visible'` when `client_only=True`."""
    proj = _normalize_project_id(project_id)
    d_key = str(doc_key or "").strip()
    if not d_key:
        raise ValidationError("doc_key is required")

    db.connect()
    clauses = ["project_id = ?", "doc_key = ?"]
    params: List[Any] = [proj, d_key]
    if version:
        clauses.append("version = ?")
        params.append(str(version).strip())
    if source_id:
        clauses.append("source_id = ?")
        params.append(str(source_id).strip())
    if branch:
        clauses.append("branch = ?")
        params.append(str(branch).strip())
    if unit_index is not None:
        clauses.append("unit_index = ?")
        params.append(int(unit_index))
    if status:
        clauses.append("status = ?")
        params.append(str(status).strip().lower())
    if client_only:
        clauses.append("visibility = 'client_visible'")
    elif visibility:
        clauses.append("visibility = ?")
        params.append(str(visibility).strip().lower())

    safe_limit = max(1, min(int(limit or 200), 1000))
    params.append(safe_limit)
    return db.fetchall(
        f"SELECT * FROM document_comments WHERE {' AND '.join(clauses)} "
        "ORDER BY created_at ASC, id ASC LIMIT ?",
        tuple(params),
    )


def resolve_comment(
    project_id: str,
    comment_id: str,
    resolved: bool = True,
    *,
    actor_username: str = "system",
    actor_role: str = "collaborator",
    actor_persona: str = "developer",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """Resolve or reopen a comment scoped strictly by `WHERE id = ? AND project_id = ?`."""
    proj = _normalize_project_id(project_id)
    cid = str(comment_id or "").strip()
    if not cid:
        raise ValidationError("comment_id is required")

    db.connect()
    existing = db.fetchone(
        "SELECT * FROM document_comments WHERE id = ? AND project_id = ?",
        (cid, proj),
    )
    if existing is None:
        raise NotFoundError(f"Comment '{cid}' not found in project '{proj}'")

    now_ms = int(time.time() * 1000)
    new_status = "resolved" if resolved else "open"
    resolved_by = actor_username if resolved else None
    resolved_at = now_ms if resolved else None

    db.execute(
        "UPDATE document_comments SET status = ?, resolved_by = ?, resolved_at = ?, updated_at = ? "
        "WHERE id = ? AND project_id = ?",
        (new_status, resolved_by, resolved_at, now_ms, cid, proj),
    )
    db.commit()

    updated = db.fetchone(
        "SELECT * FROM document_comments WHERE id = ? AND project_id = ?",
        (cid, proj),
    )
    _emit_audit(
        project_id=proj,
        entity_type="comment",
        entity_key=str(existing.get("doc_key") or cid),
        action="resolve_comment" if resolved else "reopen_comment",
        actor_username=actor_username,
        actor_role=actor_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        source_id=str(existing.get("source_id") or "__default__"),
        branch=str(existing.get("branch") or "main"),
        version=existing.get("version"),
        before_state={"comment_id": cid, "status": existing.get("status")},
        after_state={"comment_id": cid, "status": new_status, "resolved_by": resolved_by},
        summary=f"Comment {cid} -> {new_status}",
    )
    return dict(updated) if updated else dict(existing)


# =====================================================================
# Release Baselines & CR Scope Creep Compare
# =====================================================================


def _fetch_baseline_row(project_id: str, release_tag: str) -> Optional[Dict[str, Any]]:
    proj = _normalize_project_id(project_id)
    tag = str(release_tag or "").strip()
    if not tag:
        raise ValidationError("release_tag is required")
    db.connect()
    return db.fetchone(
        "SELECT * FROM document_baselines WHERE project_id = ? AND release_tag = ?",
        (proj, tag),
    )


def _fetch_baseline_items(project_id: str, baseline_id: str) -> List[Dict[str, Any]]:
    return db.fetchall(
        "SELECT * FROM document_baseline_items "
        "WHERE project_id = ? AND baseline_id = ? "
        "ORDER BY doc_key ASC, source_id ASC, branch ASC",
        (project_id, baseline_id),
    )


def get_baseline(project_id: str, release_tag: str) -> Optional[Dict[str, Any]]:
    """Fetch a single baseline and its pinned items by `(project_id, release_tag)`."""
    proj = _normalize_project_id(project_id)
    row = _fetch_baseline_row(proj, release_tag)
    if row is None:
        return None
    items = _fetch_baseline_items(proj, str(row["id"]))
    out = dict(row)
    out["items"] = items
    out["item_count"] = len(items)
    return out


def create_baseline(
    project_id: str,
    release_tag: str,
    title: Optional[str] = None,
    *,
    description: str = "",
    client_summary: str = "",
    branch: str = "main",
    items: Optional[List[Dict[str, Any]]] = None,
    actor_username: str = "system",
    actor_role: str = "collaborator",
    actor_persona: str = "pm",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """Create a new draft release baseline and optionally attach initial document items."""
    proj = _normalize_project_id(project_id)
    tag = str(release_tag or "").strip()
    if not tag:
        raise ValidationError("release_tag is required")

    if _fetch_baseline_row(proj, tag) is not None:
        raise ConflictError(f"Baseline '{tag}' already exists for project '{proj}'")

    baseline_id = f"bl_{uuid.uuid4().hex}"
    now_ms = int(time.time() * 1000)
    eff_title = str(title or tag).strip()
    eff_branch = str(branch or "main").strip() or "main"

    db.execute(
        """
        INSERT INTO document_baselines (
            id, project_id, release_tag, title, description, client_summary,
            branch, status, readiness_score, created_by, frozen_by, frozen_at,
            created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            baseline_id,
            proj,
            tag,
            eff_title,
            description or "",
            client_summary or "",
            eff_branch,
            "draft",
            None,
            actor_username,
            None,
            None,
            now_ms,
            now_ms,
        ),
    )
    db.commit()

    _emit_audit(
        project_id=proj,
        entity_type="baseline",
        entity_key=tag,
        action="create_baseline",
        actor_username=actor_username,
        actor_role=actor_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        branch=eff_branch,
        after_state={"baseline_id": baseline_id, "release_tag": tag, "status": "draft"},
        summary=f"Created baseline {tag}",
    )

    if items:
        for item in items:
            add_baseline_item(
                proj,
                tag,
                str(item["doc_key"]),
                str(item["version"]),
                source_id=str(item.get("source_id") or "__default__"),
                branch=str(item.get("branch") or eff_branch),
                doc_role=str(item.get("doc_role") or "general"),
                file_sha256=item.get("file_sha256"),
                approval_status=item.get("approval_status"),
                actor_username=actor_username,
                actor_role=actor_role,
                actor_persona=actor_persona,
                auth_method=auth_method,
            )

    return get_baseline(proj, tag) or {"id": baseline_id, "release_tag": tag, "items": []}


def add_baseline_item(
    project_id: str,
    release_tag: str,
    doc_key: str,
    version: str,
    *,
    source_id: str = "__default__",
    branch: str = "main",
    doc_role: Optional[str] = None,
    file_sha256: Optional[str] = None,
    approval_status: Optional[str] = None,
    actor_username: str = "system",
    actor_role: str = "collaborator",
    actor_persona: str = "pm",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """Pin or update a document version inside a `draft` baseline (409 after freeze)."""
    proj, eff_branch, eff_source = _resolve_doc_scope(
        project_id, branch=branch, source_id=source_id
    )
    d_key = str(doc_key or "").strip()
    d_ver = str(version or "").strip()
    if not d_key or not d_ver:
        raise ValidationError("doc_key and version are required")

    baseline = _fetch_baseline_row(proj, release_tag)
    if baseline is None:
        raise NotFoundError(f"Baseline '{release_tag}' not found in project '{proj}'")

    if str(baseline.get("status") or "").lower() in ("frozen", "released"):
        raise ConflictError(
            f"Baseline '{release_tag}' is {baseline.get('status')}; items are immutable"
        )

    # Enrich metadata from document_versions if present and caller omitted fields
    doc_row = _fetch_doc_version_row(proj, eff_source, eff_branch, d_key, d_ver)
    eff_role = str(doc_role or (doc_row.get("doc_role") if doc_row else None) or "general")
    eff_sha = file_sha256 if file_sha256 is not None else (doc_row.get("file_sha256") if doc_row else None)
    eff_ap = str(approval_status or (doc_row.get("approval_status") if doc_row else None) or "approved")

    baseline_id = str(baseline["id"])
    item_id = f"bli_{uuid.uuid4().hex}"
    now_ms = int(time.time() * 1000)

    db.execute(
        """
        INSERT INTO document_baseline_items (
            id, baseline_id, project_id, source_id, branch, doc_key,
            version, doc_role, file_sha256, approval_status, pinned_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT (baseline_id, source_id, branch, doc_key) DO UPDATE SET
            version = excluded.version,
            doc_role = excluded.doc_role,
            file_sha256 = excluded.file_sha256,
            approval_status = excluded.approval_status,
            pinned_at = excluded.pinned_at
        """,
        (
            item_id,
            baseline_id,
            proj,
            eff_source,
            eff_branch,
            d_key,
            d_ver,
            eff_role,
            eff_sha,
            eff_ap,
            now_ms,
        ),
    )
    db.execute(
        "UPDATE document_baselines SET updated_at = ? WHERE id = ? AND project_id = ?",
        (now_ms, baseline_id, proj),
    )
    db.commit()

    saved = db.fetchone(
        "SELECT * FROM document_baseline_items "
        "WHERE project_id = ? AND baseline_id = ? AND source_id = ? AND branch = ? AND doc_key = ?",
        (proj, baseline_id, eff_source, eff_branch, d_key),
    )
    _emit_audit(
        project_id=proj,
        entity_type="baseline",
        entity_key=release_tag,
        action="add_baseline_item",
        actor_username=actor_username,
        actor_role=actor_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        source_id=eff_source,
        branch=eff_branch,
        version=d_ver,
        after_state={"doc_key": d_key, "version": d_ver, "source_id": eff_source, "branch": eff_branch},
        summary=f"Pinned {d_key}@{d_ver} into baseline {release_tag}",
    )
    return dict(saved) if saved else {"id": item_id, "doc_key": d_key, "version": d_ver}


def remove_baseline_item(
    project_id: str,
    release_tag: str,
    doc_key: str,
    *,
    source_id: str = "__default__",
    branch: str = "main",
    actor_username: str = "system",
    actor_role: str = "collaborator",
    actor_persona: str = "pm",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """Remove a document item from a `draft` baseline (409 after freeze)."""
    proj, eff_branch, eff_source = _resolve_doc_scope(
        project_id, branch=branch, source_id=source_id
    )
    baseline = _fetch_baseline_row(proj, release_tag)
    if baseline is None:
        raise NotFoundError(f"Baseline '{release_tag}' not found in project '{proj}'")
    if str(baseline.get("status") or "").lower() in ("frozen", "released"):
        raise ConflictError(
            f"Baseline '{release_tag}' is {baseline.get('status')}; items are immutable"
        )
    baseline_id = str(baseline["id"])
    existing = db.fetchone(
        "SELECT * FROM document_baseline_items "
        "WHERE project_id = ? AND baseline_id = ? AND source_id = ? AND branch = ? AND doc_key = ?",
        (proj, baseline_id, eff_source, eff_branch, doc_key),
    )
    if existing is None:
        raise NotFoundError(
            f"Baseline item '{doc_key}' not found in baseline '{release_tag}'"
        )
    now_ms = int(time.time() * 1000)
    db.execute(
        "DELETE FROM document_baseline_items "
        "WHERE id = ? AND project_id = ?",
        (existing["id"], proj),
    )
    db.execute(
        "UPDATE document_baselines SET updated_at = ? WHERE id = ? AND project_id = ?",
        (now_ms, baseline_id, proj),
    )
    db.commit()
    _emit_audit(
        project_id=proj,
        entity_type="baseline",
        entity_key=release_tag,
        action="remove_baseline_item",
        actor_username=actor_username,
        actor_role=actor_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        source_id=eff_source,
        branch=eff_branch,
        version=existing.get("version"),
        before_state={"doc_key": doc_key, "version": existing.get("version")},
        after_state={"removed": True},
        summary=f"Removed {doc_key} from baseline {release_tag}",
    )
    return {"removed": True, "doc_key": doc_key, "release_tag": release_tag}


def freeze_baseline(
    project_id: str,
    release_tag: str,
    *,
    target_status: str = "frozen",
    readiness_score: Optional[float] = None,
    client_summary: Optional[str] = None,
    actor_username: str = "system",
    actor_role: str = "collaborator",
    actor_persona: str = "pm",
    auth_method: str = "internal",
    has_default_token: bool = False,
) -> Dict[str, Any]:
    """Transition a baseline to `frozen` or `released` (immutable thereafter)."""
    proj = _normalize_project_id(project_id)
    if has_default_token:
        _emit_audit(
            project_id=proj,
            entity_type="baseline",
            entity_key=release_tag,
            action="freeze_baseline",
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            auth_method=auth_method,
            status="denied",
            summary="Denied freeze_baseline: default seed token must be rotated",
        )
        raise GovernancePermissionError(
            "Cannot freeze baseline using an unrotated default seed token"
        )

    tgt = str(target_status or "frozen").strip().lower()
    if tgt not in ("frozen", "released"):
        raise ValidationError("target_status must be 'frozen' or 'released'")

    baseline = _fetch_baseline_row(proj, release_tag)
    if baseline is None:
        raise NotFoundError(f"Baseline '{release_tag}' not found in project '{proj}'")

    cur_status = str(baseline.get("status") or "draft").strip().lower()
    if tgt == "frozen" and cur_status != "draft":
        raise ConflictError(f"Cannot freeze baseline from status '{cur_status}'")
    if tgt == "released" and cur_status not in ("draft", "frozen"):
        raise ConflictError(f"Cannot release baseline from status '{cur_status}'")

    now_ms = int(time.time() * 1000)
    frozen_by = baseline.get("frozen_by") or actor_username
    frozen_at = baseline.get("frozen_at") or now_ms
    eff_score = readiness_score if readiness_score is not None else baseline.get("readiness_score")
    eff_summary = client_summary if client_summary is not None else baseline.get("client_summary")

    db.execute(
        "UPDATE document_baselines "
        "SET status = ?, frozen_by = ?, frozen_at = ?, readiness_score = ?, "
        "client_summary = ?, updated_at = ? "
        "WHERE id = ? AND project_id = ?",
        (
            tgt,
            frozen_by,
            frozen_at,
            eff_score,
            eff_summary or "",
            now_ms,
            baseline["id"],
            proj,
        ),
    )
    db.commit()

    _emit_audit(
        project_id=proj,
        entity_type="baseline",
        entity_key=release_tag,
        action="freeze_baseline" if tgt == "frozen" else "release_baseline",
        actor_username=actor_username,
        actor_role=actor_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        branch=str(baseline.get("branch") or "main"),
        before_state={"status": cur_status},
        after_state={"status": tgt, "frozen_by": frozen_by, "frozen_at": frozen_at},
        summary=f"Baseline {release_tag}: {cur_status} -> {tgt}",
    )
    return get_baseline(proj, release_tag) or dict(baseline)


def list_baselines(
    project_id: str,
    *,
    status: Optional[str] = None,
    branch: Optional[str] = None,
    include_items: bool = True,
) -> List[Dict[str, Any]]:
    """List release baselines for a project."""
    proj = _normalize_project_id(project_id)
    db.connect()
    clauses = ["project_id = ?"]
    params: List[Any] = [proj]
    if status:
        clauses.append("status = ?")
        params.append(str(status).strip().lower())
    if branch:
        clauses.append("branch = ?")
        params.append(str(branch).strip())

    rows = db.fetchall(
        f"SELECT * FROM document_baselines WHERE {' AND '.join(clauses)} "
        "ORDER BY created_at DESC",
        tuple(params),
    )
    if not include_items or not rows:
        return [dict(r) for r in rows]

    all_items = db.fetchall(
        "SELECT * FROM document_baseline_items WHERE project_id = ? "
        "ORDER BY doc_key ASC, source_id ASC, branch ASC",
        (proj,),
    )
    items_by_bl: Dict[str, List[Dict[str, Any]]] = {}
    for item in all_items:
        items_by_bl.setdefault(str(item["baseline_id"]), []).append(dict(item))

    out: List[Dict[str, Any]] = []
    for row in rows:
        b_dict = dict(row)
        b_items = items_by_bl.get(str(row["id"]), [])
        b_dict["items"] = b_items
        b_dict["item_count"] = len(b_items)
        out.append(b_dict)
    return out


def is_version_in_frozen_baseline(
    project_id: str,
    doc_key: str,
    version: str,
    source_id: Optional[str] = None,
    branch: Optional[str] = None,
) -> bool:
    """Return True if `(doc_key, version)` is pinned in any `frozen` or `released` baseline."""
    proj = _normalize_project_id(project_id)
    db.connect()
    clauses = [
        "i.project_id = ?",
        "i.doc_key = ?",
        "i.version = ?",
        "b.status IN ('frozen', 'released')",
    ]
    params: List[Any] = [proj, str(doc_key).strip(), str(version).strip()]
    if source_id is not None:
        clauses.append("i.source_id = ?")
        params.append(str(source_id).strip() or "__default__")
    if branch is not None:
        clauses.append("i.branch = ?")
        params.append(str(branch).strip() or "main")

    row = db.fetchone(
        "SELECT 1 AS found FROM document_baseline_items i "
        "INNER JOIN document_baselines b "
        "ON i.baseline_id = b.id AND i.project_id = b.project_id "
        f"WHERE {' AND '.join(clauses)} LIMIT 1",
        tuple(params),
    )
    return row is not None


def compare_baselines(
    project_id: str,
    base_tag: str,
    target_tag: str,
) -> Dict[str, Any]:
    """Compare two release baselines and produce a CR / Scope Creep delta report."""
    proj = _normalize_project_id(project_id)
    base_bl = get_baseline(proj, base_tag)
    if base_bl is None:
        raise NotFoundError(f"Base baseline '{base_tag}' not found in project '{proj}'")
    target_bl = get_baseline(proj, target_tag)
    if target_bl is None:
        raise NotFoundError(f"Target baseline '{target_tag}' not found in project '{proj}'")

    same_branch = str(base_bl.get("branch") or "main") == str(target_bl.get("branch") or "main")

    def _item_key(item: Dict[str, Any]) -> Tuple[str, ...]:
        src = str(item.get("source_id") or "__default__")
        dk = str(item.get("doc_key") or "")
        if same_branch:
            return (src, str(item.get("branch") or "main"), dk)
        return (src, dk)

    base_map = {_item_key(it): it for it in base_bl.get("items", [])}
    target_map = {_item_key(it): it for it in target_bl.get("items", [])}

    added_docs: List[Dict[str, Any]] = []
    removed_docs: List[Dict[str, Any]] = []
    changed_docs: List[Dict[str, Any]] = []
    unchanged_docs: List[Dict[str, Any]] = []

    all_keys = sorted(set(base_map.keys()) | set(target_map.keys()))
    for key in all_keys:
        b_item = base_map.get(key)
        t_item = target_map.get(key)
        if b_item is None and t_item is not None:
            added_docs.append(
                {
                    "doc_key": t_item["doc_key"],
                    "source_id": t_item["source_id"],
                    "branch": t_item["branch"],
                    "version": t_item["version"],
                    "doc_role": t_item.get("doc_role") or "general",
                    "file_sha256": t_item.get("file_sha256"),
                    "approval_status": t_item.get("approval_status"),
                }
            )
        elif t_item is None and b_item is not None:
            removed_docs.append(
                {
                    "doc_key": b_item["doc_key"],
                    "source_id": b_item["source_id"],
                    "branch": b_item["branch"],
                    "version": b_item["version"],
                    "doc_role": b_item.get("doc_role") or "general",
                    "file_sha256": b_item.get("file_sha256"),
                    "approval_status": b_item.get("approval_status"),
                }
            )
        elif b_item is not None and t_item is not None:
            ver_changed = str(b_item.get("version") or "") != str(t_item.get("version") or "")
            b_sha = b_item.get("file_sha256")
            t_sha = t_item.get("file_sha256")
            sha_changed = bool(b_sha and t_sha and str(b_sha) != str(t_sha))
            if ver_changed or sha_changed:
                changed_docs.append(
                    {
                        "doc_key": t_item["doc_key"],
                        "source_id": t_item["source_id"],
                        "branch": t_item["branch"],
                        "from_version": b_item["version"],
                        "to_version": t_item["version"],
                        "from_sha256": b_sha,
                        "to_sha256": t_sha,
                        "doc_role": t_item.get("doc_role") or b_item.get("doc_role") or "general",
                        "diff_summary": f"{b_item['version']} -> {t_item['version']}",
                    }
                )
            else:
                unchanged_docs.append(
                    {
                        "doc_key": t_item["doc_key"],
                        "source_id": t_item["source_id"],
                        "branch": t_item["branch"],
                        "version": t_item["version"],
                        "doc_role": t_item.get("doc_role") or "general",
                    }
                )

    summary = {
        "base_tag": base_tag,
        "target_tag": target_tag,
        "base_status": base_bl.get("status"),
        "target_status": target_bl.get("status"),
        "added_count": len(added_docs),
        "removed_count": len(removed_docs),
        "changed_count": len(changed_docs),
        "unchanged_count": len(unchanged_docs),
        "total_scope_changes": len(added_docs) + len(removed_docs) + len(changed_docs),
    }

    return {
        "project_id": proj,
        "base_tag": base_tag,
        "target_tag": target_tag,
        "added_docs": added_docs,
        "removed_docs": removed_docs,
        "changed_docs": changed_docs,
        "unchanged_docs": unchanged_docs,
        "summary": summary,
    }


# =====================================================================
# Document Templates (Master DB) & Notifications Feed
# =====================================================================


def list_templates(
    project_id: Optional[str] = None,
    doc_role: Optional[str] = None,
    *,
    target_persona: Optional[str] = None,
    include_overridden_globals: bool = False,
) -> List[Dict[str, Any]]:
    """List templates from Master DB `document_templates` (`__global__` + optional project overrides)."""
    db.connect()
    proj = _normalize_project_id(project_id) if project_id else "__global__"
    clauses: List[str] = []
    params: List[Any] = []

    if proj == "__global__":
        clauses.append("project_id = '__global__'")
    else:
        clauses.append("project_id IN ('__global__', ?)")
        params.append(proj)

    if doc_role:
        clauses.append("doc_role = ?")
        params.append(str(doc_role).strip().lower())
    if target_persona:
        clauses.append("target_persona = ?")
        params.append(str(target_persona).strip().lower())

    rows = db.fetchall(
        f"SELECT * FROM document_templates WHERE {' AND '.join(clauses)} "
        "ORDER BY CASE WHEN project_id = '__global__' THEN 1 ELSE 0 END ASC, template_key ASC",
        tuple(params),
    )

    formatted: List[Dict[str, Any]] = []
    seen_keys: set[str] = set()
    for row in rows:
        tkey = str(row.get("template_key") or "")
        if not include_overridden_globals and tkey in seen_keys:
            continue
        seen_keys.add(tkey)
        item = dict(row)
        item["variables"] = _safe_json_loads(item.get("variables_json"), [])
        item["is_builtin"] = bool(int(item.get("is_builtin") or 0))
        formatted.append(item)
    return formatted


def upsert_template(
    project_id: str,
    template_key: str,
    title: str,
    markdown_template: str,
    *,
    target_persona: str = "ba",
    doc_role: str = "spec",
    description: str = "",
    variables: Optional[List[str]] = None,
    actor_username: str = "system",
    actor_role: str = "collaborator",
    actor_persona: str = "ba",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """Create or update a document template in Master DB `document_templates`."""
    proj = _normalize_project_id(project_id)
    tkey = str(template_key or "").strip().lower()
    clean_title = str(title or "").strip()
    clean_md = str(markdown_template or "")
    if not tkey or not clean_title or not clean_md.strip():
        raise ValidationError("template_key, title, and markdown_template are required")

    if variables is None:
        extracted: List[str] = []
        for match in _TEMPLATE_VAR_RE.findall(clean_md):
            if match not in extracted:
                extracted.append(match)
        eff_vars = extracted
    else:
        eff_vars = [str(v).strip() for v in variables if str(v).strip()]

    now_ms = int(time.time() * 1000)
    tpl_id = f"tpl_{uuid.uuid4().hex}"
    vars_json = json.dumps(eff_vars, ensure_ascii=False)

    db.connect()
    db.execute(
        """
        INSERT INTO document_templates (
            id, project_id, template_key, title, target_persona, doc_role,
            description, markdown_template, variables_json, is_builtin,
            created_by, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT (project_id, template_key) DO UPDATE SET
            title = excluded.title,
            target_persona = excluded.target_persona,
            doc_role = excluded.doc_role,
            description = excluded.description,
            markdown_template = excluded.markdown_template,
            variables_json = excluded.variables_json,
            updated_at = excluded.updated_at
        """,
        (
            tpl_id,
            proj,
            tkey,
            clean_title,
            str(target_persona or "ba").strip().lower(),
            str(doc_role or "spec").strip().lower(),
            description or "",
            clean_md,
            vars_json,
            0,
            actor_username,
            now_ms,
            now_ms,
        ),
    )
    db.commit()

    saved = db.fetchone(
        "SELECT * FROM document_templates WHERE project_id = ? AND template_key = ?",
        (proj, tkey),
    )
    if proj != "__global__":
        _emit_audit(
            project_id=proj,
            entity_type="template",
            entity_key=tkey,
            action="upsert_template",
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            auth_method=auth_method,
            after_state={"template_key": tkey, "doc_role": doc_role, "target_persona": target_persona},
            summary=f"Upserted template {tkey}",
        )
    out = dict(saved) if saved else {"id": tpl_id, "project_id": proj, "template_key": tkey}
    out["variables"] = _safe_json_loads(out.get("variables_json"), eff_vars)
    out["is_builtin"] = bool(int(out.get("is_builtin") or 0))
    return out


_CLIENT_BLOCKED_ENTITY_TYPES = frozenset(
    {"authz", "persona", "tracker", "waiver", "governance_policy", "template"}
)
_CLIENT_BLOCKED_DOC_ACTIONS = frozenset(
    {"submit_review", "request_changes", "reject", "archive", "deprecate", "restore"}
)


def _is_client_visible_audit_event(event: Dict[str, Any]) -> bool:
    if str(event.get("status") or "").lower() == "denied":
        return False
    etype = str(event.get("entity_type") or "").lower()
    if etype in _CLIENT_BLOCKED_ENTITY_TYPES:
        return False
    action = str(event.get("action") or "").lower()
    after_state = event.get("after_state") or {}
    if etype == "comment":
        return str(after_state.get("visibility") or "") == "client_visible"
    if etype == "document":
        if action in _CLIENT_BLOCKED_DOC_ACTIONS:
            return False
        if str(after_state.get("status") or "").lower() == "draft":
            return False
        return action == "publish" or str(after_state.get("status") or "").lower() == "active"
    if etype == "baseline":
        return action in ("freeze_baseline", "release_baseline")
    if etype in ("uat_cycle", "uat_execution"):
        return action in ("client_signoff", "signoff")
    if etype in ("feedback", "learned_rule"):
        return str(after_state.get("visibility") or "") == "client_visible"
    return False


def get_notifications_feed(
    project_id: str,
    actor_username: Optional[str] = None,
    client_only: bool = False,
    limit: int = 30,
) -> Dict[str, Any]:
    """Aggregate recent governance audit events and pending review notifications."""
    proj = _normalize_project_id(project_id)
    safe_limit = max(1, min(int(limit or 30), 200))
    fetch_limit = safe_limit * 4 if client_only else safe_limit

    logs = list_audit_logs(proj, limit=fetch_limit)
    items: List[Dict[str, Any]] = []

    for log in logs:
        if client_only and not _is_client_visible_audit_event(log):
            continue
        items.append(
            {
                "id": log["id"],
                "kind": "audit_event",
                "project_id": proj,
                "entity_type": log.get("entity_type"),
                "entity_key": log.get("entity_key"),
                "version": log.get("version"),
                "action": log.get("action"),
                "status": log.get("status"),
                "actor_username": log.get("actor_username"),
                "actor_persona": log.get("actor_persona"),
                "summary": log.get("summary") or "",
                "source_id": log.get("source_id"),
                "branch": log.get("branch"),
                "after_state": log.get("after_state"),
                "created_at": log.get("created_at"),
            }
        )
        if len(items) >= safe_limit:
            break

    if not client_only and actor_username:
        pending_reviews = db.fetchall(
            "SELECT * FROM document_reviews "
            "WHERE project_id = ? AND reviewer_username = ? AND decision = 'pending' "
            "ORDER BY created_at DESC LIMIT ?",
            (proj, actor_username, safe_limit),
        )
        for rev in pending_reviews:
            items.append(
                {
                    "id": rev["id"],
                    "kind": "pending_review",
                    "project_id": proj,
                    "entity_type": "document",
                    "entity_key": rev.get("doc_key"),
                    "version": rev.get("version"),
                    "action": "review_requested",
                    "status": "pending",
                    "actor_username": rev.get("reviewer_username"),
                    "actor_persona": rev.get("reviewer_persona"),
                    "summary": f"Review requested for {rev.get('doc_key')}@{rev.get('version')}",
                    "source_id": rev.get("source_id"),
                    "branch": rev.get("branch"),
                    "after_state": {"decision": "pending"},
                    "created_at": rev.get("created_at"),
                }
            )
        items.sort(key=lambda x: int(x.get("created_at") or 0), reverse=True)
        items = items[:safe_limit]

    return {
        "project_id": proj,
        "client_only": bool(client_only),
        "total": len(items),
        "items": items,
        "notifications": items,
    }


__all__ = [
    "ConflictError",
    "GovernancePermissionError",
    "NotFoundError",
    "ValidationError",
    "DEFAULT_GOVERNED_ROLES",
    "VALID_DOC_ACTIONS",
    "VALID_COMMENT_VISIBILITIES",
    "VALID_BASELINE_STATUSES",
    "MAX_CLIENT_COMMENT_LENGTH",
    "GovernanceAuditHook",
    "HashChainedAuditService",
    "audit_hook",
    "compute_audit_entry_hash",
    "verify_audit_chain",
    "list_audit_logs",
    "get_governance_policy",
    "upsert_governance_policy",
    "auto_seed_governance_policy_if_needed",
    "should_require_doc_approval",
    "get_canonical_lifecycle_state",
    "transition_document_version",
    "list_document_reviews",
    "get_approval_queue",
    "create_comment",
    "list_comments",
    "resolve_comment",
    "create_baseline",
    "add_baseline_item",
    "remove_baseline_item",
    "freeze_baseline",
    "get_baseline",
    "list_baselines",
    "is_version_in_frozen_baseline",
    "compare_baselines",
    "list_templates",
    "upsert_template",
    "get_notifications_feed",
]
