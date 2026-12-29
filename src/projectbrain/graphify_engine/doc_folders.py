# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Dual virtual + physical Document Hub folder registry and scaffolding engine.

Implements Track A folder management from
``docs/specs/ges-doc-taxonomy-and-iam-consolidation.spec.md`` (§3, §4.1, §5.2):

- Virtual folder CRUD persisted in per-project ``project_doc_folders`` using
  dual-dialect SQL (SQLite & PostgreSQL 16 safe: ``TEXT``/``INTEGER``/``BIGINT``,
  ``?`` placeholders, standard ``INSERT ... ON CONFLICT (...) DO UPDATE``).
- Merging persisted virtual folders with distinct ``folder_path`` values from
  ``document_versions`` (or caller-supplied ACL-filtered docs) so empty
  scaffolded folders appear in ``/app/docs`` with exact subtree counts.
- Optional non-destructive physical directory scaffolding strictly bounded by
  ``workspace_guard.py`` (fail-closed allowlist, segment-by-segment symlink
  checks, sensitive/ignored dotdir blocking, zero raw OS path leakage).
- Virtual-only deletion (never removes physical directories or files on disk).
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from ..core.db import db, ensure_doc_versioning_tables
from ..core.tenant_manager import (
    _effective_root_branch,
    is_multi_db_enabled,
    parse_tenant_spec,
    tenant_context,
    tenant_manager,
)
from .doc_taxonomy import (
    ALL_DOC_GROUP_IDS,
    DOC_GROUPS,
    normalize_virtual_folder_path,
    resolve_doc_group,
)
from .workspace_guard import (
    ALL_IGNORED_DIRS,
    ProjectWorkspaceNotBoundError,
    WorkspacePathError,
    WorkspaceRoot,
    WorkspaceRootUnconfiguredError,
    _is_forbidden_system_path,
    _validate_and_split_rel_segments,
    get_allowed_workspace_roots,
    get_project_workspace_binding,
    is_sensitive_filename,
    resolve_project_safe_dir,
    resolve_safe_dir,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants & Exceptions
# ---------------------------------------------------------------------------

DEFAULT_SOURCE_ID = "__default__"
SHARED_SOURCE_ID = "__shared__"
_SUB_MODULE_SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_WIN_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")

# Explicit sensitive/hidden dotdirs blocked for physical scaffolding (INV-DOC-03),
# combined with workspace_guard.ALL_IGNORED_DIRS and is_sensitive_filename().
_BLOCKED_DOTDIRS: Set[str] = {
    ".git",
    ".env",
    ".ssh",
    ".aws",
    ".kube",
    ".docker",
    ".secrets",
    ".gnupg",
    ".projectbrain",
    ".agents",
    ".gemini",
    ".npm",
    ".pki",
    ".vault",
}
_IGNORED_DIRS_LOWER: Set[str] = {d.lower() for d in ALL_IGNORED_DIRS}

_GROUP_BY_ID: Dict[str, Dict[str, Any]] = {g["id"]: g for g in DOC_GROUPS}
_ORDERED_GROUPS: Tuple[Dict[str, Any], ...] = tuple(
    sorted(DOC_GROUPS, key=lambda g: g["sort_order"])
)


class FolderValidationError(ValueError):
    """Raised on invalid folder paths, doc groups, or sub-module slugs (HTTP 400)."""

    def __init__(self, message: str, code: str = "invalid_folder_path") -> None:
        super().__init__(message)
        self.status_code = 400
        self.code = code


class FolderConflictError(ValueError):
    """Raised when deleting a non-empty virtual folder or subtree (HTTP 409)."""

    def __init__(self, message: str, code: str = "folder_not_empty") -> None:
        super().__init__(message)
        self.status_code = 409
        self.code = code


class FolderNotFoundError(LookupError):
    """Raised when a targeted virtual folder record does not exist (HTTP 404)."""

    def __init__(self, message: str, code: str = "folder_not_found") -> None:
        super().__init__(message)
        self.status_code = 404
        self.code = code


# ---------------------------------------------------------------------------
# Normalization & Security Helpers
# ---------------------------------------------------------------------------


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _normalize_source_id(source_id: Optional[str]) -> str:
    """Map draft/empty aliases onto the canonical DB sentinel ``'__default__'``.

    Spec §3.1/§3.2 and ``document_versions`` use ``'__default__'`` for project
    root docs, ``'__shared__'`` for project-shared docs, or a child source slug.
    ``'__project__'`` is accepted as an alias for ``'__default__'``.
    """
    raw = str(source_id or "").strip()
    if not raw or raw in (DEFAULT_SOURCE_ID, "__project__"):
        return DEFAULT_SOURCE_ID
    return raw


def _ctx_source_arg(eff_source: str) -> Optional[str]:
    return None if eff_source == DEFAULT_SOURCE_ID else eff_source


def _resolve_target_scope(
    project_id: str,
    branch: Optional[str] = "main",
    source_id: Optional[str] = None,
) -> Tuple[str, str, str]:
    """Return ``(project_id, branch, effective_source_id)``."""
    raw_proj = str(project_id or "default").strip() or "default"
    raw_br = str(branch or "").strip()
    default_br = raw_br or _effective_root_branch() or "main"
    arg_src = str(source_id).strip() if source_id is not None else None
    if arg_src == "__project__":
        arg_src = DEFAULT_SOURCE_ID

    proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_proj,
        default_branch=default_br,
        default_source=arg_src or None,
    )
    if arg_src and "@" not in raw_proj:
        parsed_src = arg_src

    eff_branch = raw_br if (":" in raw_proj and raw_br and raw_br != "main") else parsed_br
    eff_branch = eff_branch or "main"
    eff_source = _normalize_source_id(parsed_src)
    return proj, eff_branch, eff_source


def _normalize_folder_strict(folder_path: Optional[str]) -> str:
    if folder_path is None:
        raise FolderValidationError("folder_path is required", code="invalid_folder_path")
    raw = str(folder_path)
    if _has_control_chars(raw):
        raise FolderValidationError(
            "Folder path contains disallowed control or NUL characters",
            code="invalid_folder_path",
        )
    try:
        return normalize_virtual_folder_path(raw, strict=True)
    except ValueError as exc:
        raise FolderValidationError(str(exc), code="invalid_folder_path") from exc


def _infer_doc_group_from_path(folder_path: str) -> Optional[str]:
    if not folder_path or folder_path == "/":
        return None
    first_seg = folder_path.lstrip("/").split("/", 1)[0]
    if first_seg in ALL_DOC_GROUP_IDS:
        return first_seg
    return None


def _validate_doc_group(doc_group: Optional[str]) -> Optional[str]:
    if doc_group is None:
        return None
    cleaned = str(doc_group).strip()
    if not cleaned:
        return None
    if cleaned not in ALL_DOC_GROUP_IDS:
        raise FolderValidationError(
            f"Unknown doc_group: '{cleaned}'",
            code="invalid_doc_group",
        )
    return cleaned


def _clean_label(label: Optional[str], fallback: str) -> str:
    if label is None:
        return fallback[:128]
    raw = str(label)
    if _has_control_chars(raw):
        raise FolderValidationError(
            "Folder label contains disallowed control or NUL characters",
            code="invalid_label",
        )
    cleaned = raw.strip()
    return (cleaned or fallback)[:128]


def _ancestor_chain(folder_path: str) -> List[str]:
    """Return ordered ancestors including ``folder_path`` (excludes ``'/'``)."""
    if not folder_path or folder_path == "/":
        return []
    parts = [p for p in folder_path.strip("/").split("/") if p]
    out: List[str] = []
    acc: List[str] = []
    for part in parts:
        acc.append(part)
        out.append("/" + "/".join(acc))
    return out


def is_folder_in_subtree(folder_path: str, prefix: str) -> bool:
    """Exact POSIX subtree check (``/02-design`` excludes ``/02-design-v2``)."""
    norm_path = normalize_virtual_folder_path(folder_path, strict=False)
    norm_prefix = normalize_virtual_folder_path(prefix, strict=False)
    if norm_prefix == "/":
        return True
    return norm_path == norm_prefix or norm_path.startswith(norm_prefix + "/")


def validate_sub_module_slug(slug: str) -> str:
    """Validate a sub-module folder slug for scaffolding (strict safe subset)."""
    if not isinstance(slug, str):
        raise FolderValidationError("Sub-module slug must be a string", code="invalid_sub_module")
    if _has_control_chars(slug):
        raise FolderValidationError(
            "Sub-module slug contains control or NUL characters",
            code="invalid_sub_module",
        )
    cleaned = slug.strip()
    if (
        not cleaned
        or cleaned.startswith(".")
        or ".." in cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or not _SUB_MODULE_SLUG_RE.fullmatch(cleaned)
    ):
        raise FolderValidationError(
            f"Invalid sub-module slug: '{cleaned}'",
            code="invalid_sub_module",
        )
    lower = cleaned.lower()
    if lower in _BLOCKED_DOTDIRS or lower.startswith(".env") or lower in _IGNORED_DIRS_LOWER:
        raise FolderValidationError(
            f"Sub-module slug '{cleaned}' is reserved or restricted",
            code="invalid_sub_module",
        )
    if is_sensitive_filename(cleaned):
        raise FolderValidationError(
            f"Sub-module slug '{cleaned}' matches a sensitive filename pattern",
            code="invalid_sub_module",
        )
    return cleaned


def _validate_physical_segments(rel_path: str, *, allow_empty: bool = False) -> List[str]:
    """Validate every segment of a relative physical directory path (INV-DOC-02/03)."""
    if _has_control_chars(rel_path):
        raise WorkspacePathError(
            "Physical path contains disallowed control or NUL characters",
            code="invalid_path",
        )
    cleaned = rel_path.strip()
    if not cleaned:
        if allow_empty:
            return []
        raise WorkspacePathError("Physical folder path cannot be empty", code="invalid_path")
    if _WIN_DRIVE_PREFIX_RE.match(cleaned):
        raise WorkspacePathError("Drive-qualified paths are not allowed", code="invalid_path")

    normalized = cleaned.replace("\\", "/")
    segments: List[str] = []
    for seg in normalized.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            raise WorkspacePathError(
                "Parent directory traversal ('..') is not allowed",
                code="invalid_path",
            )
        lower = seg.lower()
        if lower in _BLOCKED_DOTDIRS or lower.startswith(".env"):
            raise WorkspacePathError(
                f"Access to restricted directory '{seg}' is not allowed",
                code="invalid_path",
            )
        if lower in _IGNORED_DIRS_LOWER:
            raise WorkspacePathError(
                f"Scaffolding inside ignored directory '{seg}' is not allowed",
                code="invalid_path",
            )
        if is_sensitive_filename(seg):
            raise WorkspacePathError(
                f"Directory segment '{seg}' matches a sensitive pattern",
                code="invalid_path",
            )
        segments.append(seg)

    if not segments and not allow_empty:
        raise WorkspacePathError("Physical folder path has no valid segments", code="invalid_path")
    return segments


def _validate_workspace_subdir_segments(raw_rel: str) -> List[str]:
    """Validate a root-relative workspace subdir (`workspace_rel_path`, `source_rel_path`, `docs_rel_path`).

    Rejects empty/'.'/'..', leading slashes, UNC/drive prefixes, BiDi/control/NFKC
    lookalikes, blocked dotdirs, ignored dirs, and sensitive filenames.
    """
    segments, _ = _validate_and_split_rel_segments(
        raw_rel,
        allow_empty=False,
        escape_code="path_outside_root",
        allow_leading_slash=False,
    )
    validated: List[str] = []
    for seg in segments:
        seg_nfkc = unicodedata.normalize("NFKC", seg)
        lower = seg.lower()
        lower_nfkc = seg_nfkc.lower()
        if (
            seg.startswith(".")
            or seg_nfkc.startswith(".")
            or lower in _BLOCKED_DOTDIRS
            or lower_nfkc in _BLOCKED_DOTDIRS
            or lower.startswith(".env")
            or lower_nfkc.startswith(".env")
        ):
            raise WorkspacePathError(
                f"Access to restricted directory '{seg}' is not allowed",
                code="invalid_path",
            )
        if lower in _IGNORED_DIRS_LOWER or lower_nfkc in _IGNORED_DIRS_LOWER:
            raise WorkspacePathError(
                f"Scaffolding inside ignored directory '{seg}' is not allowed",
                code="invalid_path",
            )
        if is_sensitive_filename(seg) or is_sensitive_filename(seg_nfkc):
            raise WorkspacePathError(
                f"Directory segment '{seg}' matches a sensitive pattern",
                code="invalid_path",
            )
        validated.append(seg)
    if not validated:
        raise WorkspacePathError("Workspace subdirectory path cannot be empty", code="invalid_path")
    return validated


def _resolve_safe_parent_dir(
    project_id: str,
    root_id: Optional[str],
    rel_path: str,
    *,
    is_admin: bool = False,
    scope_kind: str = "docs",
) -> Tuple[WorkspaceRoot, Path, str]:
    """Fail-closed parent directory check via ``workspace_guard.resolve_project_safe_dir``.

    Enforces ``503 workspace_root_unconfigured`` BEFORE ``403 project_workspace_not_bound``
    (``INV-JAIL-01``, ``INV-JAIL-02``). Non-admin callers are strictly jailed inside their
    bound project docs directory.
    """
    eff_rid = (root_id or "").strip()
    if not is_admin and not eff_rid:
        eff_rid = "project"

    root, parent_dir, canon_root_rel = resolve_project_safe_dir(
        project_id,
        eff_rid,
        rel_path or "",
        is_admin=is_admin,
        scope_kind=scope_kind,
    )
    rel_parent = parent_dir.relative_to(root.path).as_posix()
    if rel_parent and rel_parent != ".":
        # Enforce .env / ignored / sensitive segment checks below root.path.
        _validate_physical_segments(rel_parent, allow_empty=False)
    return root, parent_dir, canon_root_rel


def _redact_folder_entry_for_caller(
    entry: Dict[str, Any],
    project_id: str,
    *,
    is_admin: Optional[bool] = None,
) -> Dict[str, Any]:
    """Strip parent/project workspace prefixes from ``physical_rel_path`` for non-admin reads (`INV-JAIL-05`)."""
    if is_admin is not False or not entry.get("has_physical"):
        return entry
    out = dict(entry)
    out["physical_root_id"] = "project"
    raw_rel = str(out.get("physical_rel_path") or "").strip().replace("\\", "/").strip("/")
    if not raw_rel:
        out["physical_rel_path"] = ""
        return out

    binding = get_project_workspace_binding(project_id)
    prefixes: List[str] = []
    if binding:
        for key in ("docs_rel_path", "workspace_rel_path"):
            val = str(binding.get(key) or "").strip().replace("\\", "/").strip("/")
            if val and val not in prefixes:
                prefixes.append(val)

    for pref in prefixes:
        if raw_rel == pref:
            out["physical_rel_path"] = ""
            return out
        if raw_rel.startswith(pref + "/"):
            out["physical_rel_path"] = raw_rel[len(pref) + 1 :]
            return out

    # If the stored physical path already aligns with the virtual folder path
    # (e.g. `01-requirements` or `01-requirements/sub`), keep it; otherwise fall
    # back to the virtual folder's relative path so parent prefixes never leak.
    virt_rel = str(out.get("folder_path") or "").strip().lstrip("/")
    if raw_rel == virt_rel or (virt_rel and raw_rel.endswith("/" + virt_rel)):
        out["physical_rel_path"] = virt_rel
    elif "/" in raw_rel:
        out["physical_rel_path"] = raw_rel.rsplit("/", 1)[-1]
    else:
        out["physical_rel_path"] = raw_rel
    return out


def _preflight_physical_target(root: WorkspaceRoot, parent_dir: Path, folder_path: str) -> List[str]:
    """Validate segments and existing path components without writing to disk."""
    if folder_path == "/":
        return []
    segments = _validate_physical_segments(folder_path.lstrip("/"), allow_empty=False)
    cur = parent_dir
    for seg in segments:
        cur = cur / seg
        try:
            if cur.is_symlink():
                raise WorkspacePathError(
                    f"Symlink path segment blocked: '{seg}'",
                    code="symlink_escape_blocked",
                )
            exists = cur.exists()
        except WorkspacePathError:
            raise
        except OSError as exc:
            raise WorkspacePathError(
                f"Unable to inspect path segment '{seg}'",
                code="invalid_path",
            ) from exc

        if exists:
            if not cur.is_dir():
                raise WorkspacePathError(
                    f"Target path component is not a directory: '{seg}'",
                    code="not_directory",
                )
            resolved = cur.resolve(strict=True)
            if not resolved.is_relative_to(root.path) or _is_forbidden_system_path(resolved):
                raise WorkspacePathError(
                    "Resolved path escapes configured workspace root",
                    code="path_outside_root",
                )
            cur = resolved
        else:
            unresolved = cur.resolve(strict=False)
            if not unresolved.is_relative_to(root.path) or _is_forbidden_system_path(unresolved):
                raise WorkspacePathError(
                    "Target path escapes configured workspace root",
                    code="path_outside_root",
                )
    return segments


def _ensure_physical_dir_under(
    root: WorkspaceRoot,
    parent_dir: Path,
    folder_path: str,
) -> Tuple[str, bool]:
    """Create ``folder_path`` segment-by-segment under ``parent_dir`` safely.

    Returns ``(physical_rel_path, created_bool)``. Never overwrites or deletes
    existing files, never follows symlinks, and always re-checks containment
    against ``root.path`` before and after each ``mkdir``.
    """
    if folder_path == "/":
        rel = parent_dir.relative_to(root.path).as_posix()
        return ("" if rel == "." else rel), False

    segments = _preflight_physical_target(root, parent_dir, folder_path)
    cur = parent_dir
    created_any = False

    for seg in segments:
        cur = cur / seg
        try:
            if cur.is_symlink():
                raise WorkspacePathError(
                    f"Symlink path segment blocked: '{seg}'",
                    code="symlink_escape_blocked",
                )
        except WorkspacePathError:
            raise
        except OSError as exc:
            raise WorkspacePathError(
                f"Unable to inspect path segment '{seg}'",
                code="invalid_path",
            ) from exc

        parent_resolved = cur.parent.resolve(strict=True)
        if not parent_resolved.is_relative_to(root.path) or _is_forbidden_system_path(parent_resolved):
            raise WorkspacePathError(
                "Parent directory escapes configured workspace root",
                code="path_outside_root",
            )

        candidate_resolved = cur.resolve(strict=False)
        if not candidate_resolved.is_relative_to(root.path) or _is_forbidden_system_path(candidate_resolved):
            raise WorkspacePathError(
                "Target path escapes configured workspace root",
                code="path_outside_root",
            )

        if cur.exists():
            if not cur.is_dir():
                raise WorkspacePathError(
                    f"Target path component is not a directory: '{seg}'",
                    code="not_directory",
                )
            resolved = cur.resolve(strict=True)
            if not resolved.is_relative_to(root.path) or _is_forbidden_system_path(resolved):
                raise WorkspacePathError(
                    "Resolved path escapes configured workspace root",
                    code="path_outside_root",
                )
            cur = resolved
            continue

        created_here = False
        try:
            # parents=False + exist_ok=False prevents silent symlink acceptance
            # and guarantees accurate created vs existing reporting.
            cur.mkdir(parents=False, exist_ok=False)
            created_here = True
        except FileExistsError:
            created_here = False
        except OSError as exc:
            raise WorkspacePathError(
                f"Failed to create directory segment '{seg}'",
                code="invalid_path",
            ) from exc

        if cur.is_symlink():
            raise WorkspacePathError(
                f"Symlink path segment blocked: '{seg}'",
                code="symlink_escape_blocked",
            )
        resolved = cur.resolve(strict=True)
        if not resolved.is_relative_to(root.path) or _is_forbidden_system_path(resolved):
            raise WorkspacePathError(
                "Created path escapes configured workspace root",
                code="path_outside_root",
            )
        if not resolved.is_dir():
            raise WorkspacePathError(
                f"Target path component is not a directory: '{seg}'",
                code="not_directory",
            )
        cur = resolved
        if created_here:
            created_any = True

    rel = cur.relative_to(root.path).as_posix()
    return ("" if rel == "." else rel), created_any


# ---------------------------------------------------------------------------
# Internal Dual-Dialect DB Helpers
# ---------------------------------------------------------------------------


def _discover_child_source_ids(project_id: str) -> List[str]:
    out: List[str] = []
    try:
        rows = tenant_manager.list_project_sources(project_id)
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            sid = str(row.get("source_id") or "").strip()
            if sid and sid not in (DEFAULT_SOURCE_ID, SHARED_SOURCE_ID) and sid not in out:
                out.append(sid)
    except Exception:
        logger.debug("doc_folders: skipped child source discovery for %s", project_id, exc_info=True)
    return out


def _upsert_folder_row(
    project_id: str,
    source_id: str,
    branch: str,
    folder_path: str,
    *,
    label: Optional[str],
    doc_group: Optional[str],
    is_standard: int,
    physical_root_id: Optional[str],
    physical_rel_path: Optional[str],
    created_by: str,
) -> Tuple[Dict[str, Any], bool]:
    """Upsert a single row inside the active ``tenant_context``.

    Returns ``(row_dict, created_virtual_bool)``. Existing metadata (``label``,
    ``doc_group``, ``is_standard=1``, and physical linkage) is preserved when
    the caller omits those fields on an idempotent re-run.
    """
    now_ms = int(time.time() * 1000)
    existing = db.fetchone(
        "SELECT * FROM project_doc_folders "
        "WHERE project_id=? AND source_id=? AND branch=? AND folder_path=?",
        (project_id, source_id, branch, folder_path),
    )

    if existing:
        eff_id = str(existing["id"])
        eff_label = label if label is not None else existing.get("label")
        eff_group = doc_group if doc_group is not None else existing.get("doc_group")
        eff_std = 1 if (int(existing.get("is_standard") or 0) == 1 or is_standard == 1) else 0
        eff_phys_root = (
            physical_root_id
            if physical_root_id is not None
            else existing.get("physical_root_id")
        )
        eff_phys_rel = (
            physical_rel_path
            if physical_rel_path is not None
            else existing.get("physical_rel_path")
        )
        eff_created_by = str(existing.get("created_by") or created_by or "system")
        eff_created_at = int(existing.get("created_at") or now_ms)
        created_virtual = False
    else:
        eff_id = f"fld_{uuid.uuid4().hex}"
        fallback_label = folder_path.rsplit("/", 1)[-1] if folder_path != "/" else "/"
        eff_label = label if label is not None else fallback_label
        eff_group = doc_group
        eff_std = 1 if is_standard else 0
        eff_phys_root = physical_root_id
        eff_phys_rel = physical_rel_path
        eff_created_by = str(created_by or "system")
        eff_created_at = now_ms
        created_virtual = True

    db.execute(
        "INSERT INTO project_doc_folders "
        "(id, project_id, source_id, branch, folder_path, label, doc_group, "
        "is_standard, physical_root_id, physical_rel_path, created_by, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT (project_id, source_id, branch, folder_path) DO UPDATE SET "
        "label=EXCLUDED.label, doc_group=EXCLUDED.doc_group, "
        "is_standard=EXCLUDED.is_standard, physical_root_id=EXCLUDED.physical_root_id, "
        "physical_rel_path=EXCLUDED.physical_rel_path, updated_at=EXCLUDED.updated_at",
        (
            eff_id,
            project_id,
            source_id,
            branch,
            folder_path,
            eff_label,
            eff_group,
            eff_std,
            eff_phys_root,
            eff_phys_rel,
            eff_created_by,
            eff_created_at,
            now_ms,
        ),
    )
    row = db.fetchone(
        "SELECT * FROM project_doc_folders "
        "WHERE project_id=? AND source_id=? AND branch=? AND folder_path=?",
        (project_id, source_id, branch, folder_path),
    ) or {
        "id": eff_id,
        "project_id": project_id,
        "source_id": source_id,
        "branch": branch,
        "folder_path": folder_path,
        "label": eff_label,
        "doc_group": eff_group,
        "is_standard": eff_std,
        "physical_root_id": eff_phys_root,
        "physical_rel_path": eff_phys_rel,
        "created_by": eff_created_by,
        "created_at": eff_created_at,
        "updated_at": now_ms,
    }
    return row, created_virtual


def _format_folder_entry(
    folder_path: str,
    *,
    row: Optional[Dict[str, Any]] = None,
    inferred_group: Optional[str] = None,
    doc_count: int = 0,
    subtree_doc_count: int = 0,
) -> Dict[str, Any]:
    raw_group = (row.get("doc_group") if row else None) or inferred_group or _infer_doc_group_from_path(folder_path)
    group_meta = _GROUP_BY_ID.get(raw_group) if raw_group else None
    is_standard = bool(int(row.get("is_standard") or 0)) if row else False
    phys_root_id = row.get("physical_root_id") if row else None
    phys_rel_path = row.get("physical_rel_path") if row else None
    has_physical = bool(phys_root_id) and phys_rel_path is not None

    default_label = (
        group_meta["label_en"]
        if (group_meta and folder_path == group_meta["folder_path"])
        else (folder_path.rsplit("/", 1)[-1] if folder_path != "/" else "/")
    )
    label = str(row.get("label") or "").strip() if row else ""
    if not label:
        label = default_label

    return {
        "id": row.get("id") if row else None,
        "project_id": row.get("project_id") if row else None,
        "source_id": row.get("source_id") if row else None,
        "branch": row.get("branch") if row else None,
        "folder_path": folder_path,
        "label": label,
        "doc_group": raw_group,
        "group_label_en": group_meta["label_en"] if group_meta else None,
        "group_label_vi": group_meta["label_vi"] if group_meta else None,
        "is_standard": is_standard,
        "has_physical": has_physical,
        "physical_root_id": phys_root_id if has_physical else None,
        "physical_rel_path": phys_rel_path if has_physical else None,
        "doc_count": int(doc_count),
        "subtree_doc_count": int(subtree_doc_count),
        "virtual_only": not has_physical,
        "persisted": row is not None,
        "created_by": row.get("created_by") if row else None,
        "created_at": int(row["created_at"]) if (row and row.get("created_at") is not None) else None,
        "updated_at": int(row["updated_at"]) if (row and row.get("updated_at") is not None) else None,
    }


def _fetch_folder_rows_for_scope(
    project_id: str,
    branch: str,
    raw_source: Optional[str],
    include_shared: bool,
) -> List[Dict[str, Any]]:
    """Fetch persisted ``project_doc_folders`` rows respecting source isolation."""
    src_str = str(raw_source or "").strip()
    all_sources = not src_str or src_str.lower() in ("all", "*")
    eff_source = None if all_sources else _normalize_source_id(src_str)
    rows: List[Dict[str, Any]] = []

    def _query_one_ctx(ctx_src: Optional[str], filter_src: Optional[str]) -> List[Dict[str, Any]]:
        is_child = bool(ctx_src and ctx_src not in (DEFAULT_SOURCE_ID, SHARED_SOURCE_ID))
        if is_child and is_multi_db_enabled() and not tenant_manager.has_branch(
            project_id, branch, source_id=ctx_src
        ):
            return []
        clauses = ["project_id=?", "branch=?"]
        params: List[Any] = [project_id, branch]
        if filter_src:
            clauses.append("source_id=?")
            params.append(filter_src)
        sql = f"SELECT * FROM project_doc_folders WHERE {' AND '.join(clauses)} ORDER BY folder_path ASC"
        with tenant_context(project_id, branch, source_id=ctx_src):
            return db.fetchall(sql, tuple(params))

    if eff_source == SHARED_SOURCE_ID:
        rows.extend(_query_one_ctx(SHARED_SOURCE_ID, SHARED_SOURCE_ID))
    elif eff_source == DEFAULT_SOURCE_ID:
        rows.extend(_query_one_ctx(None, DEFAULT_SOURCE_ID))
        if include_shared:
            rows.extend(_query_one_ctx(SHARED_SOURCE_ID, SHARED_SOURCE_ID))
    elif eff_source is not None:
        rows.extend(_query_one_ctx(eff_source, eff_source))
        if include_shared:
            rows.extend(_query_one_ctx(SHARED_SOURCE_ID, SHARED_SOURCE_ID))
    else:
        if is_multi_db_enabled():
            rows.extend(_query_one_ctx(None, DEFAULT_SOURCE_ID))
            if include_shared:
                rows.extend(_query_one_ctx(SHARED_SOURCE_ID, SHARED_SOURCE_ID))
            for child_sid in _discover_child_source_ids(project_id):
                try:
                    rows.extend(_query_one_ctx(child_sid, child_sid))
                except Exception as exc:
                    logger.debug("doc_folders skipped child source %s@%s: %s", project_id, child_sid, exc)
        else:
            fetched = _query_one_ctx(None, None)
            if not include_shared:
                fetched = [r for r in fetched if r.get("source_id") != SHARED_SOURCE_ID]
            rows.extend(fetched)

    return rows


def _fetch_doc_rows_for_scope(
    project_id: str,
    branch: str,
    raw_source: Optional[str],
    include_shared: bool,
    status_filter: Sequence[str],
) -> List[Dict[str, Any]]:
    """Fetch lightweight ``document_versions`` rows for folder merging & counts."""
    src_str = str(raw_source or "").strip()
    all_sources = not src_str or src_str.lower() in ("all", "*")
    eff_source = None if all_sources else _normalize_source_id(src_str)
    statuses = [str(s).strip() for s in (status_filter or ()) if str(s).strip()]
    rows: List[Dict[str, Any]] = []

    def _query_one_ctx(ctx_src: Optional[str], filter_src: Optional[str]) -> List[Dict[str, Any]]:
        is_child = bool(ctx_src and ctx_src not in (DEFAULT_SOURCE_ID, SHARED_SOURCE_ID))
        if is_child and is_multi_db_enabled() and not tenant_manager.has_branch(
            project_id, branch, source_id=ctx_src
        ):
            return []
        clauses = ["project_id=?", "branch=?"]
        params: List[Any] = [project_id, branch]
        if filter_src:
            clauses.append("COALESCE(source_id, '__default__')=?")
            params.append(filter_src)
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            clauses.append(f"status IN ({placeholders})")
            params.extend(statuses)
        sql = (
            "SELECT doc_key, COALESCE(source_id, '__default__') AS source_id, "
            "branch, folder_path, doc_role, status, approval_status "
            f"FROM document_versions WHERE {' AND '.join(clauses)}"
        )
        with tenant_context(project_id, branch, source_id=ctx_src):
            return db.fetchall(sql, tuple(params))

    if eff_source == SHARED_SOURCE_ID:
        rows.extend(_query_one_ctx(SHARED_SOURCE_ID, SHARED_SOURCE_ID))
    elif eff_source == DEFAULT_SOURCE_ID:
        rows.extend(_query_one_ctx(None, DEFAULT_SOURCE_ID))
        if include_shared:
            rows.extend(_query_one_ctx(SHARED_SOURCE_ID, SHARED_SOURCE_ID))
    elif eff_source is not None:
        rows.extend(_query_one_ctx(eff_source, eff_source))
        if include_shared:
            rows.extend(_query_one_ctx(SHARED_SOURCE_ID, SHARED_SOURCE_ID))
    else:
        if is_multi_db_enabled():
            rows.extend(_query_one_ctx(None, DEFAULT_SOURCE_ID))
            if include_shared:
                rows.extend(_query_one_ctx(SHARED_SOURCE_ID, SHARED_SOURCE_ID))
            for child_sid in _discover_child_source_ids(project_id):
                try:
                    rows.extend(_query_one_ctx(child_sid, child_sid))
                except Exception as exc:
                    logger.debug("doc_folders skipped doc count source %s@%s: %s", project_id, child_sid, exc)
        else:
            fetched = _query_one_ctx(None, None)
            if not include_shared:
                fetched = [r for r in fetched if r.get("source_id") != SHARED_SOURCE_ID]
            rows.extend(fetched)

    return rows


# ---------------------------------------------------------------------------
# Public API — Virtual CRUD & Dual Scaffolding
# ---------------------------------------------------------------------------


def list_project_folders(
    project_id: str,
    source_id: Optional[str] = None,
    branch: str = "main",
    *,
    include_shared: bool = True,
    accessible_docs: Optional[Iterable[Dict[str, Any]]] = None,
    doc_filter: Optional[Callable[[Dict[str, Any]], bool]] = None,
    status_filter: Sequence[str] = ("active", "draft"),
    is_admin: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    """Merge persisted ``project_doc_folders`` with ``document_versions`` folders.

    Empty scaffolded folders always appear with ``doc_count=0`` and
    ``subtree_doc_count=0``. When ``accessible_docs`` is supplied by an
    ACL-aware route, counts reflect only those documents.
    """
    ensure_doc_versioning_tables()
    raw_proj = str(project_id or "default").strip() or "default"
    raw_br = str(branch or "").strip() or _effective_root_branch() or "main"
    arg_src = str(source_id).strip() if source_id is not None else None
    proj, parsed_src, parsed_br = parse_tenant_spec(
        raw_proj,
        default_branch=raw_br,
        default_source=None if (not arg_src or arg_src.lower() in ("all", "*")) else arg_src,
    )
    eff_branch = raw_br if (":" in raw_proj and raw_br and raw_br != "main") else (parsed_br or "main")
    eff_raw_source = arg_src if arg_src is not None else parsed_src

    persisted_rows = _fetch_folder_rows_for_scope(proj, eff_branch, eff_raw_source, include_shared)
    # Deduplicate by normalized folder_path, preferring non-shared/physical/standard rows.
    by_path: Dict[str, Dict[str, Any]] = {}
    for row in persisted_rows:
        norm_fp = normalize_virtual_folder_path(row.get("folder_path"), strict=False)
        prev = by_path.get(norm_fp)
        if prev is None:
            by_path[norm_fp] = row
        else:
            prev_score = (
                int(bool(prev.get("physical_root_id"))),
                int(bool(prev.get("is_standard"))),
                1 if prev.get("source_id") == DEFAULT_SOURCE_ID else 0,
            )
            cur_score = (
                int(bool(row.get("physical_root_id"))),
                int(bool(row.get("is_standard"))),
                1 if row.get("source_id") == DEFAULT_SOURCE_ID else 0,
            )
            if cur_score > prev_score:
                by_path[norm_fp] = row

    if accessible_docs is not None:
        raw_docs = list(accessible_docs)
    else:
        raw_docs = _fetch_doc_rows_for_scope(
            proj, eff_branch, eff_raw_source, include_shared, status_filter
        )

    # Deduplicate docs by (source_id, branch, doc_key) so multiple versions count once.
    seen_docs: Set[Tuple[str, str, str]] = set()
    direct_counts: Dict[str, int] = {}
    inferred_groups: Dict[str, str] = {}
    doc_folders: Set[str] = set()

    for doc in raw_docs:
        if not isinstance(doc, dict):
            continue
        if doc_filter is not None and not doc_filter(doc):
            continue
        doc_key = str(doc.get("doc_key") or "").strip()
        if doc_key:
            sig = (
                _normalize_source_id(doc.get("source_id")),
                str(doc.get("branch") or eff_branch),
                doc_key,
            )
            if sig in seen_docs:
                continue
            seen_docs.add(sig)

        fp = normalize_virtual_folder_path(doc.get("folder_path"), strict=False)
        direct_counts[fp] = direct_counts.get(fp, 0) + 1
        doc_folders.add(fp)
        if fp not in inferred_groups and fp != "/":
            path_grp = _infer_doc_group_from_path(fp)
            inferred_groups[fp] = path_grp or resolve_doc_group(doc.get("doc_role"))

    all_paths: Set[str] = set(by_path.keys()) | doc_folders
    # Include implicit ancestor nodes (excluding '/') so subtree counts remain browsable.
    for fp in list(all_paths):
        for anc in _ancestor_chain(fp):
            all_paths.add(anc)

    subtree_counts: Dict[str, int] = {}
    for fp in all_paths:
        if fp == "/":
            subtree_counts[fp] = sum(direct_counts.values())
        else:
            subtree_counts[fp] = sum(
                cnt for doc_fp, cnt in direct_counts.items() if is_folder_in_subtree(doc_fp, fp)
            )

    entries = [
        _redact_folder_entry_for_caller(
            _format_folder_entry(
                fp,
                row=by_path.get(fp),
                inferred_group=inferred_groups.get(fp),
                doc_count=direct_counts.get(fp, 0),
                subtree_doc_count=subtree_counts.get(fp, 0),
            ),
            proj,
            is_admin=is_admin,
        )
        for fp in sorted(all_paths)
    ]
    return entries


def list_virtual_folders(
    project_id: str,
    source_id: Optional[str] = None,
    branch: str = "main",
    *,
    include_shared: bool = True,
    accessible_docs: Optional[Iterable[Dict[str, Any]]] = None,
    doc_filter: Optional[Callable[[Dict[str, Any]], bool]] = None,
    status_filter: Sequence[str] = ("active", "draft"),
    is_admin: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    """Alias of :func:`list_project_folders` matching plan `D-07` naming."""
    return list_project_folders(
        project_id,
        source_id=source_id,
        branch=branch,
        include_shared=include_shared,
        accessible_docs=accessible_docs,
        doc_filter=doc_filter,
        status_filter=status_filter,
        is_admin=is_admin,
    )


def create_project_folder(
    project_id: str,
    folder_path: str,
    *,
    source_id: Optional[str] = None,
    branch: str = "main",
    doc_group: Optional[str] = None,
    display_name: Optional[str] = None,
    label: Optional[str] = None,
    is_standard: bool = False,
    created_by: Optional[str] = None,
    create_physical: bool = False,
    workspace_root_id: Optional[str] = None,
    root_id: Optional[str] = None,
    workspace_rel_path: str = "",
    rel_path: Optional[str] = None,
    is_admin: bool = False,
) -> Dict[str, Any]:
    """Create (or idempotently update) a virtual folder and optional physical dir."""
    norm_path = _normalize_folder_strict(folder_path)
    if norm_path == "/":
        raise FolderValidationError("Root folder '/' already exists", code="invalid_folder_path")

    eff_group = _validate_doc_group(doc_group) or _infer_doc_group_from_path(norm_path)
    raw_label = display_name if display_name is not None else label
    eff_label = (
        _clean_label(raw_label, norm_path.rsplit("/", 1)[-1])
        if raw_label is not None
        else None
    )
    proj, eff_branch, eff_source = _resolve_target_scope(project_id, branch, source_id)
    ctx_src = _ctx_source_arg(eff_source)
    eff_actor = str(created_by or "system").strip() or "system"

    eff_root_id = workspace_root_id if workspace_root_id is not None else root_id
    eff_rel_path = rel_path if rel_path is not None else (workspace_rel_path or "")

    # Fail-closed physical validation & creation BEFORE touching the DB so a
    # 503/403/400 workspace_guard rejection never leaves orphan virtual rows.
    phys_root: Optional[WorkspaceRoot] = None
    phys_parent: Optional[Path] = None
    phys_links: Dict[str, Tuple[str, str]] = {}
    leaf_phys_created = False

    ancestors = _ancestor_chain(norm_path)
    if create_physical:
        phys_root, phys_parent, _canon_parent_rel = _resolve_safe_parent_dir(
            proj,
            eff_root_id,
            eff_rel_path,
            is_admin=is_admin,
            scope_kind="docs",
        )
        _preflight_physical_target(phys_root, phys_parent, norm_path)
        for anc in ancestors:
            anc_rel, anc_created = _ensure_physical_dir_under(phys_root, phys_parent, anc)
            phys_links[anc] = (phys_root.root_id, anc_rel)
            if anc == norm_path:
                leaf_phys_created = anc_created

    ensure_doc_versioning_tables()
    leaf_row: Optional[Dict[str, Any]] = None
    leaf_virt_created = False

    with tenant_context(proj, eff_branch, source_id=ctx_src):
        for anc in ancestors:
            anc_is_leaf = anc == norm_path
            anc_group = eff_group if anc_is_leaf else _infer_doc_group_from_path(anc)
            std_meta = _GROUP_BY_ID.get(anc_group) if anc_group else None
            anc_is_std = 1 if (
                (anc_is_leaf and is_standard)
                or (std_meta is not None and anc == std_meta["folder_path"])
            ) else 0
            anc_label = (
                eff_label
                if anc_is_leaf
                else (std_meta["label_en"] if (std_meta and anc == std_meta["folder_path"]) else None)
            )
            p_root_id, p_rel_path = phys_links.get(anc, (None, None))
            row, created = _upsert_folder_row(
                proj,
                eff_source,
                eff_branch,
                anc,
                label=anc_label,
                doc_group=anc_group,
                is_standard=anc_is_std,
                physical_root_id=p_root_id,
                physical_rel_path=p_rel_path,
                created_by=eff_actor,
            )
            if anc_is_leaf:
                leaf_row = row
                leaf_virt_created = created
        db.commit()

    entry = _redact_folder_entry_for_caller(
        _format_folder_entry(norm_path, row=leaf_row, inferred_group=eff_group),
        proj,
        is_admin=is_admin,
    )
    entry["virtual_created"] = leaf_virt_created
    entry["physical_created"] = leaf_phys_created
    return entry


def create_virtual_folder(
    project_id: str,
    folder_path: str,
    *,
    source_id: Optional[str] = None,
    branch: str = "main",
    doc_group: Optional[str] = None,
    display_name: Optional[str] = None,
    label: Optional[str] = None,
    is_standard: bool = False,
    created_by: Optional[str] = None,
    create_physical: bool = False,
    workspace_root_id: Optional[str] = None,
    root_id: Optional[str] = None,
    workspace_rel_path: str = "",
    rel_path: Optional[str] = None,
    is_admin: bool = False,
) -> Dict[str, Any]:
    """Alias of :func:`create_project_folder` matching plan `D-07` naming."""
    return create_project_folder(
        project_id,
        folder_path,
        source_id=source_id,
        branch=branch,
        doc_group=doc_group,
        display_name=display_name,
        label=label,
        is_standard=is_standard,
        created_by=created_by,
        create_physical=create_physical,
        workspace_root_id=workspace_root_id,
        root_id=root_id,
        workspace_rel_path=workspace_rel_path,
        rel_path=rel_path,
        is_admin=is_admin,
    )


def ensure_virtual_folder_chain(
    project_id: str,
    folder_path: str,
    *,
    source_id: Optional[str] = None,
    branch: str = "main",
    doc_group: Optional[str] = None,
    created_by: str = "system",
) -> List[str]:
    """Ensure ``folder_path`` and all ancestor rows exist in ``project_doc_folders``.

    Returns the list of newly created virtual folder paths (idempotent).
    """
    norm_path = _normalize_folder_strict(folder_path)
    if norm_path == "/":
        return []

    eff_group = _validate_doc_group(doc_group)
    proj, eff_branch, eff_source = _resolve_target_scope(project_id, branch, source_id)
    ctx_src = _ctx_source_arg(eff_source)
    eff_actor = str(created_by or "system").strip() or "system"
    ancestors = _ancestor_chain(norm_path)

    ensure_doc_versioning_tables()
    created_paths: List[str] = []
    with tenant_context(proj, eff_branch, source_id=ctx_src):
        for anc in ancestors:
            anc_group = _infer_doc_group_from_path(anc) or eff_group
            std_meta = _GROUP_BY_ID.get(anc_group) if anc_group else None
            anc_is_std = 1 if (std_meta is not None and anc == std_meta["folder_path"]) else 0
            anc_label = std_meta["label_en"] if (std_meta and anc == std_meta["folder_path"]) else None
            _, created = _upsert_folder_row(
                proj,
                eff_source,
                eff_branch,
                anc,
                label=anc_label,
                doc_group=anc_group,
                is_standard=anc_is_std,
                physical_root_id=None,
                physical_rel_path=None,
                created_by=eff_actor,
            )
            if created:
                created_paths.append(anc)
        db.commit()
    return created_paths


def scaffold_taxonomy_folders(
    project_id: str,
    *,
    source_id: Optional[str] = None,
    branch: str = "main",
    group_ids: Optional[Sequence[str]] = None,
    groups: Optional[Sequence[str]] = None,
    sub_modules: Optional[Sequence[str]] = None,
    created_by: Optional[str] = None,
    create_physical: bool = False,
    workspace_root_id: Optional[str] = None,
    root_id: Optional[str] = None,
    workspace_rel_path: str = "",
    rel_path: Optional[str] = None,
    is_admin: bool = False,
) -> Dict[str, Any]:
    """Scaffold standard taxonomy virtual folders (and optional physical dirs)."""
    requested_groups = group_ids if group_ids is not None else groups
    selected_groups: List[Dict[str, Any]] = []
    if requested_groups:
        seen_g: Set[str] = set()
        for raw_gid in requested_groups:
            gid = _validate_doc_group(raw_gid)
            if not gid or gid in seen_g:
                continue
            seen_g.add(gid)
            selected_groups.append(_GROUP_BY_ID[gid])
        selected_groups.sort(key=lambda g: g["sort_order"])
    else:
        selected_groups = list(_ORDERED_GROUPS)

    validated_subs: List[str] = []
    if sub_modules:
        seen_s: Set[str] = set()
        for raw_sub in sub_modules:
            if raw_sub is None or not str(raw_sub).strip():
                continue
            slug = validate_sub_module_slug(str(raw_sub))
            if slug not in seen_s:
                seen_s.add(slug)
                validated_subs.append(slug)

    # Plan ordered targets: (folder_path, label, doc_group, is_standard)
    targets: List[Tuple[str, str, str, int]] = []
    for grp in selected_groups:
        base_path = grp["folder_path"]
        targets.append((base_path, grp["label_en"], grp["id"], 1))
        for sub in validated_subs:
            targets.append((f"{base_path}/{sub}", sub, grp["id"], 0))

    proj, eff_branch, eff_source = _resolve_target_scope(project_id, branch, source_id)
    ctx_src = _ctx_source_arg(eff_source)
    eff_actor = str(created_by or "system").strip() or "system"
    eff_root_id = workspace_root_id if workspace_root_id is not None else root_id
    eff_rel_path = rel_path if rel_path is not None else (workspace_rel_path or "")

    created_physical: List[str] = []
    existing_physical: List[str] = []
    phys_links: Dict[str, Tuple[str, str]] = {}

    # Fail-closed physical preflight + creation BEFORE any DB writes.
    if create_physical:
        phys_root, phys_parent, _canon_parent_rel = _resolve_safe_parent_dir(
            proj,
            eff_root_id,
            eff_rel_path,
            is_admin=is_admin,
            scope_kind="docs",
        )
        # Preflight ALL targets so invalid/symlink targets abort with zero partial writes.
        for folder_path, _, _, _ in targets:
            _preflight_physical_target(phys_root, phys_parent, folder_path)
        for folder_path, _, _, _ in targets:
            phys_rel, created = _ensure_physical_dir_under(phys_root, phys_parent, folder_path)
            phys_links[folder_path] = (phys_root.root_id, phys_rel)
            if created:
                created_physical.append(phys_rel)
            else:
                existing_physical.append(phys_rel)

    ensure_doc_versioning_tables()
    created_virtual: List[str] = []
    existing_virtual: List[str] = []
    result_folders: List[Dict[str, Any]] = []

    with tenant_context(proj, eff_branch, source_id=ctx_src):
        for folder_path, lbl, gid, is_std in targets:
            p_root_id, p_rel_path = phys_links.get(folder_path, (None, None))
            row, created = _upsert_folder_row(
                proj,
                eff_source,
                eff_branch,
                folder_path,
                label=lbl,
                doc_group=gid,
                is_standard=is_std,
                physical_root_id=p_root_id,
                physical_rel_path=p_rel_path,
                created_by=eff_actor,
            )
            if created:
                created_virtual.append(folder_path)
            else:
                existing_virtual.append(folder_path)
            result_folders.append(
                _redact_folder_entry_for_caller(
                    _format_folder_entry(folder_path, row=row, inferred_group=gid),
                    proj,
                    is_admin=is_admin,
                )
            )
        db.commit()

    return {
        "status": "ok",
        "project_id": proj,
        "source_id": eff_source,
        "branch": eff_branch,
        "created_virtual": created_virtual,
        "existing_virtual": existing_virtual,
        "created_physical": created_physical,
        "existing_physical": existing_physical,
        "folders": result_folders,
    }


def scaffold_standard_folders(
    project_id: str,
    *,
    source_id: Optional[str] = None,
    branch: str = "main",
    group_ids: Optional[Sequence[str]] = None,
    groups: Optional[Sequence[str]] = None,
    sub_modules: Optional[Sequence[str]] = None,
    created_by: Optional[str] = None,
    create_physical: bool = False,
    workspace_root_id: Optional[str] = None,
    root_id: Optional[str] = None,
    workspace_rel_path: str = "",
    rel_path: Optional[str] = None,
    is_admin: bool = False,
) -> Dict[str, Any]:
    """Alias of :func:`scaffold_taxonomy_folders` matching plan `D-07` naming."""
    return scaffold_taxonomy_folders(
        project_id,
        source_id=source_id,
        branch=branch,
        group_ids=group_ids,
        groups=groups,
        sub_modules=sub_modules,
        created_by=created_by,
        create_physical=create_physical,
        workspace_root_id=workspace_root_id,
        root_id=root_id,
        workspace_rel_path=workspace_rel_path,
        rel_path=rel_path,
        is_admin=is_admin,
    )


def scaffold_project_workspace_structure(
    project_id: str,
    *,
    workspace_root_id: Optional[str] = "primary",
    workspace_rel_path: Optional[str] = None,
    source_rel_path: Optional[str] = None,
    docs_rel_path: Optional[str] = None,
    branch: str = "main",
    source_id: Optional[str] = None,
    group_ids: Optional[Sequence[str]] = None,
    groups: Optional[Sequence[str]] = None,
    sub_modules: Optional[Sequence[str]] = None,
    created_by: str = "admin",
    save_doc_target: bool = True,
    doc_target_display_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Admin 1-click workspace scaffolding: ``<project>/source/`` + ``<project>/document/01..11``.

    Performs fail-closed validation and symlink-safe segment-by-segment creation
    strictly inside ``PB_PROJECT_WORKSPACE_ROOT`` (never follows symlinks, never
    deletes or overwrites files), registers virtual rows in ``project_doc_folders``,
    updates ``master_projects`` binding columns if present, and idempotently saves
    the default Document Hub build target in ``project_doc_build_targets``.
    """
    # Step 1: Enforce 503 workspace_root_unconfigured before any path/binding checks (INV-JAIL-01).
    roots = get_allowed_workspace_roots()
    if not roots:
        raise WorkspaceRootUnconfiguredError("PB_PROJECT_WORKSPACE_ROOT is not configured")

    proj, eff_branch, eff_source = _resolve_target_scope(project_id, branch, source_id)
    ctx_src = _ctx_source_arg(eff_source)
    eff_actor = str(created_by or "admin").strip() or "admin"

    # Fall back to existing project binding when caller omits explicit rel paths.
    existing_binding = get_project_workspace_binding(proj)
    raw_root_id = (
        workspace_root_id
        if (workspace_root_id is not None and str(workspace_root_id).strip())
        else ((existing_binding or {}).get("workspace_root_id") or "primary")
    )
    eff_root_id = str(raw_root_id or "primary").strip() or "primary"

    raw_ws_rel = (
        workspace_rel_path
        if (workspace_rel_path is not None and str(workspace_rel_path).strip())
        else (existing_binding or {}).get("workspace_rel_path")
    )
    if not raw_ws_rel or not str(raw_ws_rel).strip():
        raise WorkspacePathError(
            "workspace_rel_path is required and must point to a non-empty project subdirectory",
            code="invalid_path",
        )

    # Step 2: Validate root & subdirectories strictly inside configured workspace root.
    ws_root, root_dir = resolve_safe_dir(eff_root_id, "")
    ws_segs = _validate_workspace_subdir_segments(str(raw_ws_rel))
    canon_ws_rel = "/".join(ws_segs)

    raw_src_rel = (
        source_rel_path
        if (source_rel_path is not None and str(source_rel_path).strip())
        else (
            (existing_binding or {}).get("source_rel_path")
            if workspace_rel_path is None
            else None
        )
    )
    if raw_src_rel and str(raw_src_rel).strip():
        src_segs = _validate_workspace_subdir_segments(str(raw_src_rel))
        if src_segs[: len(ws_segs)] != ws_segs:
            raise WorkspacePathError(
                "source_rel_path must reside inside workspace_rel_path",
                code="path_outside_root",
            )
    else:
        src_segs = ws_segs + ["source"]
    canon_src_rel = "/".join(src_segs)

    raw_docs_rel = (
        docs_rel_path
        if (docs_rel_path is not None and str(docs_rel_path).strip())
        else (
            (existing_binding or {}).get("docs_rel_path")
            if workspace_rel_path is None
            else None
        )
    )
    if raw_docs_rel and str(raw_docs_rel).strip():
        docs_segs = _validate_workspace_subdir_segments(str(raw_docs_rel))
        if docs_segs[: len(ws_segs)] != ws_segs:
            raise WorkspacePathError(
                "docs_rel_path must reside inside workspace_rel_path",
                code="path_outside_root",
            )
    else:
        docs_segs = ws_segs + ["document"]
    canon_docs_rel = "/".join(docs_segs)

    # Step 3: Validate taxonomy groups & optional sub-module slugs before any mutation.
    requested_groups = group_ids if group_ids is not None else groups
    selected_groups: List[Dict[str, Any]] = []
    if requested_groups:
        seen_g: Set[str] = set()
        for raw_gid in requested_groups:
            gid = _validate_doc_group(raw_gid)
            if not gid or gid in seen_g:
                continue
            seen_g.add(gid)
            selected_groups.append(_GROUP_BY_ID[gid])
        selected_groups.sort(key=lambda g: g["sort_order"])
    else:
        selected_groups = list(_ORDERED_GROUPS)

    validated_subs: List[str] = []
    if sub_modules:
        seen_s: Set[str] = set()
        for raw_sub in sub_modules:
            if raw_sub is None or not str(raw_sub).strip():
                continue
            slug = validate_sub_module_slug(str(raw_sub))
            if slug not in seen_s:
                seen_s.add(slug)
                validated_subs.append(slug)

    targets: List[Tuple[str, str, str, int]] = []
    for grp in selected_groups:
        base_path = grp["folder_path"]
        targets.append((base_path, grp["label_en"], grp["id"], 1))
        for sub in validated_subs:
            targets.append((f"{base_path}/{sub}", sub, grp["id"], 0))

    # Step 4: Preflight ALL physical targets before creating any dir or DB row.
    _preflight_physical_target(ws_root, root_dir, "/" + canon_ws_rel)
    _preflight_physical_target(ws_root, root_dir, "/" + canon_src_rel)
    _preflight_physical_target(ws_root, root_dir, "/" + canon_docs_rel)
    for folder_path, _, _, _ in targets:
        _preflight_physical_target(
            ws_root,
            root_dir,
            f"/{canon_docs_rel}/{folder_path.lstrip('/')}",
        )

    # Step 5: Create directories segment-by-segment safely on disk.
    ws_phys_rel, ws_created = _ensure_physical_dir_under(ws_root, root_dir, "/" + canon_ws_rel)
    src_phys_rel, src_created = _ensure_physical_dir_under(ws_root, root_dir, "/" + canon_src_rel)
    docs_phys_rel, docs_created = _ensure_physical_dir_under(ws_root, root_dir, "/" + canon_docs_rel)

    created_physical: List[str] = []
    existing_physical: List[str] = []
    phys_links: Dict[str, Tuple[str, str]] = {}

    for folder_path, _, _, _ in targets:
        full_rel = f"/{docs_phys_rel}/{folder_path.lstrip('/')}"
        phys_rel, created = _ensure_physical_dir_under(ws_root, root_dir, full_rel)
        phys_links[folder_path] = (ws_root.root_id, phys_rel)
        if created:
            created_physical.append(phys_rel)
        else:
            existing_physical.append(phys_rel)

    # Step 6: Register virtual folders in project_doc_folders.
    ensure_doc_versioning_tables()
    created_virtual: List[str] = []
    existing_virtual: List[str] = []
    result_folders: List[Dict[str, Any]] = []

    with tenant_context(proj, eff_branch, source_id=ctx_src):
        for folder_path, lbl, gid, is_std in targets:
            p_root_id, p_rel_path = phys_links.get(folder_path, (None, None))
            row, created = _upsert_folder_row(
                proj,
                eff_source,
                eff_branch,
                folder_path,
                label=lbl,
                doc_group=gid,
                is_standard=is_std,
                physical_root_id=p_root_id,
                physical_rel_path=p_rel_path,
                created_by=eff_actor,
            )
            if created:
                created_virtual.append(folder_path)
            else:
                existing_virtual.append(folder_path)
            result_folders.append(_format_folder_entry(folder_path, row=row, inferred_group=gid))
        db.commit()

    # Step 7: Sync workspace binding columns on master_projects (if project is registered).
    updated_binding: Optional[Dict[str, Any]] = None
    try:
        updated_binding = tenant_manager.update_project_workspace_binding(
            proj,
            workspace_root_id=ws_root.root_id,
            workspace_rel_path=ws_phys_rel,
            source_rel_path=src_phys_rel,
            docs_rel_path=docs_phys_rel,
        )
    except Exception:
        logger.debug(
            "doc_folders: skipped master_projects binding update during scaffold for %s",
            proj,
            exc_info=True,
        )

    # Step 8: Idempotently persist the default document build target in project_doc_build_targets.
    saved_doc_target: Optional[Dict[str, Any]] = None
    if save_doc_target:
        existing_target_id: Optional[str] = None
        try:
            for tgt in tenant_manager.list_doc_build_targets(proj):
                if (
                    str(tgt.get("workspace_root_id") or "primary") == ws_root.root_id
                    and str(tgt.get("workspace_rel_path") or "").strip("/") == docs_phys_rel.strip("/")
                    and str(tgt.get("branch") or "main") == eff_branch
                ):
                    existing_target_id = str(tgt.get("target_id") or "") or None
                    break
        except Exception:
            existing_target_id = None

        target_label = (
            str(doc_target_display_name).strip()
            if doc_target_display_name and str(doc_target_display_name).strip()
            else f"{proj} Documents"
        )
        saved_doc_target = tenant_manager.upsert_doc_build_target(
            proj,
            target_label,
            docs_phys_rel,
            target_id=existing_target_id,
            workspace_root_id=ws_root.root_id,
            branch=eff_branch,
            folder_mode="taxonomy",
            selected_groups=[g["id"] for g in selected_groups],
            created_by=eff_actor,
        )

    return {
        "status": "ok",
        "project_id": proj,
        "source_id": eff_source,
        "branch": eff_branch,
        "workspace_root_id": ws_root.root_id,
        "workspace_rel_path": ws_phys_rel,
        "source_rel_path": src_phys_rel,
        "docs_rel_path": docs_phys_rel,
        "workspace_created": ws_created,
        "source_dir_created": src_created,
        "docs_dir_created": docs_created,
        "created_virtual": created_virtual,
        "existing_virtual": existing_virtual,
        "created_physical": created_physical,
        "existing_physical": existing_physical,
        "folders": result_folders,
        "doc_build_target": saved_doc_target,
        "workspace_binding": updated_binding,
    }


def scaffold_project_workspace(
    project_id: str,
    *,
    workspace_root_id: Optional[str] = "primary",
    workspace_rel_path: Optional[str] = None,
    source_rel_path: Optional[str] = None,
    docs_rel_path: Optional[str] = None,
    branch: str = "main",
    source_id: Optional[str] = None,
    group_ids: Optional[Sequence[str]] = None,
    groups: Optional[Sequence[str]] = None,
    sub_modules: Optional[Sequence[str]] = None,
    created_by: str = "admin",
    save_doc_target: bool = True,
    doc_target_display_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Alias of :func:`scaffold_project_workspace_structure`."""
    return scaffold_project_workspace_structure(
        project_id,
        workspace_root_id=workspace_root_id,
        workspace_rel_path=workspace_rel_path,
        source_rel_path=source_rel_path,
        docs_rel_path=docs_rel_path,
        branch=branch,
        source_id=source_id,
        group_ids=group_ids,
        groups=groups,
        sub_modules=sub_modules,
        created_by=created_by,
        save_doc_target=save_doc_target,
        doc_target_display_name=doc_target_display_name,
    )


def delete_project_folder(
    project_id: str,
    folder_path: str,
    *,
    source_id: Optional[str] = None,
    branch: str = "main",
    recursive: bool = False,
) -> Dict[str, Any]:
    """Delete an empty virtual folder DB row ONLY (never touches server disk).

    Rejects deletion with ``FolderConflictError`` (409) if any active or draft
    document exists anywhere in the subtree, or if child virtual folders exist
    and ``recursive=False``.
    """
    norm_path = _normalize_folder_strict(folder_path)
    if norm_path == "/":
        raise FolderValidationError("Cannot delete root folder '/'", code="invalid_folder_path")

    proj, eff_branch, eff_source = _resolve_target_scope(project_id, branch, source_id)
    ctx_src = _ctx_source_arg(eff_source)

    ensure_doc_versioning_tables()
    with tenant_context(proj, eff_branch, source_id=ctx_src):
        all_folder_rows = db.fetchall(
            "SELECT id, folder_path FROM project_doc_folders "
            "WHERE project_id=? AND source_id=? AND branch=?",
            (proj, eff_source, eff_branch),
        )
        matching_target = [
            r for r in all_folder_rows
            if normalize_virtual_folder_path(r.get("folder_path"), strict=False) == norm_path
        ]
        if not matching_target:
            raise FolderNotFoundError(
                f"Virtual folder not found: '{norm_path}'",
                code="folder_not_found",
            )

        child_rows = [
            r for r in all_folder_rows
            if (
                (fp := normalize_virtual_folder_path(r.get("folder_path"), strict=False)) != norm_path
                and is_folder_in_subtree(fp, norm_path)
            )
        ]

        # Never delete folders containing active or draft documents (even if recursive=True).
        doc_rows = db.fetchall(
            "SELECT folder_path FROM document_versions "
            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
            "AND branch=? AND status IN ('active', 'draft')",
            (proj, eff_source, eff_branch),
        )
        has_docs = any(
            is_folder_in_subtree(
                normalize_virtual_folder_path(r.get("folder_path"), strict=False),
                norm_path,
            )
            for r in doc_rows
        )
        if has_docs:
            raise FolderConflictError(
                f"Folder '{norm_path}' cannot be deleted because active or draft documents exist in its subtree",
                code="folder_not_empty",
            )

        if child_rows and not recursive:
            raise FolderConflictError(
                f"Folder '{norm_path}' has {len(child_rows)} child folder(s); delete children first or pass recursive=True",
                code="folder_has_children",
            )

        rows_to_delete = matching_target + (child_rows if recursive else [])
        deleted_paths = sorted(
            {normalize_virtual_folder_path(r.get("folder_path"), strict=False) for r in rows_to_delete}
        )
        for r in rows_to_delete:
            db.execute("DELETE FROM project_doc_folders WHERE id=?", (r["id"],))
        db.commit()

    return {
        "status": "deleted",
        "folder_path": norm_path,
        "deleted_count": len(rows_to_delete),
        "deleted_paths": deleted_paths,
        "physical_untouched": True,
    }


def delete_virtual_folder(
    project_id: str,
    folder_path: str,
    *,
    source_id: Optional[str] = None,
    branch: str = "main",
    recursive: bool = False,
) -> Dict[str, Any]:
    """Alias of :func:`delete_project_folder` matching plan `D-07` naming."""
    return delete_project_folder(
        project_id,
        folder_path,
        source_id=source_id,
        branch=branch,
        recursive=recursive,
    )


__all__ = [
    "DEFAULT_SOURCE_ID",
    "SHARED_SOURCE_ID",
    "FolderConflictError",
    "FolderNotFoundError",
    "FolderValidationError",
    "ProjectWorkspaceNotBoundError",
    "WorkspacePathError",
    "WorkspaceRootUnconfiguredError",
    "create_project_folder",
    "create_virtual_folder",
    "delete_project_folder",
    "delete_virtual_folder",
    "ensure_virtual_folder_chain",
    "is_folder_in_subtree",
    "list_project_folders",
    "list_virtual_folders",
    "scaffold_project_workspace",
    "scaffold_project_workspace_structure",
    "scaffold_standard_folders",
    "scaffold_taxonomy_folders",
    "validate_sub_module_slug",
]
