# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""M6 PM Release Intelligence Engine for Project-Brain v3.1.0.

Implements:
- Release Readiness Gate (`compute_release_readiness`) aggregating 6 weighted
  dimensions (UAT 25%, Doc Approval 20%, RTM Coverage 20%, KB Freshness 15%,
  Cross-Source Contracts 10%, Open Critical RCA 10%) with segmented P0..P3 UAT
  metrics, `blocked_pct`, dual QC/Client sign-offs, active unexpired waivers,
  hard-blocker verdict (`GO`, `GO_WITH_WAIVERS`, `CONDITIONAL_GO`, `NO_GO`),
  and `previous_release_tag` `trend_delta`.
- Governed Release Waivers (`create_release_waiver`, `list_release_waivers`,
  `revoke_release_waiver`) with default-token 403 block, mandatory dual
  sign-off for `critical` / `p0_uat` waivers, and hash-chained audit logging.
- Automated Release Notes & Changelog Generator (`generate_release_notes`)
  producing both `technical_markdown` and strictly audience-filtered
  `client_summary` (`visibility_filter="client_visible"`), with optional
  `save_as_doc=True` persistence (`doc_role="release_notes"`).
- Risk & Drift Radar (`get_risk_and_drift_radar`) aggregating `stale_docs`,
  `drifted_relations`, `untested_p0_reqs`, `unapproved_governed_docs`,
  M8 `needs_revalidation_rules`, and `open_critical_rca` with `owner` & `severity`.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from ..core.db import db
from ..core.tenant_manager import (
    _effective_root_branch,
    is_multi_db_enabled,
    parse_tenant_spec,
    tenant_context,
    tenant_manager,
)
from . import ba_rtm, doc_governance, doc_versioning, template_hub
from .kb_linker import UnifiedKBBuilder
from .v31_contracts import get_audit_hook, get_learned_rules_provider, get_uat_status_provider


class ConflictError(Exception):
    """Raised on release waiver or state conflicts (HTTP 409)."""

    status_code: int = 409


class GovernancePermissionError(PermissionError):
    """Raised on waiver permission or dual sign-off violations (HTTP 403)."""

    status_code: int = 403


class NotFoundError(LookupError):
    """Raised when a release waiver or target entity is missing (HTTP 404)."""

    status_code: int = 404


class ValidationError(ValueError):
    """Raised when PM release input validation fails (HTTP 400)."""

    status_code: int = 400


DEFAULT_READINESS_WEIGHTS: Dict[str, float] = {
    "uat": 0.25,
    "doc_approval": 0.20,
    "rtm_coverage": 0.20,
    "kb_freshness": 0.15,
    "cross_source_contracts": 0.10,
    "open_critical_rca": 0.10,
}

_BLOCKER_TYPE_ALIASES: Dict[str, str] = {
    "p0_uat": "p0_uat_fail",
    "p0_uat_fail": "p0_uat_fail",
    "p0_uat_failure": "p0_uat_fail",
    "p0_uat_failures": "p0_uat_fail",
    "critical_rca": "critical_rca",
    "critical_open_rca": "critical_rca",
    "open_critical_rca": "critical_rca",
    "unapproved_doc": "unapproved_doc",
    "unapproved_governed_doc": "unapproved_doc",
    "unapproved_governed_docs": "unapproved_doc",
    "changes_requested_doc": "changes_requested_doc",
    "changes_requested_docs": "changes_requested_doc",
    "contract_drift": "contract_drift",
    "drifted_relation": "contract_drift",
    "threshold": "threshold",
}

_DUAL_SIGNOFF_BLOCKER_TYPES = frozenset({"p0_uat_fail", "critical_rca"})
_VALID_WAIVER_SEVERITIES = frozenset({"critical", "high", "medium", "low"})
_VALID_APPROVER_ROLES = frozenset({"pm", "admin"})
_VALID_SECOND_APPROVER_ROLES = frozenset({"pm", "admin", "tech_lead"})
_CLOSED_RCA_STATUSES = frozenset({"resolved", "closed", "wont_fix"})
_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _now_ms() -> int:
    return int(time.time() * 1000)


def _normalize_timestamp_ms(ts: Optional[int]) -> Optional[int]:
    """Normalize epoch seconds or milliseconds to epoch milliseconds."""
    if ts is None:
        return None
    val = int(ts)
    if 0 < val < 10_000_000_000:
        return val * 1000
    return val


def _normalize_project_branch(
    project_id: str,
    branch: Optional[str] = "main",
) -> Tuple[str, str]:
    raw_proj = str(project_id or "").strip()
    if not raw_proj:
        raise ValidationError("project_id is required")
    raw_br = str(branch or "").strip() or _effective_root_branch()
    proj, _, parsed_br = parse_tenant_spec(raw_proj, default_branch=raw_br)
    eff_branch = raw_br if (":" in raw_proj and branch is not None and branch != "main") else parsed_br
    return proj, eff_branch


def _has_project_root_store(project_id: str) -> bool:
    if not is_multi_db_enabled():
        return True
    root_br = _effective_root_branch()
    return tenant_manager.has_branch(project_id, root_br, source_id="__default__")


def _ensure_project_root_tables(project_id: str, *, write: bool = False) -> None:
    if db.conn is None:
        db.connect()
    root_br = _effective_root_branch()
    if is_multi_db_enabled():
        if write or tenant_manager.has_branch(project_id, root_br, source_id="__default__"):
            t_conn, t_is_pg, _, _ = tenant_manager.get_tenant_connection(
                project_id, root_br, source_id="__default__"
            )
            tenant_manager._ensure_v2_project_root_tables_on_conn(t_conn, t_is_pg)
    elif db.conn is not None:
        tenant_manager._ensure_v2_project_root_tables_on_conn(db.conn, db.is_postgres)


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw))
    except Exception:
        return default


def _normalize_blocker_type(raw_type: str) -> str:
    key = str(raw_type or "").strip().lower()
    if not key:
        raise ValidationError("blocker_type is required")
    canonical = _BLOCKER_TYPE_ALIASES.get(key)
    if not canonical:
        raise ValidationError(
            f"Invalid blocker_type '{raw_type}'; allowed: {sorted(set(_BLOCKER_TYPE_ALIASES.values()))}"
        )
    return canonical


def _emit_audit(
    *,
    project_id: str,
    entity_type: str,
    entity_key: str,
    action: str,
    actor_username: str = "system",
    actor_role: str = "system",
    actor_persona: str = "pm",
    auth_method: str = "internal",
    branch: str = "main",
    status: str = "success",
    summary: str = "",
    before_state: Optional[Dict[str, Any]] = None,
    after_state: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    try:
        hook = get_audit_hook()
        if hook is None:
            return None
        return hook.record_audit(
            project_id=project_id,
            entity_type=entity_type,
            entity_key=entity_key,
            action=action,
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            auth_method=auth_method,
            source_id="__default__",
            branch=branch,
            status=status,
            summary=summary,
            before_state=before_state,
            after_state=after_state,
        )
    except Exception:
        return None


def _collect_project_documents(project_id: str, branch: str) -> List[Dict[str, Any]]:
    """Collect document_versions across default, shared, and registered sub-sources."""
    collected: List[Dict[str, Any]] = []
    try:
        collected.extend(
            doc_versioning.list_documents(
                project_id,
                branch=branch,
                status="all",
                source_id=None,
                include_shared=False,
            )
        )
    except Exception:
        pass
    try:
        collected.extend(
            doc_versioning.list_documents(
                project_id,
                branch=branch,
                status="all",
                source_id="__shared__",
                include_shared=True,
            )
        )
    except Exception:
        pass

    try:
        sources = tenant_manager.list_project_sources(project_id)
    except Exception:
        sources = []

    for src in sources:
        src_id = str(src.get("source_id") or "").strip()
        if not src_id or src_id in ("__default__", "__shared__"):
            continue
        if is_multi_db_enabled() and not tenant_manager.has_branch(
            project_id, branch, source_id=src_id
        ):
            continue
        try:
            collected.extend(
                doc_versioning.list_documents(
                    project_id,
                    branch=branch,
                    status="all",
                    source_id=src_id,
                    include_shared=False,
                )
            )
        except Exception:
            continue

    deduped: List[Dict[str, Any]] = []
    seen: Set[Tuple[str, str, str, str, str]] = set()
    for row in collected:
        sig = (
            str(row.get("project_id") or project_id),
            str(row.get("source_id") or "__default__"),
            str(row.get("branch") or branch),
            str(row.get("doc_key") or ""),
            str(row.get("version") or ""),
        )
        if sig in seen:
            continue
        seen.add(sig)
        deduped.append(row)
    return deduped


def _get_governed_roles_set(project_id: str) -> Set[str]:
    try:
        policy = doc_governance.get_governance_policy(project_id)
        roles = policy.get("governed_roles") or doc_governance.DEFAULT_GOVERNED_ROLES
        return {str(r).strip().lower() for r in roles if str(r).strip()}
    except Exception:
        return {str(r).lower() for r in doc_governance.DEFAULT_GOVERNED_ROLES}


def _classify_governed_docs(
    project_id: str, docs: Sequence[Dict[str, Any]]
) -> Dict[str, Any]:
    governed_roles = _get_governed_roles_set(project_id)
    non_archived = [
        d
        for d in docs
        if str(d.get("status") or "").strip().lower()
        not in ("archived", "superseded", "deprecated")
    ]
    governed: List[Dict[str, Any]] = []
    for d in non_archived:
        role = str(d.get("doc_role") or "general").strip().lower()
        scope = str(d.get("scope") or "source").strip().lower()
        if scope == "project_shared" or role in governed_roles:
            governed.append(d)

    approved_docs: List[Dict[str, Any]] = []
    unapproved_docs: List[Dict[str, Any]] = []
    changes_requested_docs: List[Dict[str, Any]] = []

    for d in governed:
        st = str(d.get("status") or "draft").strip().lower()
        ap = str(d.get("approval_status") or "auto_approved").strip().lower()
        if st in ("active", "approved") and ap in ("approved", "auto_approved"):
            approved_docs.append(d)
        else:
            if ap == "changes_requested":
                changes_requested_docs.append(d)
            else:
                unapproved_docs.append(d)

    return {
        "governed_docs": governed,
        "approved_docs": approved_docs,
        "unapproved_docs": unapproved_docs,
        "changes_requested_docs": changes_requested_docs,
        "active_docs": [
            d
            for d in docs
            if str(d.get("status") or "").strip().lower() == "active"
        ],
    }


def _fetch_p0_failed_uat_executions(
    project_id: str,
    release_tag: Optional[str],
    branch: str,
) -> List[Dict[str, Any]]:
    if not _has_project_root_store(project_id):
        return []
    _ensure_project_root_tables(project_id, write=False)
    clauses = ["project_id = ?"]
    params: List[Any] = [project_id]
    if release_tag is not None and str(release_tag).strip() != "":
        clauses.append("release_tag = ?")
        params.append(str(release_tag).strip())
    if branch is not None and str(branch).strip() != "":
        clauses.append("branch = ?")
        params.append(str(branch).strip())

    with tenant_context(project_id, _effective_root_branch()):
        cycles = db.fetchall(
            f"SELECT * FROM uat_cycles WHERE {' AND '.join(clauses)}",
            tuple(params),
        )
        active_cycles = [
            c for c in cycles if str(c.get("status") or "").lower() != "archived"
        ]
        if not active_cycles:
            return []
        superseded_ids = {
            str(c["parent_cycle_id"])
            for c in active_cycles
            if c.get("parent_cycle_id")
        }
        leaf_cycles = [
            c for c in active_cycles if str(c["id"]) not in superseded_ids
        ] or active_cycles
        cycle_by_id = {str(c["id"]): c for c in leaf_cycles}

        exec_rows = db.fetchall(
            "SELECT * FROM uat_executions "
            "WHERE project_id = ? AND priority = 'P0' AND status = 'fail'",
            (project_id,),
        )

    out: List[Dict[str, Any]] = []
    for row in exec_rows:
        cid = str(row.get("cycle_id") or "")
        if cid in cycle_by_id:
            item = dict(row)
            item["cycle_code"] = cycle_by_id[cid].get("cycle_code")
            out.append(item)
    return out


def _fetch_rca_incidents(project_id: str) -> List[Dict[str, Any]]:
    if not _has_project_root_store(project_id):
        return []
    _ensure_project_root_tables(project_id, write=False)
    with tenant_context(project_id, _effective_root_branch()):
        rows = db.fetchall(
            "SELECT * FROM v3_rca_incidents WHERE project_id = ? ORDER BY last_seen_at DESC",
            (project_id,),
        )
    return [dict(r) for r in rows]


def _fetch_outdated_doc_feedback(project_id: str) -> List[Dict[str, Any]]:
    if not _has_project_root_store(project_id):
        return []
    _ensure_project_root_tables(project_id, write=False)
    with tenant_context(project_id, _effective_root_branch()):
        rows = db.fetchall(
            "SELECT * FROM ai_feedback_records "
            "WHERE project_id = ? AND feedback_type = 'outdated_doc' "
            "AND status IN ('pending_review', 'approved_learned') "
            "ORDER BY created_at DESC",
            (project_id,),
        )
    return [dict(r) for r in rows]


def _fetch_learned_rules(
    project_id: str, *, status: Optional[str] = None
) -> List[Dict[str, Any]]:
    if not _has_project_root_store(project_id):
        return []
    _ensure_project_root_tables(project_id, write=False)
    with tenant_context(project_id, _effective_root_branch()):
        if status:
            rows = db.fetchall(
                "SELECT * FROM learned_knowledge_rules "
                "WHERE project_id = ? AND status = ? ORDER BY updated_at DESC",
                (project_id, status),
            )
        else:
            rows = db.fetchall(
                "SELECT * FROM learned_knowledge_rules WHERE project_id = ? ORDER BY updated_at DESC",
                (project_id,),
            )
    return [dict(r) for r in rows]


def _format_waiver_row(row: Dict[str, Any], *, now_ms: Optional[int] = None) -> Dict[str, Any]:
    eff_now = now_ms if now_ms is not None else _now_ms()
    out = dict(row)
    exp_raw = out.get("expires_at")
    exp_ms = _normalize_timestamp_ms(exp_raw) if exp_raw is not None else None
    is_expired = bool(exp_ms is not None and exp_ms <= eff_now)
    raw_status = str(out.get("status") or "active").strip().lower()
    effective_status = "expired" if (raw_status == "active" and is_expired) else raw_status
    out["expires_at_ms"] = exp_ms
    out["is_expired"] = is_expired
    out["is_active"] = bool(raw_status == "active" and not is_expired)
    out["effective_status"] = effective_status
    out["requested_by"] = out.get("approved_by")
    out["second_approver_username"] = out.get("co_approved_by")
    return out


def _waiver_covers_blocker(
    waiver: Dict[str, Any],
    blocker: Dict[str, Any],
) -> bool:
    w_type = _normalize_blocker_type(str(waiver.get("blocker_type") or ""))
    b_type = str(blocker.get("blocker_type") or "")
    type_matches = (w_type == b_type) or (
        w_type == "unapproved_doc" and b_type == "changes_requested_doc"
    )
    if not type_matches:
        return False

    w_ref = str(waiver.get("blocker_ref") or "").strip()
    if not w_ref:
        return False
    if w_ref in ("*", "all", "ALL"):
        return True
    match_refs: Set[str] = {str(r) for r in blocker.get("match_refs", ()) if r}
    return w_ref in match_refs


def _normalize_weights(weights: Optional[Dict[str, float]]) -> Dict[str, float]:
    merged = dict(DEFAULT_READINESS_WEIGHTS)
    if weights:
        for key, val in weights.items():
            if key in merged and val is not None:
                merged[key] = max(0.0, float(val))
    total = sum(merged.values())
    if total <= 0:
        return dict(DEFAULT_READINESS_WEIGHTS)
    return {k: v / total for k, v in merged.items()}


# ---------------------------------------------------------------------------
# 1. Release Waivers (Governed Dual Sign-Off)
# ---------------------------------------------------------------------------


def create_release_waiver(
    project_id: str,
    release_tag: str,
    blocker_type: str,
    blocker_ref: str,
    severity: str,
    reason: str,
    *,
    requested_by: str,
    approver_role: str = "pm",
    second_approver_username: Optional[str] = None,
    second_approver_role: Optional[str] = None,
    expires_at: Optional[int] = None,
    mitigation_plan: str = "",
    has_default_token: bool = False,
    actor_persona: str = "pm",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """Create a governed release waiver with dual sign-off for critical / P0 blockers."""
    if has_default_token:
        raise GovernancePermissionError(
            "Default seed token cannot be used to create or approve release waivers"
        )

    proj, _ = _normalize_project_branch(project_id)
    r_tag = str(release_tag or "").strip()
    b_ref = str(blocker_ref or "").strip()
    clean_reason = str(reason or "").strip()
    requester = str(requested_by or "").strip()
    eff_role = str(approver_role or "pm").strip().lower()
    eff_severity = str(severity or "high").strip().lower()
    raw_type_lower = str(blocker_type or "").strip().lower()

    if not r_tag:
        raise ValidationError("release_tag is required")
    if not b_ref:
        raise ValidationError("blocker_ref is required")
    if not clean_reason:
        raise ValidationError("reason is required")
    if not requester:
        raise ValidationError("requested_by is required")
    if eff_severity not in _VALID_WAIVER_SEVERITIES:
        raise ValidationError(
            f"Invalid severity '{severity}'; allowed: {sorted(_VALID_WAIVER_SEVERITIES)}"
        )
    if eff_role not in _VALID_APPROVER_ROLES:
        raise GovernancePermissionError(
            f"Role '{approver_role}' is not permitted to approve release waivers"
        )

    canonical_type = _normalize_blocker_type(blocker_type)
    needs_dual_signoff = (
        eff_severity == "critical"
        or raw_type_lower == "p0_uat"
        or canonical_type in _DUAL_SIGNOFF_BLOCKER_TYPES
    )

    co_approver = str(second_approver_username).strip() if second_approver_username else None
    co_role = str(second_approver_role).strip().lower() if second_approver_role else None

    if needs_dual_signoff:
        if not co_approver:
            raise GovernancePermissionError(
                "Dual sign-off required: second_approver_username must be provided for critical or P0 UAT waivers"
            )
        if co_approver.lower() == requester.lower():
            raise GovernancePermissionError(
                "Dual sign-off violation: second_approver_username must be distinct from requested_by"
            )
        if co_role is not None and co_role not in _VALID_SECOND_APPROVER_ROLES:
            raise GovernancePermissionError(
                f"Second approver role '{second_approver_role}' is not permitted for dual sign-off"
            )
    elif co_approver and co_approver.lower() == requester.lower():
        raise GovernancePermissionError(
            "second_approver_username must be distinct from requested_by"
        )

    now_ms = _now_ms()
    if expires_at is None:
        exp_ms = now_ms + (7 * 86400 * 1000)
    else:
        exp_ms = _normalize_timestamp_ms(expires_at) or (now_ms + 7 * 86400 * 1000)

    _ensure_project_root_tables(proj, write=True)
    waiver_id = f"waiv_{uuid.uuid4().hex}"
    mit_plan = str(mitigation_plan or "").strip()

    with tenant_context(proj, _effective_root_branch()):
        db.execute(
            """
            INSERT INTO release_waivers (
                id, project_id, release_tag, blocker_type, blocker_ref,
                severity, reason, mitigation_plan, approved_by, co_approved_by,
                expires_at, status, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                waiver_id,
                proj,
                r_tag,
                canonical_type,
                b_ref,
                eff_severity,
                clean_reason,
                mit_plan,
                requester,
                co_approver,
                exp_ms,
                "active",
                now_ms,
                now_ms,
            ),
        )
        db.commit()
        saved = db.fetchone(
            "SELECT * FROM release_waivers WHERE id = ? AND project_id = ?",
            (waiver_id, proj),
        )

    waiver_dict = _format_waiver_row(dict(saved), now_ms=now_ms)
    _emit_audit(
        project_id=proj,
        entity_type="waiver",
        entity_key=waiver_id,
        action="create_waiver",
        actor_username=requester,
        actor_role=eff_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        summary=f"Created waiver for {canonical_type}:{b_ref} on {r_tag}",
        after_state=waiver_dict,
    )
    return waiver_dict


def list_release_waivers(
    project_id: str,
    release_tag: Optional[str] = None,
    *,
    include_expired: bool = True,
) -> List[Dict[str, Any]]:
    """List release waivers for a project (optionally filtered by release_tag)."""
    proj, _ = _normalize_project_branch(project_id)
    if not _has_project_root_store(proj):
        return []
    _ensure_project_root_tables(proj, write=False)

    clauses = ["project_id = ?"]
    params: List[Any] = [proj]
    if release_tag is not None and str(release_tag).strip():
        clauses.append("release_tag = ?")
        params.append(str(release_tag).strip())

    with tenant_context(proj, _effective_root_branch()):
        rows = db.fetchall(
            f"SELECT * FROM release_waivers WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at DESC",
            tuple(params),
        )

    now_ms = _now_ms()
    result = [_format_waiver_row(r, now_ms=now_ms) for r in rows]
    if not include_expired:
        result = [w for w in result if w["is_active"]]
    return result


def revoke_release_waiver(
    project_id: str,
    waiver_id: str,
    actor_username: str,
    reason: str = "",
    *,
    actor_role: str = "pm",
    has_default_token: bool = False,
) -> Dict[str, Any]:
    """Revoke an existing release waiver enforcing project isolation and audit logging."""
    if has_default_token:
        raise GovernancePermissionError("Default seed token cannot revoke release waivers")

    proj, _ = _normalize_project_branch(project_id)
    wid = str(waiver_id or "").strip()
    actor = str(actor_username or "").strip() or "system"
    if not wid:
        raise ValidationError("waiver_id is required")

    if not _has_project_root_store(proj):
        raise NotFoundError(f"Release waiver '{waiver_id}' not found in project '{proj}'")

    _ensure_project_root_tables(proj, write=True)
    with tenant_context(proj, _effective_root_branch()):
        existing = db.fetchone(
            "SELECT * FROM release_waivers WHERE id = ? AND project_id = ?",
            (wid, proj),
        )
        if existing is None:
            raise NotFoundError(f"Release waiver '{waiver_id}' not found in project '{proj}'")

        now_ms = _now_ms()
        db.execute(
            "UPDATE release_waivers SET status = 'revoked', updated_at = ? "
            "WHERE id = ? AND project_id = ?",
            (now_ms, wid, proj),
        )
        db.commit()
        updated = db.fetchone(
            "SELECT * FROM release_waivers WHERE id = ? AND project_id = ?",
            (wid, proj),
        )

    before_dict = _format_waiver_row(dict(existing), now_ms=now_ms)
    after_dict = _format_waiver_row(dict(updated), now_ms=now_ms)
    _emit_audit(
        project_id=proj,
        entity_type="waiver",
        entity_key=wid,
        action="revoke_waiver",
        actor_username=actor,
        actor_role=actor_role,
        summary=f"Revoked waiver {wid}: {reason}".strip(": "),
        before_state=before_dict,
        after_state=after_dict,
    )
    return after_dict


# ---------------------------------------------------------------------------
# 2. Release Readiness Gate
# ---------------------------------------------------------------------------


def _compute_readiness_snapshot(
    project_id: str,
    release_tag: Optional[str],
    branch: str,
    *,
    weights: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    norm_weights = _normalize_weights(weights)
    now_ms = _now_ms()

    # 1. UAT (25%) via UATStatusProvider
    uat_provider = get_uat_status_provider(fallback_noop=True)
    uat_metrics = uat_provider.get_release_uat_metrics(
        project_id=project_id,
        release_tag=release_tag,
        branch=branch,
    ) or {}
    total_execs = int(uat_metrics.get("total_executions") or 0)
    uat_score = float(uat_metrics.get("overall_pass_rate") or 0.0) if total_execs > 0 else 0.0
    p0_uat_failures = int(
        uat_metrics.get("p0_failures")
        or (uat_metrics.get("by_priority") or {}).get("P0", {}).get("failure_count")
        or 0
    )

    # 2. Doc Approval (20%)
    all_docs = _collect_project_documents(project_id, branch)
    doc_info = _classify_governed_docs(project_id, all_docs)
    governed_docs = doc_info["governed_docs"]
    approved_docs = doc_info["approved_docs"]
    unapproved_docs = doc_info["unapproved_docs"]
    changes_requested_docs = doc_info["changes_requested_docs"]
    total_governed = len(governed_docs)
    doc_approval_score = (
        round((len(approved_docs) / total_governed) * 100.0, 2)
        if total_governed > 0
        else 100.0
    )

    # 3. RTM Coverage (20%)
    rtm_res = ba_rtm.build_rtm(project_id, branch=branch, limit=1000)
    rtm_summary = rtm_res.get("summary") or {}
    rtm_total = int(rtm_summary.get("total") or 0)
    rtm_drifted = int(rtm_summary.get("drifted") or 0)
    rtm_score = float(rtm_summary.get("coverage_pct") or 0.0) if rtm_total > 0 else 100.0

    # 4. KB Freshness (15%)
    active_docs = doc_info["active_docs"]
    outdated_fb = _fetch_outdated_doc_feedback(project_id)
    outdated_doc_keys = {str(f.get("doc_key") or "") for f in outdated_fb if f.get("doc_key")}
    needs_reval_rules = _fetch_learned_rules(project_id, status="needs_revalidation")
    stale_rule_doc_keys = {
        str(r.get("target_doc_key") or "")
        for r in needs_reval_rules
        if r.get("target_doc_key")
    }
    stale_doc_count = 0
    for d in active_docs:
        dk = str(d.get("doc_key") or "")
        if d.get("is_translation_stale") or dk in outdated_doc_keys or dk in stale_rule_doc_keys:
            stale_doc_count += 1
    fresh_docs = max(0, len(active_docs) - stale_doc_count)
    fresh_reqs = max(0, rtm_total - rtm_drifted)

    kb_cov_syms_total = 0
    kb_cov_syms_doc = 0
    try:
        kb_cov = UnifiedKBBuilder().get_kb_coverage_report(project_id, branch)
        kb_cov_syms_total = int(getattr(kb_cov, "total_symbols", 0) or 0)
        kb_cov_syms_doc = int(getattr(kb_cov, "documented_symbols", 0) or 0)
    except Exception:
        pass

    fresh_num = fresh_docs + fresh_reqs + kb_cov_syms_doc
    fresh_den = len(active_docs) + rtm_total + kb_cov_syms_total
    kb_freshness_score = round((fresh_num / fresh_den) * 100.0, 2) if fresh_den > 0 else 100.0

    # 5. Cross-Source Contracts (10%)
    try:
        cs_rels = [
            r
            for r in tenant_manager.list_cross_source_relations(project_id, branch=branch)
            if str(r.get("status") or "").lower() != "rejected"
        ]
    except Exception:
        cs_rels = []
    drifted_cs_rels = [
        r for r in cs_rels if str(r.get("status") or "").lower() in ("drifted", "stale")
    ]
    cs_total = len(cs_rels)
    cs_healthy = max(0, cs_total - len(drifted_cs_rels))
    cross_source_score = round((cs_healthy / cs_total) * 100.0, 2) if cs_total > 0 else 100.0

    # 6. Open Critical/High RCA (10%)
    all_rca = _fetch_rca_incidents(project_id)
    open_rca = [
        r
        for r in all_rca
        if str(r.get("status") or "open").strip().lower() not in _CLOSED_RCA_STATUSES
    ]
    critical_open_rca = [
        r for r in open_rca if str(r.get("severity") or "medium").strip().lower() == "critical"
    ]
    high_open_rca = [
        r for r in open_rca if str(r.get("severity") or "medium").strip().lower() == "high"
    ]
    rca_score = max(
        0.0,
        round(100.0 - (len(critical_open_rca) * 100.0) - (len(high_open_rca) * 25.0), 2),
    )

    weighted_score = round(
        uat_score * norm_weights["uat"]
        + doc_approval_score * norm_weights["doc_approval"]
        + rtm_score * norm_weights["rtm_coverage"]
        + kb_freshness_score * norm_weights["kb_freshness"]
        + cross_source_score * norm_weights["cross_source_contracts"]
        + rca_score * norm_weights["open_critical_rca"],
        2,
    )

    # Hard Blockers enumeration
    hard_blockers: List[Dict[str, Any]] = []

    p0_failed_execs = _fetch_p0_failed_uat_executions(project_id, release_tag, branch)
    for ex in p0_failed_execs:
        eid = str(ex.get("id") or "")
        ccode = str(ex.get("cycle_code") or "")
        title = str(ex.get("title") or "")
        hard_blockers.append(
            {
                "blocker_type": "p0_uat_fail",
                "blocker_ref": eid,
                "severity": "critical",
                "title": title or f"P0 UAT Failure ({eid})",
                "owner": ex.get("executed_by") or "qc_lead",
                "match_refs": sorted(
                    {ref for ref in (eid, ccode, title, "p0_uat", "p0_uat_fail") if ref}
                ),
            }
        )
    if p0_uat_failures > len(p0_failed_execs):
        for idx in range(len(p0_failed_execs), p0_uat_failures):
            synth_ref = f"p0_uat_fail_{idx + 1}"
            hard_blockers.append(
                {
                    "blocker_type": "p0_uat_fail",
                    "blocker_ref": synth_ref,
                    "severity": "critical",
                    "title": f"P0 UAT Failure #{idx + 1}",
                    "owner": "qc_lead",
                    "match_refs": [synth_ref, "p0_uat", "p0_uat_fail"],
                }
            )

    for rca in critical_open_rca:
        iid = str(rca.get("incident_id") or "")
        sig_hash = str(rca.get("signature_hash") or "")
        domain = str(rca.get("fault_domain") or "")
        meta = _safe_json_loads(rca.get("metadata_json"), {})
        hard_blockers.append(
            {
                "blocker_type": "critical_rca",
                "blocker_ref": iid,
                "severity": "critical",
                "title": f"Critical RCA ({domain or iid})",
                "owner": meta.get("owner") or meta.get("assigned_to") or "tech_lead",
                "match_refs": sorted(
                    {ref for ref in (iid, sig_hash, domain, "critical_rca") if ref}
                ),
            }
        )

    for doc in unapproved_docs:
        dk = str(doc.get("doc_key") or "")
        ver = str(doc.get("version") or "")
        did = str(doc.get("id") or "")
        hard_blockers.append(
            {
                "blocker_type": "unapproved_doc",
                "blocker_ref": dk,
                "severity": "high",
                "title": f"Unapproved governed document: {dk} ({ver})",
                "owner": doc.get("owner") or doc.get("created_by_username") or "tech_lead",
                "match_refs": sorted(
                    {ref for ref in (dk, f"{dk}@{ver}" if ver else "", did, "unapproved_doc") if ref}
                ),
            }
        )

    for doc in changes_requested_docs:
        dk = str(doc.get("doc_key") or "")
        ver = str(doc.get("version") or "")
        did = str(doc.get("id") or "")
        hard_blockers.append(
            {
                "blocker_type": "changes_requested_doc",
                "blocker_ref": dk,
                "severity": "high",
                "title": f"Changes requested on governed document: {dk} ({ver})",
                "owner": doc.get("owner") or doc.get("created_by_username") or "tech_lead",
                "match_refs": sorted(
                    {
                        ref
                        for ref in (
                            dk,
                            f"{dk}@{ver}" if ver else "",
                            did,
                            "changes_requested_doc",
                            "unapproved_doc",
                        )
                        if ref
                    }
                ),
            }
        )

    # Evaluate active unexpired waivers
    all_waivers = list_release_waivers(
        project_id, release_tag=release_tag, include_expired=True
    )
    active_waivers = [w for w in all_waivers if w["is_active"]]
    expired_waivers = [w for w in all_waivers if w["is_expired"]]

    uncovered_blockers: List[Dict[str, Any]] = []
    waived_blockers: List[Dict[str, Any]] = []
    applied_waiver_ids: Set[str] = set()
    applied_waivers: List[Dict[str, Any]] = []

    for blocker in hard_blockers:
        matching_waiver = next(
            (w for w in active_waivers if _waiver_covers_blocker(w, blocker)),
            None,
        )
        if matching_waiver is not None:
            waived_copy = dict(blocker)
            waived_copy["waiver_id"] = matching_waiver["id"]
            waived_blockers.append(waived_copy)
            if matching_waiver["id"] not in applied_waiver_ids:
                applied_waiver_ids.add(matching_waiver["id"])
                applied_waivers.append(matching_waiver)
        else:
            uncovered_blockers.append(blocker)

    # Final Verdict
    if uncovered_blockers:
        verdict = "NO_GO"
        verdict_label = "NO_GO"
    elif applied_waivers:
        n_w = len(applied_waivers)
        verdict = "GO_WITH_WAIVERS"
        verdict_label = f"GO (With {n_w} Waiver{'s' if n_w != 1 else ''})"
    else:
        threshold_waiver = next(
            (
                w
                for w in active_waivers
                if _normalize_blocker_type(str(w.get("blocker_type") or "")) == "threshold"
            ),
            None,
        )
        if weighted_score >= 85.0:
            verdict = "GO"
            verdict_label = "GO"
        elif threshold_waiver is not None:
            applied_waivers.append(threshold_waiver)
            verdict = "GO_WITH_WAIVERS"
            verdict_label = "GO (With 1 Waiver)"
        elif weighted_score >= 70.0:
            verdict = "CONDITIONAL_GO"
            verdict_label = "CONDITIONAL_GO"
        else:
            verdict = "NO_GO"
            verdict_label = "NO_GO"

    return {
        "project_id": project_id,
        "release_tag": release_tag,
        "branch": branch,
        "score": weighted_score,
        "readiness_score": weighted_score,
        "verdict": verdict,
        "verdict_label": verdict_label,
        "weights": norm_weights,
        "dimensions": {
            "uat": {
                "weight": norm_weights["uat"],
                "score": uat_score,
                "weighted": round(uat_score * norm_weights["uat"], 2),
                "total_executions": total_execs,
                "p0_failures": p0_uat_failures,
            },
            "doc_approval": {
                "weight": norm_weights["doc_approval"],
                "score": doc_approval_score,
                "weighted": round(doc_approval_score * norm_weights["doc_approval"], 2),
                "approved": len(approved_docs),
                "total": total_governed,
                "unapproved": len(unapproved_docs),
                "changes_requested": len(changes_requested_docs),
            },
            "rtm_coverage": {
                "weight": norm_weights["rtm_coverage"],
                "score": rtm_score,
                "weighted": round(rtm_score * norm_weights["rtm_coverage"], 2),
                "summary": rtm_summary,
            },
            "kb_freshness": {
                "weight": norm_weights["kb_freshness"],
                "score": kb_freshness_score,
                "weighted": round(kb_freshness_score * norm_weights["kb_freshness"], 2),
                "stale_docs": stale_doc_count,
                "drifted_reqs": rtm_drifted,
                "active_docs": len(active_docs),
            },
            "cross_source_contracts": {
                "weight": norm_weights["cross_source_contracts"],
                "score": cross_source_score,
                "weighted": round(cross_source_score * norm_weights["cross_source_contracts"], 2),
                "total": cs_total,
                "drifted": len(drifted_cs_rels),
            },
            "open_critical_rca": {
                "weight": norm_weights["open_critical_rca"],
                "score": rca_score,
                "weighted": round(rca_score * norm_weights["open_critical_rca"], 2),
                "critical_open": len(critical_open_rca),
                "high_open": len(high_open_rca),
            },
        },
        "uat_metrics": uat_metrics,
        "by_priority": uat_metrics.get("by_priority", {}),
        "blocked_pct": float(uat_metrics.get("blocked_pct") or 0.0),
        "qc_signoff": uat_metrics.get("qc_signoff"),
        "client_signoff": uat_metrics.get("client_signoff"),
        "p0_uat_failures": p0_uat_failures,
        "critical_open_rca": len(critical_open_rca),
        "unapproved_governed_docs": len(unapproved_docs),
        "changes_requested_docs": len(changes_requested_docs),
        "hard_blockers": hard_blockers,
        "uncovered_blockers": uncovered_blockers,
        "waived_blockers": waived_blockers,
        "active_waivers": active_waivers,
        "applied_waivers": applied_waivers,
        "expired_waivers": expired_waivers,
        "blocker_count": len(uncovered_blockers),
        "total_blocker_count": len(hard_blockers),
        "waiver_count": len(applied_waivers),
        "computed_at": now_ms,
    }


def compute_release_readiness(
    project_id: str,
    release_tag: Optional[str] = None,
    branch: str = "main",
    previous_release_tag: Optional[str] = None,
    *,
    weights: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Compute Release Readiness Gate score (0..100), verdict, waivers, and trend_delta."""
    proj, eff_branch = _normalize_project_branch(project_id, branch)
    current = _compute_readiness_snapshot(
        proj, release_tag, eff_branch, weights=weights
    )

    trend_delta: Optional[Dict[str, Any]] = None
    prev_tag = str(previous_release_tag).strip() if previous_release_tag else None
    if prev_tag:
        prev = _compute_readiness_snapshot(
            proj, prev_tag, eff_branch, weights=weights
        )
        cur_uat_rate = float(current["uat_metrics"].get("overall_pass_rate") or 0.0)
        prev_uat_rate = float(prev["uat_metrics"].get("overall_pass_rate") or 0.0)
        trend_delta = {
            "previous_release_tag": prev_tag,
            "previous_score": prev["score"],
            "previous_verdict": prev["verdict"],
            "previous_uat_pass_rate": prev_uat_rate,
            "previous_blocker_count": prev["blocker_count"],
            "score_delta": round(current["score"] - prev["score"], 2),
            "uat_pass_rate_delta": round(cur_uat_rate - prev_uat_rate, 2),
            "blocker_count_delta": current["blocker_count"] - prev["blocker_count"],
        }

    current["trend_delta"] = trend_delta
    return current


# ---------------------------------------------------------------------------
# 3. Auto Release Notes & Audience-Filtered Client Summary
# ---------------------------------------------------------------------------


def _sanitize_client_text(text: Any) -> str:
    """Strip stacktraces, file paths, and internal XML/prompt delimiters for client output."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    cleaned = re.sub(r"</?pb_learned_rules[^>]*>", "", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"!\[[^\]]*\]\(https?://[^)]+\)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"Traceback \(most recent call last\):.*", "", cleaned, flags=re.DOTALL)
    return " ".join(cleaned.split())


def _format_rule_attribution(rule: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "rule_id": rule.get("id"),
        "rule_code": rule.get("rule_code"),
        "visibility": rule.get("visibility", "internal"),
        "contributed_by": rule.get("contributed_by_username"),
        "persona": rule.get("contributed_by_persona"),
        "approved_by": rule.get("approved_by_username"),
        "responsible_owner": rule.get("responsible_owner"),
        "approved_at": rule.get("approved_at"),
        "verified_correction": rule.get("verified_correction"),
    }


async def generate_release_notes(
    project_id: str,
    from_ref: str,
    to_ref: str,
    *,
    branch: str = "main",
    release_tag: Optional[str] = None,
    save_as_doc: bool = False,
    doc_key: Optional[str] = None,
    template_id: Optional[str] = None,
    template_key: Optional[str] = None,
    actor_username: str = "system",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """Generate deterministic technical release notes and audience-filtered client_summary."""
    proj, eff_branch = _normalize_project_branch(project_id, branch)
    clean_from = str(from_ref or "").strip()
    clean_to = str(to_ref or "").strip()
    if not clean_from or not clean_to:
        raise ValidationError("from_ref and to_ref are required")

    req_tpl_id = str(template_id or "").strip() or None
    req_tpl_key = str(template_key or "").strip().lower() or None
    tpl: Optional[Dict[str, Any]] = None
    if req_tpl_id:
        tpl = template_hub.get_hub_template(req_tpl_id, project_id=proj)
        if not tpl.get("is_active", True):
            raise template_hub.TemplateNotFoundError(
                f"Template '{req_tpl_id}' is inactive."
            )
    elif req_tpl_key:
        tpl = template_hub.resolve_effective_template(
            proj,
            template_key=req_tpl_key,
            target_persona="pm",
            doc_role="release_notes",
        )

    eff_tag = str(release_tag or clean_to).strip() or clean_to
    now_ms = _now_ms()

    # 1. Baseline diff when matching baseline tags exist
    baseline_diff: Optional[Dict[str, Any]] = None
    try:
        base_bl = doc_governance.get_baseline(proj, clean_from)
        target_bl = doc_governance.get_baseline(proj, clean_to)
        if base_bl is not None and target_bl is not None:
            baseline_diff = doc_governance.compare_baselines(proj, clean_from, clean_to)
    except Exception:
        baseline_diff = None

    # 2. Approved & active document versions
    all_docs = _collect_project_documents(proj, eff_branch)
    approved_docs = [
        d
        for d in all_docs
        if str(d.get("status") or "").lower() in ("active", "approved")
        and str(d.get("approval_status") or "auto_approved").lower()
        in ("approved", "auto_approved")
    ]

    # 3. Verified / approved requirements
    verified_reqs: List[Dict[str, Any]] = []
    if _has_project_root_store(proj):
        _ensure_project_root_tables(proj, write=False)
        with tenant_context(proj, _effective_root_branch()):
            req_rows = db.fetchall(
                "SELECT * FROM requirements WHERE project_id = ? AND branch = ? "
                "AND status IN ('verified', 'implemented', 'approved') "
                "ORDER BY priority ASC, req_code ASC",
                (proj, eff_branch),
            )
            verified_reqs = [dict(r) for r in req_rows]

    # 4. Closed / passed UAT items
    passed_uat: List[Dict[str, Any]] = []
    if _has_project_root_store(proj):
        with tenant_context(proj, _effective_root_branch()):
            cycles = db.fetchall(
                "SELECT * FROM uat_cycles WHERE project_id = ? AND branch = ?",
                (proj, eff_branch),
            )
            matching_cycles = [
                c
                for c in cycles
                if str(c.get("status") or "").lower() != "archived"
                and (
                    not release_tag
                    or str(c.get("release_tag") or "").strip() == str(release_tag).strip()
                )
            ]
            cycle_ids = {str(c["id"]) for c in matching_cycles}
            if cycle_ids:
                execs = db.fetchall(
                    "SELECT * FROM uat_executions WHERE project_id = ? AND status = 'pass' "
                    "ORDER BY priority ASC, created_at ASC",
                    (proj,),
                )
                passed_uat = [dict(e) for e in execs if str(e.get("cycle_id") or "") in cycle_ids]

    # 5. Resolved RCA items
    all_rca = _fetch_rca_incidents(proj)
    resolved_rca = [
        r
        for r in all_rca
        if str(r.get("status") or "").strip().lower() in ("resolved", "closed")
    ]

    # 6. Cross-source relation summary (internal technical notes only)
    try:
        cs_rels = tenant_manager.list_cross_source_relations(proj, branch=eff_branch)
    except Exception:
        cs_rels = []

    # 7. Consult M8 LearnedRulesProvider with strict audience isolation
    query_terms: List[str] = ["release notes", eff_tag, clean_from, clean_to]
    for d in approved_docs[:10]:
        if d.get("doc_key"):
            query_terms.append(str(d["doc_key"]))
        if d.get("title"):
            query_terms.append(str(d["title"]))
    for r in verified_reqs[:10]:
        if r.get("title"):
            query_terms.append(str(r["title"]))
    for ex in passed_uat[:10]:
        if ex.get("title"):
            query_terms.append(str(ex["title"]))
    rule_query = " ".join(query_terms)

    learned_provider = get_learned_rules_provider(fallback_noop=True)
    internal_rules: List[Dict[str, Any]] = []
    client_rules: List[Dict[str, Any]] = []
    if learned_provider is not None:
        try:
            internal_rules = await learned_provider.retrieve_matching_rules(
                project_id=proj,
                query=rule_query,
                visibility_filter=None,
                top_k=5,
            ) or []
        except Exception:
            internal_rules = []
        try:
            raw_client_rules = await learned_provider.retrieve_matching_rules(
                project_id=proj,
                query=rule_query,
                visibility_filter="client_visible",
                top_k=5,
            ) or []
            # Defense-in-depth: never allow non-client_visible rules into client_summary
            client_rules = [
                r
                for r in raw_client_rules
                if str(r.get("visibility") or "internal").strip().lower() == "client_visible"
            ]
        except Exception:
            client_rules = []

    # 8. Build Technical Markdown (internal)
    baseline_diff_lines: List[str] = []
    if baseline_diff is not None:
        b_sum = baseline_diff.get("summary") or {}
        baseline_diff_lines.extend(
            [
                f"- Added Docs: {b_sum.get('added_count', 0)}",
                f"- Updated Docs: {b_sum.get('changed_count', 0)}",
                f"- Removed Docs: {b_sum.get('removed_count', 0)}",
            ]
        )
        for item in baseline_diff.get("added_docs", []):
            baseline_diff_lines.append(f"  - [ADDED] `{item['doc_key']}` ({item['version']})")
        for item in baseline_diff.get("changed_docs", []):
            baseline_diff_lines.append(
                f"  - [UPDATED] `{item['doc_key']}` ({item['from_version']} -> {item['to_version']})"
            )
        for item in baseline_diff.get("removed_docs", []):
            baseline_diff_lines.append(f"  - [REMOVED] `{item['doc_key']}` ({item['version']})")

    approved_docs_lines: List[str] = []
    if approved_docs:
        for d in approved_docs[:25]:
            approved_docs_lines.append(
                f"- `{d.get('doc_key')}` `{d.get('version')}` ({d.get('doc_role', 'general')}) — {d.get('title') or d.get('filename')}"
            )
    else:
        approved_docs_lines.append("- No approved documents recorded.")

    verified_reqs_lines: List[str] = []
    if verified_reqs:
        for r in verified_reqs[:30]:
            verified_reqs_lines.append(
                f"- **{r.get('req_code')}** [{r.get('priority', 'P1')}]: {r.get('title')}"
            )
    else:
        verified_reqs_lines.append("- No verified requirements in scope.")

    passed_uat_lines: List[str] = []
    if passed_uat:
        for ex in passed_uat[:30]:
            passed_uat_lines.append(f"- [{ex.get('priority', 'P1')}] {ex.get('title')}")
    else:
        passed_uat_lines.append("- No passed UAT executions recorded.")

    resolved_rca_lines: List[str] = []
    if resolved_rca:
        for rca in resolved_rca[:20]:
            hint = rca.get("self_heal_hint") or ""
            hint_suffix = f" | Hint: {hint}" if hint else ""
            resolved_rca_lines.append(
                f"- `{rca.get('incident_id')}` [{rca.get('severity', 'medium')}] "
                f"({rca.get('fault_domain')}): {rca.get('normalized_signature', '')[:120]}{hint_suffix}"
            )
    else:
        resolved_rca_lines.append("- No resolved RCA incidents in scope.")

    cs_rels_lines: List[str] = [
        f"- `{rel.get('src_source_id')}` -> `{rel.get('dst_source_id')}` "
        f"({rel.get('relation_type')}, status=`{rel.get('status')}`)"
        for rel in cs_rels[:20]
    ]

    internal_rules_lines: List[str] = [
        f"- [{rule.get('rule_code')}] ({rule.get('visibility', 'internal')}): "
        f"{rule.get('verified_correction')}"
        for rule in internal_rules
    ]

    tech_lines: List[str] = [
        f"# Technical Release Notes: {eff_tag}",
        "",
        f"- **Project**: `{proj}`",
        f"- **Branch**: `{eff_branch}`",
        f"- **Comparison**: `{clean_from}` -> `{clean_to}`",
        "",
    ]

    if baseline_diff is not None:
        tech_lines.extend(["## Baseline Changes", *baseline_diff_lines, ""])

    tech_lines.extend(["## Approved Documents", *approved_docs_lines, ""])
    tech_lines.extend(["## Verified Requirements", *verified_reqs_lines, ""])
    tech_lines.extend(["## Passed UAT Verifications", *passed_uat_lines, ""])
    tech_lines.extend(["## Resolved RCA Incidents", *resolved_rca_lines, ""])

    if cs_rels_lines:
        tech_lines.extend(["## Cross-Source Contracts", *cs_rels_lines, ""])

    if internal_rules_lines:
        tech_lines.extend(["## Applied Domain Knowledge (M8)", *internal_rules_lines, ""])

    default_technical_markdown = "\n".join(tech_lines).strip() + "\n"
    technical_markdown = default_technical_markdown

    # 9. Build Client Summary (strictly client-safe, NO internal rules/comments/stacktraces)
    client_lines: List[str] = [
        f"# Release Summary: {eff_tag}",
        "",
        f"Release `{eff_tag}` includes verified updates and quality sign-off checks.",
        "",
        "## Highlights",
        f"- **Approved Documentation**: {len(approved_docs)} document(s)",
        f"- **Delivered Requirements**: {len(verified_reqs)} requirement(s)",
        f"- **Verified Acceptance Tests**: {len(passed_uat)} test(s) passed",
        f"- **Resolved Quality Issues**: {len(resolved_rca)} issue(s) resolved",
        "",
    ]

    if verified_reqs:
        client_lines.append("## Key Deliverables")
        for r in verified_reqs[:20]:
            client_lines.append(
                f"- **{r.get('req_code')}**: {_sanitize_client_text(r.get('title'))}"
            )
        client_lines.append("")

    if approved_docs:
        client_lines.append("## Published Documentation")
        for d in approved_docs[:15]:
            title_txt = _sanitize_client_text(d.get("title") or d.get("doc_key"))
            client_lines.append(f"- {title_txt} (`{d.get('version')}`)")
        client_lines.append("")

    if resolved_rca:
        client_lines.append("## Stability & Fixes")
        for rca in resolved_rca[:10]:
            domain = _sanitize_client_text(rca.get("fault_domain") or "general")
            client_lines.append(
                f"- Resolved {str(rca.get('severity') or 'medium').lower()} reliability issue in `{domain}`."
            )
        client_lines.append("")

    if client_rules:
        client_lines.append("## Release Notes Guidance")
        for rule in client_rules:
            corr = _sanitize_client_text(rule.get("verified_correction"))
            if corr:
                client_lines.append(f"- [{rule.get('rule_code')}] {corr}")
        client_lines.append("")

    client_summary = "\n".join(client_lines).strip() + "\n"

    template_applied: Optional[Dict[str, Any]] = None
    if tpl is not None:
        template_applied = {
            "id": tpl.get("id"),
            "template_key": tpl.get("template_key"),
            "title": tpl.get("title"),
            "format_type": tpl.get("format_type") or "markdown",
            "version": int(tpl.get("version") or 1),
        }

        highlights_lines: List[str] = [
            f"- **Release Scope**: `{clean_from}` -> `{clean_to}` (branch `{eff_branch}`)",
            f"- **Approved Documentation**: {len(approved_docs)} document(s)",
            f"- **Verified Requirements**: {len(verified_reqs)} requirement(s)",
            f"- **Passed UAT Verifications**: {len(passed_uat)} test(s) passed",
            f"- **Resolved RCA Incidents**: {len(resolved_rca)} incident(s) resolved",
        ]
        if baseline_diff is not None:
            b_sum_hl = baseline_diff.get("summary") or {}
            highlights_lines.append(
                f"- **Baseline Delta**: +{int(b_sum_hl.get('added_count') or 0)} added, "
                f"~{int(b_sum_hl.get('changed_count') or 0)} updated, "
                f"-{int(b_sum_hl.get('removed_count') or 0)} removed"
            )

        feature_lines: List[str] = []
        if verified_reqs:
            feature_lines.extend(verified_reqs_lines)
        if approved_docs:
            feature_lines.extend(approved_docs_lines)
        if not feature_lines:
            feature_lines.append("- No new features or approved deliverables recorded in this release.")

        fix_lines: List[str] = []
        if resolved_rca:
            fix_lines.extend(resolved_rca_lines)
        if passed_uat:
            fix_lines.extend(passed_uat_lines)
        if not fix_lines:
            fix_lines.append("- No bug fixes or quality verifications recorded in this release.")

        upgrade_notes_lines: List[str] = []
        if baseline_diff is not None:
            for item in baseline_diff.get("removed_docs", []):
                upgrade_notes_lines.append(
                    f"- [REMOVED] `{item['doc_key']}` ({item['version']}) — review dependent consumers."
                )
            for item in baseline_diff.get("changed_docs", []):
                upgrade_notes_lines.append(
                    f"- [UPDATED] `{item['doc_key']}` ({item['from_version']} -> {item['to_version']})"
                )
        if cs_rels_lines:
            upgrade_notes_lines.extend(cs_rels_lines)
        if internal_rules_lines:
            upgrade_notes_lines.extend(internal_rules_lines)
        if not upgrade_notes_lines:
            upgrade_notes_lines.append("- No breaking changes or special upgrade steps required.")

        highlights_md = "\n".join(highlights_lines)
        features_md = "\n".join(feature_lines)
        fixes_md = "\n".join(fix_lines)
        upgrade_notes_md = "\n".join(upgrade_notes_lines)

        sections_map: Dict[str, str] = {
            "highlights": highlights_md,
            "features": features_md,
            "fixes": fixes_md,
            "upgrade_notes": upgrade_notes_md,
            "approved_documents": "\n".join(approved_docs_lines),
            "verified_requirements": "\n".join(verified_reqs_lines),
            "passed_uat": "\n".join(passed_uat_lines),
            "resolved_rca": "\n".join(resolved_rca_lines),
        }
        if baseline_diff_lines:
            sections_map["baseline_changes"] = "\n".join(baseline_diff_lines)
        if cs_rels_lines:
            sections_map["cross_source_contracts"] = "\n".join(cs_rels_lines)
        if internal_rules_lines:
            sections_map["applied_domain_knowledge"] = "\n".join(internal_rules_lines)

        date_str = time.strftime("%Y-%m-%d", time.gmtime(now_ms / 1000.0))
        technical_markdown = template_hub.render_markdown_template(
            str(tpl.get("markdown_template") or ""),
            title=f"Technical Release Notes: {eff_tag}",
            variables={
                "project_name": proj,
                "branch": eff_branch,
                "release_tag": eff_tag,
                "from_ref": clean_from,
                "to_ref": clean_to,
                "date": date_str,
                "owner": actor_username,
                "author": actor_username,
                "approved_docs_count": len(approved_docs),
                "verified_requirements_count": len(verified_reqs),
                "uat_pass_count": len(passed_uat),
                "resolved_rca_count": len(resolved_rca),
                "highlights": highlights_md,
                "features": features_md,
                "fixes": fixes_md,
                "upgrade_notes": upgrade_notes_md,
                "client_summary": client_summary.strip(),
                "technical_notes": default_technical_markdown.strip(),
            },
            sections=sections_map,
            markdown_content=default_technical_markdown,
            schema=tpl.get("schema_json") if isinstance(tpl.get("schema_json"), dict) else None,
            is_builtin=bool(tpl.get("is_builtin")),
        )
        if not technical_markdown.endswith("\n"):
            technical_markdown += "\n"

    # 10. Optional Save as Governed Versioned Document (doc_role='release_notes')
    saved_doc: Optional[Dict[str, Any]] = None
    if save_as_doc:
        safe_tag = re.sub(r"[^A-Za-z0-9_.-]+", "-", eff_tag).strip("-") or "latest"
        eff_doc_key = str(doc_key or f"release-notes-{safe_tag}").strip()
        saved_doc = await doc_versioning.ingest_document_versioned(
            filename=f"{eff_doc_key}.md",
            markdown_content=technical_markdown,
            project_id=proj,
            branch=eff_branch,
            doc_key=eff_doc_key,
            doc_role="release_notes",
            scope="source",
            title=f"Release Notes: {eff_tag}",
            author=actor_username,
            created_by_username=actor_username,
            change_summary=f"Auto-generated release notes for {clean_from} -> {clean_to}",
            auth_method=auth_method,
        )

    b_sum = (baseline_diff or {}).get("summary") or {}
    return {
        "project_id": proj,
        "branch": eff_branch,
        "from_ref": clean_from,
        "to_ref": clean_to,
        "release_tag": eff_tag,
        "technical_markdown": technical_markdown,
        "client_summary": client_summary,
        "baseline_diff": baseline_diff,
        "stats": {
            "added_docs": int(b_sum.get("added_count") or 0),
            "changed_docs": int(b_sum.get("changed_count") or 0),
            "removed_docs": int(b_sum.get("removed_count") or 0),
            "approved_docs": len(approved_docs),
            "verified_requirements_count": len(verified_reqs),
            "passed_uat_count": len(passed_uat),
            "resolved_rca_count": len(resolved_rca),
        },
        "applied_learned_rules": [_format_rule_attribution(r) for r in internal_rules],
        "applied_client_learned_rules": [_format_rule_attribution(r) for r in client_rules],
        "template_applied": template_applied,
        "saved_doc": saved_doc,
        "generated_at": now_ms,
    }


# ---------------------------------------------------------------------------
# 4. Risk & Drift Radar
# ---------------------------------------------------------------------------


def get_risk_and_drift_radar(
    project_id: str,
    branch: str = "main",
    release_tag: Optional[str] = None,
) -> Dict[str, Any]:
    """Aggregate stale docs, drifted relations, untested P0 reqs, unapproved docs,
    M8 needs_revalidation rules, and open critical/high RCAs with owner & severity."""
    proj, eff_branch = _normalize_project_branch(project_id, branch)

    all_docs = _collect_project_documents(proj, eff_branch)
    doc_info = _classify_governed_docs(proj, all_docs)
    doc_owner_by_key: Dict[str, str] = {}
    for d in all_docs:
        dk = str(d.get("doc_key") or "")
        if dk and dk not in doc_owner_by_key:
            doc_owner_by_key[dk] = str(
                d.get("owner") or d.get("created_by_username") or "ba_owner"
            )

    # 1. Stale Docs (translation stale + M8 outdated_doc feedback)
    stale_docs: List[Dict[str, Any]] = []
    for d in doc_info["active_docs"]:
        if d.get("is_translation_stale"):
            dk = str(d.get("doc_key") or "")
            stale_docs.append(
                {
                    "category": "stale_docs",
                    "doc_key": dk,
                    "version": d.get("version"),
                    "source_id": d.get("source_id", "__default__"),
                    "reason": "translation_stale",
                    "severity": "medium",
                    "owner": d.get("owner") or d.get("created_by_username") or "ba_owner",
                    "title": d.get("title") or dk,
                }
            )

    outdated_fb = _fetch_outdated_doc_feedback(proj)
    for fb in outdated_fb:
        dk = str(fb.get("doc_key") or "")
        owner = str(
            fb.get("responsible_owner")
            or doc_owner_by_key.get(dk)
            or fb.get("submitted_by_username")
            or "pm"
        )
        stale_docs.append(
            {
                "category": "stale_docs",
                "feedback_id": fb.get("id"),
                "doc_key": dk,
                "version": fb.get("doc_version"),
                "reason": "outdated_doc_feedback",
                "severity": str(fb.get("severity") or "high").lower(),
                "owner": owner,
                "title": fb.get("user_correction_text") or f"Outdated doc: {dk}",
            }
        )

    # 2. Drifted Cross-Source Relations
    drifted_relations: List[Dict[str, Any]] = []
    try:
        cs_rels = tenant_manager.list_cross_source_relations(proj, branch=eff_branch)
    except Exception:
        cs_rels = []
    for rel in cs_rels:
        st = str(rel.get("status") or "").lower()
        if st in ("drifted", "stale"):
            drifted_relations.append(
                {
                    "category": "drifted_relations",
                    "relation_id": rel.get("id"),
                    "src_source_id": rel.get("src_source_id"),
                    "dst_source_id": rel.get("dst_source_id"),
                    "relation_type": rel.get("relation_type"),
                    "contract_key": rel.get("contract_key"),
                    "status": st,
                    "severity": "high",
                    "owner": rel.get("created_by") or "tech_lead",
                    "title": f"Drifted contract {rel.get('contract_key') or rel.get('id')}",
                }
            )

    # 3. Untested P0 Requirements
    untested_p0_reqs: List[Dict[str, Any]] = []
    rtm_p0 = ba_rtm.build_rtm(proj, branch=eff_branch, priority="P0", limit=1000)
    for row in rtm_p0.get("rows", []):
        if str(row.get("status") or "").lower() == "deprecated":
            continue
        flags = row.get("flags") or {}
        if flags.get("untested") or flags.get("drifted"):
            untested_p0_reqs.append(
                {
                    "category": "untested_p0_reqs",
                    "requirement_id": row.get("id"),
                    "req_code": row.get("req_code"),
                    "title": row.get("title"),
                    "classification": row.get("classification"),
                    "severity": "critical",
                    "owner": row.get("owner") or "qc_lead",
                }
            )

    # 4. Unapproved Governed Docs
    unapproved_governed_docs: List[Dict[str, Any]] = []
    for d in doc_info["unapproved_docs"] + doc_info["changes_requested_docs"]:
        ap = str(d.get("approval_status") or "draft").lower()
        unapproved_governed_docs.append(
            {
                "category": "unapproved_governed_docs",
                "doc_key": d.get("doc_key"),
                "version": d.get("version"),
                "doc_role": d.get("doc_role"),
                "approval_status": ap,
                "severity": "high" if ap in ("changes_requested", "rejected") else "medium",
                "owner": d.get("owner") or d.get("created_by_username") or "tech_lead",
                "title": d.get("title") or d.get("doc_key"),
            }
        )

    # 5. M8 Learned Rules Needing Revalidation
    needs_revalidation_rules: List[Dict[str, Any]] = []
    for rule in _fetch_learned_rules(proj, status="needs_revalidation"):
        needs_revalidation_rules.append(
            {
                "category": "needs_revalidation_rules",
                "rule_id": rule.get("id"),
                "rule_code": rule.get("rule_code"),
                "target_doc_key": rule.get("target_doc_key"),
                "target_doc_version": rule.get("target_doc_version"),
                "severity": "high",
                "owner": (
                    rule.get("responsible_owner")
                    or rule.get("contributed_by_username")
                    or "pm"
                ),
                "title": f"{rule.get('rule_code')}: {rule.get('trigger_pattern')}",
            }
        )

    # 6. Open Critical/High RCA Incidents
    open_critical_rca: List[Dict[str, Any]] = []
    for rca in _fetch_rca_incidents(proj):
        st = str(rca.get("status") or "open").strip().lower()
        sev = str(rca.get("severity") or "medium").strip().lower()
        if st in _CLOSED_RCA_STATUSES or sev not in ("critical", "high"):
            continue
        meta = _safe_json_loads(rca.get("metadata_json"), {})
        open_critical_rca.append(
            {
                "category": "open_critical_rca",
                "incident_id": rca.get("incident_id"),
                "fault_domain": rca.get("fault_domain"),
                "status": st,
                "severity": sev,
                "owner": meta.get("owner") or meta.get("assigned_to") or "tech_lead",
                "title": f"RCA {rca.get('incident_id')} ({rca.get('fault_domain')})",
            }
        )

    all_items = (
        stale_docs
        + drifted_relations
        + untested_p0_reqs
        + unapproved_governed_docs
        + needs_revalidation_rules
        + open_critical_rca
    )
    all_items.sort(key=lambda x: _SEVERITY_RANK.get(str(x.get("severity") or "medium"), 9))

    return {
        "project_id": proj,
        "branch": eff_branch,
        "release_tag": release_tag,
        "stale_docs": stale_docs,
        "drifted_relations": drifted_relations,
        "untested_p0_reqs": untested_p0_reqs,
        "unapproved_governed_docs": unapproved_governed_docs,
        "needs_revalidation_rules": needs_revalidation_rules,
        "open_critical_rca": open_critical_rca,
        "items": all_items,
        "summary": {
            "total_risks": len(all_items),
            "critical_count": sum(1 for i in all_items if i.get("severity") == "critical"),
            "high_count": sum(1 for i in all_items if i.get("severity") == "high"),
            "medium_count": sum(1 for i in all_items if i.get("severity") == "medium"),
            "stale_docs_count": len(stale_docs),
            "drifted_relations_count": len(drifted_relations),
            "untested_p0_reqs_count": len(untested_p0_reqs),
            "unapproved_governed_docs_count": len(unapproved_governed_docs),
            "needs_revalidation_rules_count": len(needs_revalidation_rules),
            "open_critical_rca_count": len(open_critical_rca),
        },
        "generated_at": _now_ms(),
    }


build_risk_radar = get_risk_and_drift_radar


__all__ = [
    "ConflictError",
    "GovernancePermissionError",
    "NotFoundError",
    "ValidationError",
    "DEFAULT_READINESS_WEIGHTS",
    "compute_release_readiness",
    "create_release_waiver",
    "list_release_waivers",
    "revoke_release_waiver",
    "generate_release_notes",
    "get_risk_and_drift_radar",
    "build_risk_radar",
]
