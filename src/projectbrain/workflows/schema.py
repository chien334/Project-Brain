# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""JSON Schema Draft 2020-12 & DAG validation for Project-Brain Dynamic Workflows.

Enforces strict security and structural bounds on:
- Dynamic client & built-in capability descriptors (`validate_capability_descriptor`)
- JSON Schema Draft 2020-12 validation with remote `$ref` blocking, byte-size cap,
  and nesting depth limits (uses `jsonschema.Draft202012Validator` when installed
  with a deterministic structural fallback)
- Workflow DAG definitions with Kahn's topological sort (`validate_dag_definition`)
- Resolved step input validation (`validate_step_input`)
- Built-in server/AI/logic/gate node catalog & default project workflow templates
"""

from __future__ import annotations

import copy
import json
import re
from collections import deque
from typing import Any

try:
    import jsonschema
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError as _JsonSchemaError

    _HAS_JSONSCHEMA = True
except ImportError:  # pragma: no cover - fallback path exercised in unit tests
    jsonschema = None  # type: ignore[assignment]
    Draft202012Validator = None  # type: ignore[assignment]
    _JsonSchemaError = Exception  # type: ignore[assignment,misc]
    _HAS_JSONSCHEMA = False


# ---------------------------------------------------------------------------
# Public Constants
# ---------------------------------------------------------------------------

MAX_CAPABILITY_SCHEMA_BYTES: int = 65536
MAX_SCHEMA_DEPTH: int = 10
MAX_DAG_NODES: int = 100
MAX_DAG_EDGES: int = 250
MAX_FANOUT_PER_NODE: int = 16
MAX_LOOP_ITERATIONS: int = 50

VALID_RISK_LEVELS: frozenset[str] = frozenset({"low", "medium", "high"})
VALID_NODE_TYPES: frozenset[str] = frozenset(
    {
        "trigger",
        "server_action",
        "client_action",
        "ai_kb",
        "condition",
        "switch",
        "parallel",
        "join",
        "loop",
        "approval",
        "sink",
    }
)

CAPABILITY_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}\.[a-z][a-z0-9_]{1,63}$")
BUILTIN_SERVER_CAPABILITY_ID_RE = re.compile(
    r"^server\.[a-z][a-z0-9_]{1,31}\.[a-z][a-z0-9_]{1,63}$"
)
NODE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z._-]+)?$")
CATEGORY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
PLATFORM_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
_URI_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")

_ALLOWED_META_SCHEMAS: frozenset[str] = frozenset(
    {
        "https://json-schema.org/draft/2020-12/schema",
        "http://json-schema.org/draft/2020-12/schema",
        "https://json-schema.org/draft/2020-12/schema#",
        "http://json-schema.org/draft-07/schema#",
        "https://json-schema.org/draft-07/schema#",
    }
)
_VALID_JSON_TYPES: frozenset[str] = frozenset(
    {"object", "array", "string", "integer", "number", "boolean", "null"}
)
_VALID_JOIN_POLICIES: frozenset[str] = frozenset({"all", "any"})


# ---------------------------------------------------------------------------
# Exception
# ---------------------------------------------------------------------------


class WorkflowSchemaError(ValueError):
    """Structured validation error for workflow schemas, capabilities, DAGs, and inputs.

    Valid `.code` values:
    - ``"invalid_capability"``
    - ``"invalid_schema"``
    - ``"remote_ref_forbidden"``
    - ``"invalid_dag"``
    - ``"cycle_detected"``
    - ``"invalid_step_input"``
    """

    def __init__(
        self,
        message: str,
        *,
        code: str = "invalid_schema",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details: dict[str, Any] = details or {}


# ---------------------------------------------------------------------------
# JSON Schema Security & Structural Validation
# ---------------------------------------------------------------------------


def _is_int_strict(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number_strict(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_ref_safety(ref_value: Any, *, field_name: str, path: str) -> None:
    if not isinstance(ref_value, str) or not ref_value.strip():
        raise WorkflowSchemaError(
            f"{field_name} at {path} has non-string or empty $ref",
            code="invalid_schema",
        )
    ref = ref_value.strip()
    lower = ref.lower()
    if (
        lower.startswith(("http://", "https://", "file://", "ftp://", "ftps://", "//"))
        or _URI_SCHEME_RE.match(ref) is not None
    ):
        raise WorkflowSchemaError(
            f"Remote or scheme-based $ref is forbidden in {field_name} at {path}: {ref!r}",
            code="remote_ref_forbidden",
            details={"path": path, "ref": ref},
        )
    if not ref.startswith("#"):
        raise WorkflowSchemaError(
            f"External relative $ref is forbidden in {field_name} at {path}: {ref!r}",
            code="remote_ref_forbidden",
            details={"path": path, "ref": ref},
        )
    if ".." in ref.split("/"):
        raise WorkflowSchemaError(
            f"Path traversal in $ref is forbidden in {field_name} at {path}: {ref!r}",
            code="remote_ref_forbidden",
            details={"path": path, "ref": ref},
        )


def _walk_schema_security(
    node: Any,
    *,
    field_name: str,
    depth: int = 0,
    path: str = "$",
) -> None:
    """Recursively enforce max nesting depth and block any remote $ref/$dynamicRef."""
    if depth > MAX_SCHEMA_DEPTH:
        raise WorkflowSchemaError(
            f"{field_name} exceeds maximum nesting depth of {MAX_SCHEMA_DEPTH} at {path}",
            code="invalid_schema",
            details={"path": path, "max_depth": MAX_SCHEMA_DEPTH},
        )

    if isinstance(node, dict):
        for key, val in node.items():
            if not isinstance(key, str):
                raise WorkflowSchemaError(
                    f"{field_name} at {path} contains non-string key",
                    code="invalid_schema",
                )
            child_path = f"{path}.{key}"
            if key in ("$ref", "$dynamicRef", "$recursiveRef"):
                _check_ref_safety(val, field_name=field_name, path=child_path)
            elif key == "$recursiveAnchor":
                if not isinstance(val, bool):
                    raise WorkflowSchemaError(
                        f"{field_name} at {child_path} must be a boolean",
                        code="invalid_schema",
                    )
            elif key == "$schema":
                if not isinstance(val, str) or val not in _ALLOWED_META_SCHEMAS:
                    raise WorkflowSchemaError(
                        f"Unsupported $schema URI in {field_name} at {child_path}: {val!r}",
                        code="invalid_schema",
                    )
            elif key in ("$id", "$vocabulary") and isinstance(val, str):
                lower = val.strip().lower()
                if lower.startswith(("http://", "https://", "file://", "ftp://", "//")):
                    raise WorkflowSchemaError(
                        f"Remote URI in {key} is forbidden in {field_name} at {child_path}",
                        code="remote_ref_forbidden",
                        details={"path": child_path, "keyword": key},
                    )
            if isinstance(val, (dict, list)):
                _walk_schema_security(
                    val,
                    field_name=field_name,
                    depth=depth + 1,
                    path=child_path,
                )
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            if isinstance(item, (dict, list)):
                _walk_schema_security(
                    item,
                    field_name=field_name,
                    depth=depth + 1,
                    path=f"{path}[{idx}]",
                )


def _check_schema_structure_fallback(
    schema: Any,
    *,
    field_name: str,
    path: str = "$",
) -> None:
    """Deterministic Draft 2020-12 structural check (works with or without jsonschema)."""
    if isinstance(schema, bool):
        return
    if not isinstance(schema, dict):
        raise WorkflowSchemaError(
            f"{field_name} at {path} must be a JSON Schema object or boolean",
            code="invalid_schema",
        )

    if "type" in schema:
        t = schema["type"]
        if isinstance(t, str):
            if t not in _VALID_JSON_TYPES:
                raise WorkflowSchemaError(
                    f"{field_name} at {path}.type has invalid type {t!r}",
                    code="invalid_schema",
                )
        elif isinstance(t, list):
            if not t or not all(isinstance(item, str) and item in _VALID_JSON_TYPES for item in t):
                raise WorkflowSchemaError(
                    f"{field_name} at {path}.type list contains invalid type entries",
                    code="invalid_schema",
                )
        else:
            raise WorkflowSchemaError(
                f"{field_name} at {path}.type must be a string or list of strings",
                code="invalid_schema",
            )

    if "required" in schema:
        req = schema["required"]
        if not isinstance(req, list) or not all(isinstance(x, str) for x in req):
            raise WorkflowSchemaError(
                f"{field_name} at {path}.required must be a list of strings",
                code="invalid_schema",
            )

    if "enum" in schema:
        if not isinstance(schema["enum"], list) or len(schema["enum"]) == 0:
            raise WorkflowSchemaError(
                f"{field_name} at {path}.enum must be a non-empty list",
                code="invalid_schema",
            )

    if "properties" in schema:
        props = schema["properties"]
        if not isinstance(props, dict):
            raise WorkflowSchemaError(
                f"{field_name} at {path}.properties must be an object",
                code="invalid_schema",
            )
        for prop_name, prop_schema in props.items():
            _check_schema_structure_fallback(
                prop_schema,
                field_name=field_name,
                path=f"{path}.properties.{prop_name}",
            )

    if "additionalProperties" in schema:
        add_props = schema["additionalProperties"]
        if not isinstance(add_props, (bool, dict)):
            raise WorkflowSchemaError(
                f"{field_name} at {path}.additionalProperties must be boolean or schema object",
                code="invalid_schema",
            )
        if isinstance(add_props, dict):
            _check_schema_structure_fallback(
                add_props,
                field_name=field_name,
                path=f"{path}.additionalProperties",
            )

    if "items" in schema:
        items = schema["items"]
        if not isinstance(items, (bool, dict)):
            raise WorkflowSchemaError(
                f"{field_name} at {path}.items must be boolean or schema object",
                code="invalid_schema",
            )
        if isinstance(items, dict):
            _check_schema_structure_fallback(
                items,
                field_name=field_name,
                path=f"{path}.items",
            )

    for defs_key in ("$defs", "definitions"):
        if defs_key in schema:
            defs = schema[defs_key]
            if not isinstance(defs, dict):
                raise WorkflowSchemaError(
                    f"{field_name} at {path}.{defs_key} must be an object",
                    code="invalid_schema",
                )
            for def_name, def_schema in defs.items():
                _check_schema_structure_fallback(
                    def_schema,
                    field_name=field_name,
                    path=f"{path}.{defs_key}.{def_name}",
                )

    for comb_key in ("allOf", "anyOf", "oneOf"):
        if comb_key in schema:
            sub_list = schema[comb_key]
            if not isinstance(sub_list, list) or not sub_list:
                raise WorkflowSchemaError(
                    f"{field_name} at {path}.{comb_key} must be a non-empty list of schemas",
                    code="invalid_schema",
                )
            for idx, sub in enumerate(sub_list):
                _check_schema_structure_fallback(
                    sub,
                    field_name=field_name,
                    path=f"{path}.{comb_key}[{idx}]",
                )

    if "not" in schema:
        _check_schema_structure_fallback(
            schema["not"],
            field_name=field_name,
            path=f"{path}.not",
        )

    for num_kw in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        if num_kw in schema and not _is_number_strict(schema[num_kw]):
            raise WorkflowSchemaError(
                f"{field_name} at {path}.{num_kw} must be a number",
                code="invalid_schema",
            )
    if (
        "minimum" in schema
        and "maximum" in schema
        and schema["minimum"] > schema["maximum"]
    ):
        raise WorkflowSchemaError(
            f"{field_name} at {path} has minimum > maximum",
            code="invalid_schema",
        )

    for int_kw in ("minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties"):
        if int_kw in schema:
            val = schema[int_kw]
            if not _is_int_strict(val) or val < 0:
                raise WorkflowSchemaError(
                    f"{field_name} at {path}.{int_kw} must be a non-negative integer",
                    code="invalid_schema",
                )
    if (
        "minLength" in schema
        and "maxLength" in schema
        and schema["minLength"] > schema["maxLength"]
    ):
        raise WorkflowSchemaError(
            f"{field_name} at {path} has minLength > maxLength",
            code="invalid_schema",
        )
    if (
        "minItems" in schema
        and "maxItems" in schema
        and schema["minItems"] > schema["maxItems"]
    ):
        raise WorkflowSchemaError(
            f"{field_name} at {path} has minItems > maxItems",
            code="invalid_schema",
        )
    if (
        "minProperties" in schema
        and "maxProperties" in schema
        and schema["minProperties"] > schema["maxProperties"]
    ):
        raise WorkflowSchemaError(
            f"{field_name} at {path} has minProperties > maxProperties",
            code="invalid_schema",
        )

    if "pattern" in schema:
        pat = schema["pattern"]
        if not isinstance(pat, str):
            raise WorkflowSchemaError(
                f"{field_name} at {path}.pattern must be a string",
                code="invalid_schema",
            )
        try:
            re.compile(pat)
        except re.error as exc:
            raise WorkflowSchemaError(
                f"{field_name} at {path}.pattern is not a valid regex: {exc}",
                code="invalid_schema",
            ) from exc


def _validate_json_schema(schema: Any, *, field_name: str = "input_schema") -> dict[str, Any]:
    """Validate size, depth, remote-$ref safety, and Draft 2020-12 compliance."""
    if not isinstance(schema, dict):
        raise WorkflowSchemaError(
            f"{field_name} must be a JSON object",
            code="invalid_schema",
        )

    try:
        serialized = json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise WorkflowSchemaError(
            f"{field_name} is not JSON-serializable: {exc}",
            code="invalid_schema",
        ) from exc

    if len(serialized) > MAX_CAPABILITY_SCHEMA_BYTES:
        raise WorkflowSchemaError(
            f"{field_name} exceeds maximum size of {MAX_CAPABILITY_SCHEMA_BYTES} bytes "
            f"({len(serialized)} bytes)",
            code="invalid_schema",
            details={"size_bytes": len(serialized), "max_bytes": MAX_CAPABILITY_SCHEMA_BYTES},
        )

    _walk_schema_security(schema, field_name=field_name, depth=0, path="$")
    _check_cyclic_local_refs(schema, field_name=field_name)

    if _HAS_JSONSCHEMA and Draft202012Validator is not None:
        try:
            Draft202012Validator.check_schema(schema)
        except _JsonSchemaError as exc:
            msg = getattr(exc, "message", str(exc))
            raise WorkflowSchemaError(
                f"Invalid JSON Schema Draft 2020-12 in {field_name}: {msg}",
                code="invalid_schema",
            ) from exc

    _check_schema_structure_fallback(schema, field_name=field_name, path="$")
    return copy.deepcopy(schema)


# ---------------------------------------------------------------------------
# Capability Descriptor Validation
# ---------------------------------------------------------------------------


def _is_valid_capability_id(capability_id: str, *, allow_server_prefix: bool = True) -> bool:
    if CAPABILITY_ID_RE.match(capability_id):
        return True
    if allow_server_prefix and BUILTIN_SERVER_CAPABILITY_ID_RE.match(capability_id):
        return True
    return False


def validate_capability_descriptor(
    desc: dict[str, Any],
    *,
    allow_server_prefix: bool = True,
) -> dict[str, Any]:
    """Validate and normalize a capability descriptor (client or built-in).

    Enforces:
    - ``capability_id`` matching ``^[a-z][a-z0-9_]{1,31}\\.[a-z][a-z0-9_]{1,63}$``
      (plus ``^server\\.<domain>\\.<action>$`` when ``allow_server_prefix=True``)
    - ``version`` (semver), ``title`` / ``display_name``, ``category``
    - ``risk_level`` in ``{"low", "medium", "high"}``
    - ``requires_approval`` (forced ``True`` whenever ``risk_level == "high"``)
    - ``idempotent`` (strict ``bool``, defaults to ``False`` for ``high`` and omitted)
    - ``input_schema`` and ``output_schema`` validated as Draft 2020-12, ``<= 64 KiB``,
      depth ``<= 10``, zero remote ``$ref``.
    """
    if not isinstance(desc, dict):
        raise WorkflowSchemaError(
            "Capability descriptor must be a JSON object",
            code="invalid_capability",
        )

    # capability_id
    capability_id = desc.get("capability_id")
    if not isinstance(capability_id, str) or not _is_valid_capability_id(
        capability_id, allow_server_prefix=allow_server_prefix
    ):
        raise WorkflowSchemaError(
            f"Invalid capability_id {capability_id!r}; expected '<namespace>.<action>' "
            f"matching {CAPABILITY_ID_RE.pattern}",
            code="invalid_capability",
            details={"field": "capability_id"},
        )

    # version
    if "version" in desc:
        version = desc["version"]
        if not isinstance(version, str) or len(version) > 32 or not SEMVER_RE.match(version):
            raise WorkflowSchemaError(
                f"Invalid capability version {version!r}; expected semantic version like '1.0.0'",
                code="invalid_capability",
                details={"field": "version"},
            )
    else:
        version = "1.0.0"

    # title / display_name (spec §3.2.3 uses display_name, API contract uses title)
    raw_title = desc["title"] if "title" in desc else desc.get("display_name")
    if not isinstance(raw_title, str) or not raw_title.strip() or len(raw_title.strip()) > 128:
        raise WorkflowSchemaError(
            "Capability descriptor requires a non-empty 'title' (or 'display_name') <= 128 chars",
            code="invalid_capability",
            details={"field": "title"},
        )
    title = raw_title.strip()

    # category
    if "category" in desc:
        category = desc["category"]
        if not isinstance(category, str) or not CATEGORY_RE.match(category):
            raise WorkflowSchemaError(
                f"Invalid capability category {category!r}; expected lowercase slug",
                code="invalid_capability",
                details={"field": "category"},
            )
    else:
        category = "custom"

    # risk_level
    if "risk_level" in desc:
        risk_level = desc["risk_level"]
        if not isinstance(risk_level, str) or risk_level not in VALID_RISK_LEVELS:
            raise WorkflowSchemaError(
                f"Invalid risk_level {risk_level!r}; must be one of {sorted(VALID_RISK_LEVELS)}",
                code="invalid_capability",
                details={"field": "risk_level"},
            )
    else:
        risk_level = "medium"

    # requires_approval / requires_approval_default (auto-True if risk_level == "high")
    if "requires_approval" in desc:
        raw_approval = desc["requires_approval"]
        if not isinstance(raw_approval, bool):
            raise WorkflowSchemaError(
                "'requires_approval' must be a boolean",
                code="invalid_capability",
                details={"field": "requires_approval"},
            )
        requires_approval = raw_approval
    elif "requires_approval_default" in desc:
        raw_approval = desc["requires_approval_default"]
        if not isinstance(raw_approval, bool):
            raise WorkflowSchemaError(
                "'requires_approval_default' must be a boolean",
                code="invalid_capability",
                details={"field": "requires_approval_default"},
            )
        requires_approval = raw_approval
    else:
        requires_approval = False

    if risk_level == "high":
        requires_approval = True

    # idempotent (bool, default False for high and when omitted)
    if "idempotent" in desc:
        idempotent = desc["idempotent"]
        if not isinstance(idempotent, bool):
            raise WorkflowSchemaError(
                "'idempotent' must be a boolean",
                code="invalid_capability",
                details={"field": "idempotent"},
            )
    else:
        idempotent = False

    # optional max_duration_sec
    if "max_duration_sec" in desc:
        max_duration_sec = desc["max_duration_sec"]
        if not _is_int_strict(max_duration_sec) or not (1 <= max_duration_sec <= 3600):
            raise WorkflowSchemaError(
                "'max_duration_sec' must be an integer between 1 and 3600",
                code="invalid_capability",
                details={"field": "max_duration_sec"},
            )
    else:
        max_duration_sec = 180

    # optional platform_tags
    platform_tags: list[str] = []
    if "platform_tags" in desc:
        raw_tags = desc["platform_tags"]
        if (
            not isinstance(raw_tags, list)
            or len(raw_tags) > 16
            or not all(isinstance(t, str) and PLATFORM_TAG_RE.match(t) for t in raw_tags)
        ):
            raise WorkflowSchemaError(
                "'platform_tags' must be a list of up to 16 lowercase tags",
                code="invalid_capability",
                details={"field": "platform_tags"},
            )
        platform_tags = list(dict.fromkeys(raw_tags))

    # optional description
    description = ""
    if "description" in desc and desc["description"] is not None:
        if not isinstance(desc["description"], str) or len(desc["description"]) > 1024:
            raise WorkflowSchemaError(
                "'description' must be a string <= 1024 chars",
                code="invalid_capability",
                details={"field": "description"},
            )
        description = desc["description"].strip()

    # optional node_type (default client_action unless specified)
    node_type = desc.get("node_type", "client_action")
    if not isinstance(node_type, str) or node_type not in VALID_NODE_TYPES:
        raise WorkflowSchemaError(
            f"Invalid node_type {node_type!r}; must be one of {sorted(VALID_NODE_TYPES)}",
            code="invalid_capability",
            details={"field": "node_type"},
        )

    # input_schema (required) & output_schema (optional, default object)
    if "input_schema" not in desc:
        raise WorkflowSchemaError(
            "Capability descriptor requires 'input_schema'",
            code="invalid_schema",
            details={"field": "input_schema"},
        )
    input_schema = _validate_json_schema(desc["input_schema"], field_name="input_schema")

    if "output_schema" in desc and desc["output_schema"] is not None:
        output_schema = _validate_json_schema(desc["output_schema"], field_name="output_schema")
    else:
        output_schema = {"type": "object"}

    normalized: dict[str, Any] = {
        "capability_id": capability_id,
        "version": version,
        "title": title,
        "display_name": title,
        "description": description,
        "category": category,
        "node_type": node_type,
        "platform_tags": platform_tags,
        "risk_level": risk_level,
        "requires_approval": requires_approval,
        "requires_approval_default": requires_approval,
        "idempotent": idempotent,
        "max_duration_sec": max_duration_sec,
        "input_schema": input_schema,
        "output_schema": output_schema,
    }
    if "builtin" in desc and isinstance(desc["builtin"], bool):
        normalized["builtin"] = desc["builtin"]
    return normalized


# ---------------------------------------------------------------------------
# DAG Validation & Kahn's Topological Sort
# ---------------------------------------------------------------------------


def validate_dag_definition(dag: dict[str, Any]) -> list[str]:
    """Validate a workflow DAG definition and return its Kahn topological order.

    Checks:
    - ``nodes``: list of 1..100 node dicts with unique ``node_id`` matching
      ``^[a-zA-Z0-9_-]{1,64}$`` and valid ``node_type`` in ``VALID_NODE_TYPES``
    - ``edges``: list of 0..250 edge dicts with valid ``from``/``to`` (or
      ``source``/``target``) node references, no self-loops, fan-out ``<= 16`` per node
    - ``loop`` nodes: ``max_iterations`` (if present) integer in ``1..50``
    - Cycle detection via Kahn's algorithm -> raises ``WorkflowSchemaError(code="cycle_detected")``
    """
    if not isinstance(dag, dict):
        raise WorkflowSchemaError("DAG definition must be a JSON object", code="invalid_dag")

    nodes = dag.get("nodes")
    if not isinstance(nodes, list):
        raise WorkflowSchemaError("DAG 'nodes' must be a list", code="invalid_dag")
    if len(nodes) < 1:
        raise WorkflowSchemaError("DAG must contain at least 1 node", code="invalid_dag")
    if len(nodes) > MAX_DAG_NODES:
        raise WorkflowSchemaError(
            f"DAG exceeds maximum node limit of {MAX_DAG_NODES} ({len(nodes)} nodes)",
            code="invalid_dag",
            details={"node_count": len(nodes), "max_nodes": MAX_DAG_NODES},
        )

    edges = dag.get("edges", [])
    if edges is None:
        edges = []
    if not isinstance(edges, list):
        raise WorkflowSchemaError("DAG 'edges' must be a list", code="invalid_dag")
    if len(edges) > MAX_DAG_EDGES:
        raise WorkflowSchemaError(
            f"DAG exceeds maximum edge limit of {MAX_DAG_EDGES} ({len(edges)} edges)",
            code="invalid_dag",
            details={"edge_count": len(edges), "max_edges": MAX_DAG_EDGES},
        )

    node_order: list[str] = []
    node_set: set[str] = set()
    node_types: dict[str, str] = {}

    for idx, node in enumerate(nodes):
        if not isinstance(node, dict):
            raise WorkflowSchemaError(
                f"DAG node at index {idx} must be an object",
                code="invalid_dag",
            )

        node_id = node["node_id"] if "node_id" in node else node.get("id")
        if not isinstance(node_id, str) or not NODE_ID_RE.match(node_id):
            raise WorkflowSchemaError(
                f"Invalid node_id {node_id!r} at index {idx}; must match {NODE_ID_RE.pattern}",
                code="invalid_dag",
            )
        if node_id in node_set:
            raise WorkflowSchemaError(
                f"Duplicate node_id {node_id!r} in DAG",
                code="invalid_dag",
                details={"node_id": node_id},
            )

        node_type = node["node_type"] if "node_type" in node else node.get("type")
        if not isinstance(node_type, str) or node_type not in VALID_NODE_TYPES:
            raise WorkflowSchemaError(
                f"Invalid node_type {node_type!r} on node {node_id!r}; "
                f"must be one of {sorted(VALID_NODE_TYPES)}",
                code="invalid_dag",
                details={"node_id": node_id, "node_type": node_type},
            )

        config = node.get("config")
        if config is not None and not isinstance(config, dict):
            raise WorkflowSchemaError(
                f"Node {node_id!r} 'config' must be an object",
                code="invalid_dag",
            )
        cfg_dict = config if isinstance(config, dict) else {}

        # Loop iteration cap
        if node_type == "loop":
            has_top = "max_iterations" in node
            has_cfg = "max_iterations" in cfg_dict
            if has_top or has_cfg:
                max_iter = node["max_iterations"] if has_top else cfg_dict["max_iterations"]
                if not _is_int_strict(max_iter) or not (1 <= max_iter <= MAX_LOOP_ITERATIONS):
                    raise WorkflowSchemaError(
                        f"Loop node {node_id!r} max_iterations must be an integer between "
                        f"1 and {MAX_LOOP_ITERATIONS} (got {max_iter!r})",
                        code="invalid_dag",
                        details={"node_id": node_id, "max_iterations": max_iter},
                    )

        # Optional join policy check
        if node_type == "join":
            join_policy = (
                node["join_policy"]
                if "join_policy" in node
                else cfg_dict.get("join_policy")
            )
            if join_policy is not None and join_policy not in _VALID_JOIN_POLICIES:
                raise WorkflowSchemaError(
                    f"Join node {node_id!r} has invalid join_policy {join_policy!r}; "
                    f"must be 'all' or 'any'",
                    code="invalid_dag",
                )

        # Optional timeout_sec check
        if "timeout_sec" in node or "timeout_sec" in cfg_dict:
            timeout_sec = node["timeout_sec"] if "timeout_sec" in node else cfg_dict["timeout_sec"]
            if not _is_int_strict(timeout_sec) or not (1 <= timeout_sec <= 3600):
                raise WorkflowSchemaError(
                    f"Node {node_id!r} timeout_sec must be an integer between 1 and 3600",
                    code="invalid_dag",
                )

        # Optional retry_policy check
        if "retry_policy" in node and node["retry_policy"] is not None:
            rp = node["retry_policy"]
            if not isinstance(rp, dict):
                raise WorkflowSchemaError(
                    f"Node {node_id!r} retry_policy must be an object",
                    code="invalid_dag",
                )
            if "max_attempts" in rp:
                ma = rp["max_attempts"]
                if not _is_int_strict(ma) or not (1 <= ma <= 3):
                    raise WorkflowSchemaError(
                        f"Node {node_id!r} retry_policy.max_attempts must be 1..3",
                        code="invalid_dag",
                    )
            if "backoff_sec" in rp:
                bs = rp["backoff_sec"]
                if not _is_int_strict(bs) or not (1 <= bs <= 60):
                    raise WorkflowSchemaError(
                        f"Node {node_id!r} retry_policy.backoff_sec must be 1..60",
                        code="invalid_dag",
                    )

        # Optional capability_id check on action nodes
        if "capability_id" in node and node["capability_id"] is not None:
            cap_id = node["capability_id"]
            if not isinstance(cap_id, str) or not _is_valid_capability_id(cap_id, allow_server_prefix=True):
                raise WorkflowSchemaError(
                    f"Node {node_id!r} has invalid capability_id {cap_id!r}",
                    code="invalid_dag",
                )

        node_set.add(node_id)
        node_order.append(node_id)
        node_types[node_id] = node_type

    # Validate edges & build adjacency / in-degree maps
    adj: dict[str, list[str]] = {nid: [] for nid in node_order}
    in_degree: dict[str, int] = {nid: 0 for nid in node_order}
    out_degree: dict[str, int] = {nid: 0 for nid in node_order}

    for idx, edge in enumerate(edges):
        if not isinstance(edge, dict):
            raise WorkflowSchemaError(
                f"DAG edge at index {idx} must be an object",
                code="invalid_dag",
            )
        src = edge["from"] if "from" in edge else edge.get("source")
        dst = edge["to"] if "to" in edge else edge.get("target")
        if not isinstance(src, str) or src not in node_set:
            raise WorkflowSchemaError(
                f"DAG edge at index {idx} references unknown source node {src!r}",
                code="invalid_dag",
                details={"edge_index": idx, "from": src},
            )
        if not isinstance(dst, str) or dst not in node_set:
            raise WorkflowSchemaError(
                f"DAG edge at index {idx} references unknown target node {dst!r}",
                code="invalid_dag",
                details={"edge_index": idx, "to": dst},
            )
        if src == dst:
            raise WorkflowSchemaError(
                f"Self-loop edge on node {src!r} is forbidden",
                code="invalid_dag",
                details={"edge_index": idx, "node_id": src},
            )

        out_degree[src] += 1
        if out_degree[src] > MAX_FANOUT_PER_NODE:
            raise WorkflowSchemaError(
                f"Node {src!r} exceeds maximum fan-out of {MAX_FANOUT_PER_NODE} outgoing edges",
                code="invalid_dag",
                details={"node_id": src, "max_fanout": MAX_FANOUT_PER_NODE},
            )

        adj[src].append(dst)
        in_degree[dst] += 1

    # Kahn's topological sort (deterministic declaration-order tie breaking)
    root_nodes: list[str] = [nid for nid in node_order if in_degree[nid] == 0]
    queue: deque[str] = deque(root_nodes)
    topo_order: list[str] = []

    while queue:
        current = queue.popleft()
        topo_order.append(current)
        for neighbor in adj[current]:
            in_degree[neighbor] -= 1
            if in_degree[neighbor] == 0:
                queue.append(neighbor)

    if len(topo_order) != len(node_order):
        cyclic_nodes = [nid for nid in node_order if in_degree[nid] > 0]
        raise WorkflowSchemaError(
            f"Cycle detected in workflow DAG involving nodes: {', '.join(cyclic_nodes)}",
            code="cycle_detected",
            details={"cyclic_nodes": cyclic_nodes},
        )

    # Require a 'trigger' start node for workflow DAGs (terminal/routing/gate
    # nodes or multi-node/connected graphs cannot execute without an entry trigger).
    _non_start_node_types = frozenset({"sink", "join", "condition", "switch", "approval"})
    has_trigger_start = any(node_types[nid] == "trigger" for nid in root_nodes)
    if not has_trigger_start:
        invalid_roots = [nid for nid in root_nodes if node_types[nid] in _non_start_node_types]
        if invalid_roots or len(edges) > 0 or len(node_order) > 1:
            raise WorkflowSchemaError(
                "DAG must contain at least one 'trigger' start node",
                code="invalid_dag",
                details={
                    "missing_start_trigger": True,
                    "root_nodes": root_nodes,
                },
            )

    return topo_order


# ---------------------------------------------------------------------------
# Concrete Step Input Validation (Draft 2020-12 + Deterministic Fallback)
# ---------------------------------------------------------------------------


def _resolve_local_ref(ref: str, root_schema: dict[str, Any]) -> Any:
    """Resolve an internal JSON Pointer `#/...` within `root_schema`."""
    if ref == "#":
        return root_schema
    if not ref.startswith("#/"):
        raise WorkflowSchemaError(
            f"Unsupported local $ref pointer {ref!r}",
            code="invalid_schema",
        )
    parts = ref[2:].split("/")
    target: Any = root_schema
    for raw_part in parts:
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(target, dict) and part in target:
            target = target[part]
        else:
            raise WorkflowSchemaError(
                f"Unresolvable local $ref pointer {ref!r}",
                code="invalid_schema",
            )
    return target


def _matches_json_type(value: Any, expected_type: str) -> bool:
    if expected_type == "null":
        return value is None
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "integer":
        return _is_int_strict(value)
    if expected_type == "number":
        return _is_number_strict(value)
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "object":
        return isinstance(value, dict)
    return False


def _check_cyclic_local_refs(schema: dict[str, Any], *, field_name: str) -> None:
    """Detect direct or mutual same-value cyclic local ``$ref`` chains."""

    def _walk(
        node: Any,
        *,
        path: str,
        seen_refs: frozenset[str],
        depth: int,
    ) -> None:
        if depth > MAX_SCHEMA_DEPTH + 16:
            raise WorkflowSchemaError(
                f"{field_name} exceeds maximum $ref resolution depth at {path}",
                code="invalid_schema",
                details={"path": path},
            )
        if not isinstance(node, dict):
            return

        for ref_key in ("$ref", "$dynamicRef", "$recursiveRef"):
            if ref_key in node and isinstance(node[ref_key], str):
                ref = node[ref_key].strip()
                if not ref.startswith("#"):
                    continue
                if ref in seen_refs:
                    raise WorkflowSchemaError(
                        f"Cyclic local {ref_key} detected in {field_name} at {path}: {ref!r}",
                        code="invalid_schema",
                        details={"path": path, "ref": ref},
                    )
                try:
                    target = _resolve_local_ref(ref, schema)
                except WorkflowSchemaError:
                    target = None
                if isinstance(target, dict):
                    _walk(
                        target,
                        path=f"{path}->{ref}",
                        seen_refs=seen_refs | {ref},
                        depth=depth + 1,
                    )

        for comb_key in ("allOf", "anyOf", "oneOf"):
            sub_list = node.get(comb_key)
            if isinstance(sub_list, list):
                for idx, sub in enumerate(sub_list):
                    _walk(
                        sub,
                        path=f"{path}.{comb_key}[{idx}]",
                        seen_refs=seen_refs,
                        depth=depth + 1,
                    )

        if isinstance(node.get("not"), dict):
            _walk(
                node["not"],
                path=f"{path}.not",
                seen_refs=seen_refs,
                depth=depth + 1,
            )

        # Child value containers start a fresh same-value cycle set so sibling
        # reuse of shared definitions and nested tree schemas remain valid.
        props = node.get("properties")
        if isinstance(props, dict):
            for prop_name, prop_schema in props.items():
                _walk(
                    prop_schema,
                    path=f"{path}.properties.{prop_name}",
                    seen_refs=frozenset(),
                    depth=depth + 1,
                )

        if isinstance(node.get("additionalProperties"), dict):
            _walk(
                node["additionalProperties"],
                path=f"{path}.additionalProperties",
                seen_refs=frozenset(),
                depth=depth + 1,
            )

        if isinstance(node.get("items"), dict):
            _walk(
                node["items"],
                path=f"{path}.items",
                seen_refs=frozenset(),
                depth=depth + 1,
            )

        for defs_key in ("$defs", "definitions"):
            defs = node.get(defs_key)
            if isinstance(defs, dict):
                for def_name, def_schema in defs.items():
                    def_pointer = f"#/{defs_key}/{def_name}"
                    _walk(
                        def_schema,
                        path=f"{path}.{defs_key}.{def_name}",
                        seen_refs=frozenset({def_pointer}),
                        depth=depth + 1,
                    )

    _walk(schema, path="$", seen_refs=frozenset({"#"}), depth=0)


def _validate_value_fallback(
    schema: Any,
    value: Any,
    *,
    root_schema: dict[str, Any],
    path: str = "$",
    errors: list[str],
    depth: int = 0,
    seen_refs: frozenset[str] = frozenset(),
) -> None:
    if depth > MAX_SCHEMA_DEPTH + 4:
        errors.append(f"{path}: validation nesting depth exceeded")
        return
    if schema is True:
        return
    if schema is False:
        errors.append(f"{path}: value is disallowed by schema")
        return
    if not isinstance(schema, dict):
        return

    if "$ref" in schema:
        ref = str(schema["$ref"]).strip()
        if ref in seen_refs:
            raise WorkflowSchemaError(
                f"Cyclic local $ref detected at {path}: {ref!r}",
                code="invalid_schema",
                details={"path": path, "ref": ref},
            )
        resolved = _resolve_local_ref(ref, root_schema)
        _validate_value_fallback(
            resolved,
            value,
            root_schema=root_schema,
            path=path,
            errors=errors,
            depth=depth + 1,
            seen_refs=seen_refs | {ref},
        )

    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected constant {schema['const']!r}")

    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} is not one of {schema['enum']!r}")

    if "type" in schema:
        expected = schema["type"]
        types_list = [expected] if isinstance(expected, str) else expected
        if not any(_matches_json_type(value, t) for t in types_list):
            errors.append(f"{path}: expected type {expected!r}, got {type(value).__name__}")
            return

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: string length {len(value)} < minLength {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: string length {len(value)} > maxLength {schema['maxLength']}")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            errors.append(f"{path}: string does not match pattern {schema['pattern']!r}")

    if _is_number_strict(value):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} is less than minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} is greater than maximum {schema['maximum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            errors.append(f"{path}: {value} must be > {schema['exclusiveMinimum']}")
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            errors.append(f"{path}: {value} must be < {schema['exclusiveMaximum']}")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: array length {len(value)} < minItems {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: array length {len(value)} > maxItems {schema['maxItems']}")
        if schema.get("uniqueItems"):
            seen_serialized: set[str] = set()
            for item in value:
                key = json.dumps(item, sort_keys=True, ensure_ascii=False)
                if key in seen_serialized:
                    errors.append(f"{path}: array items must be unique")
                    break
                seen_serialized.add(key)
        if "items" in schema:
            item_schema = schema["items"]
            for idx, item in enumerate(value):
                _validate_value_fallback(
                    item_schema,
                    item,
                    root_schema=root_schema,
                    path=f"{path}[{idx}]",
                    errors=errors,
                    depth=depth + 1,
                )

    if isinstance(value, dict):
        if "minProperties" in schema and len(value) < schema["minProperties"]:
            errors.append(
                f"{path}: object has {len(value)} properties < minProperties {schema['minProperties']}"
            )
        if "maxProperties" in schema and len(value) > schema["maxProperties"]:
            errors.append(
                f"{path}: object has {len(value)} properties > maxProperties {schema['maxProperties']}"
            )
        for req_key in schema.get("required", []):
            if req_key not in value:
                errors.append(f"{path}: missing required property {req_key!r}")

        props = schema.get("properties", {})
        add_props = schema.get("additionalProperties", True)
        for k, v in value.items():
            if k in props:
                _validate_value_fallback(
                    props[k],
                    v,
                    root_schema=root_schema,
                    path=f"{path}.{k}",
                    errors=errors,
                    depth=depth + 1,
                )
            elif add_props is False:
                errors.append(f"{path}: unexpected additional property {k!r}")
            elif isinstance(add_props, dict):
                _validate_value_fallback(
                    add_props,
                    v,
                    root_schema=root_schema,
                    path=f"{path}.{k}",
                    errors=errors,
                    depth=depth + 1,
                )

    if "allOf" in schema:
        for sub in schema["allOf"]:
            _validate_value_fallback(
                sub,
                value,
                root_schema=root_schema,
                path=path,
                errors=errors,
                depth=depth + 1,
                seen_refs=seen_refs,
            )

    if "anyOf" in schema:
        matched_any = False
        for sub in schema["anyOf"]:
            sub_errs: list[str] = []
            _validate_value_fallback(
                sub,
                value,
                root_schema=root_schema,
                path=path,
                errors=sub_errs,
                depth=depth + 1,
                seen_refs=seen_refs,
            )
            if not sub_errs:
                matched_any = True
                break
        if not matched_any:
            errors.append(f"{path}: value did not match any schema in anyOf")

    if "oneOf" in schema:
        matches = 0
        for sub in schema["oneOf"]:
            sub_errs = []
            _validate_value_fallback(
                sub,
                value,
                root_schema=root_schema,
                path=path,
                errors=sub_errs,
                depth=depth + 1,
                seen_refs=seen_refs,
            )
            if not sub_errs:
                matches += 1
        if matches != 1:
            errors.append(f"{path}: value must match exactly one schema in oneOf (matched {matches})")

    if "not" in schema:
        sub_errs = []
        _validate_value_fallback(
            schema["not"],
            value,
            root_schema=root_schema,
            path=path,
            errors=sub_errs,
            depth=depth + 1,
            seen_refs=seen_refs,
        )
        if not sub_errs:
            errors.append(f"{path}: value must not match schema in 'not'")


def validate_step_input(schema: dict[str, Any], value: dict[str, Any]) -> None:
    """Validate concrete resolved step input against a capability's `input_schema`.

    Raises ``WorkflowSchemaError(code="invalid_step_input")`` on any schema mismatch,
    or ``invalid_schema`` / ``remote_ref_forbidden`` if ``schema`` itself is unsafe.
    """
    safe_schema = _validate_json_schema(schema, field_name="input_schema")

    if not isinstance(value, dict):
        raise WorkflowSchemaError(
            f"Step input must be a JSON object, got {type(value).__name__}",
            code="invalid_step_input",
        )

    if _HAS_JSONSCHEMA and Draft202012Validator is not None:
        validator = Draft202012Validator(safe_schema)
        try:
            raw_errors = sorted(
                validator.iter_errors(value),
                key=lambda e: (list(e.absolute_path), e.message),
            )
        except RecursionError as exc:
            raise WorkflowSchemaError(
                "Step input schema contains recursive or cyclic references.",
                code="invalid_schema",
            ) from exc
        if raw_errors:
            formatted: list[str] = []
            for err in raw_errors[:10]:
                loc = "$"
                for part in err.absolute_path:
                    if isinstance(part, int):
                        loc += f"[{part}]"
                    else:
                        loc += f".{part}"
                formatted.append(f"{loc}: {err.message}")
            raise WorkflowSchemaError(
                f"Step input validation failed: {'; '.join(formatted)}",
                code="invalid_step_input",
                details={"errors": formatted},
            )
        return

    fallback_errors: list[str] = []
    try:
        _validate_value_fallback(
            safe_schema,
            value,
            root_schema=safe_schema,
            path="$",
            errors=fallback_errors,
            seen_refs=frozenset({"#"}),
        )
    except RecursionError as exc:
        raise WorkflowSchemaError(
            "Step input schema contains recursive or cyclic references.",
            code="invalid_schema",
        ) from exc
    if fallback_errors:
        raise WorkflowSchemaError(
            f"Step input validation failed: {'; '.join(fallback_errors[:10])}",
            code="invalid_step_input",
            details={"errors": fallback_errors[:10]},
        )


# ---------------------------------------------------------------------------
# Built-in Server / AI / Logic / Governance Node Catalog
# ---------------------------------------------------------------------------

_BUILTIN_NODE_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "capability_id": "server.graphify.build_source",
        "version": "1.0.0",
        "title": "Build CodeGraph Source",
        "display_name": "Build CodeGraph Source",
        "description": (
            "Run an asynchronous server-side CodeGraph AST extraction, optional Document Hub "
            "split, and cross-source linking inside PB_PROJECT_WORKSPACE_ROOT."
        ),
        "category": "codegraph",
        "node_type": "server_action",
        "platform_tags": ["server", "codegraph"],
        "risk_level": "low",
        "requires_approval": False,
        "requires_approval_default": False,
        "idempotent": True,
        "max_duration_sec": 1800,
        "builtin": True,
        "input_schema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "required": ["source_id", "root_id", "rel_path"],
            "additionalProperties": False,
            "properties": {
                "source_id": {
                    "type": "string",
                    "pattern": "^[a-z0-9][a-z0-9_-]{0,63}$",
                    "description": "Logical source identifier within the sub-project.",
                },
                "root_id": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 64,
                    "default": "primary",
                },
                "rel_path": {
                    "type": "string",
                    "maxLength": 512,
                    "description": "Relative directory path inside the configured workspace root.",
                },
                "branch": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 128,
                    "default": "main",
                },
                "mode": {
                    "type": "string",
                    "enum": ["full", "delta", "git_dirty"],
                    "default": "full",
                },
                "auto_split_docs": {"type": "boolean", "default": True},
                "auto_link_sources": {"type": "boolean", "default": True},
                "cluster_communities": {"type": "boolean", "default": False},
                "wait_for_completion": {"type": "boolean", "default": True},
            },
        },
        "output_schema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "status": {"type": "string"},
                "nodes_count": {"type": "integer"},
                "edges_count": {"type": "integer"},
                "docs_split_count": {"type": "integer"},
                "docs_ingested_count": {"type": "integer"},
                "cross_links_count": {"type": "integer"},
            },
        },
    },
    {
        "capability_id": "server.kb.hybrid_query",
        "version": "1.0.0",
        "title": "Hybrid Knowledge Base Query",
        "display_name": "Hybrid Knowledge Base Query",
        "description": (
            "Query the project's CodeGraph and HSG memory index with sub-project isolation."
        ),
        "category": "knowledge_base",
        "node_type": "ai_kb",
        "platform_tags": ["server", "kb"],
        "risk_level": "low",
        "requires_approval": False,
        "requires_approval_default": False,
        "idempotent": True,
        "max_duration_sec": 120,
        "builtin": True,
        "input_schema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "required": ["query"],
            "additionalProperties": False,
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 4096},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 50, "default": 8},
                "limit": {"type": "integer", "minimum": 0, "maximum": 50},
                "memory_limit": {"type": "integer", "minimum": 0, "maximum": 50, "default": 10},
                "graph_limit": {"type": "integer", "minimum": 0, "maximum": 50, "default": 10},
                "branch": {"type": "string", "minLength": 1, "maxLength": 128, "default": "main"},
                "source_id": {"type": "string", "minLength": 1, "maxLength": 64},
                "source_ids": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {"type": "string", "minLength": 1, "maxLength": 64},
                },
                "include_docs": {"type": "boolean", "default": True},
                "include_shared_docs": {"type": "boolean", "default": True},
                "include_memories": {"type": "boolean", "default": True},
                "include_graph": {"type": "boolean", "default": True},
                "relation_depth": {"type": "integer", "minimum": 0, "maximum": 3, "default": 1},
                "relation_types": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {"type": "string", "minLength": 1, "maxLength": 64},
                },
            },
        },
        "output_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "results": {"type": "array", "items": {"type": "object"}},
                "total_hits": {"type": "integer"},
                "context_markdown": {"type": "string"},
                "memories_count": {"type": "integer"},
                "graph_matches_count": {"type": "integer"},
                "memories": {"type": "array", "items": {"type": "object"}},
                "graph_matches": {"type": "array", "items": {"type": "object"}},
            },
        },
    },
    {
        "capability_id": "server.ai.summarize",
        "version": "1.0.0",
        "title": "AI Summarize (Local Gateway)",
        "display_name": "AI Summarize (Local Gateway)",
        "description": (
            "Summarize or transform text via the local ODC LLM Gateway with nonce "
            "prompt-injection isolation and output DLP sanitization."
        ),
        "category": "ai",
        "node_type": "ai_kb",
        "platform_tags": ["server", "llm"],
        "risk_level": "low",
        "requires_approval": False,
        "requires_approval_default": False,
        "idempotent": True,
        "max_duration_sec": 180,
        "builtin": True,
        "input_schema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "anyOf": [
                {"required": ["content"]},
                {"required": ["text"]},
                {"required": ["context_markdown"]},
            ],
            "additionalProperties": False,
            "properties": {
                "content": {"type": "string", "minLength": 1, "maxLength": 65536},
                "text": {"type": "string", "minLength": 1, "maxLength": 65536},
                "context_markdown": {"type": "string", "minLength": 1, "maxLength": 65536},
                "instruction": {
                    "type": "string",
                    "maxLength": 2048,
                    "default": "Summarize the key findings clearly and concisely.",
                },
                "prompt": {"type": "string", "maxLength": 2048},
                "output_format": {
                    "type": "string",
                    "enum": ["markdown", "json", "bullet_points"],
                    "default": "markdown",
                },
                "max_tokens": {"type": "integer", "minimum": 64, "maximum": 4096, "default": 1024},
                "max_chars": {"type": "integer", "minimum": 200, "maximum": 32000},
                "max_summary_chars": {"type": "integer", "minimum": 200, "maximum": 32000},
                "language": {
                    "type": "string",
                    "enum": ["vi", "en", "auto"],
                    "default": "auto",
                },
                "untrusted_source": {"type": "boolean", "default": True},
            },
        },
        "output_schema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "model": {"type": "string"},
                "model_used": {"type": "string"},
                "provider_used": {"type": "string"},
                "sanitized": {"type": "boolean"},
                "prompt_injection_stripped": {"type": "boolean"},
            },
        },
    },
    {
        "capability_id": "server.doc.ingest",
        "version": "1.0.0",
        "title": "Ingest Document to Hub",
        "display_name": "Ingest Document to Hub",
        "description": (
            "Version and ingest sanitized Markdown, plain text, or JSON output into the "
            "sub-project Document Hub."
        ),
        "category": "documents",
        "node_type": "server_action",
        "platform_tags": ["server", "docs"],
        "risk_level": "medium",
        "requires_approval": False,
        "requires_approval_default": False,
        "idempotent": True,
        "max_duration_sec": 120,
        "builtin": True,
        "input_schema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "required": ["doc_key", "title"],
            "anyOf": [
                {"required": ["content"]},
                {"required": ["markdown_content"]},
                {"required": ["markdown"]},
                {"required": ["body"]},
            ],
            "additionalProperties": False,
            "properties": {
                "doc_key": {"type": "string", "minLength": 1, "maxLength": 256},
                "title": {"type": "string", "minLength": 1, "maxLength": 256},
                "content": {"type": "string", "minLength": 1, "maxLength": 262144},
                "markdown_content": {"type": "string", "minLength": 1, "maxLength": 262144},
                "markdown": {"type": "string", "minLength": 1, "maxLength": 262144},
                "body": {"type": "string", "minLength": 1, "maxLength": 262144},
                "filename": {"type": "string", "minLength": 1, "maxLength": 128},
                "branch": {"type": "string", "minLength": 1, "maxLength": 128, "default": "main"},
                "source_id": {"type": "string", "minLength": 1, "maxLength": 64},
                "scope": {"type": "string", "maxLength": 32},
                "doc_role": {"type": "string", "maxLength": 64},
                "folder_path": {"type": "string", "maxLength": 256},
                "language": {"type": "string", "maxLength": 16},
                "initial_status": {"type": "string", "maxLength": 32},
                "change_summary": {"type": "string", "maxLength": 500},
                "content_format": {
                    "type": "string",
                    "enum": ["markdown", "text", "json"],
                    "default": "markdown",
                },
                "category": {"type": "string", "maxLength": 64, "default": "workflow_output"},
                "tags": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {"type": "string", "minLength": 1, "maxLength": 64},
                },
            },
        },
        "output_schema": {
            "type": "object",
            "properties": {
                "doc_id": {"type": "string"},
                "doc_key": {"type": "string"},
                "version": {"type": ["string", "integer"]},
                "title": {"type": "string"},
                "status": {"type": "string"},
            },
        },
    },
    {
        "capability_id": "logic.condition",
        "version": "1.0.0",
        "title": "Condition Branch (If)",
        "display_name": "Condition Branch (If)",
        "description": (
            "Evaluate a safe non-eval boolean expression and route execution down matching edges."
        ),
        "category": "logic",
        "node_type": "condition",
        "platform_tags": ["server", "logic"],
        "risk_level": "low",
        "requires_approval": False,
        "requires_approval_default": False,
        "idempotent": True,
        "max_duration_sec": 30,
        "builtin": True,
        "input_schema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "required": ["expression"],
            "additionalProperties": False,
            "properties": {
                "expression": {"type": "string", "minLength": 1, "maxLength": 512},
                "true_branch": {"type": "string", "maxLength": 64, "default": "true"},
                "false_branch": {"type": "string", "maxLength": 64, "default": "false"},
            },
        },
        "output_schema": {
            "type": "object",
            "properties": {
                "matched": {"type": "boolean"},
                "branch": {"type": "string"},
            },
        },
    },
    {
        "capability_id": "logic.parallel",
        "version": "1.0.0",
        "title": "Parallel Fan-Out",
        "display_name": "Parallel Fan-Out",
        "description": "Fan out downstream branches concurrently up to MAX_FANOUT_PER_NODE (16).",
        "category": "logic",
        "node_type": "parallel",
        "platform_tags": ["server", "logic"],
        "risk_level": "low",
        "requires_approval": False,
        "requires_approval_default": False,
        "idempotent": True,
        "max_duration_sec": 30,
        "builtin": True,
        "input_schema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "max_concurrency": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_FANOUT_PER_NODE,
                    "default": 4,
                },
                "fail_fast": {"type": "boolean", "default": False},
            },
        },
        "output_schema": {
            "type": "object",
            "properties": {
                "branches_started": {"type": "integer"},
            },
        },
    },
    {
        "capability_id": "logic.join",
        "version": "1.0.0",
        "title": "Parallel Join (Merge)",
        "display_name": "Parallel Join (Merge)",
        "description": "Synchronize upstream branches using 'all' or 'any' join semantics.",
        "category": "logic",
        "node_type": "join",
        "platform_tags": ["server", "logic"],
        "risk_level": "low",
        "requires_approval": False,
        "requires_approval_default": False,
        "idempotent": True,
        "max_duration_sec": 30,
        "builtin": True,
        "input_schema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "join_policy": {
                    "type": "string",
                    "enum": ["all", "any"],
                    "default": "all",
                },
                "fail_on_branch_error": {"type": "boolean", "default": True},
            },
        },
        "output_schema": {
            "type": "object",
            "properties": {
                "completed_branches": {"type": "array", "items": {"type": "string"}},
                "merged": {"type": "object"},
            },
        },
    },
    {
        "capability_id": "gate.human_approval",
        "version": "1.0.0",
        "title": "Human Approval Gate",
        "display_name": "Human Approval Gate",
        "description": (
            "Pause workflow execution in waiting_approval until an authorized Admin or PM "
            "explicitly approves or rejects continuation."
        ),
        "category": "governance",
        "node_type": "approval",
        "platform_tags": ["server", "governance"],
        "risk_level": "high",
        "requires_approval": True,
        "requires_approval_default": True,
        "idempotent": True,
        "max_duration_sec": 3600,
        "builtin": True,
        "input_schema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "required": ["summary"],
            "additionalProperties": False,
            "properties": {
                "summary": {"type": "string", "minLength": 1, "maxLength": 2048},
                "expires_in_hours": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 168,
                    "default": 24,
                },
                "require_two_person": {"type": "boolean", "default": False},
                "approver_roles": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 4,
                    "items": {"type": "string", "enum": ["admin", "pm"]},
                    "default": ["admin", "pm"],
                },
            },
        },
        "output_schema": {
            "type": "object",
            "properties": {
                "approval_id": {"type": "string"},
                "decision": {"type": "string", "enum": ["approved", "rejected", "expired"]},
                "decided_by": {"type": "string"},
                "decision_note": {"type": "string"},
            },
        },
    },
)


def get_builtin_node_catalog() -> list[dict[str, Any]]:
    """Return deep copies of all built-in server, AI/KB, logic, and governance node descriptors."""
    return [copy.deepcopy(item) for item in _BUILTIN_NODE_CATALOG]


# ---------------------------------------------------------------------------
# Default Project Workflow Templates
# ---------------------------------------------------------------------------

_DEFAULT_WORKFLOW_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "template_id": "tpl_codegraph_kb_refresh",
        "slug": "codegraph-kb-refresh",
        "name": "CodeGraph Rebuild & KB Summary",
        "description": (
            "Rebuild a server-side repository CodeGraph, query key architecture changes, "
            "summarize via the local AI Gateway, and publish a versioned Document Hub report."
        ),
        "category": "codegraph",
        "is_template": True,
        "input_schema": {
            "type": "object",
            "required": ["source_id", "rel_path"],
            "properties": {
                "source_id": {"type": "string", "pattern": "^[a-z0-9][a-z0-9_-]{0,63}$"},
                "root_id": {"type": "string", "default": "primary"},
                "rel_path": {"type": "string", "maxLength": 512},
                "branch": {"type": "string", "default": "main"},
                "query": {"type": "string", "default": "Summarize core services and recent changes"},
            },
        },
        "dag": {
            "nodes": [
                {"node_id": "start", "node_type": "trigger", "label": "Manual / MCP Trigger"},
                {
                    "node_id": "build_graph",
                    "node_type": "server_action",
                    "capability_id": "server.graphify.build_source",
                    "label": "Build CodeGraph Source",
                    "input": {
                        "source_id": "{{trigger.input.source_id}}",
                        "root_id": "{{trigger.input.root_id}}",
                        "rel_path": "{{trigger.input.rel_path}}",
                        "branch": "{{trigger.input.branch}}",
                        "mode": "full",
                        "auto_split_docs": True,
                        "auto_link_sources": True,
                    },
                },
                {
                    "node_id": "query_kb",
                    "node_type": "ai_kb",
                    "capability_id": "server.kb.hybrid_query",
                    "label": "Hybrid KB Query",
                    "input": {
                        "query": "{{trigger.input.query}}",
                        "branch": "{{trigger.input.branch}}",
                        "top_k": 10,
                    },
                },
                {
                    "node_id": "summarize",
                    "node_type": "ai_kb",
                    "capability_id": "server.ai.summarize",
                    "label": "Summarize Changes",
                    "input": {
                        "content": "{{steps.query_kb.output.context_markdown}}",
                        "output_format": "markdown",
                    },
                },
                {
                    "node_id": "publish_doc",
                    "node_type": "server_action",
                    "capability_id": "server.doc.ingest",
                    "label": "Publish Summary to Doc Hub",
                    "input": {
                        "doc_key": "workflow/codegraph-summary-{{trigger.input.source_id}}.md",
                        "title": "CodeGraph Summary: {{trigger.input.source_id}}",
                        "content": "{{steps.summarize.output.summary}}",
                        "content_format": "markdown",
                    },
                },
                {"node_id": "finish", "node_type": "sink", "label": "Done"},
            ],
            "edges": [
                {"from": "start", "to": "build_graph"},
                {"from": "build_graph", "to": "query_kb"},
                {"from": "query_kb", "to": "summarize"},
                {"from": "summarize", "to": "publish_doc"},
                {"from": "publish_doc", "to": "finish"},
            ],
        },
    },
    {
        "template_id": "tpl_web_ae_extract_to_hub",
        "slug": "web-ae-extract-to-hub",
        "name": "Web AE Extract -> AI Summary -> Document Hub",
        "description": (
            "Delegate a read-only Web AE browser extraction to an approved Windows pb_runner "
            "client, sanitize & summarize the extracted content, and archive it to Document Hub."
        ),
        "category": "browser_automation",
        "is_template": True,
        "input_schema": {
            "type": "object",
            "required": ["target_url", "doc_key"],
            "properties": {
                "target_url": {"type": "string", "minLength": 8, "maxLength": 1024},
                "doc_key": {"type": "string", "minLength": 1, "maxLength": 256},
                "selector": {"type": "string", "default": "main", "maxLength": 512},
            },
        },
        "dag": {
            "nodes": [
                {"node_id": "start", "node_type": "trigger", "label": "Trigger"},
                {
                    "node_id": "extract_web_ae",
                    "node_type": "client_action",
                    "capability_id": "web_ae.open_and_execute",
                    "label": "Windows Web AE Extract",
                    "input": {
                        "target_url": "{{trigger.input.target_url}}",
                        "auth_mode": "existing_profile",
                        "profile_strategy": "dedicated_automation_profile",
                        "capture_screenshot": True,
                        "actions": [
                            {"op": "goto", "value": "{{trigger.input.target_url}}"},
                            {"op": "extract_text", "selector": "{{trigger.input.selector}}"},
                            {"op": "screenshot"},
                        ],
                    },
                },
                {
                    "node_id": "has_content",
                    "node_type": "condition",
                    "capability_id": "logic.condition",
                    "label": "Check Extracted Content",
                    "input": {
                        "expression": "steps.extract_web_ae.status == 'done'",
                    },
                },
                {
                    "node_id": "summarize_ae",
                    "node_type": "ai_kb",
                    "capability_id": "server.ai.summarize",
                    "label": "AI Summarize Extracted Page",
                    "input": {
                        "content": "{{steps.extract_web_ae.output.extracted}}",
                        "untrusted_source": True,
                        "output_format": "markdown",
                    },
                },
                {
                    "node_id": "save_doc",
                    "node_type": "server_action",
                    "capability_id": "server.doc.ingest",
                    "label": "Save Report to Doc Hub",
                    "input": {
                        "doc_key": "{{trigger.input.doc_key}}",
                        "title": "Web AE Report",
                        "content": "{{steps.summarize_ae.output.summary}}",
                        "content_format": "markdown",
                    },
                },
                {"node_id": "finish", "node_type": "sink", "label": "Done"},
            ],
            "edges": [
                {"from": "start", "to": "extract_web_ae"},
                {"from": "extract_web_ae", "to": "has_content"},
                {"from": "has_content", "to": "summarize_ae", "condition": "true"},
                {"from": "summarize_ae", "to": "save_doc"},
                {"from": "save_doc", "to": "finish"},
                {"from": "has_content", "to": "finish", "condition": "false"},
            ],
        },
    },
    {
        "template_id": "tpl_high_risk_gated_action",
        "slug": "high-risk-gated-action",
        "name": "High-Risk Client Action with Human Approval Gate",
        "description": (
            "Require explicit Admin/PM approval via gate.human_approval before dispatching "
            "a high-impact Web AE mutation to a Windows pb_runner client."
        ),
        "category": "governance",
        "is_template": True,
        "input_schema": {
            "type": "object",
            "required": ["target_url", "approval_summary"],
            "properties": {
                "target_url": {"type": "string", "minLength": 8, "maxLength": 1024},
                "approval_summary": {"type": "string", "minLength": 1, "maxLength": 2048},
            },
        },
        "dag": {
            "nodes": [
                {"node_id": "start", "node_type": "trigger", "label": "Trigger"},
                {
                    "node_id": "pm_approval",
                    "node_type": "approval",
                    "capability_id": "gate.human_approval",
                    "label": "PM / Admin Approval Gate",
                    "input": {
                        "summary": "{{trigger.input.approval_summary}}",
                        "expires_in_hours": 24,
                        "require_two_person": True,
                    },
                },
                {
                    "node_id": "run_web_ae",
                    "node_type": "client_action",
                    "capability_id": "web_ae.open_and_execute",
                    "label": "Execute Approved Web AE Task",
                    "input": {
                        "target_url": "{{trigger.input.target_url}}",
                        "auth_mode": "existing_profile",
                        "capture_screenshot": True,
                        "actions": [{"op": "screenshot"}],
                    },
                },
                {"node_id": "finish", "node_type": "sink", "label": "Done"},
            ],
            "edges": [
                {"from": "start", "to": "pm_approval"},
                {"from": "pm_approval", "to": "run_web_ae"},
                {"from": "run_web_ae", "to": "finish"},
            ],
        },
    },
)


def get_default_workflow_templates() -> list[dict[str, Any]]:
    """Return deep copies of default project workflow templates (all pre-validated DAGs)."""
    return [copy.deepcopy(tpl) for tpl in _DEFAULT_WORKFLOW_TEMPLATES]


__all__ = [
    "BUILTIN_SERVER_CAPABILITY_ID_RE",
    "CAPABILITY_ID_RE",
    "CATEGORY_RE",
    "MAX_CAPABILITY_SCHEMA_BYTES",
    "MAX_DAG_EDGES",
    "MAX_DAG_NODES",
    "MAX_FANOUT_PER_NODE",
    "MAX_LOOP_ITERATIONS",
    "MAX_SCHEMA_DEPTH",
    "NODE_ID_RE",
    "SEMVER_RE",
    "VALID_NODE_TYPES",
    "VALID_RISK_LEVELS",
    "WorkflowSchemaError",
    "get_builtin_node_catalog",
    "get_default_workflow_templates",
    "validate_capability_descriptor",
    "validate_dag_definition",
    "validate_step_input",
]
