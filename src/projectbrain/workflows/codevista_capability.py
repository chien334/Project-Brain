# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""CodeVista IDE capability descriptors for Project-Brain Dynamic Workflows (Phase 4).

Defines Draft 2020-12 JSON Schema descriptors for developer-workstation CodeVista
capabilities dispatched over the outbound-only WS/Long-Poll + Scoped Lease protocol:

- ``codevista.ide_task``: High-risk, non-idempotent IDE task execution
  (``analyze`` | ``propose_patch`` | ``run_tests``) requiring BOTH server-side
  approval (``requires_approval=True``) AND mandatory local developer confirmation
  on the workstation before running.
- ``codevista.open_and_query``: Medium-risk, idempotent read-only context open &
  codebase query inside the developer's IDE.

Both descriptors validate cleanly against
``projectbrain.workflows.schema.validate_capability_descriptor(..., allow_server_prefix=False)``.
"""

from __future__ import annotations

import copy
from typing import Any

JSON_SCHEMA_DRAFT_2020_12: str = "https://json-schema.org/draft/2020-12/schema"

CODEVISTA_IDE_TASK_ID: str = "codevista.ide_task"
CODEVISTA_OPEN_QUERY_ID: str = "codevista.open_and_query"
CODEVISTA_CAPABILITY_VERSION: str = "1.0.0"

CODEVISTA_MODES: tuple[str, ...] = ("analyze", "propose_patch", "run_tests")

DEFAULT_IDE_TASK_MAX_DURATION_SEC: int = 300
DEFAULT_OPEN_QUERY_MAX_DURATION_SEC: int = 120


CODEVISTA_IDE_TASK_CAPABILITY: dict[str, Any] = {
    "$schema": JSON_SCHEMA_DRAFT_2020_12,
    "capability_id": CODEVISTA_IDE_TASK_ID,
    "version": CODEVISTA_CAPABILITY_VERSION,
    "title": "CodeVista IDE Task",
    "display_name": "CodeVista IDE Task",
    "description": (
        "Dispatch a scoped coding-agent task (analyze, propose_patch, or run_tests) "
        "to a developer's local CodeVista IDE runner. Requires server approval and "
        "mandatory local developer confirmation on the workstation before execution."
    ),
    "category": "coding_agent",
    "node_type": "client_action",
    "platform_tags": ["windows", "macos", "linux", "ide", "codevista"],
    "risk_level": "high",
    "requires_approval": True,
    "requires_approval_default": True,
    "idempotent": False,
    "max_duration_sec": DEFAULT_IDE_TASK_MAX_DURATION_SEC,
    "input_schema": {
        "$schema": JSON_SCHEMA_DRAFT_2020_12,
        "type": "object",
        "required": ["task_prompt"],
        "additionalProperties": False,
        "properties": {
            "task_prompt": {
                "type": "string",
                "minLength": 1,
                "maxLength": 8192,
                "description": "Scoped task instruction sent to the local CodeVista IDE agent.",
            },
            "workspace_rel_path": {
                "type": "string",
                "maxLength": 512,
                "default": ".",
                "description": (
                    "Relative subdirectory path inside the developer's configured "
                    "workspace root (no '..' traversal or absolute paths)."
                ),
            },
            "mode": {
                "type": "string",
                "enum": list(CODEVISTA_MODES),
                "default": "analyze",
                "description": "Execution mode for the local CodeVista IDE task.",
            },
            "max_duration_sec": {
                "type": "integer",
                "minimum": 5,
                "maximum": 1800,
                "default": DEFAULT_IDE_TASK_MAX_DURATION_SEC,
                "description": "Maximum wall-clock duration in seconds (clamped by task lease).",
            },
            "require_local_confirm": {
                "type": "boolean",
                "default": True,
                "description": (
                    "Require explicit local developer confirmation on the workstation "
                    "(enforced fail-closed by the client adapter)."
                ),
            },
        },
    },
    "output_schema": {
        "$schema": JSON_SCHEMA_DRAFT_2020_12,
        "type": "object",
        "properties": {
            "status": {"type": "string"},
            "capability_id": {"type": "string"},
            "mode": {"type": "string"},
            "workspace_rel_path": {"type": "string"},
            "confirmed_locally": {"type": "boolean"},
            "exit_code": {"type": ["integer", "null"]},
            "summary": {"type": "string"},
            "stdout": {"type": "string"},
            "stderr": {"type": "string"},
            "patch_preview": {"type": ["string", "null"]},
            "duration_ms": {"type": "integer"},
            "mock": {"type": "boolean"},
        },
    },
}


CODEVISTA_OPEN_QUERY_CAPABILITY: dict[str, Any] = {
    "$schema": JSON_SCHEMA_DRAFT_2020_12,
    "capability_id": CODEVISTA_OPEN_QUERY_ID,
    "version": CODEVISTA_CAPABILITY_VERSION,
    "title": "CodeVista Open & Query",
    "display_name": "CodeVista Open & Query",
    "description": (
        "Open a scoped relative workspace context in the developer's local CodeVista "
        "IDE and run a read-only codebase query with local workstation safety guards."
    ),
    "category": "coding_agent",
    "node_type": "client_action",
    "platform_tags": ["windows", "macos", "linux", "ide", "codevista"],
    "risk_level": "medium",
    "requires_approval": False,
    "requires_approval_default": False,
    "idempotent": True,
    "max_duration_sec": 180,
    "input_schema": {
        "$schema": JSON_SCHEMA_DRAFT_2020_12,
        "type": "object",
        "required": ["query"],
        "additionalProperties": False,
        "properties": {
            "query": {
                "type": "string",
                "minLength": 1,
                "maxLength": 4096,
                "description": "Read-only question or context query for the local CodeVista IDE.",
            },
            "workspace_rel_path": {
                "type": "string",
                "maxLength": 512,
                "default": ".",
                "description": (
                    "Relative subdirectory path inside the developer's configured "
                    "workspace root (no '..' traversal or absolute paths)."
                ),
            },
            "max_duration_sec": {
                "type": "integer",
                "minimum": 5,
                "maximum": 900,
                "default": DEFAULT_OPEN_QUERY_MAX_DURATION_SEC,
                "description": "Maximum wall-clock duration in seconds (clamped by task lease).",
            },
        },
    },
    "output_schema": {
        "$schema": JSON_SCHEMA_DRAFT_2020_12,
        "type": "object",
        "properties": {
            "status": {"type": "string"},
            "capability_id": {"type": "string"},
            "workspace_rel_path": {"type": "string"},
            "confirmed_locally": {"type": "boolean"},
            "exit_code": {"type": ["integer", "null"]},
            "answer": {"type": "string"},
            "stdout": {"type": "string"},
            "stderr": {"type": "string"},
            "duration_ms": {"type": "integer"},
            "mock": {"type": "boolean"},
        },
    },
}


def get_codevista_capability_descriptors() -> list[dict[str, Any]]:
    """Return deep copies of all standardized CodeVista capability descriptors."""
    return [
        copy.deepcopy(CODEVISTA_IDE_TASK_CAPABILITY),
        copy.deepcopy(CODEVISTA_OPEN_QUERY_CAPABILITY),
    ]


__all__ = [
    "CODEVISTA_CAPABILITY_VERSION",
    "CODEVISTA_IDE_TASK_CAPABILITY",
    "CODEVISTA_IDE_TASK_ID",
    "CODEVISTA_MODES",
    "CODEVISTA_OPEN_QUERY_CAPABILITY",
    "CODEVISTA_OPEN_QUERY_ID",
    "DEFAULT_IDE_TASK_MAX_DURATION_SEC",
    "DEFAULT_OPEN_QUERY_MAX_DURATION_SEC",
    "JSON_SCHEMA_DRAFT_2020_12",
    "get_codevista_capability_descriptors",
]
