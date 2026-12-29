# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""M9 Document-Level ACL, Fast Discovery Triage & Scoped Working Sets Engine.

Implements the 3-layer retrieval & access funnel for Project-Brain v3.1.0:
  Layer 1: Project Base Corpus (active non-archived docs across branch + __shared__)
  Layer 2: User-Authorized ACL Scope (`document_access_rules`, deny-overrides,
           `project_governance_policies.enforce_doc_acl`)
  Layer 3: Fast Discovery Triage (Unicode-safe EN/VI/JA TF-IDF scoring strictly
           within authorized docs) & Scoped Working Sets (`document_working_sets`,
           `document_working_set_items`)

Core Security Invariant:
  effective_doc_keys = requested_doc_keys ∩ authorized_doc_keys

Cross-DB Safety:
  `project_governance_policies` lives in Master DB (`_MASTER_ONLY_TABLES`) while
  `document_access_rules`, `document_working_sets`, and `document_working_set_items`
  live in Project Root (`_PROJECT_ROOT_TABLES`). They are ALWAYS queried separately
  and combined in Python — NEVER joined in SQL.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
import unicodedata
import uuid
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple, Union

from fastapi import HTTPException

from ..core.db import db, ensure_doc_versioning_tables
from ..core.tenant_manager import (
    _effective_root_branch,
    parse_tenant_spec,
    tenant_context,
    tenant_manager,
)
from ..server.security_guards import validate_doc_key
from . import doc_fts
from .doc_governance import (
    ConflictError,
    GovernancePermissionError,
    NotFoundError,
    ValidationError,
    get_governance_policy,
)
from .doc_taxonomy import (
    ALL_DOC_GROUP_IDS,
    get_roles_for_group,
    resolve_doc_group,
)
from .doc_versioning import list_documents
from .v31_contracts import get_audit_hook

logger = logging.getLogger(__name__)

VALID_SUBJECT_TYPES: Tuple[str, ...] = ("username", "persona", "role", "all")
VALID_TARGET_TYPES: Tuple[str, ...] = ("doc_key", "folder_prefix", "doc_role", "source_id")
VALID_ACL_EFFECTS: Tuple[str, ...] = ("allow", "deny")
VALID_ACCESS_LEVELS: Tuple[str, ...] = ("read", "comment", "write", "approve")

DEFAULT_MAX_DOCS_LIMIT: int = 50
ABSOLUTE_MAX_DOCS_LIMIT: int = 500
_UNIT_BATCH_SIZE: int = 200
_FTS_ACCELERATION_MIN_DOCS: int = 50
_META_PREFILTER_TOP_K: int = 40

_CJK_RUN_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f]+"
)
_WORD_RUN_RE = re.compile(r"[a-z0-9\u00c0-\u024f\u1e00-\u1eff]+", re.UNICODE)
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")


# =====================================================================
# Internal Helpers & Normalization
# =====================================================================


def _normalize_project_id(project_id: str) -> str:
    raw = str(project_id or "").strip()
    if not raw:
        raise ValidationError("project_id is required")
    proj, _, _ = parse_tenant_spec(raw, default_branch=_effective_root_branch())
    return proj


def _normalize_branch(project_id: str, branch: Optional[str]) -> Tuple[str, str]:
    raw_proj = str(project_id or "").strip()
    if not raw_proj:
        raise ValidationError("project_id is required")
    default_br = str(branch or "").strip() or _effective_root_branch()
    proj, _, parsed_br = parse_tenant_spec(raw_proj, default_branch=default_br)
    eff_br = default_br if (branch is not None and str(branch).strip()) else parsed_br
    return proj, eff_br


def _normalize_folder_path(path: Optional[str], *, strict: bool = False) -> str:
    raw = str(path if path is not None else "/").strip().replace("\\", "/")
    if not raw:
        return "/"
    parts = [p for p in raw.split("/") if p and p != "."]
    if strict and ".." in parts:
        raise ValidationError("Invalid folder_prefix: path traversal '..' is not permitted")
    parts = [p for p in parts if p != ".."]
    if not parts:
        return "/"
    return "/" + "/".join(parts)


def _folder_matches_prefix(doc_folder: Optional[str], prefix: str) -> bool:
    norm_doc = _normalize_folder_path(doc_folder)
    norm_prefix = _normalize_folder_path(prefix)
    if norm_prefix == "/":
        return True
    return norm_doc == norm_prefix or norm_doc.startswith(norm_prefix + "/")


def _normalize_str_sequence(
    single: Optional[str],
    many: Optional[Sequence[str]] = None,
) -> List[str]:
    values: List[str] = []
    if single is not None and str(single).strip():
        for part in str(single).split(","):
            cleaned = part.strip()
            if cleaned:
                values.append(cleaned)
    if many is not None:
        for item in many:
            cleaned = str(item or "").strip()
            if cleaned:
                values.append(cleaned)
    return list(dict.fromkeys(values))


def filter_docs_by_scope_criteria(
    docs: Sequence[Dict[str, Any]],
    *,
    doc_role: Optional[str] = None,
    doc_roles: Optional[Sequence[str]] = None,
    doc_group: Optional[str] = None,
    doc_groups: Optional[Sequence[str]] = None,
    folder_prefix: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Filter authorized document rows by ``doc_group(s)``, ``doc_role(s)``, and/or subtree ``folder_prefix``.

    Translates ``doc_group`` / ``doc_groups`` via ``doc_taxonomy.get_roles_for_group(...)``
    so callers (Copilot / RAG / ``POST /dms/discover``) can scope retrieval to any combination
    of the 11 SDLC/ODC groups (e.g. ``["05-testing-qa", "10-client-qa"]``) and/or any of the
    36+1 ``doc_role`` codes (incl. legacy ``spec`` inside ``03-architecture``).
    """
    filtered = list(docs)

    group_filters = _normalize_str_sequence(doc_group, doc_groups)
    if group_filters:
        valid_groups = {g for g in group_filters if g in ALL_DOC_GROUP_IDS}
        allowed_group_roles: Set[str] = set()
        for g in valid_groups:
            allowed_group_roles.update(get_roles_for_group(g))
        filtered = [
            d
            for d in filtered
            if (
                str(d.get("doc_role") or "general").strip().lower() in allowed_group_roles
                or resolve_doc_group(d.get("doc_role")) in valid_groups
            )
        ]

    role_filters = [r.lower() for r in _normalize_str_sequence(doc_role, doc_roles)]
    if role_filters:
        role_set = set(role_filters)
        filtered = [
            d
            for d in filtered
            if str(d.get("doc_role") or "general").strip().lower() in role_set
        ]

    if folder_prefix is not None and str(folder_prefix).strip():
        norm_prefix = _normalize_folder_path(folder_prefix, strict=False)
        filtered = [
            d
            for d in filtered
            if _folder_matches_prefix(d.get("folder_path"), norm_prefix)
        ]

    return filtered


def _safe_validate_doc_key(doc_key: str) -> str:
    raw = str(doc_key or "").strip()
    try:
        return validate_doc_key(raw)
    except HTTPException as exc:
        raise ValidationError(str(exc.detail)) from exc


def _safe_json_list(raw: Any) -> List[str]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except Exception:
        pass
    return []


def _format_rule_row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": str(row.get("id") or ""),
        "project_id": str(row.get("project_id") or ""),
        "subject_type": str(row.get("subject_type") or ""),
        "subject_value": str(row.get("subject_value") or ""),
        "target_type": str(row.get("target_type") or ""),
        "target_value": str(row.get("target_value") or ""),
        "effect": str(row.get("effect") or "allow"),
        "access_level": str(row.get("access_level") or "read"),
        "granted_by_username": str(row.get("granted_by_username") or "system"),
        "notes": str(row.get("notes") or ""),
        "expires_at": int(row["expires_at"]) if row.get("expires_at") is not None else None,
        "created_at": int(row.get("created_at") or 0),
        "updated_at": int(row.get("updated_at") or 0),
    }


def _emit_audit(
    *,
    project_id: str,
    entity_type: str,
    entity_key: str,
    action: str,
    actor_username: str = "system",
    actor_role: str = "system",
    actor_persona: str = "developer",
    source_id: str = "__default__",
    branch: str = "main",
    status: str = "success",
    summary: str = "",
    before_state: Optional[Dict[str, Any]] = None,
    after_state: Optional[Dict[str, Any]] = None,
) -> str:
    return get_audit_hook().record_audit(
        project_id=project_id,
        entity_type=entity_type,
        entity_key=entity_key,
        action=action,
        actor_username=actor_username,
        actor_role=actor_role,
        actor_persona=actor_persona,
        source_id=source_id,
        branch=branch,
        status=status,
        summary=summary,
        before_state=before_state,
        after_state=after_state,
    )


def _fold_diacritics(token: str) -> str:
    """Fold Latin/Vietnamese diacritics for accent-tolerant matching."""
    mapped = token.replace("đ", "d").replace("Đ", "d")
    decomposed = unicodedata.normalize("NFD", mapped)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _tokenize_multilingual(text: str) -> List[str]:
    """Unicode-safe EN/VI/JA tokenizer producing word tokens, folded VI tokens, and CJK bigrams."""
    if not text:
        return []
    # Split camelCase before lowercasing so e.g. RefundWebhook -> refund webhook
    pre = _CAMEL_BOUNDARY_RE.sub(r"\1 \2", str(text))
    is_ascii = pre.isascii()
    norm = pre.lower() if is_ascii else unicodedata.normalize("NFKC", pre).lower()
    tokens: List[str] = []

    if is_ascii:
        for match in _WORD_RUN_RE.finditer(norm):
            tok = match.group(0)
            if len(tok) >= 2 or tok.isdigit():
                tokens.append(tok)
        return tokens

    for match in _WORD_RUN_RE.finditer(norm):
        tok = match.group(0)
        if len(tok) >= 2:
            tokens.append(tok)
            if not tok.isascii():
                folded = _fold_diacritics(tok)
                if folded != tok and len(folded) >= 2:
                    tokens.append(folded)
        elif tok.isdigit():
            tokens.append(tok)

    for match in _CJK_RUN_RE.finditer(norm):
        run = match.group(0)
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.append(run)
            for idx in range(len(run) - 1):
                tokens.append(run[idx : idx + 2])

    return tokens


def _extract_snippet(text: str, query_lower: str, q_tokens: Sequence[str], max_len: int = 240) -> str:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return ""
    if len(clean) <= max_len:
        return clean

    lower = unicodedata.normalize("NFKC", clean).lower()
    pos = lower.find(query_lower) if query_lower else -1
    if pos < 0:
        for tok in q_tokens:
            if not tok:
                continue
            idx = lower.find(tok)
            if idx >= 0:
                pos = idx
                break
    if pos < 0:
        return clean[: max_len - 3].rstrip() + "..."

    half = max_len // 2
    start = max(0, pos - half // 2)
    end = min(len(clean), start + max_len)
    if end - start < max_len:
        start = max(0, end - max_len)
    snippet = clean[start:end].strip()
    if start > 0:
        snippet = "..." + snippet
    if end < len(clean):
        snippet = snippet.rstrip() + "..."
    return snippet


# =====================================================================
# Candidate Document Loading (Multi-DB & Branch Safe)
# =====================================================================


def _load_candidate_documents(
    project_id: str,
    *,
    branch: str = "main",
    source_id: Optional[str] = None,
    approved_only: bool = False,
) -> List[Dict[str, Any]]:
    """Load active non-archived candidate docs for `(project_id, branch)` plus `__shared__`."""
    ensure_doc_versioning_tables()
    proj, eff_branch = _normalize_branch(project_id, branch)
    eff_source = str(source_id).strip() or None if source_id is not None else None

    rows: List[Dict[str, Any]] = []
    if eff_source is not None:
        rows.extend(
            list_documents(
                proj,
                branch=eff_branch,
                status="active",
                source_id=eff_source,
                include_shared=True,
                approved_only=approved_only,
            )
        )
    else:
        rows.extend(
            list_documents(
                proj,
                branch=eff_branch,
                status="active",
                source_id=None,
                include_shared=True,
                approved_only=approved_only,
            )
        )
        # Also include any registered or provisioned child sub-sources for this project
        discovered_sources: Set[str] = set()
        try:
            for src_meta in tenant_manager.list_project_sources(proj):
                s_id = str(src_meta.get("source_id") or "").strip()
                if s_id and s_id not in ("__default__", "__shared__"):
                    discovered_sources.add(s_id)
        except Exception:
            pass
        try:
            db.connect()
            sb_rows = db.fetchall(
                "SELECT DISTINCT source_id FROM master_source_branches WHERE project_id = ?",
                (proj,),
            )
            for sb in sb_rows:
                s_id = str(sb.get("source_id") or "").strip()
                if s_id and s_id not in ("__default__", "__shared__"):
                    discovered_sources.add(s_id)
        except Exception:
            pass
        for s_id in sorted(discovered_sources):
            try:
                if not tenant_manager.has_branch(proj, eff_branch, source_id=s_id):
                    continue
            except Exception:
                continue
            rows.extend(
                list_documents(
                    proj,
                    branch=eff_branch,
                    status="active",
                    source_id=s_id,
                    include_shared=False,
                    approved_only=approved_only,
                )
            )

    # Deduplicate rows deterministically while preserving newest created_at/updated_at
    deduped: List[Dict[str, Any]] = []
    seen_sigs: Set[Tuple[str, str, str, str]] = set()
    for r in rows:
        st = str(r.get("status") or "").strip().lower()
        if st != "active":
            continue
        if approved_only:
            ap = str(r.get("approval_status") or "auto_approved").strip().lower()
            if ap not in ("approved", "auto_approved"):
                continue
        sig = (
            str(r.get("source_id") or "__default__"),
            str(r.get("branch") or eff_branch),
            str(r.get("doc_key") or ""),
            str(r.get("version") or ""),
        )
        if not sig[2] or sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        if not r.get("doc_group"):
            r = dict(r)
            r["doc_group"] = resolve_doc_group(r.get("doc_role"))
        deduped.append(r)

    return deduped


def _rule_matches_doc(rule: Dict[str, Any], doc: Dict[str, Any]) -> bool:
    t_type = str(rule.get("target_type") or "").strip().lower()
    t_val = str(rule.get("target_value") or "").strip()
    if t_type == "doc_key":
        return str(doc.get("doc_key") or "").strip() == t_val
    if t_type == "folder_prefix":
        return _folder_matches_prefix(doc.get("folder_path"), t_val)
    if t_type == "doc_role":
        return str(doc.get("doc_role") or "general").strip().lower() == t_val.lower()
    if t_type == "source_id":
        return str(doc.get("source_id") or "__default__").strip() == t_val
    return False


# =====================================================================
# 1. Document-Level ACL CRUD (`document_access_rules`)
# =====================================================================


def grant_document_access(
    project_id: str,
    *,
    subject_type: str,
    subject_value: str,
    target_type: str,
    target_value: str,
    effect: str = "allow",
    access_level: str = "read",
    granted_by_username: str = "system",
    notes: str = "",
    expires_at: Optional[int] = None,
) -> Dict[str, Any]:
    """Grant or deny document-level access via ANSI `INSERT ... ON CONFLICT DO UPDATE`."""
    proj = _normalize_project_id(project_id)

    s_type = str(subject_type or "").strip().lower()
    if s_type not in VALID_SUBJECT_TYPES:
        raise ValidationError(
            f"Invalid subject_type '{subject_type}'. Must be one of: {', '.join(VALID_SUBJECT_TYPES)}"
        )

    t_type = str(target_type or "").strip().lower()
    if t_type not in VALID_TARGET_TYPES:
        raise ValidationError(
            f"Invalid target_type '{target_type}'. Must be one of: {', '.join(VALID_TARGET_TYPES)}"
        )

    eff = str(effect or "allow").strip().lower()
    if eff not in VALID_ACL_EFFECTS:
        raise ValidationError(
            f"Invalid effect '{effect}'. Must be one of: {', '.join(VALID_ACL_EFFECTS)}"
        )

    level = str(access_level or "read").strip().lower()
    if level not in VALID_ACCESS_LEVELS:
        raise ValidationError(
            f"Invalid access_level '{access_level}'. Must be one of: {', '.join(VALID_ACCESS_LEVELS)}"
        )

    if s_type == "all":
        s_val = str(subject_value if subject_value is not None else "*").strip() or "*"
    elif s_type in ("persona", "role"):
        s_val = str(subject_value or "").strip().lower()
        if not s_val:
            raise ValidationError(f"subject_value is required for subject_type='{s_type}'")
    else:  # username
        s_val = str(subject_value or "").strip()
        if not s_val:
            raise ValidationError("subject_value is required for subject_type='username'")

    if t_type == "doc_key":
        t_val = _safe_validate_doc_key(target_value)
    elif t_type == "folder_prefix":
        if target_value is None or not str(target_value).strip():
            raise ValidationError("target_value is required for target_type='folder_prefix'")
        t_val = _normalize_folder_path(target_value, strict=True)
    elif t_type == "doc_role":
        t_val = str(target_value or "").strip().lower()
        if not t_val:
            raise ValidationError("target_value is required for target_type='doc_role'")
    else:  # source_id
        t_val = str(target_value or "").strip()
        if not t_val:
            raise ValidationError("target_value is required for target_type='source_id'")

    exp_ts: Optional[int] = None
    if expires_at is not None:
        try:
            exp_ts = int(expires_at)
        except (TypeError, ValueError) as exc:
            raise ValidationError("expires_at must be an integer millisecond timestamp") from exc

    actor = str(granted_by_username or "system").strip() or "system"
    clean_notes = str(notes or "")
    now_ms = int(time.time() * 1000)

    db.connect()
    with tenant_context(proj, _effective_root_branch()):
        existing = db.fetchone(
            """
            SELECT * FROM document_access_rules
            WHERE project_id = ? AND subject_type = ? AND subject_value = ?
              AND target_type = ? AND target_value = ? AND effect = ?
            """,
            (proj, s_type, s_val, t_type, t_val, eff),
        )
        before_state = _format_rule_row(existing) if existing else None
        rule_id = (
            str(existing["id"])
            if existing and existing.get("id")
            else f"acl_{uuid.uuid4().hex}"
        )

        db.execute(
            """
            INSERT INTO document_access_rules (
                id, project_id, subject_type, subject_value,
                target_type, target_value, effect, access_level,
                granted_by_username, notes, expires_at, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT (project_id, subject_type, subject_value, target_type, target_value, effect)
            DO UPDATE SET
                access_level = excluded.access_level,
                granted_by_username = excluded.granted_by_username,
                notes = excluded.notes,
                expires_at = excluded.expires_at,
                updated_at = excluded.updated_at
            """,
            (
                rule_id,
                proj,
                s_type,
                s_val,
                t_type,
                t_val,
                eff,
                level,
                actor,
                clean_notes,
                exp_ts,
                now_ms,
                now_ms,
            ),
        )
        db.commit()

        saved = db.fetchone(
            "SELECT * FROM document_access_rules WHERE id = ? AND project_id = ?",
            (rule_id, proj),
        )
        formatted = _format_rule_row(saved) if saved else {
            "id": rule_id,
            "project_id": proj,
            "subject_type": s_type,
            "subject_value": s_val,
            "target_type": t_type,
            "target_value": t_val,
            "effect": eff,
            "access_level": level,
            "granted_by_username": actor,
            "notes": clean_notes,
            "expires_at": exp_ts,
            "created_at": now_ms,
            "updated_at": now_ms,
        }

    _emit_audit(
        project_id=proj,
        entity_type="doc_acl",
        entity_key=rule_id,
        action="grant_doc_access" if eff == "allow" else "deny_doc_access",
        actor_username=actor,
        before_state=before_state,
        after_state=formatted,
        summary=f"ACL {eff} ({level}) on {t_type}={t_val} for {s_type}={s_val}",
    )
    return formatted


def revoke_document_access(
    project_id: str,
    rule_id: str,
    *,
    actor_username: str = "system",
) -> Dict[str, Any]:
    """Revoke a document access rule scoped strictly by `(id, project_id)`."""
    proj = _normalize_project_id(project_id)
    r_id = str(rule_id or "").strip()
    if not r_id:
        raise ValidationError("rule_id is required")
    actor = str(actor_username or "system").strip() or "system"

    db.connect()
    with tenant_context(proj, _effective_root_branch()):
        existing = db.fetchone(
            "SELECT * FROM document_access_rules WHERE id = ? AND project_id = ?",
            (r_id, proj),
        )
        if existing is None:
            raise NotFoundError(f"Document access rule '{r_id}' not found in project '{proj}'")
        before_state = _format_rule_row(existing)
        db.execute(
            "DELETE FROM document_access_rules WHERE id = ? AND project_id = ?",
            (r_id, proj),
        )
        db.commit()

    _emit_audit(
        project_id=proj,
        entity_type="doc_acl",
        entity_key=r_id,
        action="revoke_doc_access",
        actor_username=actor,
        before_state=before_state,
        after_state=None,
        summary=(
            f"Revoked ACL {before_state['effect']} on "
            f"{before_state['target_type']}={before_state['target_value']} "
            f"for {before_state['subject_type']}={before_state['subject_value']}"
        ),
    )
    return {
        "revoked": True,
        "id": r_id,
        "project_id": proj,
        "rule": before_state,
    }


def list_document_access_rules(
    project_id: str,
    *,
    subject_type: Optional[str] = None,
    subject_value: Optional[str] = None,
    target_type: Optional[str] = None,
    target_value: Optional[str] = None,
    include_expired: bool = False,
) -> List[Dict[str, Any]]:
    """List ACL rules in `document_access_rules` for a project with optional filters."""
    proj = _normalize_project_id(project_id)
    clauses: List[str] = ["project_id = ?"]
    params: List[Any] = [proj]

    s_type: Optional[str] = None
    if subject_type is not None and str(subject_type).strip():
        s_type = str(subject_type).strip().lower()
        if s_type not in VALID_SUBJECT_TYPES:
            raise ValidationError(f"Invalid subject_type '{subject_type}'")
        clauses.append("subject_type = ?")
        params.append(s_type)

    if subject_value is not None and str(subject_value).strip():
        s_val = str(subject_value).strip()
        if s_type in ("persona", "role"):
            s_val = s_val.lower()
        clauses.append("subject_value = ?")
        params.append(s_val)

    t_type: Optional[str] = None
    if target_type is not None and str(target_type).strip():
        t_type = str(target_type).strip().lower()
        if t_type not in VALID_TARGET_TYPES:
            raise ValidationError(f"Invalid target_type '{target_type}'")
        clauses.append("target_type = ?")
        params.append(t_type)

    if target_value is not None and str(target_value).strip():
        t_val = str(target_value).strip()
        if t_type == "folder_prefix":
            t_val = _normalize_folder_path(t_val, strict=False)
        elif t_type == "doc_role":
            t_val = t_val.lower()
        clauses.append("target_value = ?")
        params.append(t_val)

    if not include_expired:
        now_ms = int(time.time() * 1000)
        clauses.append("(expires_at IS NULL OR expires_at > ?)")
        params.append(now_ms)

    db.connect()
    with tenant_context(proj, _effective_root_branch()):
        rows = db.fetchall(
            f"SELECT * FROM document_access_rules WHERE {' AND '.join(clauses)} "
            "ORDER BY updated_at DESC, created_at DESC, id DESC",
            tuple(params),
        )
    return [_format_rule_row(r) for r in rows]


# =====================================================================
# 2. Authorization Resolution (`resolve_authorized_doc_keys`)
# =====================================================================


def resolve_authorized_doc_keys(
    project_id: str,
    *,
    username: str = "anonymous",
    role: str = "collaborator",
    persona: str = "developer",
    branch: str = "main",
    source_id: Optional[str] = None,
    approved_only: bool = False,
    preloaded_candidates: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Evaluate Layer 2 document-level ACL for a user over active project documents.

    Rules:
    - Admin bypass (`role == 'admin'` and not `approved_only`): unrestricted.
    - Explicit `deny` ALWAYS wins over any `allow`, creator/owner match, or legacy mode.
    - Allow-list mode activates when Master DB `enforce_doc_acl=1` OR user has >= 1 matching `allow` rule.
    - Never performs cross-DB SQL JOINs: Master DB policy and Root DB rules are queried separately.
    """
    proj, eff_branch = _normalize_branch(project_id, branch)
    clean_user = str(username or "anonymous").strip() or "anonymous"
    norm_role = str(role or "collaborator").strip().lower() or "collaborator"
    norm_persona = str(persona or "developer").strip().lower() or "developer"
    eff_approved_only = bool(approved_only or norm_persona in ("client", "trainee"))

    if preloaded_candidates is not None:
        candidate_docs = list(preloaded_candidates)
    else:
        candidate_docs = _load_candidate_documents(
            proj,
            branch=eff_branch,
            source_id=source_id,
            approved_only=eff_approved_only,
        )
    all_candidate_keys: Set[str] = {
        str(d.get("doc_key") or "").strip()
        for d in candidate_docs
        if str(d.get("doc_key") or "").strip()
    }
    total_project_docs = len(all_candidate_keys)

    if norm_role == "admin" and not eff_approved_only:
        return {
            "project_id": proj,
            "branch": eff_branch,
            "restricted": False,
            "authorized_doc_keys": None,
            "denied_doc_keys": set(),
            "authorized_count": total_project_docs,
            "total_project_docs": total_project_docs,
            "acl_mode": "admin_unrestricted",
            "enforce_doc_acl": False,
            "authorized_docs": candidate_docs,
        }

    # Separate Master DB query (NEVER SQL JOIN with _PROJECT_ROOT_TABLES)
    policy = get_governance_policy(proj)
    enforce_doc_acl = bool(policy.get("enforce_doc_acl"))

    # Load all active non-expired rules matching this principal from Project Root DB
    now_ms = int(time.time() * 1000)
    db.connect()
    with tenant_context(proj, _effective_root_branch()):
        matching_rows = db.fetchall(
            """
            SELECT * FROM document_access_rules
            WHERE project_id = ?
              AND (expires_at IS NULL OR expires_at > ?)
              AND (
                  subject_type = 'all'
                  OR (subject_type = 'username' AND subject_value = ?)
                  OR (subject_type = 'persona' AND subject_value = ?)
                  OR (subject_type = 'role' AND subject_value = ?)
              )
            """,
            (proj, now_ms, clean_user, norm_persona, norm_role),
        )

    matching_rules = [_format_rule_row(r) for r in matching_rows]
    matching_allow_rules = [r for r in matching_rules if r["effect"] == "allow"]
    matching_deny_rules = [r for r in matching_rules if r["effect"] == "deny"]

    # Step A: Explicit DENY ALWAYS wins
    denied_doc_keys: Set[str] = set()
    for rule in matching_deny_rules:
        if rule["target_type"] == "doc_key" and rule["target_value"]:
            denied_doc_keys.add(rule["target_value"])
    for doc in candidate_docs:
        dk = str(doc.get("doc_key") or "").strip()
        if not dk or dk in denied_doc_keys:
            continue
        if any(_rule_matches_doc(rule, doc) for rule in matching_deny_rules):
            denied_doc_keys.add(dk)

    # Step B: Allow-list check
    allow_list_active = enforce_doc_acl or (len(matching_allow_rules) > 0)
    is_named_user = clean_user not in ("", "anonymous")

    if allow_list_active:
        authorized_docs: List[Dict[str, Any]] = []
        authorized_keys: Set[str] = set()
        for doc in candidate_docs:
            dk = str(doc.get("doc_key") or "").strip()
            if not dk or dk in denied_doc_keys:
                continue
            doc_creator = str(doc.get("created_by_username") or "").strip()
            doc_owner = str(doc.get("owner") or doc.get("owner_username") or "").strip()
            owns_doc = is_named_user and (doc_creator == clean_user or doc_owner == clean_user)
            if owns_doc or any(_rule_matches_doc(rule, doc) for rule in matching_allow_rules):
                authorized_docs.append(doc)
                authorized_keys.add(dk)

        return {
            "project_id": proj,
            "branch": eff_branch,
            "restricted": True,
            "authorized_doc_keys": authorized_keys,
            "denied_doc_keys": denied_doc_keys,
            "authorized_count": len(authorized_keys),
            "total_project_docs": total_project_docs,
            "acl_mode": "allow_list_enforced" if enforce_doc_acl else "allow_list_rules",
            "enforce_doc_acl": enforce_doc_acl,
            "authorized_docs": authorized_docs,
        }

    # Step C: Legacy open mode (enforce_doc_acl=0 and 0 matching allow rules)
    authorized_docs = [
        doc
        for doc in candidate_docs
        if str(doc.get("doc_key") or "").strip() not in denied_doc_keys
    ]
    authorized_keys = {
        str(doc.get("doc_key") or "").strip()
        for doc in authorized_docs
        if str(doc.get("doc_key") or "").strip()
    }
    restricted = len(denied_doc_keys) > 0

    return {
        "project_id": proj,
        "branch": eff_branch,
        "restricted": restricted,
        "authorized_doc_keys": authorized_keys if restricted else None,
        "denied_doc_keys": denied_doc_keys,
        "authorized_count": len(authorized_keys),
        "total_project_docs": total_project_docs,
        "acl_mode": "deny_only" if restricted else "legacy_open",
        "enforce_doc_acl": enforce_doc_acl,
        "authorized_docs": authorized_docs,
    }


def is_doc_authorized(
    project_id: str,
    doc_key: str,
    *,
    username: str = "anonymous",
    role: str = "collaborator",
    persona: str = "developer",
    branch: str = "main",
    source_id: Optional[str] = None,
    approved_only: bool = False,
) -> bool:
    """Return True iff `doc_key` is authorized for `(username, role, persona)`."""
    dk = str(doc_key or "").strip()
    if not dk:
        return False
    auth = resolve_authorized_doc_keys(
        project_id,
        username=username,
        role=role,
        persona=persona,
        branch=branch,
        source_id=source_id,
        approved_only=approved_only,
    )
    if dk in auth["denied_doc_keys"]:
        return False
    if auth["restricted"]:
        return dk in (auth["authorized_doc_keys"] or set())
    eff_approved_only = bool(approved_only or str(persona or "").strip().lower() in ("client", "trainee"))
    if eff_approved_only:
        return dk in {str(d.get("doc_key") or "").strip() for d in auth["authorized_docs"]}
    return True


# =====================================================================
# 3. Mandatory Intersection (`resolve_effective_doc_scope`)
# =====================================================================


def _fetch_ws_row(proj: str, ws_id: str) -> Optional[Dict[str, Any]]:
    db.connect()
    with tenant_context(proj, _effective_root_branch()):
        return db.fetchone(
            "SELECT * FROM document_working_sets WHERE id = ? AND project_id = ?",
            (ws_id, proj),
        )


def _fetch_ws_items(proj: str, ws_id: str) -> List[Dict[str, Any]]:
    db.connect()
    with tenant_context(proj, _effective_root_branch()):
        rows = db.fetchall(
            """
            SELECT * FROM document_working_set_items
            WHERE project_id = ? AND working_set_id = ?
            ORDER BY relevance_score DESC, added_at ASC, doc_key ASC
            """,
            (proj, ws_id),
        )
    return [dict(r) for r in rows]


def resolve_effective_doc_scope(
    project_id: str,
    *,
    username: str = "anonymous",
    role: str = "collaborator",
    persona: str = "developer",
    branch: str = "main",
    source_id: Optional[str] = None,
    working_set_id: Optional[str] = None,
    doc_keys: Optional[Sequence[str]] = None,
    use_active_working_set: bool = False,
    approved_only: bool = False,
    doc_group: Optional[str] = None,
    doc_groups: Optional[Sequence[str]] = None,
    doc_role: Optional[str] = None,
    doc_roles: Optional[Sequence[str]] = None,
    folder_prefix: Optional[str] = None,
    preloaded_auth: Optional[Dict[str, Any]] = None,
    preloaded_candidates: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Compute strict server-side `effective_doc_keys = requested ∩ authorized`.

    Precedence for requested subset:
      1. explicit `doc_keys` (when non-empty)
      2. explicit `working_set_id`
      3. user's active working set (`if use_active_working_set=True`)
    """
    proj, eff_branch = _normalize_branch(project_id, branch)
    clean_user = str(username or "anonymous").strip() or "anonymous"
    norm_role = str(role or "collaborator").strip().lower() or "collaborator"

    if preloaded_auth is not None:
        auth = preloaded_auth
    else:
        auth = resolve_authorized_doc_keys(
            proj,
            username=clean_user,
            role=norm_role,
            persona=persona,
            branch=eff_branch,
            source_id=source_id,
            approved_only=approved_only,
            preloaded_candidates=preloaded_candidates,
        )
    authorized_pool: Set[str] = {
        str(d.get("doc_key") or "").strip()
        for d in auth["authorized_docs"]
        if str(d.get("doc_key") or "").strip()
    }

    is_scoped = False
    requested_keys: List[str] = []
    used_ws_id: Optional[str] = None
    used_ws_name: Optional[str] = None

    explicit_keys = (
        [str(k).strip() for k in doc_keys if str(k).strip()]
        if doc_keys is not None
        else []
    )
    if explicit_keys:
        is_scoped = True
        requested_keys = list(dict.fromkeys(explicit_keys))
    elif working_set_id is not None and str(working_set_id).strip():
        ws_id = str(working_set_id).strip()
        ws = _fetch_ws_row(proj, ws_id)
        if ws is None:
            raise NotFoundError(f"Working set '{ws_id}' not found in project '{proj}'")
        can_access = (
            str(ws.get("owner_username") or "") == clean_user
            or bool(int(ws.get("is_shared") or 0))
            or norm_role == "admin"
        )
        if not can_access:
            raise GovernancePermissionError(
                f"Access denied to working set '{ws_id}'"
            )
        items = _fetch_ws_items(proj, ws_id)
        requested_keys = list(
            dict.fromkeys(
                str(it.get("doc_key") or "").strip()
                for it in items
                if str(it.get("doc_key") or "").strip()
            )
        )
        is_scoped = True
        used_ws_id = str(ws["id"])
        used_ws_name = str(ws.get("name") or "")
    elif use_active_working_set:
        db.connect()
        with tenant_context(proj, _effective_root_branch()):
            active_ws = db.fetchone(
                """
                SELECT * FROM document_working_sets
                WHERE project_id = ? AND owner_username = ? AND is_active = 1
                ORDER BY updated_at DESC, created_at DESC LIMIT 1
                """,
                (proj, clean_user),
            )
        if active_ws is not None:
            ws_id = str(active_ws["id"])
            items = _fetch_ws_items(proj, ws_id)
            requested_keys = list(
                dict.fromkeys(
                    str(it.get("doc_key") or "").strip()
                    for it in items
                    if str(it.get("doc_key") or "").strip()
                )
            )
            is_scoped = True
            used_ws_id = ws_id
            used_ws_name = str(active_ws.get("name") or "")

    denied_set: Set[str] = set(auth["denied_doc_keys"])
    restricted_by_acl = bool(auth["restricted"])

    if is_scoped:
        allowed_set: Set[str] = set()
        revoked_set: Set[str] = set()
        auth_keys_set = auth["authorized_doc_keys"]
        for dk in requested_keys:
            is_ok = (
                dk not in denied_set
                and dk in authorized_pool
                and (not restricted_by_acl or (auth_keys_set is not None and dk in auth_keys_set))
            )
            if is_ok:
                allowed_set.add(dk)
            else:
                revoked_set.add(dk)
        effective_allowed: Optional[List[str]] = sorted(allowed_set)
        revoked_list = sorted(revoked_set)
        selected_count = len(requested_keys)
        effective_count = len(effective_allowed)
        revoked_count = len(revoked_list)
    else:
        selected_count = 0
        revoked_list = []
        revoked_count = 0
        if restricted_by_acl:
            effective_allowed = sorted(auth["authorized_doc_keys"] or set())
            effective_count = len(effective_allowed)
        else:
            effective_allowed = None
            effective_count = int(auth["authorized_count"])

    norm_doc_groups = _normalize_str_sequence(doc_group, doc_groups)
    norm_doc_roles = [r.lower() for r in _normalize_str_sequence(doc_role, doc_roles)]
    norm_folder_prefix = (
        _normalize_folder_path(folder_prefix, strict=False)
        if (folder_prefix is not None and str(folder_prefix).strip())
        else None
    )
    has_taxonomy_filter = bool(norm_doc_groups or norm_doc_roles or norm_folder_prefix is not None)

    if has_taxonomy_filter:
        taxonomy_matched_docs = filter_docs_by_scope_criteria(
            auth["authorized_docs"],
            doc_role=doc_role,
            doc_roles=doc_roles,
            doc_group=doc_group,
            doc_groups=doc_groups,
            folder_prefix=folder_prefix,
        )
        taxonomy_matched_keys: Set[str] = {
            str(d.get("doc_key") or "").strip()
            for d in taxonomy_matched_docs
            if str(d.get("doc_key") or "").strip()
        }
        if is_scoped:
            effective_allowed = sorted(
                k for k in (effective_allowed or []) if k in taxonomy_matched_keys
            )
            effective_count = len(effective_allowed)
        else:
            is_scoped = True
            if restricted_by_acl and effective_allowed is not None:
                effective_allowed = sorted(
                    k for k in effective_allowed if k in taxonomy_matched_keys
                )
            else:
                effective_allowed = sorted(taxonomy_matched_keys)
            selected_count = len(effective_allowed)
            effective_count = len(effective_allowed)

    return {
        "is_scoped": is_scoped,
        "restricted_by_acl": restricted_by_acl,
        "allowed_doc_keys": effective_allowed,
        "denied_doc_keys": sorted(denied_set),
        "working_set_id": used_ws_id,
        "working_set_name": used_ws_name,
        "total_project_docs": int(auth["total_project_docs"]),
        "authorized_docs_count": int(auth["authorized_count"]),
        "selected_docs_count": selected_count,
        "effective_docs_count": effective_count,
        "revoked_count": revoked_count,
        "revoked_or_unauthorized_doc_keys": revoked_list,
        "acl_mode": auth["acl_mode"],
        "doc_groups": norm_doc_groups,
        "doc_roles": norm_doc_roles,
        "folder_prefix": norm_folder_prefix,
    }


# =====================================================================
# 4. Fast Discovery Triage (`discover_relevant_documents`)
# =====================================================================


def _fetch_units_for_authorized_docs(
    proj: str,
    docs: Sequence[Dict[str, Any]],
) -> Dict[Tuple[str, str, str, str], List[Dict[str, Any]]]:
    """Batch-fetch `document_units` STRICTLY for the authorized document tuples."""
    units_map: Dict[Tuple[str, str, str, str], List[Dict[str, Any]]] = {}
    if not docs:
        return units_map

    # Group by (ctx_source, branch) to respect multi-DB tenant isolation
    groups: Dict[Tuple[Optional[str], str], Dict[Tuple[str, str, str, str], str]] = {}
    for d in docs:
        src = str(d.get("source_id") or "__default__")
        br = str(d.get("branch") or _effective_root_branch())
        dk = str(d.get("doc_key") or "")
        ver = str(d.get("version") or "")
        if not dk:
            continue
        ctx_src = None if src in ("__default__", "__shared__") else src
        g_key = (ctx_src, br)
        groups.setdefault(g_key, {})[(src, br, dk, ver)] = dk

    db.connect()
    for (ctx_src, br), sig_to_key in groups.items():
        unique_keys = sorted(set(sig_to_key.values()))
        allowed_sigs = set(sig_to_key.keys())
        with tenant_context(proj, br, source_id=ctx_src):
            for idx in range(0, len(unique_keys), _UNIT_BATCH_SIZE):
                batch = unique_keys[idx : idx + _UNIT_BATCH_SIZE]
                placeholders = ",".join("?" for _ in batch)
                rows = db.fetchall(
                    f"""
                    SELECT doc_key, version, source_id, branch,
                           unit_index, unit_title, markdown_text
                    FROM document_units
                    WHERE project_id = ? AND branch = ? AND doc_key IN ({placeholders})
                    ORDER BY unit_index ASC
                    """,
                    (proj, br, *batch),
                )
                for r in rows:
                    r_src = str(r.get("source_id") or "__default__")
                    r_br = str(r.get("branch") or br)
                    r_dk = str(r.get("doc_key") or "")
                    r_ver = str(r.get("version") or "")
                    sig = (r_src, r_br, r_dk, r_ver)
                    if sig in allowed_sigs:
                        units_map.setdefault(sig, []).append(dict(r))

    return units_map


def _score_metadata_prefilter(
    docs: Sequence[Dict[str, Any]],
    query_lower: str,
    query_folded: str,
    unique_q_tokens: Sequence[str],
    top_k: int = _META_PREFILTER_TOP_K,
) -> Set[str]:
    """Fast header-only scoring over doc metadata (no `markdown_text`) for FTS5 candidate seeding."""
    if not docs or not unique_q_tokens:
        return set()
    hits: List[Tuple[float, str]] = []
    q_tok_set = set(unique_q_tokens)
    q_check_list: List[str] = []
    for qt in unique_q_tokens:
        if not qt:
            continue
        q_check_list.append(qt)
        if not qt.isascii():
            qf = _fold_diacritics(qt)
            if qf and qf != qt:
                q_check_list.append(qf)
    q_check = tuple(dict.fromkeys(q_check_list))
    for d in docs:
        dk = str(d.get("doc_key") or "").strip()
        if not dk:
            continue
        title = str(d.get("title") or "")
        filename = str(d.get("filename") or "")
        folder = str(d.get("folder_path") or "/").replace("/", " ")
        parsed_tags = d.get("tags")
        if isinstance(parsed_tags, list):
            tags = " ".join(str(t) for t in parsed_tags)
        else:
            raw_tj = d.get("tags_json")
            tags = " ".join(str(t) for t in _safe_json_list(raw_tj)) if raw_tj and raw_tj != "[]" else ""
        summary = str(d.get("change_summary") or "")

        combined = f"{title} {dk} {filename} {folder} {tags} {summary}"
        combined_l = combined.lower()
        combined_check = (
            combined_l if combined_l.isascii() else _fold_diacritics(unicodedata.normalize("NFKC", combined_l))
        )
        # Ultra-fast rejection when none of the query tokens appear in doc metadata
        if not any(t in combined_check for t in q_check):
            continue

        score = 0.0
        dk_l = dk.lower()
        fn_l = filename.lower()
        title_l = title.lower() if title.isascii() else unicodedata.normalize("NFKC", title).lower()
        if query_lower and (query_lower in fn_l or query_lower in dk_l):
            score += 12.0
        if query_lower and (
            query_lower in title_l
            or (not title_l.isascii() and query_folded and query_folded in _fold_diacritics(title_l))
        ):
            score += 10.0

        key_text = dk.replace("_", " ").replace("-", " ")
        fname_text = filename.replace("_", " ").replace("-", " ").replace(".", " ")
        meta_toks = set(
            _tokenize_multilingual(f"{title} {key_text} {fname_text} {folder} {tags} {summary}")
        )
        overlap = meta_toks & q_tok_set
        if overlap:
            score += len(overlap) * 2.5
            id_toks = set(_tokenize_multilingual(f"{key_text} {fname_text}"))
            id_overlap = id_toks & q_tok_set
            if id_overlap:
                score += len(id_overlap) * 3.0

        if score > 0.0:
            hits.append((score, dk))

    if not hits:
        return set()
    hits.sort(key=lambda x: (-x[0], x[1]))
    return {dk for _, dk in hits[:top_k]}


def discover_relevant_documents(
    project_id: str,
    query: str,
    *,
    username: str = "anonymous",
    role: str = "collaborator",
    persona: str = "developer",
    branch: str = "main",
    source_id: Optional[str] = None,
    doc_role: Optional[str] = None,
    doc_roles: Optional[Sequence[str]] = None,
    doc_group: Optional[str] = None,
    doc_groups: Optional[Sequence[str]] = None,
    folder_prefix: Optional[str] = None,
    approved_only: bool = False,
    top_k: int = 20,
    preloaded_auth: Optional[Dict[str, Any]] = None,
    preloaded_candidates: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Fast metadata + unit triage STRICTLY over ACL-authorized documents."""
    proj, eff_branch = _normalize_branch(project_id, branch)
    safe_top_k = max(1, min(int(top_k or 20), 200))

    if preloaded_auth is not None:
        auth = preloaded_auth
    else:
        auth = resolve_authorized_doc_keys(
            proj,
            username=username,
            role=role,
            persona=persona,
            branch=eff_branch,
            source_id=source_id,
            approved_only=approved_only,
            preloaded_candidates=preloaded_candidates,
        )

    authorized_docs: List[Dict[str, Any]] = list(auth["authorized_docs"])
    total_project_docs = int(auth["total_project_docs"])
    authorized_docs_count = int(auth["authorized_count"])

    # Apply optional triage pre-filters within authorized set
    authorized_docs = filter_docs_by_scope_criteria(
        authorized_docs,
        doc_role=doc_role,
        doc_roles=doc_roles,
        doc_group=doc_group,
        doc_groups=doc_groups,
        folder_prefix=folder_prefix,
    )

    # Deduplicate by doc_key (preferring newest if multiple rows somehow exist)
    dedup_docs: List[Dict[str, Any]] = []
    seen_dk: Set[str] = set()
    for d in authorized_docs:
        dk = str(d.get("doc_key") or "").strip()
        if not dk or dk in seen_dk:
            continue
        seen_dk.add(dk)
        dedup_docs.append(d)

    clean_query = str(query or "").strip()
    if not dedup_docs:
        return {
            "query": clean_query,
            "total_project_docs": total_project_docs,
            "authorized_docs_count": authorized_docs_count,
            "matched_docs_count": 0,
            "candidates": [],
        }

    if not clean_query:
        # No query terms: return newest authorized docs with score 0.0
        candidates_empty_q = [
            {
                "doc_key": str(d.get("doc_key") or ""),
                "version": str(d.get("version") or ""),
                "title": str(d.get("title") or d.get("doc_key") or ""),
                "folder_path": _normalize_folder_path(d.get("folder_path")),
                "doc_role": str(d.get("doc_role") or "general"),
                "doc_group": d.get("doc_group") or resolve_doc_group(d.get("doc_role")),
                "scope": str(d.get("scope") or "source"),
                "source_id": str(d.get("source_id") or "__default__"),
                "branch": str(d.get("branch") or eff_branch),
                "approval_status": str(d.get("approval_status") or "auto_approved"),
                "relevance_score": 0.0,
                "matched_units_count": 0,
                "matched_unit_titles": [],
                "matched_snippet": _extract_snippet(
                    str(d.get("change_summary") or d.get("title") or ""), "", []
                ),
            }
            for d in dedup_docs[:safe_top_k]
        ]
        return {
            "query": clean_query,
            "total_project_docs": total_project_docs,
            "authorized_docs_count": authorized_docs_count,
            "matched_docs_count": len(dedup_docs),
            "candidates": candidates_empty_q,
        }

    query_lower = unicodedata.normalize("NFKC", clean_query).lower()
    query_folded = _fold_diacritics(query_lower)
    q_tokens_raw = _tokenize_multilingual(clean_query)
    if not q_tokens_raw:
        q_tokens_raw = [query_lower]
    unique_q_tokens = list(dict.fromkeys(q_tokens_raw))
    q_token_set = set(unique_q_tokens)

    # Accelerate large corpora on SQLite via metadata prefilter + FTS5 candidate narrowing
    docs_to_score = dedup_docs
    fts_cap = doc_fts.get_fts_candidate_docs_limit()
    if (len(dedup_docs) > _FTS_ACCELERATION_MIN_DOCS or len(dedup_docs) > fts_cap) and doc_fts.is_fts5_available(db):
        meta_keys = _score_metadata_prefilter(
            dedup_docs, query_lower, query_folded, unique_q_tokens, top_k=_META_PREFILTER_TOP_K
        )
        groups: Dict[Tuple[Optional[str], str], List[str]] = {}
        for d in dedup_docs:
            src = str(d.get("source_id") or "__default__")
            br = str(d.get("branch") or eff_branch)
            dk = str(d.get("doc_key") or "").strip()
            if not dk:
                continue
            ctx_src = None if src in ("__default__", "__shared__") else src
            groups.setdefault((ctx_src, br), []).append(dk)

        fts_keys: Set[str] = set()
        fts_ok = True
        for (ctx_src, br), allowed_group_keys in groups.items():
            cand_keys = doc_fts.search_candidate_doc_keys_or_none(
                db,
                proj,
                br,
                clean_query,
                limit=fts_cap,
                allowed_doc_keys=allowed_group_keys,
                source_id=ctx_src,
            )
            if cand_keys is None:
                fts_ok = False
                break
            fts_keys.update(cand_keys)

        if fts_ok:
            candidate_key_set = meta_keys | fts_keys
            if not candidate_key_set:
                return {
                    "query": clean_query,
                    "total_project_docs": total_project_docs,
                    "authorized_docs_count": authorized_docs_count,
                    "matched_docs_count": 0,
                    "candidates": [],
                }
            docs_to_score = [
                d for d in dedup_docs if str(d.get("doc_key") or "").strip() in candidate_key_set
            ]

    # Strictly fetch units ONLY for authorized (and FTS5-narrowed) docs
    units_map = _fetch_units_for_authorized_docs(proj, docs_to_score)

    # Pre-tokenize metadata & units across candidate docs to compute IDF
    doc_payloads: List[Dict[str, Any]] = []
    doc_freq: Counter[str] = Counter()

    for d in docs_to_score:
        src = str(d.get("source_id") or "__default__")
        br = str(d.get("branch") or eff_branch)
        dk = str(d.get("doc_key") or "")
        ver = str(d.get("version") or "")
        sig = (src, br, dk, ver)

        title_text = str(d.get("title") or "")
        key_text = dk.replace("_", " ").replace("-", " ")
        tags_text = " ".join(_safe_json_list(d.get("tags_json")))
        summary_text = str(d.get("change_summary") or "")
        folder_text = _normalize_folder_path(d.get("folder_path")).replace("/", " ")

        title_toks = Counter(_tokenize_multilingual(title_text))
        key_toks = Counter(_tokenize_multilingual(key_text))
        tags_toks = Counter(_tokenize_multilingual(tags_text))
        summary_toks = Counter(_tokenize_multilingual(summary_text))
        folder_toks = Counter(_tokenize_multilingual(folder_text))

        doc_units = units_map.get(sig, [])
        unit_entries: List[Dict[str, Any]] = []
        present_tokens: Set[str] = set()
        for c in (title_toks, key_toks, tags_toks, summary_toks, folder_toks):
            present_tokens.update(c.keys())

        for u in doc_units:
            u_title = str(u.get("unit_title") or "")
            u_body = str(u.get("markdown_text") or "")
            u_title_toks = Counter(_tokenize_multilingual(u_title))
            u_body_toks = Counter(_tokenize_multilingual(u_body))
            present_tokens.update(u_title_toks.keys())
            present_tokens.update(u_body_toks.keys())
            unit_entries.append(
                {
                    "unit_title": u_title,
                    "markdown_text": u_body,
                    "title_toks": u_title_toks,
                    "body_toks": u_body_toks,
                }
            )

        for tok in present_tokens & q_token_set:
            doc_freq[tok] += 1

        doc_payloads.append(
            {
                "doc": d,
                "title_text": title_text,
                "key_text": key_text,
                "tags_text": tags_text,
                "summary_text": summary_text,
                "title_toks": title_toks,
                "key_toks": key_toks,
                "tags_toks": tags_toks,
                "summary_toks": summary_toks,
                "folder_toks": folder_toks,
                "units": unit_entries,
            }
        )

    num_docs = max(1, len(doc_payloads))
    idf: Dict[str, float] = {
        tok: math.log((num_docs + 1.0) / (doc_freq.get(tok, 0) + 1.0)) + 1.0
        for tok in unique_q_tokens
    }

    scored: List[Tuple[float, int, str, Dict[str, Any]]] = []
    for item in doc_payloads:
        d = item["doc"]
        raw_score = 0.0
        matched_q_toks: Set[str] = set()

        for tok in unique_q_tokens:
            w = idf[tok]
            hit = False
            if item["title_toks"].get(tok):
                raw_score += 3.0 * w * (1.0 + math.log(item["title_toks"][tok]))
                hit = True
            if item["key_toks"].get(tok):
                raw_score += 2.5 * w * (1.0 + math.log(item["key_toks"][tok]))
                hit = True
            if item["tags_toks"].get(tok):
                raw_score += 2.0 * w * (1.0 + math.log(item["tags_toks"][tok]))
                hit = True
            if item["summary_toks"].get(tok):
                raw_score += 1.5 * w * (1.0 + math.log(item["summary_toks"][tok]))
                hit = True
            if item["folder_toks"].get(tok):
                raw_score += 1.0 * w
                hit = True
            if hit:
                matched_q_toks.add(tok)

        # Exact phrase bonus across metadata fields
        t_raw = item["title_text"]
        title_lower = t_raw.lower() if t_raw.isascii() else unicodedata.normalize("NFKC", t_raw).lower()
        k_raw = item["key_text"]
        key_lower = k_raw.lower() if k_raw.isascii() else unicodedata.normalize("NFKC", k_raw).lower()
        s_raw = item["summary_text"]
        summary_lower = s_raw.lower() if s_raw.isascii() else unicodedata.normalize("NFKC", s_raw).lower()
        tg_raw = item["tags_text"]
        tags_lower = tg_raw.lower() if tg_raw.isascii() else unicodedata.normalize("NFKC", tg_raw).lower()

        if query_lower in title_lower or (
            not title_lower.isascii() and query_folded and query_folded in _fold_diacritics(title_lower)
        ):
            raw_score += 4.5
        if query_lower in key_lower:
            raw_score += 3.5
        if query_lower in summary_lower or query_lower in tags_lower:
            raw_score += 2.5

        # Score units
        matched_unit_scores: List[Tuple[float, str, str]] = []
        for u in item["units"]:
            u_score = 0.0
            for tok in unique_q_tokens:
                w = idf[tok]
                t_cnt = u["title_toks"].get(tok, 0)
                b_cnt = u["body_toks"].get(tok, 0)
                if t_cnt:
                    u_score += 2.0 * w * (1.0 + math.log(t_cnt))
                    matched_q_toks.add(tok)
                if b_cnt:
                    u_score += 1.0 * w * (1.0 + math.log(b_cnt))
                    matched_q_toks.add(tok)

            ut_raw = u["unit_title"]
            ub_raw = u["markdown_text"]
            u_title_l = ut_raw.lower() if ut_raw.isascii() else unicodedata.normalize("NFKC", ut_raw).lower()
            u_body_l = ub_raw.lower() if ub_raw.isascii() else unicodedata.normalize("NFKC", ub_raw).lower()
            if query_lower in u_title_l or (
                not u_title_l.isascii() and query_folded and query_folded in _fold_diacritics(u_title_l)
            ):
                u_score += 3.0
            if query_lower in u_body_l or (
                not u_body_l.isascii() and query_folded and query_folded in _fold_diacritics(u_body_l)
            ):
                u_score += 2.0

            if u_score > 0.0:
                matched_unit_scores.append((u_score, u["unit_title"], u["markdown_text"]))

        if matched_unit_scores:
            matched_unit_scores.sort(key=lambda x: x[0], reverse=True)
            best_u = matched_unit_scores[0][0]
            other_u = sum(x[0] for x in matched_unit_scores[1:5])
            raw_score += best_u + 0.35 * other_u

        if raw_score <= 0.0:
            continue

        # Multi-term coverage boost so docs matching all query tokens outrank partial hits
        coverage = len(matched_q_toks) / max(1, len(unique_q_tokens))
        adjusted_score = raw_score * (0.55 + 0.45 * coverage)
        # Smooth monotonic normalization into (0.0, 1.0]
        norm_score = min(1.0, round(adjusted_score / (adjusted_score + 4.0), 4))

        matched_unit_titles = [
            title for _, title, _ in matched_unit_scores[:5] if title
        ]
        if matched_unit_scores:
            snippet_source = matched_unit_scores[0][2] or matched_unit_scores[0][1]
        else:
            snippet_source = item["summary_text"] or item["title_text"]

        # Prefer highest-IDF matched tokens for snippet centering
        snippet_tokens = sorted(
            matched_q_toks or unique_q_tokens,
            key=lambda t: idf.get(t, 1.0),
            reverse=True,
        )
        matched_snippet = _extract_snippet(snippet_source, query_lower, snippet_tokens)

        dk = str(d.get("doc_key") or "")
        candidate = {
            "doc_key": dk,
            "version": str(d.get("version") or ""),
            "title": str(d.get("title") or dk),
            "folder_path": _normalize_folder_path(d.get("folder_path")),
            "doc_role": str(d.get("doc_role") or "general"),
            "doc_group": d.get("doc_group") or resolve_doc_group(d.get("doc_role")),
            "scope": str(d.get("scope") or "source"),
            "source_id": str(d.get("source_id") or "__default__"),
            "branch": str(d.get("branch") or eff_branch),
            "approval_status": str(d.get("approval_status") or "auto_approved"),
            "relevance_score": norm_score,
            "matched_units_count": len(matched_unit_scores),
            "matched_unit_titles": matched_unit_titles,
            "matched_snippet": matched_snippet,
        }
        scored.append((norm_score, len(matched_unit_scores), dk, candidate))

    scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
    candidates = [x[3] for x in scored[:safe_top_k]]

    return {
        "query": clean_query,
        "total_project_docs": total_project_docs,
        "authorized_docs_count": authorized_docs_count,
        "matched_docs_count": len(scored),
        "candidates": candidates,
    }


# =====================================================================
# 5. Scoped Working Sets CRUD (`document_working_sets`, `document_working_set_items`)
# =====================================================================


def _normalize_ws_items_input(
    doc_keys: Optional[Sequence[Union[str, Dict[str, Any]]]],
    default_source_id: str,
    default_branch: str,
) -> List[Dict[str, Any]]:
    if not doc_keys:
        return []
    out: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for entry in doc_keys:
        if isinstance(entry, dict):
            dk = _safe_validate_doc_key(str(entry.get("doc_key") or ""))
            item_src = str(entry.get("source_id") or default_source_id or "__default__").strip() or "__default__"
            item_br = str(entry.get("branch") or default_branch or "main").strip() or "main"
            pinned_ver = str(entry["pinned_version"]).strip() if entry.get("pinned_version") else None
            rel_score = float(entry.get("relevance_score") or 0.0)
            reason = str(entry.get("added_reason") or "")
        else:
            dk = _safe_validate_doc_key(str(entry))
            item_src = default_source_id or "__default__"
            item_br = default_branch or "main"
            pinned_ver = None
            rel_score = 0.0
            reason = ""
        if dk in seen:
            continue
        seen.add(dk)
        out.append(
            {
                "doc_key": dk,
                "source_id": item_src,
                "branch": item_br,
                "pinned_version": pinned_ver,
                "relevance_score": rel_score,
                "added_reason": reason,
            }
        )
    return out


def _validate_items_against_acl(
    items: Sequence[Dict[str, Any]],
    auth: Dict[str, Any],
    *,
    require_in_pool_when_approved_only: bool = False,
) -> None:
    """Enforce that EVERY requested doc_key is authorized; raise 403 on any violation."""
    if not items:
        return
    denied: Set[str] = set(auth["denied_doc_keys"])
    restricted = bool(auth["restricted"])
    auth_keys = auth["authorized_doc_keys"]
    authorized_pool = {
        str(d.get("doc_key") or "").strip()
        for d in auth["authorized_docs"]
        if str(d.get("doc_key") or "").strip()
    }

    unauthorized: List[str] = []
    for it in items:
        dk = it["doc_key"]
        if dk in denied:
            unauthorized.append(dk)
        elif restricted and (auth_keys is None or dk not in auth_keys):
            unauthorized.append(dk)
        elif require_in_pool_when_approved_only and dk not in authorized_pool:
            unauthorized.append(dk)

    if unauthorized:
        raise GovernancePermissionError(
            f"Unauthorized document(s) cannot be added to working set: {', '.join(sorted(unauthorized))}"
        )


def _hydrate_working_set(
    ws_row: Dict[str, Any],
    items_rows: Sequence[Dict[str, Any]],
    auth: Dict[str, Any],
) -> Dict[str, Any]:
    authorized_pool = {
        str(d.get("doc_key") or "").strip()
        for d in auth["authorized_docs"]
        if str(d.get("doc_key") or "").strip()
    }
    denied = set(auth["denied_doc_keys"])
    restricted = bool(auth["restricted"])
    auth_keys = auth["authorized_doc_keys"]

    formatted_items: List[Dict[str, Any]] = []
    all_keys: List[str] = []
    effective_keys: List[str] = []
    revoked_keys: List[str] = []

    for it in items_rows:
        dk = str(it.get("doc_key") or "").strip()
        if not dk:
            continue
        is_ok = (
            dk not in denied
            and dk in authorized_pool
            and (not restricted or (auth_keys is not None and dk in auth_keys))
        )
        all_keys.append(dk)
        if is_ok:
            effective_keys.append(dk)
        else:
            revoked_keys.append(dk)
        formatted_items.append(
            {
                "id": str(it.get("id") or ""),
                "doc_key": dk,
                "source_id": str(it.get("source_id") or "__default__"),
                "branch": str(it.get("branch") or ws_row.get("branch") or "main"),
                "pinned_version": it.get("pinned_version"),
                "relevance_score": float(it.get("relevance_score") or 0.0),
                "added_reason": str(it.get("added_reason") or ""),
                "added_at": int(it.get("added_at") or 0),
                "authorized": is_ok,
            }
        )

    return {
        "id": str(ws_row.get("id") or ""),
        "project_id": str(ws_row.get("project_id") or ""),
        "owner_username": str(ws_row.get("owner_username") or ""),
        "name": str(ws_row.get("name") or ""),
        "description": str(ws_row.get("description") or ""),
        "source_id": ws_row.get("source_id"),
        "branch": str(ws_row.get("branch") or "main"),
        "is_active": bool(int(ws_row.get("is_active") or 0)),
        "is_shared": bool(int(ws_row.get("is_shared") or 0)),
        "max_docs_limit": int(ws_row.get("max_docs_limit") or DEFAULT_MAX_DOCS_LIMIT),
        "created_at": int(ws_row.get("created_at") or 0),
        "updated_at": int(ws_row.get("updated_at") or 0),
        "doc_keys": all_keys,
        "effective_doc_keys": sorted(effective_keys),
        "revoked_or_unauthorized_doc_keys": sorted(revoked_keys),
        "selected_docs_count": len(all_keys),
        "effective_docs_count": len(effective_keys),
        "revoked_count": len(revoked_keys),
        "items": formatted_items,
    }


def create_working_set(
    project_id: str,
    name: str,
    *,
    owner_username: str,
    role: str = "collaborator",
    persona: str = "developer",
    description: str = "",
    doc_keys: Optional[Sequence[Union[str, Dict[str, Any]]]] = None,
    source_id: Optional[str] = None,
    branch: str = "main",
    activate: bool = True,
    is_shared: bool = False,
    max_docs_limit: int = DEFAULT_MAX_DOCS_LIMIT,
    approved_only: bool = False,
) -> Dict[str, Any]:
    """Create a scoped working set after strictly validating limits and document ACL."""
    proj, eff_branch = _normalize_branch(project_id, branch)
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValidationError("Working set name is required")
    clean_owner = str(owner_username or "").strip()
    if not clean_owner:
        raise ValidationError("owner_username is required")

    try:
        limit = int(max_docs_limit)
    except (TypeError, ValueError) as exc:
        raise ValidationError("max_docs_limit must be an integer") from exc
    if limit < 1 or limit > ABSOLUTE_MAX_DOCS_LIMIT:
        raise ValidationError(
            f"max_docs_limit must be between 1 and {ABSOLUTE_MAX_DOCS_LIMIT}"
        )

    eff_source_col = str(source_id).strip() or None if source_id is not None else None
    normalized_items = _normalize_ws_items_input(
        doc_keys,
        default_source_id=eff_source_col or "__default__",
        default_branch=eff_branch,
    )
    if len(normalized_items) > limit:
        raise ValidationError(
            f"Working set contains {len(normalized_items)} documents, exceeding max_docs_limit={limit}"
        )

    eff_approved_only = bool(approved_only or str(persona or "").strip().lower() in ("client", "trainee"))
    auth = resolve_authorized_doc_keys(
        proj,
        username=clean_owner,
        role=role,
        persona=persona,
        branch=eff_branch,
        source_id=eff_source_col,
        approved_only=eff_approved_only,
    )
    _validate_items_against_acl(
        normalized_items,
        auth,
        require_in_pool_when_approved_only=eff_approved_only,
    )

    # Enrich item source_id from authorized doc metadata when caller didn't specify one
    doc_source_lookup: Dict[str, str] = {}
    for d in auth["authorized_docs"]:
        dk = str(d.get("doc_key") or "").strip()
        if dk and dk not in doc_source_lookup:
            doc_source_lookup[dk] = str(d.get("source_id") or "__default__")

    now_ms = int(time.time() * 1000)
    ws_id = f"ws_{uuid.uuid4().hex}"

    db.connect()
    with tenant_context(proj, _effective_root_branch()):
        dup = db.fetchone(
            "SELECT id FROM document_working_sets WHERE project_id = ? AND owner_username = ? AND name = ?",
            (proj, clean_owner, clean_name),
        )
        if dup is not None:
            raise ConflictError(
                f"Working set '{clean_name}' already exists for user '{clean_owner}' in project '{proj}'"
            )

        if activate:
            db.execute(
                """
                UPDATE document_working_sets
                SET is_active = 0, updated_at = ?
                WHERE project_id = ? AND owner_username = ? AND is_active = 1
                """,
                (now_ms, proj, clean_owner),
            )

        db.execute(
            """
            INSERT INTO document_working_sets (
                id, project_id, owner_username, name, description,
                source_id, branch, is_active, is_shared, max_docs_limit,
                created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                ws_id,
                proj,
                clean_owner,
                clean_name,
                str(description or ""),
                eff_source_col,
                eff_branch,
                1 if activate else 0,
                1 if is_shared else 0,
                limit,
                now_ms,
                now_ms,
            ),
        )

        for it in normalized_items:
            item_src = (
                it["source_id"]
                if (eff_source_col is not None or it["source_id"] != "__default__")
                else doc_source_lookup.get(it["doc_key"], "__default__")
            )
            db.execute(
                """
                INSERT INTO document_working_set_items (
                    id, project_id, working_set_id, doc_key, source_id,
                    branch, pinned_version, relevance_score, added_reason, added_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    f"wsi_{uuid.uuid4().hex}",
                    proj,
                    ws_id,
                    it["doc_key"],
                    item_src,
                    it["branch"],
                    it["pinned_version"],
                    it["relevance_score"],
                    it["added_reason"],
                    now_ms,
                ),
            )
        db.commit()

        ws_row = db.fetchone(
            "SELECT * FROM document_working_sets WHERE id = ? AND project_id = ?",
            (ws_id, proj),
        )
        item_rows = db.fetchall(
            """
            SELECT * FROM document_working_set_items
            WHERE project_id = ? AND working_set_id = ?
            ORDER BY relevance_score DESC, added_at ASC, doc_key ASC
            """,
            (proj, ws_id),
        )

    hydrated = _hydrate_working_set(dict(ws_row or {}), [dict(r) for r in item_rows], auth)
    _emit_audit(
        project_id=proj,
        entity_type="working_set",
        entity_key=ws_id,
        action="create_working_set",
        actor_username=clean_owner,
        actor_role=role,
        actor_persona=persona,
        branch=eff_branch,
        after_state={
            "id": ws_id,
            "name": clean_name,
            "doc_keys": hydrated["doc_keys"],
            "is_active": hydrated["is_active"],
            "is_shared": hydrated["is_shared"],
        },
        summary=f"Created working set '{clean_name}' ({len(hydrated['doc_keys'])} docs)",
    )
    return hydrated


def list_working_sets(
    project_id: str,
    *,
    username: str,
    role: str = "collaborator",
    persona: str = "developer",
    include_shared: bool = True,
    approved_only: bool = False,
) -> List[Dict[str, Any]]:
    """List accessible working sets with live `effective_docs_count` & `revoked_count`."""
    proj = _normalize_project_id(project_id)
    clean_user = str(username or "anonymous").strip() or "anonymous"
    norm_role = str(role or "collaborator").strip().lower() or "collaborator"

    db.connect()
    with tenant_context(proj, _effective_root_branch()):
        if norm_role == "admin" and include_shared:
            ws_rows = db.fetchall(
                """
                SELECT * FROM document_working_sets
                WHERE project_id = ?
                ORDER BY is_active DESC, updated_at DESC, created_at DESC
                """,
                (proj,),
            )
        elif include_shared:
            ws_rows = db.fetchall(
                """
                SELECT * FROM document_working_sets
                WHERE project_id = ? AND (owner_username = ? OR is_shared = 1)
                ORDER BY is_active DESC, updated_at DESC, created_at DESC
                """,
                (proj, clean_user),
            )
        else:
            ws_rows = db.fetchall(
                """
                SELECT * FROM document_working_sets
                WHERE project_id = ? AND owner_username = ?
                ORDER BY is_active DESC, updated_at DESC, created_at DESC
                """,
                (proj, clean_user),
            )

        items_by_ws: Dict[str, List[Dict[str, Any]]] = {}
        if ws_rows:
            all_item_rows = db.fetchall(
                """
                SELECT * FROM document_working_set_items
                WHERE project_id = ?
                ORDER BY relevance_score DESC, added_at ASC, doc_key ASC
                """,
                (proj,),
            )
            for it in all_item_rows:
                items_by_ws.setdefault(str(it.get("working_set_id") or ""), []).append(dict(it))

    auth_cache: Dict[Tuple[str, Optional[str]], Dict[str, Any]] = {}
    results: List[Dict[str, Any]] = []
    for ws in ws_rows:
        ws_dict = dict(ws)
        ws_br = str(ws_dict.get("branch") or "main")
        ws_src = ws_dict.get("source_id")
        cache_key = (ws_br, ws_src)
        if cache_key not in auth_cache:
            auth_cache[cache_key] = resolve_authorized_doc_keys(
                proj,
                username=clean_user,
                role=norm_role,
                persona=persona,
                branch=ws_br,
                source_id=ws_src,
                approved_only=approved_only,
            )
        results.append(
            _hydrate_working_set(
                ws_dict,
                items_by_ws.get(str(ws_dict.get("id") or ""), []),
                auth_cache[cache_key],
            )
        )
    return results


def get_working_set(
    project_id: str,
    ws_id: str,
    *,
    username: str,
    role: str = "collaborator",
    persona: str = "developer",
    approved_only: bool = False,
) -> Dict[str, Any]:
    """Fetch a single working set, enforcing owner/shared/admin access (403 otherwise)."""
    proj = _normalize_project_id(project_id)
    clean_ws_id = str(ws_id or "").strip()
    if not clean_ws_id:
        raise ValidationError("ws_id is required")
    clean_user = str(username or "anonymous").strip() or "anonymous"
    norm_role = str(role or "collaborator").strip().lower() or "collaborator"

    ws = _fetch_ws_row(proj, clean_ws_id)
    if ws is None:
        raise NotFoundError(f"Working set '{clean_ws_id}' not found in project '{proj}'")

    can_access = (
        str(ws.get("owner_username") or "") == clean_user
        or bool(int(ws.get("is_shared") or 0))
        or norm_role == "admin"
    )
    if not can_access:
        raise GovernancePermissionError(
            f"Access denied to working set '{clean_ws_id}'"
        )

    items = _fetch_ws_items(proj, clean_ws_id)
    auth = resolve_authorized_doc_keys(
        proj,
        username=clean_user,
        role=norm_role,
        persona=persona,
        branch=str(ws.get("branch") or "main"),
        source_id=ws.get("source_id"),
        approved_only=approved_only,
    )
    return _hydrate_working_set(dict(ws), items, auth)


def update_working_set(
    project_id: str,
    ws_id: str,
    *,
    username: str,
    role: str = "collaborator",
    persona: str = "developer",
    name: Optional[str] = None,
    description: Optional[str] = None,
    doc_keys: Optional[Sequence[Union[str, Dict[str, Any]]]] = None,
    is_shared: Optional[bool] = None,
    max_docs_limit: Optional[int] = None,
    approved_only: bool = False,
) -> Dict[str, Any]:
    """Update working set metadata and/or documents (owner or admin only; ACL-validated)."""
    proj = _normalize_project_id(project_id)
    clean_ws_id = str(ws_id or "").strip()
    if not clean_ws_id:
        raise ValidationError("ws_id is required")
    clean_user = str(username or "anonymous").strip() or "anonymous"
    norm_role = str(role or "collaborator").strip().lower() or "collaborator"

    ws = _fetch_ws_row(proj, clean_ws_id)
    if ws is None:
        raise NotFoundError(f"Working set '{clean_ws_id}' not found in project '{proj}'")

    ws_owner = str(ws.get("owner_username") or "")
    if ws_owner != clean_user and norm_role != "admin":
        raise GovernancePermissionError(
            f"Only owner '{ws_owner}' or admin may update working set '{clean_ws_id}'"
        )

    new_name = str(ws.get("name") or "") if name is None else str(name or "").strip()
    if not new_name:
        raise ValidationError("Working set name cannot be empty")
    new_desc = str(ws.get("description") or "") if description is None else str(description or "")
    new_shared = (
        bool(int(ws.get("is_shared") or 0)) if is_shared is None else bool(is_shared)
    )

    if max_docs_limit is None:
        new_limit = int(ws.get("max_docs_limit") or DEFAULT_MAX_DOCS_LIMIT)
    else:
        try:
            new_limit = int(max_docs_limit)
        except (TypeError, ValueError) as exc:
            raise ValidationError("max_docs_limit must be an integer") from exc
        if new_limit < 1 or new_limit > ABSOLUTE_MAX_DOCS_LIMIT:
            raise ValidationError(
                f"max_docs_limit must be between 1 and {ABSOLUTE_MAX_DOCS_LIMIT}"
            )

    ws_branch = str(ws.get("branch") or "main")
    ws_source = ws.get("source_id")
    eff_approved_only = bool(approved_only or str(persona or "").strip().lower() in ("client", "trainee"))

    auth = resolve_authorized_doc_keys(
        proj,
        username=clean_user,
        role=norm_role,
        persona=persona,
        branch=ws_branch,
        source_id=ws_source,
        approved_only=eff_approved_only,
    )

    normalized_items: Optional[List[Dict[str, Any]]] = None
    if doc_keys is not None:
        normalized_items = _normalize_ws_items_input(
            doc_keys,
            default_source_id=ws_source or "__default__",
            default_branch=ws_branch,
        )
        if len(normalized_items) > new_limit:
            raise ValidationError(
                f"Working set contains {len(normalized_items)} documents, exceeding max_docs_limit={new_limit}"
            )
        _validate_items_against_acl(
            normalized_items,
            auth,
            require_in_pool_when_approved_only=eff_approved_only,
        )
    else:
        existing_items = _fetch_ws_items(proj, clean_ws_id)
        if len(existing_items) > new_limit:
            raise ValidationError(
                f"Existing working set has {len(existing_items)} documents, exceeding new max_docs_limit={new_limit}"
            )

    doc_source_lookup: Dict[str, str] = {}
    for d in auth["authorized_docs"]:
        dk = str(d.get("doc_key") or "").strip()
        if dk and dk not in doc_source_lookup:
            doc_source_lookup[dk] = str(d.get("source_id") or "__default__")

    now_ms = int(time.time() * 1000)
    db.connect()
    with tenant_context(proj, _effective_root_branch()):
        if new_name != str(ws.get("name") or ""):
            dup = db.fetchone(
                """
                SELECT id FROM document_working_sets
                WHERE project_id = ? AND owner_username = ? AND name = ? AND id != ?
                """,
                (proj, ws_owner, new_name, clean_ws_id),
            )
            if dup is not None:
                raise ConflictError(
                    f"Working set '{new_name}' already exists for user '{ws_owner}'"
                )

        db.execute(
            """
            UPDATE document_working_sets
            SET name = ?, description = ?, is_shared = ?, max_docs_limit = ?, updated_at = ?
            WHERE id = ? AND project_id = ?
            """,
            (
                new_name,
                new_desc,
                1 if new_shared else 0,
                new_limit,
                now_ms,
                clean_ws_id,
                proj,
            ),
        )

        if normalized_items is not None:
            db.execute(
                "DELETE FROM document_working_set_items WHERE project_id = ? AND working_set_id = ?",
                (proj, clean_ws_id),
            )
            for it in normalized_items:
                item_src = (
                    it["source_id"]
                    if (ws_source is not None or it["source_id"] != "__default__")
                    else doc_source_lookup.get(it["doc_key"], "__default__")
                )
                db.execute(
                    """
                    INSERT INTO document_working_set_items (
                        id, project_id, working_set_id, doc_key, source_id,
                        branch, pinned_version, relevance_score, added_reason, added_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        f"wsi_{uuid.uuid4().hex}",
                        proj,
                        clean_ws_id,
                        it["doc_key"],
                        item_src,
                        it["branch"],
                        it["pinned_version"],
                        it["relevance_score"],
                        it["added_reason"],
                        now_ms,
                    ),
                )
        db.commit()

        updated_ws = db.fetchone(
            "SELECT * FROM document_working_sets WHERE id = ? AND project_id = ?",
            (clean_ws_id, proj),
        )
        updated_items = db.fetchall(
            """
            SELECT * FROM document_working_set_items
            WHERE project_id = ? AND working_set_id = ?
            ORDER BY relevance_score DESC, added_at ASC, doc_key ASC
            """,
            (proj, clean_ws_id),
        )

    hydrated = _hydrate_working_set(
        dict(updated_ws or {}), [dict(r) for r in updated_items], auth
    )
    _emit_audit(
        project_id=proj,
        entity_type="working_set",
        entity_key=clean_ws_id,
        action="update_working_set",
        actor_username=clean_user,
        actor_role=norm_role,
        actor_persona=persona,
        branch=ws_branch,
        after_state={
            "id": clean_ws_id,
            "name": hydrated["name"],
            "doc_keys": hydrated["doc_keys"],
            "is_shared": hydrated["is_shared"],
            "max_docs_limit": hydrated["max_docs_limit"],
        },
        summary=f"Updated working set '{hydrated['name']}'",
    )
    return hydrated


def activate_working_set(
    project_id: str,
    ws_id: str,
    *,
    username: str,
    role: str = "collaborator",
    persona: str = "developer",
) -> Dict[str, Any]:
    """Activate `ws_id` and deactivate any other active working sets for its owner."""
    proj = _normalize_project_id(project_id)
    clean_ws_id = str(ws_id or "").strip()
    if not clean_ws_id:
        raise ValidationError("ws_id is required")
    clean_user = str(username or "anonymous").strip() or "anonymous"
    norm_role = str(role or "collaborator").strip().lower() or "collaborator"

    ws = _fetch_ws_row(proj, clean_ws_id)
    if ws is None:
        raise NotFoundError(f"Working set '{clean_ws_id}' not found in project '{proj}'")

    ws_owner = str(ws.get("owner_username") or "")
    if ws_owner != clean_user and norm_role != "admin":
        raise GovernancePermissionError(
            f"Only owner '{ws_owner}' or admin may activate working set '{clean_ws_id}'"
        )

    now_ms = int(time.time() * 1000)
    db.connect()
    with tenant_context(proj, _effective_root_branch()):
        db.execute(
            """
            UPDATE document_working_sets
            SET is_active = 0, updated_at = ?
            WHERE project_id = ? AND owner_username = ? AND is_active = 1
            """,
            (now_ms, proj, ws_owner),
        )
        db.execute(
            """
            UPDATE document_working_sets
            SET is_active = 1, updated_at = ?
            WHERE id = ? AND project_id = ?
            """,
            (now_ms, clean_ws_id, proj),
        )
        db.commit()

        updated_ws = db.fetchone(
            "SELECT * FROM document_working_sets WHERE id = ? AND project_id = ?",
            (clean_ws_id, proj),
        )
        items = db.fetchall(
            """
            SELECT * FROM document_working_set_items
            WHERE project_id = ? AND working_set_id = ?
            ORDER BY relevance_score DESC, added_at ASC, doc_key ASC
            """,
            (proj, clean_ws_id),
        )

    auth = resolve_authorized_doc_keys(
        proj,
        username=clean_user,
        role=norm_role,
        persona=persona,
        branch=str((updated_ws or ws).get("branch") or "main"),
        source_id=(updated_ws or ws).get("source_id"),
    )
    hydrated = _hydrate_working_set(
        dict(updated_ws or ws), [dict(r) for r in items], auth
    )
    _emit_audit(
        project_id=proj,
        entity_type="working_set",
        entity_key=clean_ws_id,
        action="activate_working_set",
        actor_username=clean_user,
        actor_role=norm_role,
        actor_persona=persona,
        after_state={"id": clean_ws_id, "is_active": True},
        summary=f"Activated working set '{hydrated['name']}'",
    )
    return hydrated


def deactivate_working_set(
    project_id: str,
    *,
    username: str,
) -> Dict[str, Any]:
    """Deactivate all active working sets owned by `username` in `project_id`."""
    proj = _normalize_project_id(project_id)
    clean_user = str(username or "").strip()
    if not clean_user:
        raise ValidationError("username is required")

    now_ms = int(time.time() * 1000)
    db.connect()
    with tenant_context(proj, _effective_root_branch()):
        active_rows = db.fetchall(
            """
            SELECT id FROM document_working_sets
            WHERE project_id = ? AND owner_username = ? AND is_active = 1
            """,
            (proj, clean_user),
        )
        deactivated_ids = [str(r["id"]) for r in active_rows if r.get("id")]
        db.execute(
            """
            UPDATE document_working_sets
            SET is_active = 0, updated_at = ?
            WHERE project_id = ? AND owner_username = ? AND is_active = 1
            """,
            (now_ms, proj, clean_user),
        )
        db.commit()

    _emit_audit(
        project_id=proj,
        entity_type="working_set",
        entity_key=clean_user,
        action="deactivate_working_set",
        actor_username=clean_user,
        after_state={"deactivated_ids": deactivated_ids},
        summary=f"Deactivated {len(deactivated_ids)} working set(s) for '{clean_user}'",
    )
    return {
        "project_id": proj,
        "username": clean_user,
        "deactivated": True,
        "deactivated_count": len(deactivated_ids),
        "deactivated_ids": deactivated_ids,
    }


def delete_working_set(
    project_id: str,
    ws_id: str,
    *,
    username: str,
    role: str = "collaborator",
) -> Dict[str, Any]:
    """Delete a working set and all its items (owner or admin only)."""
    proj = _normalize_project_id(project_id)
    clean_ws_id = str(ws_id or "").strip()
    if not clean_ws_id:
        raise ValidationError("ws_id is required")
    clean_user = str(username or "anonymous").strip() or "anonymous"
    norm_role = str(role or "collaborator").strip().lower() or "collaborator"

    ws = _fetch_ws_row(proj, clean_ws_id)
    if ws is None:
        raise NotFoundError(f"Working set '{clean_ws_id}' not found in project '{proj}'")

    ws_owner = str(ws.get("owner_username") or "")
    if ws_owner != clean_user and norm_role != "admin":
        raise GovernancePermissionError(
            f"Only owner '{ws_owner}' or admin may delete working set '{clean_ws_id}'"
        )

    before_state = {
        "id": clean_ws_id,
        "name": str(ws.get("name") or ""),
        "owner_username": ws_owner,
    }
    db.connect()
    with tenant_context(proj, _effective_root_branch()):
        db.execute(
            "DELETE FROM document_working_set_items WHERE project_id = ? AND working_set_id = ?",
            (proj, clean_ws_id),
        )
        db.execute(
            "DELETE FROM document_working_sets WHERE id = ? AND project_id = ?",
            (clean_ws_id, proj),
        )
        db.commit()

    _emit_audit(
        project_id=proj,
        entity_type="working_set",
        entity_key=clean_ws_id,
        action="delete_working_set",
        actor_username=clean_user,
        actor_role=norm_role,
        before_state=before_state,
        after_state=None,
        summary=f"Deleted working set '{before_state['name']}'",
    )
    return {
        "deleted": True,
        "id": clean_ws_id,
        "project_id": proj,
    }


__all__ = [
    "VALID_SUBJECT_TYPES",
    "VALID_TARGET_TYPES",
    "VALID_ACL_EFFECTS",
    "VALID_ACCESS_LEVELS",
    "grant_document_access",
    "revoke_document_access",
    "list_document_access_rules",
    "resolve_authorized_doc_keys",
    "is_doc_authorized",
    "filter_docs_by_scope_criteria",
    "resolve_effective_doc_scope",
    "discover_relevant_documents",
    "create_working_set",
    "list_working_sets",
    "get_working_set",
    "update_working_set",
    "activate_working_set",
    "deactivate_working_set",
    "delete_working_set",
]
