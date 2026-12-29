# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Async 5-Phase Live SSE Document Build Runner with Saved Targets & Dry-Run Preview.

Implements Pillar 3 (``INV-BLD-02..04``) and enforces Pillar 1 path jailing
(``INV-JAIL-01..05``) for Project-Brain's unified Document Hub build engine:

- Dual-dialect SQLite 3 / PostgreSQL 16 job persistence in Master DB table
  ``doc_build_jobs`` (Migration 020) using ``?`` placeholders and
  ``gateway.db_tx.atomic_txn()``.
- Duplicate active build lock on ``(project_id, branch)`` via per-key
  ``asyncio.Lock`` + PostgreSQL ``pg_advisory_xact_lock`` / SQLite
  ``BEGIN IMMEDIATE``, raising ``DocBuildLockConflictError(active_job_id=...)``
  (HTTP 409).
- Global concurrency cap via ``asyncio.Semaphore(PB_MAX_CONCURRENT_DOC_BUILDS)``
  (default ``2``, clamped ``1..8``).
- Fail-closed project-jailed directory resolution via
  ``workspace_guard.resolve_project_safe_dir(..., scope_kind="docs")``
  (enforcing HTTP 503 before HTTP 403).
- Safe bounded file scanning and reading: ``O_NOFOLLOW | O_NONBLOCK`` reads,
  symlink & sensitive file skipping, canonical path deduplication,
  ``PB_MAX_IMPORT_FILES`` (default ``200``), ``PB_MAX_IMPORT_TOTAL_MB``
  (default ``100`` MB), and ``PB_MAX_UPLOAD_MB`` (default ``50`` MB).
- Dry-run preview (``dry_run_doc_build``) grouped strictly by the 11 canonical
  taxonomy folders (``01-requirements`` .. ``11-general``) with SHA-256
  ``new`` / ``modified`` / ``unchanged`` detection and zero raw OS path leakage.
- 5-phase async pipeline:
  ``queued`` -> ``scanning`` -> ``classifying`` -> ``parsing`` -> ``indexing``
  -> terminal (``done`` | ``failed`` | ``cancelled``).
- Idempotent SHA-256 sync via ``doc_versioning.upload_batch_documents(...)``,
  virtual folder creation via ``doc_folders.ensure_virtual_folder_chain(...)``,
  and saved target stats updates via
  ``tenant_manager.update_doc_build_target_sync_stats(...)``.
- Bounded SSE replay ring buffer (500 events), monotonic integer ``seq`` IDs,
  ``Last-Event-ID`` replay, 15s ``: keepalive`` heartbeats, DB terminal
  synthesis, DLP masking (``gateway.dlp.mask_text``), host OS path redaction,
  non-admin prefix redaction, cooperative cancellation, and startup crash
  recovery via ``recover_stale_doc_build_jobs()``.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import logging
import os
import re
import stat
import threading
import time
import unicodedata
import uuid
import weakref
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple, Union

from ..core.config import pb_getenv
from ..core.db import db, ensure_doc_versioning_tables
from ..core.tenant_manager import is_multi_db_enabled, tenant_context, tenant_manager
from ..gateway.db_tx import atomic_txn, execute_rowcount, fetchall, fetchone
from ..gateway.dlp import mask_text
from ..server.security_guards import ALLOWED_UPLOAD_EXTENSIONS, validate_doc_key
from .doc_folders import ensure_virtual_folder_chain
from .doc_taxonomy import (
    ALL_DOC_GROUP_IDS,
    DOC_GROUPS,
    FIXED_ROOT_FOLDER_IDS,
    auto_classify_document,
    default_folder_for_role,
    normalize_doc_role,
    normalize_virtual_folder_path,
    resolve_doc_group,
    resolve_group_from_folder_path,
    sync_folder_and_role,
    validate_fixed_folder_path,
)
from .doc_versioning import derive_doc_key, upload_batch_documents
from .workspace_guard import (
    ALL_IGNORED_DIRS,
    MAX_SAFE_FILE_BYTES,
    ProjectWorkspaceNotBoundError,
    WorkspacePathError,
    WorkspaceRoot,
    WorkspaceRootUnconfiguredError,
    _BLOCKED_DIRECT_SEGMENTS,
    _HIDDEN_SENSITIVE_DIRS,
    _is_forbidden_system_path,
    get_allowed_workspace_roots,
    get_project_workspace_binding,
    is_sensitive_filename,
    resolve_project_safe_dir,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_RING_BUFFER_MAX = 500
_LOGS_TAIL_MAX = 200
_SSE_KEEPALIVE_SEC = 15.0
_SUBSCRIBER_QUEUE_MAX = 256
_MAX_SCAN_DOCS_CAP = 10000
_MAX_GROUP_SAMPLE_FILES = 10
_MAX_PREVIEW_SAMPLE_FILES = 50
_DEFAULT_SOURCE_ID = "__default__"
_SHARED_SOURCE_ID = "__shared__"

_VALID_FOLDER_MODES: FrozenSet[str] = frozenset({"taxonomy", "preserve", "flat"})
_ACTIVE_STATUSES: Tuple[str, ...] = ("queued", "running", "cancelling")
_TERMINAL_STATUSES: FrozenSet[str] = frozenset({"done", "failed", "cancelled"})

_PHASE_LABELS: Dict[str, str] = {
    "queued": "Queued for document build",
    "scanning": "Scanning workspace documents...",
    "classifying": "Classifying files into 11 taxonomy groups...",
    "parsing": "Reading and validating document payloads...",
    "indexing": "Indexing documents and syncing folders...",
    "done": "Document build complete",
    "failed": "Document build failed",
    "cancelled": "Document build cancelled",
}

_GROUP_ORDER_INDEX: Dict[str, int] = {gid: idx for idx, gid in enumerate(FIXED_ROOT_FOLDER_IDS)}
_ORDERED_DOC_GROUPS: Tuple[Dict[str, Any], ...] = tuple(
    sorted(DOC_GROUPS, key=lambda g: int(g.get("sort_order") or 99))
)

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_WIN_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ABS_POSIX_PATH_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s'\"(\[:=]))/(?:srv|home|tmp|var|opt|usr|etc|private|Users|root|mnt|media)/[^\s'\"<>\]\)]+"
)
_ABS_WIN_PATH_RE = re.compile(r"(?:(?<=^)|(?<=[\s'\"(\[:=]))[A-Za-z]:\\[^\s'\"<>\]\)]+")

_FORBIDDEN_UNICODE_CHARS: FrozenSet[str] = frozenset(
    {
        "\u200b", "\u200c", "\u200d", "\u200e", "\u200f",
        "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
        "\u2066", "\u2067", "\u2068", "\u2069", "\ufeff",
    }
)

_EXTRA_SKIP_DIRS: FrozenSet[str] = frozenset(
    {
        "__pycache__",
        "node_modules",
        ".git",
        ".svn",
        ".hg",
        ".venv",
        "venv",
        "dist",
        "build",
        "target",
    }
)

_JOB_COLUMNS_SELECT = (
    "job_id, project_id, target_id, source_id, branch, root_id, rel_path, "
    "folder_mode, selected_groups_json, initial_status, status, phase, "
    "progress_pct, total_files, processed_files, current_file, "
    "imported_count, updated_count, skipped_unchanged_count, error_count, "
    "skipped_symlinks, skipped_sensitive, folders_created_json, "
    "group_summary_json, error_code, error_detail, logs_tail_json, "
    "requested_by, requested_role, requested_persona, "
    "cancel_requested_at, cancel_requested_by, started_at, finished_at, "
    "created_at, updated_at"
)

_JOB_SUMMARY_COLUMNS_SELECT = (
    "job_id, project_id, target_id, source_id, branch, root_id, rel_path, "
    "folder_mode, selected_groups_json, initial_status, status, phase, "
    "progress_pct, total_files, processed_files, current_file, "
    "imported_count, updated_count, skipped_unchanged_count, error_count, "
    "skipped_symlinks, skipped_sensitive, folders_created_json, "
    "group_summary_json, error_code, error_detail, "
    "requested_by, requested_role, requested_persona, "
    "cancel_requested_at, cancel_requested_by, started_at, finished_at, "
    "created_at, updated_at"
)

_UPDATABLE_JOB_COLS: FrozenSet[str] = frozenset(
    {
        "target_id",
        "status",
        "phase",
        "progress_pct",
        "total_files",
        "processed_files",
        "current_file",
        "imported_count",
        "updated_count",
        "skipped_unchanged_count",
        "error_count",
        "skipped_symlinks",
        "skipped_sensitive",
        "folders_created_json",
        "group_summary_json",
        "error_code",
        "error_detail",
        "logs_tail_json",
        "cancel_requested_at",
        "cancel_requested_by",
        "started_at",
        "finished_at",
        "updated_at",
    }
)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class DocBuildLockConflictError(RuntimeError):
    """Raised when an active doc build already holds the lock for ``(project_id, branch)``."""

    active_job_id: str
    status_code: int = 409

    def __init__(self, message: str = "", active_job_id: str = "") -> None:
        self.active_job_id = str(active_job_id or "")
        super().__init__(
            message or f"An active document build job is already running: {self.active_job_id}"
        )


class DocBuildJobNotFoundError(LookupError):
    """Raised when a requested document build job does not exist (HTTP 404)."""


class DocBuildTargetNotFoundError(LookupError):
    """Raised when a requested saved document build target does not exist (HTTP 404)."""


class DocBuildJobForbiddenError(PermissionError):
    """Raised when a document build job does not belong to the caller's project (HTTP 403)."""


class DocBuildJobAlreadyTerminalError(RuntimeError):
    """Raised when attempting to cancel a job that already finished (HTTP 409)."""

    status_code: int = 409


class _DocBuildCancelledError(Exception):
    """Internal control-flow signal raised upon cooperative cancellation."""


# ---------------------------------------------------------------------------
# Dynamic Configuration & Limit Helpers
# ---------------------------------------------------------------------------


def _parse_int_env(name: str, default: int, *, low: int, high: int) -> int:
    raw = pb_getenv(name)
    if raw is None or str(raw).strip() == "":
        val = default
    else:
        try:
            val = int(str(raw).strip())
        except (TypeError, ValueError):
            val = default
    return max(low, min(high, val))


def _parse_float_env(
    name: str,
    default: float,
    *,
    low: float,
    high: Optional[float] = None,
) -> float:
    raw = pb_getenv(name)
    if raw is None or str(raw).strip() == "":
        val = default
    else:
        try:
            val = float(str(raw).strip())
        except (TypeError, ValueError):
            val = default
    clamped = max(low, val)
    if high is not None:
        clamped = min(high, clamped)
    return clamped


def _get_max_concurrent_doc_builds() -> int:
    return _parse_int_env("PB_MAX_CONCURRENT_DOC_BUILDS", 2, low=1, high=8)


def get_max_scan_docs_cap() -> int:
    """Return dynamic upper cap for workspace doc scanning (``PB_MAX_SCAN_DOCS_CAP``)."""
    return _parse_int_env("PB_MAX_SCAN_DOCS_CAP", _MAX_SCAN_DOCS_CAP, low=100, high=100000)


def get_default_preview_max_files() -> int:
    """Return dynamic default preview/dry-run file cap (``PB_DEFAULT_PREVIEW_MAX_FILES``)."""
    cap = get_max_scan_docs_cap()
    return _parse_int_env("PB_DEFAULT_PREVIEW_MAX_FILES", cap, low=1, high=cap)


def _get_max_import_total_mb_cap() -> float:
    return _parse_float_env("PB_MAX_IMPORT_TOTAL_MB_CAP", 10000.0, low=1.0, high=100000.0)


def get_doc_build_file_timeout_seconds() -> float:
    """Return per-file extraction/ingestion timeout in seconds (``PB_DOC_BUILD_FILE_TIMEOUT_SECONDS``).

    Defaults to ``45`` seconds and is clamped to ``[5, 600]`` seconds.
    """
    return _parse_float_env("PB_DOC_BUILD_FILE_TIMEOUT_SECONDS", 45.0, low=5.0, high=600.0)


def _get_import_limits() -> Tuple[int, int, int, float]:
    """Return ``(max_file_bytes, max_import_files, max_total_bytes, max_total_mb)``."""
    max_file_mb = _parse_float_env("PB_MAX_UPLOAD_MB", 50.0, low=0.1, high=500.0)
    max_file_bytes = max(1, int(max_file_mb * 1024 * 1024))
    max_import_files = _parse_int_env(
        "PB_MAX_IMPORT_FILES",
        200,
        low=1,
        high=max(10000, get_max_scan_docs_cap()),
    )
    max_total_mb = _parse_float_env(
        "PB_MAX_IMPORT_TOTAL_MB",
        100.0,
        low=0.1,
        high=_get_max_import_total_mb_cap(),
    )
    max_total_bytes = max(1, int(max_total_mb * 1024 * 1024))
    return max_file_bytes, max_import_files, max_total_bytes, max_total_mb


# ---------------------------------------------------------------------------
# Sanitization, DLP Masking & Non-Admin Prefix Redaction (INV-JAIL-05)
# ---------------------------------------------------------------------------


def _has_forbidden_unicode_or_control(value: str, *, allow_zwsp: bool = False) -> bool:
    return any(
        (
            ord(ch) < 32
            or ord(ch) == 127
            or ch in _FORBIDDEN_UNICODE_CHARS
            or unicodedata.category(ch) == "Cf"
        )
        and not (allow_zwsp and ch == "\u200b")
        for ch in value
    )


def _mask_str(
    value: Any,
    *,
    redact_paths: Sequence[str] = (),
    max_len: int = 2000,
) -> str:
    """Redact host OS paths and mask secrets/tokens via ``gateway.dlp.mask_text``."""
    raw = "" if value is None else str(value)
    if not raw:
        return ""
    raw = _CONTROL_CHAR_RE.sub("", raw)

    candidates: List[str] = []
    for p in redact_paths:
        if not p:
            continue
        p_str = str(p).rstrip("/\\")
        if len(p_str) >= 2:
            candidates.append(p_str)
            posix_p = p_str.replace("\\", "/")
            if posix_p != p_str:
                candidates.append(posix_p)
    for cand in sorted(set(candidates), key=len, reverse=True):
        if cand in raw:
            raw = raw.replace(cand, "<workspace>")

    raw = _ABS_POSIX_PATH_RE.sub("<workspace>", raw)
    raw = _ABS_WIN_PATH_RE.sub("<workspace>", raw)

    try:
        masked, _ = mask_text(raw)
    except Exception:
        masked = "[DLP_REDACTION_ERROR]"

    if max_len > 0 and len(masked) > max_len:
        return masked[: max(0, max_len - 3)] + "..."
    return masked


def _sanitize_rel_file(
    path_value: Any,
    *,
    base_dir: Optional[Path] = None,
    redact_paths: Sequence[str] = (),
) -> str:
    """Return a relative POSIX path with host OS paths and secrets stripped."""
    if path_value is None:
        return ""
    rel_str = ""
    if isinstance(path_value, Path):
        if base_dir is not None:
            try:
                rel_str = (
                    path_value.resolve(strict=False)
                    .relative_to(base_dir.resolve(strict=False))
                    .as_posix()
                )
            except Exception:
                rel_str = ""
        if not rel_str:
            raw = str(path_value).replace("\\", "/")
            rel_str = Path(raw).name if (raw.startswith("/") or _WIN_DRIVE_RE.match(raw)) else raw
    else:
        raw = str(path_value).replace("\\", "/")
        if base_dir is not None and raw.strip() and (raw.startswith("/") or _WIN_DRIVE_RE.match(raw)):
            try:
                rel_str = (
                    Path(raw).resolve(strict=False)
                    .relative_to(base_dir.resolve(strict=False))
                    .as_posix()
                )
            except Exception:
                rel_str = Path(raw).name
        elif raw.startswith("/") or _WIN_DRIVE_RE.match(raw):
            rel_str = Path(raw).name
        else:
            rel_str = raw

    parts = [seg for seg in rel_str.replace("\\", "/").split("/") if seg not in ("", ".", "..")]
    cleaned = "/".join(parts)
    return _mask_str(cleaned, redact_paths=redact_paths, max_len=512)


def _normalize_source_id(source_id: Optional[str]) -> str:
    cleaned = str(source_id or "").strip()
    if not cleaned or cleaned == "__project__":
        return _DEFAULT_SOURCE_ID
    return cleaned


def _normalize_folder_mode(folder_mode: Optional[str]) -> str:
    mode = str(folder_mode or "taxonomy").strip().lower()
    if mode not in _VALID_FOLDER_MODES:
        raise ValueError(
            f"Invalid folder_mode: {folder_mode!r}. Expected 'taxonomy', 'preserve', or 'flat'."
        )
    return mode


def _normalize_selected_groups(selected_groups: Optional[Sequence[str]]) -> List[str]:
    if not selected_groups:
        return []
    seen: Set[str] = set()
    out: List[str] = []
    for raw_gid in selected_groups:
        gid = str(raw_gid or "").strip().lower()
        if not gid:
            continue
        if gid not in ALL_DOC_GROUP_IDS:
            raise ValueError(
                f"Unknown taxonomy group '{gid}'; expected one of {list(FIXED_ROOT_FOLDER_IDS)}"
            )
        if gid not in seen:
            seen.add(gid)
            out.append(gid)
    out.sort(key=lambda g: _GROUP_ORDER_INDEX.get(g, 999))
    return out


def _normalize_candidate_rel(raw_rel: str) -> str:
    rel_clean = raw_rel.replace("\\", "/").strip()
    if not rel_clean or rel_clean.startswith("/") or _WIN_DRIVE_PREFIX_RE.match(rel_clean):
        return rel_clean
    parts = [p for p in rel_clean.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return rel_clean
    return "/".join(parts)


def _project_docs_scope_prefix(project_id: str) -> Tuple[str, str]:
    """Return ``(workspace_root_id, scope_prefix_rel)`` for ``project_id``'s docs jail."""
    binding = get_project_workspace_binding(project_id)
    if not binding:
        return "primary", ""
    root_id = str(binding.get("workspace_root_id") or "primary").strip() or "primary"
    docs_rel = str(binding.get("docs_rel_path") or "").strip().replace("\\", "/").strip("/")
    ws_rel = str(binding.get("workspace_rel_path") or "").strip().replace("\\", "/").strip("/")
    prefix = docs_rel or ws_rel
    if prefix in ("", ".", ".."):
        return root_id, ""
    return root_id, prefix


def _strip_project_docs_prefix(canon_rel: str, scope_prefix: str) -> Tuple[str, bool]:
    """Strip ``scope_prefix`` from canonical root-relative path; returns ``(rel, inside_scope)``."""
    clean_rel = str(canon_rel or "").replace("\\", "/").strip().strip("/")
    clean_prefix = str(scope_prefix or "").replace("\\", "/").strip().strip("/")
    if not clean_prefix:
        return clean_rel, False
    if clean_rel == clean_prefix:
        return "", True
    if clean_rel.startswith(clean_prefix + "/"):
        return clean_rel[len(clean_prefix) + 1 :], True
    return "", False


def _get_project_doc_folder_settings(project_id: str) -> Tuple[bool, Dict[str, str]]:
    """Return ``(strict_fixed_doc_folders, folder_mapping)`` for ``project_id``."""
    binding = get_project_workspace_binding(project_id)
    if binding is None:
        return False, {}
    strict = int(binding.get("strict_fixed_doc_folders", 1) or 0) == 1
    raw_fm = binding.get("folder_mapping")
    fm = {str(k): str(v) for k, v in raw_fm.items()} if isinstance(raw_fm, dict) else {}
    return strict, fm


def _is_strict_fixed_doc_folders(project_id: str) -> bool:
    """Return True when ``project_id`` is registered with ``strict_fixed_doc_folders == 1``."""
    return _get_project_doc_folder_settings(project_id)[0]


def redact_doc_job_for_caller(
    job: Dict[str, Any],
    project_id: str,
    *,
    is_admin: bool = False,
) -> Dict[str, Any]:
    """Strip parent-program and project/scope prefixes from a job dict for non-admin callers."""
    out = dict(job)
    raw_rel = str(out.get("rel_path") or "")
    out["rel_path"] = _sanitize_rel_file(raw_rel)
    if out.get("current_file"):
        out["current_file"] = _sanitize_rel_file(out["current_file"])
    if out.get("error_detail"):
        out["error_detail"] = _mask_str(out["error_detail"], max_len=1000)

    if is_admin:
        return out

    _, scope_prefix = _project_docs_scope_prefix(project_id or str(out.get("project_id") or ""))
    jailed_rel, inside = _strip_project_docs_prefix(out["rel_path"], scope_prefix)
    out["root_id"] = "project"
    out["rel_path"] = jailed_rel if inside else ""

    if isinstance(out.get("logs_tail"), list):
        safe_logs: List[Dict[str, Any]] = []
        for entry in out["logs_tail"]:
            if not isinstance(entry, dict):
                continue
            cleaned_entry = dict(entry)
            msg = _mask_str(cleaned_entry.get("message", ""), max_len=1000)
            if scope_prefix:
                msg = msg.replace(scope_prefix + "/", "").replace(scope_prefix, "")
            cleaned_entry["message"] = msg
            safe_logs.append(cleaned_entry)
        out["logs_tail"] = safe_logs

    return out


def redact_doc_target_for_caller(
    target: Dict[str, Any],
    project_id: str,
    *,
    is_admin: bool = False,
) -> Dict[str, Any]:
    """Strip parent/project/scope prefix from a saved target dict for non-admin callers."""
    out = dict(target)
    clean_rel = _sanitize_rel_file(out.get("workspace_rel_path") or "")
    out["workspace_rel_path"] = clean_rel
    if is_admin:
        return out

    _, scope_prefix = _project_docs_scope_prefix(project_id or str(out.get("project_id") or ""))
    jailed_rel, inside = _strip_project_docs_prefix(clean_rel, scope_prefix)
    out["workspace_root_id"] = "project"
    out["workspace_rel_path"] = jailed_rel if inside else ""
    return out


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (list, dict)):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _format_sse_frame(seq: int, event_type: str, data_json: str) -> str:
    return f"id: {seq}\nevent: {event_type}\ndata: {data_json}\n\n"


def _new_job_id() -> str:
    return f"dbj_{uuid.uuid4().hex[:16]}"


# ---------------------------------------------------------------------------
# Filesystem Guards & Safe No-Follow File I/O
# ---------------------------------------------------------------------------


def _is_blocked_dir_name(name: str) -> bool:
    lower = name.lower()
    if name.startswith(".") or lower.startswith(".env"):
        return True
    if name in _EXTRA_SKIP_DIRS or lower in _EXTRA_SKIP_DIRS:
        return True
    if name in ALL_IGNORED_DIRS or lower in {d.lower() for d in ALL_IGNORED_DIRS}:
        return True
    if lower in _HIDDEN_SENSITIVE_DIRS or lower in _BLOCKED_DIRECT_SEGMENTS:
        return True
    if is_sensitive_filename(name):
        return True
    return False


def _validate_doc_rel_segments(rel_path: str) -> None:
    if not rel_path or rel_path == ".":
        return
    if _has_forbidden_unicode_or_control(rel_path, allow_zwsp=True):
        raise WorkspacePathError(
            "Path contains disallowed control, NUL, or BiDi characters",
            code="invalid_path",
        )
    for seg in rel_path.replace("\\", "/").split("/"):
        if not seg or seg == ".":
            continue
        seg_nfkc = unicodedata.normalize("NFKC", seg)
        if seg == ".." or seg_nfkc in (".", ".."):
            raise WorkspacePathError(
                "Parent directory traversal ('..') is not allowed",
                code="invalid_path",
            )
        if _is_blocked_dir_name(seg) or _is_blocked_dir_name(seg_nfkc):
            raise WorkspacePathError(
                f"Access to restricted directory '{seg}' is not allowed",
                code="invalid_path",
            )


def _resolve_selected_doc_file(
    base_dir: Path,
    rel_path: str,
    *,
    jail_root_path: Path,
) -> Path:
    """Resolve an explicitly selected relative file path strictly inside ``base_dir``."""
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise WorkspacePathError("Selected file relative_path is required", code="invalid_path")
    if _has_forbidden_unicode_or_control(rel_path, allow_zwsp=True):
        raise WorkspacePathError(
            "Selected file path contains disallowed control, NUL, or BiDi characters",
            code="invalid_path",
        )
    rel_clean = rel_path.replace("\\", "/").strip()
    nfkc_clean = unicodedata.normalize("NFKC", rel_clean)
    if (
        rel_clean.startswith("/")
        or rel_clean.startswith("\\")
        or nfkc_clean.startswith("/")
        or nfkc_clean.startswith("\\")
        or _WIN_DRIVE_PREFIX_RE.match(rel_clean)
        or _WIN_DRIVE_PREFIX_RE.match(nfkc_clean)
    ):
        raise WorkspacePathError(
            f"Absolute file path is not allowed: '{Path(rel_clean).name}'",
            code="path_outside_root",
        )

    parts: List[str] = []
    for raw_seg in rel_clean.split("/"):
        seg = raw_seg.strip()
        if seg in ("", "."):
            continue
        seg_nfkc = unicodedata.normalize("NFKC", seg)
        if seg == ".." or seg_nfkc in (".", "..") or "/" in seg_nfkc or "\\" in seg_nfkc:
            raise WorkspacePathError(
                "Parent directory traversal ('..') is not allowed",
                code="path_outside_root",
            )
        parts.append(seg)

    if not parts:
        raise WorkspacePathError("Selected file relative_path is empty", code="invalid_path")

    for seg in parts[:-1]:
        if _is_blocked_dir_name(seg):
            raise WorkspacePathError(
                f"Restricted directory segment blocked: '{seg}'",
                code="invalid_path",
            )
    leaf = parts[-1]
    if leaf.startswith(".") or is_sensitive_filename(leaf):
        raise WorkspacePathError(
            f"Sensitive or hidden file blocked: '{leaf}'",
            code="invalid_path",
        )

    curr = base_dir
    for part in parts:
        curr = curr / part
        try:
            if curr.is_symlink():
                raise WorkspacePathError(
                    f"Symlink path segment blocked: '{part}'",
                    code="symlink_escape_blocked",
                )
        except WorkspacePathError:
            raise
        except OSError as exc:
            raise WorkspacePathError(
                f"Unable to inspect path segment '{part}'",
                code="invalid_path",
            ) from exc

    try:
        resolved = curr.resolve(strict=True)
    except FileNotFoundError as exc:
        raise WorkspacePathError(
            f"Selected file does not exist: '{leaf}'",
            code="invalid_path",
        ) from exc
    except (OSError, RuntimeError) as exc:
        raise WorkspacePathError(
            f"Unable to resolve selected file: '{leaf}'",
            code="invalid_path",
        ) from exc

    if (
        not resolved.is_relative_to(base_dir)
        or not resolved.is_relative_to(jail_root_path)
        or _is_forbidden_system_path(resolved)
    ):
        raise WorkspacePathError(
            "Selected file escapes workspace jail",
            code="path_outside_root",
        )
    if not resolved.is_file():
        raise WorkspacePathError(
            f"Selected path is not a regular file: '{leaf}'",
            code="invalid_path",
        )
    if resolved.name.startswith(".") or is_sensitive_filename(resolved.name):
        raise WorkspacePathError(
            f"Sensitive or hidden file blocked: '{resolved.name}'",
            code="invalid_path",
        )
    return resolved


def _sha256_file_nofollow(file_path: Path, max_bytes: int) -> Optional[str]:
    """Stream SHA-256 of a regular non-symlink file using ``O_NOFOLLOW | O_NONBLOCK``."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(str(file_path), flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                return None
            digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None
    finally:
        os.close(fd)


def _read_file_bytes_nofollow(
    file_path: Path,
    max_bytes: int,
    *,
    total_budget_remaining: Optional[int] = None,
    total_budget_label: str = "100 MB",
) -> bytes:
    """Read regular file bytes strictly via ``O_NOFOLLOW | O_NONBLOCK`` within budget."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(str(file_path), flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise WorkspacePathError(
                f"Symlink file blocked: '{file_path.name}'",
                code="symlink_escape_blocked",
            ) from exc
        if exc.errno == errno.ENOENT:
            raise FileNotFoundError(f"File no longer exists: '{file_path.name}'") from exc
        raise

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise WorkspacePathError(
                f"Target path is not a regular file: '{file_path.name}'",
                code="invalid_path",
            )
        if st.st_size > max_bytes:
            raise ValueError(f"File exceeds per-file limit: '{file_path.name}'")
        if total_budget_remaining is not None and st.st_size > total_budget_remaining:
            raise ValueError(
                f"Total import size exceeds allowed budget ({total_budget_label})"
            )

        eff_cap = max_bytes if total_budget_remaining is None else min(max_bytes, total_budget_remaining)
        chunks: List[bytes] = []
        remaining = eff_cap + 1
        while remaining > 0:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) > max_bytes:
            raise ValueError(f"File exceeds per-file limit: '{file_path.name}'")
        if total_budget_remaining is not None and len(data) > total_budget_remaining:
            raise ValueError(
                f"Total import size exceeds allowed budget ({total_budget_label})"
            )
        return data
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------
# Dual-Dialect DB Helpers (Master DB `doc_build_jobs`)
# ---------------------------------------------------------------------------


def _ensure_master_catalog() -> None:
    tenant_manager.ensure_master_catalog()


def _pg_advisory_lock_for_key(lock_key: str) -> None:
    if not db.is_postgres or db.conn is None:
        return
    with db.conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (lock_key,))


def _format_job_row(row: Dict[str, Any], *, include_logs: bool = True) -> Dict[str, Any]:
    job_id = str(row.get("job_id") or "")
    out: Dict[str, Any] = {
        "job_id": job_id,
        "project_id": str(row.get("project_id") or ""),
        "target_id": row.get("target_id"),
        "source_id": str(row.get("source_id") or _DEFAULT_SOURCE_ID),
        "branch": str(row.get("branch") or "main"),
        "root_id": str(row.get("root_id") or ""),
        "rel_path": str(row.get("rel_path") or ""),
        "folder_mode": str(row.get("folder_mode") or "taxonomy"),
        "selected_groups": _safe_json_loads(row.get("selected_groups_json"), []),
        "initial_status": row.get("initial_status"),
        "status": str(row.get("status") or "queued"),
        "phase": str(row.get("phase") or "queued"),
        "progress_pct": int(row.get("progress_pct") or 0),
        "total_files": int(row.get("total_files") or 0),
        "processed_files": int(row.get("processed_files") or 0),
        "current_file": _sanitize_rel_file(row.get("current_file")) if row.get("current_file") else None,
        "imported_count": int(row.get("imported_count") or 0),
        "updated_count": int(row.get("updated_count") or 0),
        "skipped_unchanged_count": int(row.get("skipped_unchanged_count") or 0),
        "error_count": int(row.get("error_count") or 0),
        "skipped_symlinks": int(row.get("skipped_symlinks") or 0),
        "skipped_sensitive": int(row.get("skipped_sensitive") or 0),
        "folders_created": _safe_json_loads(row.get("folders_created_json"), []),
        "group_summary": _safe_json_loads(row.get("group_summary_json"), {}),
        "error_code": row.get("error_code"),
        "error_detail": _mask_str(row.get("error_detail")) if row.get("error_detail") else None,
        "requested_by": str(row.get("requested_by") or ""),
        "requested_role": str(row.get("requested_role") or ""),
        "requested_persona": str(row.get("requested_persona") or ""),
        "cancel_requested_at": row.get("cancel_requested_at"),
        "cancel_requested_by": row.get("cancel_requested_by"),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "stream_url": f"/sources/doc-build/jobs/{job_id}/stream",
    }
    if include_logs:
        out["logs_tail"] = _safe_json_loads(row.get("logs_tail_json"), [])
    return out


def _insert_job_with_lock(
    *,
    job_id: str,
    project_id: str,
    target_id: Optional[str],
    source_id: str,
    branch: str,
    root_id: str,
    rel_path: str,
    folder_mode: str,
    selected_groups: Sequence[str],
    initial_status: Optional[str],
    actor_username: str,
    actor_role: str,
    actor_persona: str,
) -> Dict[str, Any]:
    _ensure_master_catalog()
    now_sec = int(time.time())
    lock_key = f"dbj:{project_id}:{branch}"
    groups_json = json.dumps(list(selected_groups), ensure_ascii=False, separators=(",", ":"))
    with atomic_txn():
        _pg_advisory_lock_for_key(lock_key)
        existing = fetchone(
            """
            SELECT job_id, status FROM doc_build_jobs
            WHERE project_id = ? AND branch = ?
              AND status IN ('queued', 'running', 'cancelling')
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (project_id, branch),
        )
        if existing is not None:
            active_id = str(existing.get("job_id") or "")
            raise DocBuildLockConflictError(
                f"Active document build job '{active_id}' already exists for {project_id}:{branch}",
                active_job_id=active_id,
            )

        db.execute(
            """
            INSERT INTO doc_build_jobs (
                job_id, project_id, target_id, source_id, branch, root_id, rel_path,
                folder_mode, selected_groups_json, initial_status, status, phase,
                progress_pct, total_files, processed_files, current_file,
                imported_count, updated_count, skipped_unchanged_count, error_count,
                skipped_symlinks, skipped_sensitive, folders_created_json,
                group_summary_json, error_code, error_detail, logs_tail_json,
                requested_by, requested_role, requested_persona,
                cancel_requested_at, cancel_requested_by, started_at, finished_at,
                created_at, updated_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?
            )
            """,
            (
                job_id,
                project_id,
                target_id,
                source_id,
                branch,
                root_id,
                rel_path,
                folder_mode,
                groups_json,
                initial_status,
                "queued",
                "queued",
                0,
                0,
                0,
                None,
                0,
                0,
                0,
                0,
                0,
                0,
                "[]",
                "{}",
                None,
                None,
                "[]",
                actor_username,
                actor_role,
                actor_persona,
                None,
                None,
                None,
                None,
                now_sec,
                now_sec,
            ),
        )
        row = fetchone(
            f"SELECT {_JOB_COLUMNS_SELECT} FROM doc_build_jobs WHERE job_id = ?",
            (job_id,),
        )
    return _format_job_row(
        row
        or {
            "job_id": job_id,
            "project_id": project_id,
            "target_id": target_id,
            "source_id": source_id,
            "branch": branch,
            "root_id": root_id,
            "rel_path": rel_path,
            "folder_mode": folder_mode,
            "selected_groups_json": groups_json,
            "initial_status": initial_status,
        }
    )


def _update_job_fields(
    job_id: str,
    fields: Dict[str, Any],
    *,
    only_statuses: Optional[Sequence[str]] = None,
) -> int:
    if not fields:
        return 0
    updates = {k: v for k, v in fields.items() if k in _UPDATABLE_JOB_COLS}
    if not updates:
        return 0
    updates["updated_at"] = int(time.time())

    set_clauses = [f"{col} = ?" for col in updates]
    params: List[Any] = list(updates.values())
    where = "WHERE job_id = ?"
    params.append(job_id)

    if only_statuses:
        placeholders = ",".join("?" for _ in only_statuses)
        where += f" AND status IN ({placeholders})"
        params.extend(only_statuses)

    sql = f"UPDATE doc_build_jobs SET {', '.join(set_clauses)} {where}"
    with atomic_txn():
        return execute_rowcount(sql, tuple(params))


def _version_sort_key(version: Any) -> Tuple[int, ...]:
    nums = [int(n) for n in re.findall(r"\d+", str(version or ""))]
    return tuple(nums) if nums else (0,)


def _load_existing_active_hashes(
    project_id: str,
    branch: str,
    source_id: str,
) -> Dict[str, str]:
    """Load ``{doc_key: file_sha256}`` for latest ``active`` or ``draft`` docs on target tenant/branch."""
    eff_src = _normalize_source_id(source_id)
    ctx_src = None if eff_src == _DEFAULT_SOURCE_ID else eff_src
    if (
        eff_src not in (_DEFAULT_SOURCE_ID, _SHARED_SOURCE_ID)
        and is_multi_db_enabled()
        and not tenant_manager.has_branch(project_id, branch, source_id=ctx_src)
    ):
        return {}
    ensure_doc_versioning_tables()
    with tenant_context(project_id, branch, source_id=ctx_src):
        rows = db.fetchall(
            "SELECT doc_key, version, status, file_sha256, created_at, id FROM document_versions "
            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? "
            "AND branch=? AND status IN ('active', 'draft') "
            "ORDER BY created_at DESC, id DESC",
            (project_id, eff_src, branch),
        )
    best: Dict[str, Tuple[Tuple[Tuple[int, ...], int, str], str]] = {}
    for r in rows or []:
        dk = str(r.get("doc_key") or "")
        if not dk:
            continue
        rank = (
            _version_sort_key(r.get("version")),
            int(r.get("created_at") or 0),
            str(r.get("id") or ""),
        )
        prev = best.get(dk)
        if prev is None or rank > prev[0]:
            best[dk] = (rank, str(r.get("file_sha256") or ""))
    return {dk: sha for dk, (_rank, sha) in best.items()}


def _load_existing_doc_keys(
    project_id: str,
    branch: str,
    source_id: str,
) -> Set[str]:
    """Load all existing ``doc_key`` values (any status) on target tenant/branch."""
    eff_src = _normalize_source_id(source_id)
    ctx_src = None if eff_src == _DEFAULT_SOURCE_ID else eff_src
    if (
        eff_src not in (_DEFAULT_SOURCE_ID, _SHARED_SOURCE_ID)
        and is_multi_db_enabled()
        and not tenant_manager.has_branch(project_id, branch, source_id=ctx_src)
    ):
        return set()
    ensure_doc_versioning_tables()
    with tenant_context(project_id, branch, source_id=ctx_src):
        rows = db.fetchall(
            "SELECT DISTINCT doc_key FROM document_versions "
            "WHERE project_id=? AND COALESCE(source_id, '__default__')=? AND branch=?",
            (project_id, eff_src, branch),
        )
    return {str(r["doc_key"]) for r in (rows or []) if r.get("doc_key")}


# ---------------------------------------------------------------------------
# Scanning, Classification & 11-Group Dry-Run Preview Helpers (INV-BLD-04)
# ---------------------------------------------------------------------------


@dataclass
class _CandidateFile:
    resolved_path: Path
    relative_path: str
    filename: str
    sub_folder: str
    ext: str
    size_bytes: int
    override: Optional[Dict[str, Any]] = None
    doc_group: str = "11-general"
    doc_role: str = "general"
    folder_path: str = "/11-general"
    doc_key: str = ""
    confidence: float = 0.25
    matched_rule: str = "fallback:general"
    sync_status: str = "new"
    exceeds_limit: bool = False
    is_empty: bool = False


def _empty_group_buckets() -> Dict[str, Dict[str, Any]]:
    buckets: Dict[str, Dict[str, Any]] = {}
    for grp in _ORDERED_DOC_GROUPS:
        gid = str(grp["id"])
        buckets[gid] = {
            "group_id": gid,
            "id": gid,
            "folder_path": str(grp["folder_path"]),
            "label_en": str(grp["label_en"]),
            "label_vi": str(grp["label_vi"]),
            "sort_order": int(grp["sort_order"]),
            "total_count": 0,
            "new_count": 0,
            "modified_count": 0,
            "unchanged_count": 0,
            "imported_count": 0,
            "updated_count": 0,
            "error_count": 0,
            "sample_files": [],
        }
    return buckets


def _compact_group_summary(buckets: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    summary: Dict[str, Dict[str, Any]] = {}
    for gid in FIXED_ROOT_FOLDER_IDS:
        b = buckets.get(gid)
        if not b:
            continue
        summary[gid] = {
            "folder_path": b["folder_path"],
            "label_en": b["label_en"],
            "label_vi": b["label_vi"],
            "total_count": int(b.get("total_count") or 0),
            "new_count": int(b.get("new_count") or 0),
            "modified_count": int(b.get("modified_count") or 0),
            "unchanged_count": int(b.get("unchanged_count") or 0),
            "imported_count": int(b.get("imported_count") or 0),
            "updated_count": int(b.get("updated_count") or 0),
            "error_count": int(b.get("error_count") or 0),
        }
    return summary


def _parse_item_override(
    entry: Any,
    *,
    strict_fixed_folders: bool,
) -> Tuple[str, Dict[str, Any]]:
    """Extract ``(relative_path, override_dict)`` from a string or mapping item."""
    if isinstance(entry, str):
        return entry, {}
    if isinstance(entry, dict):
        raw_rel = entry.get("relative_path")
        if raw_rel is None:
            raw_rel = entry.get("rel_path") or ""
        item_role = entry.get("doc_role")
        item_folder = entry.get("folder_path")
        item_key = entry.get("doc_key")
        item_title = entry.get("title")
    else:
        raw_rel = getattr(entry, "relative_path", None)
        if raw_rel is None:
            raw_rel = getattr(entry, "rel_path", "") or ""
        item_role = getattr(entry, "doc_role", None)
        item_folder = getattr(entry, "folder_path", None)
        item_key = getattr(entry, "doc_key", None)
        item_title = getattr(entry, "title", None)

    ov: Dict[str, Any] = {}
    if item_role is not None and str(item_role).strip():
        ov["doc_role"] = normalize_doc_role(str(item_role).strip(), strict=True)
    if item_folder is not None and str(item_folder).strip():
        raw_fp = str(item_folder).strip()
        if strict_fixed_folders:
            ov["folder_path"] = validate_fixed_folder_path(raw_fp, strict=True)
        else:
            ov["folder_path"] = normalize_virtual_folder_path(raw_fp, strict=True)
    if item_key is not None and str(item_key).strip():
        dk = str(item_key).strip()
        validate_doc_key(dk)
        ov["doc_key"] = dk
    if item_title is not None and str(item_title).strip():
        ov["title"] = str(item_title).strip()[:256]
    return str(raw_rel or ""), ov


def _resolve_target_route(
    *,
    rel_posix: str,
    filename: str,
    sub_folder: str,
    folder_mode: str,
    target_folder_path: str,
    default_doc_role: str,
    override: Optional[Dict[str, Any]],
    strict_fixed_folders: bool,
    custom_folder_mappings: Optional[Dict[str, str]] = None,
) -> Tuple[str, str, str, float, str]:
    """Return ``(doc_group, doc_role, folder_path, confidence, matched_rule)``."""
    cls = auto_classify_document(
        rel_posix,
        filename,
        custom_folder_mappings=custom_folder_mappings,
    )
    confidence = float(cls.get("confidence") or 0.25)
    matched_rule = str(cls.get("matched_rule") or "fallback:general")
    ov_role = (override or {}).get("doc_role")
    ov_folder = (override or {}).get("folder_path")

    if folder_mode == "taxonomy":
        if ov_role:
            eff_role = str(ov_role)
        elif matched_rule != "fallback:general" and cls.get("suggested_doc_role") != "general":
            eff_role = str(cls["suggested_doc_role"])
        elif default_doc_role != "general":
            eff_role = default_doc_role
        else:
            eff_role = str(cls.get("suggested_doc_role") or "general")

        if ov_folder:
            eff_folder = str(ov_folder)
        elif ov_role:
            eff_folder = default_folder_for_role(eff_role)
        elif matched_rule != "fallback:general":
            eff_folder = str(cls["suggested_folder_path"])
        else:
            eff_folder = default_folder_for_role(eff_role)

        if strict_fixed_folders:
            eff_folder, eff_role, eff_group, _ = sync_folder_and_role(
                eff_folder,
                eff_role,
                strict_fixed=True,
            )
        else:
            eff_group = resolve_group_from_folder_path(eff_folder) or resolve_doc_group(eff_role)
    elif folder_mode == "preserve":
        eff_role = str(ov_role) if ov_role else (
            str(cls["suggested_doc_role"])
            if (default_doc_role == "general" and cls.get("suggested_doc_role") != "general")
            else default_doc_role
        )
        if ov_folder:
            eff_folder = str(ov_folder)
        else:
            clean_sub = (sub_folder or "").replace("\\", "/").replace("\u200b", "").strip("/")
            if clean_sub and clean_sub != ".":
                joined = f"/{clean_sub}" if target_folder_path == "/" else f"{target_folder_path}/{clean_sub}"
                eff_folder = normalize_virtual_folder_path(joined, strict=True)
            else:
                eff_folder = target_folder_path

        has_custom_folder_match = matched_rule.startswith("custom_folder:")
        grp_from_path = resolve_group_from_folder_path(eff_folder)
        if strict_fixed_folders and grp_from_path is None and not has_custom_folder_match:
            # Fall back to taxonomy folder only when preserving unmapped relative root paths outside 01..11.
            fallback_grp = resolve_doc_group(eff_role)
            if fallback_grp == "11-general":
                fallback_grp = str(cls.get("suggested_doc_group") or "11-general")
            eff_folder = f"/{fallback_grp}"
            eff_folder, eff_role, eff_group, _ = sync_folder_and_role(
                eff_folder,
                eff_role,
                strict_fixed=True,
            )
        else:
            if (
                has_custom_folder_match
                and not ov_role
                and cls.get("suggested_doc_group") in ALL_DOC_GROUP_IDS
            ):
                eff_group = str(cls["suggested_doc_group"])
            else:
                eff_group = grp_from_path or resolve_doc_group(eff_role)
                if eff_group == "11-general" and cls.get("suggested_doc_group") in ALL_DOC_GROUP_IDS:
                    eff_group = str(cls["suggested_doc_group"])
    else:  # flat
        eff_role = str(ov_role) if ov_role else default_doc_role
        if ov_folder:
            eff_folder = str(ov_folder)
        elif strict_fixed_folders and target_folder_path == "/":
            eff_folder = default_folder_for_role(eff_role)
        else:
            eff_folder = target_folder_path
        if strict_fixed_folders:
            eff_folder, eff_role, eff_group, _ = sync_folder_and_role(
                eff_folder,
                eff_role,
                strict_fixed=True,
            )
        else:
            eff_group = resolve_group_from_folder_path(eff_folder) or resolve_doc_group(eff_role)

    if eff_group not in ALL_DOC_GROUP_IDS:
        eff_group = "11-general"
    return eff_group, eff_role, eff_folder, confidence, matched_rule


def _scan_dir_candidates(
    *,
    jail_root: WorkspaceRoot,
    base_dir: Path,
    selected_items: Optional[Sequence[Any]],
    recursive: bool,
    max_scan_files: Optional[int],
    max_file_bytes: int,
    strict_fixed_folders: bool,
) -> Dict[str, Any]:
    """Collect deduplicated candidate files strictly inside ``base_dir``."""
    scan_cap = get_max_scan_docs_cap()
    eff_req = (
        int(max_scan_files)
        if max_scan_files is not None and int(max_scan_files) > 0
        else get_default_preview_max_files()
    )
    cap = max(1, min(scan_cap, eff_req))
    candidates: List[_CandidateFile] = []
    seen_rel: Set[str] = set()
    seen_resolved: Set[Path] = set()
    total_scanned = 0
    skipped_symlinks = 0
    skipped_sensitive = 0
    skipped_oversized = 0
    truncated = False

    if selected_items:
        for idx, entry in enumerate(selected_items):
            if idx >= cap or len(candidates) >= cap:
                truncated = True
                break
            raw_rel, ov = _parse_item_override(
                entry,
                strict_fixed_folders=strict_fixed_folders,
            )
            rel_norm = _normalize_candidate_rel(raw_rel)
            if rel_norm in seen_rel:
                continue
            seen_rel.add(rel_norm)

            resolved = _resolve_selected_doc_file(
                base_dir,
                rel_norm,
                jail_root_path=jail_root.path,
            )
            if resolved in seen_resolved:
                continue
            seen_resolved.add(resolved)

            st = resolved.stat()
            rel_posix = resolved.relative_to(base_dir).as_posix()
            sub_folder = (
                resolved.parent.relative_to(base_dir).as_posix()
                if resolved.parent != base_dir
                else ""
            )
            ext = resolved.suffix.lower()
            total_scanned += 1
            if ext not in ALLOWED_UPLOAD_EXTENSIONS:
                continue
            exceeds_limit = st.st_size > max_file_bytes
            if exceeds_limit:
                skipped_oversized += 1
            candidates.append(
                _CandidateFile(
                    resolved_path=resolved,
                    relative_path=rel_posix,
                    filename=resolved.name,
                    sub_folder=sub_folder,
                    ext=ext,
                    size_bytes=int(st.st_size),
                    override=ov or None,
                    exceeds_limit=exceeds_limit,
                    is_empty=(st.st_size == 0),
                )
            )
            seen_rel.add(rel_posix)
    else:
        def _walk(curr_dir: Path) -> None:
            nonlocal total_scanned, skipped_symlinks, skipped_sensitive, skipped_oversized, truncated
            if len(candidates) >= cap:
                truncated = True
                return
            try:
                with os.scandir(curr_dir) as it:
                    entries = sorted(
                        list(it),
                        key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
                    )
            except OSError:
                return

            for entry in entries:
                if len(candidates) >= cap:
                    truncated = True
                    return
                name = entry.name
                epath = Path(entry.path)
                try:
                    if entry.is_symlink():
                        skipped_symlinks += 1
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if not recursive:
                            continue
                        if _is_blocked_dir_name(name):
                            continue
                        sub_resolved = epath.resolve(strict=True)
                        if (
                            sub_resolved.is_relative_to(base_dir)
                            and sub_resolved.is_relative_to(jail_root.path)
                            and not _is_forbidden_system_path(sub_resolved)
                        ):
                            _walk(sub_resolved)
                        else:
                            skipped_symlinks += 1
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    if name.startswith(".") or is_sensitive_filename(name):
                        skipped_sensitive += 1
                        continue
                    resolved = epath.resolve(strict=True)
                    if (
                        not resolved.is_relative_to(base_dir)
                        or not resolved.is_relative_to(jail_root.path)
                        or _is_forbidden_system_path(resolved)
                    ):
                        skipped_symlinks += 1
                        continue
                    st = resolved.lstat()
                    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                        skipped_symlinks += 1
                        continue
                except OSError:
                    continue

                if resolved in seen_resolved:
                    continue

                total_scanned += 1
                ext = resolved.suffix.lower()
                if ext not in ALLOWED_UPLOAD_EXTENSIONS:
                    continue

                seen_resolved.add(resolved)
                rel_posix = resolved.relative_to(base_dir).as_posix()
                sub_folder = (
                    resolved.parent.relative_to(base_dir).as_posix()
                    if resolved.parent != base_dir
                    else ""
                )
                exceeds_limit = st.st_size > max_file_bytes
                if exceeds_limit:
                    skipped_oversized += 1
                candidates.append(
                    _CandidateFile(
                        resolved_path=resolved,
                        relative_path=rel_posix,
                        filename=name,
                        sub_folder=sub_folder,
                        ext=ext,
                        size_bytes=int(st.st_size),
                        exceeds_limit=exceeds_limit,
                        is_empty=(st.st_size == 0),
                    )
                )

        _walk(base_dir)
        candidates.sort(key=lambda c: c.relative_path.lower())

    return {
        "candidates": candidates,
        "total_scanned": total_scanned,
        "skipped_symlinks": skipped_symlinks,
        "skipped_sensitive": skipped_sensitive,
        "skipped_oversized": skipped_oversized,
        "truncated": truncated,
    }


def _classify_and_hash_candidates(
    candidates: List[_CandidateFile],
    *,
    project_id: str,
    branch: str,
    source_id: str,
    folder_mode: str,
    target_folder_path: str,
    default_doc_role: str,
    selected_groups: Sequence[str],
    strict_fixed_folders: bool,
    custom_folder_mappings: Optional[Dict[str, str]] = None,
) -> Tuple[List[_CandidateFile], Dict[str, Dict[str, Any]], int, int, int]:
    """Classify candidates, apply group filter, disambiguate doc_keys, and compare SHA-256."""
    group_filter = set(selected_groups or ())
    existing_hashes = _load_existing_active_hashes(project_id, branch, source_id)
    buckets = _empty_group_buckets()
    selected: List[_CandidateFile] = []
    used_keys: Set[str] = set()
    new_count = 0
    modified_count = 0
    unchanged_count = 0

    for cand in candidates:
        grp, role, folder, conf, rule = _resolve_target_route(
            rel_posix=cand.relative_path,
            filename=cand.filename,
            sub_folder=cand.sub_folder,
            folder_mode=folder_mode,
            target_folder_path=target_folder_path,
            default_doc_role=default_doc_role,
            override=cand.override,
            strict_fixed_folders=strict_fixed_folders,
            custom_folder_mappings=custom_folder_mappings,
        )
        cand.doc_group = grp
        cand.doc_role = role
        cand.folder_path = folder
        cand.confidence = conf
        cand.matched_rule = rule

        if group_filter and grp not in group_filter:
            continue

        explicit_key = (cand.override or {}).get("doc_key")
        d_key = derive_doc_key(cand.filename, explicit_doc_key=explicit_key)
        if not explicit_key and d_key in used_keys and "/" in cand.relative_path:
            rel_no_ext = str(Path(cand.relative_path).with_suffix("")).replace("/", "_")
            disambig = derive_doc_key(cand.filename, explicit_doc_key=rel_no_ext)[:128].strip("_-")
            if disambig:
                d_key = disambig
        used_keys.add(d_key)
        cand.doc_key = d_key

        sync_status = "new"
        if not cand.exceeds_limit and not cand.is_empty:
            if d_key in existing_hashes:
                if cand.size_bytes <= MAX_SAFE_FILE_BYTES:
                    sha = _sha256_file_nofollow(cand.resolved_path, MAX_SAFE_FILE_BYTES)
                    sync_status = (
                        "unchanged"
                        if (sha is not None and sha == existing_hashes[d_key])
                        else "modified"
                    )
                else:
                    sync_status = "modified"
        cand.sync_status = sync_status

        if sync_status == "unchanged":
            unchanged_count += 1
        elif sync_status == "modified":
            modified_count += 1
        else:
            new_count += 1

        bucket = buckets[grp]
        bucket["total_count"] += 1
        bucket[f"{sync_status}_count"] += 1
        if len(bucket["sample_files"]) < _MAX_GROUP_SAMPLE_FILES:
            bucket["sample_files"].append(
                {
                    "relative_path": cand.relative_path,
                    "filename": cand.filename,
                    "size_bytes": cand.size_bytes,
                    "doc_group": grp,
                    "suggested_doc_role": role,
                    "suggested_folder_path": folder,
                    "confidence": conf,
                    "matched_rule": rule,
                    "sync_status": sync_status,
                    "exceeds_limit": cand.exceeds_limit,
                    "is_empty": cand.is_empty,
                }
            )
        selected.append(cand)

    return selected, buckets, new_count, modified_count, unchanged_count


def _resolve_job_directory(
    *,
    project_id: str,
    root_id: str,
    rel_path: str,
    is_admin: bool,
) -> Tuple[WorkspaceRoot, Path, str, str, str]:
    """Validate jailed directory and return ``(eff_root, target_dir, db_root_id, canon_rel, jailed_rel)``."""
    eff_root, target_dir, canon_root_rel = resolve_project_safe_dir(
        project_id,
        root_id,
        rel_path,
        is_admin=is_admin,
        scope_kind="docs",
    )
    jailed_rel = target_dir.relative_to(eff_root.path).as_posix()
    jailed_rel_clean = "" if jailed_rel == "." else jailed_rel
    _validate_doc_rel_segments(jailed_rel_clean)

    if eff_root.root_id == "project":
        bound_root_id, _ = _project_docs_scope_prefix(project_id)
        db_root_id = bound_root_id or "primary"
    else:
        db_root_id = eff_root.root_id

    return eff_root, target_dir, db_root_id, canon_root_rel, jailed_rel_clean


def _resolve_target_params_for_caller(
    *,
    project_id: str,
    target_id: str,
    is_admin: bool,
) -> Dict[str, Any]:
    """Load saved target row and translate canonical root-relative path for caller."""
    target = tenant_manager.get_doc_build_target(target_id, project_id)
    if target is None:
        raise DocBuildTargetNotFoundError(
            f"Document build target '{target_id}' not found for project '{project_id}'"
        )
    if is_admin:
        exec_root_id = str(target.get("workspace_root_id") or "primary")
        exec_rel_path = str(target.get("workspace_rel_path") or "")
    else:
        _, scope_prefix = _project_docs_scope_prefix(project_id)
        jailed_rel, inside = _strip_project_docs_prefix(
            str(target.get("workspace_rel_path") or ""),
            scope_prefix,
        )
        if not inside:
            raise WorkspacePathError(
                "Saved target escapes bound project docs workspace",
                code="path_outside_root",
            )
        exec_root_id = "project"
        exec_rel_path = jailed_rel
    return {
        "target": target,
        "exec_root_id": exec_root_id,
        "exec_rel_path": exec_rel_path,
    }


# ---------------------------------------------------------------------------
# In-Memory Job Stream State
# ---------------------------------------------------------------------------


@dataclass
class _DocJobStreamState:
    job_id: str
    lock_key: Tuple[str, str]
    loop: asyncio.AbstractEventLoop
    next_seq: int = 1
    events: deque[Tuple[int, str, str]] = field(
        default_factory=lambda: deque(maxlen=_RING_BUFFER_MAX)
    )
    logs_tail: deque[Dict[str, Any]] = field(
        default_factory=lambda: deque(maxlen=_LOGS_TAIL_MAX)
    )
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    done_event: asyncio.Event = field(default_factory=asyncio.Event)
    subscribers: List[asyncio.Queue[Optional[Tuple[int, str, str]]]] = field(
        default_factory=list
    )
    terminal_emitted: bool = False
    redact_paths: List[str] = field(default_factory=list)
    scope_prefix: str = ""


# ---------------------------------------------------------------------------
# DocBuildRunner
# ---------------------------------------------------------------------------


class DocBuildRunner:
    """In-process async queue, lock coordinator, 5-phase doc builder, and SSE broker."""

    def __init__(self) -> None:
        self._state_lock = threading.Lock()
        self._jobs: Dict[str, _DocJobStreamState] = {}
        self._active_by_key: Dict[Tuple[str, str], str] = {}
        self._tasks: Set[asyncio.Task[Any]] = set()
        self._loop_semaphores: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, Tuple[int, asyncio.Semaphore]
        ] = weakref.WeakKeyDictionary()
        self._loop_key_locks: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, Dict[Tuple[str, str], asyncio.Lock]
        ] = weakref.WeakKeyDictionary()

    def _get_semaphore(self, loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
        limit = _get_max_concurrent_doc_builds()
        existing = self._loop_semaphores.get(loop)
        if existing is None or existing[0] != limit:
            sem = asyncio.Semaphore(limit)
            self._loop_semaphores[loop] = (limit, sem)
            return sem
        return existing[1]

    def _get_key_lock(
        self, loop: asyncio.AbstractEventLoop, key: Tuple[str, str]
    ) -> asyncio.Lock:
        locks = self._loop_key_locks.get(loop)
        if locks is None:
            locks = {}
            self._loop_key_locks[loop] = locks
        lock = locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            locks[key] = lock
        return lock

    def _emit_event(
        self,
        state: _DocJobStreamState,
        event_type: str,
        payload: Dict[str, Any],
    ) -> int:
        if state.terminal_emitted and event_type not in _TERMINAL_STATUSES:
            return state.next_seq - 1

        seq = state.next_seq
        state.next_seq += 1
        ts = int(time.time())

        enriched = dict(payload)
        enriched["job_id"] = state.job_id
        enriched["seq"] = seq
        enriched["ts"] = ts

        data_json = json.dumps(enriched, ensure_ascii=False, separators=(",", ":"))
        frame = (seq, event_type, data_json)
        state.events.append(frame)

        if event_type == "log":
            state.logs_tail.append(
                {
                    "seq": seq,
                    "ts": ts,
                    "level": enriched.get("level", "info"),
                    "message": enriched.get("message", ""),
                }
            )

        is_terminal = event_type in _TERMINAL_STATUSES
        if is_terminal:
            state.terminal_emitted = True

        for sub_q in list(state.subscribers):
            if sub_q.full():
                try:
                    sub_q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                sub_q.put_nowait(frame)
            except asyncio.QueueFull:
                pass
            if is_terminal:
                if sub_q.full():
                    try:
                        sub_q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    sub_q.put_nowait(None)
                except asyncio.QueueFull:
                    pass

        return seq

    def _emit_log(self, state: _DocJobStreamState, level: str, message: str) -> None:
        safe_msg = _mask_str(message, redact_paths=state.redact_paths, max_len=1000)
        self._emit_event(state, "log", {"level": level, "message": safe_msg})

    def _emit_phase(
        self,
        state: _DocJobStreamState,
        phase: str,
        progress_pct: int,
        label: Optional[str] = None,
    ) -> None:
        self._emit_event(
            state,
            "phase",
            {
                "phase": phase,
                "label": label or _PHASE_LABELS.get(phase, phase),
                "progress_pct": max(0, min(100, int(progress_pct))),
            },
        )

    def _emit_progress(
        self,
        state: _DocJobStreamState,
        *,
        phase: str,
        progress_pct: int,
        processed_files: int,
        total_files: int,
        current_file: Optional[str],
        start_mono: float,
        imported_count: int,
        updated_count: int,
        skipped_unchanged_count: int,
        error_count: int,
    ) -> None:
        pct = max(0, min(100, int(progress_pct)))
        elapsed = max(0.001, time.monotonic() - start_mono)
        files_per_sec = round(processed_files / elapsed, 2) if processed_files > 0 else 0.0
        remaining = max(0, total_files - processed_files)
        eta_seconds = (
            int(round(remaining / files_per_sec))
            if remaining > 0 and files_per_sec > 0
            else 0
        )
        safe_cur = (
            _sanitize_rel_file(current_file, redact_paths=state.redact_paths)
            if current_file
            else None
        )
        self._emit_event(
            state,
            "progress",
            {
                "phase": phase,
                "progress_pct": pct,
                "percent": pct,
                "processed_files": processed_files,
                "total_files": total_files,
                "current_file": safe_cur,
                "files_per_sec": files_per_sec,
                "eta_seconds": eta_seconds,
                "imported_count": imported_count,
                "updated_count": updated_count,
                "skipped_unchanged_count": skipped_unchanged_count,
                "error_count": error_count,
            },
        )

    def _logs_tail_json(self, state: _DocJobStreamState) -> str:
        return json.dumps(list(state.logs_tail), ensure_ascii=False, separators=(",", ":"))

    def _release_active_key(self, state: _DocJobStreamState) -> None:
        with self._state_lock:
            if self._active_by_key.get(state.lock_key) == state.job_id:
                self._active_by_key.pop(state.lock_key, None)

    def _check_cancel(self, state: _DocJobStreamState) -> None:
        if state.cancel_event.is_set():
            raise _DocBuildCancelledError("Cancelled by user")

    # -----------------------------------------------------------------------
    # Dry-Run Preview (INV-BLD-04)
    # -----------------------------------------------------------------------

    def dry_run_doc_build(
        self,
        *,
        project_id: str,
        root_id: str = "",
        rel_path: str = "",
        target_id: Optional[str] = None,
        branch: Optional[str] = None,
        source_id: Optional[str] = None,
        folder_mode: Optional[str] = None,
        target_folder_path: str = "/",
        default_doc_role: str = "general",
        selected_groups: Optional[Sequence[str]] = None,
        selected_files: Optional[Sequence[Any]] = None,
        recursive: bool = True,
        max_files: Optional[int] = None,
        is_admin: bool = False,
    ) -> Dict[str, Any]:
        """Fail-closed read-only scan grouped strictly by the 11 canonical taxonomy folders."""
        eff_project = str(project_id or "").strip()
        if not eff_project:
            raise ValueError("project_id is required")

        eff_target_id = str(target_id or "").strip() or None
        eff_root_id = str(root_id or "").strip()
        eff_rel_path = "" if rel_path is None else str(rel_path).strip()
        eff_branch_raw = branch
        eff_mode_raw = folder_mode
        eff_groups_raw = selected_groups
        eff_source = _normalize_source_id(source_id)
        eff_role = normalize_doc_role(default_doc_role, strict=True) if default_doc_role else "general"
        eff_target_folder = normalize_virtual_folder_path(target_folder_path or "/", strict=True)

        if eff_target_id:
            t_info = _resolve_target_params_for_caller(
                project_id=eff_project,
                target_id=eff_target_id,
                is_admin=is_admin,
            )
            saved = t_info["target"]
            if not eff_root_id:
                eff_root_id = t_info["exec_root_id"]
                eff_rel_path = t_info["exec_rel_path"]
            if eff_branch_raw is None or not str(eff_branch_raw).strip():
                eff_branch_raw = str(saved.get("branch") or "main")
            if eff_mode_raw is None or not str(eff_mode_raw).strip():
                eff_mode_raw = str(saved.get("folder_mode") or "taxonomy")
            if eff_groups_raw is None:
                eff_groups_raw = saved.get("selected_groups") or []

        eff_branch = str(eff_branch_raw or "main").strip() or "main"
        eff_mode = _normalize_folder_mode(eff_mode_raw)
        eff_groups = _normalize_selected_groups(eff_groups_raw)

        eff_root, base_dir, _db_root_id, canon_rel, jailed_rel = _resolve_job_directory(
            project_id=eff_project,
            root_id=eff_root_id,
            rel_path=eff_rel_path,
            is_admin=is_admin,
        )
        max_file_bytes, max_import_files, _max_total_bytes, max_total_mb = _get_import_limits()
        strict_fixed, folder_mapping = _get_project_doc_folder_settings(eff_project)

        eff_max_files = (
            get_default_preview_max_files()
            if max_files is None
            else max(1, min(get_max_scan_docs_cap(), int(max_files)))
        )
        scan = _scan_dir_candidates(
            jail_root=eff_root,
            base_dir=base_dir,
            selected_items=selected_files,
            recursive=recursive,
            max_scan_files=eff_max_files,
            max_file_bytes=max_file_bytes,
            strict_fixed_folders=strict_fixed,
        )
        selected, buckets, new_cnt, mod_cnt, unch_cnt = _classify_and_hash_candidates(
            scan["candidates"],
            project_id=eff_project,
            branch=eff_branch,
            source_id=eff_source,
            folder_mode=eff_mode,
            target_folder_path=eff_target_folder,
            default_doc_role=eff_role,
            selected_groups=eff_groups,
            strict_fixed_folders=strict_fixed,
            custom_folder_mappings=folder_mapping,
        )

        groups_out = [buckets[gid] for gid in FIXED_ROOT_FOLDER_IDS]
        sample_files = [
            {
                "relative_path": c.relative_path,
                "filename": c.filename,
                "size_bytes": c.size_bytes,
                "doc_group": c.doc_group,
                "suggested_doc_role": c.doc_role,
                "suggested_folder_path": c.folder_path,
                "confidence": c.confidence,
                "matched_rule": c.matched_rule,
                "sync_status": c.sync_status,
                "exceeds_limit": c.exceeds_limit,
                "is_empty": c.is_empty,
            }
            for c in selected[:_MAX_PREVIEW_SAMPLE_FILES]
        ]

        return {
            "status": "ok",
            "project_id": eff_project,
            "target_id": eff_target_id,
            "source_id": eff_source,
            "branch": eff_branch,
            "root_id": eff_root.root_id if not is_admin else _db_root_id,
            "rel_path": jailed_rel if not is_admin else canon_rel,
            "folder_mode": eff_mode,
            "selected_groups": eff_groups,
            "total_scanned": int(scan["total_scanned"]),
            "supported_count": len(selected),
            "new_count": new_cnt,
            "modified_count": mod_cnt,
            "unchanged_count": unch_cnt,
            "skipped_symlinks": int(scan["skipped_symlinks"]),
            "skipped_sensitive": int(scan["skipped_sensitive"]),
            "skipped_oversized": int(scan["skipped_oversized"]),
            "truncated": bool(scan["truncated"]),
            "total_bytes": sum(c.size_bytes for c in selected),
            "max_import_files": max_import_files,
            "max_total_mb": max_total_mb,
            "groups": groups_out,
            "sample_files": sample_files,
        }

    # -----------------------------------------------------------------------
    # Start / Submit Async Job
    # -----------------------------------------------------------------------

    async def start_doc_build_job(
        self,
        *,
        project_id: str,
        root_id: str = "",
        rel_path: str = "",
        target_id: Optional[str] = None,
        target_display_name: Optional[str] = None,
        source_id: Optional[str] = None,
        branch: Optional[str] = None,
        folder_mode: Optional[str] = None,
        target_folder_path: str = "/",
        default_doc_role: str = "general",
        selected_groups: Optional[Sequence[str]] = None,
        selected_files: Optional[Sequence[Any]] = None,
        items: Optional[Sequence[Any]] = None,
        initial_status: Optional[str] = None,
        recursive: bool = True,
        save_target: bool = True,
        is_admin: bool = False,
        actor_username: str = "system",
        actor_role: str = "system",
        actor_persona: str = "system",
    ) -> Dict[str, Any]:
        """Validate jailed path, acquire lock, persist job row, and launch 5-phase pipeline."""
        eff_project = str(project_id or "").strip()
        if not eff_project:
            raise ValueError("project_id is required")

        eff_target_id = str(target_id or "").strip() or None
        eff_root_id = str(root_id or "").strip()
        eff_rel_path = "" if rel_path is None else str(rel_path).strip()
        eff_source = _normalize_source_id(source_id)
        eff_branch_raw = branch
        eff_mode_raw = folder_mode
        eff_groups_raw = selected_groups
        saved_target_display: Optional[str] = None

        if eff_target_id:
            t_info = await asyncio.to_thread(
                _resolve_target_params_for_caller,
                project_id=eff_project,
                target_id=eff_target_id,
                is_admin=is_admin,
            )
            saved = t_info["target"]
            saved_target_display = str(saved.get("display_name") or "").strip() or None
            if not eff_root_id:
                eff_root_id = t_info["exec_root_id"]
                eff_rel_path = t_info["exec_rel_path"]
            if eff_branch_raw is None or not str(eff_branch_raw).strip():
                eff_branch_raw = str(saved.get("branch") or "main")
            if eff_mode_raw is None or not str(eff_mode_raw).strip():
                eff_mode_raw = str(saved.get("folder_mode") or "taxonomy")
            if eff_groups_raw is None:
                eff_groups_raw = saved.get("selected_groups") or []

        eff_branch = str(eff_branch_raw or "main").strip() or "main"
        eff_mode = _normalize_folder_mode(eff_mode_raw)
        eff_groups = _normalize_selected_groups(eff_groups_raw)
        eff_default_role = normalize_doc_role(default_doc_role, strict=True) if default_doc_role else "general"
        eff_target_folder = normalize_virtual_folder_path(target_folder_path or "/", strict=True)

        eff_init_status: Optional[str] = None
        if initial_status is not None and str(initial_status).strip():
            cand_status = str(initial_status).strip().lower()
            if cand_status not in ("draft", "active"):
                raise ValueError("initial_status must be 'draft' or 'active'")
            eff_init_status = cand_status

        # Validate per-file selection items early before acquiring DB row/lock.
        raw_selection = selected_files if selected_files is not None else items
        strict_fixed, folder_mapping = await asyncio.to_thread(
            _get_project_doc_folder_settings, eff_project
        )
        if raw_selection is not None:
            for entry in raw_selection:
                raw_item_rel, _ = _parse_item_override(
                    entry,
                    strict_fixed_folders=strict_fixed,
                )
                if not str(raw_item_rel or "").strip():
                    raise WorkspacePathError(
                        "Selected file relative_path is required",
                        code="invalid_path",
                    )

        # Fail closed (503 before 403) before inserting DB row or target!
        eff_root, target_dir, db_root_id, canon_root_rel, jailed_rel = await asyncio.to_thread(
            _resolve_job_directory,
            project_id=eff_project,
            root_id=eff_root_id,
            rel_path=eff_rel_path,
            is_admin=is_admin,
        )

        # Pre-validate any explicit file paths against jail before persisting job/target.
        if raw_selection is not None:
            for entry in raw_selection:
                raw_item_rel, _ = _parse_item_override(
                    entry,
                    strict_fixed_folders=strict_fixed,
                )
                await asyncio.to_thread(
                    _resolve_selected_doc_file,
                    target_dir,
                    _normalize_candidate_rel(raw_item_rel),
                    jail_root_path=eff_root.path,
                )

        loop = asyncio.get_running_loop()
        lock_key = (eff_project, eff_branch)
        key_lock = self._get_key_lock(loop, lock_key)

        async with key_lock:
            job_id = _new_job_id()
            job_row = await asyncio.to_thread(
                _insert_job_with_lock,
                job_id=job_id,
                project_id=eff_project,
                target_id=eff_target_id,
                source_id=eff_source,
                branch=eff_branch,
                root_id=db_root_id,
                rel_path=canon_root_rel,
                folder_mode=eff_mode,
                selected_groups=eff_groups,
                initial_status=eff_init_status,
                actor_username=str(actor_username or "system"),
                actor_role=str(actor_role or "system"),
                actor_persona=str(actor_persona or "system"),
            )

            # Save or update target AFTER lock succeeds so failed/409 calls don't mutate targets.
            if save_target:
                try:
                    resolved_target_id = eff_target_id
                    if not resolved_target_id:
                        existing_targets = await asyncio.to_thread(
                            tenant_manager.list_doc_build_targets, eff_project
                        )
                        for t in existing_targets:
                            if (
                                str(t.get("workspace_root_id") or "primary") == db_root_id
                                and str(t.get("workspace_rel_path") or "").strip("/") == canon_root_rel.strip("/")
                                and str(t.get("branch") or "main") == eff_branch
                            ):
                                resolved_target_id = str(t.get("target_id") or "")
                                saved_target_display = str(t.get("display_name") or "").strip() or None
                                break
                    disp_name = (
                        str(target_display_name or "").strip()
                        or saved_target_display
                        or (target_dir.name if canon_root_rel else "")
                        or eff_root.label
                        or "Documents"
                    )
                    upserted = await asyncio.to_thread(
                        tenant_manager.upsert_doc_build_target,
                        eff_project,
                        disp_name,
                        canon_root_rel or ".",
                        target_id=resolved_target_id or None,
                        workspace_root_id=db_root_id,
                        branch=eff_branch,
                        folder_mode=eff_mode,
                        selected_groups=eff_groups,
                        created_by=str(actor_username or "system"),
                    )
                    eff_target_id = str(upserted.get("target_id") or eff_target_id or "") or None
                    if eff_target_id:
                        job_row["target_id"] = eff_target_id
                        await asyncio.to_thread(
                            _update_job_fields,
                            job_id,
                            {"target_id": eff_target_id},
                        )
                except Exception as tgt_exc:
                    logger.warning(
                        "doc_build_runner: failed to save target for job %s: %s",
                        job_id,
                        tgt_exc,
                    )

            _, scope_prefix = _project_docs_scope_prefix(eff_project)
            redact_paths = [str(target_dir), str(eff_root.path)] + [
                str(r.path) for r in get_allowed_workspace_roots()
            ]
            state = _DocJobStreamState(
                job_id=job_id,
                lock_key=lock_key,
                loop=loop,
                redact_paths=redact_paths,
                scope_prefix=scope_prefix,
            )
            with self._state_lock:
                self._jobs[job_id] = state
                self._active_by_key[lock_key] = job_id

            self._emit_phase(state, "queued", 0)
            self._emit_log(
                state,
                "info",
                f"Queued document build ({eff_mode}) for {eff_project}:{eff_branch}",
            )

            task = loop.create_task(
                self._execute_job(
                    state=state,
                    project_id=eff_project,
                    target_id=eff_target_id,
                    source_id=eff_source,
                    branch=eff_branch,
                    exec_root_id=eff_root.root_id,
                    exec_rel_path=jailed_rel,
                    folder_mode=eff_mode,
                    target_folder_path=eff_target_folder,
                    default_doc_role=eff_default_role,
                    selected_groups=eff_groups,
                    selected_items=list(raw_selection) if raw_selection is not None else None,
                    initial_status=eff_init_status,
                    recursive=bool(recursive),
                    is_admin=is_admin,
                    actor_username=str(actor_username or "system"),
                    strict_fixed_folders=strict_fixed,
                    custom_folder_mappings=folder_mapping,
                ),
                name=f"doc-build-{job_id}",
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

        return redact_doc_job_for_caller(job_row, eff_project, is_admin=is_admin)

    submit_job = start_doc_build_job

    # -----------------------------------------------------------------------
    # Job Query, Cancellation, Recovery & SSE Streaming
    # -----------------------------------------------------------------------

    def get_job(
        self,
        job_id: str,
        *,
        project_id: Optional[str] = None,
        is_admin: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """Return full job metadata, or ``None`` if absent (or foreign when ``project_id`` given)."""
        _ensure_master_catalog()
        row = fetchone(
            f"SELECT {_JOB_COLUMNS_SELECT} FROM doc_build_jobs WHERE job_id = ?",
            (str(job_id or "").strip(),),
        )
        if row is None:
            return None
        formatted = _format_job_row(row, include_logs=True)
        if project_id is not None and formatted["project_id"] != str(project_id).strip():
            return None
        if not is_admin:
            return redact_doc_job_for_caller(
                formatted, formatted["project_id"], is_admin=False
            )
        return formatted

    def list_jobs(
        self,
        project_id: str,
        limit: int = 20,
        *,
        source_id: Optional[str] = None,
        status: Optional[str] = None,
        is_admin: bool = True,
    ) -> List[Dict[str, Any]]:
        """Return recent document build job summaries for ``project_id``."""
        _ensure_master_catalog()
        eff_project = str(project_id or "").strip()
        eff_limit = max(1, min(int(limit or 20), 100))
        clauses = ["project_id = ?"]
        params: List[Any] = [eff_project]
        if source_id and str(source_id).strip():
            clauses.append("source_id = ?")
            params.append(_normalize_source_id(source_id))
        if status and str(status).strip():
            clauses.append("status = ?")
            params.append(str(status).strip().lower())
        params.append(eff_limit)

        sql = (
            f"SELECT {_JOB_SUMMARY_COLUMNS_SELECT} FROM doc_build_jobs "
            f"WHERE {' AND '.join(clauses)} "
            f"ORDER BY created_at DESC LIMIT ?"
        )
        rows = fetchall(sql, tuple(params))
        out = [_format_job_row(r, include_logs=False) for r in rows]
        if not is_admin:
            out = [
                redact_doc_job_for_caller(j, eff_project, is_admin=False)
                for j in out
            ]
        return out

    async def cancel_job(
        self,
        job_id: str,
        *,
        project_id: Optional[str] = None,
        actor_username: str = "system",
        reason: str = "",
    ) -> Dict[str, Any]:
        """Request cooperative cancellation (or immediate cancel if still queued)."""
        row = await asyncio.to_thread(self.get_job, job_id)
        if row is None:
            raise DocBuildJobNotFoundError(f"Document build job not found: {job_id}")
        if project_id is not None and row["project_id"] != str(project_id).strip():
            raise DocBuildJobForbiddenError(
                f"Document build job '{job_id}' does not belong to project '{project_id}'"
            )

        cur_status = row["status"]
        if cur_status in _TERMINAL_STATUSES:
            raise DocBuildJobAlreadyTerminalError(
                f"Document build job '{job_id}' is already in terminal state '{cur_status}'"
            )

        now_sec = int(time.time())
        safe_reason = _mask_str(reason or f"cancelled_by:{actor_username}", max_len=500)

        with self._state_lock:
            state = self._jobs.get(job_id)

        if cur_status == "queued":
            updated = await asyncio.to_thread(
                _update_job_fields,
                job_id,
                {
                    "status": "cancelled",
                    "phase": "cancelled",
                    "cancel_requested_at": now_sec,
                    "cancel_requested_by": str(actor_username or ""),
                    "finished_at": now_sec,
                    "error_code": "cancelled",
                    "error_detail": safe_reason,
                    "logs_tail_json": self._logs_tail_json(state) if state is not None else "[]",
                },
                only_statuses=("queued",),
            )
            if updated == 1:
                if state is not None:
                    state.cancel_event.set()
                    self._emit_log(state, "warning", f"Document build cancelled while queued: {safe_reason}")
                    self._emit_event(
                        state,
                        "cancelled",
                        {
                            "status": "cancelled",
                            "duration_ms": 0,
                            "imported_count": int(row.get("imported_count") or 0),
                            "updated_count": int(row.get("updated_count") or 0),
                            "skipped_unchanged_count": int(row.get("skipped_unchanged_count") or 0),
                            "error_count": int(row.get("error_count") or 0),
                            "skipped_symlinks": int(row.get("skipped_symlinks") or 0),
                            "skipped_sensitive": int(row.get("skipped_sensitive") or 0),
                            "error_code": "cancelled",
                            "error_detail": safe_reason,
                        },
                    )
                    self._release_active_key(state)
                    state.done_event.set()
                return {"job_id": job_id, "status": "cancelled"}

        updated_running = await asyncio.to_thread(
            _update_job_fields,
            job_id,
            {
                "status": "cancelling",
                "cancel_requested_at": now_sec,
                "cancel_requested_by": str(actor_username or ""),
                "error_detail": safe_reason,
            },
            only_statuses=("queued", "running"),
        )
        if state is not None:
            state.cancel_event.set()
            if updated_running == 1:
                self._emit_log(state, "warning", f"Cancellation requested: {safe_reason}")

        latest = await asyncio.to_thread(self.get_job, job_id)
        latest_status = (latest or {}).get("status") or "cancelling"
        if (
            updated_running == 0
            and latest_status in _TERMINAL_STATUSES
            and latest_status != "cancelled"
        ):
            raise DocBuildJobAlreadyTerminalError(
                f"Document build job '{job_id}' is already in terminal state '{latest_status}'"
            )
        return {
            "job_id": job_id,
            "status": "cancelled" if latest_status == "cancelled" else "cancelling",
        }

    async def stream_job_events(
        self,
        job_id: str,
        *,
        last_event_id: int = 0,
        is_admin: bool = False,
    ) -> AsyncIterator[str]:
        """Yield SSE frames with ``Last-Event-ID`` replay and 15s ``: keepalive`` heartbeats."""
        cursor_seq = max(0, int(last_event_id or 0))
        loop = asyncio.get_running_loop()

        def _strip_prefix(val: str, prefix: str) -> str:
            if not val or not prefix:
                return val
            clean_pref = str(prefix).replace("\\", "/").strip().strip("/")
            if not clean_pref:
                return val
            return val.replace(clean_pref + "/", "").replace(clean_pref, "")

        with self._state_lock:
            state = self._jobs.get(job_id)

        if state is None or state.loop is not loop:
            row = await asyncio.to_thread(self.get_job, job_id)
            if row is None:
                return
            replay_scope_prefix = (
                ""
                if is_admin
                else _project_docs_scope_prefix(str(row.get("project_id") or ""))[1]
            )
            synth_seq = cursor_seq
            if cursor_seq == 0:
                for log_entry in (row.get("logs_tail") or []):
                    if not isinstance(log_entry, dict):
                        continue
                    l_seq = int(log_entry.get("seq") or (synth_seq + 1))
                    synth_seq = max(synth_seq, l_seq)
                    payload = {
                        "job_id": job_id,
                        "seq": l_seq,
                        "ts": int(log_entry.get("ts") or row.get("updated_at") or time.time()),
                        "level": log_entry.get("level", "info"),
                        "message": _strip_prefix(
                            _mask_str(log_entry.get("message", "")),
                            replay_scope_prefix,
                        ),
                    }
                    yield _format_sse_frame(l_seq, "log", json.dumps(payload, ensure_ascii=False))

                synth_seq += 1
                sum_payload = {
                    "job_id": job_id,
                    "seq": synth_seq,
                    "ts": int(row.get("updated_at") or time.time()),
                    "target_id": row.get("target_id"),
                    "total_files": int(row.get("total_files") or 0),
                    "processed_files": int(row.get("processed_files") or 0),
                    "imported_count": int(row.get("imported_count") or 0),
                    "updated_count": int(row.get("updated_count") or 0),
                    "skipped_unchanged_count": int(row.get("skipped_unchanged_count") or 0),
                    "error_count": int(row.get("error_count") or 0),
                    "skipped_symlinks": int(row.get("skipped_symlinks") or 0),
                    "skipped_sensitive": int(row.get("skipped_sensitive") or 0),
                    "folders_created": row.get("folders_created") or [],
                    "group_summary": row.get("group_summary") or {},
                }
                yield _format_sse_frame(synth_seq, "summary", json.dumps(sum_payload, ensure_ascii=False))

            status = row["status"]
            if status in _TERMINAL_STATUSES:
                synth_seq += 1
                started = row.get("started_at") or row.get("created_at") or 0
                finished = row.get("finished_at") or row.get("updated_at") or started
                dur_ms = max(0, int((int(finished) - int(started)) * 1000))
                safe_replay_err = (
                    _strip_prefix(_mask_str(row.get("error_detail")), replay_scope_prefix)
                    if row.get("error_detail")
                    else None
                )
                if status == "failed":
                    err_payload = {
                        "job_id": job_id,
                        "seq": synth_seq,
                        "ts": int(finished or time.time()),
                        "error_code": row.get("error_code"),
                        "error_detail": safe_replay_err,
                    }
                    yield _format_sse_frame(synth_seq, "error", json.dumps(err_payload, ensure_ascii=False))
                    synth_seq += 1
                term_payload = {
                    "job_id": job_id,
                    "seq": synth_seq,
                    "ts": int(finished or time.time()),
                    "status": status,
                    "target_id": row.get("target_id"),
                    "duration_ms": dur_ms,
                    "imported_count": int(row.get("imported_count") or 0),
                    "updated_count": int(row.get("updated_count") or 0),
                    "skipped_unchanged_count": int(row.get("skipped_unchanged_count") or 0),
                    "error_count": int(row.get("error_count") or 0),
                    "skipped_symlinks": int(row.get("skipped_symlinks") or 0),
                    "skipped_sensitive": int(row.get("skipped_sensitive") or 0),
                    "folders_created": row.get("folders_created") or [],
                    "group_summary": row.get("group_summary") or {},
                    "error_code": row.get("error_code"),
                    "error_detail": safe_replay_err,
                }
                yield _format_sse_frame(synth_seq, status, json.dumps(term_payload, ensure_ascii=False))
            return

        sub_q: asyncio.Queue[Optional[Tuple[int, str, str]]] = asyncio.Queue(
            maxsize=_SUBSCRIBER_QUEUE_MAX
        )
        replay = [item for item in state.events if item[0] > cursor_seq]
        already_done = state.terminal_emitted
        if not already_done:
            state.subscribers.append(sub_q)

        last_yielded_seq = cursor_seq
        try:
            for seq, evt_type, data_json in replay:
                last_yielded_seq = seq
                yield _format_sse_frame(seq, evt_type, data_json)
                if evt_type in _TERMINAL_STATUSES:
                    return

            if already_done:
                if not replay:
                    latest_buf_seq = state.events[-1][0] if state.events else 0
                    if latest_buf_seq > 0 and cursor_seq >= latest_buf_seq:
                        return
                    row = await asyncio.to_thread(self.get_job, job_id)
                    if row is not None and row["status"] in _TERMINAL_STATUSES:
                        replay_scope_prefix = (
                            ""
                            if is_admin
                            else (
                                state.scope_prefix
                                or _project_docs_scope_prefix(str(row.get("project_id") or ""))[1]
                            )
                        )
                        safe_fallback_err = (
                            _strip_prefix(_mask_str(row.get("error_detail")), replay_scope_prefix)
                            if row.get("error_detail")
                            else None
                        )
                        synth_seq = max(last_yielded_seq + 1, state.next_seq)
                        term_payload = {
                            "job_id": job_id,
                            "seq": synth_seq,
                            "ts": int(row.get("finished_at") or time.time()),
                            "status": row["status"],
                            "target_id": row.get("target_id"),
                            "duration_ms": 0,
                            "imported_count": int(row.get("imported_count") or 0),
                            "updated_count": int(row.get("updated_count") or 0),
                            "skipped_unchanged_count": int(row.get("skipped_unchanged_count") or 0),
                            "error_count": int(row.get("error_count") or 0),
                            "skipped_symlinks": int(row.get("skipped_symlinks") or 0),
                            "skipped_sensitive": int(row.get("skipped_sensitive") or 0),
                            "folders_created": row.get("folders_created") or [],
                            "group_summary": row.get("group_summary") or {},
                            "error_code": row.get("error_code"),
                            "error_detail": safe_fallback_err,
                        }
                        yield _format_sse_frame(
                            synth_seq, row["status"], json.dumps(term_payload, ensure_ascii=False)
                        )
                return

            while True:
                try:
                    item = await asyncio.wait_for(sub_q.get(), timeout=_SSE_KEEPALIVE_SEC)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    return
                seq, evt_type, data_json = item
                if seq <= last_yielded_seq:
                    continue
                last_yielded_seq = seq
                yield _format_sse_frame(seq, evt_type, data_json)
                if evt_type in _TERMINAL_STATUSES:
                    return
        finally:
            if sub_q in state.subscribers:
                state.subscribers.remove(sub_q)

    subscribe = stream_job_events

    def recover_stale_doc_build_jobs(self) -> int:
        """Mark leftover ``queued`` / ``running`` / ``cancelling`` jobs as failed on startup."""
        _ensure_master_catalog()
        now_sec = int(time.time())
        with atomic_txn():
            count = execute_rowcount(
                """
                UPDATE doc_build_jobs
                SET status = 'failed',
                    phase = 'failed',
                    error_code = 'server_restarted',
                    error_detail = 'server_restarted',
                    finished_at = ?,
                    updated_at = ?
                WHERE status IN ('queued', 'running', 'cancelling')
                """,
                (now_sec, now_sec),
            )
        if count:
            with self._state_lock:
                self._active_by_key.clear()
            logger.warning(
                "doc_build_runner: recovered %d stale document build job(s) after restart",
                count,
            )
        return int(count)

    async def wait_for_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Wait for an in-process job to reach terminal state and return its final DB row."""
        with self._state_lock:
            state = self._jobs.get(job_id)
        if state is not None and state.loop is asyncio.get_running_loop():
            await state.done_event.wait()
        return await asyncio.to_thread(self.get_job, job_id)

    # -----------------------------------------------------------------------
    # 5-Phase Async Pipeline Execution
    # -----------------------------------------------------------------------

    async def _finalize_terminal(
        self,
        state: _DocJobStreamState,
        *,
        status: str,
        start_mono: float,
        target_id: Optional[str],
        total_files: int,
        processed_files: int,
        imported_count: int,
        updated_count: int,
        skipped_unchanged_count: int,
        error_count: int,
        skipped_symlinks: int,
        skipped_sensitive: int,
        folders_created: Sequence[str],
        group_summary: Dict[str, Any],
        error_code: Optional[str] = None,
        error_detail: Optional[str] = None,
    ) -> None:
        now_sec = int(time.time())
        duration_ms = max(0, int((time.monotonic() - start_mono) * 1000))
        safe_detail = (
            _mask_str(error_detail, redact_paths=state.redact_paths, max_len=1000)
            if error_detail
            else None
        )
        folders_list = sorted(set(str(f) for f in (folders_created or ()) if f))
        folders_json = json.dumps(folders_list, ensure_ascii=False, separators=(",", ":"))
        summary_json = json.dumps(group_summary, ensure_ascii=False, separators=(",", ":"))

        fields: Dict[str, Any] = {
            "status": status,
            "phase": status,
            "total_files": total_files,
            "processed_files": processed_files,
            "current_file": None,
            "imported_count": imported_count,
            "updated_count": updated_count,
            "skipped_unchanged_count": skipped_unchanged_count,
            "error_count": error_count,
            "skipped_symlinks": skipped_symlinks,
            "skipped_sensitive": skipped_sensitive,
            "folders_created_json": folders_json,
            "group_summary_json": summary_json,
            "error_code": error_code,
            "error_detail": safe_detail,
            "logs_tail_json": self._logs_tail_json(state),
            "finished_at": now_sec,
        }
        if status == "done":
            fields["progress_pct"] = 100

        await asyncio.to_thread(_update_job_fields, state.job_id, fields)

        summary_payload = {
            "status": status,
            "target_id": target_id,
            "duration_ms": duration_ms,
            "total_files": total_files,
            "processed_files": processed_files,
            "imported_count": imported_count,
            "updated_count": updated_count,
            "skipped_unchanged_count": skipped_unchanged_count,
            "error_count": error_count,
            "skipped_symlinks": skipped_symlinks,
            "skipped_sensitive": skipped_sensitive,
            "folders_created": folders_list,
            "group_summary": group_summary,
        }
        self._emit_event(state, "summary", summary_payload)
        self._emit_phase(state, status, 100 if status == "done" else 0)

        if status == "done":
            self._emit_log(
                state,
                "info",
                f"Document build finished in {duration_ms}ms: "
                f"{imported_count} imported, {updated_count} updated, "
                f"{skipped_unchanged_count} unchanged, {error_count} errors",
            )
        elif status == "cancelled":
            self._emit_log(state, "warning", f"Document build cancelled: {safe_detail or 'cancelled'}")
        else:
            self._emit_event(
                state,
                "error",
                {
                    "error_code": error_code or "doc_build_failed",
                    "error_detail": safe_detail or "error",
                },
            )
            self._emit_log(
                state,
                "error",
                f"Document build failed ({error_code}): {safe_detail or 'error'}",
            )

        term_payload = dict(summary_payload)
        term_payload["error_code"] = error_code
        term_payload["error_detail"] = safe_detail
        self._emit_event(state, status, term_payload)

    async def _execute_job(
        self,
        *,
        state: _DocJobStreamState,
        project_id: str,
        target_id: Optional[str],
        source_id: str,
        branch: str,
        exec_root_id: str,
        exec_rel_path: str,
        folder_mode: str,
        target_folder_path: str,
        default_doc_role: str,
        selected_groups: Sequence[str],
        selected_items: Optional[Sequence[Any]],
        initial_status: Optional[str],
        recursive: bool,
        is_admin: bool,
        actor_username: str,
        strict_fixed_folders: bool,
        custom_folder_mappings: Optional[Dict[str, str]] = None,
    ) -> None:
        start_mono = time.monotonic()
        total_files = 0
        processed_files = 0
        imported_count = 0
        updated_count = 0
        skipped_unchanged_count = 0
        error_count = 0
        skipped_symlinks = 0
        skipped_sensitive = 0
        folders_created: List[str] = []
        target_folders: Set[str] = set()
        buckets = _empty_group_buckets()

        sem = self._get_semaphore(state.loop)
        try:
            async with sem:
                if state.cancel_event.is_set():
                    if not state.terminal_emitted:
                        await self._finalize_terminal(
                            state,
                            status="cancelled",
                            start_mono=start_mono,
                            target_id=target_id,
                            total_files=0,
                            processed_files=0,
                            imported_count=0,
                            updated_count=0,
                            skipped_unchanged_count=0,
                            error_count=0,
                            skipped_symlinks=0,
                            skipped_sensitive=0,
                            folders_created=(),
                            group_summary=_compact_group_summary(buckets),
                            error_code="cancelled",
                            error_detail="cancelled_while_queued",
                        )
                    return

                started_sec = int(time.time())
                await asyncio.to_thread(
                    _update_job_fields,
                    state.job_id,
                    {
                        "status": "running",
                        "phase": "scanning",
                        "progress_pct": 2,
                        "started_at": started_sec,
                    },
                    only_statuses=("queued",),
                )

                # -----------------------------------------------------------
                # Phase 1: scanning (0% -> 15%)
                # -----------------------------------------------------------
                self._check_cancel(state)
                self._emit_phase(state, "scanning", 2)
                eff_root, base_dir, _db_root_id, _canon_rel, _jailed_rel = await asyncio.to_thread(
                    _resolve_job_directory,
                    project_id=project_id,
                    root_id=exec_root_id,
                    rel_path=exec_rel_path,
                    is_admin=is_admin,
                )
                state.redact_paths = [str(base_dir), str(eff_root.path)] + [
                    str(r.path) for r in get_allowed_workspace_roots()
                ]

                max_file_bytes, max_import_files, max_total_bytes, max_total_mb = _get_import_limits()
                total_budget_label = f"{max_total_mb:g} MB"
                file_timeout_sec = get_doc_build_file_timeout_seconds()
                timeout_label = (
                    f"{int(file_timeout_sec)}s"
                    if float(file_timeout_sec).is_integer()
                    else f"{file_timeout_sec:g}s"
                )

                scan = await asyncio.to_thread(
                    _scan_dir_candidates,
                    jail_root=eff_root,
                    base_dir=base_dir,
                    selected_items=selected_items,
                    recursive=recursive,
                    max_scan_files=max(max_import_files, get_max_scan_docs_cap()),
                    max_file_bytes=max_file_bytes,
                    strict_fixed_folders=strict_fixed_folders,
                )
                raw_candidates: List[_CandidateFile] = list(scan["candidates"])
                skipped_symlinks = int(scan["skipped_symlinks"])
                skipped_sensitive = int(scan["skipped_sensitive"])

                self._emit_log(
                    state,
                    "info",
                    f"Scanned {scan['total_scanned']} files ({len(raw_candidates)} supported, "
                    f"skipped {skipped_symlinks} symlinks, {skipped_sensitive} sensitive)",
                )
                self._emit_progress(
                    state,
                    phase="scanning",
                    progress_pct=15,
                    processed_files=0,
                    total_files=len(raw_candidates),
                    current_file=None,
                    start_mono=start_mono,
                    imported_count=0,
                    updated_count=0,
                    skipped_unchanged_count=0,
                    error_count=0,
                )

                # -----------------------------------------------------------
                # Phase 2: classifying (15% -> 30%)
                # -----------------------------------------------------------
                self._check_cancel(state)
                self._emit_phase(state, "classifying", 15)
                await asyncio.to_thread(
                    _update_job_fields,
                    state.job_id,
                    {
                        "phase": "classifying",
                        "progress_pct": 15,
                        "skipped_symlinks": skipped_symlinks,
                        "skipped_sensitive": skipped_sensitive,
                        "logs_tail_json": self._logs_tail_json(state),
                    },
                    only_statuses=("running", "cancelling"),
                )

                selected, buckets, new_cnt, mod_cnt, unch_cnt = await asyncio.to_thread(
                    _classify_and_hash_candidates,
                    raw_candidates,
                    project_id=project_id,
                    branch=branch,
                    source_id=source_id,
                    folder_mode=folder_mode,
                    target_folder_path=target_folder_path,
                    default_doc_role=default_doc_role,
                    selected_groups=selected_groups,
                    strict_fixed_folders=strict_fixed_folders,
                    custom_folder_mappings=custom_folder_mappings,
                )

                if len(selected) > max_import_files:
                    raise ValueError(
                        f"Selected document count ({len(selected)}) exceeds PB_MAX_IMPORT_FILES ({max_import_files})"
                    )

                total_files = len(selected)
                group_summary = _compact_group_summary(buckets)
                await asyncio.to_thread(
                    _update_job_fields,
                    state.job_id,
                    {
                        "phase": "classifying",
                        "progress_pct": 30,
                        "total_files": total_files,
                        "group_summary_json": json.dumps(
                            group_summary, ensure_ascii=False, separators=(",", ":")
                        ),
                        "logs_tail_json": self._logs_tail_json(state),
                    },
                    only_statuses=("running", "cancelling"),
                )
                self._emit_log(
                    state,
                    "info",
                    f"Classified {total_files} document(s): "
                    f"{new_cnt} new, {mod_cnt} modified, {unch_cnt} unchanged",
                )
                self._emit_progress(
                    state,
                    phase="classifying",
                    progress_pct=30,
                    processed_files=0,
                    total_files=total_files,
                    current_file=None,
                    start_mono=start_mono,
                    imported_count=0,
                    updated_count=0,
                    skipped_unchanged_count=0,
                    error_count=0,
                )

                # -----------------------------------------------------------
                # Phase 3: parsing (30% -> 60%) — O_NOFOLLOW bounded reads
                # -----------------------------------------------------------
                self._check_cancel(state)
                self._emit_phase(state, "parsing", 30)
                await asyncio.to_thread(
                    _update_job_fields,
                    state.job_id,
                    {"phase": "parsing", "progress_pct": 30},
                    only_statuses=("running", "cancelling"),
                )

                payloads: List[Tuple[_CandidateFile, Optional[bytes], Optional[str]]] = []
                total_bytes = 0

                for p_idx, cand in enumerate(selected, start=1):
                    self._check_cancel(state)
                    read_error: Optional[str] = None
                    data_bytes: Optional[bytes] = None
                    if cand.exceeds_limit:
                        read_error = f"File exceeds per-file limit: '{cand.filename}'"
                    elif cand.is_empty:
                        read_error = f"Empty file skipped: '{cand.filename}'"
                    elif cand.sync_status == "unchanged":
                        data_bytes = None
                    else:
                        remaining_budget = max_total_bytes - total_bytes
                        try:
                            data_bytes = await asyncio.wait_for(
                                asyncio.to_thread(
                                    _read_file_bytes_nofollow,
                                    cand.resolved_path,
                                    max_file_bytes,
                                    total_budget_remaining=remaining_budget,
                                    total_budget_label=total_budget_label,
                                ),
                                timeout=file_timeout_sec,
                            )
                            total_bytes += len(data_bytes)
                        except (asyncio.TimeoutError, TimeoutError):
                            read_error = (
                                f"failed (timeout): reading '{cand.filename}' exceeded "
                                f"{timeout_label} limit"
                            )
                        except WorkspacePathError as wp_exc:
                            if wp_exc.code == "symlink_escape_blocked":
                                skipped_symlinks += 1
                            read_error = _mask_str(wp_exc, redact_paths=state.redact_paths, max_len=240)
                        except Exception as r_exc:
                            read_error = _mask_str(r_exc, redact_paths=state.redact_paths, max_len=240)

                    payloads.append((cand, data_bytes, read_error))
                    pct = 30 + int(30 * (p_idx / max(1, total_files)))
                    self._emit_progress(
                        state,
                        phase="parsing",
                        progress_pct=min(60, pct),
                        processed_files=p_idx,
                        total_files=total_files,
                        current_file=cand.relative_path,
                        start_mono=start_mono,
                        imported_count=0,
                        updated_count=0,
                        skipped_unchanged_count=0,
                        error_count=0,
                    )

                if total_files == 0:
                    self._emit_log(state, "info", "No matching supported documents found to index")

                # -----------------------------------------------------------
                # Phase 4: indexing (60% -> 98%) — idempotent SHA-256 sync
                # -----------------------------------------------------------
                self._check_cancel(state)
                self._emit_phase(state, "indexing", 60)
                await asyncio.to_thread(
                    _update_job_fields,
                    state.job_id,
                    {"phase": "indexing", "progress_pct": 60},
                    only_statuses=("running", "cancelling"),
                )

                prior_doc_keys = await asyncio.to_thread(
                    _load_existing_doc_keys,
                    project_id,
                    branch,
                    source_id,
                )
                doc_scope = "project_shared" if source_id == _SHARED_SOURCE_ID else "source"

                for idx, (cand, data_bytes, read_error) in enumerate(payloads, start=1):
                    self._check_cancel(state)
                    processed_files = idx
                    file_status = "error"
                    file_version: Optional[str] = None
                    file_err: Optional[str] = None

                    if read_error is not None:
                        error_count += 1
                        file_err = read_error
                        if read_error.startswith("failed (timeout)"):
                            file_status = "failed (timeout)"
                        buckets[cand.doc_group]["error_count"] += 1
                        self._emit_log(
                            state,
                            "warning",
                            f"Skipped '{cand.relative_path}': {read_error}",
                        )
                    elif cand.sync_status == "unchanged" and data_bytes is None:
                        skipped_unchanged_count += 1
                        file_status = "unchanged"
                        if cand.folder_path and cand.folder_path != "/":
                            target_folders.add(cand.folder_path)
                    else:
                        override: Dict[str, Any] = {
                            "doc_key": cand.doc_key,
                            "doc_role": cand.doc_role,
                            "folder_path": cand.folder_path,
                        }
                        if cand.override and cand.override.get("title"):
                            override["title"] = cand.override["title"]
                        try:
                            batch_res = await asyncio.wait_for(
                                upload_batch_documents(
                                    files=[(cand.filename, data_bytes or b"")],
                                    project_id=project_id,
                                    branch=branch,
                                    source_id=source_id,
                                    scope=doc_scope,
                                    doc_role=cand.doc_role,
                                    folder_path=cand.folder_path,
                                    initial_status=initial_status,
                                    actor_username=actor_username,
                                    auth_method="doc_build",
                                    relative_paths=[cand.relative_path],
                                    preserve_subfolders=(folder_mode == "preserve"),
                                    folder_mode=folder_mode,
                                    file_overrides=[override],
                                    custom_folder_mappings=custom_folder_mappings,
                                ),
                                timeout=file_timeout_sec,
                            )
                            uploaded_list = list(batch_res.get("uploaded") or [])
                            skipped_list = list(batch_res.get("skipped_unchanged") or [])
                            err_list = list(batch_res.get("errors") or [])

                            if uploaded_list:
                                item = uploaded_list[0]
                                file_version = str(item.get("doc_version") or item.get("version") or "")
                                eff_dk = str(item.get("doc_key") or cand.doc_key)
                                is_update = bool(eff_dk and eff_dk in prior_doc_keys)
                                prior_doc_keys.add(eff_dk)
                                if is_update:
                                    updated_count += 1
                                    file_status = "updated"
                                    buckets[cand.doc_group]["updated_count"] += 1
                                else:
                                    imported_count += 1
                                    file_status = "imported"
                                    buckets[cand.doc_group]["imported_count"] += 1
                                fp = str(item.get("folder_path") or cand.folder_path)
                                if fp and fp != "/":
                                    target_folders.add(fp)
                                self._emit_log(
                                    state,
                                    "info",
                                    f"Indexed ({file_status}): {cand.relative_path} -> {fp}",
                                )
                            elif skipped_list:
                                item = skipped_list[0]
                                file_version = str(item.get("version") or "")
                                skipped_unchanged_count += 1
                                file_status = "unchanged"
                                fp = str(item.get("folder_path") or cand.folder_path)
                                if fp and fp != "/":
                                    target_folders.add(fp)
                            elif err_list:
                                error_count += 1
                                raw_e = err_list[0].get("error") if isinstance(err_list[0], dict) else err_list[0]
                                file_err = _mask_str(raw_e, redact_paths=state.redact_paths, max_len=240)
                                buckets[cand.doc_group]["error_count"] += 1
                                self._emit_log(
                                    state,
                                    "warning",
                                    f"Error indexing '{cand.relative_path}': {file_err}",
                                )
                            else:
                                error_count += 1
                                file_err = "No document output produced"
                                buckets[cand.doc_group]["error_count"] += 1
                        except _DocBuildCancelledError:
                            raise
                        except (asyncio.TimeoutError, TimeoutError):
                            error_count += 1
                            file_status = "failed (timeout)"
                            file_err = (
                                f"failed (timeout): document extraction/ingestion exceeded "
                                f"{timeout_label} limit for '{cand.filename}'"
                            )
                            buckets[cand.doc_group]["error_count"] += 1
                            self._emit_log(
                                state,
                                "warning",
                                f"Timed out indexing '{cand.relative_path}' after {timeout_label}; "
                                "skipping file and continuing build",
                            )
                        except Exception as idx_exc:
                            error_count += 1
                            file_err = _mask_str(idx_exc, redact_paths=state.redact_paths, max_len=240)
                            buckets[cand.doc_group]["error_count"] += 1
                            self._emit_log(
                                state,
                                "warning",
                                f"Error indexing '{cand.relative_path}': {file_err}",
                            )

                    self._emit_event(
                        state,
                        "file_done",
                        {
                            "relative_path": _sanitize_rel_file(cand.relative_path, redact_paths=state.redact_paths),
                            "filename": cand.filename,
                            "doc_key": cand.doc_key,
                            "version": file_version,
                            "status": file_status,
                            "doc_group": cand.doc_group,
                            "doc_role": cand.doc_role,
                            "folder_path": cand.folder_path,
                            "error": file_err,
                        },
                    )
                    pct = 60 + int(35 * (idx / max(1, total_files)))
                    self._emit_progress(
                        state,
                        phase="indexing",
                        progress_pct=min(95, pct),
                        processed_files=processed_files,
                        total_files=total_files,
                        current_file=cand.relative_path,
                        start_mono=start_mono,
                        imported_count=imported_count,
                        updated_count=updated_count,
                        skipped_unchanged_count=skipped_unchanged_count,
                        error_count=error_count,
                    )

                # Ensure virtual folder chains exist for all synced folders.
                for fp in sorted(target_folders):
                    try:
                        created = await asyncio.to_thread(
                            ensure_virtual_folder_chain,
                            project_id,
                            fp,
                            source_id=source_id,
                            branch=branch,
                            created_by=actor_username,
                        )
                        folders_created.extend(created)
                    except Exception as fld_exc:
                        self._emit_log(
                            state,
                            "warning",
                            f"Folder chain sync skipped for '{fp}': "
                            f"{_mask_str(fld_exc, redact_paths=state.redact_paths, max_len=200)}",
                        )
                folders_created = sorted(set(folders_created))
                group_summary = _compact_group_summary(buckets)

                # Update saved target sync stats on done (INV-BLD-02).
                if target_id:
                    now_ms = int(time.time() * 1000)
                    synced_file_count = imported_count + updated_count + skipped_unchanged_count
                    target_summary = {
                        "job_id": state.job_id,
                        "imported_count": imported_count,
                        "updated_count": updated_count,
                        "skipped_unchanged_count": skipped_unchanged_count,
                        "error_count": error_count,
                        "skipped_symlinks": skipped_symlinks,
                        "skipped_sensitive": skipped_sensitive,
                        "folders_created": folders_created,
                        "group_summary": group_summary,
                    }
                    try:
                        await asyncio.to_thread(
                            tenant_manager.update_doc_build_target_sync_stats,
                            target_id,
                            project_id,
                            last_synced_at=now_ms,
                            last_file_count=synced_file_count,
                            last_summary=target_summary,
                        )
                    except Exception as stat_exc:
                        self._emit_log(
                            state,
                            "warning",
                            f"Saved target stats update skipped: "
                            f"{_mask_str(stat_exc, redact_paths=state.redact_paths, max_len=200)}",
                        )

                await self._finalize_terminal(
                    state,
                    status="done",
                    start_mono=start_mono,
                    target_id=target_id,
                    total_files=total_files,
                    processed_files=processed_files,
                    imported_count=imported_count,
                    updated_count=updated_count,
                    skipped_unchanged_count=skipped_unchanged_count,
                    error_count=error_count,
                    skipped_symlinks=skipped_symlinks,
                    skipped_sensitive=skipped_sensitive,
                    folders_created=folders_created,
                    group_summary=group_summary,
                )
        except _DocBuildCancelledError:
            await self._finalize_terminal(
                state,
                status="cancelled",
                start_mono=start_mono,
                target_id=target_id,
                total_files=total_files,
                processed_files=processed_files,
                imported_count=imported_count,
                updated_count=updated_count,
                skipped_unchanged_count=skipped_unchanged_count,
                error_count=error_count,
                skipped_symlinks=skipped_symlinks,
                skipped_sensitive=skipped_sensitive,
                folders_created=folders_created,
                group_summary=_compact_group_summary(buckets),
                error_code="cancelled",
                error_detail="cancelled_by_request",
            )
        except WorkspaceRootUnconfiguredError as exc:
            await self._finalize_terminal(
                state,
                status="failed",
                start_mono=start_mono,
                target_id=target_id,
                total_files=total_files,
                processed_files=processed_files,
                imported_count=imported_count,
                updated_count=updated_count,
                skipped_unchanged_count=skipped_unchanged_count,
                error_count=error_count,
                skipped_symlinks=skipped_symlinks,
                skipped_sensitive=skipped_sensitive,
                folders_created=folders_created,
                group_summary=_compact_group_summary(buckets),
                error_code="workspace_root_unconfigured",
                error_detail=str(exc),
            )
        except (ProjectWorkspaceNotBoundError, WorkspacePathError) as exc:
            await self._finalize_terminal(
                state,
                status="failed",
                start_mono=start_mono,
                target_id=target_id,
                total_files=total_files,
                processed_files=processed_files,
                imported_count=imported_count,
                updated_count=updated_count,
                skipped_unchanged_count=skipped_unchanged_count,
                error_count=error_count,
                skipped_symlinks=skipped_symlinks,
                skipped_sensitive=skipped_sensitive,
                folders_created=folders_created,
                group_summary=_compact_group_summary(buckets),
                error_code=exc.code,
                error_detail=str(exc),
            )
        except Exception as exc:
            logger.exception("doc_build_runner: job %s failed", state.job_id)
            await self._finalize_terminal(
                state,
                status="failed",
                start_mono=start_mono,
                target_id=target_id,
                total_files=total_files,
                processed_files=processed_files,
                imported_count=imported_count,
                updated_count=updated_count,
                skipped_unchanged_count=skipped_unchanged_count,
                error_count=error_count,
                skipped_symlinks=skipped_symlinks,
                skipped_sensitive=skipped_sensitive,
                folders_created=folders_created,
                group_summary=_compact_group_summary(buckets),
                error_code="doc_build_failed",
                error_detail=f"{type(exc).__name__}: {exc}",
            )
        finally:
            self._release_active_key(state)
            state.done_event.set()


# ---------------------------------------------------------------------------
# Singleton & Module-Level Helpers
# ---------------------------------------------------------------------------

_RUNNER_LOCK = threading.Lock()
_DEFAULT_RUNNER: Optional[DocBuildRunner] = None


def get_doc_build_runner() -> DocBuildRunner:
    """Return the process-wide ``DocBuildRunner`` singleton."""
    global _DEFAULT_RUNNER
    if _DEFAULT_RUNNER is None:
        with _RUNNER_LOCK:
            if _DEFAULT_RUNNER is None:
                _DEFAULT_RUNNER = DocBuildRunner()
    return _DEFAULT_RUNNER


def recover_stale_doc_build_jobs() -> int:
    """Startup hook marking leftover active ``doc_build_jobs`` rows as ``server_restarted``."""
    return get_doc_build_runner().recover_stale_doc_build_jobs()


__all__ = [
    "DocBuildJobAlreadyTerminalError",
    "DocBuildJobForbiddenError",
    "DocBuildJobNotFoundError",
    "DocBuildLockConflictError",
    "DocBuildRunner",
    "DocBuildTargetNotFoundError",
    "get_doc_build_file_timeout_seconds",
    "get_doc_build_runner",
    "recover_stale_doc_build_jobs",
    "redact_doc_job_for_caller",
    "redact_doc_target_for_caller",
]
