# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
import sys
import os
import asyncio
import inspect
import json
import sqlite3
import traceback
import datetime
import fnmatch
import logging
import re
import urllib.parse
from typing import Optional, List, Dict, Any, Union, Tuple
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

logger = logging.getLogger("mcp")

from ..main import Memory
from ..core.config import env
from ..temporal_graph.store import insert_fact
from ..temporal_graph.query import query_facts_at_time
from ..ops.dynamics import applyRetrievalTraceReinforcementToMemory
from ..core.db import db

# Create FastMCP server instance
from mcp.server.transport_security import TransportSecuritySettings

mcp_server = FastMCP(
    "projectbrain-mcp",
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=False
    )
)
mem = Memory()

import contextvars
from pathlib import Path

# ContextVar to store project/user ID and role for the current request context (e.g. from query params/auth middleware)
mcp_request_project_id = contextvars.ContextVar("mcp_request_project_id", default=None)
mcp_request_role = contextvars.ContextVar("mcp_request_role", default=None)

def _json_default(obj: Any) -> Any:
    """Serialize non-JSON-native values (e.g. PostgreSQL datetime/date/Decimal/UUID/set)."""
    if isinstance(obj, (datetime.datetime, datetime.date, datetime.time)):
        return obj.isoformat()
    if isinstance(obj, (set, frozenset)):
        return sorted(obj, key=lambda x: str(x))
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    return str(obj)


_MCP_COMPACT_HINT = (
    "Compact MCP output applied; narrow query or pass source_id/limit for details."
)
_MCP_DROP_NOISY_KEYS = frozenset({
    "embedding",
    "embeddings",
    "vector",
    "vectors",
    "dense_vector",
    "sparse_vector",
    "raw_embedding",
})
_MCP_PRESERVE_KEYS = frozenset({
    "id",
    "label",
    "name",
    "qualified_name",
    "file_path",
    "source_file",
    "line",
    "line_start",
    "line_end",
    "start_line",
    "end_line",
    "col",
    "kind",
    "type",
    "file_type",
    "language",
    "source_id",
    "src_source_id",
    "dst_source_id",
    "score",
    "relation",
    "relation_type",
    "caller",
    "callee",
    "source",
    "target",
    "status",
    "branch",
    "project_id",
    "scope",
    "via_relation",
    "via_contract",
    "doc_key",
    "contract_key",
    "hop",
})
_MCP_TOP_LONG_TEXT_KEYS = frozenset({
    "context_markdown",
    "graph_summary",
})


def _mcp_max_response_chars() -> int:
    """Read env-configured compact MCP JSON character budget (default 10000, clamped 2000..100000)."""
    raw = os.getenv("PB_MCP_MAX_RESPONSE_CHARS") or os.getenv("OM_MCP_MAX_RESPONSE_CHARS") or "10000"
    try:
        val = int(str(raw).strip())
    except (TypeError, ValueError):
        val = 10000
    return max(2000, min(100000, val))


def _truncate_str(value: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    if limit <= 3:
        return value[:limit]
    return value[: limit - 3] + "..."


def _diversify_items_by_source_id(
    items: Union[List[Any], Tuple[Any, ...]],
    limit: int,
) -> List[Any]:
    """Select up to ``limit`` items via deterministic round-robin across ``source_id``."""
    if limit <= 0:
        return []
    if len(items) <= limit:
        return list(items)
    if not all(isinstance(it, dict) for it in items):
        return list(items[:limit])

    buckets: Dict[str, List[Any]] = {}
    has_source_id = False
    for it in items:
        raw_src = it.get("source_id")
        if not raw_src and isinstance(it.get("metadata"), dict):
            raw_src = it["metadata"].get("source_id")
        src = str(raw_src or "").strip()
        if src:
            has_source_id = True
        buckets.setdefault(src, []).append(it)

    if not has_source_id or len(buckets) <= 1:
        return list(items[:limit])

    selected: List[Any] = []
    source_keys = list(buckets.keys())
    idx = 0
    while len(selected) < limit:
        added = False
        for sk in source_keys:
            bucket = buckets[sk]
            if idx < len(bucket):
                selected.append(bucket[idx])
                added = True
                if len(selected) >= limit:
                    break
        if not added:
            break
        idx += 1
    return selected


def _compact_mcp_payload(
    data: Any,
    *,
    max_chars: Optional[int] = None,
    max_items_per_list: int = 25,
) -> str:
    """Serialize MCP tool output as compact, strictly valid JSON within ``max_chars``."""
    budget = _mcp_max_response_chars() if max_chars is None else max(256, int(max_chars))
    base_items = max(1, int(max_items_per_list))

    def _compact_node(
        obj: Any,
        *,
        depth: int,
        items_cap: int,
        str_cap: int,
        top_str_cap: int,
        max_depth: int,
        trim_preserve_strs: bool,
        truncated_flag: List[bool],
        key_hint: Optional[str] = None,
    ) -> Any:
        if isinstance(obj, (datetime.datetime, datetime.date, datetime.time)):
            return obj.isoformat()
        if isinstance(obj, bytes):
            return _truncate_str(obj.decode("utf-8", errors="replace"), str_cap)
        if isinstance(obj, (set, frozenset)):
            ordered = sorted(obj, key=lambda x: str(x))
            return _compact_node(
                ordered,
                depth=depth,
                items_cap=items_cap,
                str_cap=str_cap,
                top_str_cap=top_str_cap,
                max_depth=max_depth,
                trim_preserve_strs=trim_preserve_strs,
                truncated_flag=truncated_flag,
                key_hint=key_hint,
            )
        if isinstance(obj, str):
            if key_hint in _MCP_TOP_LONG_TEXT_KEYS and depth <= 1:
                eff_cap = top_str_cap
            elif key_hint in _MCP_PRESERVE_KEYS and not trim_preserve_strs:
                return obj
            else:
                eff_cap = str_cap
            if len(obj) > eff_cap:
                truncated_flag[0] = True
                return _truncate_str(obj, eff_cap)
            return obj
        if obj is None or isinstance(obj, (bool, int, float)):
            return obj
        if isinstance(obj, (list, tuple)):
            if depth >= max_depth and len(obj) > 0:
                truncated_flag[0] = True
                return []
            if len(obj) > items_cap:
                truncated_flag[0] = True
                sliced = _diversify_items_by_source_id(obj, items_cap)
            else:
                sliced = list(obj)
            return [
                _compact_node(
                    item,
                    depth=depth + 1,
                    items_cap=items_cap,
                    str_cap=str_cap,
                    top_str_cap=top_str_cap,
                    max_depth=max_depth,
                    trim_preserve_strs=trim_preserve_strs,
                    truncated_flag=truncated_flag,
                )
                for item in sliced
            ]
        if isinstance(obj, dict):
            if depth >= max_depth:
                slim: Dict[str, Any] = {}
                for k, v in obj.items():
                    ks = str(k)
                    if ks.lower() in _MCP_DROP_NOISY_KEYS:
                        continue
                    if ks in _MCP_PRESERVE_KEYS and (v is None or isinstance(v, (bool, int, float, str))):
                        slim[ks] = _compact_node(
                            v,
                            depth=depth + 1,
                            items_cap=items_cap,
                            str_cap=str_cap,
                            top_str_cap=top_str_cap,
                            max_depth=max_depth,
                            trim_preserve_strs=trim_preserve_strs,
                            truncated_flag=truncated_flag,
                            key_hint=ks,
                        )
                if len(slim) < len(obj):
                    truncated_flag[0] = True
                return slim

            out: Dict[str, Any] = {}
            totals_to_set: Dict[str, int] = {}
            local_truncated = False

            for k, v in obj.items():
                ks = str(k)
                if ks.lower() in _MCP_DROP_NOISY_KEYS:
                    continue

                if isinstance(v, (list, tuple, set, frozenset)):
                    orig_len = len(v)
                    if orig_len == 0:
                        if depth == 0 or ks in _MCP_PRESERVE_KEYS:
                            out[ks] = []
                        continue
                    sub_truncated = [False]
                    compacted_list = _compact_node(
                        v,
                        depth=depth + 1,
                        items_cap=items_cap,
                        str_cap=str_cap,
                        top_str_cap=top_str_cap,
                        max_depth=max_depth,
                        trim_preserve_strs=trim_preserve_strs,
                        truncated_flag=sub_truncated,
                        key_hint=ks,
                    )
                    out[ks] = compacted_list
                    if orig_len > len(compacted_list):
                        local_truncated = True
                        truncated_flag[0] = True
                        total_key = f"total_{ks}"
                        existing_total = obj.get(total_key)
                        if (
                            isinstance(existing_total, int)
                            and not isinstance(existing_total, bool)
                            and existing_total >= orig_len
                        ):
                            totals_to_set[total_key] = existing_total
                        else:
                            totals_to_set[total_key] = orig_len
                    elif sub_truncated[0]:
                        truncated_flag[0] = True
                    continue

                compacted_val = _compact_node(
                    v,
                    depth=depth + 1,
                    items_cap=items_cap,
                    str_cap=str_cap,
                    top_str_cap=top_str_cap,
                    max_depth=max_depth,
                    trim_preserve_strs=trim_preserve_strs,
                    truncated_flag=truncated_flag,
                    key_hint=ks,
                )
                if depth > 0 and ks not in _MCP_PRESERVE_KEYS:
                    if compacted_val is None or compacted_val == "" or compacted_val == [] or compacted_val == {}:
                        continue
                out[ks] = compacted_val

            for tk, tv in totals_to_set.items():
                out[tk] = tv
            if local_truncated:
                out["truncated"] = True
                out["hint"] = _MCP_COMPACT_HINT
            return out

        return _json_default(obj)

    def _build_pass(
        items_cap: int,
        str_cap: int,
        top_str_cap: int,
        max_depth: int,
        trim_preserve_strs: bool,
    ) -> Any:
        truncated_flag = [False]
        if isinstance(data, (list, tuple)):
            orig_len = len(data)
            compacted = _compact_node(
                data,
                depth=0,
                items_cap=items_cap,
                str_cap=str_cap,
                top_str_cap=top_str_cap,
                max_depth=max_depth,
                trim_preserve_strs=trim_preserve_strs,
                truncated_flag=truncated_flag,
            )
            if orig_len > len(compacted):
                return {
                    "items": compacted,
                    "total_items": orig_len,
                    "truncated": True,
                    "hint": _MCP_COMPACT_HINT,
                }
            return compacted

        compacted = _compact_node(
            data,
            depth=0,
            items_cap=items_cap,
            str_cap=str_cap,
            top_str_cap=top_str_cap,
            max_depth=max_depth,
            trim_preserve_strs=trim_preserve_strs,
            truncated_flag=truncated_flag,
        )
        if isinstance(compacted, dict) and truncated_flag[0]:
            compacted["truncated"] = True
            compacted.setdefault("hint", _MCP_COMPACT_HINT)
        return compacted

    schedule: List[Tuple[int, int, int, int, bool]] = [
        (base_items, 280, 1200, 6, False),
        (min(base_items, 15), 280, 800, 5, False),
        (min(base_items, 10), 160, 500, 4, False),
        (min(base_items, 6), 100, 300, 3, False),
        (min(base_items, 3), 80, 200, 3, True),
        (1, 60, 120, 2, True),
        (0, 40, 80, 2, True),
    ]

    for idx, (items_cap, str_cap, top_str_cap, max_depth, trim_preserve_strs) in enumerate(schedule):
        candidate = _build_pass(items_cap, str_cap, top_str_cap, max_depth, trim_preserve_strs)
        if idx == 0:
            pretty = json.dumps(candidate, default=_json_default, indent=2, ensure_ascii=False)
            if len(pretty) <= budget:
                return pretty
        compact = json.dumps(
            candidate, default=_json_default, separators=(",", ":"), ensure_ascii=False
        )
        if len(compact) <= budget:
            return compact

    # Ultra-last-resort valid JSON summary preserving exact counts and scalar identifiers.
    summary: Dict[str, Any] = {"truncated": True, "hint": _MCP_COMPACT_HINT}
    if isinstance(data, dict):
        for k in ("status", "project_id", "branch", "source_id", "query", "target", "nodes_count", "edges_count"):
            if k in data and not isinstance(data[k], (dict, list, tuple, set, frozenset)):
                val = (
                    _json_default(data[k])
                    if not isinstance(data[k], (bool, int, float, str, type(None)))
                    else data[k]
                )
                summary[k] = _truncate_str(val, 120) if isinstance(val, str) else val
        for k, v in data.items():
            ks = str(k)
            if isinstance(v, (list, tuple, set, frozenset)):
                summary[f"total_{ks}"] = len(v)
            elif ks.startswith("total_") and isinstance(v, int) and not isinstance(v, bool):
                summary[ks] = v
    elif isinstance(data, (list, tuple, set, frozenset)):
        summary["total_items"] = len(data)
    out = json.dumps(summary, default=_json_default, separators=(",", ":"), ensure_ascii=False)
    if len(out) <= budget:
        return out

    minimal: Dict[str, Any] = {"truncated": True, "hint": _truncate_str(_MCP_COMPACT_HINT, 80)}
    for k, v in summary.items():
        if k in minimal:
            continue
        trial = dict(minimal)
        trial[k] = v
        encoded = json.dumps(trial, default=_json_default, separators=(",", ":"), ensure_ascii=False)
        if len(encoded) > budget:
            break
        minimal = trial
    return json.dumps(minimal, default=_json_default, separators=(",", ":"), ensure_ascii=False)


def _resolve_mcp_project_root_branch(project_id: str) -> str:
    """Resolve canonical root branch via TenantManager API, master_projects, or env."""
    try:
        from ..core.tenant_manager import _effective_root_branch, tenant_manager

        if not is_pb_remote_mode():
            get_root_fn = getattr(tenant_manager, "get_project_root_branch", None)
            if callable(get_root_fn):
                rb = get_root_fn(project_id)
                if rb and str(rb).strip():
                    return str(rb).strip()
            if tenant_manager._master_table_exists("master_projects"):
                row = tenant_manager._master_fetchone(
                    "SELECT root_branch FROM master_projects WHERE project_id = ?",
                    (project_id,),
                )
                if row and row.get("root_branch"):
                    return str(row["root_branch"]).strip() or _effective_root_branch()
        return _effective_root_branch()
    except Exception:
        return "main"


def resolve_mcp_user_id(user_id: str = None) -> str:
    # 1. Check if user_id is explicitly passed in the tool call arguments
    explicit_uid = user_id.strip() if isinstance(user_id, str) else user_id
    uid = explicit_uid
    used_local_fallback = False
    
    # 2. Check ContextVar (set by FastAPI middleware for the current HTTP/SSE request)
    if not uid:
        ctx_uid = mcp_request_project_id.get()
        uid = ctx_uid.strip() if isinstance(ctx_uid, str) else ctx_uid
        
    # 3. Check environment variables
    if not uid:
        uid = os.getenv("PB_DEFAULT_USER_ID") or os.getenv("OM_DEFAULT_USER_ID") or os.getenv("PB_USER_ID") or os.getenv("OM_USER_ID")
        if uid:
            used_local_fallback = True
        
    # 4. Check active project state (set by dashboard)
    if not uid:
        uid = env.active_project
        if uid:
            used_local_fallback = True
        
    # 5. Detect project name dynamically from directory configuration or CWD
    if not uid:
        from ..core.config import detect_project_name
        uid = detect_project_name()
        if uid:
            used_local_fallback = True

    # 6. Append active git branch from CWD only for local env/CWD defaults,
    #    never leaking the server's checkout branch onto explicit or request-scoped tenant IDs.
    if used_local_fallback and uid and uid not in ["default", "anonymous", "all", "postgres", "admin", "collaborator"]:
        if ":" not in uid:
            try:
                import shutil
                import subprocess
                cwd = Path.cwd()
                has_git = False
                for parent in [cwd] + list(cwd.parents):
                    if (parent / ".git").exists():
                        has_git = True
                        break
                git_bin = shutil.which("git")
                if git_bin and has_git:
                    # Run git command from CWD to get active branch
                    res_git = subprocess.run([git_bin, "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=5)
                    if res_git.returncode == 0:
                        branch = res_git.stdout.strip()
                        if branch and branch != "HEAD":
                            uid = f"{uid}:{branch}"
            except Exception:
                pass
                
    return uid or "default"
def check_read_only() -> bool:
    return os.getenv("PB_READ_ONLY", "false").lower() in ("true", "1", "yes") or os.getenv("OM_READ_ONLY", "false").lower() in ("true", "1", "yes")


def _filter_supported_kwargs(fn: Any, candidate_kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Return subset of `candidate_kwargs` accepted by `fn` (safe across gradual Wave 3A rollout)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(candidate_kwargs)
    return {k: v for k, v in candidate_kwargs.items() if k in params}


def _resolve_project_source_branch(
    project_id: Optional[str],
    source_id: Optional[str] = None,
    branch: Optional[str] = None,
    scope: Optional[str] = None,
) -> Tuple[str, Optional[str], str]:
    """Resolve `(base_project_id, effective_source_id, target_branch)` from MCP inputs."""
    from ..core.tenant_manager import parse_tenant_spec

    raw_src = str(source_id).strip() if isinstance(source_id, str) and source_id.strip() else None
    resolved = resolve_mcp_user_id(project_id)
    clean_branch = str(branch).strip() if isinstance(branch, str) and str(branch).strip() else None
    parsed_base, _, _ = parse_tenant_spec(
        resolved,
        default_branch=clean_branch or "main",
        default_source=raw_src,
    )
    default_br = (
        _resolve_mcp_project_root_branch(parsed_base)
        if clean_branch is None
        else clean_branch
    )
    proj, parsed_src, parsed_br = parse_tenant_spec(
        resolved,
        default_branch=default_br,
        default_source=raw_src,
    )
    if raw_src is not None and "@" not in str(resolved or ""):
        eff_src: Optional[str] = raw_src
    else:
        eff_src = parsed_src

    if eff_src == "__default__":
        eff_src = None

    clean_scope = str(scope or "").strip()
    if clean_scope == "project_shared" and eff_src is None:
        eff_src = "__shared__"

    if ":" in str(resolved or "") and (clean_branch is None or clean_branch == "main"):
        eff_branch = parsed_br or default_br
    else:
        eff_branch = clean_branch or default_br
    return proj, eff_src, eff_branch


def _resolve_dms_mcp_target(
    project_id: Optional[str],
    branch: Optional[str] = None,
    source_id: Optional[str] = None,
    *,
    default_branch: Optional[str] = "main",
) -> Tuple[str, Optional[str], Optional[str]]:
    """Resolve `(project_id, source_id, branch)` using `parse_tenant_spec`."""
    from ..core.tenant_manager import parse_tenant_spec

    raw_proj = (
        project_id.strip()
        if isinstance(project_id, str) and project_id.strip()
        else resolve_mcp_user_id(project_id)
    )
    raw_src = source_id.strip() if isinstance(source_id, str) and source_id.strip() else None
    has_branch_in_spec = ":" in raw_proj
    fallback_br = (branch.strip() if isinstance(branch, str) and branch.strip() else None) or (
        default_branch or "main"
    )
    target_proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_proj,
        default_branch=fallback_br,
        default_source=raw_src,
    )
    if raw_src is not None and "@" not in raw_proj:
        eff_source = raw_src
    else:
        eff_source = parsed_src

    if branch is not None and str(branch).strip():
        eff_branch: Optional[str] = str(branch).strip()
    elif has_branch_in_spec:
        eff_branch = parsed_br
    else:
        eff_branch = default_branch
    return target_proj, eff_source, eff_branch


def _build_mcp_account_from_ctx(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Enrich ContextVar auth context with DB ``allowed_tools`` / ``role_preset`` (never widening)."""
    account = dict(ctx)
    username = str(account.get("username") or "").strip()
    if not username:
        return account
    if account.get("allowed_tools") is not None and account.get("role_preset") is not None:
        return account
    try:
        from ..gateway.db_tx import fetchone as gw_fetchone

        row = gw_fetchone(
            "SELECT allowed_tools, role_preset FROM mcp_accounts WHERE username = ?",
            (username,),
        )
        if row:
            if account.get("allowed_tools") is None and row.get("allowed_tools") is not None:
                account["allowed_tools"] = row.get("allowed_tools")
            if account.get("role_preset") is None and row.get("role_preset") is not None:
                account["role_preset"] = row.get("role_preset")
    except Exception as exc:
        logger.debug(f"[MCP] Could not enrich account '{username}' for membership check: {exc}")
    return account


def _check_mcp_auth_context(
    resolved_project_id: str,
    *,
    write: bool = False,
    allow_portal: bool = False,
    allow_portal_approved_only: bool = False,
    tool_name: Optional[str] = None,
) -> Tuple[Optional[str], Dict[str, Any]]:
    """Enforce `allowed_projects`, `role`, `portal:only`, and project-scoped membership rules."""
    from ..gateway.project_memberships import (
        resolve_effective_mcp_tools_for_project,
        resolve_membership_role,
        resolve_project_auth_context,
    )
    from ..server.routes.auth import get_current_request_auth_context, is_project_allowed

    ctx = get_current_request_auth_context()
    username = ctx.get("username")
    role = ctx.get("role")
    persona = (ctx.get("primary_persona") or "").strip().lower()
    capabilities = set(ctx.get("capabilities") or [])
    allowed_projects = ctx.get("allowed_projects")

    has_auth_ctx = any(
        v is not None for v in (username, role, ctx.get("auth_method"), allowed_projects)
    ) or bool(capabilities)
    if not has_auth_ctx:
        return None, {
            "authenticated": False,
            "approved_only": False,
            "client_only": False,
        }

    if allowed_projects is not None and not is_project_allowed(
        resolved_project_id, allowed_projects
    ):
        return (
            f"Permission denied: Account is not authorized for project '{resolved_project_id}'.",
            ctx,
        )

    eff_role = (role or "reader").strip().lower()
    is_portal = eff_role != "admin" and (
        "portal:only" in capabilities or persona == "client"
    )
    if is_portal and not allow_portal and not allow_portal_approved_only:
        return (
            "Permission denied: Client portal-only accounts cannot access this tool.",
            ctx,
        )

    membership_role: Optional[str] = None
    eff_project_role: str = eff_role
    eff_project_caps: set = set(capabilities)
    clean_proj = (resolved_project_id or "").strip()
    if clean_proj and eff_role != "admin":
        account = _build_mcp_account_from_ctx(ctx)
        membership_role = resolve_membership_role(account, clean_proj)
        if membership_role is None:
            return (
                f"Permission denied: Account is not authorized for project '{clean_proj}'.",
                ctx,
            )
        eff_project_role, eff_project_caps, _ = resolve_project_auth_context(
            account, clean_proj
        )
        if membership_role in ("kb_reader", "doc_reader"):
            scoped_meta = {
                **ctx,
                "effective_project_role": eff_project_role,
                "effective_project_capabilities": sorted(eff_project_caps),
                "project_membership_role": membership_role,
            }
            if write:
                return (
                    f"Permission denied (403): Project membership '{membership_role}' is read-only "
                    f"and cannot perform mutating operations on project '{clean_proj}'.",
                    scoped_meta,
                )
            if tool_name:
                eff_tools = resolve_effective_mcp_tools_for_project(account, clean_proj)
                if eff_tools is not None and tool_name not in eff_tools:
                    return (
                        f"Permission denied (403): Project membership '{membership_role}' is not "
                        f"authorized to call tool '{tool_name}' on project '{clean_proj}'.",
                        scoped_meta,
                    )
    elif clean_proj and eff_role == "admin":
        membership_role = "lead"

    if write and eff_project_role == "reader" and not (is_portal and allow_portal):
        return (
            "Permission denied: Read-only accounts cannot perform mutating operations.",
            ctx,
        )

    return None, {
        **ctx,
        "authenticated": True,
        "approved_only": is_portal and allow_portal_approved_only,
        "client_only": is_portal,
        "effective_project_role": eff_project_role,
        "effective_project_capabilities": sorted(eff_project_caps),
        "project_membership_role": membership_role,
    }


def _format_graph_target(
    project_id: str,
    source_id: Optional[str] = None,
    scope: Optional[str] = None,
) -> str:
    """Format `project_id` or `project_id@source_id` for GraphStore / KB routing."""
    clean_src = str(source_id).strip() if isinstance(source_id, str) and source_id.strip() else None
    if clean_src and clean_src != "__default__":
        return f"{project_id}@{clean_src}"
    if str(scope or "").strip() == "project_shared":
        return f"{project_id}@__shared__"
    return project_id


def _format_mem_user_id(
    project_id: str,
    branch: str = "main",
    source_id: Optional[str] = None,
    scope: Optional[str] = None,
) -> str:
    """Format `user_id` (`proj[@src][:branch]`) for HSG memory routing."""
    base = _format_graph_target(project_id, source_id=source_id, scope=scope)
    clean_br = (branch or "").strip()
    if clean_br and (clean_br != "main" or "@" in base):
        return f"{base}:{clean_br}"
    return base


def _extract_cross_source_provenance(item: Dict[str, Any]) -> Tuple[Optional[str], str, Optional[Any]]:
    """Extract `(source_id, scope, via_relation)` provenance from a search result item."""
    from ..core.tenant_manager import parse_tenant_spec

    meta = item.get("metadata")
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except Exception:
            meta = {}
    if not isinstance(meta, dict):
        meta = {}

    raw_src = item.get("source_id") or meta.get("source_id")
    if not raw_src and item.get("user_id"):
        _, parsed_src, _ = parse_tenant_spec(str(item["user_id"]))
        raw_src = parsed_src
    eff_src = str(raw_src).strip() if raw_src else None
    if eff_src == "__default__":
        eff_src = None

    raw_scope = item.get("scope") or meta.get("scope")
    if raw_scope:
        eff_scope = str(raw_scope).strip()
    elif eff_src == "__shared__":
        eff_scope = "project_shared"
    else:
        eff_scope = "source"

    via_rel = item.get("via_relation") if item.get("via_relation") is not None else meta.get("via_relation")
    return eff_src, eff_scope, via_rel


def _record_source_upgrade_and_auto_link(
    *,
    project_id: str,
    source_id: Optional[str],
    branch: str,
    source_version: Optional[str],
    upgrade_mode: str = "delta",
    auto_link_sources: bool = True,
    workspace_path: Optional[str] = None,
    nodes_delta: int = 0,
    edges_delta: int = 0,
    docs_updated: int = 0,
) -> Dict[str, Any]:
    """Record optional sub-source upgrade telemetry and run cross-source auto-linking."""
    from ..core.tenant_manager import parse_tenant_from_user_id, tenant_manager

    base_proj = parse_tenant_from_user_id(project_id)[0]
    eff_src = str(source_id).strip() if isinstance(source_id, str) and source_id.strip() else None
    out: Dict[str, Any] = {}

    if eff_src and eff_src not in ("__default__", "__shared__"):
        try:
            existing = tenant_manager.get_project_source(base_proj, eff_src)
            if existing is None:
                tenant_manager.register_project_source(
                    base_proj,
                    eff_src,
                    workspace_subpath=workspace_path,
                    current_version=source_version or "1.0.0",
                )
            if source_version or (upgrade_mode and upgrade_mode != "delta"):
                upg = tenant_manager.record_source_upgrade(
                    project_id=base_proj,
                    source_id=eff_src,
                    branch_name=branch or "main",
                    to_version=source_version or (existing.get("current_version") if existing else "1.0.0"),
                    upgrade_mode=upgrade_mode or "delta",
                    nodes_delta=nodes_delta,
                    edges_delta=edges_delta,
                    docs_updated=docs_updated,
                    actor=os.getenv("USER", "mcp"),
                )
                out["upgrade"] = upg
        except Exception as exc:
            logger.debug(f"Source upgrade tracking skipped for {base_proj}@{eff_src}: {exc}")

    if auto_link_sources:
        try:
            reg_sources = tenant_manager.list_project_sources(base_proj)
            if eff_src or reg_sources:
                from ..graphify_engine.cross_source_linker import CrossSourceLinker

                ws_map = None
                if eff_src and workspace_path and os.path.exists(workspace_path):
                    ws_map = {eff_src: workspace_path}
                linker = CrossSourceLinker()
                link_res = linker.auto_link_project(
                    project_id=base_proj,
                    source_id=eff_src if eff_src and eff_src != "__shared__" else None,
                    branch=branch or "main",
                    workspace_map=ws_map,
                )
                out["cross_source_linking"] = link_res
        except Exception as exc:
            logger.debug(f"Auto-link skipped for {base_proj}: {exc}")

    return out


def _resolve_mcp_scope_actor(auth_info: Dict[str, Any]) -> Tuple[str, str, str, bool]:
    """Resolve `(username, role, persona, approved_only)` consistently for M9 ACL & working-set calls."""
    username = (
        str(
            auth_info.get("username")
            or os.getenv("PB_USER_NAME")
            or os.getenv("OM_USER_NAME")
            or os.getenv("USER")
            or "mcp"
        ).strip()
        or "mcp"
    )
    role = str(auth_info.get("role") or "collaborator").strip().lower() or "collaborator"
    persona = str(auth_info.get("primary_persona") or "developer").strip().lower() or "developer"
    approved_only = bool(auth_info.get("approved_only") or auth_info.get("client_only"))
    return username, role, persona, approved_only


def _resolve_query_doc_scope(
    *,
    target_proj: str,
    target_branch: str,
    target_source: Optional[str],
    doc_keys: Optional[List[str]],
    working_set_id: Optional[str],
    tool_name: Optional[str] = None,
) -> Tuple[Optional[str], Optional[Dict[str, Any]], Optional[List[str]], Optional[List[str]]]:
    """Resolve M9 ACL & working-set scope for `projectbrain_query` and `projectbrain_hybrid_query`."""
    auth_err, auth_info = _check_mcp_auth_context(
        target_proj,
        write=False,
        allow_portal_approved_only=True,
        tool_name=tool_name,
    )
    if auth_err:
        return auth_err, None, None, None

    is_authenticated = bool(auth_info.get("authenticated"))
    has_explicit_doc_keys = doc_keys is not None
    has_ws_id = working_set_id is not None and bool(str(working_set_id).strip())
    if not (is_authenticated or has_explicit_doc_keys or has_ws_id):
        return None, None, None, None

    clean_explicit_keys = (
        [str(k).strip() for k in doc_keys if str(k).strip()]
        if doc_keys is not None
        else None
    )
    if is_pb_remote_mode():
        return None, None, clean_explicit_keys, None

    if has_explicit_doc_keys and clean_explicit_keys == []:
        empty_scope: Dict[str, Any] = {
            "is_scoped": True,
            "restricted_by_acl": False,
            "working_set_id": None,
            "working_set_name": None,
            "doc_keys": [],
            "allowed_doc_keys": [],
            "denied_doc_keys": [],
            "total_project_docs": 0,
            "authorized_docs_count": 0,
            "selected_docs_count": 0,
            "effective_docs_count": 0,
            "revoked_count": 0,
            "revoked_or_unauthorized_doc_keys": [],
            "acl_mode": "explicit_empty",
        }
        return None, empty_scope, [], None

    from ..graphify_engine.doc_scope_engine import resolve_effective_doc_scope

    actor_user, actor_role, actor_persona, approved_only = _resolve_mcp_scope_actor(auth_info)
    eff_branch = "main" if (not target_branch or "%" in target_branch) else target_branch
    scope_res = resolve_effective_doc_scope(
        target_proj,
        username=actor_user,
        role=actor_role,
        persona=actor_persona,
        branch=eff_branch,
        source_id=target_source,
        working_set_id=working_set_id,
        doc_keys=clean_explicit_keys,
        use_active_working_set=True,
        approved_only=approved_only,
    )
    eff_allowed = scope_res.get("allowed_doc_keys")
    eff_denied = scope_res.get("denied_doc_keys") or []
    active_scope: Optional[Dict[str, Any]] = None
    if scope_res.get("is_scoped") or scope_res.get("restricted_by_acl"):
        active_scope = {
            "is_scoped": bool(scope_res.get("is_scoped")),
            "restricted_by_acl": bool(scope_res.get("restricted_by_acl")),
            "working_set_id": scope_res.get("working_set_id"),
            "working_set_name": scope_res.get("working_set_name"),
            "doc_keys": eff_allowed,
            "allowed_doc_keys": eff_allowed,
            "denied_doc_keys": eff_denied,
            "total_project_docs": scope_res.get("total_project_docs", 0),
            "authorized_docs_count": scope_res.get("authorized_docs_count", 0),
            "selected_docs_count": scope_res.get("selected_docs_count", 0),
            "effective_docs_count": scope_res.get("effective_docs_count", 0),
            "revoked_count": scope_res.get("revoked_count", 0),
            "revoked_or_unauthorized_doc_keys": scope_res.get("revoked_or_unauthorized_doc_keys") or [],
            "acl_mode": scope_res.get("acl_mode"),
        }
    return None, active_scope, eff_allowed, (eff_denied if eff_denied else None)


def _filter_graph_nodes_by_doc_scope(
    nodes: List[Dict[str, Any]],
    allowed_doc_keys: Optional[List[str]],
    denied_doc_keys: Optional[List[str]],
) -> List[Dict[str, Any]]:
    """Filter document graph nodes against M9 `allowed_doc_keys` and `denied_doc_keys`."""
    if allowed_doc_keys is None and not denied_doc_keys:
        return nodes
    allowed_set = set(allowed_doc_keys) if allowed_doc_keys is not None else None
    denied_set = set(denied_doc_keys or [])
    filtered: List[Dict[str, Any]] = []
    for n in nodes:
        meta = n.get("metadata") if isinstance(n.get("metadata"), dict) else {}
        is_doc_node = (
            n.get("file_type") == "document"
            or "chunk_id" in meta
            or bool(n.get("doc_key") or meta.get("doc_key"))
        )
        if not is_doc_node:
            filtered.append(n)
            continue
        dk = str(n.get("doc_key") or meta.get("doc_key") or "").strip()
        if not dk and n.get("source_file"):
            dk = Path(str(n.get("source_file"))).stem
        if denied_set and dk in denied_set:
            continue
        if allowed_set is not None and (not dk or dk not in allowed_set):
            continue
        filtered.append(n)
    return filtered


@mcp_server.tool(
    name="projectbrain_query",
    description="Query ProjectBrain for contextual memories (HSG) and/or temporal facts",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_query(
    query: str,
    type: str = "contextual",
    fact_pattern: dict = None,
    at: str = None,
    k: int = 10,
    user_id: str = None,
    sector: str = None,
    author: str = None,
    source_id: Optional[str] = None,
    include_shared_docs: bool = True,
    relation_depth: int = 1,
    relation_types: Optional[List[str]] = None,
    doc_keys: Optional[List[str]] = None,
    working_set_id: Optional[str] = None,
) -> str:
    """
    Query ProjectBrain for contextual memories (HSG) and/or temporal facts.
    
    Args:
        query: Free-form search text.
        type: Query type: 'contextual' for HSG semantic search (default), 'factual' for temporal fact queries, 'unified' for both.
        fact_pattern: Fact pattern for temporal queries. Used when type is 'factual' or 'unified'.
        at: ISO date string for point-in-time queries (default: now).
        k: Max results for HSG queries.
        user_id: Isolate results to specific user.
        sector: Restrict to sector (lexical, semantic, etc).
        author: Optional name of the user performing the search.
        source_id: Optional sub-source ID for scoped/cross-source retrieval.
        include_shared_docs: Include project-shared documents (default True).
        relation_depth: Cross-source relation expansion depth (0 disables expansion, default 1).
        relation_types: Optional list of cross-source relation types to traverse.
        doc_keys: Optional list of document keys to scope retrieval to (intersected with user ACL).
        working_set_id: Optional working set ID to scope retrieval to (intersected with user ACL).
    """
    try:
        import getpass
        resolved_author = author or os.getenv("PB_USER_NAME") or os.getenv("OM_USER_NAME") or os.getenv("USER") or getpass.getuser() or "anonymous-mcp"
        logger.info(f"MCP User '{resolved_author}' queried: '{query}' on project '{user_id or 'default'}'")

        # Normalize and validate qtype
        qtype = type
        if not qtype or not isinstance(qtype, str):
            qtype = "contextual"
        qtype = qtype.lower().strip()
        if qtype not in ["contextual", "factual", "unified"]:
            qtype = "contextual"

        limit = k
        uid = resolve_mcp_user_id(user_id)
        target_proj, target_source, target_branch = _resolve_project_source_branch(
            user_id, source_id=source_id
        )
        scope_err, active_scope, eff_doc_keys, eff_denied_doc_keys = _resolve_query_doc_scope(
            target_proj=target_proj,
            target_branch=target_branch,
            target_source=target_source,
            doc_keys=doc_keys,
            working_set_id=working_set_id,
            tool_name="projectbrain_query",
        )
        if scope_err:
            return f"Error: {scope_err}"

        at_date = datetime.datetime.fromisoformat(at) if at else datetime.datetime.now()
        at_ts = int(at_date.timestamp() * 1000)

        results: Dict[str, Any] = {"type": qtype, "query": query}
        if active_scope is not None:
            results["active_scope"] = active_scope

        # contextual (hsg) query
        if qtype in ["contextual", "unified"]:
            filters: Dict[str, Any] = {}
            if sector:
                filters["sector"] = sector
            has_cross_source_args = (
                source_id is not None
                or "@" in str(uid or "")
                or include_shared_docs is not True
                or relation_depth != 1
                or relation_types is not None
            )
            if has_cross_source_args:
                if source_id is not None:
                    filters["source_id"] = source_id
                filters["include_shared_docs"] = include_shared_docs
                filters["relation_depth"] = relation_depth
                if relation_types is not None:
                    filters["relation_types"] = relation_types
            if eff_doc_keys is not None:
                filters["doc_keys"] = eff_doc_keys
            if eff_denied_doc_keys:
                filters["denied_doc_keys"] = eff_denied_doc_keys

            if is_pb_remote_mode():
                import httpx
                server_url = get_pb_server_url()
                api_key = get_pb_api_key()
                headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
                payload: Dict[str, Any] = {
                    "query": query,
                    "user_id": uid,
                    "limit": limit,
                    "filters": filters,
                    "include_shared_docs": include_shared_docs,
                    "relation_depth": relation_depth,
                }
                if source_id is not None:
                    payload["source_id"] = source_id
                if relation_types is not None:
                    payload["relation_types"] = relation_types
                if eff_doc_keys is not None:
                    payload["doc_keys"] = eff_doc_keys
                if working_set_id is not None and str(working_set_id).strip():
                    payload["working_set_id"] = str(working_set_id).strip()
                async with httpx.AsyncClient(timeout=60.0) as client:
                    resp = await client.post(
                        f"{server_url}/memory/search",
                        json=payload,
                        headers=headers,
                    )
                    resp.raise_for_status()
                    resp_data = resp.json()
                    contextual = resp_data.get("results") or []
                    if resp_data.get("active_scope") is not None:
                        results["active_scope"] = resp_data["active_scope"]
            else:
                contextual = await mem.search(query, user_id=uid, limit=limit, **filters)

            contextual_out = []
            for m in contextual:
                m_src, m_scope, m_via_rel = _extract_cross_source_provenance(m)
                entry: Dict[str, Any] = {
                    "source": "hsg",
                    "id": m.get("id"),
                    "score": round(m.get("score", 0), 4),
                    "primary_sector": m.get("primary_sector"),
                    "salience": round(m.get("salience", 0), 4),
                    "source_id": m_src,
                    "scope": m_scope,
                    "via_relation": m_via_rel,
                    "content": m.get("content"),
                }
                if m.get("via_contract") is not None:
                    entry["via_contract"] = m.get("via_contract")
                contextual_out.append(entry)
            results["contextual"] = contextual_out
        
        # temporal fact query
        if qtype in ["factual", "unified"]:
            pattern = fact_pattern or {}
            facts = await query_facts_at_time(
                subject=pattern.get("subject"),
                predicate=pattern.get("predicate"),
                subject_object=pattern.get("object"),
                at=at_ts,
                min_confidence=0.0,
                user_id=uid
            )
            results["factual"] = [{
                "source": "temporal",
                "id": f["id"],
                "subject": f["subject"],
                "predicate": f["predicate"],
                "object": f["object"],
                "valid_from": f["valid_from"],
                "valid_to": f.get("valid_to"),
                "confidence": round(f["confidence"], 4),
                "content": f"{f['subject']} {f['predicate']} {f['object']}"
            } for f in facts]
        
        # build summary based on what was successfully queried
        has_contextual = "contextual" in results
        has_factual = "factual" in results
        
        if has_contextual and has_factual:
            ctx_count = len(results.get("contextual", []))
            fact_count = len(results.get("factual", []))
            summary = f"Found {ctx_count} contextual memories and {fact_count} temporal facts"
        elif has_contextual:
            count = len(results.get("contextual", []))
            summary = f"Found {count} contextual memories for '{query}'" if count > 0 else "No contextual memories matched."
        elif has_factual:
            count = len(results.get("factual", []))
            summary = f"Found {count} temporal facts" if count > 0 else "No temporal facts matched."
        else:
            summary = "No query results."

        return f"{summary}\n\n{json.dumps(results, default=str, indent=2)}"
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error: {str(e)}"

@mcp_server.tool(name="projectbrain_store", description="Persist new content into ProjectBrain (HSG contextual memory and/or temporal facts)")
async def projectbrain_store(
    content: str,
    type: str = "contextual",
    facts: list = None,
    user_id: str = None,
    tags: list = None,
    metadata: dict = None,
    author: str = None
) -> str:
    """
    Persist new content into ProjectBrain (HSG contextual memory and/or temporal facts).
    
    Args:
        content: Raw memory text to store.
        type: Storage type: 'contextual' for HSG only (default), 'factual' for temporal facts only, 'both' for both systems.
        facts: Array of facts to store. Required when type is 'factual' or 'both'.
        user_id: User ID associated with the changes.
        tags: Custom tags for organizing memories.
        metadata: Custom metadata dictionary.
        author: Optional name of the user storing the memory.
    """
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."
        import getpass
        # Normalize and validate stype
        stype = type
        if not stype or not isinstance(stype, str):
            stype = "contextual"
        stype = stype.lower().strip()
        if stype not in ["contextual", "factual", "both"]:
            stype = "contextual"

        uid = resolve_mcp_user_id(user_id)
        auth_err, _ = _check_mcp_write_rbac(uid, tool_name="projectbrain_store")
        if auth_err:
            return f"Error: {auth_err}"
        
        # Read tags from args, apply configured tags if present
        actual_tags = tags or []
        env_tags_str = os.getenv("PB_DEFAULT_TAGS") or os.getenv("OM_DEFAULT_TAGS")
        if env_tags_str:
            env_tags = [t.strip() for t in env_tags_str.split(",") if t.strip()]
            for et in env_tags:
                if et not in actual_tags:
                    actual_tags.append(et)
        
        # Track edit origin metadata
        meta = metadata or {}
        meta["editor"] = "mcp-client"
        meta["editor_user"] = uid
        resolved_author = author or os.getenv("PB_USER_NAME") or os.getenv("OM_USER_NAME") or os.getenv("USER") or getpass.getuser() or "anonymous-mcp"
        meta["author"] = resolved_author
        if "tags" not in meta:
            meta["tags"] = actual_tags

        facts_data = facts or []
        
        # validate facts requirement
        if stype in ["factual", "both"] and not facts_data:
            raise ValueError(f"Facts array is required when type is '{stype}'. Please provide at least one fact.")
        
        results = {"type": stype}
        
        # store contextual memory
        if stype in ["contextual", "both"]:
            res = await mem.add(content, user_id=uid, meta=meta, tags=actual_tags)
            if res:
                results["hsg"] = {
                    "id": res.get('root_memory_id') or res.get('id'),
                    "primary_sector": res.get('primary_sector')
                }
        
        # store temporal facts
        if stype in ["factual", "both"] and facts_data:
            temporal_results = []
            for fact in facts_data:
                valid_from_str = fact.get("valid_from")
                valid_from_dt = datetime.datetime.fromisoformat(valid_from_str) if valid_from_str else datetime.datetime.now()
                valid_from_ts = int(valid_from_dt.timestamp() * 1000)
                confidence = fact.get("confidence", 1.0)
                
                fact_id = await insert_fact(
                    subject=fact["subject"],
                    predicate=fact["predicate"],
                    subject_object=fact["object"],
                    valid_from=valid_from_ts,
                    confidence=confidence,
                    metadata=meta,
                    user_id=uid
                )
                
                temporal_results.append({
                    "id": fact_id,
                    "subject": fact["subject"],
                    "predicate": fact["predicate"],
                    "object": fact["object"],
                    "valid_from": valid_from_dt.isoformat(),
                    "confidence": confidence
                })
            results["temporal"] = temporal_results
        
        # build response message based on what was successfully stored
        has_hsg = "hsg" in results
        has_temporal = "temporal" in results
        
        if has_hsg and has_temporal:
            txt = f"Stored in both systems: HSG memory {results['hsg']['id']} + {len(results['temporal'])} temporal fact(s)"
        elif has_hsg:
            txt = f"Stored memory {results['hsg']['id']}"
        elif has_temporal:
            txt = f"Stored {len(results['temporal'])} temporal fact(s)"
        else:
            txt = "No data was stored (invalid or empty inputs)."
            
        if uid and (has_hsg or has_temporal):
            txt += f" [user={uid}]"
        
        return f"{txt}\n\n{json.dumps(results, default=str, indent=2)}"
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error: {str(e)}"

@mcp_server.tool(name="projectbrain_get", description="Fetch a single memory by ID")
async def projectbrain_get(id: str) -> str:
    """Fetch a single memory by ID."""
    try:
        req_proj = (mcp_request_project_id.get() or "").strip()
        auth_err, auth_info = _check_mcp_auth_context(
            req_proj, write=False, tool_name="projectbrain_get"
        )
        if auth_err:
            return f"Error: {auth_err}"
        m = await mem.get(id)
        if not m:
            return f"Memory {id} not found"
        if auth_info.get("authenticated"):
            mem_proj = str(m.get("user_id") or "").strip()
            eff_role = str(auth_info.get("role") or "reader").strip().lower()
            raw_allowed = str(auth_info.get("allowed_projects") or "*").strip() or "*"
            if mem_proj:
                mem_err, _ = _check_mcp_auth_context(
                    mem_proj, write=False, tool_name="projectbrain_get"
                )
                if mem_err:
                    return f"Error: {mem_err}"
            elif eff_role != "admin" and raw_allowed != "*":
                return "Error: Permission denied (403): Account is not authorized to access unscoped memory."
        return json.dumps(dict(m), default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error: {str(e)}"

@mcp_server.tool(name="projectbrain_delete", description="Delete a memory by ID")
async def projectbrain_delete(id: str, user_id: str = None) -> str:
    """Fetch a single memory by ID."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."
        uid = resolve_mcp_user_id(user_id)
        auth_err, _ = _check_mcp_write_rbac(uid, tool_name="projectbrain_delete")
        if auth_err:
            return f"Error: {auth_err}"
        m = await mem.get(id)
        if not m:
            return f"Memory {id} not found"
        if uid and m.get("user_id") != uid:
            return f"Memory {id} not found for user {uid}"
        await mem.delete(id)
        return f"Memory {id} deleted"
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error: {str(e)}"

@mcp_server.tool(name="projectbrain_list", description="List recent memories")
async def projectbrain_list(limit: int = 20, user_id: str = None) -> str:
    """List recent memories."""
    try:
        uid = resolve_mcp_user_id(user_id)
        auth_err, auth_info = _check_mcp_auth_context(
            uid or "", write=False, tool_name="projectbrain_list"
        )
        if auth_err:
            return f"Error: {auth_err}"
        if (
            auth_info.get("authenticated")
            and not uid
            and str(auth_info.get("role") or "").strip().lower() != "admin"
            and (str(auth_info.get("allowed_projects") or "*").strip() or "*") != "*"
        ):
            return "Error: Permission denied (403): Explicit user_id/project_id is required for project-scoped accounts."
        res = mem.history(user_id=uid, limit=limit)
        return json.dumps([dict(r) for r in res], default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error: {str(e)}"

@mcp_server.tool(name="projectbrain_reinforce", description="Reinforce a memory's salience/importance by its ID")
async def projectbrain_reinforce(id: str) -> str:
    """Reinforce a memory's salience/importance by its ID."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."
        req_proj = (mcp_request_project_id.get() or "").strip()
        auth_err, auth_info = _check_mcp_write_rbac(
            req_proj, tool_name="projectbrain_reinforce"
        )
        if auth_err:
            return f"Error: {auth_err}"
        m = await mem.get(id)
        if not m:
            return f"Memory {id} not found"
        if auth_info.get("authenticated"):
            mem_proj = str(m.get("user_id") or "").strip()
            eff_role = str(auth_info.get("role") or "reader").strip().lower()
            raw_allowed = str(auth_info.get("allowed_projects") or "*").strip() or "*"
            if mem_proj:
                mem_err, _ = _check_mcp_write_rbac(
                    mem_proj, tool_name="projectbrain_reinforce"
                )
                if mem_err:
                    return f"Error: {mem_err}"
            elif eff_role != "admin" and raw_allowed != "*":
                return "Error: Permission denied (403): Account is not authorized to modify unscoped memory."
        new_sal = await applyRetrievalTraceReinforcementToMemory(id, m.get("salience", 0) or 0)
        db.execute("UPDATE memories SET salience=?, last_seen_at=? WHERE id=?", (new_sal, int(datetime.datetime.now().timestamp()*1000), id))
        db.commit()
        return f"Memory {id} reinforced. New salience: {new_sal:.4f}"
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error: {str(e)}"

@mcp_server.tool(name="projectbrain_delete_all", description="Delete all memories for a user")
async def projectbrain_delete_all(user_id: str = None) -> str:
    """Delete all memories for a user."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."
        uid = resolve_mcp_user_id(user_id)
        auth_err, _ = _check_mcp_write_rbac(uid, tool_name="projectbrain_delete_all")
        if auth_err:
            return f"Error: {auth_err}"
        await mem.delete_all(user_id=uid)
        return f"All memories deleted for user {uid or 'default'}"
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error: {str(e)}"

@mcp_server.tool(name="projectbrain_stats", description="Retrieve cognitive memory engine statistics (total count, sectors, tags)")
async def projectbrain_stats(user_id: str = None) -> str:
    """Retrieve cognitive memory engine statistics (total count, sectors, tags)."""
    try:
        uid = resolve_mcp_user_id(user_id)
        auth_err, auth_info = _check_mcp_auth_context(
            uid or "", write=False, tool_name="projectbrain_stats"
        )
        if auth_err:
            return f"Error: {auth_err}"
        if (
            auth_info.get("authenticated")
            and not uid
            and str(auth_info.get("role") or "").strip().lower() != "admin"
            and (str(auth_info.get("allowed_projects") or "*").strip() or "*") != "*"
        ):
            return "Error: Permission denied (403): Explicit user_id/project_id is required for project-scoped accounts."
        if uid:
            total_res = db.fetchone("SELECT count(*) as c FROM memories WHERE user_id=?", (uid,))
            sector_res = db.fetchall("SELECT primary_sector, count(*) as c FROM memories WHERE user_id=? GROUP BY primary_sector", (uid,))
            facts_res = db.fetchone("SELECT count(*) as c FROM temporal_facts WHERE user_id=?", (uid,))
        else:
            total_res = db.fetchone("SELECT count(*) as c FROM memories")
            sector_res = db.fetchall("SELECT primary_sector, count(*) as c FROM memories GROUP BY primary_sector")
            facts_res = db.fetchone("SELECT count(*) as c FROM temporal_facts")
        
        total_mems = total_res["c"] if total_res else 0
        total_facts = facts_res["c"] if facts_res else 0
        sectors = {r["primary_sector"]: r["c"] for r in sector_res}
        
        stats = {
            "total_memories": total_mems,
            "total_temporal_facts": total_facts,
            "sectors": sectors,
            "user_id": uid or "all"
        }
        return json.dumps(stats, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error: {str(e)}"

@mcp_server.tool(name="projectbrain_ingest", description="Ingest data from an external connector (GitHub, Notion, Web Crawler, OneDrive, Google Drive/Sheets/Slides)")
async def projectbrain_ingest(source: str, creds: dict = None, filters: dict = None, user_id: str = None) -> str:
    """Ingest data from an external connector."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."
        actual_creds = creds or {}
        actual_filters = filters or {}
        uid = resolve_mcp_user_id(user_id)
        auth_err, auth_info = _check_mcp_write_rbac(
            uid or "", tool_name="projectbrain_ingest"
        )
        if auth_err:
            return f"Error: {auth_err}"
        if (
            auth_info.get("authenticated")
            and not uid
            and str(auth_info.get("role") or "").strip().lower() != "admin"
            and (str(auth_info.get("allowed_projects") or "*").strip() or "*") != "*"
        ):
            return "Error: Permission denied (403): Explicit user_id/project_id is required for project-scoped accounts."
        
        src = mem.source(source)
        if uid:
            src.user_id = uid
        
        await src.connect(**actual_creds)
        ids = await src.ingest_all(**actual_filters)
        return json.dumps({"ok": True, "count": len(ids), "memory_ids": ids}, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error: {str(e)}"

async def sync_codebase_memories(project_id: str, dir_path: str, base_branch: Optional[str] = None) -> dict:
    import os
    exclude_dirs = {
        ".git", "node_modules", "dist", "build", "__pycache__", 
        ".pytest_cache", ".codegraph", "cloned_repos", "bin", "obj", 
        ".vs", "uploads", "venv", ".venv", ".next", ".nuxt", ".out", 
        "target", "vendor", "staticwebassets"
    }
    exclude_exts = {
        ".db", ".sqlite", ".sqlite3",
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".svg",
        ".pdf", ".zip", ".tar", ".gz", ".rar", ".7z",
        ".exe", ".bin", ".dll", ".pdb", ".so", ".dylib",
        ".woff", ".woff2", ".ttf", ".eot",
        ".cache", ".up2date", ".log",
        ".suo", ".user", ".map", ".lock",
        ".mp3", ".mp4", ".wav", ".avi", ".mov", ".flac", ".ogg",
        ".dll.config", ".exe.config"
    }
    
    count = 0
    errors = 0

    if base_branch and ":" in project_id:
        proj, br = project_id.split(":", 1)
        if br and br != base_branch:
            from ..core.db import register_memory_branch, record_memory_tombstone
            from ..memory.hsg import delete_branch_target_memories, invalidate_query_cache
            from ..graphify_engine.extractor import GraphifyExtractor

            register_memory_branch(proj, br, base_branch)
            invalidate_query_cache()

            resolved_dir = str(Path(dir_path).resolve())
            changed_files, deleted_rel_paths = GraphifyExtractor()._discover_git_diff(
                Path(resolved_dir), base_branch
            )
            for rel in deleted_rel_paths:
                await delete_branch_target_memories(proj, br, "file", rel)
                record_memory_tombstone(proj, br, "file", rel)

            for fpath in changed_files:
                fpath_str = str(fpath)
                rel_path = os.path.relpath(fpath_str, resolved_dir).replace("\\", "/")
                dir_parts = rel_path.split("/")[:-1]
                if any(p in exclude_dirs or (p.startswith(".") and p not in (".", "..")) for p in dir_parts):
                    continue
                file = os.path.basename(fpath_str)
                ext = os.path.splitext(file)[1].lower()
                if ext in exclude_exts:
                    continue

                await delete_branch_target_memories(proj, br, "file", rel_path)
                record_memory_tombstone(proj, br, "file", rel_path)
                try:
                    with open(fpath_str, "r", encoding="utf-8", errors="ignore") as f:
                        content = f.read()
                    if not content.strip():
                        continue
                    meta = {
                        "source": "mcp_sync_all",
                        "filename": file,
                        "file_path": rel_path,
                        "project_id": project_id
                    }
                    await mem.add(
                        content=f"File: {rel_path}\n\n{content}",
                        user_id=project_id,
                        meta=meta,
                        tags=["codebase", "file"]
                    )
                    count += 1
                except Exception as e:
                    logger.error(f"Failed to ingest {rel_path} in MCP delta sync: {e}")
                    errors += 1

            invalidate_query_cache()
            return {"total_ingested": count, "total_errors": errors}
    
    for root, dirs, files in os.walk(dir_path):
        dirs[:] = [d for d in dirs if d not in exclude_dirs and not d.startswith(".")]
        for file in files:
            ext = os.path.splitext(file)[1].lower()
            if ext in exclude_exts:
                continue
            file_path = os.path.join(root, file)
            parts = file_path.split(os.sep)
            if any(p in exclude_dirs for p in parts):
                continue
            
            rel_path = os.path.relpath(file_path, dir_path)
            try:
                with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                if not content.strip():
                    continue
                meta = {
                    "source": "mcp_sync_all",
                    "filename": file,
                    "file_path": rel_path,
                    "project_id": project_id
                }
                await mem.add(
                    content=f"File: {rel_path}\n\n{content}",
                    user_id=project_id,
                    meta=meta,
                    tags=["codebase", "file"]
                )
                count += 1
            except Exception as e:
                logger.error(f"Failed to ingest {rel_path} in MCP sync: {e}")
                errors += 1
                
    return {"total_ingested": count, "total_errors": errors}

@mcp_server.tool(name="projectbrain_sync_codegraph", description="Synchronize local codegraph database structure (nodes/edges) and codebase files (as memories) to ProjectBrain.")
async def projectbrain_sync_codegraph(
    project_id: str, 
    project_path: str = None, 
    branch: str = None, 
    sync_memories: bool = True,
    author: str = None,
    base_branch: Optional[str] = None,
    source_id: Optional[str] = None,
    source_version: Optional[str] = None,
    upgrade_mode: str = "delta",
    auto_link_sources: bool = True,
) -> str:
    """
    Synchronize the local codegraph database (.codegraph/codegraph.db in current working directory or specified project path)
    to the ProjectBrain server under the specified project ID and branch, and optionally ingest files into memories.
    
    Args:
        project_id: Unique identifier for the project (e.g. 'projectbrain-py').
        project_path: Optional local path to the project directory containing .codegraph/
        branch: Optional branch name to associate with the synchronization. If not specified, tries to auto-detect the active git branch.
        sync_memories: If True (default), scans and ingests all text source files as memories.
        author: Optional name of the user performing the sync.
        base_branch: Optional parent/base branch for delta-only memory sync and overlay inheritance.
        source_id: Optional sub-source ID within a multi-source project.
        source_version: Optional semantic version or build tag for source upgrade history.
        upgrade_mode: Upgrade mode ('delta' or 'full_replace').
        auto_link_sources: If True (default), automatically reconciles cross-source links after sync.
    """
    import shutil
    import subprocess
    
    if check_read_only():
        return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

    from ..core.tenant_manager import parse_tenant_spec
    parsed_proj, parsed_src, parsed_br = parse_tenant_spec(
        project_id, default_branch=branch or "main", default_source=source_id
    )
    auth_err, _ = _check_mcp_write_rbac(parsed_proj, tool_name="projectbrain_sync_codegraph")
    if auth_err:
        return f"Error: {auth_err}"
    eff_source = (
        str(source_id).strip()
        if isinstance(source_id, str) and source_id.strip()
        else (parsed_src if parsed_src != "__default__" else None)
    )
    if eff_source == "__default__":
        eff_source = None

    projects_root = os.getenv("PB_PROJECTS_ROOT_DIR") or os.getenv("OM_PROJECTS_ROOT_DIR")
    
    if projects_root:
        projects_root_resolved = Path(projects_root).resolve()
        projects_root = str(projects_root_resolved)
        project_dir_name = parsed_proj
        if project_path:
            if os.path.isabs(project_path):
                resolved_project_path = os.path.abspath(project_path)
            else:
                resolved_project_path = os.path.abspath(os.path.join(projects_root, project_path))
        else:
            resolved_project_path = os.path.abspath(os.path.join(projects_root, project_dir_name))

        if not Path(resolved_project_path).resolve().is_relative_to(Path(projects_root).resolve()):
            return f"Error: Security violation. Path '{resolved_project_path}' is outside of the configured root directory '{projects_root}'."

        resolved_project_path = str(Path(resolved_project_path).resolve())
            
        if not os.path.isdir(resolved_project_path):
            return f"Error: The resolved project directory '{resolved_project_path}' does not exist or is not a directory on the server."
            
        target_dir = resolved_project_path
    else:
        resolved_project_path = project_path
        path_source = "specified" if project_path else "database"
        
        if not resolved_project_path:
            try:
                from ..core.db import db
                db.connect()
                cursor = db.conn.cursor()
                try:
                    base_id = project_id.split(":", 1)[0] if ":" in project_id else project_id
                    cursor.execute(
                        db.translate_query("SELECT project_path FROM projects WHERE id = ? OR id LIKE ? ORDER BY updated_at DESC LIMIT 1;"),
                        (project_id, f"{base_id}%"),
                    )
                    row = cursor.fetchone()
                    if row and row[0]:
                        resolved_project_path = row[0]
                finally:
                    cursor.close()
            except Exception:
                pass

        if resolved_project_path:
            if not os.path.isdir(resolved_project_path):
                return f"Error: The {path_source} project path '{resolved_project_path}' does not exist or is not a directory on this machine."
            target_dir = resolved_project_path
        else:
            target_dir = os.getcwd()
        
    resolved_project_path = os.path.abspath(target_dir)

    is_server_project = parsed_proj in ["openmemory", "projectbrain", "test-project"]
    is_server_dir = False
    if not is_server_project:
        is_server_dir = os.path.exists(os.path.join(resolved_project_path, "src", "projectbrain", "main.py"))
        
    if is_server_dir and not is_server_project:
        return (
            f"Error: The sync tool is running on the remote server and tried to scan the server's own directory ({resolved_project_path}) instead of your local project.\n"
            f"To synchronize your local project '{project_id}' to the remote server, please run the command locally on your machine:\n"
            f"  python -m projectbrain.main codegraph-sync {project_id} {mem.url} /path/to/your/local/project"
        )

    if resolved_project_path:
        if os.path.isdir(resolved_project_path):
            db_path = os.path.join(resolved_project_path, ".codegraph", "codegraph.db")
        else:
            db_path = resolved_project_path
    else:
        db_path = os.path.join(os.getcwd(), ".codegraph", "codegraph.db")
        
    # Check if we should force the pure-Python parser
    force_python = os.getenv("PB_USE_PURE_PYTHON_PARSER", "false").lower() in ("true", "1", "yes")
    
    if not os.path.exists(db_path) or force_python:
        python_parser_run = False
        codegraph_bin = None
        if force_python:
            try:
                from extensions_mcp.codebase_migration_helper.python_codegraph import main as run_python_parser
                await asyncio.to_thread(run_python_parser, resolved_project_path)
                python_parser_run = True
            except Exception as py_err:
                return f"Error: Forced to use pure-Python parser, but execution failed: {str(py_err)}"
        else:
            # Check if codegraph command is available
            codegraph_bin = shutil.which("codegraph")
            if not codegraph_bin:
                # Check if automatic installation is allowed
                allow_auto = os.getenv("PB_ALLOW_AUTO_INSTALL", "false").lower() in ("true", "1", "yes")
                if allow_auto:
                    # Try to install it via npm globally
                    try:
                        res = subprocess.run(["npm", "install", "-g", "@colbymchenry/codegraph"], capture_output=True, text=True, timeout=120)
                        if res.returncode != 0:
                            # Fallback to pure-Python parser if npm install fails
                            try:
                                from extensions_mcp.codebase_migration_helper.python_codegraph import main as run_python_parser
                                await asyncio.to_thread(run_python_parser, resolved_project_path)
                                python_parser_run = True
                            except Exception as py_err:
                                return (
                                    f"Error: Codegraph database not found at {db_path}.\n"
                                    f"Automatic installation of 'codegraph' CLI failed, and Python fallback failed: {str(py_err)}.\n"
                                    f"Please install manually: npm install -g @colbymchenry/codegraph"
                                )
                        else:
                            # Re-check PATH
                            codegraph_bin = shutil.which("codegraph")
                            if not codegraph_bin:
                                # Fallback
                                try:
                                    from extensions_mcp.codebase_migration_helper.python_codegraph import main as run_python_parser
                                    await asyncio.to_thread(run_python_parser, resolved_project_path)
                                    python_parser_run = True
                                except Exception as py_err:
                                    return (
                                        f"Error: 'codegraph' executable is still not found in PATH after installation.\n"
                                        f"Fallback to Python codebase parser failed: {str(py_err)}."
                                    )
                    except Exception as inst_err:
                        # Fallback
                        try:
                            from extensions_mcp.codebase_migration_helper.python_codegraph import main as run_python_parser
                            await asyncio.to_thread(run_python_parser, resolved_project_path)
                            python_parser_run = True
                        except Exception as py_err:
                            return (
                                f"Error: Codegraph database not found at {db_path}.\n"
                                f"Attempted to install 'codegraph' CLI but failed: {str(inst_err)}, and Python fallback failed: {str(py_err)}."
                            )
                else:
                    # Fallback: Run pure-Python codebase parser
                    try:
                        from extensions_mcp.codebase_migration_helper.python_codegraph import main as run_python_parser
                        await asyncio.to_thread(run_python_parser, resolved_project_path)
                        python_parser_run = True
                    except Exception as py_err:
                        return (
                            f"Error: Codegraph database not found at {db_path} and 'codegraph' CLI is not installed.\n"
                            f"Attempted to fallback to the pure-Python codebase parser but failed: {str(py_err)}.\n"
                            f"Please install the dependency manually using:\n"
                            f"  npm install -g @colbymchenry/codegraph"
                        )
            else:
                # Already installed, fall through to run init below
                pass
        
        # Now run 'codegraph init' in the project directory if we have codegraph_bin and did not run the python parser
        if codegraph_bin and not python_parser_run:
            try:
                res_init = subprocess.run([codegraph_bin, "init"], cwd=resolved_project_path, capture_output=True, text=True, timeout=120)
                if res_init.returncode != 0:
                    return (
                        f"Error: Failed to initialize codegraph database via '{codegraph_bin} init' (exit code {res_init.returncode}) in directory {resolved_project_path}.\n"
                        f"Stdout: {res_init.stdout}\n"
                        f"Stderr: {res_init.stderr}"
                    )
            except Exception as init_err:
                return f"Error executing 'codegraph init' in directory {resolved_project_path}: {str(init_err)}"
            
        # Re-check db path existence
        if not os.path.exists(db_path):
            return f"Error: Finished running 'codegraph init' but codegraph database file was not created at {db_path}."
        
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        
        cursor.execute("SELECT id, kind, name, qualified_name, file_path, language, start_line, end_line, docstring, signature, updated_at FROM nodes;")
        nodes = [dict(row) for row in cursor.fetchall()]
        
        cursor.execute("SELECT id, source, target, kind, metadata, line, col FROM edges;")
        edges = [dict(row) for row in cursor.fetchall()]
        
        conn.close()
        
        # Auto-detect git branch if branch is not explicitly provided
        resolved_branch = branch
        if not resolved_branch and ":" in str(project_id or ""):
            resolved_branch = parsed_br
        if not resolved_branch:
            try:
                git_bin = shutil.which("git")
                if git_bin and os.path.exists(os.path.join(resolved_project_path, ".git")):
                    res_git = subprocess.run([git_bin, "rev-parse", "--abbrev-ref", "HEAD"], cwd=resolved_project_path, capture_output=True, text=True, timeout=5)
                    if res_git.returncode == 0:
                        resolved_branch = res_git.stdout.strip()
            except Exception:
                pass

        graph_proj = _format_graph_target(parsed_proj, eff_source)
        if resolved_branch:
            sync_project_id = f"{graph_proj}:{resolved_branch}"
        else:
            sync_project_id = graph_proj

        from ..server.routes.codegraph import sync_codegraph_data, SyncRequest
        import getpass

        resolved_author = author or os.getenv("PB_USER_NAME") or os.getenv("OM_USER_NAME") or os.getenv("USER") or getpass.getuser() or "anonymous-mcp"
        
        req = SyncRequest(
            project_id=sync_project_id,
            project_name=sync_project_id,
            nodes=nodes,
            edges=edges,
            author=resolved_author,
            project_path=resolved_project_path
        )
        
        if mem.mode == "remote":
            import httpx
            headers = {"Authorization": f"Bearer {mem.api_key}"} if mem.api_key else {}
            req_payload = req.dict()
            if eff_source:
                req_payload["source_id"] = eff_source
            if source_version is not None:
                req_payload["source_version"] = source_version
            req_payload["upgrade_mode"] = upgrade_mode
            req_payload["auto_link_sources"] = auto_link_sources
            async with httpx.AsyncClient() as client:
                resp = await client.post(
                    f"{mem.url}/codegraph/sync",
                    json=req_payload,
                    headers=headers,
                    timeout=120.0
                )
                resp.raise_for_status()
                res = resp.json()
        else:
            res = await sync_codegraph_data(req)
        
        mem_res = None
        if sync_memories:
            mem_res = await sync_codebase_memories(sync_project_id, resolved_project_path, base_branch=base_branch)
            res["memories"] = mem_res
            res["message"] = (
                f"Successfully synchronized {len(nodes)} nodes, {len(edges)} edges, "
                f"and ingested {mem_res['total_ingested']} codebase files as memories "
                f"(with {mem_res['total_errors']} errors)!"
            )
        elif base_branch and ":" in sync_project_id:
            proj, br = sync_project_id.split(":", 1)
            if br and br != base_branch:
                from ..core.db import register_memory_branch
                from ..memory.hsg import invalidate_query_cache
                register_memory_branch(proj, br, base_branch)
                invalidate_query_cache()

        if eff_source:
            res["source_id"] = eff_source
        if mem.mode != "remote":
            extra = _record_source_upgrade_and_auto_link(
                project_id=parsed_proj,
                source_id=eff_source,
                branch=resolved_branch or "main",
                source_version=source_version,
                upgrade_mode=upgrade_mode,
                auto_link_sources=auto_link_sources,
                workspace_path=resolved_project_path,
                nodes_delta=len(nodes),
                edges_delta=len(edges),
                docs_updated=(mem_res or {}).get("total_ingested", 0) if isinstance(mem_res, dict) else 0,
            )
            res.update(extra)

        return json.dumps(res, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error synchronizing codegraph: {str(e)}"

@mcp_server.tool(name="projectbrain_diff_project_versions", description="Compare codebase structural symbols (codegraph) and context memories between two versions/branches of a project.")
async def projectbrain_diff_project_versions(base_project_id: str, target_project_id: str) -> str:
    """
    Compare codebase structural symbols (codegraph) and context memories between two versions/branches of a project.
    
    Args:
        base_project_id: The base project ID (e.g. 'E-commerce-jp-vn:main')
        target_project_id: The target project ID to compare against (e.g. 'E-commerce-jp-vn:feature-x')
    """
    try:
        for cmp_proj in (base_project_id, target_project_id):
            clean_cmp = (cmp_proj or "").strip()
            if "::" in clean_cmp:
                clean_cmp = clean_cmp.split("::", 1)[0].strip()
            auth_err, _ = _check_mcp_auth_context(
                clean_cmp, write=False, tool_name="projectbrain_diff_project_versions"
            )
            if auth_err:
                return f"Error: {auth_err}"
        from ..server.routes.codegraph import diff_projects
        
        # 1. Diff codegraph
        cg_diff = await diff_projects(base_project_id, target_project_id)
        added_nodes = cg_diff.get("added", [])
        deleted_nodes = cg_diff.get("deleted", [])
        modified_nodes = cg_diff.get("modified", [])
        
        # 2. Diff memories
        base_mems = db.fetchall("SELECT id, content, tags, primary_sector FROM memories WHERE user_id = ?", (base_project_id,))
        target_mems = db.fetchall("SELECT id, content, tags, primary_sector FROM memories WHERE user_id = ?", (target_project_id,))
        
        base_mem_map = {m["content"].strip(): m for m in base_mems}
        target_mem_map = {m["content"].strip(): m for m in target_mems}
        
        mems_added = [m for content, m in target_mem_map.items() if content not in base_mem_map]
        mems_deleted = [m for content, m in base_mem_map.items() if content not in target_mem_map]
        
        # 3. Format markdown report
        lines = []
        lines.append(f"# Project Version Comparison: `{base_project_id}` vs `{target_project_id}`")
        lines.append(f"Comparison generated on: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        
        # 3.1 Code Graph Section
        lines.append("## 📊 Codebase Structure Changes (Codegraph)")
        
        # Added Nodes
        if added_nodes:
            lines.append(f"### 🟢 Added Symbols ({len(added_nodes)})")
            # Group by kind
            by_kind = {}
            for n in added_nodes:
                by_kind.setdefault(n["kind"], []).append(n)
            for kind, items in by_kind.items():
                lines.append(f"#### {kind.capitalize()}")
                for item in items:
                    sig = f" `{item['signature']}`" if item.get('signature') else ""
                    lines.append(f"- **{item['name']}** in `{item['file_path']}`{sig}")
        else:
            lines.append("### 🟢 Added Symbols: None")
            
        # Deleted Nodes
        if deleted_nodes:
            lines.append(f"\n### 🔴 Deleted Symbols ({len(deleted_nodes)})")
            by_kind = {}
            for n in deleted_nodes:
                by_kind.setdefault(n["kind"], []).append(n)
            for kind, items in by_kind.items():
                lines.append(f"#### {kind.capitalize()}")
                for item in items:
                    lines.append(f"- **{item['name']}** (previously in `{item['file_path']}`)")
        else:
            lines.append("\n### 🔴 Deleted Symbols: None")
            
        # Modified Nodes
        if modified_nodes:
            lines.append(f"\n### 🟡 Modified Symbols ({len(modified_nodes)})")
            for m in modified_nodes:
                node = m["node"]
                changes = ", ".join(m["changes"])
                lines.append(f"- **{node['name']}** (`{node['kind']}`) in `{node['file_path']}`")
                lines.append(f"  - *Changes*: {changes}")
                if "signature" in m["changes"] and node.get("signature"):
                    lines.append(f"  - *New signature*: `{node['signature']}`")
        else:
            lines.append("\n### 🟡 Modified Symbols: None")
            
        # 3.2 Memories Section
        lines.append("\n## 🧠 Cognitive Memory Changes (ProjectBrain)")
        
        if mems_added:
            lines.append(f"### 🟢 Added Memories ({len(mems_added)})")
            for m in mems_added:
                tags_str = f" [Tags: {m['tags']}]" if m.get('tags') else ""
                lines.append(f"- [{m['primary_sector']}] \"{m['content']}\"{tags_str}")
        else:
            lines.append("### 🟢 Added Memories: None")
            
        if mems_deleted:
            lines.append(f"\n### 🔴 Deleted Memories ({len(mems_deleted)})")
            for m in mems_deleted:
                tags_str = f" [Tags: {m['tags']}]" if m.get('tags') else ""
                lines.append(f"- [{m['primary_sector']}] \"{m['content']}\"{tags_str}")
        else:
            lines.append("\n### 🔴 Deleted Memories: None")
            
        return "\n".join(lines)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error performing project comparison: {str(e)}"

@mcp_server.tool(name="projectbrain_register_mcp", description="Register or update the projectbrain MCP server in Claude Desktop config.")
async def projectbrain_register_mcp_tool(
    transport_type: str,
    user_id: str = "default",
    tags: str = "source:mcp",
    sse_url: str = "http://localhost:8080/mcp/sse"
) -> str:
    """
    Register or update the projectbrain MCP server in Claude Desktop config.
    
    Args:
        transport_type: 'stdio' or 'sse'
        user_id: The default user ID/project ID.
        tags: Tags associated with the connection.
        sse_url: The SSE endpoint URL (if sse transport type is used).
    """
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."
        eff_reg_proj = (mcp_request_project_id.get() or "").strip() or (
            "" if user_id == "default" else str(user_id or "").strip()
        )
        auth_err, auth_info = _check_mcp_write_rbac(
            eff_reg_proj, tool_name="projectbrain_register_mcp"
        )
        if auth_err:
            return f"Error: {auth_err}"
        if (
            auth_info.get("authenticated")
            and str(auth_info.get("role") or "").strip().lower() != "admin"
        ):
            return "Error: Permission denied (403): Admin role is required to register MCP servers."
        from ..server.routes.mcp_registry import register_mcp, RegisterMCPRequest
        req = RegisterMCPRequest(
            transport_type=transport_type,
            user_id=user_id,
            tags=tags,
            sse_url=sse_url
        )
        res = register_mcp(req)
        return json.dumps(res, indent=2)
    except Exception as e:
        return f"Error registering MCP server: {str(e)}"

@mcp_server.tool(name="projectbrain_register_external_mcp", description="Register or update an external/backup MCP server in Claude Desktop config.")
async def projectbrain_register_external_mcp_tool(
    name: str,
    command: str,
    args: list = None,
    env: dict = None
) -> str:
    """
    Register or update an external/backup MCP server in Claude Desktop config.
    
    Args:
        name: Name of the external MCP server.
        command: Command to run (e.g. 'npx', 'python3').
        args: Command arguments list.
        env: Dictionary of environment variables.
    """
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."
        eff_ext_proj = (mcp_request_project_id.get() or "").strip()
        auth_err, auth_info = _check_mcp_write_rbac(
            eff_ext_proj, tool_name="projectbrain_register_external_mcp"
        )
        if auth_err:
            return f"Error: {auth_err}"
        if (
            auth_info.get("authenticated")
            and str(auth_info.get("role") or "").strip().lower() != "admin"
        ):
            return "Error: Permission denied (403): Admin role is required to register external MCP servers."
        from ..server.routes.mcp_registry import save_external_mcp_server, ExternalMCPRequest
        req = ExternalMCPRequest(
            name=name,
            command=command,
            args=args or [],
            env=env or {}
        )
        res = save_external_mcp_server(req)
        return json.dumps(res, indent=2)
    except Exception as e:
        return f"Error registering external MCP server: {str(e)}"

@mcp_server.tool(name="projectbrain_query_codegraph", description="Query ProjectBrain's codebase structure graph (codegraph) to find classes, functions, files, variables, clients, servers, and trace their connections (edges) in the project.")
async def projectbrain_query_codegraph(
    project_id: str = None,
    query: str = None,
    kinds: str = None,
    node_id: str = None,
    follow_connections: bool = False,
    source_id: Optional[str] = None,
    include_shared_docs: bool = True,
    relation_depth: int = 1,
) -> str:
    """
    Query ProjectBrain's codebase structure graph (codegraph) to find classes, functions, files, variables, clients, servers, and trace their connections (edges) in the project.
    
    Args:
        project_id: Unique identifier for the project (e.g. 'lasal-test:master'). If omitted, automatically resolved from the workspace/environment.
        query: Search term to match against symbol names, qualified names, or file paths.
        kinds: Comma-separated list of node kinds to filter by (e.g., 'class,function,method,file,variable,server,client').
        node_id: Specific node ID to fetch details for.
        follow_connections: If True, returns incoming and outgoing edges and connected nodes for the matching nodes or the specified node_id.
        source_id: Optional sub-source ID; routes lookup to `project_id@source_id`.
        include_shared_docs: Include shared document bindings for this project/source (default True).
        relation_depth: Cross-source relation expansion depth (default 1).
    """
    try:
        from ..core.tenant_manager import parse_tenant_spec, tenant_manager

        raw_uid = resolve_mcp_user_id(project_id)
        parsed_base, _, _ = parse_tenant_spec(
            raw_uid, default_branch="main", default_source=source_id
        )
        default_br = _resolve_mcp_project_root_branch(parsed_base)
        base_proj, parsed_src, parsed_br = parse_tenant_spec(
            raw_uid, default_branch=default_br, default_source=source_id
        )
        eff_source = (
            str(source_id).strip()
            if isinstance(source_id, str) and source_id.strip()
            else (parsed_src if parsed_src != "__default__" else None)
        )
        if eff_source == "__default__":
            eff_source = None

        graph_target = _format_graph_target(base_proj, eff_source)
        uid = f"{graph_target}:{parsed_br}" if ":" in str(raw_uid or "") else graph_target

        auth_err, _ = _check_mcp_auth_context(
            base_proj, write=False, tool_name="projectbrain_query_codegraph"
        )
        if auth_err:
            return f"Error: {auth_err}"

        db.connect()
        cursor = db.conn.cursor()
        
        nodes = []
        if node_id:
            # Query specific node
            if db.is_postgres:
                cursor.execute(
                    "SELECT id, kind, name, qualified_name, file_path, language, start_line, end_line, docstring, signature FROM project_nodes WHERE project_id = %s AND id = %s",
                    (uid, node_id)
                )
            else:
                cursor.execute(
                    "SELECT id, kind, name, qualified_name, file_path, language, start_line, end_line, docstring, signature FROM project_nodes WHERE project_id = ? AND id = ?",
                    (uid, node_id)
                )
            rows = cursor.fetchall()
            for r in rows:
                if db.is_postgres:
                    nodes.append({
                        "id": r[0], "kind": r[1], "name": r[2], "qualified_name": r[3],
                        "file_path": r[4], "language": r[5], "start_line": r[6], "end_line": r[7],
                        "docstring": r[8], "signature": r[9]
                    })
                else:
                    nodes.append(dict(r))
        else:
            # Query by text / kinds
            where_clauses = ["project_id = " + ("%s" if db.is_postgres else "?")]
            params = [uid]
            
            if query:
                where_clauses.append("(name LIKE " + ("%s" if db.is_postgres else "?") + 
                                     " OR qualified_name LIKE " + ("%s" if db.is_postgres else "?") + 
                                     " OR file_path LIKE " + ("%s" if db.is_postgres else "?") + ")")
                q_param = f"%{query}%"
                params.extend([q_param, q_param, q_param])
                
            if kinds:
                kind_list = [k.strip() for k in kinds.split(",") if k.strip()]
                if kind_list:
                    placeholders = ",".join(["%s" if db.is_postgres else "?"] * len(kind_list))
                    where_clauses.append(f"kind IN ({placeholders})")
                    params.extend(kind_list)
                    
            sql = f"""
                SELECT id, kind, name, qualified_name, file_path, language, 
                       start_line, end_line, docstring, signature 
                FROM project_nodes 
                WHERE {' AND '.join(where_clauses)} 
                LIMIT 100
            """
            cursor.execute(sql, params)
            rows = cursor.fetchall()
            for r in rows:
                if db.is_postgres:
                    nodes.append({
                        "id": r[0], "kind": r[1], "name": r[2], "qualified_name": r[3],
                        "file_path": r[4], "language": r[5], "start_line": r[6], "end_line": r[7],
                        "docstring": r[8], "signature": r[9]
                    })
                else:
                    nodes.append(dict(r))

        edges = []
        used_graphify_fallback = False
        if not nodes:
            try:
                store = _get_mcp_graph_store()
                try:
                    vis = store.to_legacy_visjs(project_id=graph_target, branch_name=parsed_br, query=query, kinds=kinds)
                finally:
                    store.close()
                if vis.get("nodes"):
                    nodes = vis["nodes"]
                    edges = vis.get("edges", [])
                    used_graphify_fallback = True
            except Exception:
                pass
                    
        if follow_connections and nodes and not used_graphify_fallback:
            node_ids = [n["id"] for n in nodes]
            if len(node_ids) > 0:
                # Query edges
                placeholders = ",".join(["%s" if db.is_postgres else "?"] * len(node_ids))
                edges_query = f"""
                    SELECT id, source, target, kind, metadata, line, col
                    FROM project_edges
                    WHERE project_id = {("%s" if db.is_postgres else "?")} 
                      AND (source IN ({placeholders}) OR target IN ({placeholders}))
                    LIMIT 150
                """
                edge_params = [uid] + node_ids + node_ids
                cursor.execute(edges_query, edge_params)
                rows_e = cursor.fetchall()
                for r in rows_e:
                    if db.is_postgres:
                        edges.append({
                            "id": r[0], "source": r[1], "target": r[2], "kind": r[3],
                            "metadata": json.loads(r[4]) if r[4] else None, "line": r[5], "col": r[6]
                        })
                    else:
                        d = dict(r)
                        if d.get("metadata"):
                            try:
                                d["metadata"] = json.loads(d["metadata"])
                            except:
                                pass
                        edges.append(d)
                        
        cursor.close()

        cross_source_relations: List[Dict[str, Any]] = []
        if follow_connections or (relation_depth and relation_depth > 0):
            try:
                rels = tenant_manager.list_cross_source_relations(
                    base_proj,
                    source_id=eff_source,
                    branch=parsed_br,
                )
                cross_source_relations = [r for r in rels if r.get("status") != "rejected"]
            except Exception:
                cross_source_relations = []

        shared_doc_bindings: List[Dict[str, Any]] = []
        if include_shared_docs:
            try:
                shared_doc_bindings = tenant_manager.list_shared_doc_bindings(
                    base_proj,
                    target_source_id=eff_source,
                    include_wildcard=True,
                )
            except Exception:
                shared_doc_bindings = []
        
        output: Dict[str, Any] = {
            "project_id": uid,
            "source_id": eff_source,
            "nodes_count": len(nodes),
            "edges_count": len(edges),
            "nodes": nodes,
            "edges": edges,
        }
        if cross_source_relations or follow_connections or (relation_depth and relation_depth > 0):
            output["cross_source_relations"] = cross_source_relations
        if include_shared_docs and shared_doc_bindings:
            output["shared_doc_bindings"] = shared_doc_bindings
        return _compact_mcp_payload(output, max_chars=_mcp_max_response_chars())
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error querying codegraph: {str(e)}"

# ---------------------------------------------------------------------------
# Graphify Engine FastMCP Integration (Hybrid Local / Remote Tools)
# ---------------------------------------------------------------------------

def is_pb_remote_mode() -> bool:
    return (
        os.getenv("PB_MODE", "local").lower() == "remote"
        or getattr(mem, "mode", "local") == "remote"
    )

def get_pb_server_url() -> str:
    url = (
        os.getenv("PB_URL")
        or os.getenv("PB_API_URL")
        or os.getenv("OM_URL")
        or os.getenv("OM_API_URL")
        or getattr(mem, "url", "http://localhost:8080")
    )
    return str(url).rstrip("/")

def get_pb_api_key() -> Optional[str]:
    return (
        os.getenv("PB_API_KEY")
        or os.getenv("OM_API_KEY")
        or getattr(mem, "api_key", None)
    )

def _get_mcp_graph_store():
    from ..graphify_engine.store import get_graph_store
    db_path = (
        os.getenv("PB_GRAPH_DB_PATH")
        or os.getenv("OM_GRAPH_DB_PATH")
        or os.getenv("PB_DB_PATH")
        or os.getenv("OM_DB_PATH")
    )
    if not db_path:
        try:
            from ..core.config import env
            db_url = getattr(env, "database_url", "")
            if db_url.startswith("sqlite:///"):
                db_path = db_url.replace("sqlite:///", "")
        except Exception:
            pass
    return get_graph_store(db_path=db_path)

def get_hybrid_resolver():
    from ..graphify_engine.hybrid_resolver import HybridResolver
    if is_pb_remote_mode():
        return HybridResolver(remote_url=get_pb_server_url(), api_token=get_pb_api_key())
    return HybridResolver(store=_get_mcp_graph_store())

@mcp_server.tool(
    name="projectbrain_hardware_status",
    description="Inspect read-only hardware acceleration (CUDA, Apple MPS, CPU, ONNX), OCR engines, Graphify compute backend, and local AI server readiness."
)
async def projectbrain_hardware_status(
    ocr_device: Optional[str] = None,
    graphify_device: Optional[str] = None,
    semantic_engine: Optional[str] = None,
) -> Dict[str, Any]:
    """Return combined OCR, Graphify GPU/CPU, and Local AI hardware readiness status."""
    try:
        eff_hw_proj = (mcp_request_project_id.get() or "").strip()
        auth_err, _ = _check_mcp_auth_context(
            eff_hw_proj, write=False, tool_name="projectbrain_hardware_status"
        )
        if auth_err:
            return {"status": "error", "error": auth_err}
        remote_url = os.getenv("PB_REMOTE_URL")
        if is_pb_remote_mode() or remote_url:
            import httpx

            server_url = (remote_url or get_pb_server_url()).rstrip("/")
            api_key = get_pb_api_key()
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            params: Dict[str, str] = {}
            if ocr_device is not None:
                params["ocr_device"] = ocr_device
            if graphify_device is not None:
                params["graphify_device"] = graphify_device
            if semantic_engine is not None:
                params["semantic_engine"] = semantic_engine
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.get(
                    f"{server_url}/graphify/hardware",
                    params=params,
                    headers=headers,
                )
                resp.raise_for_status()
                return resp.json()

        from ..server.routes.graphify import collect_hardware_status

        return await collect_hardware_status(
            ocr_device=ocr_device,
            graphify_device=graphify_device,
            semantic_engine=semantic_engine,
        )
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return {"status": "error", "error": str(e)}


_DOC_HUB_FALLBACK_EXTENSIONS = frozenset(
    {".md", ".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".csv", ".xml"}
)
_DOC_HUB_FALLBACK_IGNORED_DIRS = frozenset(
    {
        ".git",
        ".svn",
        ".hg",
        ".projectbrain",
        ".agents",
        ".gemini",
        "graphify-out",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "node_modules",
        ".venv",
        "venv",
        "env",
        ".tox",
        "dist",
        "build",
        ".eggs",
        "tools",
        "bin",
        "obj",
        "target",
        "coverage",
        ".next",
        ".nuxt",
        ".turbo",
        ".cache",
        ".idea",
        ".vscode",
        "vendor",
    }
)
_NON_WRITABLE_MCP_ROLES_OR_PERSONAS = frozenset({"reader", "trainee", "auditor", "client"})


def _parse_bool_flag(raw: Any, default: bool = True) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    s = str(raw).strip().lower()
    if s in ("true", "1", "yes", "on"):
        return True
    if s in ("false", "0", "no", "off"):
        return False
    return default


def _resolve_graphify_include_docs(
    include_docs: Optional[bool],
    *,
    route_docs_to_hub: bool = False,
) -> bool:
    """Resolve effective `include_docs` for CodeGraph extraction.

    When `route_docs_to_hub=True`, ALWAYS returns `False` so documents never pollute CodeGraph.
    When `include_docs is None`, respects `PB_DOC_SYNC_GRAPHIFY` (default `True`).
    """
    if route_docs_to_hub:
        return False
    if include_docs is not None:
        return bool(include_docs)
    return _parse_bool_flag(os.getenv("PB_DOC_SYNC_GRAPHIFY"), True)


def _parse_exclude_globs(raw_globs: Optional[Union[str, List[str]]]) -> List[str]:
    if raw_globs is None:
        return []
    if isinstance(raw_globs, str):
        return [g.strip() for g in raw_globs.split(",") if g.strip()]
    return [str(g).strip() for g in raw_globs if g and str(g).strip()]


def _check_mcp_write_rbac(
    resolved_project_id: str,
    *,
    tool_name: Optional[str] = None,
) -> Tuple[Optional[str], Dict[str, Any]]:
    """Enforce collaborator/admin write RBAC (explicitly rejecting reader/trainee/auditor/client/kb_reader/doc_reader)."""
    raw_req_role = mcp_request_role.get() or os.getenv("PB_MCP_ROLE")
    if raw_req_role is not None and str(raw_req_role).strip():
        norm_req_role = str(raw_req_role).strip().lower()
        if norm_req_role not in ("admin", "collaborator"):
            return (
                f"Permission denied: Role '{norm_req_role}' cannot perform mutating operations. "
                "Required role: collaborator or admin.",
                {},
            )

    auth_err, auth_info = _check_mcp_auth_context(
        resolved_project_id, write=True, allow_portal=False, tool_name=tool_name
    )
    if auth_err:
        return auth_err, auth_info

    if auth_info.get("authenticated"):
        membership_role = str(auth_info.get("project_membership_role") or "").strip().lower()
        if membership_role in ("kb_reader", "doc_reader"):
            return (
                f"Permission denied (403): Project membership '{membership_role}' is read-only "
                f"and cannot perform mutating operations on project '{resolved_project_id}'.",
                auth_info,
            )
        eff_role = str(
            auth_info.get("effective_project_role") or auth_info.get("role") or "reader"
        ).strip().lower()
        eff_persona = str(auth_info.get("primary_persona") or "").strip().lower()
        eff_caps = set(auth_info.get("capabilities") or ())

        if eff_role not in ("admin", "collaborator"):
            return (
                f"Permission denied: Role '{eff_role}' cannot perform mutating operations. "
                "Required role: collaborator or admin.",
                auth_info,
            )
        if eff_role != "admin" and (
            eff_persona in _NON_WRITABLE_MCP_ROLES_OR_PERSONAS
            or "portal:only" in eff_caps
        ):
            return (
                f"Permission denied: Persona '{eff_persona or 'client'}' cannot perform mutating operations. "
                "Required role: collaborator or admin.",
                auth_info,
            )

    return None, auth_info


def _validate_safe_dir_path(raw_path: str, field_name: str = "workspace_path") -> Path:
    """Validate an existing directory using `_validate_mcp_safe_path` plus symlink and directory checks."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    clean = raw_path.strip()
    expanded = Path(clean).expanduser()
    if expanded.is_symlink():
        raise ValueError(f"Symlink {field_name} is not permitted: {raw_path}")
    resolved = _validate_mcp_safe_path(clean)
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError(f"{field_name} does not exist or is not a directory: {raw_path}")
    return resolved


def _validate_safe_relative_file(root_dir: Path, rel_path: str) -> Path:
    """Resolve a relative file path strictly inside `root_dir`, rejecting traversal, symlinks, and escapes."""
    rel_clean = str(rel_path or "").replace("\\", "/").strip()
    if (
        not rel_clean
        or "\x00" in rel_clean
        or rel_clean.startswith("/")
        or (len(rel_clean) >= 2 and rel_clean[1] == ":")
    ):
        raise ValueError(f"Invalid relative file path: '{rel_path}'")

    parts = [p for p in Path(rel_clean).parts if p not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError(f"Path traversal blocked for '{rel_path}'")

    curr = root_dir
    for part in parts:
        curr = curr / part
        if curr.is_symlink():
            raise ValueError(f"Symlinks are not permitted: '{rel_path}'")

    resolved = curr.resolve()
    try:
        resolved.relative_to(root_dir)
    except ValueError as exc:
        raise ValueError(f"Path escapes base directory: '{rel_path}'") from exc

    if not resolved.exists() or not resolved.is_file():
        raise ValueError(f"Selected file does not exist: '{rel_path}'")
    return resolved


def _discover_docs_safe(
    root_dir: Path,
    *,
    scoped_paths: Optional[List[str]] = None,
    exclude_globs: Optional[List[str]] = None,
) -> List[str]:
    """Discover Document Hub-compatible docs inside `root_dir` with safe fallback if extractor helper is absent."""
    clean_globs = [g.strip() for g in (exclude_globs or []) if g and str(g).strip()]
    try:
        from ..graphify_engine.extractor import discover_workspace_docs

        return discover_workspace_docs(
            root_dir,
            scoped_paths=scoped_paths,
            exclude_globs=clean_globs or None,
        )
    except ImportError:
        pass

    candidate_files: List[Path] = []
    if scoped_paths:
        for raw_scope in scoped_paths:
            scope_str = str(raw_scope or "").strip()
            if not scope_str:
                continue
            cand = (root_dir / scope_str).resolve()
            try:
                cand.relative_to(root_dir)
            except ValueError:
                continue
            if cand.is_file():
                candidate_files.append(cand)
            elif cand.is_dir():
                for walk_root, dirs, files in os.walk(cand):
                    dirs[:] = [d for d in dirs if d not in _DOC_HUB_FALLBACK_IGNORED_DIRS]
                    for fname in files:
                        candidate_files.append(Path(walk_root) / fname)
    else:
        for walk_root, dirs, files in os.walk(root_dir):
            dirs[:] = [d for d in dirs if d not in _DOC_HUB_FALLBACK_IGNORED_DIRS]
            for fname in files:
                candidate_files.append(Path(walk_root) / fname)

    discovered = set()
    for fpath in candidate_files:
        if fpath.is_symlink() or not fpath.is_file():
            continue
        try:
            rel_path = fpath.resolve().relative_to(root_dir).as_posix()
        except ValueError:
            continue
        parent_parts = rel_path.split("/")[:-1]
        if any(part in _DOC_HUB_FALLBACK_IGNORED_DIRS for part in parent_parts):
            continue
        if fpath.suffix.lower() not in _DOC_HUB_FALLBACK_EXTENSIONS:
            continue
        basename = fpath.name
        if clean_globs and any(
            fnmatch.fnmatch(rel_path, pat) or fnmatch.fnmatch(basename, pat)
            for pat in clean_globs
        ):
            continue
        discovered.add(rel_path)
    return sorted(discovered)


async def _ingest_local_docs_to_hub(
    *,
    root_dir: Path,
    rel_files: List[str],
    project_id: str,
    branch: str,
    source_id: Optional[str],
    scope: str,
    doc_role: str,
    target_folder: str,
    preserve_subfolders: bool,
    auth_info: Dict[str, Any],
    strict_selection: bool = False,
) -> Dict[str, Any]:
    """Ingest local workspace/folder documents directly into Document Hub + Silent Background RAG (zero CodeGraph writes)."""
    eff_scope = (
        "project_shared"
        if (str(scope or "").strip().lower() == "project_shared" or source_id == "__shared__")
        else "source"
    )
    eff_source = "__shared__" if eff_scope == "project_shared" else source_id
    eff_doc_role = (doc_role or "guide").strip() or "guide"
    stripped_folder = (target_folder or "/").strip().strip("/")
    eff_folder = f"/{stripped_folder}" if stripped_folder else "/"

    max_mb = float(os.getenv("PB_MAX_UPLOAD_MB", "50"))
    max_bytes = int(max_mb * 1024 * 1024)

    file_tuples: List[Tuple[str, bytes]] = []
    rel_paths: List[str] = []
    pre_errors: List[Dict[str, Any]] = []
    seen_rel = set()

    for raw_rel in rel_files:
        rel_norm = str(raw_rel or "").replace("\\", "/").strip()
        if not strict_selection:
            rel_norm = rel_norm.lstrip("/")
        if not rel_norm or rel_norm in seen_rel:
            continue
        seen_rel.add(rel_norm)

        try:
            resolved_file = _validate_safe_relative_file(root_dir, rel_norm)
        except ValueError as ve:
            if strict_selection:
                raise
            pre_errors.append({"filename": rel_norm, "error": str(ve)})
            continue

        try:
            size_bytes = resolved_file.stat().st_size
            if size_bytes > max_bytes:
                err_msg = f"Payload Too Large: '{rel_norm}' exceeds {max_mb}MB limit"
                if strict_selection:
                    raise ValueError(err_msg)
                pre_errors.append({"filename": rel_norm, "error": err_msg})
                continue
            data = resolved_file.read_bytes()
        except Exception as read_exc:
            if strict_selection:
                raise
            pre_errors.append({"filename": rel_norm, "error": str(read_exc)})
            continue

        file_tuples.append((resolved_file.name, data))
        rel_paths.append(resolved_file.relative_to(root_dir).as_posix())

    if not file_tuples:
        return {
            "status": "completed" if not pre_errors else "partial",
            "mode": "remote" if is_pb_remote_mode() else "local",
            "project_id": project_id,
            "branch": branch,
            "source_id": eff_source,
            "scope": eff_scope,
            "doc_role": eff_doc_role,
            "folder_path": eff_folder,
            "preserve_subfolders": bool(preserve_subfolders),
            "graphify_synced": False,
            "doc_rag_only": True,
            "discovered_count": len(rel_files),
            "uploaded_count": 0,
            "skipped_unchanged_count": 0,
            "error_count": len(pre_errors),
            "uploaded": [],
            "skipped_unchanged": [],
            "errors": pre_errors,
        }

    actor_user = (
        str(
            auth_info.get("username")
            or os.getenv("PB_USER_NAME")
            or os.getenv("OM_USER_NAME")
            or os.getenv("USER")
            or "mcp"
        ).strip()
        or "mcp"
    )
    auth_method = str(auth_info.get("auth_method") or "mcp").strip() or "mcp"

    if is_pb_remote_mode():
        import httpx

        server_url = get_pb_server_url()
        api_key = get_pb_api_key()
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        multipart_files = [
            ("files", (fname, fbytes, "application/octet-stream"))
            for fname, fbytes in file_tuples
        ]
        form_data: Dict[str, Any] = {
            "project_id": project_id,
            "branch": branch,
            "scope": eff_scope,
            "doc_role": eff_doc_role,
            "folder_path": eff_folder,
            "relative_paths": json.dumps(rel_paths),
            "preserve_subfolders": "true" if preserve_subfolders else "false",
        }
        if eff_source is not None:
            form_data["source_id"] = eff_source

        async with httpx.AsyncClient(timeout=180.0) as client:
            resp = await client.post(
                f"{server_url}/sources/upload-batch",
                files=multipart_files,
                data=form_data,
                headers=headers,
            )
            resp.raise_for_status()
            batch_res = resp.json()
    else:
        from ..graphify_engine.doc_versioning import upload_batch_documents

        batch_res = await upload_batch_documents(
            files=file_tuples,
            project_id=project_id,
            branch=branch,
            source_id=eff_source,
            scope=eff_scope,
            doc_role=eff_doc_role,
            folder_path=eff_folder,
            actor_username=actor_user,
            auth_method=auth_method,
            relative_paths=rel_paths,
            preserve_subfolders=preserve_subfolders,
        )

    uploaded = list(batch_res.get("uploaded") or [])
    skipped_unchanged = list(batch_res.get("skipped_unchanged") or [])
    all_errors = pre_errors + list(batch_res.get("errors") or [])
    return {
        "status": "completed" if not all_errors else "partial",
        "mode": "remote" if is_pb_remote_mode() else "local",
        "project_id": project_id,
        "branch": branch,
        "source_id": eff_source,
        "scope": eff_scope,
        "doc_role": eff_doc_role,
        "folder_path": eff_folder,
        "preserve_subfolders": bool(preserve_subfolders),
        "graphify_synced": False,
        "doc_rag_only": True,
        "discovered_count": len(rel_files),
        "uploaded_count": len(uploaded),
        "skipped_unchanged_count": len(skipped_unchanged),
        "error_count": len(all_errors),
        "uploaded": uploaded,
        "skipped_unchanged": skipped_unchanged,
        "errors": all_errors,
    }


@mcp_server.tool(
    name="projectbrain_sync_graphify",
    description=(
        "Extract AST code graph via Graphify and synchronize to ProjectBrain local or remote graph store, "
        "with optional routing of workspace documents directly into Document Hub + Silent Background RAG "
        "(keeping CodeGraph free of doc pollution)."
    ),
    annotations=ToolAnnotations(readOnlyHint=False),
)
async def projectbrain_sync_graphify(
    workspace_path: str = ".",
    project_id: Optional[str] = None,
    branch: str = "main",
    scoped_paths: Optional[List[str]] = None,
    git_dirty_only: bool = False,
    local_only: bool = False,
    cluster: bool = True,
    include_docs: Optional[bool] = None,
    base_branch: Optional[str] = None,
    device: Optional[str] = None,
    workers: Optional[int] = None,
    semantic_engine: Optional[str] = None,
    source_id: Optional[str] = None,
    source_version: Optional[str] = None,
    upgrade_mode: str = "delta",
    auto_link_sources: bool = True,
    route_docs_to_hub: bool = False,
    doc_scope: str = "source",
    doc_folder: str = "/repo-docs",
    doc_role: str = "guide",
    doc_exclude: Optional[str] = None,
) -> str:
    """
    Extract AST code graph via Graphify and synchronize to ProjectBrain, optionally routing
    workspace documents into Document Hub + Silent Background RAG without polluting CodeGraph.
    """
    try:
        if (not local_only or route_docs_to_hub) and check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        eff_doc_scope = (doc_scope or "source").strip().lower() or "source"
        if eff_doc_scope not in ("source", "project_shared"):
            return (
                f"Error executing projectbrain_sync_graphify: Invalid doc_scope '{doc_scope}'. "
                "Must be 'source' or 'project_shared'."
            )

        resolved_ws = _validate_safe_dir_path(workspace_path, "workspace_path")
        if scoped_paths:
            for raw_sp in scoped_paths:
                sp_str = str(raw_sp or "").strip()
                if not sp_str:
                    continue
                if "\x00" in sp_str:
                    raise ValueError(f"Null byte is not allowed in scoped_paths: {raw_sp}")
                sp_norm = sp_str.replace("\\", "/")
                if ".." in Path(sp_str).parts or ".." in sp_norm.split("/"):
                    raise ValueError(f"Path traversal ('..') is not allowed in scoped_paths: {raw_sp}")
                cand_sp = (resolved_ws / sp_str).resolve()
                try:
                    cand_sp.relative_to(resolved_ws)
                except ValueError as exc:
                    raise ValueError(f"scoped_paths entry '{raw_sp}' escapes workspace_path") from exc

        from ..graphify_engine.extractor import GraphifyExtractor

        target_proj, target_source, target_branch = _resolve_project_source_branch(
            project_id, source_id=source_id, branch=branch
        )
        graph_target = _format_graph_target(target_proj, target_source)

        if not local_only or route_docs_to_hub:
            auth_err, auth_info = _check_mcp_write_rbac(
                target_proj, tool_name="projectbrain_sync_graphify"
            )
            if auth_err:
                return f"Error: {auth_err}"
        else:
            auth_err, auth_info = _check_mcp_auth_context(
                target_proj, write=False, tool_name="projectbrain_sync_graphify"
            )
            if auth_err:
                return f"Error: {auth_err}"

        eff_include_docs = _resolve_graphify_include_docs(
            include_docs, route_docs_to_hub=route_docs_to_hub
        )

        eff_device = device or "auto"
        eff_semantic_engine = semantic_engine or "auto"
        extractor = GraphifyExtractor(
            device=eff_device,
            workers=workers,
            semantic_engine=eff_semantic_engine,
        )
        delta = extractor.extract_workspace(
            workspace_path=str(resolved_ws),
            project_id=target_proj,
            branch=target_branch,
            scoped_paths=scoped_paths,
            git_dirty_only=git_dirty_only,
            include_docs=eff_include_docs,
            base_branch=base_branch,
            device=eff_device,
            workers=workers,
            semantic_engine=eff_semantic_engine,
        )

        if cluster and delta.nodes:
            try:
                delta = extractor.cluster_graph(
                    delta,
                    device=eff_device,
                    workers=workers,
                    semantic_engine=eff_semantic_engine,
                )
            except Exception as ce:
                logger.debug(f"Clustering skipped: {ce}")

        # Always save or update local partial graph cache
        local_file = extractor.save_local_partial_graph(
            delta,
            output_dir=os.path.join(str(resolved_ws), ".projectbrain", "local_graph")
        )

        is_partial = bool(scoped_paths or git_dirty_only or (base_branch and base_branch != target_branch))
        synced_files_list = [sf["file_path"] if isinstance(sf, dict) else str(sf) for sf in delta.synced_files]

        routed_docs_res: Optional[Dict[str, Any]] = None
        if route_docs_to_hub:
            exclude_list = _parse_exclude_globs(doc_exclude)
            discovered_docs = _discover_docs_safe(
                resolved_ws,
                scoped_paths=scoped_paths,
                exclude_globs=exclude_list,
            )
            routed_docs_res = await _ingest_local_docs_to_hub(
                root_dir=resolved_ws,
                rel_files=discovered_docs,
                project_id=target_proj,
                branch=target_branch,
                source_id="__shared__" if eff_doc_scope == "project_shared" else target_source,
                scope=eff_doc_scope,
                doc_role=doc_role,
                target_folder=doc_folder,
                preserve_subfolders=True,
                auth_info=auth_info,
                strict_selection=False,
            )

        if local_only:
            local_out: Dict[str, Any] = {
                "status": "cached_local",
                "project_id": target_proj,
                "branch": target_branch,
                "base_branch": base_branch,
                "local_path": local_file,
                "include_docs": eff_include_docs,
                "route_docs_to_hub": bool(route_docs_to_hub),
                "nodes_count": len(delta.nodes),
                "edges_count": len(delta.edges),
                "hyperedges_count": len(delta.hyperedges),
                "partial": is_partial,
                "codegraph": {
                    "status": "cached_local",
                    "project_id": target_proj,
                    "graph_target": graph_target,
                    "branch": target_branch,
                    "source_id": target_source,
                    "include_docs": eff_include_docs,
                    "nodes_count": len(delta.nodes),
                    "edges_count": len(delta.edges),
                    "hyperedges_count": len(delta.hyperedges),
                    "synced_files_count": len(synced_files_list),
                    "partial": is_partial,
                },
            }
            if target_source is not None:
                local_out["source_id"] = target_source
                local_out["source_version"] = source_version
                local_out["upgrade_mode"] = upgrade_mode
            if routed_docs_res is not None:
                local_out["routed_documents"] = routed_docs_res
            return json.dumps(local_out, indent=2)

        if is_pb_remote_mode():
            import httpx
            server_url = get_pb_server_url()
            api_key = get_pb_api_key()
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            payload: Dict[str, Any] = {
                "project_id": graph_target,
                "branch": target_branch,
                "base_branch": base_branch,
                "nodes": [n.to_dict() if hasattr(n, "to_dict") else n.model_dump() for n in delta.nodes],
                "edges": [e.to_dict() if hasattr(e, "to_dict") else e.model_dump() for e in delta.edges],
                "hyperedges": [h.to_dict() if hasattr(h, "to_dict") else h.model_dump() for h in delta.hyperedges],
                "node_tombstones": delta.node_tombstones,
                "edge_tombstones": delta.edge_tombstones,
                "hyperedge_tombstones": delta.hyperedge_tombstones,
                "synced_files": delta.synced_files,
                "deleted_files": delta.deleted_files,
                "partial": is_partial,
                "author": auth_info.get("username") or os.getenv("USER", "system"),
                "cluster": False,
                "upgrade_mode": upgrade_mode,
                "auto_link_sources": auto_link_sources,
            }
            if target_source is not None:
                payload["source_id"] = target_source
            if source_version is not None:
                payload["source_version"] = source_version
            if device is not None:
                payload["device"] = device
            if workers is not None:
                payload["workers"] = workers
            if semantic_engine is not None:
                payload["semantic_engine"] = semantic_engine
            async with httpx.AsyncClient(timeout=120.0) as client:
                resp = await client.post(f"{server_url}/graphify/sync", json=payload, headers=headers)
                resp.raise_for_status()
                remote_res = resp.json()
            if isinstance(remote_res, dict):
                remote_res["include_docs"] = eff_include_docs
                remote_res["route_docs_to_hub"] = bool(route_docs_to_hub)
                remote_res["codegraph"] = {
                    "status": remote_res.get("status", "synced"),
                    "project_id": target_proj,
                    "graph_target": graph_target,
                    "branch": target_branch,
                    "source_id": target_source,
                    "include_docs": eff_include_docs,
                    "nodes_count": len(delta.nodes),
                    "edges_count": len(delta.edges),
                    "hyperedges_count": len(delta.hyperedges),
                    "nodes_upserted": remote_res.get("nodes_upserted", len(delta.nodes)),
                    "edges_upserted": remote_res.get("edges_upserted", len(delta.edges)),
                    "synced_files_count": len(synced_files_list),
                    "partial": is_partial,
                }
                if routed_docs_res is not None:
                    remote_res["routed_documents"] = routed_docs_res
            return json.dumps(remote_res, indent=2)
        else:
            store = _get_mcp_graph_store()
            try:
                extra_sync = _filter_supported_kwargs(
                    store.sync_branch_delta,
                    {"source_id": target_source, "upgrade_mode": upgrade_mode},
                )
                res = store.sync_branch_delta(
                    project_id=graph_target,
                    branch_name=target_branch,
                    delta=delta,
                    partial=is_partial,
                    synced_files=synced_files_list,
                    deleted_files=delta.deleted_files,
                    author=auth_info.get("username") or os.getenv("USER", "system"),
                    base_branch=base_branch,
                    **extra_sync,
                )
                if base_branch and base_branch != target_branch:
                    try:
                        from ..core.db import register_memory_branch
                        from ..memory.hsg import invalidate_query_cache
                        register_memory_branch(graph_target, target_branch, base_branch)
                        invalidate_query_cache()
                    except Exception as me:
                        logger.debug(f"Memory branch registration skipped for {graph_target}:{target_branch}: {me}")
            finally:
                store.close()
            if isinstance(res, dict):
                if target_source is not None:
                    res["source_id"] = target_source
                res["include_docs"] = eff_include_docs
                res["route_docs_to_hub"] = bool(route_docs_to_hub)
                res["codegraph"] = {
                    "status": res.get("status", "synced"),
                    "project_id": target_proj,
                    "graph_target": graph_target,
                    "branch": target_branch,
                    "source_id": target_source,
                    "include_docs": eff_include_docs,
                    "nodes_count": len(delta.nodes),
                    "edges_count": len(delta.edges),
                    "hyperedges_count": len(delta.hyperedges),
                    "nodes_upserted": res.get("nodes_upserted", len(delta.nodes)),
                    "edges_upserted": res.get("edges_upserted", len(delta.edges)),
                    "synced_files_count": len(synced_files_list),
                    "partial": is_partial,
                }
                if routed_docs_res is not None:
                    res["routed_documents"] = routed_docs_res
                extra = _record_source_upgrade_and_auto_link(
                    project_id=target_proj,
                    source_id=target_source,
                    branch=target_branch,
                    source_version=source_version,
                    upgrade_mode=upgrade_mode,
                    auto_link_sources=auto_link_sources,
                    workspace_path=str(resolved_ws),
                    nodes_delta=len(delta.nodes),
                    edges_delta=len(delta.edges),
                    docs_updated=(routed_docs_res.get("uploaded_count", 0) if routed_docs_res else 0),
                )
                res.update(extra)
            return json.dumps(res, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_sync_graphify: {str(e)}"


@mcp_server.tool(
    name="projectbrain_ingest_docs_folder",
    description=(
        "Ingest a dedicated local/workspace documents folder directly into ProjectBrain Document Hub "
        "and Silent Background RAG (zero CodeGraph pollution). Supports subfolder preservation, "
        "glob exclusions, explicit file selection, and source or project_shared scoping."
    ),
    annotations=ToolAnnotations(readOnlyHint=False),
)
async def projectbrain_ingest_docs_folder(
    project_id: str,
    folder_path_on_disk: str,
    branch: str = "main",
    source_id: Optional[str] = None,
    scope: str = "project_shared",
    doc_role: str = "spec",
    target_folder: str = "/docs",
    preserve_subfolders: bool = True,
    exclude_globs: Optional[Union[str, List[str]]] = None,
    selected_files: Optional[List[str]] = None,
) -> str:
    """
    Ingest a dedicated documents folder directly into Document Hub + Silent Background RAG
    without polluting CodeGraph.
    """
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        eff_scope_in = (scope or "project_shared").strip().lower() or "project_shared"
        if eff_scope_in not in ("source", "project_shared"):
            return (
                f"Error executing projectbrain_ingest_docs_folder: Invalid scope '{scope}'. "
                "Must be 'source' or 'project_shared'."
            )

        target_proj, target_source, target_branch = _resolve_project_source_branch(
            project_id, source_id=source_id, branch=branch, scope=eff_scope_in
        )
        eff_scope = (
            "project_shared"
            if (eff_scope_in == "project_shared" or target_source == "__shared__")
            else "source"
        )
        eff_source = "__shared__" if eff_scope == "project_shared" else target_source

        auth_err, auth_info = _check_mcp_write_rbac(
            target_proj, tool_name="projectbrain_ingest_docs_folder"
        )
        if auth_err:
            return f"Error: {auth_err}"

        resolved_dir = _validate_safe_dir_path(folder_path_on_disk, "folder_path_on_disk")
        clean_globs = _parse_exclude_globs(exclude_globs)

        if selected_files is not None:
            if not selected_files:
                return "Error executing projectbrain_ingest_docs_folder: selected_files must include at least one file."
            validated_rels: List[str] = []
            seen_sel = set()
            for raw_rel in selected_files:
                rel_norm = str(raw_rel or "").replace("\\", "/").strip()
                resolved_f = _validate_safe_relative_file(resolved_dir, rel_norm)
                posix_rel = resolved_f.relative_to(resolved_dir).as_posix()
                if posix_rel in seen_sel:
                    continue
                seen_sel.add(posix_rel)
                if clean_globs and any(
                    fnmatch.fnmatch(posix_rel, pat) or fnmatch.fnmatch(resolved_f.name, pat)
                    for pat in clean_globs
                ):
                    continue
                validated_rels.append(posix_rel)
            target_rel_files = validated_rels
            strict_sel = True
        else:
            target_rel_files = _discover_docs_safe(
                resolved_dir,
                scoped_paths=None,
                exclude_globs=clean_globs,
            )
            strict_sel = False

        ingest_res = await _ingest_local_docs_to_hub(
            root_dir=resolved_dir,
            rel_files=target_rel_files,
            project_id=target_proj,
            branch=target_branch,
            source_id=eff_source,
            scope=eff_scope,
            doc_role=doc_role,
            target_folder=target_folder,
            preserve_subfolders=preserve_subfolders,
            auth_info=auth_info,
            strict_selection=strict_sel,
        )
        ingest_res["folder_path_on_disk"] = str(resolved_dir)
        ingest_res["target_folder"] = ingest_res.get("folder_path")
        return json.dumps(ingest_res, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_ingest_docs_folder: {str(e)}"

@mcp_server.tool(
    name="projectbrain_query_graphify",
    description="Query ProjectBrain Graphify hybrid graph with actions: query, trace, impact, callers, callees, node, god_nodes, community."
)
async def projectbrain_query_graphify(
    query: str,
    project_id: Optional[str] = None,
    branch: Optional[str] = None,
    action: str = "query",
    target_symbol: Optional[str] = None,
    mode: str = "bfs",
    max_hops: int = 3,
    budget: int = 2500,
    source_id: Optional[str] = None,
    include_shared_docs: bool = True,
    relation_depth: int = 1,
) -> str:
    """
    Query ProjectBrain Graphify hybrid graph with various graph analytics and traversal actions.
    """
    try:
        target_proj, target_source, target_branch = _resolve_project_source_branch(
            project_id, source_id=source_id, branch=branch
        )
        graph_target = _format_graph_target(target_proj, target_source)

        auth_err, _ = _check_mcp_auth_context(
            target_proj, write=False, tool_name="projectbrain_query_graphify"
        )
        if auth_err:
            return f"Error: {auth_err}"

        resolver = get_hybrid_resolver()
        try:
            act = (action or "query").lower().strip()

            if act == "query":
                extra_q = _filter_supported_kwargs(
                    resolver.query,
                    {
                        "source_id": target_source,
                        "include_shared_docs": include_shared_docs,
                        "relation_depth": relation_depth,
                    },
                )
                q_proj = target_proj if "source_id" in extra_q else graph_target
                res = resolver.query(
                    project_id=q_proj,
                    query_text=query,
                    branch=target_branch,
                    mode=mode,
                    budget=budget,
                    **extra_q,
                )
            elif act == "trace":
                res = resolver.trace_path(
                    project_id=graph_target,
                    source_id=query,
                    target_id=target_symbol or "",
                    branch=target_branch,
                )
            elif act == "impact":
                res = resolver.get_impact_radius(
                    project_id=graph_target,
                    node_id=query,
                    max_hops=max_hops,
                    branch=target_branch,
                )
            elif act == "callers":
                res = resolver.get_callers(
                    project_id=graph_target,
                    node_id=query,
                    branch=target_branch,
                )
            elif act == "callees":
                res = resolver.get_callees(
                    project_id=graph_target,
                    node_id=query,
                    branch=target_branch,
                )
            elif act == "node":
                res = resolver.get_node_details(
                    project_id=graph_target,
                    node_id=query,
                    branch=target_branch,
                )
            elif act == "god_nodes":
                top_n = max_hops if max_hops > 0 else 10
                res = resolver.get_god_nodes(
                    project_id=graph_target,
                    branch=target_branch,
                    top_k=top_n,
                )
            elif act == "community":
                comm_id = int(query) if query.isdigit() else 0
                res = resolver.get_community(
                    project_id=graph_target,
                    community_id=comm_id,
                    branch=target_branch,
                )
            else:
                return f"Error: Unknown action '{action}'. Supported actions: query, trace, impact, callers, callees, node, god_nodes, community."

            if isinstance(res, dict) and relation_depth and relation_depth > 0 and "cross_source_relations" not in res:
                try:
                    from ..core.tenant_manager import tenant_manager
                    rels = tenant_manager.list_cross_source_relations(
                        target_proj, source_id=target_source, branch=target_branch
                    )
                    res["cross_source_relations"] = [r for r in rels if r.get("status") != "rejected"]
                except Exception:
                    pass

            return _compact_mcp_payload(res, max_chars=_mcp_max_response_chars())
        finally:
            if getattr(resolver, "store", None) is not None:
                resolver.store.close()
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_query_graphify: {str(e)}"

@mcp_server.tool(
    name="projectbrain_local_graphify_diff",
    description="Compute structural difference between local uncommitted graph and remote server branch/root overlay."
)
async def projectbrain_local_graphify_diff(
    workspace_path: str = ".",
    project_id: Optional[str] = None,
    branch: str = "main",
    scoped_paths: Optional[List[str]] = None,
    git_dirty_only: bool = False,
    refresh_local: bool = True
) -> str:
    """
    Compute structural difference between local uncommitted graph and remote server branch/root overlay.
    """
    try:
        from ..graphify_engine.extractor import GraphifyExtractor
        resolved_proj = resolve_mcp_user_id(project_id)
        if ":" in resolved_proj:
            p_parts = resolved_proj.split(":", 1)
            target_proj = p_parts[0]
            target_branch = branch if branch != "main" else (p_parts[1] or "main")
        else:
            target_proj = resolved_proj
            target_branch = branch or "main"

        auth_err, _ = _check_mcp_auth_context(
            target_proj, write=False, tool_name="projectbrain_local_graphify_diff"
        )
        if auth_err:
            return f"Error: {auth_err}"

        extractor = GraphifyExtractor()
        if refresh_local:
            delta = extractor.extract_workspace(
                workspace_path=workspace_path,
                project_id=target_proj,
                branch=target_branch,
                scoped_paths=scoped_paths,
                git_dirty_only=git_dirty_only,
            )
            extractor.save_local_partial_graph(
                delta,
                output_dir=os.path.join(workspace_path, ".projectbrain", "local_graph")
            )

        local_path = os.path.join(workspace_path, ".projectbrain", "local_graph", "partial_graph.json")
        resolver = get_hybrid_resolver()
        try:
            res = resolver.diff_local_vs_remote(
                project_id=target_proj,
                branch=target_branch,
                local_path=local_path if os.path.exists(local_path) else None,
            )
            return json.dumps(res, default=_json_default, indent=2)
        finally:
            if getattr(resolver, "store", None) is not None:
                resolver.store.close()
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_local_graphify_diff: {str(e)}"

@mcp_server.tool(
    name="projectbrain_hybrid_query",
    description="Execute 3-tier Hybrid Knowledge Base query combining Graphify structural graph traversal and HSG cognitive memories.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_hybrid_query(
    query: str,
    project_id: Optional[str] = None,
    branch: Optional[str] = None,
    local_path: Optional[str] = None,
    include_memories: bool = True,
    mode: str = "bfs",
    budget: int = 2500,
    source_id: Optional[str] = None,
    include_shared_docs: bool = True,
    relation_depth: int = 1,
    relation_types: Optional[List[str]] = None,
    doc_keys: Optional[List[str]] = None,
    working_set_id: Optional[str] = None,
) -> str:
    """
    Execute 3-tier Hybrid Knowledge Base query combining Graphify structural graph traversal and HSG cognitive memories.
    """
    try:
        target_proj, target_source, target_branch = _resolve_project_source_branch(
            project_id, source_id=source_id, branch=branch
        )
        scope_err, active_scope, eff_doc_keys, eff_denied_doc_keys = _resolve_query_doc_scope(
            target_proj=target_proj,
            target_branch=target_branch,
            target_source=target_source,
            doc_keys=doc_keys,
            working_set_id=working_set_id,
            tool_name="projectbrain_hybrid_query",
        )
        if scope_err:
            return f"Error: {scope_err}"

        if is_pb_remote_mode():
            import httpx
            server_url = get_pb_server_url()
            api_key = get_pb_api_key()
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            payload: Dict[str, Any] = {
                "project_id": target_proj,
                "query": query,
                "branch": target_branch,
                "local_path": local_path,
                "include_memories": include_memories,
                "mode": mode,
                "budget": budget,
                "include_shared_docs": include_shared_docs,
                "relation_depth": relation_depth,
            }
            if target_source is not None:
                payload["source_id"] = target_source
            if relation_types is not None:
                payload["relation_types"] = relation_types
            if eff_doc_keys is not None:
                payload["doc_keys"] = eff_doc_keys
            if working_set_id is not None and str(working_set_id).strip():
                payload["working_set_id"] = str(working_set_id).strip()
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(
                    f"{server_url}/graphify/hybrid-query",
                    json=payload,
                    headers=headers,
                )
                resp.raise_for_status()
                return _compact_mcp_payload(resp.json(), max_chars=_mcp_max_response_chars())

        graph_target = _format_graph_target(target_proj, target_source)
        resolver = get_hybrid_resolver()
        try:
            extra_q = _filter_supported_kwargs(
                resolver.query,
                {
                    "source_id": target_source,
                    "include_shared_docs": include_shared_docs,
                    "relation_depth": relation_depth,
                    "relation_types": relation_types,
                    "doc_keys": eff_doc_keys,
                    "denied_doc_keys": eff_denied_doc_keys,
                },
            )
            q_proj = target_proj if "source_id" in extra_q else graph_target
            graph_res = resolver.query(
                project_id=q_proj,
                query_text=query,
                branch=target_branch,
                local_path=local_path,
                mode=mode,
                budget=budget,
                **extra_q,
            )
        finally:
            if getattr(resolver, "store", None) is not None:
                resolver.store.close()

        memories: List[Dict[str, Any]] = []
        if include_memories:
            mem_user_id = _format_mem_user_id(target_proj, target_branch, source_id=target_source)
            try:
                mem_filters: Dict[str, Any] = {}
                if (
                    target_source is not None
                    or include_shared_docs is not True
                    or relation_depth != 1
                    or relation_types is not None
                ):
                    if target_source is not None:
                        mem_filters["source_id"] = target_source
                    mem_filters["include_shared_docs"] = include_shared_docs
                    mem_filters["relation_depth"] = relation_depth
                    if relation_types is not None:
                        mem_filters["relation_types"] = relation_types
                if eff_doc_keys is not None:
                    mem_filters["doc_keys"] = eff_doc_keys
                if eff_denied_doc_keys:
                    mem_filters["denied_doc_keys"] = eff_denied_doc_keys
                memories = await mem.search(query=query, user_id=mem_user_id, limit=5, **mem_filters)
            except Exception as me:
                logger.debug(f"Memory search error in hybrid query: {me}")

        cross_source_relations: List[Dict[str, Any]] = list(graph_res.get("cross_source_relations") or [])
        if not cross_source_relations and relation_depth and relation_depth > 0:
            try:
                from ..core.tenant_manager import tenant_manager
                rels = tenant_manager.list_cross_source_relations(
                    target_proj,
                    source_id=target_source,
                    branch=target_branch,
                )
                if relation_types:
                    allowed_rt = {rt.strip() for rt in relation_types if rt and rt.strip()}
                    rels = [r for r in rels if r.get("relation_type") in allowed_rt]
                cross_source_relations = [r for r in rels if r.get("status") != "rejected"]
            except Exception as rel_exc:
                logger.debug(f"Cross-source relations lookup skipped in hybrid query: {rel_exc}")

        matched_nodes = _filter_graph_nodes_by_doc_scope(
            list(graph_res.get("nodes", [])),
            eff_doc_keys,
            eff_denied_doc_keys,
        )
        linked_doc_chunks = [
            n for n in matched_nodes
            if n.get("file_type") == "document" or "chunk_id" in (n.get("metadata") or {})
        ]
        shared_doc_chunks = _filter_graph_nodes_by_doc_scope(
            list(graph_res.get("shared_doc_chunks") or []),
            eff_doc_keys,
            eff_denied_doc_keys,
        )
        if not shared_doc_chunks:
            shared_doc_chunks = [
                n for n in linked_doc_chunks
                if n.get("source_id") == "__shared__"
                or n.get("scope") == "project_shared"
                or (n.get("metadata") or {}).get("scope") == "project_shared"
            ]
        output: Dict[str, Any] = {
            "query": query,
            "project_id": target_proj,
            "branch": target_branch,
            "source_id": target_source,
            "include_shared_docs": include_shared_docs,
            "relation_depth": relation_depth,
            "relation_types": relation_types,
            "graph_summary": graph_res.get("context_markdown", ""),
            "matched_nodes": matched_nodes,
            "linked_doc_chunks": linked_doc_chunks,
            "shared_doc_chunks": shared_doc_chunks,
            "cross_source_relations": cross_source_relations,
            "traversal_stats": graph_res.get("tier_breakdown", {}),
            "cognitive_memories_count": len(memories),
            "cognitive_memories": memories,
        }
        if active_scope is not None:
            output["active_scope"] = active_scope
        return _compact_mcp_payload(output, max_chars=_mcp_max_response_chars())
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_hybrid_query: {str(e)}"

@mcp_server.tool(
    name="projectbrain_upload_document",
    description="Process and ingest multimodal document (.pdf, .docx, .xlsx, .pptx, .csv, .md, images) into Graphify and ProjectBrain memory with versioned pre-OCR delta reuse."
)
async def projectbrain_upload_document(
    file_path: str,
    project_id: Optional[str] = None,
    branch: str = "main",
    author: Optional[str] = None,
    tags: Optional[List[str]] = None,
    push_to_server: Optional[bool] = None,
    doc_key: Optional[str] = None,
    doc_version: Optional[str] = None,
    base_version: Optional[str] = None,
    base_branch: Optional[str] = None,
    ocr_engine: Optional[str] = None,
    ocr_device: Optional[str] = None,
    local_ai_model: Optional[str] = None,
    local_ai_url: Optional[str] = None,
    source_id: Optional[str] = None,
    scope: str = "source",
    doc_role: str = "general",
) -> str:
    """
    Process and ingest multimodal document into Graphify and ProjectBrain memory.
    """
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        from ..graphify_engine.doc_pipeline import DocumentPipeline
        from ..graphify_engine.doc_versioning import ingest_document_versioned
        from ..graphify_engine.models import GraphDelta

        target_proj, target_source, target_branch = _resolve_project_source_branch(
            project_id, source_id=source_id, branch=branch, scope=scope
        )
        auth_err, _ = _check_mcp_write_rbac(
            target_proj, tool_name="projectbrain_upload_document"
        )
        if auth_err:
            return f"Error: {auth_err}"
        eff_scope = "project_shared" if (scope == "project_shared" or target_source == "__shared__") else (scope or "source")
        eff_source = "__shared__" if eff_scope == "project_shared" else target_source
        eff_doc_role = (doc_role or "general").strip() or "general"
        graph_target = _format_graph_target(target_proj, eff_source, eff_scope)

        pipeline = DocumentPipeline()
        process_kwargs: Dict[str, Any] = dict(
            file_path=file_path,
            project_id=target_proj,
            branch=target_branch,
            author=author,
            tags=tags,
            doc_key=doc_key,
            doc_version=doc_version,
            base_version=base_version,
            base_branch=base_branch,
        )
        if ocr_engine is not None:
            process_kwargs["ocr_engine"] = ocr_engine
        if ocr_device is not None:
            process_kwargs["ocr_device"] = ocr_device
        if local_ai_model is not None:
            process_kwargs["local_ai_model"] = local_ai_model
        if local_ai_url is not None:
            process_kwargs["local_ai_url"] = local_ai_url
        payload = await pipeline.process_file(**process_kwargs)

        should_push = push_to_server if push_to_server is not None else is_pb_remote_mode()
        if should_push:
            payload["doc_key"] = doc_key or payload["document"].get("doc_key")
            payload["doc_version"] = doc_version or payload["document"].get("doc_version")
            payload["base_version"] = base_version
            payload["base_branch"] = base_branch or payload["document"].get("base_branch")
            payload["source_id"] = eff_source
            payload["scope"] = eff_scope
            payload["doc_role"] = eff_doc_role
            if eff_source is not None:
                payload["document"]["source_id"] = eff_source
            payload["document"]["scope"] = eff_scope
            payload["document"]["doc_role"] = eff_doc_role
            if ocr_engine is not None:
                payload["document"]["ocr_engine"] = ocr_engine
            if ocr_device is not None:
                payload["document"]["ocr_device"] = ocr_device
            if local_ai_model is not None:
                payload["document"]["local_ai_model"] = local_ai_model
            if local_ai_url is not None:
                payload["document"]["local_ai_url"] = local_ai_url
            res = await pipeline.push_processed_to_server(
                server_url=get_pb_server_url(),
                payload=payload,
                token=get_pb_api_key(),
            )
            return json.dumps(res, indent=2)
        else:
            doc = payload["document"]
            extra_ingest = _filter_supported_kwargs(
                ingest_document_versioned,
                {
                    "source_id": eff_source,
                    "scope": eff_scope,
                    "doc_role": eff_doc_role,
                },
            )
            ver_res = await ingest_document_versioned(
                filename=doc.get("filename") or str(file_path),
                markdown_content=doc.get("markdown_content", ""),
                precomputed_units=doc.get("units") or None,
                project_id=target_proj,
                branch=target_branch,
                author=author,
                tags=tags or ["document"],
                doc_key=doc_key or doc.get("doc_key"),
                doc_version=doc_version or doc.get("doc_version"),
                base_version=base_version,
                base_branch=base_branch or doc.get("base_branch"),
                **extra_ingest,
            )

            delta_dict = payload["graph_delta"]
            delta = GraphDelta(
                project_id=target_proj,
                branch=target_branch,
                nodes=delta_dict.get("nodes", []),
                edges=delta_dict.get("edges", []),
                hyperedges=delta_dict.get("hyperedges", []),
                node_tombstones=delta_dict.get("node_tombstones", []),
                edge_tombstones=delta_dict.get("edge_tombstones", []),
                hyperedge_tombstones=delta_dict.get("hyperedge_tombstones", []),
                synced_files=delta_dict.get("synced_files", []),
            )
            store = _get_mcp_graph_store()
            try:
                sync_res = store.sync_branch_delta(
                    project_id=graph_target,
                    branch_name=target_branch,
                    delta=delta,
                    partial=True,
                    synced_files=[str(file_path)],
                    author=author or "system",
                    base_branch=ver_res.get("base_branch") or base_branch,
                )
            finally:
                store.close()
            return json.dumps({
                "status": "success",
                "mode": "local",
                "project_id": target_proj,
                "branch": target_branch,
                "source_id": eff_source,
                "scope": eff_scope,
                "doc_role": eff_doc_role,
                "memories_created": ver_res["memories_created"],
                "nodes_upserted": sync_res.get("nodes_upserted", len(delta.nodes)),
                "edges_upserted": sync_res.get("edges_upserted", len(delta.edges)),
                "doc_key": ver_res["doc_key"],
                "doc_version": ver_res["doc_version"],
                "parent_version": ver_res["parent_version"],
                "base_branch": ver_res["base_branch"],
                "total_units": ver_res["total_units"],
                "reused_units": ver_res["reused_units"],
                "new_units": ver_res["new_units"],
                "deleted_units": ver_res["deleted_units"],
            }, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_upload_document: {str(e)}"

@mcp_server.tool(
    name="projectbrain_push_processed_document",
    description="Directly push pre-extracted document Markdown and Graphify entities to ProjectBrain server or local memory with versioning."
)
async def projectbrain_push_processed_document(
    filename: str,
    markdown_content: str,
    project_id: Optional[str] = None,
    branch: str = "main",
    author: Optional[str] = None,
    tags: Optional[List[str]] = None,
    server_url: Optional[str] = None,
    doc_key: Optional[str] = None,
    doc_version: Optional[str] = None,
    base_version: Optional[str] = None,
    base_branch: Optional[str] = None,
    source_id: Optional[str] = None,
    scope: str = "source",
    doc_role: str = "general",
) -> str:
    """
    Directly push pre-extracted document Markdown and Graphify entities to ProjectBrain server or local memory.
    """
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        from ..graphify_engine.extractor import GraphifyExtractor
        from ..graphify_engine.doc_versioning import ingest_document_versioned
        from ..utils.chunking import chunk_text

        target_proj, target_source, target_branch = _resolve_project_source_branch(
            project_id, source_id=source_id, branch=branch, scope=scope
        )
        auth_err, _ = _check_mcp_write_rbac(
            target_proj, tool_name="projectbrain_push_processed_document"
        )
        if auth_err:
            return f"Error: {auth_err}"
        eff_scope = "project_shared" if (scope == "project_shared" or target_source == "__shared__") else (scope or "source")
        eff_source = "__shared__" if eff_scope == "project_shared" else target_source
        eff_doc_role = (doc_role or "general").strip() or "general"
        graph_target = _format_graph_target(target_proj, eff_source, eff_scope)

        import hashlib
        sha256 = hashlib.sha256(markdown_content.encode("utf-8")).hexdigest()
        extractor = GraphifyExtractor()
        doc_metadata: Dict[str, Any] = {
            "author": author or "system",
            "sha256": sha256,
            "file_type": "document",
            "scope": eff_scope,
            "doc_role": eff_doc_role,
        }
        if eff_source is not None:
            doc_metadata["source_id"] = eff_source
        delta = extractor.extract_document_graph(
            file_path=filename,
            markdown_content=markdown_content,
            project_id=target_proj,
            branch=target_branch,
            metadata=doc_metadata,
        )

        raw_chunks = chunk_text(markdown_content, tgt=768, ovr=0.1)
        chunks = [{"content": c["text"], "chunk_id": f"p_{i+1}", "tags": tags or ["document"]} for i, c in enumerate(raw_chunks)]

        payload: Dict[str, Any] = {
            "project_id": target_proj,
            "branch": target_branch,
            "doc_key": doc_key,
            "doc_version": doc_version,
            "base_version": base_version,
            "base_branch": base_branch,
            "source_id": eff_source,
            "scope": eff_scope,
            "doc_role": eff_doc_role,
            "document": {
                "filename": filename,
                "sha256": sha256,
                "author": author or "system",
                "file_type": "document",
                "markdown_content": markdown_content,
                "chunks": chunks,
                "doc_key": doc_key,
                "doc_version": doc_version,
                "base_version": base_version,
                "base_branch": base_branch,
                "source_id": eff_source,
                "scope": eff_scope,
                "doc_role": eff_doc_role,
            },
            "graph_delta": delta.to_dict() if hasattr(delta, "to_dict") else delta.model_dump(),
        }

        target_url = server_url or (get_pb_server_url() if is_pb_remote_mode() else None)
        if target_url:
            import httpx
            headers = {"Authorization": f"Bearer {get_pb_api_key()}"} if get_pb_api_key() else {}
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(f"{target_url.rstrip('/')}/sources/push-processed", json=payload, headers=headers)
                resp.raise_for_status()
                return json.dumps(resp.json(), indent=2)
        else:
            extra_ingest = _filter_supported_kwargs(
                ingest_document_versioned,
                {
                    "source_id": eff_source,
                    "scope": eff_scope,
                    "doc_role": eff_doc_role,
                },
            )
            ver_res = await ingest_document_versioned(
                filename=filename,
                markdown_content=markdown_content,
                project_id=target_proj,
                branch=target_branch,
                author=author,
                tags=tags or ["document"],
                doc_key=doc_key,
                doc_version=doc_version,
                base_version=base_version,
                base_branch=base_branch,
                **extra_ingest,
            )

            store = _get_mcp_graph_store()
            try:
                sync_res = store.sync_branch_delta(
                    project_id=graph_target,
                    branch_name=target_branch,
                    delta=delta,
                    partial=True,
                    synced_files=[filename],
                    author=author or "system",
                    base_branch=ver_res.get("base_branch") or base_branch,
                )
            finally:
                store.close()
            return json.dumps({
                "status": "success",
                "mode": "local",
                "project_id": target_proj,
                "branch": target_branch,
                "source_id": eff_source,
                "scope": eff_scope,
                "doc_role": eff_doc_role,
                "memories_created": ver_res["memories_created"],
                "nodes_upserted": sync_res.get("nodes_upserted", len(delta.nodes)),
                "edges_upserted": sync_res.get("edges_upserted", len(delta.edges)),
                "doc_key": ver_res["doc_key"],
                "doc_version": ver_res["doc_version"],
                "parent_version": ver_res["parent_version"],
                "base_branch": ver_res["base_branch"],
                "total_units": ver_res["total_units"],
                "reused_units": ver_res["reused_units"],
                "new_units": ver_res["new_units"],
                "deleted_units": ver_res["deleted_units"],
            }, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_push_processed_document: {str(e)}"

@mcp_server.tool(
    name="projectbrain_list_document_versions",
    description="List version history for a versioned document (doc_key) in a ProjectBrain project, optional branch, and optional source_id.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_list_document_versions(
    doc_key: str,
    project_id: Optional[str] = None,
    branch: Optional[str] = None,
    source_id: Optional[str] = None,
    include_archived: bool = False,
) -> str:
    """List version history for a specific doc_key."""
    try:
        target_proj, eff_source, target_branch = _resolve_dms_mcp_target(
            project_id, branch=branch, source_id=source_id, default_branch=None
        )
        auth_err, auth_info = _check_mcp_auth_context(
            target_proj,
            write=False,
            allow_portal_approved_only=True,
            tool_name="projectbrain_list_document_versions",
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            import httpx
            server_url = get_pb_server_url()
            headers = {"Authorization": f"Bearer {get_pb_api_key()}"} if get_pb_api_key() else {}
            params: Dict[str, Any] = {"project_id": target_proj}
            if target_branch:
                params["branch"] = target_branch
            if eff_source:
                params["source_id"] = eff_source
            if include_archived:
                params["include_archived"] = True
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.get(
                    f"{server_url}/sources/documents/{doc_key}/versions",
                    params=params,
                    headers=headers,
                )
                resp.raise_for_status()
                return json.dumps(resp.json(), indent=2)
        else:
            from ..graphify_engine.doc_versioning import list_document_versions
            versions = list_document_versions(
                project_id=target_proj,
                doc_key=doc_key,
                branch=target_branch,
                source_id=eff_source,
                include_archived=include_archived,
                approved_only=bool(auth_info.get("approved_only")),
            )
            return json.dumps({
                "project_id": target_proj,
                "doc_key": doc_key,
                "source_id": eff_source,
                "branch": target_branch,
                "versions": versions,
            }, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_list_document_versions: {str(e)}"

@mcp_server.tool(
    name="projectbrain_diff_document_versions",
    description="Compute unit-level diff (unchanged, modified, added, removed pages/sections/slides/sheets) between two versions of a document.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_diff_document_versions(
    doc_key: str,
    from_version: str,
    to_version: str,
    project_id: Optional[str] = None,
    branch: Optional[str] = None,
    from_branch: Optional[str] = None,
    to_branch: Optional[str] = None,
    source_id: Optional[str] = None,
    from_source_id: Optional[str] = None,
    to_source_id: Optional[str] = None,
    include_content: bool = False,
    include_line_diff: bool = False,
    unit_offset: int = 0,
    unit_limit: int = 50,
) -> str:
    """Compute unit-level diff between two versions of a document."""
    try:
        target_proj, eff_source, resolved_branch = _resolve_dms_mcp_target(
            project_id, branch=branch, source_id=source_id, default_branch="main"
        )
        target_branch = resolved_branch or "main"
        auth_err, auth_info = _check_mcp_auth_context(
            target_proj,
            write=False,
            allow_portal_approved_only=True,
            tool_name="projectbrain_diff_document_versions",
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            import httpx
            server_url = get_pb_server_url()
            headers = {"Authorization": f"Bearer {get_pb_api_key()}"} if get_pb_api_key() else {}
            params: Dict[str, Any] = {
                "project_id": target_proj,
                "from_version": from_version,
                "to_version": to_version,
                "branch": target_branch,
                "include_content": include_content,
                "include_line_diff": include_line_diff,
                "unit_offset": unit_offset,
                "unit_limit": unit_limit,
            }
            if from_branch:
                params["from_branch"] = from_branch
            if to_branch:
                params["to_branch"] = to_branch
            if eff_source:
                params["source_id"] = eff_source
            if from_source_id:
                params["from_source_id"] = from_source_id
            if to_source_id:
                params["to_source_id"] = to_source_id
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.get(
                    f"{server_url}/sources/documents/{doc_key}/diff",
                    params=params,
                    headers=headers,
                )
                resp.raise_for_status()
                return json.dumps(resp.json(), indent=2)
        else:
            from ..graphify_engine.doc_versioning import diff_document_versions
            diff_res = diff_document_versions(
                project_id=target_proj,
                doc_key=doc_key,
                from_version=from_version,
                to_version=to_version,
                branch=target_branch,
                from_branch=from_branch,
                to_branch=to_branch,
                source_id=eff_source,
                from_source_id=from_source_id,
                to_source_id=to_source_id,
                include_content=include_content,
                include_line_diff=include_line_diff,
                unit_offset=unit_offset,
                unit_limit=unit_limit,
                approved_only=bool(auth_info.get("approved_only")),
            )
            return json.dumps(diff_res, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_diff_document_versions: {str(e)}"

@mcp_server.tool(
    name="projectbrain_promote_branch_graph",
    description="Atomically promote branch overlay schema mutations into canonical root schema."
)
async def projectbrain_promote_branch_graph(
    project_id: str,
    branch: str,
    target_branch: Optional[str] = None
) -> str:
    """
    Atomically promote branch overlay schema mutations into canonical root or target parent branch schema.
    """
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        from ..graphify_engine.store import get_graph_store
        resolved_proj = resolve_mcp_user_id(project_id)
        if ":" in resolved_proj:
            p_parts = resolved_proj.split(":", 1)
            target_proj = p_parts[0]
            source_branch = branch if branch else (p_parts[1] or "main")
        else:
            target_proj = resolved_proj
            source_branch = branch

        auth_err, _ = _check_mcp_write_rbac(
            target_proj, tool_name="projectbrain_promote_branch_graph"
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            import httpx
            server_url = get_pb_server_url()
            headers = {"Authorization": f"Bearer {get_pb_api_key()}"} if get_pb_api_key() else {}
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(
                    f"{server_url}/graphify/promote",
                    json={
                        "project_id": target_proj,
                        "branch": source_branch,
                        "target_branch": target_branch,
                    },
                    headers=headers,
                )
                resp.raise_for_status()
                return json.dumps(resp.json(), indent=2)
        else:
            store = _get_mcp_graph_store()
            try:
                res = store.promote_branch_to_root(
                    project_id=target_proj,
                    branch_name=source_branch,
                    target_branch=target_branch,
                )
                return json.dumps(res, indent=2)
            finally:
                store.close()
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_promote_branch_graph: {str(e)}"

@mcp_server.tool(
    name="projectbrain_build_complete_kb",
    description="Synthesize zero-hallucination Markdown wiki, multimodal Office documents (.docx, .xlsx, .pptx), chunk documents into HSG cognitive memory, and build multi-signal code-doc-test cross-links."
)
async def projectbrain_build_complete_kb(
    workspace_path: str = ".",
    project_id: Optional[str] = None,
    branch: str = "main",
    persist_memory: bool = True,
    output_dir: Optional[str] = None,
    generate_office_exports: bool = True,
    device: Optional[str] = None,
    workers: Optional[int] = None,
    semantic_engine: Optional[str] = None,
    ocr_engine: Optional[str] = None,
    ocr_device: Optional[str] = None,
    source_id: Optional[str] = None,
    source_version: Optional[str] = None,
    upgrade_mode: str = "delta",
    auto_link_sources: bool = True,
) -> str:
    """
    Build and cross-link complete ProjectBrain Knowledge Base for the workspace.
    """
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        target_proj, target_source, target_branch = _resolve_project_source_branch(
            project_id, source_id=source_id, branch=branch
        )
        graph_target = _format_graph_target(target_proj, target_source)

        auth_err, _ = _check_mcp_write_rbac(
            target_proj, tool_name="projectbrain_build_complete_kb"
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            import httpx
            server_url = get_pb_server_url()
            api_key = get_pb_api_key()
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            payload: Dict[str, Any] = {
                "project_id": graph_target,
                "branch": target_branch,
                "workspace_path": workspace_path,
                "persist_memory": persist_memory,
                "output_dir": output_dir,
                "generate_office_exports": generate_office_exports,
                "upgrade_mode": upgrade_mode,
                "auto_link_sources": auto_link_sources,
            }
            if target_source is not None:
                payload["source_id"] = target_source
            if source_version is not None:
                payload["source_version"] = source_version
            if device is not None:
                payload["device"] = device
            if workers is not None:
                payload["workers"] = workers
            if semantic_engine is not None:
                payload["semantic_engine"] = semantic_engine
            if ocr_engine is not None:
                payload["ocr_engine"] = ocr_engine
            if ocr_device is not None:
                payload["ocr_device"] = ocr_device
            async with httpx.AsyncClient(timeout=180.0) as client:
                resp = await client.post(f"{server_url}/kb/build", json=payload, headers=headers)
                resp.raise_for_status()
                return json.dumps(resp.json(), indent=2)
        else:
            from ..graphify_engine.kb_linker import UnifiedKBBuilder
            db_path = (
                os.getenv("PB_GRAPH_DB_PATH")
                or os.getenv("OM_GRAPH_DB_PATH")
                or os.getenv("PB_DB_PATH")
                or os.getenv("OM_DB_PATH")
            )
            store = _get_mcp_graph_store()
            try:
                eff_device = device or "auto"
                eff_ocr_device = ocr_device or "auto"
                eff_ocr_engine = ocr_engine or "auto"
                eff_semantic_engine = semantic_engine or "auto"
                builder = UnifiedKBBuilder(
                    workspace_path=workspace_path,
                    device=eff_device,
                    ocr_device=eff_ocr_device,
                    ocr_engine=eff_ocr_engine,
                )
                extra_kb = _filter_supported_kwargs(
                    builder.build_unified_kb,
                    {
                        "source_id": target_source,
                        "source_version": source_version,
                        "upgrade_mode": upgrade_mode,
                        "auto_link_sources": auto_link_sources,
                    },
                )
                res = await builder.build_unified_kb(
                    project_id=graph_target,
                    branch=target_branch,
                    persist_memory=persist_memory,
                    output_dir=output_dir,
                    generate_office_exports=generate_office_exports,
                    store=store,
                    db_path=db_path,
                    device=eff_device,
                    ocr_device=eff_ocr_device,
                    ocr_engine=eff_ocr_engine,
                    workers=workers,
                    semantic_engine=eff_semantic_engine,
                    **extra_kb,
                )
            finally:
                store.close()
            if isinstance(res, dict):
                if target_source is not None:
                    res["source_id"] = target_source
                extra = _record_source_upgrade_and_auto_link(
                    project_id=target_proj,
                    source_id=target_source,
                    branch=target_branch,
                    source_version=source_version,
                    upgrade_mode=upgrade_mode,
                    auto_link_sources=auto_link_sources,
                    workspace_path=workspace_path,
                    docs_updated=int(res.get("total_chunks") or 0),
                )
                res.update(extra)
            return json.dumps(res, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_build_complete_kb: {str(e)}"

@mcp_server.tool(
    name="projectbrain_trace_code_and_docs",
    description="Trace unified code AST symbols, linked documentation chunks, tests, callers/callees, and drift detection status for any symbol, route, or file."
)
async def projectbrain_trace_code_and_docs(
    target: str,
    project_id: Optional[str] = None,
    branch: str = "main",
    workspace_path: str = ".",
    source_id: Optional[str] = None,
    include_shared_docs: bool = True,
    relation_depth: int = 1,
) -> str:
    """
    Trace code, doc chunks, and test links for a target query.
    """
    try:
        target_proj, target_source, target_branch = _resolve_project_source_branch(
            project_id, source_id=source_id, branch=branch
        )
        graph_target = _format_graph_target(target_proj, target_source)

        auth_err, _ = _check_mcp_auth_context(
            target_proj, write=False, tool_name="projectbrain_trace_code_and_docs"
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            import httpx
            server_url = get_pb_server_url()
            api_key = get_pb_api_key()
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            params: Dict[str, Any] = {
                "project_id": target_proj,
                "target": target,
                "branch": target_branch,
                "workspace_path": workspace_path,
                "include_shared_docs": include_shared_docs,
                "relation_depth": relation_depth,
            }
            if target_source is not None:
                params["source_id"] = target_source
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.get(f"{server_url}/kb/trace", params=params, headers=headers)
                resp.raise_for_status()
                return _compact_mcp_payload(resp.json(), max_chars=_mcp_max_response_chars())
        else:
            from ..graphify_engine.kb_linker import UnifiedKBBuilder
            from ..core.tenant_manager import tenant_manager

            store = _get_mcp_graph_store()
            try:
                builder = UnifiedKBBuilder(workspace_path=workspace_path)
                builder.store = store
                extra_tr = _filter_supported_kwargs(
                    builder.trace_code_and_docs,
                    {
                        "source_id": target_source,
                        "include_shared_docs": include_shared_docs,
                        "relation_depth": relation_depth,
                    },
                )
                tr_proj = target_proj if "source_id" in extra_tr else graph_target
                res = builder.trace_code_and_docs(
                    project_id=tr_proj,
                    target=target,
                    branch=target_branch,
                    **extra_tr,
                )
                out = res.model_dump() if hasattr(res, "model_dump") else dict(res)
                out["project_id"] = target_proj
                out["branch"] = target_branch
                out["source_id"] = target_source

                if relation_depth and relation_depth > 0:
                    try:
                        rels = tenant_manager.list_cross_source_relations(
                            target_proj, source_id=target_source, branch=target_branch
                        )
                        active_rels = [r for r in rels if r.get("status") != "rejected"]
                        t_low = target.strip().lower()
                        matched_contracts = [
                            r for r in active_rels
                            if not t_low or any(
                                t_low in str(r.get(f) or "").lower()
                                for f in ("contract_key", "src_node_id", "dst_node_id", "src_file_path", "dst_doc_key", "contract_metadata_json")
                            )
                        ]
                        out["cross_source_relations"] = active_rels
                        out["cross_source_contracts"] = matched_contracts
                    except Exception:
                        out["cross_source_relations"] = []
                        out["cross_source_contracts"] = []

                if include_shared_docs:
                    try:
                        bindings = tenant_manager.list_shared_doc_bindings(
                            target_proj,
                            target_source_id=target_source,
                            include_wildcard=True,
                        )
                    except Exception:
                        bindings = []
                    shared_docs: List[Dict[str, Any]] = []
                    try:
                        shared_sub = store.get_resolved_subgraph(
                            f"{target_proj}@__shared__", target_branch, limit=5000
                        )
                        t_low = target.strip().lower()
                        for sn in shared_sub.get("nodes", []):
                            if sn.get("file_type") == "document" or "doc" in str(sn.get("id", "")).lower():
                                blob = f"{sn.get('id', '')} {sn.get('label', '')} {sn.get('source_file', '')} {json.dumps(sn.get('metadata') or {})}".lower()
                                if not t_low or t_low in blob:
                                    shared_docs.append(sn)
                    except Exception:
                        shared_docs = []
                    out["shared_doc_bindings"] = bindings
                    out["shared_docs"] = shared_docs

                return _compact_mcp_payload(out, max_chars=_mcp_max_response_chars())
            finally:
                store.close()
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_trace_code_and_docs: {str(e)}"

@mcp_server.tool(
    name="projectbrain_kb_coverage_report",
    description="Get repository-wide knowledge base coverage analytics, documented/inferred/undocumented ratios, API & MCP coverage %, and drift alerts."
)
async def projectbrain_kb_coverage_report(
    project_id: Optional[str] = None,
    branch: str = "main",
    workspace_path: str = "."
) -> str:
    """
    Compute and return repository-wide documentation and test coverage analytics.
    """
    try:
        resolved_proj = resolve_mcp_user_id(project_id)
        if ":" in resolved_proj:
            p_parts = resolved_proj.split(":", 1)
            target_proj = p_parts[0]
            target_branch = branch if branch != "main" else (p_parts[1] or "main")
        else:
            target_proj = resolved_proj
            target_branch = branch or "main"

        auth_err, _ = _check_mcp_auth_context(
            target_proj, write=False, tool_name="projectbrain_kb_coverage_report"
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            import httpx
            server_url = get_pb_server_url()
            api_key = get_pb_api_key()
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            params = {
                "project_id": target_proj,
                "branch": target_branch,
                "workspace_path": workspace_path,
            }
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.get(f"{server_url}/kb/coverage", params=params, headers=headers)
                resp.raise_for_status()
                return json.dumps(resp.json(), indent=2)
        else:
            from ..graphify_engine.kb_linker import UnifiedKBBuilder
            store = _get_mcp_graph_store()
            try:
                builder = UnifiedKBBuilder(workspace_path=workspace_path)
                builder.store = store
                res = builder.get_kb_coverage_report(
                    project_id=target_proj,
                    branch=target_branch,
                )
                return json.dumps(res.model_dump(), indent=2)
            finally:
                store.close()
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_kb_coverage_report: {str(e)}"

@mcp_server.tool(
    name="projectbrain_generate_project_docs",
    description="Generate on-demand Markdown Knowledge Wiki and Multimodal Office exports (.docx, .xlsx, .pptx) from current GraphStore."
)
async def projectbrain_generate_project_docs(
    workspace_path: str = ".",
    project_id: Optional[str] = None,
    branch: str = "main",
    output_dir: str = "docs/kb",
    formats: Optional[List[str]] = None
) -> str:
    """
    Generate documentation and office exports on-demand.
    """
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        resolved_proj = resolve_mcp_user_id(project_id)
        if ":" in resolved_proj:
            p_parts = resolved_proj.split(":", 1)
            target_proj = p_parts[0]
            target_branch = branch if branch != "main" else (p_parts[1] or "main")
        else:
            target_proj = resolved_proj
            target_branch = branch or "main"

        auth_err, _ = _check_mcp_write_rbac(
            target_proj, tool_name="projectbrain_generate_project_docs"
        )
        if auth_err:
            return f"Error: {auth_err}"

        target_formats = [f.lower().strip() for f in formats] if formats else ["wiki", "docx", "xlsx", "pptx"]

        if is_pb_remote_mode():
            import httpx
            server_url = get_pb_server_url()
            api_key = get_pb_api_key()
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            payload = {
                "project_id": target_proj,
                "branch": target_branch,
                "workspace_path": workspace_path,
                "output_dir": output_dir,
                "formats": target_formats,
            }
            async with httpx.AsyncClient(timeout=180.0) as client:
                resp = await client.post(f"{server_url}/kb/export", json=payload, headers=headers)
                resp.raise_for_status()
                return json.dumps(resp.json(), indent=2)
        else:
            from ..graphify_engine.doc_synthesizer import ProjectDocSynthesizer
            store = _get_mcp_graph_store()
            try:
                subgraph = store.get_resolved_subgraph(target_proj, target_branch, limit=100000)
            finally:
                store.close()
            synthesizer = ProjectDocSynthesizer(workspace_path=workspace_path)
            out_p = Path(output_dir)
            if not out_p.is_absolute():
                out_p = Path(workspace_path).resolve() / out_p
            out_p.mkdir(parents=True, exist_ok=True)
            wiki_dir = out_p / "wiki" if "wiki" not in out_p.parts else out_p
            exports_dir = out_p / "exports" if "exports" not in out_p.parts else out_p

            artifacts = []
            if "wiki" in target_formats:
                pages = synthesizer.synthesize_wiki(subgraph, output_dir=wiki_dir)
                artifacts.append({"format": "wiki", "count": len(pages), "dir": str(wiki_dir)})
            if "docx" in target_formats:
                exports_dir.mkdir(parents=True, exist_ok=True)
                r = synthesizer.export_docx_specification(subgraph, output_path=exports_dir / "ProjectBrain_Architecture_Spec.docx")
                artifacts.append(r.model_dump())
            if "xlsx" in target_formats:
                exports_dir.mkdir(parents=True, exist_ok=True)
                linker_index = {
                    "links": [
                        e
                        for e in subgraph.get("edges", [])
                        if e.get("relation")
                        in (
                            "documents_symbol",
                            "documented_in",
                            "conceptually_related_to",
                            "verifies_symbol",
                            "verifies_requirement",
                            "specifies_endpoint",
                        )
                    ],
                    "chunks": [n for n in subgraph.get("nodes", []) if n.get("file_type") == "document"],
                    "coverage": {},
                }
                r = synthesizer.export_xlsx_traceability_matrix(subgraph, output_path=exports_dir / "ProjectBrain_Traceability_Matrix.xlsx", linker_index=linker_index)
                artifacts.append(r.model_dump())
            if "pptx" in target_formats:
                exports_dir.mkdir(parents=True, exist_ok=True)
                r = synthesizer.export_pptx_architecture_deck(subgraph, output_path=exports_dir / "ProjectBrain_Architecture_Deck.pptx")
                artifacts.append(r.model_dump())

            res = {
                "status": "success",
                "project_id": target_proj,
                "branch": target_branch,
                "output_dir": str(out_p),
                "formats": target_formats,
                "artifacts": artifacts,
            }
            return json.dumps(res, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_generate_project_docs: {str(e)}"



# ---------------------------------------------------------------------------
# Plugin Microkernel & v3.0 Testing KB FastMCP Tools (Local & Remote Mode)
# ---------------------------------------------------------------------------

def _resolve_v3_project_branch(project_id: Optional[str], branch: str = "main") -> Tuple[str, str]:
    resolved_proj = resolve_mcp_user_id(project_id)
    if ":" in resolved_proj:
        p_parts = resolved_proj.split(":", 1)
        target_proj = p_parts[0]
        target_branch = branch if branch != "main" else (p_parts[1] or "main")
    else:
        target_proj = resolved_proj
        target_branch = branch or "main"
    return target_proj, target_branch


async def _pb_remote_v3_request(
    method: str,
    path: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    timeout: float = 60.0,
) -> Any:
    import httpx
    server_url = get_pb_server_url()
    api_key = get_pb_api_key()
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    clean_params = {k: v for k, v in (params or {}).items() if v is not None}
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.request(
            method.upper(),
            f"{server_url}{path}",
            params=clean_params or None,
            json=json_body,
            headers=headers,
        )
        resp.raise_for_status()
        return resp.json()


def _select_v3_etl_parser(
    registry: Any,
    source_name: str,
    format_hint: Optional[str] = None,
    content_preview: Optional[str] = None,
    project_id: Optional[str] = None,
) -> Optional[Any]:
    from ..plugins.base import PluginCategory

    parsers = registry.resolve_all(PluginCategory.ETL_PARSER, project_id=project_id)
    if format_hint:
        hint_lower = format_hint.strip().lower()
        for p in parsers:
            supported = tuple(getattr(p, "supported_formats", ()) or ())
            if hint_lower in supported and p.can_parse(
                source_name, format_hint=format_hint, content_preview=content_preview
            ):
                return p

    generic_ids = {"etl.graphify_ast", "etl.multimodal_doc"}
    for p in parsers:
        if p.metadata.plugin_id not in generic_ids and p.can_parse(
            source_name, format_hint=format_hint, content_preview=content_preview
        ):
            return p

    for p in parsers:
        if p.can_parse(source_name, format_hint=format_hint, content_preview=content_preview):
            return p

    return None


_FORBIDDEN_MCP_SYSTEM_PREFIXES = (
    "/etc",
    "/private/etc",
    "/proc",
    "/sys",
    "/var/run",
    "/private/var/run",
    "/root",
    "/dev",
    "/boot",
)
_FORBIDDEN_MCP_SENSITIVE_DIR_NAMES = (".ssh", ".aws", ".gnupg")


def _validate_mcp_safe_path(file_path: str) -> Path:
    """Reject raw '..' traversal and sensitive system/credential paths while allowing workspace and pytest tmp_path files."""
    if not isinstance(file_path, str) or not file_path.strip():
        raise ValueError("file_path must be a non-empty string")
    if "\x00" in file_path:
        raise ValueError("Null byte is not allowed in file_path")

    clean_str = file_path.strip()
    norm_slashes = clean_str.replace("\\", "/")
    raw_path = Path(clean_str)
    if ".." in raw_path.parts or ".." in norm_slashes.split("/"):
        raise ValueError(f"Path traversal ('..') is not allowed in file_path: {file_path}")

    expanded = raw_path.expanduser()
    norm_abs = os.path.abspath(str(expanded))
    resolved = expanded.resolve()

    for cand in (norm_abs, str(resolved)):
        for prefix in _FORBIDDEN_MCP_SYSTEM_PREFIXES:
            if cand == prefix or cand.startswith(prefix + "/"):
                raise ValueError(f"Access to sensitive system path '{file_path}' is forbidden")

    home_raw = Path.home()
    home_resolved = home_raw.resolve()
    forbidden_home_dirs = []
    for sub in _FORBIDDEN_MCP_SENSITIVE_DIR_NAMES:
        forbidden_home_dirs.append(Path(os.path.abspath(str(home_raw / sub))))
        forbidden_home_dirs.append((home_resolved / sub).resolve())

    for cand_path in (Path(norm_abs), resolved):
        for forbidden_dir in forbidden_home_dirs:
            if cand_path == forbidden_dir or forbidden_dir in cand_path.parents:
                raise ValueError(f"Access to sensitive credential directory '{file_path}' is forbidden")
        if any(part in _FORBIDDEN_MCP_SENSITIVE_DIR_NAMES for part in cand_path.parts):
            raise ValueError(f"Access to sensitive credential path '{file_path}' is forbidden")

    pb_ws_root = os.getenv("PB_WORKSPACE_ROOT")
    if pb_ws_root:
        ws_root_resolved = Path(pb_ws_root).expanduser().resolve()
        try:
            resolved.relative_to(ws_root_resolved)
        except ValueError as exc:
            raise ValueError(f"file_path '{file_path}' escapes configured PB_WORKSPACE_ROOT") from exc

    return resolved


@mcp_server.tool(
    name="projectbrain_list_plugins",
    description="List registered ProjectBrain v3.0 microkernel plugins, categories, priorities, enabled status, and health."
)
async def projectbrain_list_plugins(
    category: Optional[str] = None,
    project_id: Optional[str] = None,
) -> str:
    """List all registered ProjectBrain plugins and health status."""
    try:
        eff_plugin_proj = (project_id or "").strip() or (mcp_request_project_id.get() or "").strip()
        auth_err, _ = _check_mcp_auth_context(
            eff_plugin_proj, write=False, tool_name="projectbrain_list_plugins"
        )
        if auth_err:
            return f"Error: {auth_err}"
        from ..server.routes.plugins_v3 import _redact_plugin_config

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request(
                "GET",
                "/plugins",
                params={"category": category, "project_id": project_id},
            )
            if isinstance(res, dict) and isinstance(res.get("plugins"), list):
                redacted = []
                for p in res["plugins"]:
                    if isinstance(p, dict):
                        p_copy = dict(p)
                        p_copy["config"] = _redact_plugin_config(p_copy.get("config") or {})
                        redacted.append(p_copy)
                    else:
                        redacted.append(p)
                res = {**res, "plugins": redacted}
            return json.dumps(res, default=str, indent=2)

        from ..plugins.registry import get_default_registry
        registry = get_default_registry()
        plugins = registry.list_plugins(category=category, project_id=project_id)
        redacted_plugins: List[Dict[str, Any]] = []
        for p in plugins:
            p_copy = dict(p)
            p_copy["config"] = _redact_plugin_config(p_copy.get("config") or {})
            redacted_plugins.append(p_copy)
        health = registry.health_report(project_id=project_id)
        return json.dumps(
            {
                "status": "ok",
                "project_id": project_id,
                "category": category,
                "count": len(redacted_plugins),
                "plugins": redacted_plugins,
                "health": health,
            },
            default=str,
            indent=2,
        )
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_list_plugins: {str(e)}"


@mcp_server.tool(
    name="projectbrain_toggle_plugin",
    description="Enable, disable, or update configuration for a ProjectBrain v3.0 plugin globally or per project."
)
async def projectbrain_toggle_plugin(
    plugin_id: str,
    enabled: bool = True,
    project_id: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None,
) -> str:
    """Enable, disable, or configure a plugin in ProjectBrain."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        req_role = mcp_request_role.get() or os.getenv("PB_MCP_ROLE")
        if req_role is not None and str(req_role).strip().lower() != "admin":
            return "Error: Permission denied. Admin role is required to toggle or configure plugins."

        eff_toggle_proj = (project_id or "").strip() or (mcp_request_project_id.get() or "").strip()
        auth_err, auth_info = _check_mcp_write_rbac(
            eff_toggle_proj, tool_name="projectbrain_toggle_plugin"
        )
        if auth_err:
            return f"Error: {auth_err}"
        if (
            auth_info.get("authenticated")
            and str(auth_info.get("role") or "").strip().lower() != "admin"
        ):
            return "Error: Permission denied (403). Admin role is required to toggle or configure plugins."

        from ..server.routes.plugins_v3 import _redact_plugin_config

        if is_pb_remote_mode():
            action = "enable" if enabled else "disable"
            body: Dict[str, Any] = {}
            if project_id is not None:
                body["project_id"] = project_id
            res = await _pb_remote_v3_request("POST", f"/plugins/{plugin_id}/{action}", json_body=body)
            if config is not None:
                cfg_body: Dict[str, Any] = {"config": config}
                if project_id is not None:
                    cfg_body["project_id"] = project_id
                cfg_res = await _pb_remote_v3_request("PUT", f"/plugins/{plugin_id}/config", json_body=cfg_body)
                if isinstance(cfg_res, dict) and "config" in cfg_res:
                    cfg_res = {**cfg_res, "config": _redact_plugin_config(cfg_res["config"])}
                if isinstance(res, dict):
                    res["config_update"] = cfg_res
            if isinstance(res, dict) and "config" in res:
                res = {**res, "config": _redact_plugin_config(res["config"])}
            return json.dumps(res, default=str, indent=2)

        from ..plugins.registry import get_default_registry
        registry = get_default_registry()
        if registry.get(plugin_id) is None:
            return f"Error: Plugin '{plugin_id}' is not registered."

        if enabled:
            registry.enable(plugin_id, project_id=project_id)
        else:
            registry.disable(plugin_id, project_id=project_id)

        effective_config = registry.get_effective_config(plugin_id, project_id=project_id)
        if config is not None:
            effective_config = registry.configure(plugin_id, config, project_id=project_id)

        return json.dumps(
            {
                "status": "ok",
                "plugin_id": plugin_id,
                "project_id": project_id,
                "enabled": registry.is_enabled(plugin_id, project_id=project_id),
                "config": _redact_plugin_config(effective_config),
            },
            default=str,
            indent=2,
        )
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_toggle_plugin: {str(e)}"


@mcp_server.tool(
    name="projectbrain_v3_ingest_etl",
    description="Ingest testcases, hardware datasheets, OpenAPI 3.1 specs, C++/Qt/LD artifacts, or documents via v3.0 ETL plugins and sync resulting GraphDelta."
)
async def projectbrain_v3_ingest_etl(
    file_path: Optional[str] = None,
    content: Optional[str] = None,
    source_name: str = "input.md",
    format_hint: Optional[str] = None,
    project_id: Optional[str] = None,
    branch: str = "main",
    version_tag: Optional[str] = None,
) -> str:
    """Parse and ingest a source via ProjectBrain v3.0 ETL parser plugins."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        if not file_path and content is None:
            return "Error: Either 'file_path' or 'content' must be provided."

        target_proj, target_branch = _resolve_v3_project_branch(project_id, branch)
        auth_err, _ = _check_mcp_write_rbac(
            target_proj, tool_name="projectbrain_v3_ingest_etl"
        )
        if auth_err:
            return f"Error: {auth_err}"

        validated_path: Optional[Path] = None
        if file_path is not None:
            try:
                validated_path = _validate_mcp_safe_path(file_path)
            except ValueError as ve:
                return json.dumps(
                    {
                        "status": "error",
                        "error": f"Invalid or forbidden file_path: {ve}",
                    },
                    indent=2,
                )

        if is_pb_remote_mode():
            payload = {
                "file_path": file_path,
                "content": content,
                "source_name": source_name,
                "format_hint": format_hint,
                "project_id": target_proj,
                "branch": target_branch,
                "version_tag": version_tag,
            }
            res = await _pb_remote_v3_request("POST", "/v3/etl/ingest", json_body=payload, timeout=120.0)
            return json.dumps(res, default=str, indent=2)

        from ..plugins.registry import get_default_registry
        from ..graphify_engine.models import GraphDelta

        registry = get_default_registry()
        preview_text: Optional[str] = None
        if file_path:
            src_path = validated_path if validated_path is not None else _validate_mcp_safe_path(file_path)
            if not src_path.is_file():
                return f"Error: File '{file_path}' does not exist or is not a file."
            effective_name = src_path.name
            source_obj: Any = str(src_path)
            try:
                preview_text = src_path.read_bytes()[:4096].decode("utf-8", errors="ignore")
            except Exception:
                preview_text = None
        else:
            effective_name = source_name or "input.md"
            source_obj = content or ""
            preview_text = (content or "")[:4096]

        parser = _select_v3_etl_parser(
            registry=registry,
            source_name=effective_name,
            format_hint=format_hint,
            content_preview=preview_text,
            project_id=target_proj,
        )
        if parser is None:
            return f"Error: No enabled ETL parser plugin could handle '{effective_name}' (format_hint={format_hint})."

        parsed = await parser.parse(
            source=source_obj,
            source_name=effective_name,
            project_id=target_proj,
            branch=target_branch,
            version_tag=version_tag,
        )

        # Sync graph delta if nodes or edges were produced
        graph_sync: Optional[Dict[str, Any]] = None
        delta_dict = parsed.get("graph_delta")
        if isinstance(delta_dict, dict) and (delta_dict.get("nodes") or delta_dict.get("edges")):
            delta = GraphDelta(
                project_id=target_proj,
                branch=target_branch,
                nodes=delta_dict.get("nodes", []),
                edges=delta_dict.get("edges", []),
                hyperedges=delta_dict.get("hyperedges", []),
                node_tombstones=delta_dict.get("node_tombstones", []),
                edge_tombstones=delta_dict.get("edge_tombstones", []),
                hyperedge_tombstones=delta_dict.get("hyperedge_tombstones", []),
                synced_files=delta_dict.get("synced_files", []),
            )
            synced_file_set = {
                sf
                for sf in (
                    [effective_name]
                    + [n.source_file for n in delta.nodes]
                    + [e.source_file for e in delta.edges]
                )
                if sf
            }
            store = _get_mcp_graph_store()
            try:
                graph_sync = store.sync_branch_delta(
                    project_id=target_proj,
                    branch_name=target_branch,
                    delta=delta,
                    partial=True,
                    synced_files=sorted(synced_file_set) or [effective_name],
                    author=os.getenv("USER", "mcp"),
                )
            finally:
                store.close()

        return json.dumps(
            {
                "status": "ok",
                "plugin_id": parsed.get("plugin_id", parser.metadata.plugin_id),
                "project_id": target_proj,
                "branch": target_branch,
                "version_tag": version_tag,
                "source_name": effective_name,
                "canonical_intents_count": len(parsed.get("canonical_intents") or []),
                "error_rules_count": len(parsed.get("error_rules") or []),
                "flow_nodes_count": len(parsed.get("flow_nodes") or []),
                "flow_edges_count": len(parsed.get("flow_edges") or []),
                "graph_sync": graph_sync,
                "result": parsed,
            },
            default=str,
            indent=2,
        )
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_v3_ingest_etl: {str(e)}"


@mcp_server.tool(
    name="projectbrain_v3_script_cache_lookup",
    description="Look up a verified UDCP script cache entry by intent_id, platform, build_version, and optional screen_hash."
)
async def projectbrain_v3_script_cache_lookup(
    intent_id: str,
    platform: str,
    build_version: str,
    project_id: Optional[str] = None,
    screen_hash: Optional[str] = None,
) -> str:
    """Look up a verified UDCP script in the Layer 1 script cache."""
    try:
        target_proj, _ = _resolve_v3_project_branch(project_id)
        auth_err, _ = _check_mcp_auth_context(
            target_proj, write=False, tool_name="projectbrain_v3_script_cache_lookup"
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            payload = {
                "project_id": target_proj,
                "intent_id": intent_id,
                "platform": platform,
                "build_version": build_version,
                "screen_hash": screen_hash,
            }
            res = await _pb_remote_v3_request("POST", "/v3/script-cache/lookup", json_body=payload)
            return json.dumps(res, default=str, indent=2)

        from ..plugins.registry import get_default_registry
        from ..plugins.base import PluginCategory

        registry = get_default_registry()
        cache_plugin = registry.resolve(PluginCategory.SCRIPT_CACHE, project_id=target_proj)
        entry = cache_plugin.lookup_script(
            project_id=target_proj,
            intent_id=intent_id,
            platform=platform,
            build_version=build_version,
            screen_hash=screen_hash,
        )
        return json.dumps(
            {
                "status": "ok",
                "project_id": target_proj,
                "cache_hit": entry is not None,
                "entry": entry,
            },
            default=str,
            indent=2,
        )
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_v3_script_cache_lookup: {str(e)}"


@mcp_server.tool(
    name="projectbrain_v3_script_cache_store",
    description="Store or update a verified UDCP script cache entry for a test intent, platform, and build version."
)
async def projectbrain_v3_script_cache_store(
    intent_id: str,
    platform: str,
    build_version: str,
    udcp_commands: List[Dict[str, Any]],
    project_id: Optional[str] = None,
    screen_hash: str = "",
    ui_fingerprint: Optional[Dict[str, Any]] = None,
) -> str:
    """Store a verified UDCP script in the Layer 1 script cache."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        target_proj, _ = _resolve_v3_project_branch(project_id)
        auth_err, _ = _check_mcp_write_rbac(
            target_proj, tool_name="projectbrain_v3_script_cache_store"
        )
        if auth_err:
            return f"Error: {auth_err}"
        payload = {
            "project_id": target_proj,
            "intent_id": intent_id,
            "platform": platform,
            "build_version": build_version,
            "udcp_commands": udcp_commands,
            "screen_hash": screen_hash,
            "ui_fingerprint": ui_fingerprint or {},
        }

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request("POST", "/v3/script-cache/store", json_body=payload)
            return json.dumps(res, default=str, indent=2)

        from ..plugins.registry import get_default_registry
        from ..plugins.base import PluginCategory

        registry = get_default_registry()
        cache_plugin = registry.resolve(PluginCategory.SCRIPT_CACHE, project_id=target_proj)
        stored = cache_plugin.store_script(payload)
        return json.dumps(
            {
                "status": "ok",
                "project_id": target_proj,
                "entry": stored,
            },
            default=str,
            indent=2,
        )
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_v3_script_cache_store: {str(e)}"


@mcp_server.tool(
    name="projectbrain_v3_index_artifact",
    description="Index a synchronized telemetry or evidence artifact (video_h264, har, pcap, crashpad_dmp, gdb_hardfault, uart_log, power_trace_ma, screenshot_png)."
)
async def projectbrain_v3_index_artifact(
    run_id: str,
    step_id: str,
    artifact_type: str,
    uri: str,
    ntp_timestamp_ms: int,
    project_id: Optional[str] = None,
    device_id: str = "",
    build_version: str = "",
    retention_days: int = 30,
    summary_metrics: Optional[Dict[str, Any]] = None,
) -> str:
    """Index a synchronized telemetry artifact into the Layer 1 artifact store."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        target_proj, _ = _resolve_v3_project_branch(project_id)
        auth_err, _ = _check_mcp_write_rbac(
            target_proj, tool_name="projectbrain_v3_index_artifact"
        )
        if auth_err:
            return f"Error: {auth_err}"
        payload = {
            "project_id": target_proj,
            "run_id": run_id,
            "step_id": step_id,
            "artifact_type": artifact_type,
            "uri": uri,
            "ntp_timestamp_ms": ntp_timestamp_ms,
            "device_id": device_id,
            "build_version": build_version,
            "retention_days": retention_days,
            "summary_metrics": summary_metrics or {},
        }

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request("POST", "/v3/artifacts/index", json_body=payload)
            return json.dumps(res, default=str, indent=2)

        from ..plugins.registry import get_default_registry
        from ..plugins.base import PluginCategory

        registry = get_default_registry()
        artifact_plugin = registry.resolve(PluginCategory.ARTIFACT_STORE, project_id=target_proj)
        indexed = artifact_plugin.index_artifact(payload)
        return json.dumps(
            {
                "status": "ok",
                "project_id": target_proj,
                "artifact": indexed,
            },
            default=str,
            indent=2,
        )
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_v3_index_artifact: {str(e)}"


@mcp_server.tool(
    name="projectbrain_v3_query_evidence_window",
    description="Query synchronized multimodal telemetry evidence around an NTP timestamp window with video_offset_ms alignment."
)
async def projectbrain_v3_query_evidence_window(
    run_id: str,
    center_ts_ms: int,
    window_ms: int = 5000,
    project_id: Optional[str] = None,
) -> str:
    """Query synchronized telemetry artifacts within a +/- window_ms NTP window."""
    try:
        target_proj, _ = _resolve_v3_project_branch(project_id)
        auth_err, _ = _check_mcp_auth_context(
            target_proj, write=False, tool_name="projectbrain_v3_query_evidence_window"
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request(
                "GET",
                "/v3/artifacts/window",
                params={
                    "run_id": run_id,
                    "center_ts_ms": center_ts_ms,
                    "window_ms": window_ms,
                    "project_id": target_proj,
                },
            )
            return json.dumps(res, default=str, indent=2)

        from ..plugins.registry import get_default_registry
        from ..plugins.base import PluginCategory
        from ..server.routes.plugins_v3 import _accepts_kwarg

        registry = get_default_registry()
        artifact_plugin = registry.resolve(PluginCategory.ARTIFACT_STORE, project_id=target_proj)
        win_kwargs: Dict[str, Any] = {
            "run_id": run_id,
            "center_ts_ms": center_ts_ms,
            "window_ms": window_ms,
        }
        if target_proj and _accepts_kwarg(artifact_plugin.query_evidence_window, "project_id"):
            win_kwargs["project_id"] = target_proj
        window = artifact_plugin.query_evidence_window(**win_kwargs)
        return json.dumps(window, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_v3_query_evidence_window: {str(e)}"


@mcp_server.tool(
    name="projectbrain_v3_plan_test_dag",
    description="Plan an impact-driven topological test execution DAG with automatic precondition injection and UDCP script cache bindings."
)
async def projectbrain_v3_plan_test_dag(
    project_id: Optional[str] = None,
    branch: str = "main",
    version_tag: Optional[str] = None,
    srs_diff: str = "",
    code_diff_files: Optional[List[str]] = None,
    artifacts: Optional[List[str]] = None,
    target_devices: Optional[List[str]] = None,
) -> str:
    """Plan an impact-driven topological test execution DAG via brain.planner."""
    try:
        target_proj, target_branch = _resolve_v3_project_branch(project_id, branch)
        auth_err, _ = _check_mcp_auth_context(
            target_proj, write=False, tool_name="projectbrain_v3_plan_test_dag"
        )
        if auth_err:
            return f"Error: {auth_err}"
        payload = {
            "project_id": target_proj,
            "branch": target_branch,
            "version_tag": version_tag,
            "srs_diff": srs_diff,
            "code_diff_files": code_diff_files or [],
            "artifacts": artifacts or [],
            "target_devices": target_devices or [],
        }

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request("POST", "/v3/planner/test-dag", json_body=payload)
            return json.dumps(res, default=str, indent=2)

        from ..plugins.registry import get_default_registry
        from ..plugins.base import PluginCategory

        registry = get_default_registry()
        planner = registry.resolve(
            PluginCategory.BRAIN_CONSUMER,
            preferred_id="brain.planner",
            project_id=target_proj,
        )
        res = await planner.execute(payload, registry=registry)
        return json.dumps(res, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_v3_plan_test_dag: {str(e)}"


@mcp_server.tool(
    name="projectbrain_v3_oracle_context",
    description="Evaluate telemetry against SRS acceptance criteria, expected state flow transitions, UART/AT error rules, HardFaults, power budgets, and HTTP responses."
)
async def projectbrain_v3_oracle_context(
    project_id: Optional[str] = None,
    branch: str = "main",
    version_tag: Optional[str] = None,
    test_intent_id: Optional[str] = None,
    screen_id: Optional[str] = None,
    telemetry_summary: Optional[Dict[str, Any]] = None,
) -> str:
    """Evaluate telemetry against knowledge base rules via brain.oracle."""
    try:
        target_proj, target_branch = _resolve_v3_project_branch(project_id, branch)
        auth_err, _ = _check_mcp_auth_context(
            target_proj, write=False, tool_name="projectbrain_v3_oracle_context"
        )
        if auth_err:
            return f"Error: {auth_err}"
        payload = {
            "project_id": target_proj,
            "branch": target_branch,
            "version_tag": version_tag,
            "test_intent_id": test_intent_id,
            "screen_id": screen_id,
            "telemetry_summary": telemetry_summary or {},
        }

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request("POST", "/v3/oracle/context", json_body=payload)
            return json.dumps(res, default=str, indent=2)

        from ..plugins.registry import get_default_registry
        from ..plugins.base import PluginCategory

        registry = get_default_registry()
        oracle = registry.resolve(
            PluginCategory.BRAIN_CONSUMER,
            preferred_id="brain.oracle",
            project_id=target_proj,
        )
        res = await oracle.execute(payload, registry=registry)
        return json.dumps(res, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_v3_oracle_context: {str(e)}"


@mcp_server.tool(
    name="projectbrain_v3_rca_triage",
    description="Normalize stacktraces/logs, deduplicate RCA incidents, classify fault domain, extract ticket refs, and apply self-heal feedback to UDCP script cache."
)
async def projectbrain_v3_rca_triage(
    stacktrace_or_log: str,
    project_id: Optional[str] = None,
    run_id: Optional[str] = None,
    test_intent_id: Optional[str] = None,
    cache_id: Optional[str] = None,
) -> str:
    """Run deterministic RCA triage and deduplication via brain.rca."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        target_proj, _ = _resolve_v3_project_branch(project_id)
        auth_err, _ = _check_mcp_write_rbac(
            target_proj, tool_name="projectbrain_v3_rca_triage"
        )
        if auth_err:
            return f"Error: {auth_err}"
        payload = {
            "project_id": target_proj,
            "stacktrace_or_log": stacktrace_or_log,
            "run_id": run_id or "",
            "test_intent_id": test_intent_id,
            "cache_id": cache_id,
        }

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request("POST", "/v3/rca/triage", json_body=payload)
            return json.dumps(res, default=str, indent=2)

        from ..plugins.registry import get_default_registry
        from ..plugins.base import PluginCategory

        registry = get_default_registry()
        rca = registry.resolve(
            PluginCategory.BRAIN_CONSUMER,
            preferred_id="brain.rca",
            project_id=target_proj,
        )
        res = await rca.execute(payload, registry=registry)
        return json.dumps(res, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_v3_rca_triage: {str(e)}"


@mcp_server.tool(
    name="projectbrain_database_topology",
    description="Inspect read-only Master DB -> Project DB -> Branch Schema topology and node/doc/memory counts.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_database_topology(
    project_id: Optional[str] = None,
) -> str:
    """Return read-only Master -> Project DB -> Branch Schema database topology."""
    try:
        eff_topo_proj = (project_id or "").strip() or (mcp_request_project_id.get() or "").strip()
        auth_err, auth_info = _check_mcp_auth_context(
            eff_topo_proj, write=False, tool_name="projectbrain_database_topology"
        )
        if auth_err:
            return f"Error: {auth_err}"

        is_authenticated = bool(auth_info.get("authenticated"))
        caller_is_admin: Optional[bool] = None
        caller_allowed_projects: Optional[str] = None
        account_for_filter: Optional[Dict[str, Any]] = None
        if is_authenticated:
            caller_is_admin = (
                str(auth_info.get("role") or "").strip().lower() == "admin"
            )
            caller_allowed_projects = auth_info.get("allowed_projects")
            if not caller_is_admin:
                raw_allowed = str(caller_allowed_projects or "").strip() or "*"
                if not eff_topo_proj and raw_allowed != "*":
                    return (
                        "Error: Permission denied (403): Explicit project_id is required "
                        "for project-scoped accounts."
                    )
                account_for_filter = _build_mcp_account_from_ctx(auth_info)

        def _scrub_topology_response(payload: Any) -> Any:
            if not isinstance(payload, dict):
                return payload
            projects_list = list(payload.get("projects") or [])
            if caller_is_admin is False:
                from ..gateway.project_memberships import (
                    resolve_effective_mcp_tools_for_project,
                    resolve_membership_role,
                )

                filtered_projects: List[Dict[str, Any]] = []
                for proj_item in projects_list:
                    if not isinstance(proj_item, dict):
                        continue
                    pid = str(proj_item.get("project_id") or "").strip()
                    if not eff_topo_proj and account_for_filter is not None and pid:
                        m_role = resolve_membership_role(account_for_filter, pid)
                        if m_role is None or m_role == "doc_reader":
                            continue
                        if m_role == "kb_reader":
                            eff_tools = resolve_effective_mcp_tools_for_project(
                                account_for_filter, pid
                            )
                            if (
                                eff_tools is not None
                                and "projectbrain_database_topology" not in eff_tools
                            ):
                                continue
                    clean_item = dict(proj_item)
                    clean_item["db_descriptor"] = ""
                    clean_item.setdefault("sources", [])
                    clean_item.setdefault("shared_doc_count", 0)
                    clean_item.setdefault("relation_count", 0)
                    filtered_projects.append(clean_item)
                out = dict(payload)
                out["projects"] = filtered_projects
                master_db = out.get("master_database")
                if isinstance(master_db, dict):
                    master_copy = dict(master_db)
                    master_copy["descriptor"] = str(out.get("backend_type") or "sqlite")
                    if not eff_topo_proj or len(filtered_projects) != len(projects_list):
                        master_copy["project_count"] = len(filtered_projects)
                        master_copy["branch_schema_count"] = sum(
                            len(p.get("branches") or []) for p in filtered_projects
                        )
                    out["master_database"] = master_copy
                return out

            for proj_item in projects_list:
                if isinstance(proj_item, dict):
                    proj_item.setdefault("sources", [])
                    proj_item.setdefault("shared_doc_count", 0)
                    proj_item.setdefault("relation_count", 0)
            return payload

        base_topo_proj = (
            eff_topo_proj.split("::", 1)[0].split(":", 1)[0].split("@", 1)[0].strip()
            if eff_topo_proj
            else None
        )

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request(
                "GET",
                "/master/topology",
                params={"project_id": base_topo_proj} if base_topo_proj else None,
            )
            return json.dumps(_scrub_topology_response(res), default=str, indent=2)

        from ..server.routes.master_topology import collect_master_topology

        topo = collect_master_topology(
            project_id=base_topo_proj,
            is_admin=caller_is_admin,
            allowed_projects=caller_allowed_projects,
        )
        return json.dumps(_scrub_topology_response(topo), default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_database_topology: {str(e)}"


@mcp_server.tool(
    name="projectbrain_register_source",
    description="Register or update a sub-source (service, web frontend, mobile app, worker, infra) under a ProjectBrain multi-source project.",
    annotations=ToolAnnotations(readOnlyHint=False),
)
async def projectbrain_register_source(
    project_id: str,
    source_id: str,
    display_name: Optional[str] = None,
    source_type: str = "service",
    tech_stack: Optional[List[str]] = None,
    repo_url: Optional[str] = None,
    workspace_subpath: Optional[str] = None,
    current_version: str = "1.0.0",
    inherit_shared_docs: bool = True,
) -> str:
    """Register or update a sub-source within `project_id`."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        from ..core.tenant_manager import parse_tenant_from_user_id, tenant_manager

        base_proj = parse_tenant_from_user_id(project_id)[0]
        auth_err, _ = _check_mcp_write_rbac(
            base_proj, tool_name="projectbrain_register_source"
        )
        if auth_err:
            return f"Error: {auth_err}"
        if is_pb_remote_mode():
            payload: Dict[str, Any] = {
                "project_id": base_proj,
                "source_id": source_id,
                "display_name": display_name,
                "source_type": source_type,
                "tech_stack": tech_stack,
                "repo_url": repo_url,
                "workspace_subpath": workspace_subpath,
                "current_version": current_version,
                "inherit_shared_docs": inherit_shared_docs,
            }
            res = await _pb_remote_v3_request("POST", "/master/sources", json_body=payload)
            return json.dumps(res, default=str, indent=2)

        source = tenant_manager.register_project_source(
            project_id=base_proj,
            source_id=source_id,
            display_name=display_name,
            source_type=source_type,
            tech_stack=tech_stack,
            repo_url=repo_url,
            workspace_subpath=workspace_subpath,
            current_version=current_version,
            inherit_shared_docs=inherit_shared_docs,
        )
        return json.dumps({"status": "ok", "source": source}, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_register_source: {str(e)}"


@mcp_server.tool(
    name="projectbrain_list_sources",
    description="List all registered sub-sources for a ProjectBrain multi-source project.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_list_sources(
    project_id: str,
) -> str:
    """List registered sub-sources for `project_id`."""
    try:
        from ..core.tenant_manager import parse_tenant_from_user_id, tenant_manager

        base_proj = parse_tenant_from_user_id(project_id)[0]
        auth_err, _ = _check_mcp_auth_context(
            base_proj, write=False, tool_name="projectbrain_list_sources"
        )
        if auth_err:
            return f"Error: {auth_err}"
        if is_pb_remote_mode():
            res = await _pb_remote_v3_request(
                "GET",
                "/master/sources",
                params={"project_id": base_proj},
            )
            return json.dumps(res, default=str, indent=2)

        sources = tenant_manager.list_project_sources(base_proj)
        return json.dumps(
            {
                "status": "ok",
                "project_id": base_proj,
                "sources": sources,
            },
            default=str,
            indent=2,
        )
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_list_sources: {str(e)}"


@mcp_server.tool(
    name="projectbrain_link_sources",
    description="Create or update a typed cross-source relation edge (calls_api, shares_schema, consumes_events, deploys, depends_on, documented_by) between two sources.",
    annotations=ToolAnnotations(readOnlyHint=False),
)
async def projectbrain_link_sources(
    project_id: str,
    src_source_id: str,
    dst_source_id: str,
    relation_type: str,
    src_branch: str = "main",
    dst_branch: str = "main",
    contract_key: str = "",
    contract_metadata: Optional[Dict[str, Any]] = None,
    pin: bool = True,
) -> str:
    """Create or update a manual/pinned cross-source relation edge."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        from ..core.tenant_manager import parse_tenant_from_user_id, tenant_manager

        base_proj = parse_tenant_from_user_id(project_id)[0]
        auth_err, _ = _check_mcp_write_rbac(
            base_proj, tool_name="projectbrain_link_sources"
        )
        if auth_err:
            return f"Error: {auth_err}"
        if is_pb_remote_mode():
            payload: Dict[str, Any] = {
                "project_id": base_proj,
                "src_source_id": src_source_id,
                "dst_source_id": dst_source_id,
                "relation_type": relation_type,
                "src_branch": src_branch,
                "dst_branch": dst_branch,
                "contract_key": contract_key,
                "contract_metadata": contract_metadata,
                "pin": pin,
            }
            res = await _pb_remote_v3_request("POST", "/master/relations", json_body=payload)
            return json.dumps(res, default=str, indent=2)

        relation = tenant_manager.upsert_cross_source_relation(
            project_id=base_proj,
            src_source_id=src_source_id,
            dst_source_id=dst_source_id,
            relation_type=relation_type,
            src_branch=src_branch,
            dst_branch=dst_branch,
            origin="manual",
            confidence="MANUAL",
            contract_key=contract_key,
            contract_metadata=contract_metadata,
            status="pinned" if pin else "active",
            created_by="mcp",
        )
        return json.dumps({"status": "ok", "relation": relation}, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_link_sources: {str(e)}"


@mcp_server.tool(
    name="projectbrain_auto_link_sources",
    description="Automatically extract contract surfaces (APIs, schemas, events, infra, shared docs) across registered sources and reconcile cross-source relations and drift.",
    annotations=ToolAnnotations(readOnlyHint=False),
)
async def projectbrain_auto_link_sources(
    project_id: str,
    source_id: Optional[str] = None,
    branch: str = "main",
    workspace_map: Optional[Dict[str, str]] = None,
) -> str:
    """Extract contract surfaces across project sources and reconcile cross-source relations."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        from ..core.tenant_manager import parse_tenant_from_user_id

        base_proj = parse_tenant_from_user_id(project_id)[0]
        auth_err, _ = _check_mcp_write_rbac(
            base_proj, tool_name="projectbrain_auto_link_sources"
        )
        if auth_err:
            return f"Error: {auth_err}"
        if is_pb_remote_mode():
            payload: Dict[str, Any] = {
                "project_id": base_proj,
                "source_id": source_id,
                "branch": branch,
                "workspace_map": workspace_map,
            }
            res = await _pb_remote_v3_request(
                "POST", "/master/relations/auto-link", json_body=payload, timeout=120.0
            )
            return json.dumps(res, default=str, indent=2)

        validated_map: Optional[Dict[str, str]] = None
        if workspace_map is not None:
            validated_map = {}
            for sid, raw_path in workspace_map.items():
                clean_sid = str(sid or "").strip()
                if not clean_sid:
                    return "Error executing projectbrain_auto_link_sources: workspace_map keys must be non-empty source_ids."
                validated_map[clean_sid] = str(_validate_mcp_safe_path(raw_path))

        from ..graphify_engine.cross_source_linker import CrossSourceLinker

        linker = CrossSourceLinker()
        res = linker.auto_link_project(
            project_id=base_proj,
            source_id=source_id,
            branch=branch,
            workspace_map=validated_map,
        )
        return json.dumps(res, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_auto_link_sources: {str(e)}"


@mcp_server.tool(
    name="projectbrain_cross_source_impact",
    description="Analyze read-only cross-source blast radius and impacted downstream/upstream services, schemas, events, and shared specs for a symbol, endpoint, or contract.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_cross_source_impact(
    project_id: str,
    target: str,
    source_id: Optional[str] = None,
    branch: str = "main",
    relation_depth: int = 2,
) -> str:
    """Compute cross-source impact radius for `target` across `cross_source_relations`."""
    try:
        from collections import deque
        from ..core.tenant_manager import parse_tenant_spec, tenant_manager

        base_proj, parsed_src, parsed_br = parse_tenant_spec(
            project_id, default_branch=branch or "main", default_source=source_id
        )
        auth_err, _ = _check_mcp_auth_context(
            base_proj, write=False, tool_name="projectbrain_cross_source_impact"
        )
        if auth_err:
            return f"Error: {auth_err}"

        eff_source = (
            str(source_id).strip()
            if isinstance(source_id, str) and source_id.strip()
            else (parsed_src if parsed_src != "__default__" else None)
        )
        if eff_source == "__default__":
            eff_source = None
        eff_branch = branch if branch != "main" else parsed_br
        max_depth = max(0, int(relation_depth))

        if is_pb_remote_mode():
            rel_resp = await _pb_remote_v3_request(
                "GET",
                "/master/relations",
                params={"project_id": base_proj, "branch": eff_branch},
            )
            all_rels = list((rel_resp or {}).get("relations") or [])
            bind_resp = await _pb_remote_v3_request(
                "GET",
                "/sources/shared-bindings",
                params={"project_id": base_proj},
            )
            all_bindings = list((bind_resp or {}).get("bindings") or [])

            active_rels = [r for r in all_rels if r.get("status") != "rejected"]
            t_low = (target or "").strip().lower()

            def _rel_matches_target(rel: Dict[str, Any]) -> bool:
                if not t_low:
                    return True
                haystack = " ".join(
                    str(rel.get(k) or "")
                    for k in (
                        "contract_key",
                        "src_node_id",
                        "dst_node_id",
                        "src_file_path",
                        "dst_doc_key",
                        "relation_type",
                        "contract_metadata_json",
                    )
                ).lower()
                return t_low in haystack

            direct_relations: List[Dict[str, Any]] = []
            seed_sources: set = set()
            if eff_source:
                seed_sources.add(eff_source)

            for rel in active_rels:
                src_s = str(rel.get("src_source_id") or "")
                dst_s = str(rel.get("dst_source_id") or "")
                if _rel_matches_target(rel):
                    if eff_source is None or eff_source in (src_s, dst_s):
                        direct_relations.append(rel)
                        if src_s:
                            seed_sources.add(src_s)
                        if dst_s:
                            seed_sources.add(dst_s)

            visited_sources: set = set(seed_sources)
            propagated_relations: List[Dict[str, Any]] = []
            seen_rel_ids: set = set()
            queue = deque([(s, 0) for s in sorted(seed_sources)])

            while queue:
                curr_src, depth = queue.popleft()
                if depth >= max_depth:
                    continue
                for rel in active_rels:
                    src_s = str(rel.get("src_source_id") or "")
                    dst_s = str(rel.get("dst_source_id") or "")
                    if curr_src not in (src_s, dst_s):
                        continue
                    if depth == 0 and direct_relations and rel not in direct_relations and eff_source is None:
                        continue
                    rid = rel.get("id") or f"{src_s}->{dst_s}:{rel.get('relation_type')}:{rel.get('contract_key')}"
                    if rid not in seen_rel_ids:
                        seen_rel_ids.add(rid)
                        propagated_relations.append({**rel, "hop": depth + 1})
                    other_s = dst_s if curr_src == src_s else src_s
                    if other_s and other_s not in visited_sources:
                        visited_sources.add(other_s)
                        queue.append((other_s, depth + 1))

            drifted_relations = [
                r for r in (propagated_relations or direct_relations)
                if r.get("status") == "drifted"
            ]
            matching_bindings = [
                b for b in all_bindings
                if (
                    b.get("target_source_id") in (visited_sources | {"*"})
                    or (t_low and t_low in str(b.get("doc_key") or "").lower())
                )
            ]
            return _compact_mcp_payload(
                {
                    "status": "ok",
                    "project_id": base_proj,
                    "target": target,
                    "source_id": eff_source,
                    "branch": eff_branch,
                    "relation_depth": max_depth,
                    "affected_sources": sorted(visited_sources),
                    "direct_relations": direct_relations,
                    "propagated_relations": propagated_relations,
                    "drifted_relations": drifted_relations,
                    "shared_doc_bindings": matching_bindings,
                    "intra_source_impact": None,
                },
                max_chars=_mcp_max_response_chars(),
            )

        impact_res = tenant_manager.analyze_cross_source_impact(
            project_id=project_id,
            target=target,
            source_id=source_id,
            branch=branch,
            relation_depth=relation_depth,
        )

        intra_source_impact: Optional[Dict[str, Any]] = None
        resolver = get_hybrid_resolver()
        try:
            graph_target = _format_graph_target(
                impact_res["project_id"], impact_res.get("source_id")
            )
            cand_impact = resolver.get_impact_radius(
                project_id=graph_target,
                node_id=target,
                max_hops=max(1, int(impact_res.get("relation_depth") or max_depth)),
                branch=impact_res.get("branch") or eff_branch,
            )
            if isinstance(cand_impact, dict) and cand_impact.get("found"):
                intra_source_impact = cand_impact
        except Exception:
            intra_source_impact = None
        finally:
            if getattr(resolver, "store", None) is not None:
                resolver.store.close()

        impact_res["intra_source_impact"] = intra_source_impact
        return _compact_mcp_payload(impact_res, max_chars=_mcp_max_response_chars())
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_cross_source_impact: {str(e)}"


@mcp_server.tool(
    name="projectbrain_bind_shared_doc",
    description="Bind a project-shared document (doc_key) to '*' (all sources) or a specific sub-source, optionally pinning a document version.",
    annotations=ToolAnnotations(readOnlyHint=False),
)
async def projectbrain_bind_shared_doc(
    project_id: str,
    doc_key: str,
    target_source_id: str = "*",
    pinned_version: Optional[str] = None,
    binding_role: str = "reference",
) -> str:
    """Bind a shared document to `'*'` or a specific sub-source."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        from ..core.tenant_manager import parse_tenant_from_user_id, tenant_manager

        base_proj = parse_tenant_from_user_id(project_id)[0]
        auth_err, _ = _check_mcp_write_rbac(
            base_proj, tool_name="projectbrain_bind_shared_doc"
        )
        if auth_err:
            return f"Error: {auth_err}"
        if is_pb_remote_mode():
            payload: Dict[str, Any] = {
                "project_id": base_proj,
                "doc_key": doc_key,
                "target_source_id": target_source_id,
                "pinned_version": pinned_version,
                "binding_role": binding_role,
            }
            res = await _pb_remote_v3_request(
                "POST", "/sources/shared-bindings", json_body=payload
            )
            return json.dumps(res, default=str, indent=2)

        binding = tenant_manager.bind_shared_doc(
            project_id=base_proj,
            doc_key=doc_key,
            target_source_id=target_source_id,
            pinned_version=pinned_version,
            binding_role=binding_role,
        )
        return json.dumps({"status": "ok", "binding": binding}, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_bind_shared_doc: {str(e)}"


@mcp_server.tool(
    name="projectbrain_discover_workspace_sources",
    description="Scan a workspace directory (read-only) to auto-detect sub-sources (backend, frontend, worker, infra) and project-wide shared docs/contracts before bootstrapping.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_discover_workspace_sources(
    workspace_root: str = ".",
) -> str:
    """Auto-discover sub-sources and shared docs inside `workspace_root`."""
    try:
        eff_disc_proj = (mcp_request_project_id.get() or "").strip()
        auth_err, auth_info = _check_mcp_auth_context(
            eff_disc_proj,
            write=False,
            tool_name="projectbrain_discover_workspace_sources",
        )
        if auth_err:
            return f"Error: {auth_err}"

        is_auth_non_admin = bool(auth_info.get("authenticated")) and (
            str(auth_info.get("role") or "").strip().lower() != "admin"
        )
        if is_auth_non_admin:
            if not eff_disc_proj:
                return (
                    "Error: Permission denied (403): Explicit project_id is required "
                    "for non-admin workspace discovery."
                )
            from ..core.tenant_manager import parse_tenant_from_user_id
            from ..graphify_engine.workspace_guard import (
                ProjectWorkspaceNotBoundError,
                WorkspacePathError,
                WorkspaceRootUnconfiguredError,
                resolve_project_safe_dir,
            )

            base_disc_proj = parse_tenant_from_user_id(eff_disc_proj)[0]
            raw_ws = (workspace_root or "").strip()
            rel_ws = "" if raw_ws in ("", ".") else raw_ws
            try:
                _jr, safe_root, _canon_rel = resolve_project_safe_dir(
                    base_disc_proj,
                    "project",
                    rel_ws,
                    is_admin=False,
                    scope_kind="source",
                )
            except WorkspaceRootUnconfiguredError as wue:
                return f"Error: Workspace root unconfigured (503): {wue}"
            except (ProjectWorkspaceNotBoundError, WorkspacePathError) as wpe:
                return f"Error: Permission denied (403): {wpe}"
        else:
            safe_root = _validate_mcp_safe_path(workspace_root)
        if is_pb_remote_mode():
            res = await _pb_remote_v3_request(
                "POST",
                "/master/hub/discover",
                json_body={"workspace_root": workspace_root},
            )
            return json.dumps(res, default=str, indent=2)

        from ..graphify_engine.hub_bootstrap import discover_workspace_sources

        res = discover_workspace_sources(str(safe_root))
        return json.dumps(res, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_discover_workspace_sources: {str(e)}"


@mcp_server.tool(
    name="projectbrain_bootstrap_project_hub",
    description="Zero-touch one-shot ProjectBrain Multi-Source Hub setup: ensure project DB, auto-discover & register sub-sources, sync Graphify ASTs + HSG memories, ingest shared docs, and auto-link cross-source contracts.",
    annotations=ToolAnnotations(readOnlyHint=False),
)
async def projectbrain_bootstrap_project_hub(
    project_id: str,
    workspace_root: str = ".",
    sources: Optional[List[Dict[str, Any]]] = None,
    shared_docs: Optional[List[Dict[str, Any]]] = None,
    relations: Optional[List[Dict[str, Any]]] = None,
    auto_discover: bool = True,
    sync_graphs: bool = True,
    auto_link: bool = True,
    upgrade_mode: str = "delta",
    root_branch: str = "main",
    author: str = "agent",
    description: Optional[str] = None,
) -> str:
    """One-shot zero-touch multi-source project hub provisioning, syncing, and cross-linking."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        from ..core.tenant_manager import parse_tenant_from_user_id

        base_boot_proj = parse_tenant_from_user_id(project_id)[0]
        auth_err, auth_info = _check_mcp_write_rbac(
            base_boot_proj, tool_name="projectbrain_bootstrap_project_hub"
        )
        if auth_err:
            return f"Error: {auth_err}"

        is_auth_non_admin = bool(auth_info.get("authenticated")) and (
            str(auth_info.get("role") or "").strip().lower() != "admin"
        )
        if is_auth_non_admin:
            from ..graphify_engine.workspace_guard import (
                ProjectWorkspaceNotBoundError,
                WorkspacePathError,
                WorkspaceRootUnconfiguredError,
                resolve_project_safe_dir,
            )

            raw_ws = (workspace_root or "").strip()
            rel_ws = "" if raw_ws in ("", ".") else raw_ws
            try:
                _jr, safe_root, _canon_rel = resolve_project_safe_dir(
                    base_boot_proj,
                    "project",
                    rel_ws,
                    is_admin=False,
                    scope_kind="source",
                )
                if sources:
                    for s in sources:
                        if isinstance(s, dict):
                            raw_p = s.get("path") or s.get("workspace_subpath")
                            if isinstance(raw_p, str) and raw_p.strip():
                                resolve_project_safe_dir(
                                    base_boot_proj,
                                    "project",
                                    raw_p.strip(),
                                    is_admin=False,
                                    scope_kind="source",
                                )
                if shared_docs:
                    for d in shared_docs:
                        if isinstance(d, dict):
                            raw_p = d.get("path")
                            if isinstance(raw_p, str) and raw_p.strip():
                                resolve_project_safe_dir(
                                    base_boot_proj,
                                    "project",
                                    raw_p.strip(),
                                    is_admin=False,
                                    scope_kind="source",
                                )
            except WorkspaceRootUnconfiguredError as wue:
                return f"Error: Workspace root unconfigured (503): {wue}"
            except (ProjectWorkspaceNotBoundError, WorkspacePathError) as wpe:
                return f"Error: Permission denied (403): {wpe}"
        else:
            safe_root = _validate_mcp_safe_path(workspace_root)
            if sources:
                for s in sources:
                    if isinstance(s, dict):
                        raw_p = s.get("path") or s.get("workspace_subpath")
                        if isinstance(raw_p, str) and raw_p.strip() and Path(raw_p.strip()).is_absolute():
                            _validate_mcp_safe_path(raw_p)
            if shared_docs:
                for d in shared_docs:
                    if isinstance(d, dict):
                        raw_p = d.get("path")
                        if isinstance(raw_p, str) and raw_p.strip() and Path(raw_p.strip()).is_absolute():
                            _validate_mcp_safe_path(raw_p)

        if is_pb_remote_mode():
            payload: Dict[str, Any] = {
                "project_id": project_id,
                "workspace_root": workspace_root,
                "sources": sources,
                "shared_docs": shared_docs,
                "relations": relations,
                "auto_discover": auto_discover,
                "sync_graphs": sync_graphs,
                "auto_link": auto_link,
                "upgrade_mode": upgrade_mode,
                "root_branch": root_branch,
                "author": author,
                "description": description,
            }
            res = await _pb_remote_v3_request(
                "POST",
                "/master/hub/bootstrap",
                json_body=payload,
                timeout=180.0,
            )
            return json.dumps(res, default=str, indent=2)

        from ..graphify_engine.hub_bootstrap import bootstrap_project_hub

        res = await bootstrap_project_hub(
            project_id=project_id,
            workspace_root=str(safe_root),
            sources=sources,
            shared_docs=shared_docs,
            relations=relations,
            auto_discover=auto_discover,
            sync_graphs=sync_graphs,
            auto_link=auto_link,
            upgrade_mode=upgrade_mode,
            root_branch=root_branch,
            author=author,
            description=description,
        )
        return json.dumps(res, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_bootstrap_project_hub: {str(e)}"


@mcp_server.tool(
    name="projectbrain_get_agent_setup_playbook",
    description="Return a zero-touch self-setup playbook, copy-paste MCP sequence, and agent rules snippet (Claude Code, Cursor, Antigravity, Codex) for ProjectBrain Multi-Source Hub.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_get_agent_setup_playbook(
    project_id: Optional[str] = None,
    workspace_root: str = ".",
) -> str:
    """Return structured multi-source onboarding steps, MCP sequence, and rules snippet."""
    try:
        eff_pb_proj = (project_id or "").strip() or (mcp_request_project_id.get() or "").strip()
        auth_err, _ = _check_mcp_auth_context(
            eff_pb_proj, write=False, tool_name="projectbrain_get_agent_setup_playbook"
        )
        if auth_err:
            return f"Error: {auth_err}"
        safe_root = _validate_mcp_safe_path(workspace_root)
        from ..graphify_engine.hub_bootstrap import build_agent_setup_playbook

        res = build_agent_setup_playbook(
            project_id=project_id,
            workspace_root=str(safe_root),
        )
        return json.dumps(res, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_get_agent_setup_playbook: {str(e)}"


@mcp_server.resource(
    "projectbrain://guides/agent-multi-source-setup",
    name="agent-multi-source-setup",
    description="Zero-touch onboarding playbook and rules snippet for external AI agents (Claude Code, Cursor, Antigravity, Codex) using ProjectBrain Multi-Source Hub.",
    mime_type="application/json",
)
def agent_multi_source_setup_resource() -> str:
    """Serve the ProjectBrain Multi-Source Hub zero-touch setup playbook as an MCP resource."""
    from ..graphify_engine.hub_bootstrap import build_agent_setup_playbook

    return json.dumps(build_agent_setup_playbook(), default=str, indent=2)


# ===========================================================================
# v3.1.0 DMS v2, BA/RTM, QC/UAT, PM Release & M8 Self-Learning MCP Tools
# ===========================================================================


@mcp_server.tool(
    name="projectbrain_get_document_content",
    description="Read paginated markdown content and unit breakdown for a versioned document (doc_key and version).",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_get_document_content(
    doc_key: str,
    version: Optional[str] = None,
    project_id: Optional[str] = None,
    branch: str = "main",
    source_id: Optional[str] = None,
    unit_offset: int = 0,
    unit_limit: int = 50,
    format: str = "both",
) -> str:
    """Read document metadata, reconstructed markdown, and paginated units."""
    try:
        target_proj, eff_source, resolved_branch = _resolve_dms_mcp_target(
            project_id, branch=branch, source_id=source_id, default_branch="main"
        )
        target_branch = resolved_branch or "main"
        auth_err, auth_info = _check_mcp_auth_context(
            target_proj,
            write=False,
            allow_portal_approved_only=True,
            tool_name="projectbrain_get_document_content",
        )
        if auth_err:
            return f"Error: {auth_err}"

        eff_version = str(version).strip() if version else ""
        if is_pb_remote_mode():
            if not eff_version or eff_version.lower() == "latest":
                ver_params: Dict[str, Any] = {"project_id": target_proj, "branch": target_branch}
                if eff_source:
                    ver_params["source_id"] = eff_source
                ver_resp = await _pb_remote_v3_request(
                    "GET",
                    f"/sources/documents/{doc_key}/versions",
                    params=ver_params,
                )
                vers = list((ver_resp or {}).get("versions") or [])
                if not vers:
                    return f"Error executing projectbrain_get_document_content: No versions found for '{doc_key}'."
                active_vers = [v for v in vers if v.get("status") == "active"]
                eff_version = str((active_vers[0] if active_vers else vers[0]).get("version") or "")
            res = await _pb_remote_v3_request(
                "GET",
                f"/sources/documents/{doc_key}/versions/{eff_version}/content",
                params={
                    "project_id": target_proj,
                    "branch": target_branch,
                    "source_id": eff_source,
                    "unit_offset": unit_offset,
                    "unit_limit": unit_limit,
                    "format": format,
                },
            )
            return json.dumps(res, default=str, indent=2)

        from ..graphify_engine.doc_versioning import (
            get_document_content,
            list_document_versions,
        )

        if not eff_version or eff_version.lower() == "latest":
            vers = list_document_versions(
                project_id=target_proj,
                doc_key=doc_key,
                branch=target_branch,
                source_id=eff_source,
                approved_only=bool(auth_info.get("approved_only")),
            )
            if not vers:
                return f"Error executing projectbrain_get_document_content: Document '{doc_key}' has no versions on branch '{target_branch}'."
            active_vers = [v for v in vers if v.get("status") == "active"]
            eff_version = str((active_vers[0] if active_vers else vers[0]).get("version") or "")

        res = get_document_content(
            project_id=target_proj,
            doc_key=doc_key,
            version=eff_version,
            branch=target_branch,
            source_id=eff_source,
            unit_offset=unit_offset,
            unit_limit=unit_limit,
            format=format,
            approved_only=bool(auth_info.get("approved_only")),
        )
        return json.dumps(res, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_get_document_content: {str(e)}"


@mcp_server.tool(
    name="projectbrain_rollback_document_version",
    description="Non-destructive rollback of a document (doc_key) from target_version into a new version (vN+1) with zero re-OCR and smart vector reuse.",
    annotations=ToolAnnotations(readOnlyHint=False),
)
async def projectbrain_rollback_document_version(
    doc_key: str,
    target_version: str,
    project_id: Optional[str] = None,
    branch: str = "main",
    source_id: Optional[str] = None,
    scope: Optional[str] = None,
    activate: bool = True,
    new_version: Optional[str] = None,
    reason: str = "",
    expected_parent_version: Optional[str] = None,
    expected_active_version: Optional[str] = None,
) -> str:
    """Rollback a versioned document non-destructively to `target_version`."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        target_proj, eff_source, resolved_branch = _resolve_dms_mcp_target(
            project_id, branch=branch, source_id=source_id, default_branch="main"
        )
        target_branch = resolved_branch or "main"
        auth_err, auth_info = _check_mcp_auth_context(
            target_proj,
            write=True,
            tool_name="projectbrain_rollback_document_version",
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            payload: Dict[str, Any] = {
                "project_id": target_proj,
                "branch": target_branch,
                "target_version": target_version,
                "activate": activate,
                "reason": reason,
            }
            if eff_source:
                payload["source_id"] = eff_source
            if scope:
                payload["scope"] = scope
            if new_version:
                payload["new_version"] = new_version
            if expected_parent_version:
                payload["expected_parent_version"] = expected_parent_version
            if expected_active_version:
                payload["expected_active_version"] = expected_active_version
            res = await _pb_remote_v3_request(
                "POST",
                f"/sources/documents/{doc_key}/rollback",
                json_body=payload,
            )
            return json.dumps(res, default=str, indent=2)

        from ..graphify_engine import doc_governance as _doc_gov_mod  # noqa: F401
        from ..graphify_engine.doc_versioning import rollback_document_version

        res = await rollback_document_version(
            project_id=target_proj,
            doc_key=doc_key,
            target_version=target_version,
            branch=target_branch,
            source_id=eff_source,
            scope=scope,
            activate=activate,
            new_version=new_version,
            actor_username=auth_info.get("username") or os.getenv("PB_USER_NAME") or "mcp",
            actor_role=auth_info.get("role") or "collaborator",
            actor_persona=auth_info.get("primary_persona") or "developer",
            auth_method=auth_info.get("auth_method") or "mcp",
            reason=reason,
            expected_active_version=expected_active_version,
            expected_parent_version=expected_parent_version,
        )
        return json.dumps(res, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_rollback_document_version: {str(e)}"


async def _run_doc_version_impact_tool(
    doc_key: str,
    from_version: str,
    to_version: str,
    project_id: Optional[str] = None,
    branch: str = "main",
    source_id: Optional[str] = None,
    relation_depth: int = 2,
    tool_name: str = "projectbrain_doc_version_impact",
) -> str:
    """Shared handler for document version impact analysis."""
    try:
        target_proj, eff_source, resolved_branch = _resolve_dms_mcp_target(
            project_id, branch=branch, source_id=source_id, default_branch="main"
        )
        target_branch = resolved_branch or "main"
        auth_err, _ = _check_mcp_auth_context(
            target_proj, write=False, tool_name=tool_name
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request(
                "GET",
                f"/sources/documents/{doc_key}/impact",
                params={
                    "project_id": target_proj,
                    "from_version": from_version,
                    "to_version": to_version,
                    "branch": target_branch,
                    "source_id": eff_source,
                    "relation_depth": relation_depth,
                },
            )
            return json.dumps(res, default=str, indent=2)

        from ..graphify_engine.ba_rtm import analyze_document_version_impact

        res = analyze_document_version_impact(
            project_id=target_proj,
            doc_key=doc_key,
            from_version=from_version,
            to_version=to_version,
            branch=target_branch,
            source_id=eff_source,
            relation_depth=relation_depth,
        )
        return json.dumps(res, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing {tool_name}: {str(e)}"


@mcp_server.tool(
    name="projectbrain_doc_version_impact",
    description="Analyze end-to-end blast radius of a document version change (v1 -> v2) across OpenAPI breaking changes, BA requirements, code symbols, cross-source contracts, and suggested test DAG.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_doc_version_impact(
    doc_key: str,
    from_version: str,
    to_version: str,
    project_id: Optional[str] = None,
    branch: str = "main",
    source_id: Optional[str] = None,
    relation_depth: int = 2,
) -> str:
    """Analyze blast radius between two versions of `doc_key`."""
    return await _run_doc_version_impact_tool(
        doc_key=doc_key,
        from_version=from_version,
        to_version=to_version,
        project_id=project_id,
        branch=branch,
        source_id=source_id,
        relation_depth=relation_depth,
        tool_name="projectbrain_doc_version_impact",
    )


@mcp_server.tool(
    name="projectbrain_analyze_document_impact",
    description="Alias for projectbrain_doc_version_impact: analyze blast radius of a document version change across requirements, OpenAPI contracts, code, cross-source links, and tests.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_analyze_document_impact(
    doc_key: str,
    from_version: str,
    to_version: str,
    project_id: Optional[str] = None,
    branch: str = "main",
    source_id: Optional[str] = None,
    relation_depth: int = 2,
) -> str:
    """Analyze blast radius between two versions of `doc_key`."""
    return await _run_doc_version_impact_tool(
        doc_key=doc_key,
        from_version=from_version,
        to_version=to_version,
        project_id=project_id,
        branch=branch,
        source_id=source_id,
        relation_depth=relation_depth,
        tool_name="projectbrain_analyze_document_impact",
    )


@mcp_server.tool(
    name="projectbrain_query_rtm",
    description="Query the Requirements Traceability Matrix (RTM) with coverage summary, drift detection, and UAT status.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_query_rtm(
    project_id: Optional[str] = None,
    branch: str = "main",
    filter_mode: str = "all",
    priority: Optional[str] = None,
    doc_key: Optional[str] = None,
    offset: int = 0,
    limit: int = 100,
) -> str:
    """Query Requirements Traceability Matrix (RTM) for a project and branch."""
    try:
        target_proj, _, resolved_branch = _resolve_dms_mcp_target(
            project_id, branch=branch, default_branch="main"
        )
        target_branch = resolved_branch or "main"
        auth_err, _ = _check_mcp_auth_context(
            target_proj, write=False, tool_name="projectbrain_query_rtm"
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request(
                "GET",
                "/ba/rtm",
                params={
                    "project_id": target_proj,
                    "branch": target_branch,
                    "filter": filter_mode,
                    "priority": priority,
                    "doc_key": doc_key,
                    "offset": offset,
                    "limit": limit,
                },
            )
            return json.dumps(res, default=str, indent=2)

        from ..graphify_engine import qc_uat as _qc_uat_mod  # noqa: F401
        from ..graphify_engine.ba_rtm import build_rtm

        res = build_rtm(
            project_id=target_proj,
            branch=target_branch,
            filter_mode=filter_mode,
            priority=priority,
            doc_key=doc_key,
            offset=offset,
            limit=limit,
        )
        return json.dumps(res, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_query_rtm: {str(e)}"


@mcp_server.tool(
    name="projectbrain_get_release_readiness",
    description="Compute the PM Release Readiness Gate score (0-100), P0..P3 UAT metrics, active waivers, dual sign-offs, trend delta, and GO/NO_GO verdict.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_get_release_readiness(
    project_id: Optional[str] = None,
    release_tag: Optional[str] = None,
    branch: str = "main",
    previous_release_tag: Optional[str] = None,
) -> str:
    """Compute Release Readiness Gate verdict and breakdown."""
    try:
        target_proj, _, resolved_branch = _resolve_dms_mcp_target(
            project_id, branch=branch, default_branch="main"
        )
        target_branch = resolved_branch or "main"
        auth_err, _ = _check_mcp_auth_context(
            target_proj, write=False, tool_name="projectbrain_get_release_readiness"
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request(
                "GET",
                "/pm/release-readiness",
                params={
                    "project_id": target_proj,
                    "branch": target_branch,
                    "release_tag": release_tag,
                    "previous_release_tag": previous_release_tag,
                },
            )
            return json.dumps(res, default=str, indent=2)

        from ..graphify_engine import qc_uat as _qc_uat_mod  # noqa: F401
        from ..graphify_engine.pm_release import compute_release_readiness

        res = compute_release_readiness(
            project_id=target_proj,
            release_tag=release_tag,
            branch=target_branch,
            previous_release_tag=previous_release_tag,
        )
        return json.dumps(res, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_get_release_readiness: {str(e)}"


@mcp_server.tool(
    name="projectbrain_get_uat_status",
    description="Inspect UAT & regression cycle status, P0..P3 pass rates, blocked percentage, QC/Client sign-offs, and optional cycle executions.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_get_uat_status(
    project_id: Optional[str] = None,
    release_tag: Optional[str] = None,
    branch: str = "main",
    cycle_id: Optional[str] = None,
) -> str:
    """Return UAT metrics, cycles, and optional executions."""
    try:
        target_proj, _, resolved_branch = _resolve_dms_mcp_target(
            project_id, branch=branch, default_branch="main"
        )
        target_branch = resolved_branch or "main"
        auth_err, _ = _check_mcp_auth_context(
            target_proj, write=False, tool_name="projectbrain_get_uat_status"
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            cycles_res = await _pb_remote_v3_request(
                "GET",
                "/qa/uat/cycles",
                params={
                    "project_id": target_proj,
                    "branch": target_branch,
                    "release_tag": release_tag,
                },
            )
            out: Dict[str, Any] = {
                "status": "ok",
                "project_id": target_proj,
                "branch": target_branch,
                "release_tag": release_tag,
                "cycles": (cycles_res or {}).get("cycles", cycles_res),
            }
            if cycle_id:
                exec_res = await _pb_remote_v3_request(
                    "GET",
                    f"/qa/uat/cycles/{cycle_id}/executions",
                    params={"project_id": target_proj},
                )
                out["executions"] = (exec_res or {}).get("executions", exec_res)
            return json.dumps(out, default=str, indent=2)

        from ..graphify_engine.qc_uat import (
            list_uat_cycles,
            list_uat_executions,
            uat_status_provider,
        )

        metrics = uat_status_provider.get_release_uat_metrics(
            project_id=target_proj,
            release_tag=release_tag,
            branch=target_branch,
        )
        cycles = list_uat_cycles(
            project_id=target_proj,
            branch=target_branch,
            release_tag=release_tag,
        )
        payload: Dict[str, Any] = {
            "status": "ok",
            **metrics,
            "cycles": cycles,
        }
        if cycle_id:
            payload["executions"] = list_uat_executions(
                project_id=target_proj,
                cycle_id=cycle_id,
            )
        return json.dumps(payload, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_get_uat_status: {str(e)}"


@mcp_server.tool(
    name="projectbrain_submit_feedback",
    description="Submit AI feedback or domain correction into the M8 self-learning review queue with authenticated accountability attribution.",
    annotations=ToolAnnotations(readOnlyHint=False),
)
async def projectbrain_submit_feedback(
    user_correction_text: str,
    project_id: Optional[str] = None,
    feedback_type: str = "wrong_fact",
    source_surface: str = "mcp_tool",
    severity: str = "medium",
    source_id: Optional[str] = None,
    branch: str = "main",
    doc_key: Optional[str] = None,
    doc_version: Optional[str] = None,
    unit_index: Optional[int] = None,
    requirement_id: Optional[str] = None,
    query_text: str = "",
    ai_original_answer: str = "",
    source_memory_ids: Optional[List[str]] = None,
    rationale: str = "",
    responsible_owner: Optional[str] = None,
    visibility: str = "internal",
) -> str:
    """Record user feedback / AI correction in `pending_review` state."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        target_proj, eff_source, resolved_branch = _resolve_dms_mcp_target(
            project_id, branch=branch, source_id=source_id, default_branch="main"
        )
        target_branch = resolved_branch or "main"
        auth_err, auth_info = _check_mcp_auth_context(
            target_proj,
            write=True,
            allow_portal=True,
            tool_name="projectbrain_submit_feedback",
        )
        if auth_err:
            return f"Error: {auth_err}"

        is_client = bool(auth_info.get("client_only"))
        if is_pb_remote_mode():
            body: Dict[str, Any] = {
                "project_id": target_proj,
                "source_id": eff_source or "__default__",
                "branch": target_branch,
                "source_surface": source_surface,
                "feedback_type": feedback_type,
                "severity": severity,
                "user_correction_text": user_correction_text,
                "query_text": query_text,
                "ai_original_answer": ai_original_answer,
                "rationale": rationale,
                "visibility": "client_visible" if is_client else visibility,
            }
            if doc_key:
                body["doc_key"] = doc_key
            if doc_version:
                body["doc_version"] = doc_version
            if unit_index is not None:
                body["unit_index"] = unit_index
            if responsible_owner:
                body["responsible_owner"] = responsible_owner
            if not is_client:
                if requirement_id:
                    body["requirement_id"] = requirement_id
                if source_memory_ids:
                    body["source_memory_ids"] = source_memory_ids
            res = await _pb_remote_v3_request("POST", "/learning/feedback", json_body=body)
            return json.dumps(res, default=str, indent=2)

        from ..graphify_engine import doc_governance as _doc_gov_mod  # noqa: F401
        from ..graphify_engine.learning_engine import submit_feedback

        submitter = (
            auth_info.get("username")
            or os.getenv("PB_USER_NAME")
            or os.getenv("USER")
            or "mcp"
        )
        res = submit_feedback(
            project_id=target_proj,
            source_surface=source_surface,
            feedback_type=feedback_type,
            user_correction_text=user_correction_text,
            submitted_by_username=submitter,
            submitted_by_persona=auth_info.get("primary_persona") or "developer",
            submitted_by_role=auth_info.get("role") or "collaborator",
            severity=severity,
            source_id=eff_source or "__default__",
            branch=target_branch,
            doc_key=doc_key,
            doc_version=doc_version,
            unit_index=unit_index,
            requirement_id=requirement_id,
            query_text=query_text,
            ai_original_answer=ai_original_answer,
            source_memory_ids=source_memory_ids,
            rationale=rationale,
            responsible_owner=responsible_owner,
            visibility=visibility,
            is_client=is_client,
        )
        return json.dumps({"status": "ok", "feedback": res}, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_submit_feedback: {str(e)}"


@mcp_server.tool(
    name="projectbrain_query_learned_rules",
    description="Query approved learned knowledge rules (M8) scoped to a project, optional query, document key, contributor, or responsible owner.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_query_learned_rules(
    project_id: Optional[str] = None,
    query: Optional[str] = None,
    status: str = "active",
    doc_key: Optional[str] = None,
    contributed_by: Optional[str] = None,
    responsible_owner: Optional[str] = None,
    persona: Optional[str] = None,
    limit: int = 50,
) -> str:
    """Query learned knowledge rules with strict visibility filtering."""
    try:
        target_proj, _, _ = _resolve_dms_mcp_target(
            project_id, branch=None, default_branch=None
        )
        auth_err, auth_info = _check_mcp_auth_context(
            target_proj,
            write=False,
            allow_portal_approved_only=True,
            tool_name="projectbrain_query_learned_rules",
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request(
                "GET",
                "/learning/rules",
                params={
                    "project_id": target_proj,
                    "status": status,
                    "doc_key": doc_key,
                    "contributed_by": contributed_by,
                    "responsible_owner": responsible_owner,
                    "q": query,
                    "limit": limit,
                },
            )
            return json.dumps(res, default=str, indent=2)

        from ..graphify_engine.learning_engine import list_learned_rules

        rules = list_learned_rules(
            project_id=target_proj,
            status=status,
            doc_key=doc_key,
            contributed_by=contributed_by,
            responsible_owner=responsible_owner,
            query=query,
            client_only=bool(auth_info.get("client_only")),
            limit=limit,
        )
        if persona:
            p_low = persona.strip().lower()
            rules = [
                r
                for r in rules
                if not r.get("target_persona")
                or str(r.get("target_persona")).strip().lower() in (p_low, "all", "*")
            ]
        return json.dumps(
            {
                "status": "ok",
                "project_id": target_proj,
                "count": len(rules),
                "rules": rules,
            },
            default=str,
            indent=2,
        )
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_query_learned_rules: {str(e)}"


@mcp_server.tool(
    name="projectbrain_trace_feedback_attribution",
    description="Trace M8 accountability and attribution ledger (who contributed, who approved, responsible owner, and supersede lineage chains).",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_trace_feedback_attribution(
    project_id: Optional[str] = None,
    doc_key: Optional[str] = None,
    req_code: Optional[str] = None,
    rule_code: Optional[str] = None,
    username: Optional[str] = None,
) -> str:
    """Query the M8 feedback/rule accountability & attribution matrix."""
    try:
        target_proj, _, _ = _resolve_dms_mcp_target(
            project_id, branch=None, default_branch=None
        )
        auth_err, auth_info = _check_mcp_auth_context(
            target_proj,
            write=False,
            tool_name="projectbrain_trace_feedback_attribution",
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request(
                "GET",
                "/learning/attribution",
                params={
                    "project_id": target_proj,
                    "doc_key": doc_key,
                    "req_code": req_code,
                    "rule_code": rule_code,
                    "username": username,
                    "format": "json",
                },
            )
            return json.dumps(res, default=str, indent=2)

        from ..graphify_engine.learning_engine import query_attribution_matrix

        rows = query_attribution_matrix(
            project_id=target_proj,
            doc_key=doc_key,
            req_code=req_code,
            rule_code=rule_code,
            username=username,
            client_only=bool(auth_info.get("client_only")),
            format="json",
        )
        return json.dumps(
            {
                "status": "ok",
                "project_id": target_proj,
                "count": len(rows),
                "attribution": rows,
            },
            default=str,
            indent=2,
        )
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_trace_feedback_attribution: {str(e)}"


def _normalize_pitfalls_response(
    raw: Dict[str, Any],
    *,
    target_proj: str,
    target_source: str,
    target_branch: str,
    target_slug: str,
    client_only: bool,
) -> Dict[str, Any]:
    """Normalize local and remote pitfalls responses to a single REST-parity shape."""
    raw_page = raw.get("page") if isinstance(raw.get("page"), dict) else raw
    page_dict = dict(raw_page)
    based_on_ids = list(
        page_dict.get("based_on_observation_ids")
        if page_dict.get("based_on_observation_ids") is not None
        else (raw.get("based_on_observation_ids") or [])
    )
    raw_version = (
        page_dict.get("version")
        if page_dict.get("version") is not None
        else raw.get("version")
    )
    raw_updated = (
        page_dict.get("updated_at")
        if page_dict.get("updated_at") is not None
        else raw.get("updated_at")
    )
    raw_count = (
        page_dict.get("based_on_count")
        if page_dict.get("based_on_count") is not None
        else raw.get("based_on_count")
    )
    blocks = (
        page_dict.get("blocks")
        if page_dict.get("blocks") is not None
        else (raw.get("blocks") or [])
    )
    content_md = (
        page_dict.get("content_md")
        if page_dict.get("content_md") is not None
        else (raw.get("content_md") or "")
    )
    norm_page: Dict[str, Any] = {
        **page_dict,
        "page_id": page_dict.get("page_id", raw.get("page_id")),
        "project_id": page_dict.get("project_id", raw.get("project_id", target_proj)),
        "source_id": page_dict.get("source_id", raw.get("source_id", target_source)),
        "branch": page_dict.get("branch", raw.get("branch", target_branch)),
        "slug": page_dict.get("slug", raw.get("slug", target_slug)),
        "title": page_dict.get("title") or raw.get("title") or "Project Pitfalls & Lessons",
        "version": int(raw_version or 0),
        "updated_at": int(raw_updated or 0),
        "visibility": page_dict.get(
            "visibility",
            raw.get("visibility", "client_visible" if client_only else "internal"),
        ),
        "based_on_count": int(len(based_on_ids) if raw_count is None else raw_count),
        "based_on_observation_ids": based_on_ids,
        "blocks": blocks,
        "content_md": content_md,
        "exists": bool(page_dict.get("exists", raw.get("exists", False))),
    }
    return {
        "status": "success",
        "page": norm_page,
        "page_id": norm_page["page_id"],
        "project_id": norm_page["project_id"],
        "source_id": norm_page["source_id"],
        "branch": norm_page["branch"],
        "slug": norm_page["slug"],
        "title": norm_page["title"],
        "version": norm_page["version"],
        "updated_at": norm_page["updated_at"],
        "visibility": norm_page["visibility"],
        "based_on_count": norm_page["based_on_count"],
        "based_on_observation_ids": norm_page["based_on_observation_ids"],
        "blocks": norm_page["blocks"],
        "content_md": norm_page["content_md"],
        "exists": norm_page["exists"],
    }


@mcp_server.tool(
    name="projectbrain_get_project_pitfalls",
    description="Zero-LLM read of the Living Project Pitfalls & Lessons page (M8 v2) with strict project scope and portal visibility isolation.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_get_project_pitfalls(
    project_id: Optional[str] = None,
    source_id: Optional[str] = None,
    branch: Optional[str] = None,
    slug: str = "pitfalls",
) -> str:
    """Read `project_living_pages` (zero LLM tokens), filtering internal blocks for portal clients."""
    try:
        target_proj, eff_source, resolved_branch = _resolve_dms_mcp_target(
            project_id, branch=branch, source_id=source_id, default_branch=None
        )
        target_branch = resolved_branch or _resolve_mcp_project_root_branch(target_proj)
        target_source = eff_source or "__shared__"
        target_slug = str(slug or "pitfalls").strip() or "pitfalls"

        auth_err, auth_info = _check_mcp_auth_context(
            target_proj,
            write=False,
            allow_portal=True,
            tool_name="projectbrain_get_project_pitfalls",
        )
        if auth_err:
            return f"Error: {auth_err}"

        client_only = bool(auth_info.get("client_only"))

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request(
                "GET",
                "/learning/pitfalls-page",
                params={
                    "project_id": target_proj,
                    "source_id": target_source,
                    "branch": target_branch,
                    "slug": target_slug,
                },
            )
            if isinstance(res, dict) and res.get("status") != "error":
                return json.dumps(
                    _normalize_pitfalls_response(
                        res,
                        target_proj=target_proj,
                        target_source=target_source,
                        target_branch=target_branch,
                        target_slug=target_slug,
                        client_only=client_only,
                    ),
                    default=str,
                    indent=2,
                )
            return json.dumps(res, default=str, indent=2)

        from ..graphify_engine.living_pitfalls import get_project_pitfalls_page

        page = get_project_pitfalls_page(
            project_id=target_proj,
            source_id=target_source,
            branch=target_branch,
            slug=target_slug,
            client_only=client_only,
        )
        payload = _normalize_pitfalls_response(
            page,
            target_proj=target_proj,
            target_source=target_source,
            target_branch=target_branch,
            target_slug=target_slug,
            client_only=client_only,
        )
        return json.dumps(payload, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_get_project_pitfalls: {str(e)}"


@mcp_server.tool(
    name="projectbrain_report_mistake",
    description="Report a structured mistake, test/review/security finding, or contradiction into the M8 v2 self-learning pipeline (source_surface='mcp_tool').",
    annotations=ToolAnnotations(readOnlyHint=False),
)
async def projectbrain_report_mistake(
    summary: str,
    subject: str = "general",
    facet: str = "general",
    report_kind: str = "mcp_agent",
    method_and_evidence: str = "",
    rejected_alternative: str = "",
    claim_type: Optional[str] = None,
    severity: str = "medium",
    visibility: str = "internal",
    source_memory_ids: Optional[List[str]] = None,
    episode_id: Optional[str] = None,
    doc_key: Optional[str] = None,
    project_id: Optional[str] = None,
    source_id: Optional[str] = None,
    branch: Optional[str] = None,
    consolidate: bool = False,
) -> str:
    """Record a sanitized mistake episode (`source_surface='mcp_tool'`) and optionally consolidate."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        target_proj, eff_source, resolved_branch = _resolve_dms_mcp_target(
            project_id, branch=branch, source_id=source_id, default_branch=None
        )
        target_branch = resolved_branch or _resolve_mcp_project_root_branch(target_proj)
        target_source = eff_source or "__default__"

        auth_err, auth_info = _check_mcp_auth_context(
            target_proj,
            write=True,
            allow_portal=False,
            tool_name="projectbrain_report_mistake",
        )
        if auth_err:
            return f"Error: {auth_err}"

        if consolidate:
            write_err, write_auth_info = _check_mcp_write_rbac(
                target_proj, tool_name="projectbrain_report_mistake"
            )
            if write_err:
                return f"Error: {write_err}"
            auth_info = write_auth_info
            if auth_info.get("authenticated"):
                if auth_info.get("has_default_token"):
                    return (
                        "Error: Permission denied: Default seed token cannot be used "
                        "to trigger mistake consolidation. Rotate the admin token first."
                    )
                eff_role = str(auth_info.get("role") or "reader").strip().lower()
                eff_caps = set(auth_info.get("capabilities") or ())
                if eff_role != "admin" and "learning:approve" not in eff_caps:
                    return (
                        "Error: Permission denied: Missing required capability "
                        "'learning:approve' to trigger mistake consolidation."
                    )

        raw_summary = str(summary or "").strip()
        if not raw_summary:
            return "Error executing projectbrain_report_mistake: 'summary' is required."

        from ..graphify_engine.mistake_consolidator import (
            ALLOWED_REPORT_KINDS,
            VALID_CLAIM_TYPES,
            VALID_SEVERITIES,
            VALID_VISIBILITIES,
            consolidate_project_mistakes,
            ingest_mistake_report,
        )
        from ..server.security_guards import (
            strip_external_markdown_images,
            strip_memory_echo_blocks,
            strip_prompt_injection_delimiters,
        )

        def _clean_text(val: Any, max_len: int) -> str:
            cleaned = strip_memory_echo_blocks("" if val is None else str(val))
            cleaned = strip_prompt_injection_delimiters(cleaned)
            cleaned = strip_external_markdown_images(cleaned).strip()
            return cleaned[:max_len].strip() if len(cleaned) > max_len else cleaned

        clean_kind = str(report_kind or "mcp_agent").strip().lower()
        if clean_kind not in ALLOWED_REPORT_KINDS:
            return (
                f"Error executing projectbrain_report_mistake: Invalid report_kind '{report_kind}'. "
                f"Must be one of: {', '.join(ALLOWED_REPORT_KINDS)}."
            )

        clean_severity = str(severity or "medium").strip().lower()
        if clean_severity not in VALID_SEVERITIES:
            return (
                f"Error executing projectbrain_report_mistake: Invalid severity '{severity}'. "
                f"Must be one of: {', '.join(VALID_SEVERITIES)}."
            )

        clean_visibility = str(visibility or "internal").strip().lower()
        if clean_visibility not in VALID_VISIBILITIES:
            return (
                f"Error executing projectbrain_report_mistake: Invalid visibility '{visibility}'. "
                f"Must be one of: {', '.join(VALID_VISIBILITIES)}."
            )

        clean_claim_type: Optional[str] = None
        if claim_type is not None and str(claim_type).strip():
            ct_val = str(claim_type).strip().lower()
            if ct_val not in VALID_CLAIM_TYPES:
                return (
                    f"Error executing projectbrain_report_mistake: Invalid claim_type '{claim_type}'. "
                    f"Must be one of: {', '.join(VALID_CLAIM_TYPES)}."
                )
            clean_claim_type = ct_val

        clean_summary = _clean_text(raw_summary, 4000)
        if not clean_summary:
            return json.dumps(
                {
                    "status": "ok",
                    "project_id": target_proj,
                    "source_surface": "mcp_tool",
                    "ingested_count": 0,
                    "deduplicated_count": 0,
                    "deduplicated": False,
                    "skipped_echo_only": True,
                    "mistake_ids": [],
                    "mistake_id": None,
                },
                default=str,
                indent=2,
            )

        clean_subject = _clean_text(subject or "general", 200) or "general"
        clean_facet = _clean_text(facet or "general", 120) or "general"
        clean_evidence = _clean_text(method_and_evidence, 8000)
        clean_rejected = _clean_text(rejected_alternative, 4000)
        clean_mem_ids = [
            str(m).strip() for m in (source_memory_ids or []) if str(m).strip()
        ]

        report_payload: Dict[str, Any] = {
            "project_id": target_proj,
            "report_kind": clean_kind,
            "source_id": target_source,
            "branch": target_branch,
            "subject": clean_subject,
            "facet": clean_facet,
            "summary": clean_summary,
            "method_and_evidence": clean_evidence,
            "rejected_alternative": clean_rejected,
            "severity": clean_severity,
            "visibility": clean_visibility,
            "source_memory_ids": clean_mem_ids,
        }
        if clean_claim_type is not None:
            report_payload["claim_type"] = clean_claim_type
        if episode_id and str(episode_id).strip():
            report_payload["episode_id"] = str(episode_id).strip()[:120]
        if doc_key and str(doc_key).strip():
            report_payload["doc_key"] = str(doc_key).strip()[:200]

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request(
                "POST", "/learning/ingest-report", json_body=report_payload
            )
            if isinstance(res, dict):
                out_remote: Dict[str, Any] = {
                    **res,
                    "deduplicated": bool(
                        int(res.get("deduplicated_count") or 0) > 0
                        and int(res.get("ingested_count") or 0) == 0
                    ),
                }
                if consolidate:
                    try:
                        cons_res = await _pb_remote_v3_request(
                            "POST",
                            "/learning/consolidate",
                            json_body={
                                "project_id": target_proj,
                                "branch": target_branch,
                                "source_id": "__shared__",
                            },
                        )
                        out_remote["consolidation"] = (
                            {"status": "success", **cons_res}
                            if isinstance(cons_res, dict)
                            else cons_res
                        )
                    except Exception as cons_exc:
                        out_remote["consolidation_error"] = str(cons_exc)
                return json.dumps(out_remote, default=str, indent=2)
            return json.dumps(res, default=str, indent=2)

        actor_username = (
            auth_info.get("username")
            or os.getenv("PB_USER_NAME")
            or os.getenv("USER")
            or "mcp"
        )
        res = ingest_mistake_report(
            project_id=target_proj,
            payload=report_payload,
            actor_username=actor_username,
            actor_persona=auth_info.get("primary_persona") or "developer",
            actor_role=auth_info.get("role") or "collaborator",
        )
        out: Dict[str, Any] = {
            **res,
            "deduplicated": bool(
                int(res.get("deduplicated_count") or 0) > 0
                and int(res.get("ingested_count") or 0) == 0
            ),
        }
        if consolidate:
            cons_res = await consolidate_project_mistakes(
                project_id=target_proj,
                branch=target_branch,
                actor_username=actor_username,
            )
            out["consolidation"] = (
                {"status": "success", **cons_res}
                if isinstance(cons_res, dict)
                else cons_res
            )
        return json.dumps(out, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_report_mistake: {str(e)}"


# ===========================================================================
# M9: Document-Level ACL, Fast Discovery Triage & Working Sets MCP Tools
# ===========================================================================


@mcp_server.tool(
    name="projectbrain_discover_documents",
    description="Fast metadata and unit triage across authorized project documents (EN/VI/JA TF-IDF ranking) without leaking unauthorized documents.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_discover_documents(
    query: str,
    project_id: Optional[str] = None,
    branch: Optional[str] = None,
    source_id: Optional[str] = None,
    doc_role: Optional[str] = None,
    folder_prefix: Optional[str] = None,
    top_k: int = 20,
) -> str:
    """Rank ACL-authorized documents by metadata and unit relevance."""
    try:
        target_proj, eff_source, resolved_branch = _resolve_dms_mcp_target(
            project_id, branch=branch, source_id=source_id, default_branch=None
        )
        target_branch = resolved_branch or _resolve_mcp_project_root_branch(target_proj)
        auth_err, auth_info = _check_mcp_auth_context(
            target_proj,
            write=False,
            allow_portal_approved_only=True,
            tool_name="projectbrain_discover_documents",
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            body: Dict[str, Any] = {
                "project_id": target_proj,
                "query": query,
                "branch": target_branch,
                "top_k": top_k,
            }
            if eff_source:
                body["source_id"] = eff_source
            if doc_role:
                body["doc_role"] = doc_role
            if folder_prefix:
                body["folder_prefix"] = folder_prefix
            res = await _pb_remote_v3_request("POST", "/dms/discover", json_body=body)
            return json.dumps(res, default=str, indent=2)

        from ..graphify_engine.doc_scope_engine import discover_relevant_documents

        actor_user, actor_role, actor_persona, approved_only = _resolve_mcp_scope_actor(auth_info)
        res = discover_relevant_documents(
            project_id=target_proj,
            query=query,
            username=actor_user,
            role=actor_role,
            persona=actor_persona,
            branch=target_branch,
            source_id=eff_source,
            doc_role=doc_role,
            folder_prefix=folder_prefix,
            approved_only=approved_only,
            top_k=top_k,
        )
        return json.dumps(
            {
                "status": "ok",
                "project_id": target_proj,
                "branch": target_branch,
                "source_id": eff_source,
                **res,
            },
            default=str,
            indent=2,
        )
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_discover_documents: {str(e)}"


@mcp_server.tool(
    name="projectbrain_list_working_sets",
    description="List accessible document working sets for the current user (and optional shared sets) with live ACL-filtered effective_docs_count and revoked_count.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_list_working_sets(
    project_id: Optional[str] = None,
    include_shared: bool = True,
) -> str:
    """List scoped document working sets visible to the current actor."""
    try:
        target_proj, _, _ = _resolve_dms_mcp_target(
            project_id, branch=None, default_branch=None
        )
        auth_err, auth_info = _check_mcp_auth_context(
            target_proj,
            write=False,
            allow_portal_approved_only=True,
            tool_name="projectbrain_list_working_sets",
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            res = await _pb_remote_v3_request(
                "GET",
                "/dms/working-sets",
                params={"project_id": target_proj, "include_shared": include_shared},
            )
            return json.dumps(res, default=str, indent=2)

        from ..graphify_engine.doc_scope_engine import list_working_sets

        actor_user, actor_role, actor_persona, approved_only = _resolve_mcp_scope_actor(auth_info)
        sets = list_working_sets(
            project_id=target_proj,
            username=actor_user,
            role=actor_role,
            persona=actor_persona,
            include_shared=include_shared,
            approved_only=approved_only,
        )
        active_ws_id = next((s["id"] for s in sets if s.get("is_active")), None)
        return json.dumps(
            {
                "status": "ok",
                "project_id": target_proj,
                "count": len(sets),
                "active_working_set_id": active_ws_id,
                "working_sets": sets,
            },
            default=str,
            indent=2,
        )
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_list_working_sets: {str(e)}"


@mcp_server.tool(
    name="projectbrain_manage_working_set",
    description="Create, update, activate, deactivate, or delete a scoped document working set (ACL-validated).",
    annotations=ToolAnnotations(readOnlyHint=False),
)
async def projectbrain_manage_working_set(
    action: str,
    project_id: Optional[str] = None,
    name: Optional[str] = None,
    working_set_id: Optional[str] = None,
    doc_keys: Optional[List[str]] = None,
    description: str = "",
    activate: bool = True,
    is_shared: bool = False,
) -> str:
    """Manage scoped document working sets (`create`, `update`, `activate`, `deactivate`, `delete`)."""
    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        act = str(action or "").strip().lower()
        if act not in {"create", "update", "activate", "deactivate", "delete"}:
            return (
                f"Error executing projectbrain_manage_working_set: Invalid action '{action}'. "
                "Must be one of: create, update, activate, deactivate, delete."
            )

        target_proj, eff_source, resolved_branch = _resolve_dms_mcp_target(
            project_id, branch=None, default_branch="main"
        )
        target_branch = resolved_branch or "main"
        auth_err, auth_info = _check_mcp_auth_context(
            target_proj,
            write=True,
            allow_portal=True,
            allow_portal_approved_only=True,
            tool_name="projectbrain_manage_working_set",
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            if act == "create":
                if not name or not str(name).strip():
                    return "Error executing projectbrain_manage_working_set: 'name' is required for action='create'."
                body: Dict[str, Any] = {
                    "project_id": target_proj,
                    "name": str(name).strip(),
                    "description": description or "",
                    "doc_keys": doc_keys or [],
                    "branch": target_branch,
                    "activate": activate,
                    "is_shared": is_shared,
                }
                if eff_source:
                    body["source_id"] = eff_source
                res = await _pb_remote_v3_request("POST", "/dms/working-sets", json_body=body)
                return json.dumps(res, default=str, indent=2)
            if act == "update":
                if not working_set_id or not str(working_set_id).strip():
                    return "Error executing projectbrain_manage_working_set: 'working_set_id' is required for action='update'."
                upd_body: Dict[str, Any] = {"project_id": target_proj, "is_shared": is_shared}
                if name is not None:
                    upd_body["name"] = name
                if description != "":
                    upd_body["description"] = description
                if doc_keys is not None:
                    upd_body["doc_keys"] = doc_keys
                res = await _pb_remote_v3_request(
                    "PUT", f"/dms/working-sets/{working_set_id}", json_body=upd_body
                )
                return json.dumps(res, default=str, indent=2)
            if act == "activate":
                if not working_set_id or not str(working_set_id).strip():
                    return "Error executing projectbrain_manage_working_set: 'working_set_id' is required for action='activate'."
                res = await _pb_remote_v3_request(
                    "POST",
                    f"/dms/working-sets/{working_set_id}/activate",
                    json_body={"project_id": target_proj},
                )
                return json.dumps(res, default=str, indent=2)
            if act == "deactivate":
                ws_seg = str(working_set_id).strip() if working_set_id and str(working_set_id).strip() else "active"
                res = await _pb_remote_v3_request(
                    "POST",
                    f"/dms/working-sets/{ws_seg}/deactivate",
                    json_body={"project_id": target_proj},
                )
                return json.dumps(res, default=str, indent=2)
            # delete
            if not working_set_id or not str(working_set_id).strip():
                return "Error executing projectbrain_manage_working_set: 'working_set_id' is required for action='delete'."
            res = await _pb_remote_v3_request(
                "DELETE",
                f"/dms/working-sets/{working_set_id}",
                params={"project_id": target_proj},
            )
            return json.dumps(res, default=str, indent=2)

        from ..graphify_engine.doc_scope_engine import (
            activate_working_set,
            create_working_set,
            deactivate_working_set,
            delete_working_set,
            get_working_set,
            update_working_set,
        )

        actor_user, actor_role, actor_persona, approved_only = _resolve_mcp_scope_actor(auth_info)

        if act == "create":
            if not name or not str(name).strip():
                return "Error executing projectbrain_manage_working_set: 'name' is required for action='create'."
            ws = create_working_set(
                target_proj,
                str(name),
                owner_username=actor_user,
                role=actor_role,
                persona=actor_persona,
                description=description or "",
                doc_keys=doc_keys,
                source_id=eff_source,
                branch=target_branch,
                activate=activate,
                is_shared=is_shared,
                approved_only=approved_only,
            )
            return json.dumps(
                {"status": "ok", "action": "create", "project_id": target_proj, "working_set": ws},
                default=str,
                indent=2,
            )

        if act == "update":
            if not working_set_id or not str(working_set_id).strip():
                return "Error executing projectbrain_manage_working_set: 'working_set_id' is required for action='update'."
            ws = update_working_set(
                target_proj,
                str(working_set_id),
                username=actor_user,
                role=actor_role,
                persona=actor_persona,
                name=name,
                description=description if description != "" else None,
                doc_keys=doc_keys,
                is_shared=is_shared,
                approved_only=approved_only,
            )
            return json.dumps(
                {"status": "ok", "action": "update", "project_id": target_proj, "working_set": ws},
                default=str,
                indent=2,
            )

        if act == "activate":
            if not working_set_id or not str(working_set_id).strip():
                return "Error executing projectbrain_manage_working_set: 'working_set_id' is required for action='activate'."
            ws = activate_working_set(
                target_proj,
                str(working_set_id),
                username=actor_user,
                role=actor_role,
                persona=actor_persona,
            )
            return json.dumps(
                {"status": "ok", "action": "activate", "project_id": target_proj, "working_set": ws},
                default=str,
                indent=2,
            )

        if act == "deactivate":
            deact_user = actor_user
            if working_set_id and str(working_set_id).strip():
                ws_info = get_working_set(
                    target_proj,
                    str(working_set_id),
                    username=actor_user,
                    role=actor_role,
                    persona=actor_persona,
                    approved_only=approved_only,
                )
                ws_owner = str(ws_info.get("owner_username") or "")
                if ws_owner and ws_owner != actor_user:
                    if actor_role != "admin":
                        return (
                            f"Error executing projectbrain_manage_working_set: "
                            f"Only owner '{ws_owner}' or admin may deactivate working set '{working_set_id}'."
                        )
                    deact_user = ws_owner
            res = deactivate_working_set(target_proj, username=deact_user)
            return json.dumps(
                {"status": "ok", "action": "deactivate", **res},
                default=str,
                indent=2,
            )

        # delete
        if not working_set_id or not str(working_set_id).strip():
            return "Error executing projectbrain_manage_working_set: 'working_set_id' is required for action='delete'."
        res = delete_working_set(
            target_proj,
            str(working_set_id),
            username=actor_user,
            role=actor_role,
        )
        return json.dumps(
            {"status": "ok", "action": "delete", **res},
            default=str,
            indent=2,
        )
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return f"Error executing projectbrain_manage_working_set: {str(e)}"


# ===========================================================================
# Phase 4: Dynamic Workflows MCP Tools (RBAC + High-Risk Gate + DLP-Masked)
# ===========================================================================

_WF_MCP_TRIGGER_ALLOWED_PERSONAS = frozenset({"admin", "pm", "tech_lead", "ba", "qc"})
_WF_MCP_VIEW_DENIED_PERSONAS = frozenset({"auditor", "client", "trainee"})
_WF_MCP_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{3,64}\Z")


def _check_mcp_workflow_trigger_rbac(
    resolved_project_id: str,
    *,
    tool_name: str = "projectbrain_trigger_workflow",
) -> Tuple[Optional[str], Dict[str, Any]]:
    """Enforce workflow trigger RBAC (`admin`/`pm`/`tech_lead`/`ba`/`qc` + `workflow:run` + project scope)."""
    write_err, auth_info = _check_mcp_write_rbac(
        resolved_project_id, tool_name=tool_name
    )
    if write_err:
        return write_err, auth_info

    if not auth_info.get("authenticated"):
        return (
            "Permission denied: Authentication is required to trigger project workflows.",
            auth_info,
        )

    raw_allowed = str(auth_info.get("allowed_projects") or "").strip()
    if raw_allowed == "__none__":
        return (
            "Permission denied: Account has no allowed projects ('__none__').",
            auth_info,
        )

    eff_role = str(auth_info.get("role") or "reader").strip().lower()
    eff_persona = str(auth_info.get("primary_persona") or "").strip().lower()
    eff_caps = {str(c).strip() for c in (auth_info.get("capabilities") or ())}

    if eff_role != "admin":
        if (
            eff_persona in _WF_MCP_VIEW_DENIED_PERSONAS
            or "portal:only" in eff_caps
            or eff_role != "collaborator"
            or "workflow:run" not in eff_caps
            or eff_persona not in _WF_MCP_TRIGGER_ALLOWED_PERSONAS
        ):
            return (
                "Permission denied: Requires admin, pm, tech_lead, ba, or qc "
                "with 'workflow:run' capability to trigger workflows.",
                auth_info,
            )

    return None, auth_info


def _check_mcp_workflow_view_rbac(
    resolved_project_id: str,
    *,
    tool_name: str = "projectbrain_get_workflow_run",
) -> Tuple[Optional[str], Dict[str, Any]]:
    """Enforce authenticated project viewer access (blocks auditor/client/trainee/cross-project)."""
    raw_req_role = mcp_request_role.get() or os.getenv("PB_MCP_ROLE")
    if raw_req_role is not None and str(raw_req_role).strip():
        norm_req_role = str(raw_req_role).strip().lower()
        if norm_req_role in _WF_MCP_VIEW_DENIED_PERSONAS:
            return (
                f"Permission denied: Role '{norm_req_role}' cannot access workflow runs.",
                {},
            )

    auth_err, auth_info = _check_mcp_auth_context(
        resolved_project_id,
        write=False,
        allow_portal=False,
        tool_name=tool_name,
    )
    if auth_err:
        return auth_err, auth_info

    if not auth_info.get("authenticated"):
        return (
            "Permission denied: Authentication is required to view workflow runs.",
            auth_info,
        )

    raw_allowed = str(auth_info.get("allowed_projects") or "").strip()
    if raw_allowed == "__none__":
        return (
            "Permission denied: Account has no allowed projects ('__none__').",
            auth_info,
        )

    eff_role = str(auth_info.get("role") or "reader").strip().lower()
    eff_persona = str(auth_info.get("primary_persona") or "").strip().lower()
    eff_caps = {str(c).strip() for c in (auth_info.get("capabilities") or ())}

    if eff_role != "admin" and (
        eff_persona in _WF_MCP_VIEW_DENIED_PERSONAS or "portal:only" in eff_caps
    ):
        return (
            f"Permission denied: Persona '{eff_persona or 'restricted'}' cannot access workflow runs.",
            auth_info,
        )

    return None, auth_info


@mcp_server.tool(
    name="projectbrain_trigger_workflow",
    description="Trigger an active project workflow run under caller RBAC and high-risk approval gates.",
    annotations=ToolAnnotations(readOnlyHint=False),
)
async def projectbrain_trigger_workflow(
    project_id: str,
    workflow_id: str,
    trigger_input_json: str = "{}",
    version: Optional[int] = None,
) -> str:
    """Start an active project workflow run (`trigger_type='mcp'`) with zero approval-gate bypass."""
    from ..gateway.dlp import mask_object, mask_text

    try:
        if check_read_only():
            return "Error: Operation not permitted. The ProjectBrain server is currently running in Read-Only mode."

        clean_proj_raw = str(project_id or "").strip()
        if not clean_proj_raw:
            return "Error executing projectbrain_trigger_workflow: 'project_id' is required."
        raw_wf_id = workflow_id if isinstance(workflow_id, str) else ""
        if not _WF_MCP_SAFE_ID_RE.fullmatch(raw_wf_id):
            return json.dumps({"error": "invalid_workflow_id"})
        clean_wf_id = raw_wf_id

        target_proj, _, _ = _resolve_dms_mcp_target(
            clean_proj_raw, branch=None, default_branch=None
        )
        auth_err, auth_info = _check_mcp_workflow_trigger_rbac(
            target_proj, tool_name="projectbrain_trigger_workflow"
        )
        if auth_err:
            return f"Error: {auth_err}"

        if isinstance(trigger_input_json, dict):
            trigger_input: Dict[str, Any] = dict(trigger_input_json)
        elif trigger_input_json is None or not str(trigger_input_json).strip():
            trigger_input = {}
        else:
            try:
                parsed_input = json.loads(str(trigger_input_json))
            except Exception as parse_exc:
                safe_parse_err, _ = mask_text(str(parse_exc))
                return (
                    f"Error executing projectbrain_trigger_workflow: "
                    f"Invalid trigger_input_json: {safe_parse_err}"
                )
            if not isinstance(parsed_input, dict):
                return (
                    "Error executing projectbrain_trigger_workflow: "
                    "'trigger_input_json' must decode to a JSON object."
                )
            trigger_input = parsed_input

        eff_version: Optional[int] = None
        if version is not None:
            if isinstance(version, bool) or not isinstance(version, int) or version < 1:
                return (
                    "Error executing projectbrain_trigger_workflow: "
                    "'version' must be a positive integer."
                )
            eff_version = int(version)

        if is_pb_remote_mode():
            body: Dict[str, Any] = {
                "project_id": target_proj,
                "trigger_input": trigger_input,
                "trigger_type": "mcp",
            }
            if eff_version is not None:
                body["version"] = eff_version
            quoted_wf_id = urllib.parse.quote(clean_wf_id, safe="")
            res = await _pb_remote_v3_request(
                "POST", f"/workflows/{quoted_wf_id}/runs", json_body=body
            )
            if isinstance(res, dict) and res.get("run_id"):
                ver_val = res.get("version_num")
                if ver_val is None:
                    ver_val = res.get("version", eff_version)
                sanitized_remote = {
                    "run_id": res.get("run_id"),
                    "workflow_id": res.get("workflow_id", clean_wf_id),
                    "version": int(ver_val) if ver_val is not None else eff_version,
                    "status": res.get("status", "queued"),
                    "project_id": res.get("project_id", target_proj),
                }
                masked_remote, _ = mask_object(sanitized_remote)
                return json.dumps(masked_remote, default=str, indent=2)
            masked_raw, _ = mask_object(res)
            return json.dumps(masked_raw, default=str, indent=2)

        from ..workflows.dag_engine import get_workflow_engine
        from ..workflows.store import get_workflow

        wf = get_workflow(clean_wf_id, target_proj)
        wf_status = str(wf.get("status") or "").strip().lower()
        if wf_status != "active":
            return (
                f"Error executing projectbrain_trigger_workflow: Workflow '{clean_wf_id}' "
                f"has status '{wf_status}' and must be 'active' to trigger via MCP."
            )

        actor_username = str(auth_info.get("username") or "").strip() or "mcp"
        actor_role = str(auth_info.get("role") or "collaborator").strip().lower() or "collaborator"
        actor_persona = (
            str(auth_info.get("primary_persona") or actor_role).strip().lower() or actor_role
        )
        actor_caps = tuple(str(c).strip() for c in (auth_info.get("capabilities") or ()))

        run_summary = await get_workflow_engine().start_run(
            clean_wf_id,
            target_proj,
            trigger_input=trigger_input,
            version=eff_version,
            trigger_type="mcp",
            actor_username=actor_username,
            actor_role=actor_role,
            actor_persona=actor_persona,
            actor_capabilities=actor_caps,
        )

        ver_num = run_summary.get("version_num")
        if ver_num is None:
            ver_num = run_summary.get("version", eff_version)
        payload = {
            "run_id": run_summary.get("run_id"),
            "workflow_id": run_summary.get("workflow_id", clean_wf_id),
            "version": int(ver_num) if ver_num is not None else eff_version,
            "status": run_summary.get("status", "queued"),
            "project_id": run_summary.get("project_id", target_proj),
        }
        masked_payload, _ = mask_object(payload)
        return json.dumps(masked_payload, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        safe_err, _ = mask_text(str(e))
        return f"Error executing projectbrain_trigger_workflow: {safe_err}"


@mcp_server.tool(
    name="projectbrain_get_workflow_run",
    description="Inspect workflow run progress, step statuses, and DLP-masked outputs within an authorized project.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
async def projectbrain_get_workflow_run(
    project_id: str,
    run_id: str,
) -> str:
    """Fetch a project-scoped workflow run and its step runs with DLP masking applied."""
    from ..gateway.dlp import mask_object, mask_text

    try:
        clean_proj_raw = str(project_id or "").strip()
        if not clean_proj_raw:
            return "Error executing projectbrain_get_workflow_run: 'project_id' is required."
        raw_run_id = run_id if isinstance(run_id, str) else ""
        if not _WF_MCP_SAFE_ID_RE.fullmatch(raw_run_id):
            return json.dumps({"error": "invalid_run_id"})
        clean_run_id = raw_run_id

        target_proj, _, _ = _resolve_dms_mcp_target(
            clean_proj_raw, branch=None, default_branch=None
        )
        auth_err, _ = _check_mcp_workflow_view_rbac(
            target_proj, tool_name="projectbrain_get_workflow_run"
        )
        if auth_err:
            return f"Error: {auth_err}"

        if is_pb_remote_mode():
            quoted_run_id = urllib.parse.quote(clean_run_id, safe="")
            res = await _pb_remote_v3_request("GET", f"/workflows/runs/{quoted_run_id}")
            if isinstance(res, dict) and isinstance(res.get("run"), dict):
                run_proj = str(res["run"].get("project_id") or "").strip()
                if run_proj and run_proj != target_proj:
                    return (
                        "Error: Permission denied: Workflow run belongs to a different project."
                    )
                masked_remote, _ = mask_object(
                    {"run": res["run"], "steps": res.get("steps") or []}
                )
                return json.dumps(masked_remote, default=str, indent=2)
            masked_raw, _ = mask_object(res)
            return json.dumps(masked_raw, default=str, indent=2)

        from ..workflows.store import get_run, list_step_runs

        run = get_run(clean_run_id, project_id=target_proj, include_steps=False)
        steps = list_step_runs(clean_run_id, project_id=target_proj)
        masked_payload, _ = mask_object({"run": run, "steps": steps})
        return json.dumps(masked_payload, default=str, indent=2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        safe_err, _ = mask_text(str(e))
        return f"Error executing projectbrain_get_workflow_run: {safe_err}"


# Dynamically register custom extensions
try:
    project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    from extensions_mcp.loader import load_extensions
    load_extensions(mcp_server)
except Exception as e:
    logger.error(f"Failed to load custom MCP extensions: {e}")
    logger.error(traceback.format_exc())

async def run_mcp_server():
    await mcp_server.run_stdio_async()


