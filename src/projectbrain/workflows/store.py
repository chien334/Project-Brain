# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Dual-dialect SQLite & PostgreSQL persistence for Dynamic Workflows.

Implements CRUD and state transitions over Migration 019 Master DB tables:
- ``workflow_definitions`` & immutable ``workflow_versions``
- ``workflow_runs`` & ``workflow_step_runs``
- ``workflow_approvals`` (with optional two-person check & mandatory reject note)
- ``workflow_audit_logs`` (read-only project-scoped listing)

Follows strict dual-dialect conventions: ANSI SQL, ``?`` placeholders,
``gateway.db_tx.atomic_txn()``, explicit ``project_id`` isolation (``INV-WF-06``),
and DLP masking of persisted payloads/errors (``INV-WF-11``).
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import secrets
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from ..gateway.db_tx import atomic_txn, execute_rowcount, fetchall, fetchone
from ..gateway.dlp import mask_object, mask_text
from .expression import UnsafeExpressionError, validate_condition, validate_template
from .lease import append_audit_log
from .schema import (
    WorkflowSchemaError,
    get_default_workflow_templates,
    validate_dag_definition,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

VALID_WORKFLOW_STATUSES: frozenset[str] = frozenset({"draft", "active", "archived"})
VALID_RUN_STATUSES: frozenset[str] = frozenset(
    {"queued", "running", "waiting_approval", "done", "failed", "cancelled", "killed"}
)
VALID_STEP_STATUSES: frozenset[str] = frozenset(
    {
        "pending",
        "waiting_approval",
        "leased",
        "running",
        "done",
        "failed",
        "skipped",
        "cancelled",
        "killed",
    }
)
VALID_TRIGGER_TYPES: frozenset[str] = frozenset({"manual", "mcp", "schedule", "api"})
VALID_APPROVAL_DECISIONS: frozenset[str] = frozenset({"approved", "rejected"})
VALID_APPROVAL_STATUSES: frozenset[str] = frozenset(
    {"pending", "approved", "rejected", "expired"}
)

MAX_LOGS_TAIL: int = 200
MAX_ARTIFACTS_LIST: int = 100
DEFAULT_APPROVAL_EXPIRES_SEC: int = 86400

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")
_UNSET: Any = object()

_DEF_COLS = (
    "workflow_id, project_id, slug, name, description, is_template, "
    "cloned_from_workflow_id, latest_version, active_version, status, "
    "created_by, updated_by, created_at, updated_at"
)
_VER_COLS = (
    "version_id, workflow_id, project_id, version_num, dag_json, "
    "input_schema_json, dag_sha256, change_note, published_by, published_at"
)
_RUN_COLS = (
    "run_id, workflow_id, version_id, version_num, project_id, status, "
    "trigger_type, trigger_input_json, output_summary_json, triggered_by, "
    "triggered_role, error_code, error_detail, kill_requested_at, "
    "kill_requested_by, started_at, finished_at, created_at, updated_at"
)
_STEP_COLS = (
    "step_run_id, run_id, project_id, node_id, node_type, assigned_client_id, "
    "attempt, status, resolved_input_json, output_json, logs_tail_json, "
    "artifacts_json, error_code, error_detail, started_at, finished_at, updated_at"
)
_APPROVAL_COLS = (
    "approval_id, run_id, step_run_id, project_id, capability_id, risk_level, "
    "requested_by, request_summary_json, status, decided_by, decision_note, "
    "decided_at, expires_at, created_at"
)
_AUDIT_COLS = (
    "audit_id, project_id, event_type, outcome, actor_username, actor_role, "
    "client_id, workflow_id, run_id, step_run_id, lease_jti, payload_sha256, "
    "details_json, ip_address, created_at"
)


# ---------------------------------------------------------------------------
# Exception
# ---------------------------------------------------------------------------


class WorkflowStoreError(ValueError):
    """Structured persistence/ownership/state error for workflow storage."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "workflow_store_error",
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = int(status_code)


# ---------------------------------------------------------------------------
# Internal Helpers
# ---------------------------------------------------------------------------


def _require_non_empty(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WorkflowStoreError(
            f"{field_name} must be a non-empty string.",
            code=f"invalid_{field_name}",
            status_code=400,
        )
    return value.strip()


def _slugify(raw: str) -> str:
    cleaned = _SLUG_CLEAN_RE.sub("-", raw.strip().lower()).strip("-")
    if not cleaned:
        cleaned = f"workflow-{secrets.token_hex(4)}"
    return cleaned[:96]


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    except (TypeError, ValueError) as exc:
        raise WorkflowStoreError(
            f"Value is not JSON-serializable: {exc}",
            code="invalid_json",
            status_code=400,
        ) from exc


def _parse_json_obj(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return copy.deepcopy(raw)
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _parse_json_list(raw: Any) -> List[Any]:
    if isinstance(raw, list):
        return copy.deepcopy(raw)
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def _mask_obj(value: Any) -> Any:
    if value is None:
        return None
    masked, _ = mask_object(value)
    return masked


def _mask_str(value: Optional[str], *, max_len: int = 4000) -> Optional[str]:
    if value is None:
        return None
    masked, _ = mask_text(str(value))
    if len(masked) > max_len:
        return masked[: max(0, max_len - 15)] + "...[TRUNCATED]"
    return masked


def _validate_dag_and_expressions(dag: Any) -> Dict[str, Any]:
    if not isinstance(dag, dict):
        raise WorkflowStoreError(
            "DAG definition must be a JSON object.",
            code="invalid_dag",
            status_code=400,
        )
    try:
        validate_dag_definition(dag)
    except WorkflowSchemaError as exc:
        raise WorkflowStoreError(str(exc), code=exc.code, status_code=400) from exc

    # Fail-fast validation of INV-WF-10 templates & condition expressions at publish time.
    for node in dag.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        node_id = node.get("node_id") or node.get("id") or "unknown"
        node_type = node.get("node_type") or node.get("type")
        node_input = node.get("input")
        node_config = node.get("config")
        try:
            if node_input is not None:
                validate_template(node_input)
            if node_config is not None:
                validate_template(node_config)
            if node_type == "condition":
                cfg = node_config if isinstance(node_config, dict) else {}
                inp = node_input if isinstance(node_input, dict) else {}
                expr = (
                    cfg.get("expr")
                    if cfg.get("expr") is not None
                    else cfg.get("expression")
                    if cfg.get("expression") is not None
                    else cfg.get("condition")
                    if cfg.get("condition") is not None
                    else inp.get("expr")
                    if inp.get("expr") is not None
                    else inp.get("expression")
                    if inp.get("expression") is not None
                    else inp.get("condition")
                )
                if isinstance(expr, str) and expr.strip():
                    validate_condition(expr.strip())
        except UnsafeExpressionError as exc:
            raise WorkflowStoreError(
                f"Unsafe expression in node '{node_id}': {exc}",
                code=exc.code,
                status_code=400,
            ) from exc

    return copy.deepcopy(dag)


def _format_version_row(row: Mapping[str, Any]) -> Dict[str, Any]:
    dag_obj = _parse_json_obj(row.get("dag_json"))
    schema_obj = _parse_json_obj(row.get("input_schema_json"))
    ver_num = int(row.get("version_num") or 1)
    return {
        "version_id": row["version_id"],
        "workflow_id": row["workflow_id"],
        "project_id": row["project_id"],
        "version_num": ver_num,
        "version": ver_num,
        "dag": dag_obj,
        "input_schema": schema_obj,
        "variables_schema": copy.deepcopy(schema_obj),
        "dag_sha256": row.get("dag_sha256") or "",
        "change_note": row.get("change_note") or "",
        "published_by": row.get("published_by") or "",
        "published_at": row.get("published_at"),
    }


def _format_workflow_row(
    row: Mapping[str, Any],
    *,
    version_row: Optional[Mapping[str, Any]] = None,
    template_category: Optional[str] = None,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "workflow_id": row["workflow_id"],
        "project_id": row["project_id"],
        "slug": row["slug"],
        "name": row["name"],
        "description": row.get("description") or "",
        "is_template": bool(row.get("is_template", 0)),
        "cloned_from_workflow_id": row.get("cloned_from_workflow_id"),
        "latest_version": int(row.get("latest_version") or 1),
        "active_version": (
            int(row["active_version"]) if row.get("active_version") is not None else None
        ),
        "status": row.get("status") or "draft",
        "created_by": row.get("created_by") or "",
        "updated_by": row.get("updated_by") or "",
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "template_category": template_category or "",
    }
    if version_row is not None:
        ver = _format_version_row(version_row)
        out["version"] = ver
        out["version_id"] = ver["version_id"]
        out["dag"] = ver["dag"]
        out["input_schema"] = ver["input_schema"]
        out["variables_schema"] = ver["variables_schema"]
        out["dag_sha256"] = ver["dag_sha256"]
        if not out["template_category"]:
            meta = ver["dag"].get("metadata") if isinstance(ver["dag"], dict) else None
            if isinstance(meta, dict) and isinstance(meta.get("template_category"), str):
                out["template_category"] = meta["template_category"]
    return out


def _format_run_row(
    row: Mapping[str, Any],
    *,
    steps: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "run_id": row["run_id"],
        "workflow_id": row["workflow_id"],
        "version_id": row["version_id"],
        "version_num": int(row.get("version_num") or 1),
        "project_id": row["project_id"],
        "status": row.get("status") or "queued",
        "trigger_type": row.get("trigger_type") or "manual",
        "trigger_input": _parse_json_obj(row.get("trigger_input_json")),
        "output_summary": (
            _parse_json_obj(row.get("output_summary_json"))
            if row.get("output_summary_json") is not None
            else None
        ),
        "triggered_by": row.get("triggered_by") or "",
        "triggered_role": row.get("triggered_role") or "",
        "error_code": row.get("error_code"),
        "error_detail": row.get("error_detail"),
        "kill_requested_at": row.get("kill_requested_at"),
        "kill_requested_by": row.get("kill_requested_by"),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }
    if steps is not None:
        out["steps"] = steps
    return out


def _format_step_row(row: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "step_run_id": row["step_run_id"],
        "run_id": row["run_id"],
        "project_id": row["project_id"],
        "node_id": row["node_id"],
        "node_type": row["node_type"],
        "assigned_client_id": row.get("assigned_client_id"),
        "attempt": int(row.get("attempt") or 1),
        "status": row.get("status") or "pending",
        "resolved_input": (
            _parse_json_obj(row.get("resolved_input_json"))
            if row.get("resolved_input_json") is not None
            else None
        ),
        "output": (
            _parse_json_obj(row.get("output_json"))
            if row.get("output_json") is not None
            else None
        ),
        "logs_tail": _parse_json_list(row.get("logs_tail_json")),
        "artifacts": _parse_json_list(row.get("artifacts_json")),
        "error_code": row.get("error_code"),
        "error_detail": row.get("error_detail"),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "updated_at": row.get("updated_at"),
    }


def _format_approval_row(row: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "approval_id": row["approval_id"],
        "run_id": row["run_id"],
        "step_run_id": row["step_run_id"],
        "project_id": row["project_id"],
        "capability_id": row["capability_id"],
        "risk_level": row.get("risk_level") or "high",
        "requested_by": row.get("requested_by") or "",
        "request_summary": _parse_json_obj(row.get("request_summary_json")),
        "status": row.get("status") or "pending",
        "decided_by": row.get("decided_by"),
        "decision_note": row.get("decision_note"),
        "decided_at": row.get("decided_at"),
        "expires_at": row.get("expires_at"),
        "created_at": row.get("created_at"),
    }


def _format_audit_row(row: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "audit_id": row["audit_id"],
        "project_id": row.get("project_id"),
        "event_type": row["event_type"],
        "outcome": row["outcome"],
        "actor_username": row.get("actor_username"),
        "actor_role": row.get("actor_role"),
        "client_id": row.get("client_id"),
        "workflow_id": row.get("workflow_id"),
        "run_id": row.get("run_id"),
        "step_run_id": row.get("step_run_id"),
        "lease_jti": row.get("lease_jti"),
        "payload_sha256": row.get("payload_sha256"),
        "details": _parse_json_obj(row.get("details_json")),
        "ip_address": row.get("ip_address"),
        "created_at": row.get("created_at"),
    }


def _resolve_unique_slug_in_txn(project_id: str, desired_slug: str, *, explicit: bool) -> str:
    existing = fetchone(
        "SELECT workflow_id FROM workflow_definitions WHERE project_id = ? AND slug = ?",
        (project_id, desired_slug),
    )
    if not existing:
        return desired_slug
    if explicit:
        raise WorkflowStoreError(
            f"Workflow slug '{desired_slug}' already exists in project '{project_id}'.",
            code="slug_already_exists",
            status_code=409,
        )
    for _ in range(8):
        candidate = f"{desired_slug[:84]}-{secrets.token_hex(4)}"
        taken = fetchone(
            "SELECT workflow_id FROM workflow_definitions WHERE project_id = ? AND slug = ?",
            (project_id, candidate),
        )
        if not taken:
            return candidate
    return f"wf-{secrets.token_hex(8)}"


def _require_workflow_row(workflow_id: str, project_id: str) -> Dict[str, Any]:
    clean_wf_id = _require_non_empty(workflow_id, "workflow_id")
    clean_proj = _require_non_empty(project_id, "project_id")
    row = fetchone(
        f"SELECT {_DEF_COLS} FROM workflow_definitions WHERE workflow_id = ?",
        (clean_wf_id,),
    )
    if not row:
        raise WorkflowStoreError(
            f"Workflow '{clean_wf_id}' not found.",
            code="workflow_not_found",
            status_code=404,
        )
    if str(row.get("project_id") or "") != clean_proj:
        raise WorkflowStoreError(
            "Access denied: workflow belongs to a different project.",
            code="workflow_forbidden",
            status_code=403,
        )
    return dict(row)


# ---------------------------------------------------------------------------
# Definitions & Immutable Versions CRUD
# ---------------------------------------------------------------------------


def create_workflow(
    project_id: str,
    *,
    name: str,
    description: str = "",
    dag: Dict[str, Any],
    template_category: str = "",
    is_template: bool = False,
    variables_schema: Optional[Dict[str, Any]] = None,
    slug: Optional[str] = None,
    status: str = "active",
    cloned_from_workflow_id: Optional[str] = None,
    change_note: str = "Initial version",
    actor_username: str,
    actor_role: str = "admin",
) -> Dict[str, Any]:
    """Create a workflow definition and its immutable version 1."""
    clean_proj = _require_non_empty(project_id, "project_id")
    clean_name = _require_non_empty(name, "name")[:200]
    clean_actor = _require_non_empty(actor_username, "actor_username")
    clean_role = str(actor_role or "admin").strip().lower() or "admin"
    clean_desc = str(description or "").strip()[:4000]
    clean_category = str(template_category or "").strip()[:64]
    clean_note = str(change_note or "Initial version").strip()[:500]

    clean_status = str(status or "active").strip().lower()
    if clean_status not in VALID_WORKFLOW_STATUSES:
        raise WorkflowStoreError(
            f"Invalid workflow status '{clean_status}'.",
            code="invalid_workflow_status",
            status_code=400,
        )

    if variables_schema is not None and not isinstance(variables_schema, dict):
        raise WorkflowStoreError(
            "variables_schema must be a JSON object.",
            code="invalid_schema",
            status_code=400,
        )
    clean_schema = copy.deepcopy(variables_schema) if variables_schema is not None else {}
    safe_dag = _validate_dag_and_expressions(dag)

    dag_json = _canonical_json(safe_dag)
    dag_sha256 = hashlib.sha256(dag_json.encode("utf-8")).hexdigest()
    schema_json = _canonical_json(clean_schema)

    explicit_slug = isinstance(slug, str) and bool(slug.strip())
    desired_slug = _slugify(slug if explicit_slug else clean_name)

    workflow_id = f"wf_{secrets.token_hex(12)}"
    version_id = f"wfv_{secrets.token_hex(12)}"
    now = int(time.time())

    with atomic_txn():
        final_slug = _resolve_unique_slug_in_txn(
            clean_proj, desired_slug, explicit=explicit_slug
        )
        execute_rowcount(
            "INSERT INTO workflow_definitions ("
            "workflow_id, project_id, slug, name, description, is_template, "
            "cloned_from_workflow_id, latest_version, active_version, status, "
            "created_by, updated_by, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                workflow_id,
                clean_proj,
                final_slug,
                clean_name,
                clean_desc,
                1 if is_template else 0,
                cloned_from_workflow_id,
                1,
                1,
                clean_status,
                clean_actor,
                clean_actor,
                now,
                now,
            ),
        )
        execute_rowcount(
            "INSERT INTO workflow_versions ("
            "version_id, workflow_id, project_id, version_num, dag_json, "
            "input_schema_json, dag_sha256, change_note, published_by, published_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                version_id,
                workflow_id,
                clean_proj,
                1,
                dag_json,
                schema_json,
                dag_sha256,
                clean_note,
                clean_actor,
                now,
            ),
        )
        def_row = fetchone(
            f"SELECT {_DEF_COLS} FROM workflow_definitions WHERE workflow_id = ?",
            (workflow_id,),
        )
        ver_row = fetchone(
            f"SELECT {_VER_COLS} FROM workflow_versions WHERE version_id = ?",
            (version_id,),
        )

    append_audit_log(
        event_type="workflow.created",
        outcome="ok",
        project_id=clean_proj,
        actor_username=clean_actor,
        actor_role=clean_role,
        workflow_id=workflow_id,
        payload_for_hash=dag_json,
        details={
            "slug": final_slug,
            "name": clean_name,
            "is_template": bool(is_template),
            "template_category": clean_category,
            "version_num": 1,
            "dag_sha256": dag_sha256,
            "cloned_from_workflow_id": cloned_from_workflow_id,
        },
    )
    return _format_workflow_row(
        def_row or {}, version_row=ver_row, template_category=clean_category
    )


def update_workflow_version(
    workflow_id: str,
    project_id: str,
    *,
    dag: Dict[str, Any],
    name: Optional[str] = None,
    description: Optional[str] = None,
    variables_schema: Optional[Dict[str, Any]] = None,
    change_note: str = "",
    status: Optional[str] = None,
    actor_username: str,
    actor_role: str = "admin",
) -> Dict[str, Any]:
    """Validate and publish a new immutable workflow version (`active_version + 1`)."""
    clean_actor = _require_non_empty(actor_username, "actor_username")
    clean_role = str(actor_role or "admin").strip().lower() or "admin"
    clean_note = str(change_note or "").strip()[:500]
    safe_dag = _validate_dag_and_expressions(dag)

    if variables_schema is not None and not isinstance(variables_schema, dict):
        raise WorkflowStoreError(
            "variables_schema must be a JSON object.",
            code="invalid_schema",
            status_code=400,
        )
    if status is not None:
        clean_status = str(status).strip().lower()
        if clean_status not in VALID_WORKFLOW_STATUSES:
            raise WorkflowStoreError(
                f"Invalid workflow status '{clean_status}'.",
                code="invalid_workflow_status",
                status_code=400,
            )
    else:
        clean_status = None

    dag_json = _canonical_json(safe_dag)
    dag_sha256 = hashlib.sha256(dag_json.encode("utf-8")).hexdigest()
    now = int(time.time())

    with atomic_txn():
        existing = _require_workflow_row(workflow_id, project_id)
        if existing.get("status") == "archived":
            raise WorkflowStoreError(
                f"Workflow '{workflow_id}' is archived and cannot publish new versions.",
                code="workflow_archived",
                status_code=409,
            )

        next_ver = max(
            int(existing.get("latest_version") or 0),
            int(existing.get("active_version") or 0),
        ) + 1
        version_id = f"wfv_{secrets.token_hex(12)}"

        if variables_schema is None:
            prev_ver = fetchone(
                "SELECT input_schema_json FROM workflow_versions "
                "WHERE workflow_id = ? ORDER BY version_num DESC LIMIT 1",
                (existing["workflow_id"],),
            )
            schema_json = (
                str(prev_ver.get("input_schema_json") or "{}") if prev_ver else "{}"
            )
        else:
            schema_json = _canonical_json(copy.deepcopy(variables_schema))

        execute_rowcount(
            "INSERT INTO workflow_versions ("
            "version_id, workflow_id, project_id, version_num, dag_json, "
            "input_schema_json, dag_sha256, change_note, published_by, published_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                version_id,
                existing["workflow_id"],
                existing["project_id"],
                next_ver,
                dag_json,
                schema_json,
                dag_sha256,
                clean_note,
                clean_actor,
                now,
            ),
        )

        set_parts = [
            "latest_version = ?",
            "active_version = ?",
            "updated_by = ?",
            "updated_at = ?",
        ]
        params: List[Any] = [next_ver, next_ver, clean_actor, now]
        if name is not None:
            set_parts.append("name = ?")
            params.append(_require_non_empty(name, "name")[:200])
        if description is not None:
            set_parts.append("description = ?")
            params.append(str(description).strip()[:4000])
        if clean_status is not None:
            set_parts.append("status = ?")
            params.append(clean_status)
        params.append(existing["workflow_id"])

        execute_rowcount(
            f"UPDATE workflow_definitions SET {', '.join(set_parts)} WHERE workflow_id = ?",
            tuple(params),
        )
        def_row = fetchone(
            f"SELECT {_DEF_COLS} FROM workflow_definitions WHERE workflow_id = ?",
            (existing["workflow_id"],),
        )
        ver_row = fetchone(
            f"SELECT {_VER_COLS} FROM workflow_versions WHERE version_id = ?",
            (version_id,),
        )

    append_audit_log(
        event_type="workflow.version_published",
        outcome="ok",
        project_id=existing["project_id"],
        actor_username=clean_actor,
        actor_role=clean_role,
        workflow_id=existing["workflow_id"],
        payload_for_hash=dag_json,
        details={
            "version_num": next_ver,
            "version_id": version_id,
            "dag_sha256": dag_sha256,
            "change_note": clean_note,
        },
    )
    return _format_workflow_row(def_row or {}, version_row=ver_row)


def list_workflows(
    project_id: str,
    *,
    include_templates: bool = True,
    include_archived: bool = False,
) -> List[Dict[str, Any]]:
    """List workflows strictly scoped to ``project_id``."""
    clean_proj = _require_non_empty(project_id, "project_id")
    clauses = ["project_id = ?"]
    params: List[Any] = [clean_proj]
    if not include_templates:
        clauses.append("is_template = 0")
    if not include_archived:
        clauses.append("status != 'archived'")

    rows = fetchall(
        f"SELECT {_DEF_COLS} FROM workflow_definitions "
        f"WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC, workflow_id DESC",
        tuple(params),
    )
    if not rows:
        return []

    results: List[Dict[str, Any]] = []
    for row in rows:
        ver_num = row.get("active_version") or row.get("latest_version") or 1
        ver_row = fetchone(
            f"SELECT {_VER_COLS} FROM workflow_versions "
            "WHERE workflow_id = ? AND version_num = ?",
            (row["workflow_id"], int(ver_num)),
        )
        results.append(_format_workflow_row(row, version_row=ver_row))
    return results


def get_workflow(workflow_id: str, project_id: str) -> Dict[str, Any]:
    """Fetch a workflow definition + active immutable version (strict 403/404)."""
    row = _require_workflow_row(workflow_id, project_id)
    ver_num = row.get("active_version") or row.get("latest_version") or 1
    ver_row = fetchone(
        f"SELECT {_VER_COLS} FROM workflow_versions "
        "WHERE workflow_id = ? AND version_num = ?",
        (row["workflow_id"], int(ver_num)),
    )
    return _format_workflow_row(row, version_row=ver_row)


def list_workflow_versions(workflow_id: str, project_id: str) -> List[Dict[str, Any]]:
    """List all immutable versions of a workflow (newest first)."""
    row = _require_workflow_row(workflow_id, project_id)
    ver_rows = fetchall(
        f"SELECT {_VER_COLS} FROM workflow_versions "
        "WHERE workflow_id = ? ORDER BY version_num DESC",
        (row["workflow_id"],),
    )
    return [_format_version_row(vr) for vr in ver_rows]


def get_workflow_version(
    workflow_id: str,
    version: int,
    project_id: str,
) -> Dict[str, Any]:
    """Fetch a specific immutable workflow version (strict 403/404)."""
    row = _require_workflow_row(workflow_id, project_id)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise WorkflowStoreError(
            "version must be a positive integer.",
            code="invalid_version",
            status_code=400,
        )
    ver_row = fetchone(
        f"SELECT {_VER_COLS} FROM workflow_versions "
        "WHERE workflow_id = ? AND version_num = ?",
        (row["workflow_id"], version),
    )
    if not ver_row:
        raise WorkflowStoreError(
            f"Version {version} not found for workflow '{row['workflow_id']}'.",
            code="version_not_found",
            status_code=404,
        )
    return _format_version_row(ver_row)


def clone_workflow_template(
    template_id: str,
    target_project_id: str,
    *,
    name: Optional[str] = None,
    description: Optional[str] = None,
    actor_username: str,
    actor_role: str = "admin",
) -> Dict[str, Any]:
    """Clone either a built-in default template or a project-scoped DB template."""
    clean_tpl_id = _require_non_empty(template_id, "template_id")
    clean_proj = _require_non_empty(target_project_id, "project_id")
    clean_actor = _require_non_empty(actor_username, "actor_username")
    clean_role = str(actor_role or "admin").strip().lower() or "admin"

    # 1. Built-in default template from schema.py
    for tpl in get_default_workflow_templates():
        if tpl.get("template_id") == clean_tpl_id or tpl.get("slug") == clean_tpl_id:
            wf_name = (name.strip() if isinstance(name, str) and name.strip() else tpl["name"])
            wf_desc = (
                description.strip()
                if isinstance(description, str)
                else str(tpl.get("description") or "")
            )
            created = create_workflow(
                clean_proj,
                name=wf_name,
                description=wf_desc,
                dag=tpl["dag"],
                template_category=str(tpl.get("category") or ""),
                is_template=False,
                variables_schema=tpl.get("input_schema"),
                cloned_from_workflow_id=str(tpl["template_id"]),
                change_note=f"Cloned from built-in template {tpl['template_id']}",
                actor_username=clean_actor,
                actor_role=clean_role,
            )
            append_audit_log(
                event_type="workflow.template_cloned",
                outcome="ok",
                project_id=clean_proj,
                actor_username=clean_actor,
                actor_role=clean_role,
                workflow_id=created["workflow_id"],
                details={"template_id": tpl["template_id"], "source": "builtin"},
            )
            return created

    # 2. DB workflow template (enforces strict project isolation INV-WF-06)
    row = fetchone(
        f"SELECT {_DEF_COLS} FROM workflow_definitions WHERE workflow_id = ?",
        (clean_tpl_id,),
    )
    if not row:
        raise WorkflowStoreError(
            f"Template '{clean_tpl_id}' not found.",
            code="template_not_found",
            status_code=404,
        )
    if str(row.get("project_id") or "") != clean_proj:
        raise WorkflowStoreError(
            "Access denied: template belongs to a different project.",
            code="workflow_forbidden",
            status_code=403,
        )

    ver_num = int(row.get("active_version") or row.get("latest_version") or 1)
    ver_row = fetchone(
        f"SELECT {_VER_COLS} FROM workflow_versions "
        "WHERE workflow_id = ? AND version_num = ?",
        (row["workflow_id"], ver_num),
    )
    if not ver_row:
        raise WorkflowStoreError(
            f"Template '{clean_tpl_id}' has no published version.",
            code="version_not_found",
            status_code=404,
        )

    ver = _format_version_row(ver_row)
    wf_name = (
        name.strip()
        if isinstance(name, str) and name.strip()
        else f"{row['name']} (Copy)"
    )
    wf_desc = (
        description.strip()
        if isinstance(description, str)
        else str(row.get("description") or "")
    )
    created = create_workflow(
        clean_proj,
        name=wf_name,
        description=wf_desc,
        dag=ver["dag"],
        is_template=False,
        variables_schema=ver["input_schema"],
        cloned_from_workflow_id=row["workflow_id"],
        change_note=f"Cloned from workflow {row['workflow_id']} v{ver_num}",
        actor_username=clean_actor,
        actor_role=clean_role,
    )
    append_audit_log(
        event_type="workflow.template_cloned",
        outcome="ok",
        project_id=clean_proj,
        actor_username=clean_actor,
        actor_role=clean_role,
        workflow_id=created["workflow_id"],
        details={"template_id": row["workflow_id"], "source": "db"},
    )
    return created


def delete_workflow(
    workflow_id: str,
    project_id: str,
    *,
    actor_username: str,
    actor_role: str = "admin",
    hard_delete: bool = False,
) -> Dict[str, Any]:
    """Archive (default) or hard-delete a workflow inside ``project_id``."""
    clean_actor = _require_non_empty(actor_username, "actor_username")
    clean_role = str(actor_role or "admin").strip().lower() or "admin"
    now = int(time.time())

    with atomic_txn():
        existing = _require_workflow_row(workflow_id, project_id)
        if hard_delete:
            execute_rowcount(
                "DELETE FROM workflow_versions WHERE workflow_id = ?",
                (existing["workflow_id"],),
            )
            execute_rowcount(
                "DELETE FROM workflow_definitions WHERE workflow_id = ?",
                (existing["workflow_id"],),
            )
            final_status = "deleted"
        else:
            execute_rowcount(
                "UPDATE workflow_definitions "
                "SET status = 'archived', updated_by = ?, updated_at = ? "
                "WHERE workflow_id = ?",
                (clean_actor, now, existing["workflow_id"]),
            )
            final_status = "archived"

    append_audit_log(
        event_type="workflow.deleted" if hard_delete else "workflow.archived",
        outcome="ok",
        project_id=existing["project_id"],
        actor_username=clean_actor,
        actor_role=clean_role,
        workflow_id=existing["workflow_id"],
        details={"hard_delete": bool(hard_delete)},
    )
    return {
        "workflow_id": existing["workflow_id"],
        "project_id": existing["project_id"],
        "status": final_status,
        "deleted": True,
    }


# ---------------------------------------------------------------------------
# Run, Step-Run & Approval Persistence
# ---------------------------------------------------------------------------


def create_run(
    *,
    run_id: Optional[str] = None,
    workflow_id: str,
    version_id: str,
    version_num: int,
    project_id: str,
    trigger_type: str = "manual",
    trigger_input: Optional[Dict[str, Any]] = None,
    triggered_by: str,
    triggered_role: str = "reader",
    status: str = "queued",
) -> Dict[str, Any]:
    """Insert a new DLP-masked row in ``workflow_runs``."""
    clean_run_id = run_id.strip() if isinstance(run_id, str) and run_id.strip() else f"run_{secrets.token_hex(12)}"
    clean_proj = _require_non_empty(project_id, "project_id")
    clean_wf_id = _require_non_empty(workflow_id, "workflow_id")
    clean_ver_id = _require_non_empty(version_id, "version_id")
    clean_actor = _require_non_empty(triggered_by, "triggered_by")
    clean_role = str(triggered_role or "reader").strip().lower() or "reader"

    clean_trigger = str(trigger_type or "manual").strip().lower()
    if clean_trigger not in VALID_TRIGGER_TYPES:
        raise WorkflowStoreError(
            f"Invalid trigger_type '{clean_trigger}'.",
            code="invalid_trigger_type",
            status_code=400,
        )
    clean_status = str(status or "queued").strip().lower()
    if clean_status not in VALID_RUN_STATUSES:
        raise WorkflowStoreError(
            f"Invalid run status '{clean_status}'.",
            code="invalid_run_status",
            status_code=400,
        )

    masked_input = _mask_obj(trigger_input if trigger_input is not None else {})
    if not isinstance(masked_input, dict):
        masked_input = {"value": masked_input}
    input_json = _canonical_json(masked_input)
    now = int(time.time())

    with atomic_txn():
        execute_rowcount(
            "INSERT INTO workflow_runs ("
            "run_id, workflow_id, version_id, version_num, project_id, status, "
            "trigger_type, trigger_input_json, output_summary_json, triggered_by, "
            "triggered_role, error_code, error_detail, kill_requested_at, "
            "kill_requested_by, started_at, finished_at, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                clean_run_id,
                clean_wf_id,
                clean_ver_id,
                int(version_num),
                clean_proj,
                clean_status,
                clean_trigger,
                input_json,
                None,
                clean_actor,
                clean_role,
                None,
                None,
                None,
                None,
                None,
                None,
                now,
                now,
            ),
        )
        row = fetchone(
            f"SELECT {_RUN_COLS} FROM workflow_runs WHERE run_id = ?",
            (clean_run_id,),
        )
    return _format_run_row(row or {})


def get_run(
    run_id: str,
    project_id: Optional[str] = None,
    *,
    include_steps: bool = False,
) -> Dict[str, Any]:
    """Fetch a workflow run with optional project isolation and step details."""
    clean_run_id = _require_non_empty(run_id, "run_id")
    row = fetchone(
        f"SELECT {_RUN_COLS} FROM workflow_runs WHERE run_id = ?",
        (clean_run_id,),
    )
    if not row:
        raise WorkflowStoreError(
            f"Workflow run '{clean_run_id}' not found.",
            code="run_not_found",
            status_code=404,
        )
    if project_id is not None and str(row.get("project_id") or "") != project_id.strip():
        raise WorkflowStoreError(
            "Access denied: workflow run belongs to a different project.",
            code="run_forbidden",
            status_code=403,
        )
    steps = list_step_runs(clean_run_id) if include_steps else None
    return _format_run_row(row, steps=steps)


def list_runs(
    project_id: str,
    workflow_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 30,
) -> List[Dict[str, Any]]:
    """List workflow runs strictly scoped to ``project_id``."""
    clean_proj = _require_non_empty(project_id, "project_id")
    eff_limit = max(1, min(int(limit or 30), 200))
    clauses = ["project_id = ?"]
    params: List[Any] = [clean_proj]

    if workflow_id is not None and str(workflow_id).strip():
        clauses.append("workflow_id = ?")
        params.append(str(workflow_id).strip())
    if status is not None and str(status).strip():
        st = str(status).strip().lower()
        clauses.append("status = ?")
        params.append(st)

    params.append(eff_limit)
    rows = fetchall(
        f"SELECT {_RUN_COLS} FROM workflow_runs "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY created_at DESC, run_id DESC LIMIT ?",
        tuple(params),
    )
    return [_format_run_row(r) for r in rows]


def update_run_status(
    run_id: str,
    status: str,
    *,
    output_summary: Any = _UNSET,
    error_code: Any = _UNSET,
    error_detail: Any = _UNSET,
    kill_requested_at: Any = _UNSET,
    kill_requested_by: Any = _UNSET,
    started_at: Any = _UNSET,
    finished_at: Any = _UNSET,
) -> Dict[str, Any]:
    """Update status and optional DLP-masked metadata on a workflow run."""
    clean_run_id = _require_non_empty(run_id, "run_id")
    clean_status = str(status or "").strip().lower()
    if clean_status not in VALID_RUN_STATUSES:
        raise WorkflowStoreError(
            f"Invalid run status '{clean_status}'.",
            code="invalid_run_status",
            status_code=400,
        )

    now = int(time.time())
    set_parts = ["status = ?", "updated_at = ?"]
    params: List[Any] = [clean_status, now]

    if output_summary is not _UNSET:
        if output_summary is None:
            set_parts.append("output_summary_json = ?")
            params.append(None)
        else:
            masked_summary = _mask_obj(output_summary)
            set_parts.append("output_summary_json = ?")
            params.append(_canonical_json(masked_summary))
    if error_code is not _UNSET:
        set_parts.append("error_code = ?")
        params.append(str(error_code)[:128] if error_code is not None else None)
    if error_detail is not _UNSET:
        set_parts.append("error_detail = ?")
        params.append(_mask_str(error_detail) if error_detail is not None else None)
    if kill_requested_at is not _UNSET:
        set_parts.append("kill_requested_at = ?")
        params.append(int(kill_requested_at) if kill_requested_at is not None else None)
    if kill_requested_by is not _UNSET:
        set_parts.append("kill_requested_by = ?")
        params.append(str(kill_requested_by) if kill_requested_by is not None else None)
    if started_at is not _UNSET:
        set_parts.append("started_at = ?")
        params.append(int(started_at) if started_at is not None else None)
    if finished_at is not _UNSET:
        set_parts.append("finished_at = ?")
        params.append(int(finished_at) if finished_at is not None else None)

    params.append(clean_run_id)
    with atomic_txn():
        rc = execute_rowcount(
            f"UPDATE workflow_runs SET {', '.join(set_parts)} WHERE run_id = ?",
            tuple(params),
        )
        if rc != 1:
            raise WorkflowStoreError(
                f"Workflow run '{clean_run_id}' not found.",
                code="run_not_found",
                status_code=404,
            )
        row = fetchone(
            f"SELECT {_RUN_COLS} FROM workflow_runs WHERE run_id = ?",
            (clean_run_id,),
        )
    return _format_run_row(row or {})


def create_step_run(
    *,
    step_run_id: Optional[str] = None,
    run_id: str,
    project_id: str,
    node_id: str,
    node_type: str,
    status: str = "pending",
    attempt: int = 1,
    assigned_client_id: Optional[str] = None,
    resolved_input: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Create a step execution record in ``workflow_step_runs``."""
    clean_step_id = (
        step_run_id.strip()
        if isinstance(step_run_id, str) and step_run_id.strip()
        else f"stp_{secrets.token_hex(12)}"
    )
    clean_run_id = _require_non_empty(run_id, "run_id")
    clean_proj = _require_non_empty(project_id, "project_id")
    clean_node_id = _require_non_empty(node_id, "node_id")
    clean_node_type = _require_non_empty(node_type, "node_type")
    clean_status = str(status or "pending").strip().lower()
    if clean_status not in VALID_STEP_STATUSES:
        raise WorkflowStoreError(
            f"Invalid step status '{clean_status}'.",
            code="invalid_step_status",
            status_code=400,
        )

    res_in_json = (
        _canonical_json(_mask_obj(resolved_input))
        if resolved_input is not None
        else None
    )
    now = int(time.time())

    with atomic_txn():
        execute_rowcount(
            "INSERT INTO workflow_step_runs ("
            "step_run_id, run_id, project_id, node_id, node_type, assigned_client_id, "
            "attempt, status, resolved_input_json, output_json, logs_tail_json, "
            "artifacts_json, error_code, error_detail, started_at, finished_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                clean_step_id,
                clean_run_id,
                clean_proj,
                clean_node_id,
                clean_node_type,
                assigned_client_id,
                max(1, int(attempt)),
                clean_status,
                res_in_json,
                None,
                "[]",
                "[]",
                None,
                None,
                None,
                None,
                now,
            ),
        )
        row = fetchone(
            f"SELECT {_STEP_COLS} FROM workflow_step_runs WHERE step_run_id = ?",
            (clean_step_id,),
        )
    return _format_step_row(row or {})


def get_step_run(
    step_run_id: str,
    project_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Fetch a step execution row by ID (optional project check)."""
    clean_step_id = _require_non_empty(step_run_id, "step_run_id")
    row = fetchone(
        f"SELECT {_STEP_COLS} FROM workflow_step_runs WHERE step_run_id = ?",
        (clean_step_id,),
    )
    if not row:
        raise WorkflowStoreError(
            f"Step run '{clean_step_id}' not found.",
            code="step_run_not_found",
            status_code=404,
        )
    if project_id is not None and str(row.get("project_id") or "") != project_id.strip():
        raise WorkflowStoreError(
            "Access denied: step run belongs to a different project.",
            code="step_run_forbidden",
            status_code=403,
        )
    return _format_step_row(row)


def list_step_runs(
    run_id: str,
    project_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """List all step execution records for ``run_id``."""
    clean_run_id = _require_non_empty(run_id, "run_id")
    if project_id is not None:
        get_run(clean_run_id, project_id=project_id)
    rows = fetchall(
        f"SELECT {_STEP_COLS} FROM workflow_step_runs "
        "WHERE run_id = ? ORDER BY updated_at ASC, step_run_id ASC",
        (clean_run_id,),
    )
    return [_format_step_row(r) for r in rows]


def update_step_run(
    step_run_id: str,
    *,
    status: Any = _UNSET,
    assigned_client_id: Any = _UNSET,
    attempt: Any = _UNSET,
    resolved_input: Any = _UNSET,
    output: Any = _UNSET,
    append_log: Optional[Mapping[str, Any]] = None,
    logs_tail: Any = _UNSET,
    append_artifact: Optional[Mapping[str, Any]] = None,
    artifacts: Any = _UNSET,
    error_code: Any = _UNSET,
    error_detail: Any = _UNSET,
    started_at: Any = _UNSET,
    finished_at: Any = _UNSET,
) -> Dict[str, Any]:
    """Update fields (and bounded DLP-masked logs/artifacts) on a step execution."""
    clean_step_id = _require_non_empty(step_run_id, "step_run_id")
    now = int(time.time())

    with atomic_txn():
        existing = fetchone(
            f"SELECT {_STEP_COLS} FROM workflow_step_runs WHERE step_run_id = ?",
            (clean_step_id,),
        )
        if not existing:
            raise WorkflowStoreError(
                f"Step run '{clean_step_id}' not found.",
                code="step_run_not_found",
                status_code=404,
            )

        set_parts = ["updated_at = ?"]
        params: List[Any] = [now]

        if status is not _UNSET and status is not None:
            clean_status = str(status).strip().lower()
            if clean_status not in VALID_STEP_STATUSES:
                raise WorkflowStoreError(
                    f"Invalid step status '{clean_status}'.",
                    code="invalid_step_status",
                    status_code=400,
                )
            set_parts.append("status = ?")
            params.append(clean_status)
        if assigned_client_id is not _UNSET:
            set_parts.append("assigned_client_id = ?")
            params.append(assigned_client_id)
        if attempt is not _UNSET and attempt is not None:
            set_parts.append("attempt = ?")
            params.append(max(1, int(attempt)))
        if resolved_input is not _UNSET:
            set_parts.append("resolved_input_json = ?")
            params.append(
                _canonical_json(_mask_obj(resolved_input))
                if resolved_input is not None
                else None
            )
        if output is not _UNSET:
            set_parts.append("output_json = ?")
            params.append(
                _canonical_json(_mask_obj(output)) if output is not None else None
            )
        if logs_tail is not _UNSET:
            masked_logs = _mask_obj(list(logs_tail or [])[-MAX_LOGS_TAIL:])
            set_parts.append("logs_tail_json = ?")
            params.append(_canonical_json(masked_logs))
        elif append_log is not None:
            cur_logs = _parse_json_list(existing.get("logs_tail_json"))
            cur_logs.append(_mask_obj(dict(append_log)))
            if len(cur_logs) > MAX_LOGS_TAIL:
                cur_logs = cur_logs[-MAX_LOGS_TAIL:]
            set_parts.append("logs_tail_json = ?")
            params.append(_canonical_json(cur_logs))

        if artifacts is not _UNSET:
            masked_arts = _mask_obj(list(artifacts or [])[-MAX_ARTIFACTS_LIST:])
            set_parts.append("artifacts_json = ?")
            params.append(_canonical_json(masked_arts))
        elif append_artifact is not None:
            cur_arts = _parse_json_list(existing.get("artifacts_json"))
            cur_arts.append(_mask_obj(dict(append_artifact)))
            if len(cur_arts) > MAX_ARTIFACTS_LIST:
                cur_arts = cur_arts[-MAX_ARTIFACTS_LIST:]
            set_parts.append("artifacts_json = ?")
            params.append(_canonical_json(cur_arts))

        if error_code is not _UNSET:
            set_parts.append("error_code = ?")
            params.append(str(error_code)[:128] if error_code is not None else None)
        if error_detail is not _UNSET:
            set_parts.append("error_detail = ?")
            params.append(_mask_str(error_detail) if error_detail is not None else None)
        if started_at is not _UNSET:
            set_parts.append("started_at = ?")
            params.append(int(started_at) if started_at is not None else None)
        if finished_at is not _UNSET:
            set_parts.append("finished_at = ?")
            params.append(int(finished_at) if finished_at is not None else None)

        params.append(clean_step_id)
        execute_rowcount(
            f"UPDATE workflow_step_runs SET {', '.join(set_parts)} WHERE step_run_id = ?",
            tuple(params),
        )
        updated = fetchone(
            f"SELECT {_STEP_COLS} FROM workflow_step_runs WHERE step_run_id = ?",
            (clean_step_id,),
        )
    return _format_step_row(updated or {})


def create_approval(
    *,
    approval_id: Optional[str] = None,
    run_id: str,
    step_run_id: str,
    project_id: str,
    capability_id: str,
    risk_level: str = "high",
    requested_by: str,
    request_summary: Mapping[str, Any],
    expires_in_sec: int = DEFAULT_APPROVAL_EXPIRES_SEC,
) -> Dict[str, Any]:
    """Create a pending human-in-the-loop approval record (DLP-masked summary)."""
    clean_app_id = (
        approval_id.strip()
        if isinstance(approval_id, str) and approval_id.strip()
        else f"apr_{secrets.token_hex(12)}"
    )
    clean_run_id = _require_non_empty(run_id, "run_id")
    clean_step_id = _require_non_empty(step_run_id, "step_run_id")
    clean_proj = _require_non_empty(project_id, "project_id")
    clean_cap = _require_non_empty(capability_id, "capability_id")
    clean_req_by = _require_non_empty(requested_by, "requested_by")
    clean_risk = str(risk_level or "high").strip().lower()
    if clean_risk not in ("low", "medium", "high"):
        clean_risk = "high"
    eff_ttl = max(60, min(int(expires_in_sec or DEFAULT_APPROVAL_EXPIRES_SEC), 604800))

    masked_summary = _mask_obj(dict(request_summary or {}))
    summary_json = _canonical_json(masked_summary)
    now = int(time.time())
    expires_at = now + eff_ttl

    with atomic_txn():
        execute_rowcount(
            "INSERT INTO workflow_approvals ("
            "approval_id, run_id, step_run_id, project_id, capability_id, risk_level, "
            "requested_by, request_summary_json, status, decided_by, decision_note, "
            "decided_at, expires_at, created_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                clean_app_id,
                clean_run_id,
                clean_step_id,
                clean_proj,
                clean_cap,
                clean_risk,
                clean_req_by,
                summary_json,
                "pending",
                None,
                None,
                None,
                expires_at,
                now,
            ),
        )
        row = fetchone(
            f"SELECT {_APPROVAL_COLS} FROM workflow_approvals WHERE approval_id = ?",
            (clean_app_id,),
        )

    append_audit_log(
        event_type="approval.requested",
        outcome="ok",
        project_id=clean_proj,
        actor_username=clean_req_by,
        run_id=clean_run_id,
        step_run_id=clean_step_id,
        details={
            "approval_id": clean_app_id,
            "capability_id": clean_cap,
            "risk_level": clean_risk,
            "expires_at": expires_at,
        },
    )
    return _format_approval_row(row or {})


def list_approvals(
    project_id: str,
    status: Optional[str] = None,
    *,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    """List approval records strictly scoped to ``project_id``."""
    clean_proj = _require_non_empty(project_id, "project_id")
    eff_limit = max(1, min(int(limit or 100), 500))
    clauses = ["project_id = ?"]
    params: List[Any] = [clean_proj]
    if status is not None and str(status).strip():
        st = str(status).strip().lower()
        if st not in VALID_APPROVAL_STATUSES:
            raise WorkflowStoreError(
                f"Invalid approval status filter '{st}'.",
                code="invalid_approval_status",
                status_code=400,
            )
        clauses.append("status = ?")
        params.append(st)

    params.append(eff_limit)
    rows = fetchall(
        f"SELECT {_APPROVAL_COLS} FROM workflow_approvals "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY created_at DESC, approval_id DESC LIMIT ?",
        tuple(params),
    )
    return [_format_approval_row(r) for r in rows]


def get_approval(
    approval_id: str,
    project_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Fetch a single approval record (optional strict project check)."""
    clean_id = _require_non_empty(approval_id, "approval_id")
    row = fetchone(
        f"SELECT {_APPROVAL_COLS} FROM workflow_approvals WHERE approval_id = ?",
        (clean_id,),
    )
    if not row:
        raise WorkflowStoreError(
            f"Approval '{clean_id}' not found.",
            code="approval_not_found",
            status_code=404,
        )
    if project_id is not None and str(row.get("project_id") or "") != project_id.strip():
        raise WorkflowStoreError(
            "Access denied: approval belongs to a different project.",
            code="approval_forbidden",
            status_code=403,
        )
    return _format_approval_row(row)


def decide_approval(
    approval_id: str,
    *,
    decision: str,
    decided_by: str,
    decided_role: str = "admin",
    comment: str = "",
    project_id: Optional[str] = None,
    require_two_person: bool = False,
) -> Dict[str, Any]:
    """Atomically approve or reject a pending workflow approval."""
    clean_id = _require_non_empty(approval_id, "approval_id")
    clean_decision = str(decision or "").strip().lower()
    if clean_decision not in VALID_APPROVAL_DECISIONS:
        raise WorkflowStoreError(
            f"Invalid decision '{clean_decision}'; expected 'approved' or 'rejected'.",
            code="invalid_decision",
            status_code=400,
        )
    clean_decider = _require_non_empty(decided_by, "decided_by")
    clean_role = str(decided_role or "admin").strip().lower() or "admin"
    clean_comment = _mask_str(str(comment or "").strip(), max_len=2000) or ""

    if clean_decision == "rejected" and not clean_comment:
        raise WorkflowStoreError(
            "A non-empty comment is required when rejecting an approval.",
            code="rejection_comment_required",
            status_code=400,
        )

    now = int(time.time())
    expired_flag = False
    self_approval_flag = False
    proj_for_audit: Optional[str] = None
    run_id_for_audit: Optional[str] = None
    step_id_for_audit: Optional[str] = None

    with atomic_txn():
        row = fetchone(
            f"SELECT {_APPROVAL_COLS} FROM workflow_approvals WHERE approval_id = ?",
            (clean_id,),
        )
        if not row:
            raise WorkflowStoreError(
                f"Approval '{clean_id}' not found.",
                code="approval_not_found",
                status_code=404,
            )
        proj_for_audit = str(row.get("project_id") or "")
        run_id_for_audit = str(row.get("run_id") or "")
        step_id_for_audit = str(row.get("step_run_id") or "")

        if project_id is not None and proj_for_audit != project_id.strip():
            raise WorkflowStoreError(
                "Access denied: approval belongs to a different project.",
                code="approval_forbidden",
                status_code=403,
            )
        if str(row.get("status") or "") != "pending":
            raise WorkflowStoreError(
                f"Approval '{clean_id}' is no longer pending (status={row.get('status')}).",
                code="approval_not_pending",
                status_code=409,
            )
        if int(row.get("expires_at") or 0) <= now:
            execute_rowcount(
                "UPDATE workflow_approvals SET status = 'expired', decided_at = ? "
                "WHERE approval_id = ? AND status = 'pending'",
                (now, clean_id),
            )
            expired_flag = True
        elif (
            require_two_person
            and clean_decision == "approved"
            and str(row.get("requested_by") or "").strip().lower() == clean_decider.lower()
        ):
            self_approval_flag = True
        else:
            rc = execute_rowcount(
                "UPDATE workflow_approvals "
                "SET status = ?, decided_by = ?, decision_note = ?, decided_at = ? "
                "WHERE approval_id = ? AND status = 'pending'",
                (clean_decision, clean_decider, clean_comment or None, now, clean_id),
            )
            if rc != 1:
                raise WorkflowStoreError(
                    f"Approval '{clean_id}' was concurrently decided.",
                    code="approval_not_pending",
                    status_code=409,
                )
            updated = fetchone(
                f"SELECT {_APPROVAL_COLS} FROM workflow_approvals WHERE approval_id = ?",
                (clean_id,),
            )

    if expired_flag:
        append_audit_log(
            event_type="approval.expired",
            outcome="failed",
            project_id=proj_for_audit,
            actor_username=clean_decider,
            actor_role=clean_role,
            run_id=run_id_for_audit,
            step_run_id=step_id_for_audit,
            details={"approval_id": clean_id},
        )
        raise WorkflowStoreError(
            f"Approval '{clean_id}' has expired.",
            code="approval_expired",
            status_code=409,
        )

    if self_approval_flag:
        append_audit_log(
            event_type="approval.self_approval_denied",
            outcome="denied",
            project_id=proj_for_audit,
            actor_username=clean_decider,
            actor_role=clean_role,
            run_id=run_id_for_audit,
            step_run_id=step_id_for_audit,
            details={"approval_id": clean_id, "reason": "two_person_approval_required"},
        )
        raise WorkflowStoreError(
            "Two-person approval required: requester cannot approve their own request.",
            code="two_person_approval_required",
            status_code=403,
        )

    append_audit_log(
        event_type=f"approval.{clean_decision}",
        outcome="ok" if clean_decision == "approved" else "denied",
        project_id=proj_for_audit,
        actor_username=clean_decider,
        actor_role=clean_role,
        run_id=run_id_for_audit,
        step_run_id=step_id_for_audit,
        details={
            "approval_id": clean_id,
            "decision": clean_decision,
            "note": clean_comment,
        },
    )
    return _format_approval_row(updated or {})


def expire_approval(approval_id: str, *, reason: str = "expired") -> Optional[Dict[str, Any]]:
    """Best-effort expire a still-pending approval (e.g. during kill or recovery)."""
    now = int(time.time())
    with atomic_txn():
        rc = execute_rowcount(
            "UPDATE workflow_approvals "
            "SET status = 'expired', decision_note = ?, decided_at = ? "
            "WHERE approval_id = ? AND status = 'pending'",
            (_mask_str(reason, max_len=500), now, approval_id),
        )
        if rc != 1:
            return None
        row = fetchone(
            f"SELECT {_APPROVAL_COLS} FROM workflow_approvals WHERE approval_id = ?",
            (approval_id,),
        )
    return _format_approval_row(row) if row else None


def list_audit_logs(
    project_id: str,
    limit: int = 100,
    *,
    event_type: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """List immutable workflow audit logs strictly scoped to ``project_id``."""
    clean_proj = _require_non_empty(project_id, "project_id")
    eff_limit = max(1, min(int(limit or 100), 1000))
    clauses = ["project_id = ?"]
    params: List[Any] = [clean_proj]
    if event_type is not None and str(event_type).strip():
        clauses.append("event_type = ?")
        params.append(str(event_type).strip())
    params.append(eff_limit)
    rows = fetchall(
        f"SELECT {_AUDIT_COLS} FROM workflow_audit_logs "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY created_at DESC, audit_id DESC LIMIT ?",
        tuple(params),
    )
    return [_format_audit_row(r) for r in rows]


__all__ = [
    "DEFAULT_APPROVAL_EXPIRES_SEC",
    "MAX_ARTIFACTS_LIST",
    "MAX_LOGS_TAIL",
    "VALID_APPROVAL_DECISIONS",
    "VALID_APPROVAL_STATUSES",
    "VALID_RUN_STATUSES",
    "VALID_STEP_STATUSES",
    "VALID_TRIGGER_TYPES",
    "VALID_WORKFLOW_STATUSES",
    "WorkflowStoreError",
    "clone_workflow_template",
    "create_approval",
    "create_run",
    "create_step_run",
    "create_workflow",
    "decide_approval",
    "delete_workflow",
    "expire_approval",
    "get_approval",
    "get_run",
    "get_step_run",
    "get_workflow",
    "get_workflow_version",
    "list_approvals",
    "list_audit_logs",
    "list_runs",
    "list_step_runs",
    "list_workflow_versions",
    "list_workflows",
    "update_run_status",
    "update_step_run",
    "update_workflow_version",
]
