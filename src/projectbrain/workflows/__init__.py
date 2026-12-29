# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Dynamic client-delegated workflow platform package for Project-Brain.

Submodules and schema symbols are exported lazily so concurrent builds and
isolated unit tests never eagerly pull in unrelated sibling modules.
"""

from __future__ import annotations

import importlib
from typing import Any, Dict, FrozenSet, Tuple

_LAZY_SUBMODULES: FrozenSet[str] = frozenset(
    {
        "artifacts",
        "builtin_nodes",
        "client_registry",
        "dag_engine",
        "expression",
        "lease",
        "schema",
        "store",
    }
)

_LAZY_ATTRS: Dict[str, Tuple[str, str]] = {
    "MAX_CAPABILITY_SCHEMA_BYTES": ("schema", "MAX_CAPABILITY_SCHEMA_BYTES"),
    "MAX_DAG_EDGES": ("schema", "MAX_DAG_EDGES"),
    "MAX_DAG_NODES": ("schema", "MAX_DAG_NODES"),
    "MAX_FANOUT_PER_NODE": ("schema", "MAX_FANOUT_PER_NODE"),
    "MAX_LOOP_ITERATIONS": ("schema", "MAX_LOOP_ITERATIONS"),
    "MAX_SCHEMA_DEPTH": ("schema", "MAX_SCHEMA_DEPTH"),
    "VALID_NODE_TYPES": ("schema", "VALID_NODE_TYPES"),
    "VALID_RISK_LEVELS": ("schema", "VALID_RISK_LEVELS"),
    "WorkflowSchemaError": ("schema", "WorkflowSchemaError"),
    "get_builtin_node_catalog": ("schema", "get_builtin_node_catalog"),
    "get_default_workflow_templates": ("schema", "get_default_workflow_templates"),
    "validate_capability_descriptor": ("schema", "validate_capability_descriptor"),
    "validate_dag_definition": ("schema", "validate_dag_definition"),
    "validate_step_input": ("schema", "validate_step_input"),
}

__all__ = sorted(_LAZY_ATTRS.keys())


def __getattr__(name: str) -> Any:
    if name in _LAZY_ATTRS:
        submod_name, attr_name = _LAZY_ATTRS[name]
        mod = importlib.import_module(f".{submod_name}", __name__)
        return getattr(mod, attr_name)
    if name in _LAZY_SUBMODULES:
        return importlib.import_module(f".{name}", __name__)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals().keys()) | set(_LAZY_ATTRS.keys()) | set(_LAZY_SUBMODULES))
