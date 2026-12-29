# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Multi-project scoped membership CRUD and authorization resolvers (INV-MEM-01..05).

Provides dual-dialect (SQLite 3 & PostgreSQL 16) persistence and pure permission
resolution for the four explicit per-project membership tiers:

- ``lead``: Sub-project leader managing a single bound project (still strictly
  jailed to that project's workspace root and capped below global admin).
- ``member``: Core project member inheriting the account's role preset, custom
  capability overrides, and account ``allowed_tools``.
- ``kb_reader``: Cross-project read-only Knowledge + CodeGraph/Source Explorer +
  the 12 read-only MCP investigate/estimate tools (strictly intersected with
  the account's own ``allowed_tools`` so ``ba``/``qc`` never escalate).
- ``doc_reader``: Cross-project Docs-only read-only access (Docs-only MCP read
  tools intersected with the account's own ``allowed_tools``; denies CodeGraph,
  Source Explorer, server disk, and all mutations).
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from ..core.config import env
from ..core.db import db
from .db_tx import atomic_txn, execute_rowcount, fetchall, fetchone
from .presets import COLLABORATOR_FORBIDDEN_CAPABILITIES, ODC_ROLE_PRESETS

VALID_MEMBERSHIP_ROLES: frozenset[str] = frozenset(
    {"lead", "member", "kb_reader", "doc_reader"}
)
MEMBERSHIP_ROLE_ORDER: Tuple[str, ...] = ("lead", "member", "kb_reader", "doc_reader")
DEFAULT_CROSS_PROJECT_MEMBERSHIP_ROLE: str = "kb_reader"

KB_READER_CAPABILITIES: frozenset[str] = frozenset(
    {"doc:read", "doc:read_approved", "copilot:ask"}
)
DOC_READER_CAPABILITIES: frozenset[str] = frozenset(
    {"doc:read", "doc:read_approved", "copilot:ask"}
)
LEAD_PROJECT_CAPABILITY_FLOOR: frozenset[str] = frozenset(
    {
        "doc:read",
        "doc:read_approved",
        "doc:write",
        "docs:import_server",
        "docs:manage_folders",
        "graph:build",
        "copilot:ask",
    }
)

KB_READER_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "projectbrain_list_sources",
        "projectbrain_query",
        "projectbrain_query_codegraph",
        "projectbrain_query_graphify",
        "projectbrain_hybrid_query",
        "projectbrain_cross_source_impact",
        "projectbrain_trace_code_and_docs",
        "projectbrain_discover_documents",
        "projectbrain_get_document_content",
        "projectbrain_get_project_pitfalls",
        "projectbrain_query_learned_rules",
        "projectbrain_database_topology",
    }
)
DOC_READER_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "projectbrain_discover_documents",
        "projectbrain_get_document_content",
        "projectbrain_query",
    }
)

# Plan aliases for cross-module clarity.
KB_READER_ALLOWED_CAPABILITIES = KB_READER_CAPABILITIES
DOC_READER_ALLOWED_CAPABILITIES = DOC_READER_CAPABILITIES
KB_READER_ALLOWED_MCP_TOOLS = KB_READER_MCP_TOOLS
DOC_READER_ALLOWED_MCP_TOOLS = DOC_READER_MCP_TOOLS

_FORBIDDEN_LEAD_PREFIXES: Tuple[str, ...] = ("admin:", "gateway:")
_RESTRICTED_READ_PERSONAS: frozenset[str] = frozenset({"client", "trainee", "auditor"})
_NON_CODE_PRESETS: frozenset[str] = frozenset(
    {"ba", "qc", "client_portal", "auditor", "trainee"}
)
_DOC_READ_IMPLIED_CAPABILITIES: frozenset[str] = frozenset(
    {"doc:read", "doc:write", "doc:approve", "doc:baseline"}
)
_MEMBERSHIP_ROLE_RANK: Dict[str, int] = {
    role: idx for idx, role in enumerate(MEMBERSHIP_ROLE_ORDER)
}

_PROJECT_MEMBERSHIPS_DDL: Tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS project_memberships (
        username TEXT NOT NULL,
        project_id TEXT NOT NULL,
        membership_role TEXT NOT NULL DEFAULT 'member',
        granted_by TEXT,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (username, project_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_proj_memberships_project "
    "ON project_memberships(project_id, membership_role)",
    "CREATE INDEX IF NOT EXISTS idx_proj_memberships_user "
    "ON project_memberships(username)",
)

_schema_lock = threading.Lock()
_ensured_conn: Any = None
_ensured_db_url: Optional[str] = None


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _normalize_username(username: str) -> str:
    if not isinstance(username, str):
        raise ValueError("username must be a non-empty string.")
    cleaned = username.strip()
    if not cleaned or _has_control_chars(cleaned) or any(ch.isspace() for ch in cleaned):
        raise ValueError(f"Invalid username: {username!r}")
    return cleaned


def _normalize_project_id_for_write(project_id: str) -> str:
    if not isinstance(project_id, str):
        raise ValueError("project_id must be a non-empty string.")
    cleaned = project_id.strip()
    if (
        not cleaned
        or cleaned in ("*", "__none__", ".", "..")
        or "," in cleaned
        or "@" in cleaned
        or ":" in cleaned
        or _has_control_chars(cleaned)
        or any(ch.isspace() for ch in cleaned)
    ):
        raise ValueError(f"Invalid project_id: {project_id!r}")
    return cleaned


def _validate_membership_role(membership_role: str) -> str:
    if not isinstance(membership_role, str):
        raise ValueError("membership_role must be a string.")
    cleaned = membership_role.strip().lower()
    if cleaned not in VALID_MEMBERSHIP_ROLES:
        allowed = ", ".join(MEMBERSHIP_ROLE_ORDER)
        raise ValueError(
            f"Invalid membership_role '{membership_role}'. Allowed values: {allowed}."
        )
    return cleaned


def _project_lookup_candidates(project_id: Optional[str]) -> Tuple[str, ...]:
    """Return lookup candidates matching ``routes/auth.py`` project@source:branch rules."""
    if not isinstance(project_id, str):
        return ()
    candidate = project_id.strip()
    if not candidate:
        return ()
    project_and_source = candidate.split(":", 1)[0].strip()
    base_project = project_and_source.split("@", 1)[0].strip()
    ordered: List[str] = []
    for item in (candidate, project_and_source, base_project):
        if item and item not in ordered:
            ordered.append(item)
    return tuple(ordered)


def _base_project_id(project_id: Optional[str]) -> str:
    candidates = _project_lookup_candidates(project_id)
    return candidates[-1] if candidates else ""


def _parse_allowed_projects(raw: Optional[str]) -> Tuple[bool, bool, List[str]]:
    """Parse ``allowed_projects`` into ``(is_wildcard, is_none, explicit_items)``."""
    cleaned = (raw or "*").strip()
    if not cleaned or cleaned == "*":
        return (True, False, [])
    if cleaned == "__none__":
        return (False, True, [])
    items: List[str] = []
    seen: Set[str] = set()
    for part in cleaned.split(","):
        item = part.strip()
        if not item:
            continue
        if item == "*":
            return (True, False, [])
        if item != "__none__" and item not in seen:
            seen.add(item)
            items.append(item)
    if not items:
        return (False, True, [])
    return (False, False, items)


def _is_project_in_allowed_str(project_id: str, allowed_projects_str: Optional[str]) -> bool:
    is_wildcard, is_none, items = _parse_allowed_projects(allowed_projects_str)
    if is_none:
        return False
    if is_wildcard:
        return True
    item_set = set(items)
    return any(cand in item_set for cand in _project_lookup_candidates(project_id))


def _parse_allowed_tools(raw: Any) -> Optional[Set[str]]:
    """Parse ``allowed_tools`` into ``None`` (unrestricted) or an explicit set."""
    if raw is None:
        return None
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned or cleaned == "*":
            return None
        if cleaned == "__none__":
            return set()
        tokens = [part.strip() for part in cleaned.split(",")]
    elif isinstance(raw, (list, tuple, set, frozenset)):
        tokens = [str(part).strip() for part in raw if part is not None]
        if not tokens:
            return set()
    else:
        return set()

    tools: Set[str] = set()
    for token in tokens:
        if not token or token == "__none__":
            continue
        if token == "*":
            return None
        tools.add(token)
    return tools


def _is_admin_account(account: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(account, dict):
        return False
    return str(account.get("role") or "").strip().lower() == "admin"


def _account_personas(account: Dict[str, Any]) -> Tuple[str, str]:
    primary_persona = str(account.get("primary_persona") or "").strip().lower()
    role_preset = str(account.get("role_preset") or "").strip().lower()
    return (primary_persona, role_preset)


def _is_client_account(account: Dict[str, Any], raw_caps: Set[str]) -> bool:
    primary_persona, role_preset = _account_personas(account)
    base_role = str(account.get("role") or "reader").strip().lower()
    return (
        primary_persona == "client"
        or role_preset in ("client", "client_portal")
        or (base_role == "reader" and "portal:only" in raw_caps)
    )


def _is_restricted_read_account(account: Dict[str, Any], raw_caps: Set[str]) -> bool:
    primary_persona, role_preset = _account_personas(account)
    return (
        _is_client_account(account, raw_caps)
        or primary_persona in _RESTRICTED_READ_PERSONAS
        or role_preset in _RESTRICTED_READ_PERSONAS
    )


def _expand_effective_read_caps(account: Dict[str, Any], raw_caps: Set[str]) -> Set[str]:
    """Infer baseline ``doc:read`` / ``doc:read_approved`` for internal doc-capable accounts.

    Existing ODC presets (``developer``, ``ba``, ``qc``, ``tech_lead``, ``pm``) omit
    explicit ``doc:read`` entries while granting ``doc:write`` / ``doc:approve`` /
    ``doc:baseline``. Restricted personas (``client``, ``trainee``, ``auditor``) and
    narrowed tokens without doc-read/write capabilities are never escalated.
    """
    expanded = set(raw_caps)
    if _is_restricted_read_account(account, raw_caps):
        return expanded
    if expanded & _DOC_READ_IMPLIED_CAPABILITIES:
        expanded.add("doc:read")
        expanded.add("doc:read_approved")
    return expanded


def ensure_project_memberships_schema() -> None:
    """Idempotently ensure ``project_memberships`` table and indexes exist on Master DB."""
    global _ensured_conn, _ensured_db_url
    db.connect()
    current_url = getattr(env, "database_url", None)
    if db.conn is _ensured_conn and current_url == _ensured_db_url:
        return

    with _schema_lock:
        db.connect()
        current_url = getattr(env, "database_url", None)
        if db.conn is _ensured_conn and current_url == _ensured_db_url:
            return
        with atomic_txn():
            for ddl in _PROJECT_MEMBERSHIPS_DDL:
                db.execute(ddl)
        _ensured_conn = db.conn
        _ensured_db_url = current_url


def _format_membership_row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "username": str(row.get("username") or "").strip(),
        "project_id": str(row.get("project_id") or "").strip(),
        "membership_role": str(row.get("membership_role") or "member").strip().lower(),
        "granted_by": row.get("granted_by"),
        "created_at": int(row["created_at"]) if row.get("created_at") is not None else None,
        "updated_at": int(row["updated_at"]) if row.get("updated_at") is not None else None,
    }


def get_membership(username: str, project_id: str) -> Optional[Dict[str, Any]]:
    """Fetch a single explicit ``project_memberships`` row, or ``None`` if absent."""
    user = _normalize_username(username)
    pid = _normalize_project_id_for_write(project_id)
    ensure_project_memberships_schema()
    row = fetchone(
        """
        SELECT username, project_id, membership_role, granted_by, created_at, updated_at
        FROM project_memberships
        WHERE username = ? AND project_id = ?
        """,
        (user, pid),
    )
    return _format_membership_row(row) if row else None


def list_memberships_for_user(username: str) -> List[Dict[str, Any]]:
    """Return all explicit ``project_memberships`` rows assigned to ``username``."""
    user = _normalize_username(username)
    ensure_project_memberships_schema()
    rows = fetchall(
        """
        SELECT username, project_id, membership_role, granted_by, created_at, updated_at
        FROM project_memberships
        WHERE username = ?
        ORDER BY project_id ASC
        """,
        (user,),
    )
    return [_format_membership_row(row) for row in rows]


def _load_user_explicit_map(username: str) -> Dict[str, str]:
    rows = fetchall(
        """
        SELECT project_id, membership_role
        FROM project_memberships
        WHERE username = ?
        """,
        (username,),
    )
    result: Dict[str, str] = {}
    for row in rows:
        pid = str(row.get("project_id") or "").strip()
        role = str(row.get("membership_role") or "").strip().lower()
        if pid and role in VALID_MEMBERSHIP_ROLES:
            result[pid] = role
    return result


def get_user_project_memberships(username: str) -> Dict[str, str]:
    """Return ``{project_id: membership_role}`` merging explicit rows and legacy grants.

    Legacy ``mcp_accounts.allowed_projects`` entries lacking an explicit row in
    ``project_memberships`` default to ``'member'`` (INV-MEM-04). Explicit rows
    always take precedence.
    """
    user = _normalize_username(username)
    ensure_project_memberships_schema()

    memberships: Dict[str, str] = {}
    acct = fetchone(
        "SELECT allowed_projects FROM mcp_accounts WHERE username = ?",
        (user,),
    )
    if acct:
        is_wildcard, is_none, explicit_allowed = _parse_allowed_projects(
            acct.get("allowed_projects")
        )
        if not is_wildcard and not is_none:
            for pid in explicit_allowed:
                memberships[pid] = "member"

    memberships.update(_load_user_explicit_map(user))
    return memberships


def build_effective_memberships_map(account: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Build scoped ``{project_id: membership_role}`` for an active account dict.

    Respects PAT/session-narrowed ``account['allowed_projects']`` so a token
    scoped to a subset of projects never exposes or grants unpermitted projects.
    """
    if not isinstance(account, dict):
        return {}
    username = str(account.get("username") or "").strip()
    is_wildcard, is_none, allowed_items = _parse_allowed_projects(
        account.get("allowed_projects")
    )
    if is_none:
        return {}

    explicit_map: Dict[str, str] = {}
    if username:
        ensure_project_memberships_schema()
        explicit_map = _load_user_explicit_map(username)

    memberships: Dict[str, str] = {}
    if not is_wildcard:
        for pid in allowed_items:
            memberships[pid] = "member"
        for pid, role in explicit_map.items():
            if _is_project_in_allowed_str(pid, account.get("allowed_projects")):
                memberships[pid] = role
    else:
        memberships.update(explicit_map)

    return memberships


def _lookup_membership_in_map(
    memberships: Dict[str, str], candidates: Tuple[str, ...]
) -> Optional[str]:
    for cand in candidates:
        role = memberships.get(cand)
        if isinstance(role, str):
            norm = role.strip().lower()
            if norm in VALID_MEMBERSHIP_ROLES:
                return norm
    return None


def resolve_membership_role(
    account: Optional[Dict[str, Any]], project_id: Optional[str]
) -> Optional[str]:
    """Resolve effective membership role for ``account`` within ``project_id``.

    Returns:
    - ``'lead'`` for global ``admin`` accounts (subject to explicit PAT scope).
    - One of ``'lead' | 'member' | 'kb_reader' | 'doc_reader'`` when authorized.
    - ``None`` when the account has no access to ``project_id``.
    """
    if not isinstance(account, dict):
        return None
    candidates = _project_lookup_candidates(project_id)
    if not candidates:
        return None

    allowed_projects_raw = account.get("allowed_projects")
    if not _is_project_in_allowed_str(candidates[0], allowed_projects_raw):
        return None

    if _is_admin_account(account):
        return "lead"

    username = str(account.get("username") or "").strip()
    if username:
        ensure_project_memberships_schema()
        explicit_db = _load_user_explicit_map(username)
        found_db = _lookup_membership_in_map(explicit_db, candidates)
        if found_db is not None:
            return found_db

    cached_memberships = account.get("project_memberships")
    if isinstance(cached_memberships, dict):
        found_cached = _lookup_membership_in_map(cached_memberships, candidates)
        if found_cached is not None:
            return found_cached

    return "member"


def resolve_project_auth_context(
    account: Optional[Dict[str, Any]], project_id: Optional[str]
) -> Tuple[str, Set[str], Optional[str]]:
    """Return ``(effective_role, effective_capabilities, membership_role)`` for ``project_id``.

    Enforces INV-MEM-02, INV-MEM-03, INV-MEM-04, and INV-MEM-05:
    - ``None`` membership denies all capabilities (``('reader', set(), None)``).
    - Global ``admin`` keeps full admin role and capabilities.
    - ``kb_reader`` / ``doc_reader`` clamp role to ``'reader'`` and capabilities
      strictly to the intersection of the account's effective read capabilities
      and ``KB_READER_CAPABILITIES`` / ``DOC_READER_CAPABILITIES``.
    - ``lead`` elevates internal non-restricted accounts to ``'collaborator'``
      unioned with ``LEAD_PROJECT_CAPABILITY_FLOOR`` (never admin/gateway/portal
      caps, and never escalating restricted personas or reader-scoped PATs).
    - ``member`` preserves the account's role and capabilities with baseline
      implied ``doc:read`` / ``doc:read_approved`` expanded for non-restricted
      doc-capable accounts (never escalating restricted personas or narrowed tokens).
    """
    if not isinstance(account, dict):
        return ("reader", set(), None)

    membership_role = resolve_membership_role(account, project_id)
    if membership_role is None:
        return ("reader", set(), None)

    base_role = str(account.get("role") or "reader").strip().lower()
    if base_role not in ("reader", "collaborator", "admin"):
        base_role = "reader"

    raw_caps = {
        str(cap).strip()
        for cap in (account.get("capabilities") or ())
        if isinstance(cap, str) and cap.strip()
    }

    if base_role == "admin":
        admin_caps = {cap for cap in raw_caps if cap != "portal:only"}
        if not admin_caps:
            admin_caps = set(ODC_ROLE_PRESETS["admin"].capabilities)
        return ("admin", admin_caps, membership_role)

    expanded = _expand_effective_read_caps(account, raw_caps)

    if membership_role == "kb_reader":
        return ("reader", expanded & KB_READER_CAPABILITIES, "kb_reader")

    if membership_role == "doc_reader":
        return ("reader", expanded & DOC_READER_CAPABILITIES, "doc_reader")

    if membership_role == "lead":
        if _is_restricted_read_account(account, raw_caps) or (
            base_role == "reader"
            and str(account.get("auth_method") or "").strip().lower() == "api_key"
        ):
            return (base_role, expanded, membership_role)
        combined = expanded | LEAD_PROJECT_CAPABILITY_FLOOR
        capped = {
            cap
            for cap in combined
            if cap not in COLLABORATOR_FORBIDDEN_CAPABILITIES
            and not cap.startswith(_FORBIDDEN_LEAD_PREFIXES)
        }
        return ("collaborator", capped, "lead")

    return (base_role, expanded, "member")


def resolve_effective_capabilities_for_project(
    account: Optional[Dict[str, Any]], project_id: Optional[str]
) -> Tuple[str, ...]:
    """Return sorted effective capability tuple for ``account`` within ``project_id``."""
    _eff_role, eff_caps, _membership_role = resolve_project_auth_context(
        account, project_id
    )
    return tuple(sorted(eff_caps))


def resolve_effective_mcp_tools_for_project(
    account: Optional[Dict[str, Any]], project_id: Optional[str]
) -> Optional[Set[str]]:
    """Return effective MCP tool allowlist for ``account`` within ``project_id``.

    Returns ``None`` when unrestricted (``*``), an empty ``set()`` when denied,
    or a concrete ``Set[str]`` allowlist. For ``kb_reader`` and ``doc_reader``,
    the role's read-only allowlist is strictly intersected with the account's own
    ``allowed_tools`` so ``ba``/``qc``/restricted tokens never escalate (INV-MEM-05).
    """
    if not isinstance(account, dict):
        return set()

    membership_role = resolve_membership_role(account, project_id)
    base_tools = _parse_allowed_tools(account.get("allowed_tools"))

    if membership_role is None:
        return set()

    if _is_admin_account(account):
        return set(base_tools) if base_tools is not None else None

    if membership_role == "kb_reader":
        role_tools = set(KB_READER_MCP_TOOLS)
        if base_tools is None:
            primary_persona, role_preset = _account_personas(account)
            raw_caps = {
                str(cap).strip()
                for cap in (account.get("capabilities") or ())
                if isinstance(cap, str) and cap.strip()
            }
            if (
                role_preset in _NON_CODE_PRESETS
                or primary_persona in _NON_CODE_PRESETS
                or _is_restricted_read_account(account, raw_caps)
            ):
                return set(DOC_READER_ALLOWED_MCP_TOOLS)
            return role_tools
        return base_tools & role_tools

    if membership_role == "doc_reader":
        role_tools = set(DOC_READER_MCP_TOOLS)
        return role_tools if base_tools is None else (base_tools & role_tools)

    return set(base_tools) if base_tools is not None else None


def _sync_account_allowed_projects_in_txn(
    username: str,
    *,
    added_project_id: Optional[str] = None,
    removed_project_id: Optional[str] = None,
) -> Tuple[Optional[str], bool]:
    """Keep ``mcp_accounts.allowed_projects`` synchronized inside an active ``atomic_txn()``.

    Returns ``(new_allowed_projects_or_none, removed_from_allowed)``.
    Global ``admin`` and wildcard ``'*'`` accounts keep ``'*'`` to prevent
    unintended lockout from unrelated projects. When the last explicit project
    is removed from a non-admin account, writes ``'__none__'`` (never ``''``,
    because ``auth.py`` treats ``''`` as wildcard ``'*'``).
    """
    acct = fetchone(
        "SELECT role, allowed_projects FROM mcp_accounts WHERE username = ?",
        (username,),
    )
    if not acct:
        return (None, False)

    acct_role = str(acct.get("role") or "reader").strip().lower()
    raw_allowed = acct.get("allowed_projects")
    is_wildcard, _is_none, current_items = _parse_allowed_projects(raw_allowed)

    if acct_role == "admin" or is_wildcard:
        return ("*", False)

    explicit_rows = _load_user_explicit_map(username)
    merged: List[str] = []
    seen: Set[str] = set()
    removed_base = _base_project_id(removed_project_id) if removed_project_id else ""
    removed_any = False

    for pid in current_items:
        if removed_project_id and (
            pid == removed_project_id or (removed_base and _base_project_id(pid) == removed_base)
        ):
            removed_any = True
            continue
        if pid not in seen:
            seen.add(pid)
            merged.append(pid)

    for pid in sorted(explicit_rows.keys()):
        if removed_project_id and (
            pid == removed_project_id or (removed_base and _base_project_id(pid) == removed_base)
        ):
            continue
        if pid not in seen:
            seen.add(pid)
            merged.append(pid)

    if added_project_id and added_project_id not in seen:
        seen.add(added_project_id)
        merged.append(added_project_id)

    new_allowed = ",".join(merged) if merged else "__none__"
    now = int(time.time())
    execute_rowcount(
        "UPDATE mcp_accounts SET allowed_projects = ?, updated_at = ? WHERE username = ?",
        (new_allowed, now, username),
    )
    return (new_allowed, removed_any)


def sync_account_allowed_projects(username: str) -> Optional[str]:
    """Synchronize ``mcp_accounts.allowed_projects`` with ``project_memberships``."""
    user = _normalize_username(username)
    ensure_project_memberships_schema()
    with atomic_txn():
        new_allowed, _removed = _sync_account_allowed_projects_in_txn(user)
    return new_allowed


def upsert_project_membership(
    username: str,
    project_id: str,
    membership_role: str,
    *,
    granted_by: Optional[str] = None,
    sync_allowed_projects: bool = True,
) -> Dict[str, Any]:
    """Create or update a user's scoped membership for ``project_id``."""
    user = _normalize_username(username)
    pid = _normalize_project_id_for_write(project_id)
    role = _validate_membership_role(membership_role)
    granter = str(granted_by).strip() if granted_by else None
    now = int(time.time())

    ensure_project_memberships_schema()
    with atomic_txn():
        execute_rowcount(
            """
            INSERT INTO project_memberships (
                username, project_id, membership_role, granted_by, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (username, project_id) DO UPDATE SET
                membership_role = excluded.membership_role,
                granted_by = excluded.granted_by,
                updated_at = excluded.updated_at
            """,
            (user, pid, role, granter, now, now),
        )
        if sync_allowed_projects:
            _sync_account_allowed_projects_in_txn(user, added_project_id=pid)
        saved = fetchone(
            """
            SELECT username, project_id, membership_role, granted_by, created_at, updated_at
            FROM project_memberships
            WHERE username = ? AND project_id = ?
            """,
            (user, pid),
        )
    if saved:
        return _format_membership_row(saved)
    return {
        "username": user,
        "project_id": pid,
        "membership_role": role,
        "granted_by": granter,
        "created_at": now,
        "updated_at": now,
    }


def revoke_project_membership(
    username: str,
    project_id: str,
    *,
    revoked_by: Optional[str] = None,
    sync_allowed_projects: bool = True,
) -> bool:
    """Revoke a user's membership on ``project_id`` and sync ``allowed_projects``."""
    _ = revoked_by  # Reserved for caller audit trails.
    user = _normalize_username(username)
    pid = _normalize_project_id_for_write(project_id)

    ensure_project_memberships_schema()
    with atomic_txn():
        deleted = execute_rowcount(
            "DELETE FROM project_memberships WHERE username = ? AND project_id = ?",
            (user, pid),
        )
        removed_from_allowed = False
        if sync_allowed_projects:
            _new_allowed, removed_from_allowed = _sync_account_allowed_projects_in_txn(
                user, removed_project_id=pid
            )
    return bool(deleted > 0 or removed_from_allowed)


def list_project_memberships(project_id: str) -> List[Dict[str, Any]]:
    """List all explicit and legacy members assigned to ``project_id``.

    Includes ``display_name``, ``role_preset``, ``membership_role``,
    ``is_cross_project``, ``granted_by``, and ``created_at`` sorted by role tier
    then ``username``.
    """
    pid = _normalize_project_id_for_write(project_id)
    base_pid = _base_project_id(pid)
    ensure_project_memberships_schema()

    explicit_rows = fetchall(
        """
        SELECT
            m.username,
            m.project_id,
            m.membership_role,
            m.granted_by,
            m.created_at,
            m.updated_at,
            a.display_name,
            a.role_preset,
            a.primary_project_id,
            a.role,
            a.status
        FROM project_memberships m
        LEFT JOIN mcp_accounts a ON a.username = m.username
        WHERE m.project_id = ?
        """,
        (pid,),
    )

    entries: List[Dict[str, Any]] = []
    seen_users: Set[str] = set()
    for row in explicit_rows:
        uname = str(row.get("username") or "").strip()
        if not uname:
            continue
        seen_users.add(uname)
        m_role = str(row.get("membership_role") or "member").strip().lower()
        if m_role not in VALID_MEMBERSHIP_ROLES:
            m_role = "member"
        primary_proj = str(row.get("primary_project_id") or "").strip()
        is_cross = bool(
            (primary_proj and _base_project_id(primary_proj) != base_pid)
            or m_role in ("kb_reader", "doc_reader")
        )
        entries.append(
            {
                "username": uname,
                "project_id": pid,
                "display_name": row.get("display_name") or uname,
                "role_preset": row.get("role_preset"),
                "role": row.get("role"),
                "status": row.get("status"),
                "primary_project_id": primary_proj or None,
                "membership_role": m_role,
                "is_cross_project": is_cross,
                "is_explicit": True,
                "granted_by": row.get("granted_by"),
                "created_at": int(row["created_at"]) if row.get("created_at") is not None else None,
                "updated_at": int(row["updated_at"]) if row.get("updated_at") is not None else None,
            }
        )

    legacy_accounts = fetchall(
        """
        SELECT
            username, display_name, role_preset, primary_project_id,
            role, status, allowed_projects, created_at, updated_at
        FROM mcp_accounts
        WHERE allowed_projects IS NOT NULL
          AND allowed_projects != '*'
          AND allowed_projects != '__none__'
        """
    )
    for acct in legacy_accounts:
        uname = str(acct.get("username") or "").strip()
        if not uname or uname in seen_users:
            continue
        if str(acct.get("role") or "").strip().lower() == "admin":
            continue
        if not _is_project_in_allowed_str(pid, acct.get("allowed_projects")):
            continue
        seen_users.add(uname)
        primary_proj = str(acct.get("primary_project_id") or "").strip()
        is_cross = bool(primary_proj and _base_project_id(primary_proj) != base_pid)
        entries.append(
            {
                "username": uname,
                "project_id": pid,
                "display_name": acct.get("display_name") or uname,
                "role_preset": acct.get("role_preset"),
                "role": acct.get("role"),
                "status": acct.get("status"),
                "primary_project_id": primary_proj or None,
                "membership_role": "member",
                "is_cross_project": is_cross,
                "is_explicit": False,
                "granted_by": None,
                "created_at": int(acct["created_at"]) if acct.get("created_at") is not None else None,
                "updated_at": int(acct["updated_at"]) if acct.get("updated_at") is not None else None,
            }
        )

    entries.sort(
        key=lambda item: (
            _MEMBERSHIP_ROLE_RANK.get(item["membership_role"], 99),
            item["username"],
        )
    )
    return entries


# Plan W-03 function aliases.
upsert_membership = upsert_project_membership
delete_membership = revoke_project_membership
list_memberships_for_project = list_project_memberships


__all__ = [
    "DEFAULT_CROSS_PROJECT_MEMBERSHIP_ROLE",
    "DOC_READER_ALLOWED_CAPABILITIES",
    "DOC_READER_ALLOWED_MCP_TOOLS",
    "DOC_READER_CAPABILITIES",
    "DOC_READER_MCP_TOOLS",
    "KB_READER_ALLOWED_CAPABILITIES",
    "KB_READER_ALLOWED_MCP_TOOLS",
    "KB_READER_CAPABILITIES",
    "KB_READER_MCP_TOOLS",
    "LEAD_PROJECT_CAPABILITY_FLOOR",
    "MEMBERSHIP_ROLE_ORDER",
    "VALID_MEMBERSHIP_ROLES",
    "build_effective_memberships_map",
    "delete_membership",
    "ensure_project_memberships_schema",
    "get_membership",
    "get_user_project_memberships",
    "list_memberships_for_project",
    "list_memberships_for_user",
    "list_project_memberships",
    "resolve_effective_capabilities_for_project",
    "resolve_effective_mcp_tools_for_project",
    "resolve_membership_role",
    "resolve_project_auth_context",
    "revoke_project_membership",
    "sync_account_allowed_projects",
    "upsert_membership",
    "upsert_project_membership",
]
