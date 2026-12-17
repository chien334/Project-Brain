"""M4 BA Requirements, Continuity, Interactive RTM & Document Impact Engine (v3.1.0).

Implements:
- Requirements & Gherkin AC registry (`requirements`, `requirement_revisions`,
  `requirement_links`) with branch isolation, revision snapshots, and
  link-preserving `reanchor_requirement`.
- Deterministic zero-key multilingual requirement extraction from versioned
  `document_units` supporting EN (`Given/When/Then`, `REQ-`, `shall/must`),
  VI (`Giả sử/Cho/Khi/Thì`, `phải/bắt buộc`), and JA (`前提/もし/ならば`, `必須`).
- Interactive Requirements Traceability Matrix (`build_rtm`) classifying
  requirements into `Covered`, `Orphan`, `Untested`, and `Drifted` using
  batch DB queries, active `document_units` hash comparison, and optional
  `UATStatusProvider` integration, plus formula-safe `.xlsx` export
  (`export_rtm_xlsx`, CWE-1236 defense via `sanitize_spreadsheet_cell`).
- Structural OpenAPI 2.0/3.x breaking-change detector
  (`detect_openapi_breaking_changes`) and single-subgraph-fetch Document Version
  Impact Engine (`analyze_document_version_impact`).
"""

from __future__ import annotations

import hashlib
import inspect
import io
import json
import logging
import re
import threading
import time
import uuid
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import openpyxl
import yaml
from openpyxl.styles import Alignment, Font, PatternFill

from ..core.db import db
from ..core.tenant_manager import (
    _effective_root_branch,
    is_multi_db_enabled,
    parse_tenant_spec,
    tenant_context,
    tenant_manager,
)
from ..server.security_guards import sanitize_spreadsheet_cell
from .doc_versioning import diff_document_versions, get_document_content
from .kb_linker import UnifiedKBBuilder
from .v31_contracts import get_audit_hook, get_uat_status_provider

logger = logging.getLogger(__name__)


class ConflictError(Exception):
    """Raised on duplicate req_code or conflicting state mutations (HTTP 409)."""

    status_code: int = 409


class GovernancePermissionError(PermissionError):
    """Raised when an operation violates governance permissions (HTTP 403)."""

    status_code: int = 403


class NotFoundError(LookupError):
    """Raised when a requirement or document target does not exist (HTTP 404)."""

    status_code: int = 404


class ValidationError(ValueError):
    """Raised when input validation fails (HTTP 400)."""

    status_code: int = 400


VALID_PRIORITIES: Tuple[str, ...] = ("P0", "P1", "P2", "P3")
VALID_REQ_TYPES: Tuple[str, ...] = (
    "functional",
    "non_functional",
    "security",
    "compliance",
    "interface",
    "data",
    "business_rule",
)
VALID_REQ_STATUSES: Tuple[str, ...] = (
    "draft",
    "in_review",
    "approved",
    "implemented",
    "verified",
    "deprecated",
)
VALID_LINK_TARGET_TYPES: Tuple[str, ...] = (
    "code_symbol",
    "api_route",
    "test_intent",
    "uat_execution",
    "cross_source_relation",
    "external_ticket",
)
VALID_LINK_STATUSES: Tuple[str, ...] = (
    "unverified",
    "passed",
    "failed",
    "drifted",
    "blocked",
)
VALID_RTM_FILTERS: Tuple[str, ...] = (
    "all",
    "covered",
    "orphan",
    "untested",
    "drifted",
    "unapproved",
)

_CODE_LINK_TYPES = frozenset({"code_symbol", "api_route", "cross_source_relation"})
_TEST_LINK_TYPES = frozenset({"test_intent", "uat_execution"})
_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "options", "head", "trace"})
_OPENAPI_FENCE_RE = re.compile(r"```(?:yaml|yml|json)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_REQ_CODE_EXPLICIT_RE = re.compile(
    r"^(?:[-*+]\s*)?(?:\*\*)?((?:REQ|FR|NFR|AC|US)-[A-Za-z0-9][A-Za-z0-9_-]*)(?:\*\*)?\s*[:\-–]?\s*(.+)$",
    re.IGNORECASE,
)
_REQ_CODE_SEARCH_RE = re.compile(r"\b((?:REQ|FR|NFR|AC|US)-[A-Za-z0-9][A-Za-z0-9_-]*)\b")
_PRIORITY_TOKEN_RE = re.compile(r"\b(P[0-3])\b", re.IGNORECASE)
_GHERKIN_START_RE = re.compile(
    r"^\s*(?:[-*+]\s*)?(?:"
    r"(?:Scenario(?:\s+Outline)?|Kịch\s*bản|シナリオ)\s*[:：]|"
    r"(?:Given|Giả\s*sử|Cho)\b|"
    r"(?:前提)\s*[:：\s]"
    r")",
    re.IGNORECASE,
)
_GHERKIN_CONT_RE = re.compile(
    r"^\s*(?:[-*+]\s*)?(?:"
    r"(?:Scenario(?:\s+Outline)?|Given|When|Then|And|But)\b|"
    r"(?:Kịch\s*bản|Giả\s*sử|Cho|Khi|Thì|Và|Nhưng)\b|"
    r"(?:シナリオ|前提|もし|ならば|かつ|しかし)(?:\s*[:：\s]|$)"
    r")",
    re.IGNORECASE,
)
_NORMATIVE_EN_RE = re.compile(r"\b(?:shall|must)\b", re.IGNORECASE)
_NORMATIVE_VI_RE = re.compile(r"\b(?:phải|bắt\s+buộc)\b", re.IGNORECASE)
_NORMATIVE_JA_RE = re.compile(r"(?:必須|しなければならない|必要がある)")
_ROUTE_TOKEN_RE = re.compile(r"(?:/[a-zA-Z0-9_.\-{}]+){2,}")

_REQ_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _normalize_project_branch(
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
    eff_source = parsed_src if parsed_src else "__shared__"
    return proj, eff_branch, eff_source


def _ctx_source_arg(eff_source: Optional[str]) -> Optional[str]:
    if not eff_source or eff_source in ("__default__", "__shared__"):
        return None
    return eff_source


def _ensure_project_root_tables(project_id: str, *, write: bool = False) -> None:
    """Ensure `_PROJECT_ROOT_TABLES` exist and carry v3.1 schema for `project_id`."""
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


def _has_project_root_store(project_id: str) -> bool:
    if not is_multi_db_enabled():
        return True
    root_br = _effective_root_branch()
    return tenant_manager.has_branch(project_id, root_br, source_id="__default__")


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw))
    except Exception:
        return default


def _normalize_priority(priority: Optional[str]) -> str:
    val = str(priority or "P1").strip().upper()
    if val not in VALID_PRIORITIES:
        raise ValidationError(f"Invalid priority '{priority}'; allowed: {VALID_PRIORITIES}")
    return val


def _normalize_status(status: Optional[str]) -> str:
    val = str(status or "draft").strip().lower()
    if val not in VALID_REQ_STATUSES:
        raise ValidationError(f"Invalid requirement status '{status}'; allowed: {VALID_REQ_STATUSES}")
    return val


def _normalize_tags(tags: Optional[Sequence[str]]) -> List[str]:
    if not tags:
        return []
    out: List[str] = []
    seen: Set[str] = set()
    for item in tags:
        s = str(item or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _req_row_to_dict(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    tags = _safe_json_loads(out.get("tags_json"), [])
    out["tags"] = tags if isinstance(tags, list) else []
    return out


def _link_row_to_dict(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    meta = _safe_json_loads(out.get("metadata_json"), {})
    out["metadata"] = meta if isinstance(meta, dict) else {}
    return out


def _emit_audit(
    *,
    project_id: str,
    entity_key: str,
    action: str,
    actor_username: str = "system",
    actor_role: str = "collaborator",
    actor_persona: str = "ba",
    auth_method: str = "internal",
    branch: str = "main",
    source_id: str = "__shared__",
    version: Optional[str] = None,
    summary: str = "",
    before_state: Optional[Dict[str, Any]] = None,
    after_state: Optional[Dict[str, Any]] = None,
) -> str:
    try:
        return get_audit_hook().record_audit(
            project_id=project_id,
            entity_type="requirement",
            entity_key=entity_key,
            action=action,
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            auth_method=auth_method,
            source_id=source_id,
            branch=branch,
            version=version,
            status="success",
            summary=summary,
            before_state=before_state,
            after_state=after_state,
        )
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("Audit hook skipped for requirement/%s: %s", action, exc)
        return ""


def _insert_revision_snapshot(
    *,
    project_id: str,
    requirement_id: str,
    doc_key: Optional[str],
    doc_version: Optional[str],
    unit_index: Optional[int],
    unit_sha256: Optional[str],
    title: str,
    gherkin_ac: str,
    change_reason: str,
    changed_by: str,
    created_at: int,
) -> Dict[str, Any]:
    row = db.fetchone(
        "SELECT COALESCE(MAX(revision_no), 0) AS max_rev "
        "FROM requirement_revisions WHERE project_id = ? AND requirement_id = ?",
        (project_id, requirement_id),
    )
    next_rev = int((row or {}).get("max_rev") or 0) + 1
    rev_id = f"rrev_{uuid.uuid4().hex[:16]}"
    db.execute(
        """
        INSERT INTO requirement_revisions (
            id, project_id, requirement_id, revision_no, doc_key, doc_version,
            unit_index, unit_sha256, title, gherkin_ac, change_reason, changed_by, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            rev_id,
            project_id,
            requirement_id,
            next_rev,
            doc_key,
            doc_version,
            unit_index,
            unit_sha256,
            title,
            gherkin_ac or "",
            change_reason or "",
            changed_by or "system",
            created_at,
        ),
    )
    return {
        "id": rev_id,
        "project_id": project_id,
        "requirement_id": requirement_id,
        "revision_no": next_rev,
        "doc_key": doc_key,
        "doc_version": doc_version,
        "unit_index": unit_index,
        "unit_sha256": unit_sha256,
        "title": title,
        "gherkin_ac": gherkin_ac or "",
        "change_reason": change_reason or "",
        "changed_by": changed_by or "system",
        "created_at": created_at,
    }


def _fetch_requirement_or_raise(project_id: str, req_id: str) -> Dict[str, Any]:
    row = db.fetchone(
        "SELECT * FROM requirements WHERE id = ? AND project_id = ?",
        (req_id, project_id),
    )
    if not row:
        raise NotFoundError(f"Requirement '{req_id}' not found in project '{project_id}'")
    return dict(row)


# ---------------------------------------------------------------------------
# 1. Requirements CRUD, Revisions, Continuity & Links
# ---------------------------------------------------------------------------


def create_requirement(
    project_id: str,
    req_code: str,
    title: str,
    description: str = "",
    branch: str = "main",
    source_id: str = "__shared__",
    doc_key: Optional[str] = None,
    doc_version: Optional[str] = None,
    unit_index: Optional[int] = None,
    unit_sha256: Optional[str] = None,
    gherkin_ac: str = "",
    req_type: str = "functional",
    priority: str = "P1",
    status: str = "draft",
    parent_req_id: Optional[str] = None,
    superseded_by: Optional[str] = None,
    owner: Optional[str] = None,
    tags: Optional[List[str]] = None,
    change_reason: str = "Initial creation",
    actor_username: str = "system",
    actor_role: str = "collaborator",
    actor_persona: str = "ba",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """Create a requirement in `requirements` and record revision `1` in `requirement_revisions`."""
    proj, eff_branch, eff_source = _normalize_project_branch(project_id, branch, source_id)
    code = str(req_code or "").strip()
    clean_title = str(title or "").strip()
    if not code:
        raise ValidationError("req_code is required")
    if not clean_title:
        raise ValidationError("title is required")

    eff_priority = _normalize_priority(priority)
    eff_status = _normalize_status(status)
    eff_type = str(req_type or "functional").strip().lower() or "functional"
    clean_tags = _normalize_tags(tags)
    eff_actor = str(actor_username or "system").strip() or "system"
    eff_doc_key = str(doc_key).strip() if doc_key is not None and str(doc_key).strip() else None
    eff_doc_ver = str(doc_version).strip() if doc_version is not None and str(doc_version).strip() else None
    eff_sha = str(unit_sha256).strip() if unit_sha256 is not None and str(unit_sha256).strip() else None
    eff_idx = int(unit_index) if unit_index is not None else None

    with _REQ_LOCK:
        _ensure_project_root_tables(proj, write=True)
        existing = db.fetchone(
            "SELECT id FROM requirements WHERE project_id = ? AND branch = ? AND req_code = ?",
            (proj, eff_branch, code),
        )
        if existing:
            raise ConflictError(
                f"Requirement code '{code}' already exists on branch '{eff_branch}' in project '{proj}'"
            )

        now_ms = int(time.time() * 1000)
        req_id = f"req_{uuid.uuid4().hex[:16]}"
        db.execute(
            """
            INSERT INTO requirements (
                id, project_id, branch, req_code, title, description, gherkin_ac,
                req_type, priority, status, source_id, doc_key, doc_version,
                unit_index, unit_sha256, parent_req_id, superseded_by, owner,
                tags_json, created_by, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                req_id,
                proj,
                eff_branch,
                code,
                clean_title,
                description or "",
                gherkin_ac or "",
                eff_type,
                eff_priority,
                eff_status,
                eff_source,
                eff_doc_key,
                eff_doc_ver,
                eff_idx,
                eff_sha,
                parent_req_id,
                superseded_by,
                owner,
                json.dumps(clean_tags),
                eff_actor,
                now_ms,
                now_ms,
            ),
        )
        rev = _insert_revision_snapshot(
            project_id=proj,
            requirement_id=req_id,
            doc_key=eff_doc_key,
            doc_version=eff_doc_ver,
            unit_index=eff_idx,
            unit_sha256=eff_sha,
            title=clean_title,
            gherkin_ac=gherkin_ac or "",
            change_reason=change_reason,
            changed_by=eff_actor,
            created_at=now_ms,
        )
        db.commit()

        created = _req_row_to_dict(_fetch_requirement_or_raise(proj, req_id))
        created["revision_no"] = rev["revision_no"]
        created["revisions"] = [rev]
        created["links"] = []

    _emit_audit(
        project_id=proj,
        entity_key=code,
        action="create",
        actor_username=eff_actor,
        actor_role=actor_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        branch=eff_branch,
        source_id=eff_source,
        version=eff_doc_ver,
        summary=f"Created requirement {code}: {clean_title}",
        after_state={"id": req_id, "req_code": code, "priority": eff_priority, "status": eff_status},
    )
    return created


def get_requirement(
    project_id: str,
    req_id: str,
    *,
    include_revisions: bool = True,
    include_links: bool = True,
) -> Dict[str, Any]:
    """Fetch a requirement by `(id, project_id)` with optional revisions and links."""
    proj, _, _ = _normalize_project_branch(project_id)
    rid = str(req_id or "").strip()
    if not rid:
        raise ValidationError("req_id is required")
    _ensure_project_root_tables(proj, write=False)
    row = _fetch_requirement_or_raise(proj, rid)
    out = _req_row_to_dict(row)

    if include_revisions:
        rev_rows = db.fetchall(
            "SELECT * FROM requirement_revisions "
            "WHERE project_id = ? AND requirement_id = ? ORDER BY revision_no ASC",
            (proj, rid),
        )
        out["revisions"] = [dict(r) for r in rev_rows]
        out["revision_no"] = out["revisions"][-1]["revision_no"] if out["revisions"] else 0

    if include_links:
        link_rows = db.fetchall(
            "SELECT * FROM requirement_links "
            "WHERE project_id = ? AND requirement_id = ? ORDER BY created_at ASC",
            (proj, rid),
        )
        out["links"] = [_link_row_to_dict(r) for r in link_rows]

    return out


def update_requirement(
    project_id: str,
    req_id: str,
    *,
    req_code: Optional[str] = None,
    title: Optional[str] = None,
    description: Optional[str] = None,
    gherkin_ac: Optional[str] = None,
    req_type: Optional[str] = None,
    priority: Optional[str] = None,
    status: Optional[str] = None,
    source_id: Optional[str] = None,
    doc_key: Optional[str] = None,
    doc_version: Optional[str] = None,
    unit_index: Optional[int] = None,
    unit_sha256: Optional[str] = None,
    parent_req_id: Optional[str] = None,
    superseded_by: Optional[str] = None,
    owner: Optional[str] = None,
    tags: Optional[List[str]] = None,
    change_reason: str = "Updated requirement",
    actor_username: str = "system",
    actor_role: str = "collaborator",
    actor_persona: str = "ba",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """Update a requirement (`WHERE id = ? AND project_id = ?`) and snapshot a new revision."""
    proj, _, _ = _normalize_project_branch(project_id)
    rid = str(req_id or "").strip()
    if not rid:
        raise ValidationError("req_id is required")
    eff_actor = str(actor_username or "system").strip() or "system"

    with _REQ_LOCK:
        _ensure_project_root_tables(proj, write=True)
        existing = _fetch_requirement_or_raise(proj, rid)

        new_code = str(req_code).strip() if req_code is not None else existing["req_code"]
        if not new_code:
            raise ValidationError("req_code cannot be empty")
        if new_code != existing["req_code"]:
            dup = db.fetchone(
                "SELECT id FROM requirements "
                "WHERE project_id = ? AND branch = ? AND req_code = ? AND id != ?",
                (proj, existing["branch"], new_code, rid),
            )
            if dup:
                raise ConflictError(
                    f"Requirement code '{new_code}' already exists on branch '{existing['branch']}'"
                )

        new_title = str(title).strip() if title is not None else existing["title"]
        if not new_title:
            raise ValidationError("title cannot be empty")

        new_desc = description if description is not None else existing.get("description", "")
        new_gherkin = gherkin_ac if gherkin_ac is not None else existing.get("gherkin_ac", "")
        new_type = (
            str(req_type).strip().lower()
            if req_type is not None
            else existing.get("req_type", "functional")
        )
        new_priority = _normalize_priority(priority) if priority is not None else existing["priority"]
        new_status = _normalize_status(status) if status is not None else existing["status"]
        new_source = (
            str(source_id).strip()
            if source_id is not None and str(source_id).strip()
            else existing.get("source_id", "__shared__")
        )
        new_doc_key = (
            (str(doc_key).strip() or None)
            if doc_key is not None
            else existing.get("doc_key")
        )
        new_doc_ver = (
            (str(doc_version).strip() or None)
            if doc_version is not None
            else existing.get("doc_version")
        )
        new_unit_idx = int(unit_index) if unit_index is not None else existing.get("unit_index")
        new_unit_sha = (
            (str(unit_sha256).strip() or None)
            if unit_sha256 is not None
            else existing.get("unit_sha256")
        )
        new_parent = parent_req_id if parent_req_id is not None else existing.get("parent_req_id")
        new_superseded = superseded_by if superseded_by is not None else existing.get("superseded_by")
        new_owner = owner if owner is not None else existing.get("owner")
        new_tags_json = (
            json.dumps(_normalize_tags(tags))
            if tags is not None
            else existing.get("tags_json", "[]")
        )

        now_ms = int(time.time() * 1000)
        db.execute(
            """
            UPDATE requirements
            SET req_code = ?, title = ?, description = ?, gherkin_ac = ?,
                req_type = ?, priority = ?, status = ?, source_id = ?,
                doc_key = ?, doc_version = ?, unit_index = ?, unit_sha256 = ?,
                parent_req_id = ?, superseded_by = ?, owner = ?, tags_json = ?,
                updated_at = ?
            WHERE id = ? AND project_id = ?
            """,
            (
                new_code,
                new_title,
                new_desc,
                new_gherkin,
                new_type,
                new_priority,
                new_status,
                new_source,
                new_doc_key,
                new_doc_ver,
                new_unit_idx,
                new_unit_sha,
                new_parent,
                new_superseded,
                new_owner,
                new_tags_json,
                now_ms,
                rid,
                proj,
            ),
        )
        rev = _insert_revision_snapshot(
            project_id=proj,
            requirement_id=rid,
            doc_key=new_doc_key,
            doc_version=new_doc_ver,
            unit_index=new_unit_idx,
            unit_sha256=new_unit_sha,
            title=new_title,
            gherkin_ac=new_gherkin,
            change_reason=change_reason,
            changed_by=eff_actor,
            created_at=now_ms,
        )
        db.commit()

        updated = get_requirement(proj, rid, include_revisions=True, include_links=True)
        updated["revision_no"] = rev["revision_no"]

    _emit_audit(
        project_id=proj,
        entity_key=new_code,
        action="update",
        actor_username=eff_actor,
        actor_role=actor_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        branch=existing["branch"],
        source_id=new_source,
        version=new_doc_ver,
        summary=f"Updated requirement {new_code} (rev {rev['revision_no']})",
        before_state={"title": existing["title"], "status": existing["status"], "priority": existing["priority"]},
        after_state={"title": new_title, "status": new_status, "priority": new_priority, "revision_no": rev["revision_no"]},
    )
    return updated


def delete_requirement(
    project_id: str,
    req_id: str,
    *,
    actor_username: str = "system",
    actor_role: str = "collaborator",
    actor_persona: str = "ba",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """Delete a requirement and its revisions/links scoped strictly to `project_id`."""
    proj, _, _ = _normalize_project_branch(project_id)
    rid = str(req_id or "").strip()
    if not rid:
        raise ValidationError("req_id is required")

    with _REQ_LOCK:
        _ensure_project_root_tables(proj, write=True)
        existing = _fetch_requirement_or_raise(proj, rid)
        db.execute(
            "DELETE FROM requirement_links WHERE requirement_id = ? AND project_id = ?",
            (rid, proj),
        )
        db.execute(
            "DELETE FROM requirement_revisions WHERE requirement_id = ? AND project_id = ?",
            (rid, proj),
        )
        db.execute(
            "DELETE FROM requirements WHERE id = ? AND project_id = ?",
            (rid, proj),
        )
        db.commit()

    _emit_audit(
        project_id=proj,
        entity_key=existing["req_code"],
        action="delete",
        actor_username=actor_username,
        actor_role=actor_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        branch=existing["branch"],
        source_id=existing.get("source_id") or "__shared__",
        summary=f"Deleted requirement {existing['req_code']}",
        before_state={"id": rid, "req_code": existing["req_code"]},
    )
    return {"status": "deleted", "id": rid, "project_id": proj, "req_code": existing["req_code"]}


def reanchor_requirement(
    project_id: str,
    req_id: str,
    new_doc_version: str,
    new_unit_index: Optional[int],
    new_unit_sha256: Optional[str],
    superseded_by: Optional[str] = None,
    *,
    new_doc_key: Optional[str] = None,
    new_source_id: Optional[str] = None,
    change_reason: str = "Re-anchored to updated document version",
    actor_username: str = "system",
    actor_role: str = "collaborator",
    actor_persona: str = "ba",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """Re-anchor a requirement to `(new_doc_version, new_unit_index, new_unit_sha256)` preserving all links."""
    proj, _, _ = _normalize_project_branch(project_id)
    rid = str(req_id or "").strip()
    ver = str(new_doc_version or "").strip()
    if not rid:
        raise ValidationError("req_id is required")
    if not ver:
        raise ValidationError("new_doc_version is required")
    eff_actor = str(actor_username or "system").strip() or "system"

    with _REQ_LOCK:
        _ensure_project_root_tables(proj, write=True)
        existing = _fetch_requirement_or_raise(proj, rid)

        target_doc_key = (
            str(new_doc_key).strip()
            if new_doc_key is not None and str(new_doc_key).strip()
            else existing.get("doc_key")
        )
        target_source_id = (
            str(new_source_id).strip()
            if new_source_id is not None and str(new_source_id).strip()
            else existing.get("source_id", "__shared__")
        )
        target_sha = (
            str(new_unit_sha256).strip()
            if new_unit_sha256 is not None and str(new_unit_sha256).strip()
            else existing.get("unit_sha256")
        )
        target_idx = int(new_unit_index) if new_unit_index is not None else existing.get("unit_index")
        target_superseded = superseded_by if superseded_by is not None else existing.get("superseded_by")

        now_ms = int(time.time() * 1000)
        db.execute(
            """
            UPDATE requirements
            SET doc_key = ?, source_id = ?, doc_version = ?, unit_index = ?,
                unit_sha256 = ?, superseded_by = ?, updated_at = ?
            WHERE id = ? AND project_id = ?
            """,
            (
                target_doc_key,
                target_source_id,
                ver,
                target_idx,
                target_sha,
                target_superseded,
                now_ms,
                rid,
                proj,
            ),
        )
        rev = _insert_revision_snapshot(
            project_id=proj,
            requirement_id=rid,
            doc_key=target_doc_key,
            doc_version=ver,
            unit_index=target_idx,
            unit_sha256=target_sha,
            title=existing["title"],
            gherkin_ac=existing.get("gherkin_ac", ""),
            change_reason=change_reason,
            changed_by=eff_actor,
            created_at=now_ms,
        )
        db.commit()

        result = get_requirement(proj, rid, include_revisions=True, include_links=True)
        result["revision_no"] = rev["revision_no"]
        result["preserved_links_count"] = len(result.get("links", []))

    _emit_audit(
        project_id=proj,
        entity_key=existing["req_code"],
        action="reanchor",
        actor_username=eff_actor,
        actor_role=actor_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        branch=existing["branch"],
        source_id=target_source_id,
        version=ver,
        summary=f"Re-anchored {existing['req_code']} from {existing.get('doc_version')} to {ver}",
        before_state={
            "doc_version": existing.get("doc_version"),
            "unit_index": existing.get("unit_index"),
            "unit_sha256": existing.get("unit_sha256"),
        },
        after_state={
            "doc_version": ver,
            "unit_index": target_idx,
            "unit_sha256": target_sha,
            "preserved_links_count": result["preserved_links_count"],
        },
    )
    return result


def link_requirement(
    project_id: str,
    req_id: str,
    target_type: str,
    target_ref: str,
    target_source_id: str = "__default__",
    target_branch: str = "main",
    link_confidence: float = 1.0,
    target_label: str = "",
    link_origin: str = "manual",
    verification_status: str = "unverified",
    metadata: Optional[Dict[str, Any]] = None,
    actor_username: str = "system",
    actor_role: str = "collaborator",
    actor_persona: str = "ba",
    auth_method: str = "internal",
) -> Dict[str, Any]:
    """Upsert a traceability link on `requirement_links` using ANSI `ON CONFLICT DO UPDATE`."""
    proj, _, _ = _normalize_project_branch(project_id)
    rid = str(req_id or "").strip()
    t_type = str(target_type or "").strip().lower()
    t_ref = str(target_ref or "").strip()
    t_src = str(target_source_id or "__default__").strip() or "__default__"
    t_br = str(target_branch or "main").strip() or "main"
    v_status = str(verification_status or "unverified").strip().lower()

    if not rid:
        raise ValidationError("req_id is required")
    if t_type not in VALID_LINK_TARGET_TYPES:
        raise ValidationError(
            f"Invalid target_type '{target_type}'; allowed: {VALID_LINK_TARGET_TYPES}"
        )
    if not t_ref:
        raise ValidationError("target_ref is required")
    if v_status not in VALID_LINK_STATUSES:
        raise ValidationError(
            f"Invalid verification_status '{verification_status}'; allowed: {VALID_LINK_STATUSES}"
        )

    conf = max(0.0, min(1.0, float(link_confidence)))
    meta_json = json.dumps(metadata or {})

    with _REQ_LOCK:
        _ensure_project_root_tables(proj, write=True)
        existing_req = _fetch_requirement_or_raise(proj, rid)
        now_ms = int(time.time() * 1000)
        link_id = f"rlnk_{uuid.uuid4().hex[:16]}"
        db.execute(
            """
            INSERT INTO requirement_links (
                id, project_id, requirement_id, target_type, target_source_id,
                target_branch, target_ref, target_label, link_origin,
                verification_status, confidence, metadata_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (project_id, requirement_id, target_type, target_source_id, target_branch, target_ref)
            DO UPDATE SET
                target_label = excluded.target_label,
                link_origin = excluded.link_origin,
                verification_status = excluded.verification_status,
                confidence = excluded.confidence,
                metadata_json = excluded.metadata_json,
                updated_at = excluded.updated_at
            """,
            (
                link_id,
                proj,
                rid,
                t_type,
                t_src,
                t_br,
                t_ref,
                target_label or t_ref,
                link_origin or "manual",
                v_status,
                conf,
                meta_json,
                now_ms,
                now_ms,
            ),
        )
        db.commit()
        saved = db.fetchone(
            """
            SELECT * FROM requirement_links
            WHERE project_id = ? AND requirement_id = ? AND target_type = ?
              AND target_source_id = ? AND target_branch = ? AND target_ref = ?
            """,
            (proj, rid, t_type, t_src, t_br, t_ref),
        )

    _emit_audit(
        project_id=proj,
        entity_key=existing_req["req_code"],
        action="link",
        actor_username=actor_username,
        actor_role=actor_role,
        actor_persona=actor_persona,
        auth_method=auth_method,
        branch=existing_req["branch"],
        source_id=t_src,
        summary=f"Linked {existing_req['req_code']} -> {t_type}:{t_ref}",
        after_state={"target_type": t_type, "target_ref": t_ref, "confidence": conf},
    )
    return _link_row_to_dict(dict(saved)) if saved else {"id": link_id, "requirement_id": rid}


def list_requirements(
    project_id: str,
    branch: Optional[str] = "main",
    doc_key: Optional[str] = None,
    status: Optional[str] = None,
    priority: Optional[str] = None,
    q: Optional[str] = None,
    offset: int = 0,
    limit: int = 100,
    include_links: bool = False,
) -> Dict[str, Any]:
    """List requirements for `project_id` with filtering and pagination."""
    proj, eff_branch, _ = _normalize_project_branch(project_id, branch)
    eff_offset = max(0, int(offset or 0))
    eff_limit = max(1, min(500, int(limit or 100)))

    if not _has_project_root_store(proj):
        return {
            "project_id": proj,
            "branch": eff_branch,
            "total": 0,
            "offset": eff_offset,
            "limit": eff_limit,
            "requirements": [],
        }

    _ensure_project_root_tables(proj, write=False)
    clauses = ["project_id = ?"]
    params: List[Any] = [proj]

    if branch is not None and str(branch).strip() not in ("", "all"):
        clauses.append("branch = ?")
        params.append(eff_branch)
    if doc_key is not None and str(doc_key).strip():
        clauses.append("doc_key = ?")
        params.append(str(doc_key).strip())
    if status is not None and str(status).strip() and str(status).strip().lower() != "all":
        clauses.append("status = ?")
        params.append(str(status).strip().lower())
    if priority is not None and str(priority).strip() and str(priority).strip().lower() != "all":
        clauses.append("priority = ?")
        params.append(str(priority).strip().upper())

    rows = db.fetchall(
        f"SELECT * FROM requirements WHERE {' AND '.join(clauses)} "
        "ORDER BY req_code ASC, created_at ASC",
        tuple(params),
    )

    items = [_req_row_to_dict(r) for r in rows]
    if q is not None and str(q).strip():
        q_low = str(q).strip().lower()
        items = [
            it
            for it in items
            if q_low in str(it.get("req_code") or "").lower()
            or q_low in str(it.get("title") or "").lower()
            or q_low in str(it.get("description") or "").lower()
            or q_low in str(it.get("gherkin_ac") or "").lower()
        ]

    total = len(items)
    paged = items[eff_offset : eff_offset + eff_limit]

    if include_links and paged:
        link_rows = db.fetchall(
            "SELECT * FROM requirement_links WHERE project_id = ? ORDER BY created_at ASC",
            (proj,),
        )
        links_by_req: Dict[str, List[Dict[str, Any]]] = {}
        for lr in link_rows:
            links_by_req.setdefault(str(lr["requirement_id"]), []).append(_link_row_to_dict(lr))
        for it in paged:
            it["links"] = links_by_req.get(str(it["id"]), [])

    return {
        "project_id": proj,
        "branch": eff_branch,
        "total": total,
        "offset": eff_offset,
        "limit": eff_limit,
        "requirements": paged,
    }


# ---------------------------------------------------------------------------
# 2. Deterministic Zero-Key EN/VI/JA Requirement Extractor
# ---------------------------------------------------------------------------


def _infer_priority_from_text(text: str) -> str:
    m = _PRIORITY_TOKEN_RE.search(text or "")
    if m:
        return m.group(1).upper()
    low = (text or "").lower()
    if any(k in low for k in ("critical", "mandatory", "bắt buộc", "必須")):
        return "P0"
    if any(k in low for k in ("optional", "should", "nice to have", "任意")):
        return "P2"
    return "P1"


def _clean_requirement_line(line: str) -> str:
    cleaned = re.sub(r"^\s*(?:[-*+]\s*|\d+[.)]\s*)", "", line or "").strip()
    return cleaned


def _extract_candidates_from_unit(
    unit_title: str,
    markdown_text: str,
) -> List[Dict[str, Any]]:
    """Parse EN/VI/JA Gherkin blocks, `REQ-` items, and normative statements from a unit."""
    lines = (markdown_text or "").splitlines()
    candidates: List[Dict[str, Any]] = []
    consumed: Set[int] = set()

    # Pass 1: Multilingual Gherkin blocks (EN Given/When/Then, VI Giả sử/Cho/Khi/Thì, JA 前提/もし/ならば)
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if _GHERKIN_START_RE.match(line):
            block_indices = [i]
            j = i + 1
            while j < n:
                nxt = lines[j]
                if not nxt.strip():
                    # Look ahead one line in case of blank line inside scenario
                    if j + 1 < n and _GHERKIN_CONT_RE.match(lines[j + 1]):
                        j += 1
                        continue
                    break
                if _GHERKIN_CONT_RE.match(nxt) or nxt.startswith(("  ", "\t")):
                    if _GHERKIN_START_RE.match(nxt) and re.match(
                        r"^\s*(?:[-*+]\s*)?(?:Scenario|Kịch\s*bản|シナリオ)", nxt, re.IGNORECASE
                    ):
                        break
                    block_indices.append(j)
                    j += 1
                else:
                    break

            block_text = "\n".join(lines[k].rstrip() for k in block_indices).strip()
            # Ensure block has at least one condition/action/outcome keyword (avoid false-positive "Cho ...")
            has_then_or_when = bool(
                re.search(
                    r"(?:Given|When|Then|Giả\s*sử|Khi|Thì|前提|もし|ならば)",
                    block_text,
                    re.IGNORECASE,
                )
            )
            if has_then_or_when and (
                len(block_indices) >= 2
                or re.search(r"(?:Given|Giả\s*sử|前提|Scenario|Kịch\s*bản|シナリオ)", block_text, re.IGNORECASE)
            ):
                for k in block_indices:
                    consumed.add(k)
                first_line = _clean_requirement_line(lines[block_indices[0]])
                explicit_code_m = _REQ_CODE_SEARCH_RE.search(block_text)
                if not explicit_code_m and i > 0:
                    explicit_code_m = _REQ_CODE_SEARCH_RE.search(lines[i - 1])
                    if explicit_code_m:
                        consumed.add(i - 1)
                scenario_title_m = re.match(
                    r"^(?:Scenario(?:\s+Outline)?|Kịch\s*bản|シナリオ)\s*[:：]\s*(.+)$",
                    first_line,
                    re.IGNORECASE,
                )
                title = (
                    scenario_title_m.group(1).strip()
                    if scenario_title_m
                    else (unit_title.strip() or first_line[:140])
                )
                candidates.append(
                    {
                        "explicit_code": explicit_code_m.group(1).upper() if explicit_code_m else None,
                        "title": title[:200],
                        "description": unit_title.strip() or title,
                        "gherkin_ac": block_text,
                        "priority": _infer_priority_from_text(block_text),
                    }
                )
                i = j
                continue
        i += 1

    # Pass 2: Explicit REQ-xxx lines & Normative EN/VI/JA statements not already in a Gherkin block
    for idx, raw_line in enumerate(lines):
        if idx in consumed:
            continue
        stripped = _clean_requirement_line(raw_line)
        if not stripped or stripped.startswith("#") or stripped.startswith("```"):
            continue

        explicit_m = _REQ_CODE_EXPLICIT_RE.match(stripped)
        if explicit_m:
            code = explicit_m.group(1).upper()
            body = explicit_m.group(2).strip()
            candidates.append(
                {
                    "explicit_code": code,
                    "title": body[:200],
                    "description": body,
                    "gherkin_ac": "",
                    "priority": _infer_priority_from_text(stripped),
                }
            )
            continue

        if (
            _NORMATIVE_EN_RE.search(stripped)
            or _NORMATIVE_VI_RE.search(stripped)
            or _NORMATIVE_JA_RE.search(stripped)
        ):
            explicit_code_m = _REQ_CODE_SEARCH_RE.search(stripped)
            candidates.append(
                {
                    "explicit_code": explicit_code_m.group(1).upper() if explicit_code_m else None,
                    "title": stripped[:200],
                    "description": stripped,
                    "gherkin_ac": "",
                    "priority": _infer_priority_from_text(stripped),
                }
            )

    return candidates


def _make_unique_req_code(
    doc_key: str,
    used_codes: Set[str],
    counter: int,
) -> Tuple[str, int]:
    slug = re.sub(r"[^A-Z0-9]+", "-", str(doc_key or "DOC").upper()).strip("-")[:16] or "DOC"
    idx = counter
    while True:
        cand = f"REQ-{slug}-{idx:03d}"
        if cand not in used_codes:
            used_codes.add(cand)
            return cand, idx + 1
        idx += 1


def extract_requirements_from_doc(
    project_id: str,
    doc_key: str,
    version: str,
    branch: str = "main",
    source_id: Optional[str] = None,
    actor_username: str = "system",
) -> Dict[str, Any]:
    """Deterministic zero-key extractor supporting EN/VI/JA Gherkin & normative rules from `document_units`."""
    proj, eff_branch, _ = _normalize_project_branch(project_id, branch, source_id)
    d_key = str(doc_key or "").strip()
    d_ver = str(version or "").strip()
    if not d_key:
        raise ValidationError("doc_key is required")
    if not d_ver:
        raise ValidationError("version is required")

    try:
        content_payload = get_document_content(
            project_id=proj,
            doc_key=d_key,
            version=d_ver,
            branch=eff_branch,
            source_id=source_id,
            unit_offset=0,
            unit_limit=500,
            format="units",
        )
    except KeyError as exc:
        raise NotFoundError(str(exc)) from exc

    units = list(content_payload.get("units") or [])
    total_units = int(content_payload.get("total_units") or len(units))
    offset = len(units)
    while offset < total_units:
        more = get_document_content(
            project_id=proj,
            doc_key=d_key,
            version=d_ver,
            branch=eff_branch,
            source_id=content_payload.get("source_id") or source_id,
            unit_offset=offset,
            unit_limit=500,
            format="units",
        )
        more_units = list(more.get("units") or [])
        if not more_units:
            break
        units.extend(more_units)
        offset += len(more_units)

    eff_source = str(content_payload.get("source_id") or source_id or "__shared__").strip() or "__shared__"
    _ensure_project_root_tables(proj, write=True)
    all_proj_reqs = db.fetchall(
        "SELECT * FROM requirements WHERE project_id = ? AND branch = ?",
        (proj, eff_branch),
    )
    used_codes: Set[str] = {str(r["req_code"]).upper() for r in all_proj_reqs}
    existing_by_code: Dict[str, Dict[str, Any]] = {
        str(r["req_code"]).upper(): dict(r) for r in all_proj_reqs
    }
    existing_by_anchor_title: Dict[Tuple[Optional[int], str, str], Dict[str, Any]] = {}
    for er in all_proj_reqs:
        existing_by_anchor_title[
            (er.get("unit_index"), str(er.get("unit_sha256") or ""), str(er.get("title") or "").strip().lower())
        ] = dict(er)

    results: List[Dict[str, Any]] = []
    auto_counter = 1

    for unit in units:
        u_idx = int(unit.get("unit_index") or 0)
        u_title = str(unit.get("unit_title") or "")
        u_md = str(unit.get("markdown_text") or "")
        u_sha = str(unit.get("unit_sha256") or "").strip()
        if not u_sha:
            u_sha = hashlib.sha256(u_md.encode("utf-8")).hexdigest()

        candidates = _extract_candidates_from_unit(u_title, u_md)
        for cand in candidates:
            explicit = cand.get("explicit_code")
            title = cand["title"]
            anchor_key = (u_idx, u_sha, title.strip().lower())

            if explicit and explicit in existing_by_code:
                existing_req = existing_by_code[explicit]
                if existing_req.get("doc_key") == d_key and existing_req.get("doc_version") == d_ver:
                    results.append(get_requirement(proj, existing_req["id"], include_revisions=False, include_links=False))
                    continue
                req_code, auto_counter = _make_unique_req_code(d_key, used_codes, auto_counter)
            elif explicit:
                req_code = explicit
                used_codes.add(req_code)
            elif anchor_key in existing_by_anchor_title:
                matched = existing_by_anchor_title[anchor_key]
                if matched.get("doc_key") == d_key and matched.get("doc_version") == d_ver:
                    results.append(_req_row_to_dict(matched))
                    continue
                req_code, auto_counter = _make_unique_req_code(d_key, used_codes, auto_counter)
            else:
                req_code, auto_counter = _make_unique_req_code(d_key, used_codes, auto_counter)

            created = create_requirement(
                project_id=proj,
                req_code=req_code,
                title=title,
                description=cand.get("description") or title,
                branch=eff_branch,
                source_id=eff_source,
                doc_key=d_key,
                doc_version=d_ver,
                unit_index=u_idx,
                unit_sha256=u_sha,
                gherkin_ac=cand.get("gherkin_ac") or "",
                priority=cand.get("priority") or "P1",
                change_reason=f"Extracted from {d_key}@{d_ver} unit {u_idx}",
                actor_username=actor_username,
            )
            results.append(created)

    return {
        "project_id": proj,
        "branch": eff_branch,
        "source_id": eff_source,
        "doc_key": d_key,
        "doc_version": d_ver,
        "requirements": results,
        "extracted_count": len(results),
        "provider_used": "deterministic_offline",
        "fallback_reason": "Zero-key deterministic EN/VI/JA extractor",
    }


# ---------------------------------------------------------------------------
# 3. Interactive RTM Builder & Formula-Safe Excel Export
# ---------------------------------------------------------------------------


def _batch_load_active_doc_units(
    project_id: str,
    branch: str,
    reqs: List[Dict[str, Any]],
) -> Tuple[Dict[Tuple[str, str], str], Dict[Tuple[str, str, int], str], Dict[Tuple[str, str], Set[str]]]:
    """Batch-query active `document_versions` and `document_units` grouped by source_id."""
    active_ver_by_doc: Dict[Tuple[str, str], str] = {}
    active_sha_by_idx: Dict[Tuple[str, str, int], str] = {}
    active_shas_by_doc: Dict[Tuple[str, str], Set[str]] = {}

    doc_keys = sorted({str(r["doc_key"]) for r in reqs if r.get("doc_key")})
    if not doc_keys:
        return active_ver_by_doc, active_sha_by_idx, active_shas_by_doc

    req_sources: Set[str] = {str(r.get("source_id") or "__shared__") for r in reqs if r.get("doc_key")}
    # Always inspect root schema (`None`) plus any sub-sources present in requirements
    ctx_sources: List[Optional[str]] = [None]
    for s in sorted(req_sources):
        cs = _ctx_source_arg(s)
        if cs is not None and cs not in ctx_sources:
            ctx_sources.append(cs)

    placeholders = ",".join("?" for _ in doc_keys)
    for ctx_src in ctx_sources:
        if ctx_src is not None and not tenant_manager.has_branch(project_id, branch, source_id=ctx_src):
            continue
        with tenant_context(project_id, branch, source_id=ctx_src):
            ver_rows = db.fetchall(
                f"SELECT doc_key, version, COALESCE(source_id, '__default__') AS source_id, "
                f"created_at, updated_at FROM document_versions "
                f"WHERE project_id = ? AND branch = ? AND status = 'active' "
                f"AND doc_key IN ({placeholders}) "
                f"ORDER BY updated_at DESC, created_at DESC",
                tuple([project_id, branch] + doc_keys),
            )
            if not ver_rows:
                continue

            selected_versions: Dict[Tuple[str, str], str] = {}
            for vr in ver_rows:
                key = (str(vr.get("source_id") or "__default__"), str(vr["doc_key"]))
                if key not in selected_versions:
                    selected_versions[key] = str(vr["version"])
                    active_ver_by_doc[key] = str(vr["version"])

            unit_rows = db.fetchall(
                f"SELECT doc_key, version, COALESCE(source_id, '__default__') AS source_id, "
                f"unit_index, unit_sha256 FROM document_units "
                f"WHERE project_id = ? AND branch = ? AND doc_key IN ({placeholders})",
                tuple([project_id, branch] + doc_keys),
            )
            for ur in unit_rows:
                src = str(ur.get("source_id") or "__default__")
                dk = str(ur["doc_key"])
                ver = str(ur["version"])
                if selected_versions.get((src, dk)) != ver:
                    continue
                sha = str(ur.get("unit_sha256") or "")
                idx = ur.get("unit_index")
                if idx is not None:
                    active_sha_by_idx[(src, dk, int(idx))] = sha
                if sha:
                    active_shas_by_doc.setdefault((src, dk), set()).add(sha)

    return active_ver_by_doc, active_sha_by_idx, active_shas_by_doc


def _resolve_active_doc_match(
    req: Dict[str, Any],
    active_ver_by_doc: Dict[Tuple[str, str], str],
    active_sha_by_idx: Dict[Tuple[str, str, int], str],
    active_shas_by_doc: Dict[Tuple[str, str], Set[str]],
) -> Tuple[Optional[str], Optional[str], bool]:
    """Compare requirement anchor against active doc version/units to detect drift."""
    dk = req.get("doc_key")
    if not dk:
        return None, None, False

    req_src = str(req.get("source_id") or "__shared__")
    candidate_sources = [req_src]
    if req_src in ("__shared__", "__default__"):
        alt = "__default__" if req_src == "__shared__" else "__shared__"
        candidate_sources.append(alt)

    matched_src: Optional[str] = None
    active_ver: Optional[str] = None
    for cs in candidate_sources:
        if (cs, dk) in active_ver_by_doc:
            matched_src = cs
            active_ver = active_ver_by_doc[(cs, dk)]
            break

    if matched_src is None or active_ver is None:
        return None, None, False

    u_idx = req.get("unit_index")
    req_sha = str(req.get("unit_sha256") or "").strip() or None
    req_ver = str(req.get("doc_version") or "").strip() or None
    active_unit_sha = (
        active_sha_by_idx.get((matched_src, dk, int(u_idx)))
        if u_idx is not None
        else None
    )
    active_doc_shas = active_shas_by_doc.get((matched_src, dk), set())

    drifted = False
    if req_sha:
        if active_unit_sha is not None and active_unit_sha != req_sha:
            drifted = True
        elif active_unit_sha is None and req_sha not in active_doc_shas:
            drifted = True
    elif req_ver and req_ver != active_ver:
        drifted = True

    return active_ver, active_unit_sha, drifted


def build_rtm(
    project_id: str,
    branch: str = "main",
    filter_mode: str = "all",
    priority: Optional[str] = None,
    doc_key: Optional[str] = None,
    offset: int = 0,
    limit: int = 100,
) -> Dict[str, Any]:
    """Build an interactive Requirements Traceability Matrix with UAT & drift intelligence."""
    proj, eff_branch, _ = _normalize_project_branch(project_id, branch)
    f_mode = str(filter_mode or "all").strip().lower()
    if f_mode not in VALID_RTM_FILTERS:
        raise ValidationError(
            f"Invalid filter_mode '{filter_mode}'; allowed: {VALID_RTM_FILTERS}"
        )
    eff_offset = max(0, int(offset or 0))
    eff_limit = max(1, min(1000, int(limit or 100)))

    empty_summary = {
        "project_id": proj,
        "branch": eff_branch,
        "total": 0,
        "covered": 0,
        "orphan": 0,
        "untested": 0,
        "drifted": 0,
        "unapproved": 0,
        "coverage_pct": 0.0,
    }
    if not _has_project_root_store(proj):
        return {
            "summary": empty_summary,
            "rows": [],
            "total": 0,
            "offset": eff_offset,
            "limit": eff_limit,
        }

    _ensure_project_root_tables(proj, write=False)
    clauses = ["project_id = ?", "branch = ?"]
    params: List[Any] = [proj, eff_branch]
    if priority is not None and str(priority).strip() and str(priority).strip().lower() != "all":
        clauses.append("priority = ?")
        params.append(_normalize_priority(priority))
    if doc_key is not None and str(doc_key).strip():
        clauses.append("doc_key = ?")
        params.append(str(doc_key).strip())

    req_rows = [
        _req_row_to_dict(r)
        for r in db.fetchall(
            f"SELECT * FROM requirements WHERE {' AND '.join(clauses)} "
            "ORDER BY req_code ASC, created_at ASC",
            tuple(params),
        )
    ]

    if not req_rows:
        return {
            "summary": empty_summary,
            "rows": [],
            "total": 0,
            "offset": eff_offset,
            "limit": eff_limit,
        }

    # Batch-fetch all requirement_links for the project
    link_rows = db.fetchall(
        "SELECT * FROM requirement_links WHERE project_id = ? ORDER BY created_at ASC",
        (proj,),
    )
    links_by_req: Dict[str, List[Dict[str, Any]]] = {}
    for lr in link_rows:
        links_by_req.setdefault(str(lr["requirement_id"]), []).append(_link_row_to_dict(lr))

    # Batch-fetch active document_versions & document_units
    active_ver_by_doc, active_sha_by_idx, active_shas_by_doc = _batch_load_active_doc_units(
        proj, eff_branch, req_rows
    )

    # Batch-fetch UAT summaries from registered UATStatusProvider (optional)
    uat_summary_map: Dict[str, Dict[str, Any]] = {}
    uat_provider = get_uat_status_provider()
    if uat_provider is not None:
        try:
            uat_summary_map = uat_provider.get_requirement_uat_summary(
                project_id=proj,
                branch=eff_branch,
                requirement_ids=[str(r["id"]) for r in req_rows],
            ) or {}
        except Exception as exc:  # pragma: no cover - defensive provider isolation
            logger.warning("UATStatusProvider lookup failed for %s: %s", proj, exc)

    counts = {
        "covered": 0,
        "orphan": 0,
        "untested": 0,
        "drifted": 0,
        "unapproved": 0,
    }
    all_rtm_rows: List[Dict[str, Any]] = []

    for req in req_rows:
        rid = str(req["id"])
        r_links = links_by_req.get(rid, [])
        code_links = [lk for lk in r_links if lk.get("target_type") in _CODE_LINK_TYPES]
        api_links = [lk for lk in r_links if lk.get("target_type") == "api_route"]
        test_links = [lk for lk in r_links if lk.get("target_type") in _TEST_LINK_TYPES]
        external_links = [lk for lk in r_links if lk.get("target_type") == "external_ticket"]

        uat_info = uat_summary_map.get(rid) or uat_summary_map.get(req["req_code"]) or {}
        has_uat = bool(
            uat_info
            and (
                int(uat_info.get("total_count") or 0) > 0
                or int(uat_info.get("pass_count") or 0) > 0
                or int(uat_info.get("fail_count") or 0) > 0
                or int(uat_info.get("blocked_count") or 0) > 0
                or int(uat_info.get("retest_ready_count") or 0) > 0
                or int(uat_info.get("pending_count") or 0) > 0
                or bool(uat_info.get("latest_status"))
            )
        )

        active_ver, active_unit_sha, sha_drifted = _resolve_active_doc_match(
            req, active_ver_by_doc, active_sha_by_idx, active_shas_by_doc
        )
        link_drifted = any(lk.get("verification_status") == "drifted" for lk in r_links)
        is_drifted = bool(sha_drifted or link_drifted)
        is_orphan = len(code_links) == 0
        is_untested = len(test_links) == 0 and not has_uat
        is_unapproved = str(req.get("status") or "draft").lower() in ("draft", "in_review")

        if is_drifted:
            classification = "Drifted"
            counts["drifted"] += 1
        elif is_orphan:
            classification = "Orphan"
            counts["orphan"] += 1
        elif is_untested:
            classification = "Untested"
            counts["untested"] += 1
        else:
            classification = "Covered"
            counts["covered"] += 1

        if is_unapproved:
            counts["unapproved"] += 1

        all_rtm_rows.append(
            {
                "id": rid,
                "req_code": req["req_code"],
                "title": req["title"],
                "description": req.get("description") or "",
                "gherkin_ac": req.get("gherkin_ac") or "",
                "req_type": req.get("req_type") or "functional",
                "priority": req.get("priority") or "P1",
                "status": req.get("status") or "draft",
                "owner": req.get("owner"),
                "source_id": req.get("source_id") or "__shared__",
                "doc_key": req.get("doc_key"),
                "doc_version": req.get("doc_version"),
                "unit_index": req.get("unit_index"),
                "unit_sha256": req.get("unit_sha256"),
                "active_doc_version": active_ver,
                "active_unit_sha256": active_unit_sha,
                "classification": classification,
                "status_label": classification,
                "reanchor_recommended": is_drifted,
                "flags": {
                    "covered": classification == "Covered",
                    "orphan": is_orphan,
                    "untested": is_untested,
                    "drifted": is_drifted,
                    "unapproved": is_unapproved,
                },
                "code_links": code_links,
                "api_links": api_links,
                "test_links": test_links,
                "external_links": external_links,
                "all_links": r_links,
                "uat_summary": uat_info,
                "uat_status": str(uat_info.get("latest_status") or "not_executed"),
            }
        )

    if f_mode == "all":
        filtered_rows = all_rtm_rows
    elif f_mode == "unapproved":
        filtered_rows = [r for r in all_rtm_rows if r["flags"]["unapproved"]]
    else:
        filtered_rows = [r for r in all_rtm_rows if r["classification"].lower() == f_mode]

    total_all = len(all_rtm_rows)
    total_filtered = len(filtered_rows)
    paged_rows = filtered_rows[eff_offset : eff_offset + eff_limit]

    summary = {
        "project_id": proj,
        "branch": eff_branch,
        "total": total_all,
        "covered": counts["covered"],
        "orphan": counts["orphan"],
        "untested": counts["untested"],
        "drifted": counts["drifted"],
        "unapproved": counts["unapproved"],
        "coverage_pct": round((counts["covered"] / total_all) * 100.0, 2) if total_all else 0.0,
    }

    return {
        "summary": summary,
        "rows": paged_rows,
        "total": total_filtered,
        "offset": eff_offset,
        "limit": eff_limit,
    }


def export_rtm_xlsx(
    project_id: str,
    branch: str = "main",
    filter_mode: str = "all",
    priority: Optional[str] = None,
    doc_key: Optional[str] = None,
) -> bytes:
    """Export the RTM to a multi-sheet `.xlsx` workbook with CWE-1236 formula-injection sanitization."""
    rtm = build_rtm(
        project_id=project_id,
        branch=branch,
        filter_mode=filter_mode,
        priority=priority,
        doc_key=doc_key,
        offset=0,
        limit=10000,
    )
    summary = rtm["summary"]
    rows = rtm["rows"]

    wb = openpyxl.Workbook()
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1F497D", end_color="1F497D", fill_type="solid")
    header_align = Alignment(horizontal="center", vertical="center", wrap_text=True)

    def _append_safe_row(ws: Any, values: Sequence[Any]) -> None:
        ws.append([sanitize_spreadsheet_cell(v) for v in values])

    def _style_header(ws: Any, headers: List[str]) -> None:
        _append_safe_row(ws, headers)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align

    # Sheet 1: RTM_Matrix
    ws_matrix = wb.active
    ws_matrix.title = "RTM_Matrix"
    _style_header(
        ws_matrix,
        [
            "Req Code",
            "Title",
            "Priority",
            "Lifecycle Status",
            "RTM Classification",
            "Doc Key",
            "Doc Version",
            "Unit Index",
            "Code / API Links",
            "Test Links",
            "UAT Status",
            "UAT Pass / Fail / Blocked",
            "Gherkin AC",
            "Owner",
        ],
    )
    for r in rows:
        code_refs = ", ".join(str(lk.get("target_ref") or "") for lk in r.get("code_links", []))
        test_refs = ", ".join(str(lk.get("target_ref") or "") for lk in r.get("test_links", []))
        uat = r.get("uat_summary") or {}
        uat_counts = (
            f"{int(uat.get('pass_count') or 0)}/"
            f"{int(uat.get('fail_count') or 0)}/"
            f"{int(uat.get('blocked_count') or 0)}"
        )
        _append_safe_row(
            ws_matrix,
            [
                r.get("req_code") or "",
                r.get("title") or "",
                r.get("priority") or "",
                r.get("status") or "",
                r.get("classification") or "",
                r.get("doc_key") or "",
                r.get("doc_version") or "",
                "" if r.get("unit_index") is None else r.get("unit_index"),
                code_refs,
                test_refs,
                r.get("uat_status") or "",
                uat_counts,
                r.get("gherkin_ac") or "",
                r.get("owner") or "",
            ],
        )

    # Sheet 2: Summary_And_Gaps
    ws_summary = wb.create_sheet(title="Summary_And_Gaps")
    _style_header(ws_summary, ["Metric", "Value", "Notes"])
    _append_safe_row(ws_summary, ["Project ID", summary["project_id"], "Scoped tenant project"])
    _append_safe_row(ws_summary, ["Branch", summary["branch"], "Target branch"])
    _append_safe_row(ws_summary, ["Total Requirements", summary["total"], ""])
    _append_safe_row(ws_summary, ["Covered", summary["covered"], "Linked to code/API and tested"])
    _append_safe_row(ws_summary, ["Orphan", summary["orphan"], "Missing code/API links"])
    _append_safe_row(ws_summary, ["Untested", summary["untested"], "Missing test links and UAT executions"])
    _append_safe_row(ws_summary, ["Drifted", summary["drifted"], "Anchored unit SHA-256 differs from active doc"])
    _append_safe_row(ws_summary, ["Unapproved", summary["unapproved"], "Status in draft or in_review"])
    _append_safe_row(ws_summary, ["Coverage %", f"{summary['coverage_pct']}%", ""])
    _append_safe_row(ws_summary, ["", "", ""])
    _append_safe_row(ws_summary, ["Gap Req Code", "Classification", "Title / Action Needed"])

    for r in rows:
        cls = r.get("classification")
        if cls != "Covered":
            action_note = (
                f"Re-anchor from {r.get('doc_version')} to {r.get('active_doc_version')}"
                if cls == "Drifted"
                else ("Link code/API implementation" if cls == "Orphan" else "Add test intent or UAT execution")
            )
            _append_safe_row(
                ws_summary,
                [
                    r.get("req_code") or "",
                    cls,
                    f"{r.get('title') or ''} — {action_note}",
                ],
            )

    for ws in wb.worksheets:
        for col in ws.columns:
            max_len = max(len(str(cell.value or "")) for cell in col)
            col_letter = openpyxl.utils.get_column_letter(col[0].column)
            ws.column_dimensions[col_letter].width = min(max(max_len + 3, 14), 50)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 4. Structural OpenAPI Breaking-Change Detector & Document Impact Analysis
# ---------------------------------------------------------------------------


def _parse_openapi_document(raw_text: str) -> Optional[Dict[str, Any]]:
    text = str(raw_text or "").strip()
    if not text:
        return None

    candidates: List[str] = [text]
    for m in _OPENAPI_FENCE_RE.finditer(text):
        inner = m.group(1).strip()
        if inner:
            candidates.append(inner)

    for cand in candidates:
        parsed: Any = None
        if cand.startswith("{"):
            try:
                parsed = json.loads(cand)
            except Exception:
                parsed = None
        if parsed is None:
            try:
                parsed = yaml.safe_load(cand)
            except Exception:
                parsed = None
        if isinstance(parsed, dict) and (
            "openapi" in parsed
            or "swagger" in parsed
            or ("paths" in parsed and isinstance(parsed.get("paths"), dict))
        ):
            return parsed
    return None


def _resolve_ref(spec: Dict[str, Any], obj: Any, seen: Optional[Set[str]] = None) -> Any:
    if not isinstance(obj, dict):
        return obj
    ref = obj.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return obj
    visited = set(seen or set())
    if ref in visited:
        return obj
    visited.add(ref)

    node: Any = spec
    for part in ref[2:].split("/"):
        unescaped = part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and unescaped in node:
            node = node[unescaped]
        else:
            return obj
    return _resolve_ref(spec, node, visited)


def _extract_schema_shape(spec: Dict[str, Any], schema: Any, seen: Optional[Set[str]] = None) -> Dict[str, Any]:
    resolved = _resolve_ref(spec, schema, seen)
    if not isinstance(resolved, dict):
        return {"type": None, "required": set(), "properties": {}}

    s_type = resolved.get("type")
    req_fields: Set[str] = set(str(f) for f in (resolved.get("required") or []))
    props: Dict[str, Any] = {}

    if isinstance(resolved.get("properties"), dict):
        for k, v in resolved["properties"].items():
            props[str(k)] = _resolve_ref(spec, v, seen)

    if isinstance(resolved.get("allOf"), list):
        for sub in resolved["allOf"]:
            sub_shape = _extract_schema_shape(spec, sub, seen)
            if not s_type and sub_shape.get("type"):
                s_type = sub_shape["type"]
            req_fields.update(sub_shape["required"])
            props.update(sub_shape["properties"])

    if not s_type and props:
        s_type = "object"
    return {"type": s_type, "required": req_fields, "properties": props}


def _schema_type_signature(spec: Dict[str, Any], schema: Any) -> Optional[str]:
    resolved = _resolve_ref(spec, schema)
    if not isinstance(resolved, dict):
        return None
    s_type = resolved.get("type")
    if s_type == "array":
        item_sig = _schema_type_signature(spec, resolved.get("items"))
        return f"array<{item_sig or 'any'}>"
    if s_type:
        return str(s_type)
    if isinstance(resolved.get("properties"), dict):
        return "object"
    return None


def _collect_operation_params(
    spec: Dict[str, Any],
    path_item: Dict[str, Any],
    operation: Dict[str, Any],
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    params: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for raw_list in (path_item.get("parameters") or [], operation.get("parameters") or []):
        if not isinstance(raw_list, list):
            continue
        for item in raw_list:
            p = _resolve_ref(spec, item)
            if not isinstance(p, dict):
                continue
            name = str(p.get("name") or "")
            loc = str(p.get("in") or "query").lower()
            if name:
                params[(name, loc)] = p
    return params


def _extract_request_body_schemas(
    spec: Dict[str, Any],
    operation: Dict[str, Any],
    params: Dict[Tuple[str, str], Dict[str, Any]],
) -> Tuple[bool, Dict[str, Any]]:
    req_body = _resolve_ref(spec, operation.get("requestBody"))
    if isinstance(req_body, dict):
        is_req = bool(req_body.get("required", False))
        content = req_body.get("content") or {}
        schemas: Dict[str, Any] = {}
        if isinstance(content, dict):
            for ctype, cdef in content.items():
                if isinstance(cdef, dict) and "schema" in cdef:
                    schemas[str(ctype)] = cdef["schema"]
        return is_req, schemas

    # Swagger 2.0 `in: body` fallback
    for (_, loc), p in params.items():
        if loc == "body" and isinstance(p.get("schema"), dict):
            return bool(p.get("required", False)), {"application/json": p["schema"]}
    return False, {}


def _extract_response_schemas(
    spec: Dict[str, Any],
    response_obj: Any,
) -> Dict[str, Any]:
    resp = _resolve_ref(spec, response_obj)
    if not isinstance(resp, dict):
        return {}
    out: Dict[str, Any] = {}
    content = resp.get("content")
    if isinstance(content, dict):
        for ctype, cdef in content.items():
            if isinstance(cdef, dict) and "schema" in cdef:
                out[str(ctype)] = cdef["schema"]
    elif "schema" in resp:
        out["application/json"] = resp["schema"]
    return out


def detect_openapi_breaking_changes(from_text: str, to_text: str) -> Dict[str, Any]:
    """Structurally compare two OpenAPI 2.0/3.x documents and classify breaking vs non-breaking changes."""
    from_spec = _parse_openapi_document(from_text)
    to_spec = _parse_openapi_document(to_text)

    if from_spec is None and to_spec is None:
        return {"is_openapi": False, "breaking_changes": [], "non_breaking_changes": []}

    from_spec = from_spec or {}
    to_spec = to_spec or {}
    from_paths = from_spec.get("paths") if isinstance(from_spec.get("paths"), dict) else {}
    to_paths = to_spec.get("paths") if isinstance(to_spec.get("paths"), dict) else {}

    breaking: List[Dict[str, Any]] = []
    non_breaking: List[Dict[str, Any]] = []

    for path, f_path_item_raw in from_paths.items():
        if path not in to_paths:
            breaking.append(
                {
                    "type": "removed_path",
                    "path": path,
                    "method": None,
                    "detail": f"Endpoint path '{path}' was removed",
                    "severity": "critical",
                }
            )
            continue

        f_path_item = _resolve_ref(from_spec, f_path_item_raw) or {}
        t_path_item = _resolve_ref(to_spec, to_paths[path]) or {}
        if not isinstance(f_path_item, dict) or not isinstance(t_path_item, dict):
            continue

        for method in sorted(_HTTP_METHODS):
            f_op = f_path_item.get(method)
            t_op = t_path_item.get(method)
            if f_op is None and t_op is None:
                continue
            if f_op is not None and t_op is None:
                breaking.append(
                    {
                        "type": "removed_method",
                        "path": path,
                        "method": method.upper(),
                        "detail": f"Operation '{method.upper()} {path}' was removed",
                        "severity": "critical",
                    }
                )
                continue
            if f_op is None and t_op is not None:
                non_breaking.append(
                    {
                        "type": "added_method",
                        "path": path,
                        "method": method.upper(),
                        "detail": f"Operation '{method.upper()} {path}' was added",
                    }
                )
                continue

            f_op = _resolve_ref(from_spec, f_op) or {}
            t_op = _resolve_ref(to_spec, t_op) or {}

            # 1. Parameters
            f_params = _collect_operation_params(from_spec, f_path_item, f_op)
            t_params = _collect_operation_params(to_spec, t_path_item, t_op)

            for p_key, t_p in t_params.items():
                p_name, p_loc = p_key
                if p_loc == "body":
                    continue
                t_req = bool(t_p.get("required", p_loc == "path"))
                if p_key not in f_params:
                    if t_req:
                        breaking.append(
                            {
                                "type": "added_required_parameter",
                                "path": path,
                                "method": method.upper(),
                                "field": p_name,
                                "location": p_loc,
                                "detail": f"New required {p_loc} parameter '{p_name}' added to {method.upper()} {path}",
                                "severity": "high",
                            }
                        )
                    else:
                        non_breaking.append(
                            {
                                "type": "added_optional_parameter",
                                "path": path,
                                "method": method.upper(),
                                "field": p_name,
                                "location": p_loc,
                                "detail": f"Optional {p_loc} parameter '{p_name}' added to {method.upper()} {path}",
                            }
                        )
                else:
                    f_p = f_params[p_key]
                    f_req = bool(f_p.get("required", p_loc == "path"))
                    if not f_req and t_req:
                        breaking.append(
                            {
                                "type": "parameter_became_required",
                                "path": path,
                                "method": method.upper(),
                                "field": p_name,
                                "location": p_loc,
                                "detail": f"Parameter '{p_name}' ({p_loc}) became required on {method.upper()} {path}",
                                "severity": "high",
                            }
                        )
                    f_pt = _schema_type_signature(from_spec, f_p.get("schema") or f_p)
                    t_pt = _schema_type_signature(to_spec, t_p.get("schema") or t_p)
                    if f_pt and t_pt and f_pt != t_pt:
                        breaking.append(
                            {
                                "type": "parameter_type_changed",
                                "path": path,
                                "method": method.upper(),
                                "field": p_name,
                                "location": p_loc,
                                "detail": f"Parameter '{p_name}' type changed {f_pt} -> {t_pt} on {method.upper()} {path}",
                                "severity": "high",
                            }
                        )

            # 2. Request Body
            f_body_req, f_body_schemas = _extract_request_body_schemas(from_spec, f_op, f_params)
            t_body_req, t_body_schemas = _extract_request_body_schemas(to_spec, t_op, t_params)
            if not f_body_schemas and t_body_schemas and t_body_req:
                breaking.append(
                    {
                        "type": "added_required_request_body",
                        "path": path,
                        "method": method.upper(),
                        "detail": f"Required requestBody added to {method.upper()} {path}",
                        "severity": "high",
                    }
                )
            elif f_body_schemas and not f_body_req and t_body_req:
                breaking.append(
                    {
                        "type": "request_body_became_required",
                        "path": path,
                        "method": method.upper(),
                        "detail": f"requestBody became required on {method.upper()} {path}",
                        "severity": "high",
                    }
                )

            for ctype, t_schema in t_body_schemas.items():
                if ctype not in f_body_schemas:
                    continue
                f_shape = _extract_schema_shape(from_spec, f_body_schemas[ctype])
                t_shape = _extract_schema_shape(to_spec, t_schema)
                if f_shape["type"] and t_shape["type"] and f_shape["type"] != t_shape["type"]:
                    breaking.append(
                        {
                            "type": "request_body_type_changed",
                            "path": path,
                            "method": method.upper(),
                            "detail": f"Request body type changed {f_shape['type']} -> {t_shape['type']} on {method.upper()} {path}",
                            "severity": "high",
                        }
                    )
                for req_field in sorted(t_shape["required"] - f_shape["required"]):
                    breaking.append(
                        {
                            "type": "added_required_body_field",
                            "path": path,
                            "method": method.upper(),
                            "field": req_field,
                            "location": f"requestBody:{ctype}",
                            "detail": f"Required body field '{req_field}' added on {method.upper()} {path}",
                            "severity": "high",
                        }
                    )
                for prop_name, t_prop_schema in t_shape["properties"].items():
                    if prop_name in f_shape["properties"]:
                        f_sig = _schema_type_signature(from_spec, f_shape["properties"][prop_name])
                        t_sig = _schema_type_signature(to_spec, t_prop_schema)
                        if f_sig and t_sig and f_sig != t_sig:
                            breaking.append(
                                {
                                    "type": "request_body_field_type_changed",
                                    "path": path,
                                    "method": method.upper(),
                                    "field": prop_name,
                                    "detail": f"Body field '{prop_name}' type changed {f_sig} -> {t_sig} on {method.upper()} {path}",
                                    "severity": "high",
                                }
                            )
                    elif prop_name not in t_shape["required"]:
                        non_breaking.append(
                            {
                                "type": "added_optional_body_field",
                                "path": path,
                                "method": method.upper(),
                                "field": prop_name,
                                "detail": f"Optional body field '{prop_name}' added on {method.upper()} {path}",
                            }
                        )

            # 3. Responses
            f_resps = f_op.get("responses") if isinstance(f_op.get("responses"), dict) else {}
            t_resps = t_op.get("responses") if isinstance(t_op.get("responses"), dict) else {}
            for status_code, f_resp_obj in f_resps.items():
                sc_str = str(status_code)
                if sc_str not in t_resps and status_code not in t_resps:
                    breaking.append(
                        {
                            "type": "removed_response_status",
                            "path": path,
                            "method": method.upper(),
                            "status_code": sc_str,
                            "detail": f"Response status '{sc_str}' removed from {method.upper()} {path}",
                            "severity": "high",
                        }
                    )
                    continue

                t_resp_obj = t_resps.get(sc_str, t_resps.get(status_code))
                f_r_schemas = _extract_response_schemas(from_spec, f_resp_obj)
                t_r_schemas = _extract_response_schemas(to_spec, t_resp_obj)
                for ctype, f_rs in f_r_schemas.items():
                    if ctype not in t_r_schemas:
                        continue
                    f_sig = _schema_type_signature(from_spec, f_rs)
                    t_sig = _schema_type_signature(to_spec, t_r_schemas[ctype])
                    if f_sig and t_sig and f_sig != t_sig:
                        breaking.append(
                            {
                                "type": "changed_response_schema_type",
                                "path": path,
                                "method": method.upper(),
                                "status_code": sc_str,
                                "detail": f"Response {sc_str} schema type changed {f_sig} -> {t_sig} on {method.upper()} {path}",
                                "severity": "high",
                            }
                        )
                    f_shape = _extract_schema_shape(from_spec, f_rs)
                    t_shape = _extract_schema_shape(to_spec, t_r_schemas[ctype])
                    for prop_name, f_prop_schema in f_shape["properties"].items():
                        if prop_name in t_shape["properties"]:
                            fp_sig = _schema_type_signature(from_spec, f_prop_schema)
                            tp_sig = _schema_type_signature(to_spec, t_shape["properties"][prop_name])
                            if fp_sig and tp_sig and fp_sig != tp_sig:
                                breaking.append(
                                    {
                                        "type": "changed_response_schema_type",
                                        "path": path,
                                        "method": method.upper(),
                                        "status_code": sc_str,
                                        "field": prop_name,
                                        "detail": f"Response {sc_str} field '{prop_name}' type changed {fp_sig} -> {tp_sig} on {method.upper()} {path}",
                                        "severity": "high",
                                    }
                                )

            for status_code in t_resps:
                sc_str = str(status_code)
                if sc_str not in f_resps and status_code not in f_resps:
                    non_breaking.append(
                        {
                            "type": "added_response_status",
                            "path": path,
                            "method": method.upper(),
                            "status_code": sc_str,
                            "detail": f"Response status '{sc_str}' added to {method.upper()} {path}",
                        }
                    )

    for path in to_paths:
        if path not in from_paths:
            non_breaking.append(
                {
                    "type": "added_path",
                    "path": path,
                    "method": None,
                    "detail": f"Endpoint path '{path}' was added",
                }
            )

    return {
        "is_openapi": True,
        "breaking_changes": breaking,
        "non_breaking_changes": non_breaking,
    }


def _fetch_subgraph_once(
    store: Optional[Any],
    project_id: str,
    branch: str,
    source_id: Optional[str],
) -> Tuple[Optional[Any], Dict[str, Any]]:
    """Resolve `store` and call `get_resolved_subgraph` AT MOST ONCE."""
    active_store = store
    if active_store is None:
        try:
            active_store = UnifiedKBBuilder()._resolve_default_store()
        except Exception as exc:
            logger.debug("Default GraphStore unavailable for impact analysis: %s", exc)
            return None, {"nodes": [], "edges": []}

    eff_src = str(source_id).strip() if isinstance(source_id, str) and source_id.strip() else None
    if eff_src in ("__default__", "__shared__"):
        eff_src = None

    try:
        sig = inspect.signature(active_store.get_resolved_subgraph)
        supports_src = "source_id" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        supports_src = False

    try:
        if eff_src is not None and supports_src:
            subgraph = active_store.get_resolved_subgraph(
                project_id, branch, limit=100000, source_id=eff_src
            )
        else:
            subgraph = active_store.get_resolved_subgraph(project_id, branch, limit=100000)
        if not isinstance(subgraph, dict):
            subgraph = {"nodes": [], "edges": []}
    except Exception as exc:
        logger.warning("get_resolved_subgraph failed for %s:%s: %s", project_id, branch, exc)
        subgraph = {"nodes": [], "edges": []}

    return active_store, subgraph


def _extract_impact_target_terms(
    doc_key: str,
    changed_units: List[Dict[str, Any]],
    openapi_diff: Dict[str, Any],
) -> List[str]:
    terms: List[str] = [doc_key]
    seen: Set[str] = {doc_key.lower()}

    def _add(val: Optional[str]) -> None:
        s = str(val or "").strip()
        if s and len(s) >= 2 and s.lower() not in seen:
            seen.add(s.lower())
            terms.append(s)

    for u in changed_units:
        _add(u.get("unit_title"))
        for text_key in ("from_markdown", "to_markdown"):
            txt = str(u.get(text_key) or "")
            for m in _ROUTE_TOKEN_RE.finditer(txt):
                _add(m.group(0))
            for m in _REQ_CODE_SEARCH_RE.finditer(txt):
                _add(m.group(1))

    for chg in openapi_diff.get("breaking_changes", []):
        _add(chg.get("path"))
    for chg in openapi_diff.get("non_breaking_changes", []):
        _add(chg.get("path"))

    return terms[:20]


def _merge_cross_source_impacts(
    project_id: str,
    targets: List[str],
    source_id: Optional[str],
    branch: str,
    relation_depth: int,
) -> Dict[str, Any]:
    affected_sources: Set[str] = set()
    direct_relations: List[Dict[str, Any]] = []
    propagated_relations: List[Dict[str, Any]] = []
    drifted_relations: List[Dict[str, Any]] = []
    shared_doc_bindings: List[Dict[str, Any]] = []
    seen_direct: Set[str] = set()
    seen_prop: Set[str] = set()
    seen_drift: Set[str] = set()
    seen_bind: Set[str] = set()

    for tgt in targets[:8]:
        try:
            res = tenant_manager.analyze_cross_source_impact(
                project_id=project_id,
                target=tgt,
                source_id=source_id,
                branch=branch,
                relation_depth=relation_depth,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("analyze_cross_source_impact failed for %s: %s", tgt, exc)
            continue

        for src in res.get("affected_sources") or []:
            affected_sources.add(str(src))
        for r in res.get("direct_relations") or []:
            key = str(r.get("id") or f"{r.get('src_source_id')}->{r.get('dst_source_id')}:{r.get('contract_key')}")
            if key not in seen_direct:
                seen_direct.add(key)
                direct_relations.append(r)
        for r in res.get("propagated_relations") or []:
            key = str(r.get("id") or f"{r.get('src_source_id')}->{r.get('dst_source_id')}:{r.get('contract_key')}")
            if key not in seen_prop:
                seen_prop.add(key)
                propagated_relations.append(r)
        for r in res.get("drifted_relations") or []:
            key = str(r.get("id") or f"{r.get('src_source_id')}->{r.get('dst_source_id')}:{r.get('contract_key')}")
            if key not in seen_drift:
                seen_drift.add(key)
                drifted_relations.append(r)
        for b in res.get("shared_doc_bindings") or []:
            key = str(b.get("id") or f"{b.get('doc_key')}->{b.get('target_source_id')}")
            if key not in seen_bind:
                seen_bind.add(key)
                shared_doc_bindings.append(b)

    return {
        "status": "ok",
        "project_id": project_id,
        "branch": branch,
        "source_id": source_id,
        "affected_sources": sorted(affected_sources),
        "direct_relations": direct_relations,
        "propagated_relations": propagated_relations,
        "drifted_relations": drifted_relations,
        "shared_doc_bindings": shared_doc_bindings,
    }


def analyze_document_version_impact(
    project_id: str,
    doc_key: str,
    from_version: str,
    to_version: str,
    branch: str = "main",
    source_id: Optional[str] = None,
    store: Optional[Any] = None,
    relation_depth: int = 2,
) -> Dict[str, Any]:
    """Compute end-to-end blast radius across doc units, OpenAPI contracts, requirements, code, and cross-source links."""
    proj, eff_branch, _ = _normalize_project_branch(project_id, branch, source_id)
    d_key = str(doc_key or "").strip()
    f_ver = str(from_version or "").strip()
    t_ver = str(to_version or "").strip()
    if not d_key or not f_ver or not t_ver:
        raise ValidationError("doc_key, from_version, and to_version are required")

    try:
        diff_res = diff_document_versions(
            project_id=proj,
            doc_key=d_key,
            from_version=f_ver,
            to_version=t_ver,
            branch=eff_branch,
            source_id=source_id,
            include_content=True,
            include_line_diff=False,
            unit_offset=0,
            unit_limit=500,
        )
    except KeyError as exc:
        raise NotFoundError(str(exc)) from exc

    eff_source = str(diff_res.get("to_source_id") or diff_res.get("from_source_id") or source_id or "__default__")

    changed_units: List[Dict[str, Any]] = []
    changed_shas: Set[str] = set()
    changed_indices: Set[int] = set()

    for m in diff_res.get("modified") or []:
        f_sha = str(m.get("from_sha256") or "")
        t_sha = str(m.get("to_sha256") or "")
        if f_sha:
            changed_shas.add(f_sha)
        if t_sha:
            changed_shas.add(t_sha)
        if m.get("from_unit_index") is not None:
            changed_indices.add(int(m["from_unit_index"]))
        if m.get("to_unit_index") is not None:
            changed_indices.add(int(m["to_unit_index"]))
        changed_units.append(
            {
                "change_type": "modified",
                "unit_index": m.get("to_unit_index"),
                "from_unit_index": m.get("from_unit_index"),
                "to_unit_index": m.get("to_unit_index"),
                "unit_title": m.get("to_title") or m.get("from_title") or "",
                "from_sha256": f_sha,
                "to_sha256": t_sha,
                "from_markdown": m.get("from_markdown") or "",
                "to_markdown": m.get("to_markdown") or "",
            }
        )

    for rem in diff_res.get("removed") or []:
        r_sha = str(rem.get("unit_sha256") or "")
        if r_sha:
            changed_shas.add(r_sha)
        if rem.get("unit_index") is not None:
            changed_indices.add(int(rem["unit_index"]))
        changed_units.append(
            {
                "change_type": "removed",
                "unit_index": rem.get("unit_index"),
                "unit_title": rem.get("unit_title") or "",
                "unit_sha256": r_sha,
                "from_markdown": rem.get("from_markdown") or rem.get("markdown_text") or "",
                "to_markdown": "",
            }
        )

    for add in diff_res.get("added") or []:
        a_sha = str(add.get("unit_sha256") or "")
        if add.get("unit_index") is not None:
            changed_indices.add(int(add["unit_index"]))
        changed_units.append(
            {
                "change_type": "added",
                "unit_index": add.get("unit_index"),
                "unit_title": add.get("unit_title") or "",
                "unit_sha256": a_sha,
                "from_markdown": "",
                "to_markdown": add.get("to_markdown") or add.get("markdown_text") or "",
            }
        )

    # Fetch full text for OpenAPI structural comparison
    from_doc = get_document_content(
        project_id=proj,
        doc_key=d_key,
        version=f_ver,
        branch=eff_branch,
        source_id=diff_res.get("from_source_id") or source_id,
        unit_offset=0,
        unit_limit=500,
        format="markdown",
    )
    to_doc = get_document_content(
        project_id=proj,
        doc_key=d_key,
        version=t_ver,
        branch=eff_branch,
        source_id=diff_res.get("to_source_id") or source_id,
        unit_offset=0,
        unit_limit=500,
        format="markdown",
    )
    doc_role = str(to_doc.get("doc_role") or from_doc.get("doc_role") or "general").lower()
    from_text = str(from_doc.get("markdown_content") or "")
    to_text = str(to_doc.get("markdown_content") or "")
    combined_sample = (from_text + "\n" + to_text).lower()
    looks_like_openapi = (
        doc_role == "api_contract"
        or str(to_doc.get("filename") or "").lower().endswith((".yaml", ".yml", ".json"))
        or "openapi:" in combined_sample
        or '"openapi"' in combined_sample
        or "swagger:" in combined_sample
        or '"swagger"' in combined_sample
    )
    openapi_diff = (
        detect_openapi_breaking_changes(from_text, to_text)
        if looks_like_openapi
        else {"is_openapi": False, "breaking_changes": [], "non_breaking_changes": []}
    )

    # Impacted BA requirements anchored to changed units / SHAs
    impacted_requirements: List[Dict[str, Any]] = []
    impacted_test_targets: List[Dict[str, Any]] = []
    seen_test_targets: Set[str] = set()

    if _has_project_root_store(proj):
        _ensure_project_root_tables(proj, write=False)
        req_rows = [
            _req_row_to_dict(r)
            for r in db.fetchall(
                "SELECT * FROM requirements WHERE project_id = ? AND branch = ? AND doc_key = ?",
                (proj, eff_branch, d_key),
            )
        ]
        if req_rows:
            link_rows = db.fetchall(
                "SELECT * FROM requirement_links WHERE project_id = ?",
                (proj,),
            )
            links_by_req: Dict[str, List[Dict[str, Any]]] = {}
            for lr in link_rows:
                links_by_req.setdefault(str(lr["requirement_id"]), []).append(_link_row_to_dict(lr))

            for req in req_rows:
                r_sha = str(req.get("unit_sha256") or "").strip()
                r_idx = req.get("unit_index")
                r_ver = str(req.get("doc_version") or "").strip()
                reasons: List[str] = []
                if r_sha and r_sha in changed_shas:
                    reasons.append("unit_sha256_changed")
                if r_idx is not None and int(r_idx) in changed_indices:
                    reasons.append("unit_index_impacted")
                if not reasons and r_ver == f_ver and changed_units:
                    reasons.append("anchored_to_from_version")

                if reasons:
                    r_links = links_by_req.get(str(req["id"]), [])
                    req_entry = {
                        **req,
                        "impact_status": "drifted",
                        "drifted": True,
                        "reanchor_recommended": True,
                        "impact_reasons": reasons,
                        "links": r_links,
                    }
                    impacted_requirements.append(req_entry)
                    for lk in r_links:
                        if lk.get("target_type") in _TEST_LINK_TYPES:
                            t_ref = str(lk.get("target_ref") or "")
                            if t_ref and t_ref not in seen_test_targets:
                                seen_test_targets.add(t_ref)
                                impacted_test_targets.append(
                                    {
                                        "target_ref": t_ref,
                                        "target_type": lk.get("target_type"),
                                        "source": "requirement_link",
                                        "req_code": req["req_code"],
                                    }
                                )

    # Fetch resolved subgraph AT MOST ONCE and pass `graph_data` into `trace_code_and_docs`
    trace_src_arg = _ctx_source_arg(eff_source)
    active_store, subgraph = _fetch_subgraph_once(store, proj, eff_branch, trace_src_arg)
    target_terms = _extract_impact_target_terms(d_key, changed_units, openapi_diff)

    impacted_code_symbols: List[Dict[str, Any]] = []
    seen_symbol_ids: Set[str] = set()
    matched_doc_chunk_ids: Set[str] = set()

    if active_store is not None or subgraph.get("nodes"):
        kb_builder = UnifiedKBBuilder(store=active_store)
        for term in target_terms:
            try:
                trace_res = kb_builder.trace_code_and_docs(
                    project_id=proj,
                    target=term,
                    branch=eff_branch,
                    source_id=trace_src_arg,
                    store=active_store,
                    graph_data=subgraph,
                )
            except Exception as exc:  # pragma: no cover - defensive
                logger.debug("trace_code_and_docs failed for term '%s': %s", term, exc)
                continue

            for dc in getattr(trace_res, "doc_chunks", []) or []:
                cid = str(dc.get("chunk_id") or "")
                if cid:
                    matched_doc_chunk_ids.add(cid)

            for cn in getattr(trace_res, "code_nodes", []) or []:
                cid = str(cn.get("id") or cn.get("label") or "")
                if cid and cid not in seen_symbol_ids:
                    seen_symbol_ids.add(cid)
                    impacted_code_symbols.append(
                        {
                            "id": cid,
                            "label": cn.get("label") or cid,
                            "source_file": cn.get("source_file") or "",
                            "file_type": cn.get("file_type") or "code",
                            "matched_via": term,
                        }
                    )
            for tn in getattr(trace_res, "tests", []) or []:
                tid = str(tn.get("id") or tn.get("label") or "")
                if tid and tid not in seen_test_targets:
                    seen_test_targets.add(tid)
                    impacted_test_targets.append(
                        {
                            "target_ref": tid,
                            "label": tn.get("label") or tid,
                            "source_file": tn.get("source_file") or "",
                            "target_type": "graph_test",
                            "source": "kb_trace",
                        }
                    )

        # Traverse doc -> code -> test edges in the already-fetched `subgraph`
        if matched_doc_chunk_ids:
            node_by_id = {
                str(n.get("id") or ""): n
                for n in (subgraph.get("nodes") or [])
                if isinstance(n, dict) and n.get("id")
            }
            doc_code_rels = frozenset(
                {
                    "documented_in",
                    "specified_by",
                    "documents_symbol",
                    "conceptually_related_to",
                    "specifies_endpoint",
                }
            )
            for edge in subgraph.get("edges") or []:
                if not isinstance(edge, dict):
                    continue
                src = str(edge.get("source") or "")
                tgt = str(edge.get("target") or "")
                rel = str(edge.get("relation") or "").lower()
                if rel not in doc_code_rels:
                    continue
                linked_id = src if tgt in matched_doc_chunk_ids else (tgt if src in matched_doc_chunk_ids else "")
                if not linked_id or linked_id in seen_symbol_ids:
                    continue
                cn = node_by_id.get(linked_id)
                if not cn or cn.get("file_type") == "document":
                    continue
                seen_symbol_ids.add(linked_id)
                impacted_code_symbols.append(
                    {
                        "id": linked_id,
                        "label": cn.get("label") or linked_id,
                        "source_file": cn.get("source_file") or "",
                        "file_type": cn.get("file_type") or "code",
                        "matched_via": f"doc_edge:{rel}",
                    }
                )
            for edge in subgraph.get("edges") or []:
                if not isinstance(edge, dict):
                    continue
                src = str(edge.get("source") or "")
                tgt = str(edge.get("target") or "")
                rel = str(edge.get("relation") or "").lower()
                if (rel == "verifies_symbol" and tgt in seen_symbol_ids) or (
                    rel == "verifies_requirement" and tgt in matched_doc_chunk_ids
                ):
                    tn = node_by_id.get(src)
                    tid = str((tn or {}).get("id") or src)
                    if tid and tid not in seen_test_targets:
                        seen_test_targets.add(tid)
                        impacted_test_targets.append(
                            {
                                "target_ref": tid,
                                "label": (tn or {}).get("label") or tid,
                                "source_file": (tn or {}).get("source_file") or "",
                                "target_type": "graph_test",
                                "source": "kb_trace",
                            }
                        )

    # Cross-source impact via tenant_manager
    cs_targets = [d_key] + [s["label"] for s in impacted_code_symbols[:4]] + [
        str(c.get("path")) for c in openapi_diff.get("breaking_changes", [])[:3] if c.get("path")
    ]
    cross_source_impact = _merge_cross_source_impacts(
        project_id=proj,
        targets=cs_targets,
        source_id=trace_src_arg,
        branch=eff_branch,
        relation_depth=relation_depth,
    )

    breaking_cnt = len(openapi_diff.get("breaking_changes") or [])
    drifted_rel_cnt = len(cross_source_impact.get("drifted_relations") or [])
    if breaking_cnt > 0 and (impacted_requirements or drifted_rel_cnt > 0 or breaking_cnt >= 2):
        risk_level = "critical"
    elif breaking_cnt > 0 or drifted_rel_cnt > 0 or len(impacted_requirements) >= 3:
        risk_level = "high"
    elif changed_units and (
        impacted_requirements or impacted_code_symbols or cross_source_impact.get("affected_sources")
    ):
        risk_level = "medium"
    else:
        risk_level = "low"

    return {
        "project_id": proj,
        "branch": eff_branch,
        "source_id": eff_source,
        "doc_key": d_key,
        "from_version": f_ver,
        "to_version": t_ver,
        "doc_role": doc_role,
        "summary": diff_res.get("summary") or {},
        "changed_units": changed_units,
        "impacted_requirements": impacted_requirements,
        "impacted_code_symbols": impacted_code_symbols,
        "cross_source_impact": cross_source_impact,
        "openapi_diff": openapi_diff,
        "impacted_test_targets": impacted_test_targets,
        "risk_level": risk_level,
    }


__all__ = [
    "ConflictError",
    "GovernancePermissionError",
    "NotFoundError",
    "ValidationError",
    "VALID_PRIORITIES",
    "VALID_REQ_TYPES",
    "VALID_REQ_STATUSES",
    "VALID_LINK_TARGET_TYPES",
    "VALID_LINK_STATUSES",
    "VALID_RTM_FILTERS",
    "create_requirement",
    "get_requirement",
    "update_requirement",
    "delete_requirement",
    "reanchor_requirement",
    "link_requirement",
    "list_requirements",
    "extract_requirements_from_doc",
    "build_rtm",
    "export_rtm_xlsx",
    "detect_openapi_breaking_changes",
    "analyze_document_version_impact",
]
