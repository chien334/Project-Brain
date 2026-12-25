"""Fail-closed filesystem security boundary & repository metadata inspector.

Responsibilities (GES Live Graph & Workflows — Phase 1, P1-02):
- Dynamic `.env` workspace root loading (`PB_PROJECT_WORKSPACE_ROOT`, `PB_EXTRA_WORKSPACE_ROOTS`)
  with fail-closed enforcement (INV-WF-01).
- Canonical path validation rejecting traversal, control characters, drive prefixes,
  symlinks on every path segment, and root escapes (INV-WF-02, INV-WF-03).
- Hardcoded sensitive filename & directory masking aligned with `extractor.py` (INV-WF-04).
- Zero-shell `.git/HEAD` inspection (never spawns `subprocess` or `git` CLI).
- Fast 1-level directory browser (`browse_directory`), dry-run scanner (`preview_directory`),
  and safe file collector (`collect_safe_files`) for `GraphBuildRunner`.
"""

from __future__ import annotations

import errno
import fnmatch
import json
import logging
import os
import re
import stat
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple, Union

from ..core.config import pb_getenv
from .extractor import (
    CODE_EXTENSIONS,
    DOC_HUB_EXTENSIONS,
    IGNORED_DIRS,
    SENSITIVE_FILENAME_PATTERNS,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Exceptions & Data Models
# ---------------------------------------------------------------------------

VALID_PATH_ERROR_CODES: Set[str] = {
    "invalid_path",
    "symlink_escape_blocked",
    "path_outside_root",
    "unknown_root",
    "not_directory",
    "project_workspace_not_bound",
}

VALID_SCOPE_KINDS: FrozenSet[str] = frozenset({"any", "source", "docs"})


class WorkspaceRootUnconfiguredError(RuntimeError):
    """Raised when no valid PB_PROJECT_WORKSPACE_ROOT is configured (HTTP 503)."""


class WorkspacePathError(ValueError):
    """Raised on unsafe, invalid, escaped, or non-directory workspace paths (HTTP 400/403)."""

    code: str

    def __init__(self, message: str, code: str = "invalid_path") -> None:
        super().__init__(message)
        self.code = code if code in VALID_PATH_ERROR_CODES else "invalid_path"


class ProjectWorkspaceNotBoundError(WorkspacePathError):
    """Raised when a non-admin accesses a project without a valid workspace binding (HTTP 403)."""

    def __init__(
        self,
        message: str = "Project workspace is not bound",
        code: str = "project_workspace_not_bound",
    ) -> None:
        super().__init__(message, code="project_workspace_not_bound")


@dataclass(frozen=True)
class WorkspaceRoot:
    """Resolved, vetted server-side workspace root exposed via opaque `root_id`."""

    root_id: str  # "primary", "extra_1", ...
    label: str
    path: Path  # realpath-resolved
    is_primary: bool


# ---------------------------------------------------------------------------
# Hardcoded Security Constants (Non-Overridable by Client Requests — INV-WF-04)
# ---------------------------------------------------------------------------

_FORBIDDEN_SYSTEM_PREFIXES: Tuple[str, ...] = (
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

_FORBIDDEN_CREDENTIAL_DIRS: Set[str] = {
    ".ssh",
    ".aws",
    ".gnupg",
}

_HIDDEN_SENSITIVE_DIRS: Set[str] = _FORBIDDEN_CREDENTIAL_DIRS | {
    ".kube",
    ".docker",
    ".npm",
    ".pki",
    ".secrets",
    ".vault",
}

_BLOCKED_DIRECT_SEGMENTS: Set[str] = _HIDDEN_SENSITIVE_DIRS | {
    ".git",
    ".projectbrain",
    ".agents",
    ".gemini",
    ".kube",
    ".docker",
    ".secrets",
}

ALL_IGNORED_DIRS: Set[str] = set(IGNORED_DIRS) | _HIDDEN_SENSITIVE_DIRS | {"vendor"}

_EXTRA_SENSITIVE_FILENAME_PATTERNS: Tuple[str, ...] = (
    "secrets.*",
    "*.sqlite",
    "*.sqlite3",
    "*.db",
    "*.db-wal",
    "*.db-shm",
)

_ALL_SENSITIVE_FILENAME_PATTERNS: Tuple[str, ...] = tuple(
    dict.fromkeys(SENSITIVE_FILENAME_PATTERNS + _EXTRA_SENSITIVE_FILENAME_PATTERNS)
)

MAX_SAFE_FILE_BYTES: int = 5 * 1024 * 1024  # 5 MiB

_WIN_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9_-]+")
_SLUG_MULTI_DASH_RE = re.compile(r"-{2,}")

_FORBIDDEN_UNICODE_CHARS: FrozenSet[str] = frozenset(
    {
        "\u200b", "\u200c", "\u200d", "\u200e", "\u200f",
        "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
        "\u2066", "\u2067", "\u2068", "\u2069", "\ufeff",
    }
)

_WINDOWS_RESERVED_NAMES: FrozenSet[str] = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)

_EXT_TO_LANGUAGE: Dict[str, str] = {
    ".py": "python",
    ".pyw": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".inl": "cpp",
    ".tpp": "cpp",
    ".idl": "idl",
    ".def": "idl",
    ".rc": "idl",
    ".st": "structured_text",
    ".scl": "structured_text",
    ".exp": "structured_text",
    ".pou": "structured_text",
    ".bas": "vb6",
    ".cls": "vb6",
    ".frm": "vb6",
    ".pas": "delphi",
    ".dfm": "delphi",
    ".cbl": "cobol",
    ".cob": "cobol",
    ".sql": "sql",
    ".bat": "batch",
    ".cmd": "batch",
    ".reg": "batch",
    ".cs": "csharp",
    ".rb": "ruby",
    ".php": "php",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".swift": "swift",
    ".scala": "scala",
    ".ex": "elixir",
    ".exs": "elixir",
    ".lua": "lua",
    ".jl": "julia",
    ".zig": "zig",
    ".ps1": "powershell",
    ".m": "objc",
}


# ---------------------------------------------------------------------------
# Sensitive Filename & Forbidden Root Guards
# ---------------------------------------------------------------------------


def is_sensitive_filename(name: Union[str, Path]) -> bool:
    """Return True if the filename matches any hardcoded secret/credential pattern."""
    raw = str(name) if isinstance(name, Path) else name
    if not isinstance(raw, str) or not raw:
        return False
    basename = Path(raw).name.lower()
    if not basename:
        return False
    return any(fnmatch.fnmatch(basename, pat) for pat in _ALL_SENSITIVE_FILENAME_PATTERNS)


def _has_control_chars(value: str) -> bool:
    """Return True if `value` contains NUL, CR, LF, or other ASCII control characters."""
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _has_forbidden_unicode_or_control(value: str, *, allow_zwsp: bool = False) -> bool:
    """Return True if `value` contains control, NUL, BiDi, or Unicode format (`Cf`) chars."""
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


def _is_forbidden_system_path(resolved: Path, expanded: Optional[Path] = None) -> bool:
    """Return True if `resolved` points to a forbidden system or credential location."""
    candidates: List[str] = [str(resolved)]
    paths_to_check: List[Path] = [resolved]
    if expanded is not None:
        candidates.append(os.path.abspath(str(expanded)))
        paths_to_check.append(expanded)

    for cand in candidates:
        norm = cand.replace("\\", "/").rstrip("/") or "/"
        for prefix in _FORBIDDEN_SYSTEM_PREFIXES:
            if norm == prefix or norm.startswith(prefix + "/"):
                return True

    for cand_path in paths_to_check:
        if any(part.lower() in _FORBIDDEN_CREDENTIAL_DIRS for part in cand_path.parts):
            return True

    return False


def _is_forbidden_root(expanded: Path, resolved: Path) -> bool:
    """Reject filesystem root, /home, $HOME, system directories, and credential dirs."""
    if _is_forbidden_system_path(resolved, expanded):
        return True

    # Never allow filesystem root ('/' or 'C:\') as a workspace root.
    if resolved == Path(resolved.anchor):
        return True

    # Never allow '/home' or current user's '$HOME' directly as a workspace root (INV-WF-01).
    if str(resolved).rstrip("/") == "/home":
        return True
    try:
        if resolved == Path.home().resolve():
            return True
    except (OSError, RuntimeError):
        pass

    return False


def _resolve_configured_root(raw_path: str) -> Optional[Path]:
    """Validate and resolve a single configured workspace root path."""
    cleaned = raw_path.strip()
    if not cleaned or _has_control_chars(cleaned):
        return None
    try:
        expanded = Path(cleaned).expanduser()
        resolved = expanded.resolve(strict=True)
    except (OSError, RuntimeError):
        logger.warning("workspace_guard: ignoring non-existent/unresolvable root: %r", cleaned)
        return None

    if not resolved.is_dir():
        logger.warning("workspace_guard: ignoring non-directory workspace root: %r", cleaned)
        return None

    if _is_forbidden_root(expanded, resolved):
        logger.warning("workspace_guard: rejecting forbidden workspace root: %r", cleaned)
        return None

    return resolved


def _split_extra_roots(raw_extras: str) -> List[str]:
    """Split `PB_EXTRA_WORKSPACE_ROOTS` on `os.pathsep` or `,`."""
    if not raw_extras or not raw_extras.strip():
        return []
    # On POSIX os.pathsep is ':'; on Windows os.pathsep is ';' (avoid splitting drive letters 'C:').
    sep_pattern = r"[,;]" if os.name == "nt" else r"[,:]"
    return [part.strip() for part in re.split(sep_pattern, raw_extras) if part.strip()]


# ---------------------------------------------------------------------------
# Dynamic Workspace Root Loading (Fail-Closed INV-WF-01)
# ---------------------------------------------------------------------------


def get_allowed_workspace_roots() -> List[WorkspaceRoot]:
    """Read `PB_PROJECT_WORKSPACE_ROOT` and `PB_EXTRA_WORKSPACE_ROOTS` dynamically.

    Never caches at import time so tests using `monkeypatch.setenv` and runtime
    environment updates take effect immediately. Fails closed (`[]`) whenever
    `PB_PROJECT_WORKSPACE_ROOT` is empty, missing, or rejected (INV-WF-01).
    """
    raw_primary = str(pb_getenv("PB_PROJECT_WORKSPACE_ROOT") or "").strip()
    if not raw_primary:
        return []

    primary_resolved = _resolve_configured_root(raw_primary)
    if primary_resolved is None:
        return []

    roots: List[WorkspaceRoot] = [
        WorkspaceRoot(
            root_id="primary",
            label=primary_resolved.name or str(primary_resolved),
            path=primary_resolved,
            is_primary=True,
        )
    ]
    seen_paths: Set[Path] = {primary_resolved}

    raw_extras = str(pb_getenv("PB_EXTRA_WORKSPACE_ROOTS") or "").strip()
    extra_idx = 0
    for candidate_raw in _split_extra_roots(raw_extras):
        extra_resolved = _resolve_configured_root(candidate_raw)
        if extra_resolved is None or extra_resolved in seen_paths:
            continue
        seen_paths.add(extra_resolved)
        extra_idx += 1
        roots.append(
            WorkspaceRoot(
                root_id=f"extra_{extra_idx}",
                label=extra_resolved.name or str(extra_resolved),
                path=extra_resolved,
                is_primary=False,
            )
        )

    return roots


# ---------------------------------------------------------------------------
# Fail-Closed Path Resolution (INV-WF-02, INV-WF-03)
# ---------------------------------------------------------------------------


def resolve_safe_dir(
    root_id: str,
    rel_path: str = "",
    *,
    allow_zwsp: bool = False,
) -> Tuple[WorkspaceRoot, Path]:
    """Resolve `(root_id, rel_path)` strictly inside the configured workspace root.

    Raises:
        WorkspaceRootUnconfiguredError: When no valid workspace root is configured.
        WorkspacePathError: With `.code` in `{"unknown_root", "invalid_path",
            "symlink_escape_blocked", "path_outside_root", "not_directory"}`.
    """
    roots = get_allowed_workspace_roots()
    if not roots:
        raise WorkspaceRootUnconfiguredError("PB_PROJECT_WORKSPACE_ROOT is not configured")

    rid = (root_id or "").strip()
    root_map = {r.root_id: r for r in roots}
    root = root_map.get(rid)
    if root is None:
        raise WorkspacePathError(f"Unknown workspace root: '{rid}'", code="unknown_root")

    if rel_path is None:
        raw_rel = ""
    elif isinstance(rel_path, str):
        raw_rel = rel_path
    else:
        raise WorkspacePathError("rel_path must be a string", code="invalid_path")

    # Reject control / BiDi / format characters BEFORE stripping so trailing \r / \n / \x00 cannot slip through.
    if _has_forbidden_unicode_or_control(raw_rel, allow_zwsp=allow_zwsp):
        raise WorkspacePathError(
            "Path contains disallowed control, NUL, or BiDi characters",
            code="invalid_path",
        )

    cleaned = raw_rel.strip()
    if cleaned in ("", "."):
        try:
            root_resolved = root.path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise WorkspacePathError(
                "Configured workspace root is no longer accessible",
                code="not_directory",
            ) from exc
        if not root_resolved.is_dir():
            raise WorkspacePathError(
                "Configured workspace root is not a directory",
                code="not_directory",
            )
        return root, root_resolved

    if cleaned.startswith("/") or cleaned.startswith("\\"):
        raise WorkspacePathError("Absolute paths are not allowed", code="invalid_path")

    if _WIN_DRIVE_PREFIX_RE.match(cleaned):
        raise WorkspacePathError("Drive-qualified paths are not allowed", code="invalid_path")

    normalized = cleaned.replace("\\", "/")
    raw_segments = normalized.split("/")
    segments: List[str] = []
    for seg in raw_segments:
        if seg == "..":
            raise WorkspacePathError(
                "Parent directory traversal ('..') is not allowed",
                code="invalid_path",
            )
        if seg in ("", "."):
            continue
        if seg.lower() in _BLOCKED_DIRECT_SEGMENTS:
            raise WorkspacePathError(
                f"Access to restricted hidden directory '{seg}' is not allowed",
                code="invalid_path",
            )
        segments.append(seg)

    if not segments:
        return root, root.path

    # Walk segment-by-segment checking lstat/symlink at EVERY level before resolving.
    cur = root.path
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

    try:
        resolved = cur.resolve(strict=True)
    except FileNotFoundError as exc:
        raise WorkspacePathError(
            f"Directory does not exist: '{cleaned}'",
            code="not_directory",
        ) from exc
    except (OSError, RuntimeError) as exc:
        raise WorkspacePathError(
            f"Failed to resolve path: '{cleaned}'",
            code="invalid_path",
        ) from exc

    if not resolved.is_relative_to(root.path) or _is_forbidden_system_path(resolved):
        raise WorkspacePathError(
            "Resolved path escapes configured workspace root",
            code="path_outside_root",
        )

    if not resolved.is_dir():
        raise WorkspacePathError(
            f"Target path is not a directory: '{cleaned}'",
            code="not_directory",
        )

    return root, resolved


# ---------------------------------------------------------------------------
# Zero-Shell Git Detection & Helpers
# ---------------------------------------------------------------------------


def _parse_git_head_file(head_file: Path, root_path: Path) -> Optional[str]:
    """Read `.git/HEAD` safely without following symlinks or escaping `root_path`."""
    try:
        if head_file.is_symlink():
            return None
        resolved_head = head_file.resolve(strict=True)
        if not resolved_head.is_relative_to(root_path) or not resolved_head.is_file():
            return None
        with open(resolved_head, "rb") as fh:
            raw = fh.read(512)
    except OSError:
        return None

    first_line = raw.decode("utf-8", errors="ignore").splitlines()[0].strip() if raw else ""
    if not first_line:
        return None

    if first_line.lower().startswith("ref:"):
        ref_target = first_line[4:].strip()
        if ref_target.startswith("refs/heads/"):
            branch = ref_target[len("refs/heads/") :]
        elif ref_target:
            branch = ref_target.rsplit("/", 1)[-1]
        else:
            branch = ""
        branch = "".join(ch for ch in branch if 32 <= ord(ch) < 127).strip()[:128]
        return branch or None

    if _HEX_SHA_RE.fullmatch(first_line):
        return first_line[:8]

    return None


def _detect_git_info(dir_path: Path, root_path: Path) -> Tuple[bool, Optional[str]]:
    """Detect whether `dir_path` is a git repo/worktree and read its branch (zero-shell)."""
    dot_git = dir_path / ".git"
    try:
        if dot_git.is_symlink():
            return (False, None)
        st = dot_git.lstat()
    except OSError:
        return (False, None)

    if stat.S_ISDIR(st.st_mode):
        branch = _parse_git_head_file(dot_git / "HEAD", root_path)
        return (True, branch)

    if stat.S_ISREG(st.st_mode):
        try:
            with open(dot_git, "rb") as fh:
                raw = fh.read(1024)
        except OSError:
            return (True, None)

        first_line = raw.decode("utf-8", errors="ignore").splitlines()[0].strip() if raw else ""
        if not first_line.lower().startswith("gitdir:"):
            return (False, None)

        raw_gitdir = first_line[7:].strip()
        if not raw_gitdir or _has_control_chars(raw_gitdir):
            return (True, None)

        gitdir_candidate = Path(raw_gitdir)
        if not gitdir_candidate.is_absolute():
            gitdir_candidate = dir_path / gitdir_candidate

        try:
            if gitdir_candidate.is_symlink():
                return (True, None)
            gitdir_resolved = gitdir_candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            return (True, None)

        if not gitdir_resolved.is_relative_to(root_path) or not gitdir_resolved.is_dir():
            return (True, None)

        branch = _parse_git_head_file(gitdir_resolved / "HEAD", root_path)
        return (True, branch)

    return (False, None)


def _slugify_source_id(name: str) -> str:
    """Convert a directory name into a safe source_id slug matching `^[a-z0-9][a-z0-9_-]{0,63}$`."""
    cleaned = _SLUG_NON_ALNUM_RE.sub("-", (name or "").strip().lower())
    cleaned = _SLUG_MULTI_DASH_RE.sub("-", cleaned).strip("-_")
    if not cleaned:
        return "source"
    if not cleaned[0].isalnum():
        cleaned = f"src-{cleaned}"
    return cleaned[:64]


def _ext_to_language(ext: str) -> str:
    lower = ext.lower()
    return _EXT_TO_LANGUAGE.get(lower, lower.lstrip(".") or "unknown")


def _sample_directory_languages(
    dir_path: Path,
    root_path: Path,
    *,
    max_files: int = 120,
    max_subdirs: int = 12,
    top_n: int = 6,
) -> List[str]:
    """Quickly sample code extensions at depth <= 1 without following symlinks."""
    counts: Dict[str, int] = {}
    inspected = 0
    subdirs: List[Path] = []

    def _scan_level(target: Path, collect_subdirs: bool) -> None:
        nonlocal inspected
        try:
            with os.scandir(target) as it:
                for entry in it:
                    if inspected >= max_files:
                        return
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_file(follow_symlinks=False):
                            if is_sensitive_filename(entry.name):
                                continue
                            inspected += 1
                            ext = Path(entry.name).suffix.lower()
                            if ext in CODE_EXTENSIONS:
                                lang = _ext_to_language(ext)
                                counts[lang] = counts.get(lang, 0) + 1
                        elif (
                            collect_subdirs
                            and len(subdirs) < max_subdirs
                            and entry.is_dir(follow_symlinks=False)
                        ):
                            if entry.name in ALL_IGNORED_DIRS or is_sensitive_filename(entry.name):
                                continue
                            sub_resolved = Path(entry.path).resolve(strict=True)
                            if sub_resolved.is_relative_to(root_path):
                                subdirs.append(sub_resolved)
                    except OSError:
                        continue
        except OSError:
            return

    _scan_level(dir_path, collect_subdirs=True)
    for sub in subdirs:
        if inspected >= max_files:
            break
        _scan_level(sub, collect_subdirs=False)

    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [lang for lang, _ in ranked[:top_n]]


def _load_existing_sources(project_id: str) -> Tuple[Set[str], Set[str]]:
    """Best-effort lookup of already-registered project sources; never throws."""
    built_ids: Set[str] = set()
    built_subpaths: Set[str] = set()
    if not project_id or not project_id.strip():
        return built_ids, built_subpaths
    try:
        from ..core.tenant_manager import tenant_manager

        rows = tenant_manager.list_project_sources(project_id.strip())
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            sid = str(row.get("source_id") or "").strip().lower()
            if sid:
                built_ids.add(sid)
            sub = str(row.get("workspace_subpath") or "").strip().replace("\\", "/").strip("/")
            if sub:
                built_subpaths.add(sub)
            ws_rel = str(row.get("workspace_rel_path") or "").strip().replace("\\", "/").strip("/")
            if ws_rel:
                built_subpaths.add(ws_rel)
    except Exception:
        logger.debug("workspace_guard: skipping best-effort existing sources lookup", exc_info=True)
    return built_ids, built_subpaths


def _to_rel_posix(target: Path, base: Path) -> str:
    rel = target.relative_to(base).as_posix()
    return "" if rel == "." else rel


def _build_breadcrumbs(root: WorkspaceRoot, rel_path: str) -> List[Dict[str, str]]:
    crumbs: List[Dict[str, str]] = [{"label": root.label, "rel_path": ""}]
    if not rel_path:
        return crumbs
    acc: List[str] = []
    for part in rel_path.split("/"):
        if not part:
            continue
        acc.append(part)
        crumbs.append({"label": part, "rel_path": "/".join(acc)})
    return crumbs


# ---------------------------------------------------------------------------
# Public Directory Browser, Dry-Run Preview & Safe File Collector
# ---------------------------------------------------------------------------


def browse_directory(
    root_id: str,
    rel_path: str,
    project_id: str,
    branch: str = "main",
    max_entries: int = 500,
) -> Dict[str, Any]:
    """List immediate safe child directories under `(root_id, rel_path)`."""
    root, target_dir = resolve_safe_dir(root_id, rel_path)
    canon_rel = _to_rel_posix(target_dir, root.path)
    parent_rel: Optional[str]
    if not canon_rel:
        parent_rel = None
    elif "/" in canon_rel:
        parent_rel = canon_rel.rsplit("/", 1)[0]
    else:
        parent_rel = ""

    is_git_here, git_branch_here = _detect_git_info(target_dir, root.path)
    built_ids, built_subpaths = _load_existing_sources(project_id)
    limit = max(1, int(max_entries))

    child_candidates: List[Tuple[str, Path]] = []
    try:
        with os.scandir(target_dir) as it:
            for entry in it:
                name = entry.name
                try:
                    if entry.is_symlink():
                        continue
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue

                if name in ALL_IGNORED_DIRS or name.lower() in _HIDDEN_SENSITIVE_DIRS:
                    continue
                if is_sensitive_filename(name):
                    continue

                try:
                    child_resolved = Path(entry.path).resolve(strict=True)
                except (OSError, RuntimeError):
                    continue
                if not child_resolved.is_relative_to(root.path):
                    continue
                if _is_forbidden_system_path(child_resolved):
                    continue

                child_candidates.append((name, child_resolved))
    except OSError as exc:
        raise WorkspacePathError(
            f"Unable to read directory: '{canon_rel or '.'}'",
            code="not_directory",
        ) from exc

    child_candidates.sort(key=lambda item: item[0].lower())
    truncated = len(child_candidates) > limit
    selected_children = child_candidates[:limit]

    entries: List[Dict[str, Any]] = []
    for name, child_path in selected_children:
        child_rel = _to_rel_posix(child_path, root.path)
        is_git, git_branch = _detect_git_info(child_path, root.path)
        suggested_source_id = _slugify_source_id(name)
        languages = _sample_directory_languages(child_path, root.path)
        already_built = (
            suggested_source_id.lower() in built_ids
            or child_rel in built_subpaths
        )
        entries.append(
            {
                "name": name,
                "rel_path": child_rel,
                "is_git_repo": is_git,
                "git_branch": git_branch,
                "suggested_source_id": suggested_source_id,
                "languages": languages,
                "already_built": already_built,
            }
        )

    return {
        "root_id": root.root_id,
        "root_label": root.label,
        "rel_path": canon_rel,
        "parent_rel_path": parent_rel,
        "breadcrumbs": _build_breadcrumbs(root, canon_rel),
        "entries": entries,
        "truncated": truncated,
        "git_info": {
            "is_git_repo": is_git_here,
            "git_branch": git_branch_here,
        },
    }


def _scan_dir_within_root(
    root: WorkspaceRoot,
    dir_path: Path,
    *,
    include_docs: bool = True,
    max_scan_files: int = 50000,
) -> Dict[str, Any]:
    """Internal fail-closed walk inside an already-resolved `(root, dir_path)`."""
    is_git_repo, git_branch = _detect_git_info(dir_path, root.path)

    cap = max(1, int(max_scan_files))
    code_files: List[Path] = []
    doc_files: List[Path] = []
    languages: Dict[str, int] = {}
    ignored_dirs_skipped = 0
    skipped_symlinks = 0
    skipped_sensitive = 0
    skipped_oversized = 0
    scanned_files = 0
    truncated = False

    for cur_root_str, dirs, files in os.walk(dir_path, topdown=True, followlinks=False):
        cur_root = Path(cur_root_str)

        safe_dirs: List[str] = []
        for dname in dirs:
            dpath = cur_root / dname
            try:
                if dpath.is_symlink():
                    skipped_symlinks += 1
                    continue
            except OSError:
                skipped_symlinks += 1
                continue

            if (
                dname in ALL_IGNORED_DIRS
                or dname.lower() in _HIDDEN_SENSITIVE_DIRS
                or is_sensitive_filename(dname)
            ):
                ignored_dirs_skipped += 1
                continue

            try:
                d_resolved = dpath.resolve(strict=True)
            except (OSError, RuntimeError):
                skipped_symlinks += 1
                continue

            if not d_resolved.is_relative_to(root.path) or _is_forbidden_system_path(d_resolved):
                skipped_symlinks += 1
                continue

            safe_dirs.append(dname)

        safe_dirs.sort(key=str.lower)
        dirs[:] = safe_dirs

        files.sort(key=str.lower)
        for fname in files:
            if scanned_files >= cap:
                truncated = True
                dirs[:] = []
                break
            scanned_files += 1

            fpath = cur_root / fname
            try:
                st = fpath.lstat()
            except OSError:
                continue

            if stat.S_ISLNK(st.st_mode):
                skipped_symlinks += 1
                continue

            if is_sensitive_filename(fname):
                skipped_sensitive += 1
                continue

            if not stat.S_ISREG(st.st_mode):
                continue

            if st.st_size > MAX_SAFE_FILE_BYTES:
                skipped_oversized += 1
                continue

            ext = Path(fname).suffix.lower()
            is_code = ext in CODE_EXTENSIONS
            is_doc = include_docs and not is_code and ext in DOC_HUB_EXTENSIONS
            if not is_code and not is_doc:
                continue

            try:
                f_resolved = fpath.resolve(strict=True)
            except (OSError, RuntimeError):
                continue

            if not f_resolved.is_relative_to(root.path) or _is_forbidden_system_path(f_resolved):
                skipped_symlinks += 1
                continue

            if is_code:
                code_files.append(f_resolved)
                lang = _ext_to_language(ext)
                languages[lang] = languages.get(lang, 0) + 1
            else:
                doc_files.append(f_resolved)

        if truncated:
            break

    sorted_languages = dict(sorted(languages.items(), key=lambda kv: (-kv[1], kv[0])))
    return {
        "root": root,
        "dir_path": dir_path,
        "rel_path": _to_rel_posix(dir_path, root.path),
        "is_git_repo": is_git_repo,
        "git_branch": git_branch,
        "code_files": code_files,
        "doc_files": doc_files,
        "languages": sorted_languages,
        "ignored_dirs_skipped": ignored_dirs_skipped,
        "skipped_symlinks": skipped_symlinks,
        "skipped_sensitive": skipped_sensitive,
        "skipped_oversized": skipped_oversized,
        "truncated": truncated,
    }


def _scan_safe_directory(
    root_id: str,
    rel_path: str,
    *,
    include_docs: bool = True,
    max_scan_files: int = 50000,
) -> Dict[str, Any]:
    """Internal fail-closed walk shared by `collect_safe_files` and `preview_directory`."""
    root, dir_path = resolve_safe_dir(root_id, rel_path)
    return _scan_dir_within_root(
        root,
        dir_path,
        include_docs=include_docs,
        max_scan_files=max_scan_files,
    )


def collect_safe_files(
    root_id: str,
    rel_path: str,
    *,
    include_docs: bool = True,
    max_scan_files: int = 50000,
) -> Dict[str, Any]:
    """Collect vetted code and document `Path` lists under `(root_id, rel_path)`."""
    scan = _scan_safe_directory(
        root_id,
        rel_path,
        include_docs=include_docs,
        max_scan_files=max_scan_files,
    )
    return {
        "dir_path": scan["dir_path"],
        "git_branch": scan["git_branch"],
        "code_files": scan["code_files"],
        "doc_files": scan["doc_files"],
        "skipped_symlinks": scan["skipped_symlinks"],
        "skipped_sensitive": scan["skipped_sensitive"],
        "skipped_oversized": scan["skipped_oversized"],
        "truncated": scan["truncated"],
    }


def preview_directory(
    root_id: str,
    rel_path: str,
    *,
    include_docs: bool = True,
    auto_split_docs: bool = True,
    max_scan_files: int = 50000,
) -> Dict[str, Any]:
    """Return a structured dry-run preview summary for `(root_id, rel_path)`."""
    scan = _scan_safe_directory(
        root_id,
        rel_path,
        include_docs=include_docs,
        max_scan_files=max_scan_files,
    )
    root: WorkspaceRoot = scan["root"]
    dir_path: Path = scan["dir_path"]
    code_files: List[Path] = scan["code_files"]
    doc_files: List[Path] = scan["doc_files"]

    sample_code = [_to_rel_posix(p, dir_path) for p in code_files[:10]]
    sample_docs = [_to_rel_posix(p, dir_path) for p in doc_files[:10]]

    estimated_sec = max(
        1,
        round(len(code_files) * 0.08 + (len(doc_files) * 0.15 if auto_split_docs else 0.0)),
    )

    return {
        "root_id": root.root_id,
        "rel_path": scan["rel_path"],
        "suggested_source_id": _slugify_source_id(dir_path.name or root.label),
        "is_git_repo": scan["is_git_repo"],
        "git_branch": scan["git_branch"],
        "code_files_count": len(code_files),
        "doc_files_count": len(doc_files),
        "ignored_dirs_skipped": scan["ignored_dirs_skipped"],
        "skipped_symlinks": scan["skipped_symlinks"],
        "skipped_sensitive": scan["skipped_sensitive"],
        "skipped_oversized": scan["skipped_oversized"],
        "languages": scan["languages"],
        "truncated": scan["truncated"],
        "auto_split_docs": bool(auto_split_docs),
        "sample_code_files": sample_code,
        "sample_doc_files": sample_docs,
        "estimated_duration_sec": estimated_sec,
    }


# ---------------------------------------------------------------------------
# Per-Project Fail-Closed Workspace Jailing & Atomic Upload Writes (INV-JAIL-01..05, INV-UPL-04)
# ---------------------------------------------------------------------------


def _normalize_scope_kind(scope_kind: str) -> str:
    scope = (scope_kind or "any").strip().lower()
    if scope not in VALID_SCOPE_KINDS:
        raise WorkspacePathError(f"Unknown scope_kind: '{scope_kind}'", code="invalid_path")
    return scope


def _normalize_binding_row(project_id: str, row: Dict[str, Any]) -> Dict[str, Any]:
    def _opt_rel(key: str) -> Optional[str]:
        val = row.get(key)
        if val is None:
            return None
        if not isinstance(val, str):
            return str(val)
        if _has_forbidden_unicode_or_control(val):
            return val
        stripped = val.strip()
        return stripped if stripped else None

    raw_strict = row.get("strict_fixed_doc_folders")
    raw_sync = row.get("sync_uploads_to_disk")
    fm_dict: Dict[str, str] = {}
    fm_json_str = "{}"
    raw_fm = row.get("folder_mapping_json")
    fm_source: Any = raw_fm if raw_fm is not None else row.get("folder_mapping")
    if fm_source is not None and not (isinstance(fm_source, str) and not fm_source.strip()):
        try:
            from .doc_taxonomy import normalize_custom_folder_mapping

            fm_dict = normalize_custom_folder_mapping(fm_source)
            fm_json_str = json.dumps(fm_dict, ensure_ascii=False, separators=(",", ":"))
        except Exception:
            fm_dict = {}
            fm_json_str = "{}"
    return {
        "project_id": project_id,
        "parent_program": row.get("parent_program"),
        "workspace_root_id": str(row.get("workspace_root_id") or "primary").strip() or "primary",
        "workspace_rel_path": _opt_rel("workspace_rel_path"),
        "source_rel_path": _opt_rel("source_rel_path"),
        "docs_rel_path": _opt_rel("docs_rel_path"),
        "strict_fixed_doc_folders": int(raw_strict) if raw_strict is not None else 1,
        "sync_uploads_to_disk": int(raw_sync) if raw_sync is not None else 1,
        "folder_mapping_json": fm_json_str,
        "folder_mapping": fm_dict,
    }


def _normalize_project_id(project_id: str) -> Optional[str]:
    if not project_id or not isinstance(project_id, str):
        return None
    raw = project_id.strip()
    if not raw or _has_forbidden_unicode_or_control(raw):
        return None
    from ..core.tenant_manager import parse_tenant_from_user_id

    proj = parse_tenant_from_user_id(raw)[0]
    if not proj or (proj == "default" and not raw.lower().startswith("default")):
        return None
    return proj


def get_project_workspace_binding(project_id: str) -> Optional[Dict[str, Any]]:
    """Read workspace binding metadata for `project_id` from `master_projects`.

    Returns `None` when `project_id` is empty or has no row in `master_projects`.
    Fails closed (`None`) on unexpected DB lookup errors.
    """
    try:
        proj = _normalize_project_id(project_id)
        if not proj:
            return None

        from ..core.tenant_manager import tenant_manager

        tm_getter = getattr(tenant_manager, "get_project_workspace_binding", None)
        if callable(tm_getter):
            row = tm_getter(proj)
            if row is None:
                return None
            return _normalize_binding_row(proj, dict(row))

        with tenant_manager._lock:
            tenant_manager._get_master_context()
            if not tenant_manager._master_table_exists("master_projects"):
                return None
            row = tenant_manager._master_fetchone(
                "SELECT * FROM master_projects WHERE project_id = ?",
                (proj,),
            )
            if not row:
                return None
            return _normalize_binding_row(proj, dict(row))
    except Exception:
        logger.warning(
            "workspace_guard: failed to load workspace binding for project %r",
            project_id,
            exc_info=True,
        )
        return None


def _validate_and_split_rel_segments(
    raw_rel: Optional[str],
    *,
    allow_empty: bool = True,
    escape_code: str = "path_outside_root",
    allow_leading_slash: bool = False,
    allow_zwsp: bool = False,
) -> Tuple[List[str], str]:
    """Validate relative path segments (NFKC, BiDi, traversal, hidden/sensitive dirs)."""
    if raw_rel is None:
        raw_str = ""
    elif isinstance(raw_rel, str):
        raw_str = raw_rel
    else:
        raise WorkspacePathError("rel_path must be a string", code="invalid_path")

    if _has_forbidden_unicode_or_control(raw_str, allow_zwsp=allow_zwsp):
        raise WorkspacePathError(
            "Path contains disallowed control, NUL, or BiDi characters",
            code="invalid_path",
        )

    cleaned = raw_str.strip()
    if cleaned in ("", "."):
        if not allow_empty:
            raise WorkspacePathError("Path must not be empty or '.'", code=escape_code)
        return [], ""

    nfkc_cleaned = unicodedata.normalize("NFKC", cleaned)
    if cleaned.startswith("//") or nfkc_cleaned.startswith("//"):
        raise WorkspacePathError("UNC paths are not allowed", code=escape_code)
    if cleaned.startswith("\\\\") or nfkc_cleaned.startswith("\\\\"):
        raise WorkspacePathError("UNC paths are not allowed", code=escape_code)

    if allow_leading_slash:
        if cleaned.startswith("/") and not cleaned.startswith("//"):
            cleaned = cleaned[1:]
            nfkc_cleaned = unicodedata.normalize("NFKC", cleaned)
        elif cleaned.startswith("\\") or nfkc_cleaned.startswith("\\"):
            raise WorkspacePathError("Absolute paths are not allowed", code=escape_code)
    else:
        if cleaned.startswith("/") or cleaned.startswith("\\"):
            raise WorkspacePathError("Absolute paths are not allowed", code=escape_code)
        if nfkc_cleaned.startswith("/") or nfkc_cleaned.startswith("\\"):
            raise WorkspacePathError("Absolute paths are not allowed", code=escape_code)

    if _WIN_DRIVE_PREFIX_RE.match(cleaned) or _WIN_DRIVE_PREFIX_RE.match(nfkc_cleaned):
        raise WorkspacePathError("Drive-qualified paths are not allowed", code=escape_code)

    if cleaned in ("", "."):
        if not allow_empty:
            raise WorkspacePathError("Path must not be empty or '.'", code=escape_code)
        return [], ""

    normalized = cleaned.replace("\\", "/")
    if "\\" in unicodedata.normalize("NFKC", normalized):
        raise WorkspacePathError("Disallowed path separator character", code=escape_code)
    if "/" in unicodedata.normalize("NFKC", normalized.replace("/", "")):
        raise WorkspacePathError("Disallowed path separator character", code=escape_code)

    segments: List[str] = []
    for raw_seg in normalized.split("/"):
        seg = raw_seg.strip()
        if seg in ("", "."):
            continue
        seg_nfkc = unicodedata.normalize("NFKC", seg)
        if seg == ".." or seg_nfkc.strip() in (".", ".."):
            raise WorkspacePathError(
                "Parent directory traversal ('..') is not allowed",
                code=escape_code,
            )
        if "/" in seg_nfkc or "\\" in seg_nfkc:
            raise WorkspacePathError(
                "Disallowed path separator inside segment",
                code=escape_code,
            )
        seg_lower = seg.lower()
        seg_nfkc_lower = seg_nfkc.lower()
        if (
            seg_lower in _BLOCKED_DIRECT_SEGMENTS
            or seg_nfkc_lower in _BLOCKED_DIRECT_SEGMENTS
            or is_sensitive_filename(seg)
            or is_sensitive_filename(seg_nfkc)
        ):
            raise WorkspacePathError(
                f"Access to restricted path segment '{seg}' is not allowed",
                code="invalid_path",
            )
        segments.append(seg)

    if not segments and not allow_empty:
        raise WorkspacePathError("Path must not resolve to empty or '.'", code=escape_code)
    return segments, cleaned


def _resolve_within_dir(
    base_dir: Path,
    raw_rel: Optional[str],
    *,
    allow_empty: bool = True,
    escape_code: str = "path_outside_root",
    allow_zwsp: bool = False,
) -> Tuple[Path, str]:
    """Resolve `raw_rel` strictly inside `base_dir`, blocking symlinks at every segment."""
    try:
        base_resolved = base_dir.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise WorkspacePathError(
            "Workspace directory is no longer accessible",
            code="not_directory",
        ) from exc
    if not base_resolved.is_dir():
        raise WorkspacePathError("Workspace base path is not a directory", code="not_directory")

    segments, cleaned = _validate_and_split_rel_segments(
        raw_rel,
        allow_empty=allow_empty,
        escape_code=escape_code,
        allow_zwsp=allow_zwsp,
    )
    if not segments:
        return base_resolved, ""

    cur = base_resolved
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

    try:
        resolved = cur.resolve(strict=True)
    except FileNotFoundError as exc:
        raise WorkspacePathError(
            f"Directory does not exist: '{cleaned}'",
            code="not_directory",
        ) from exc
    except (OSError, RuntimeError) as exc:
        raise WorkspacePathError(
            f"Failed to resolve path: '{cleaned}'",
            code="invalid_path",
        ) from exc

    if not resolved.is_relative_to(base_resolved) or _is_forbidden_system_path(resolved):
        raise WorkspacePathError(
            "Resolved path escapes workspace jail",
            code="path_outside_root",
        )
    if not resolved.is_dir():
        raise WorkspacePathError(
            f"Target path is not a directory: '{cleaned}'",
            code="not_directory",
        )
    return resolved, _to_rel_posix(resolved, base_resolved)


def _resolve_bound_jail(
    project_id: str,
    *,
    scope_kind: str = "any",
    binding: Optional[Dict[str, Any]] = None,
) -> Tuple[WorkspaceRoot, WorkspaceRoot, Path, str]:
    """Resolve `(jailed_root, underlying_root, project_dir, canon_scope_rel)` fail-closed."""
    scope = _normalize_scope_kind(scope_kind)
    roots = get_allowed_workspace_roots()
    if not roots:
        raise WorkspaceRootUnconfiguredError("PB_PROJECT_WORKSPACE_ROOT is not configured")

    proj = _normalize_project_id(project_id)
    if not proj:
        raise ProjectWorkspaceNotBoundError("Project identifier is missing or invalid")

    info = binding if binding is not None else get_project_workspace_binding(proj)
    if not info:
        raise ProjectWorkspaceNotBoundError(
            f"Project '{proj}' workspace is not bound"
        )

    ws_rel = info.get("workspace_rel_path")
    if not isinstance(ws_rel, str) or ws_rel.strip() in ("", ".", ".."):
        raise ProjectWorkspaceNotBoundError(
            f"Project '{proj}' workspace_rel_path is not bound"
        )

    bound_root_id = str(info.get("workspace_root_id") or "primary").strip() or "primary"
    underlying_root = next((r for r in roots if r.root_id == bound_root_id), None)
    if underlying_root is None:
        raise ProjectWorkspaceNotBoundError(
            f"Project '{proj}' workspace root is unavailable"
        )

    try:
        project_dir, _ = _resolve_within_dir(
            underlying_root.path,
            ws_rel,
            allow_empty=False,
            escape_code="path_outside_root",
        )
    except WorkspacePathError as exc:
        if exc.code in ("symlink_escape_blocked", "path_outside_root"):
            raise
        raise ProjectWorkspaceNotBoundError(
            f"Project '{proj}' workspace binding is invalid or inaccessible"
        ) from exc

    if project_dir == underlying_root.path:
        raise ProjectWorkspaceNotBoundError(
            f"Project '{proj}' workspace_rel_path must point to a subdirectory"
        )

    scoped_rel: Optional[str] = None
    if scope == "source":
        scoped_rel = info.get("source_rel_path")
    elif scope == "docs":
        scoped_rel = info.get("docs_rel_path")

    if scoped_rel:
        scoped_segs, _ = _validate_and_split_rel_segments(
            scoped_rel,
            allow_empty=False,
            escape_code="path_outside_root",
            allow_zwsp=(scope == "docs"),
        )
        proj_segs = [s for s in _to_rel_posix(project_dir, underlying_root.path).split("/") if s]
        if scoped_segs[: len(proj_segs)] != proj_segs:
            raise WorkspacePathError(
                "Scoped workspace directory escapes bound project directory",
                code="path_outside_root",
            )
        sub_rel = "/".join(scoped_segs[len(proj_segs) :])
        scoped_dir, _ = _resolve_within_dir(
            project_dir,
            sub_rel,
            allow_empty=True,
            escape_code="path_outside_root",
            allow_zwsp=(scope == "docs"),
        )
        if not scoped_dir.is_relative_to(project_dir):
            raise WorkspacePathError(
                "Scoped workspace directory escapes bound project directory",
                code="path_outside_root",
            )
    else:
        scoped_dir = project_dir

    default_label = "source" if scope == "source" else ("document" if scope == "docs" else proj)
    label = scoped_dir.name or default_label
    jailed_root = WorkspaceRoot(
        root_id="project",
        label=label,
        path=scoped_dir,
        is_primary=True,
    )
    canon_scope_rel = _to_rel_posix(scoped_dir, underlying_root.path)
    return jailed_root, underlying_root, project_dir, canon_scope_rel


def get_project_scoped_roots(
    project_id: str,
    *,
    is_admin: bool = False,
    scope_kind: str = "any",
    include_all_for_admin: bool = False,
) -> List[WorkspaceRoot]:
    """Return workspace roots scoped strictly to `project_id` (`INV-JAIL-01..04`).

    Always checks `get_allowed_workspace_roots()` FIRST (`503` before `403`).
    """
    scope = _normalize_scope_kind(scope_kind)
    roots = get_allowed_workspace_roots()
    if not roots:
        raise WorkspaceRootUnconfiguredError("PB_PROJECT_WORKSPACE_ROOT is not configured")

    if is_admin:
        if include_all_for_admin:
            return roots
        info = get_project_workspace_binding(project_id)
        if not info or not info.get("workspace_rel_path"):
            return roots
        try:
            jailed_root, _u_root, _p_dir, _c_rel = _resolve_bound_jail(
                project_id,
                scope_kind=scope,
                binding=info,
            )
            return [jailed_root]
        except ProjectWorkspaceNotBoundError:
            return roots
        except WorkspacePathError as exc:
            if exc.code == "not_directory":
                return roots
            raise

    jailed_root, _u_root, _p_dir, _c_rel = _resolve_bound_jail(
        project_id,
        scope_kind=scope,
    )
    return [jailed_root]


def resolve_project_safe_dir(
    project_id: str,
    root_id: str,
    rel_path: str = "",
    *,
    is_admin: bool = False,
    scope_kind: str = "any",
) -> Tuple[WorkspaceRoot, Path, str]:
    """Resolve `(root_id, rel_path)` strictly inside `project_id`'s jail.

    Returns `(effective_root, resolved_dir, canon_root_rel_path)` where
    `canon_root_rel_path` is relative to the configured server root (for DB
    persistence) while non-admin responses MUST use paths relative to
    `effective_root.path` only (`INV-JAIL-05`).
    """
    scope = _normalize_scope_kind(scope_kind)
    roots = get_allowed_workspace_roots()
    if not roots:
        raise WorkspaceRootUnconfiguredError("PB_PROJECT_WORKSPACE_ROOT is not configured")

    rid = (root_id or "").strip()
    if is_admin:
        if rid == "project":
            jailed_root, underlying_root, _p_dir, _c_rel = _resolve_bound_jail(
                project_id,
                scope_kind=scope,
            )
            resolved_dir, _ = _resolve_within_dir(
                jailed_root.path,
                rel_path,
                allow_empty=True,
                escape_code="path_outside_root",
                allow_zwsp=(scope == "docs"),
            )
            canon_root_rel = _to_rel_posix(resolved_dir, underlying_root.path)
            return jailed_root, resolved_dir, canon_root_rel
        root, resolved_dir = resolve_safe_dir(rid, rel_path, allow_zwsp=(scope == "docs"))
        canon_root_rel = _to_rel_posix(resolved_dir, root.path)
        return root, resolved_dir, canon_root_rel

    jailed_root, underlying_root, _p_dir, _c_rel = _resolve_bound_jail(
        project_id,
        scope_kind=scope,
    )
    if rid != jailed_root.root_id:
        raise WorkspacePathError(
            f"Unknown workspace root for project scope: '{rid}'",
            code="unknown_root",
        )

    resolved_dir, _ = _resolve_within_dir(
        jailed_root.path,
        rel_path,
        allow_empty=True,
        escape_code="path_outside_root",
        allow_zwsp=(scope == "docs"),
    )
    canon_root_rel = _to_rel_posix(resolved_dir, underlying_root.path)
    return jailed_root, resolved_dir, canon_root_rel


def browse_project_directory(
    project_id: str,
    root_id: str,
    rel_path: str = "",
    *,
    branch: str = "main",
    max_entries: int = 500,
    is_admin: bool = False,
    scope_kind: str = "any",
) -> Dict[str, Any]:
    """List immediate safe child directories strictly inside `project_id`'s jail."""
    root, target_dir, canon_root_rel = resolve_project_safe_dir(
        project_id,
        root_id,
        rel_path,
        is_admin=is_admin,
        scope_kind=scope_kind,
    )
    canon_rel = _to_rel_posix(target_dir, root.path)
    parent_rel: Optional[str]
    if not canon_rel:
        parent_rel = None
    elif "/" in canon_rel:
        parent_rel = canon_rel.rsplit("/", 1)[0]
    else:
        parent_rel = ""

    is_git_here, git_branch_here = _detect_git_info(target_dir, root.path)
    built_ids, built_subpaths = _load_existing_sources(project_id)
    limit = max(1, int(max_entries))

    child_candidates: List[Tuple[str, Path]] = []
    try:
        with os.scandir(target_dir) as it:
            for entry in it:
                name = entry.name
                try:
                    if entry.is_symlink():
                        continue
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue

                if name in ALL_IGNORED_DIRS or name.lower() in _HIDDEN_SENSITIVE_DIRS:
                    continue
                if is_sensitive_filename(name):
                    continue

                try:
                    child_resolved = Path(entry.path).resolve(strict=True)
                except (OSError, RuntimeError):
                    continue
                if not child_resolved.is_relative_to(root.path):
                    continue
                if _is_forbidden_system_path(child_resolved):
                    continue

                child_candidates.append((name, child_resolved))
    except OSError as exc:
        raise WorkspacePathError(
            f"Unable to read directory: '{canon_rel or '.'}'",
            code="not_directory",
        ) from exc

    child_candidates.sort(key=lambda item: item[0].lower())
    truncated = len(child_candidates) > limit
    selected_children = child_candidates[:limit]

    entries: List[Dict[str, Any]] = []
    for name, child_path in selected_children:
        child_rel = _to_rel_posix(child_path, root.path)
        child_canon_rel = f"{canon_root_rel}/{name}" if canon_root_rel else name
        is_git, git_branch = _detect_git_info(child_path, root.path)
        suggested_source_id = _slugify_source_id(name)
        languages = _sample_directory_languages(child_path, root.path)
        already_built = (
            suggested_source_id.lower() in built_ids
            or child_rel in built_subpaths
            or child_canon_rel in built_subpaths
        )
        entries.append(
            {
                "name": name,
                "rel_path": child_rel,
                "is_git_repo": is_git,
                "git_branch": git_branch,
                "suggested_source_id": suggested_source_id,
                "languages": languages,
                "already_built": already_built,
            }
        )

    return {
        "root_id": root.root_id,
        "root_label": root.label,
        "rel_path": canon_rel,
        "parent_rel_path": parent_rel,
        "breadcrumbs": _build_breadcrumbs(root, canon_rel),
        "entries": entries,
        "truncated": truncated,
        "git_info": {
            "is_git_repo": is_git_here,
            "git_branch": git_branch_here,
        },
    }


def collect_project_safe_files(
    project_id: str,
    root_id: str,
    rel_path: str = "",
    *,
    is_admin: bool = False,
    scope_kind: str = "any",
    include_docs: bool = True,
    max_scan_files: int = 50000,
) -> Dict[str, Any]:
    """Collect vetted code and document `Path` lists inside `project_id`'s jail."""
    root, dir_path, canon_root_rel = resolve_project_safe_dir(
        project_id,
        root_id,
        rel_path,
        is_admin=is_admin,
        scope_kind=scope_kind,
    )
    scan = _scan_dir_within_root(
        root,
        dir_path,
        include_docs=include_docs,
        max_scan_files=max_scan_files,
    )
    return {
        "root_id": root.root_id,
        "canon_root_rel_path": canon_root_rel,
        "dir_path": scan["dir_path"],
        "git_branch": scan["git_branch"],
        "code_files": scan["code_files"],
        "doc_files": scan["doc_files"],
        "skipped_symlinks": scan["skipped_symlinks"],
        "skipped_sensitive": scan["skipped_sensitive"],
        "skipped_oversized": scan["skipped_oversized"],
        "truncated": scan["truncated"],
    }


def preview_project_directory(
    project_id: str,
    root_id: str,
    rel_path: str = "",
    *,
    is_admin: bool = False,
    scope_kind: str = "any",
    include_docs: bool = True,
    auto_split_docs: bool = True,
    max_scan_files: int = 50000,
) -> Dict[str, Any]:
    """Return a jail-scoped dry-run preview summary with zero parent/OS path leakage."""
    root, dir_path, _canon_root_rel = resolve_project_safe_dir(
        project_id,
        root_id,
        rel_path,
        is_admin=is_admin,
        scope_kind=scope_kind,
    )
    scan = _scan_dir_within_root(
        root,
        dir_path,
        include_docs=include_docs,
        max_scan_files=max_scan_files,
    )
    code_files: List[Path] = scan["code_files"]
    doc_files: List[Path] = scan["doc_files"]

    sample_code = [_to_rel_posix(p, dir_path) for p in code_files[:10]]
    sample_docs = [_to_rel_posix(p, dir_path) for p in doc_files[:10]]
    estimated_sec = max(
        1,
        round(len(code_files) * 0.08 + (len(doc_files) * 0.15 if auto_split_docs else 0.0)),
    )

    return {
        "root_id": root.root_id,
        "rel_path": scan["rel_path"],
        "suggested_source_id": _slugify_source_id(dir_path.name or root.label),
        "is_git_repo": scan["is_git_repo"],
        "git_branch": scan["git_branch"],
        "code_files_count": len(code_files),
        "doc_files_count": len(doc_files),
        "ignored_dirs_skipped": scan["ignored_dirs_skipped"],
        "skipped_symlinks": scan["skipped_symlinks"],
        "skipped_sensitive": scan["skipped_sensitive"],
        "skipped_oversized": scan["skipped_oversized"],
        "languages": scan["languages"],
        "truncated": scan["truncated"],
        "auto_split_docs": bool(auto_split_docs),
        "sample_code_files": sample_code,
        "sample_doc_files": sample_docs,
        "estimated_duration_sec": estimated_sec,
    }


def sanitize_upload_filename(raw_name: str) -> str:
    """Validate and sanitize an uploaded filename for safe disk persistence (`INV-UPL-04`)."""
    if not isinstance(raw_name, str) or not raw_name:
        raise WorkspacePathError("Uploaded filename is empty", code="invalid_path")
    if _has_forbidden_unicode_or_control(raw_name):
        raise WorkspacePathError(
            "Uploaded filename contains disallowed control, NUL, or BiDi characters",
            code="invalid_path",
        )

    stripped_sep = raw_name.replace("\\", "/")
    basename = Path(stripped_sep.split("/")[-1]).name.strip()
    if not basename or basename in (".", ".."):
        raise WorkspacePathError("Uploaded filename is invalid", code="invalid_path")

    nfkc_name = unicodedata.normalize("NFKC", basename)
    if nfkc_name.strip() in ("", ".", "..") or "/" in nfkc_name or "\\" in nfkc_name:
        raise WorkspacePathError("Uploaded filename is invalid", code="invalid_path")
    if _WIN_DRIVE_PREFIX_RE.match(basename) or _WIN_DRIVE_PREFIX_RE.match(nfkc_name):
        raise WorkspacePathError("Uploaded filename must not contain a drive prefix", code="invalid_path")
    if basename.endswith(".") or nfkc_name.endswith("."):
        raise WorkspacePathError("Uploaded filename must not end with '.'", code="invalid_path")
    if len(basename.encode("utf-8")) > 255:
        raise WorkspacePathError("Uploaded filename exceeds 255 bytes", code="invalid_path")

    stem = nfkc_name.split(".", 1)[0].rstrip(" ").lower()
    if stem in _WINDOWS_RESERVED_NAMES:
        raise WorkspacePathError(
            f"Uploaded filename uses reserved name '{stem}'",
            code="invalid_path",
        )

    if (
        basename.lower() in _BLOCKED_DIRECT_SEGMENTS
        or nfkc_name.lower() in _BLOCKED_DIRECT_SEGMENTS
        or is_sensitive_filename(basename)
        or is_sensitive_filename(nfkc_name)
    ):
        raise WorkspacePathError(
            f"Uploaded filename is blocked by sensitive file policy: '{basename}'",
            code="invalid_path",
        )

    return basename


def _validate_fixed_folder_segments(fixed_folder_rel: str) -> List[str]:
    from .doc_taxonomy import ALL_DOC_GROUP_IDS

    segments, _ = _validate_and_split_rel_segments(
        fixed_folder_rel,
        allow_empty=False,
        escape_code="path_outside_root",
        allow_leading_slash=True,
    )
    if segments[0] not in ALL_DOC_GROUP_IDS:
        raise WorkspacePathError(
            f"Folder must start with a fixed taxonomy group: '{segments[0]}'",
            code="invalid_path",
        )
    for seg in segments:
        seg_nfkc = unicodedata.normalize("NFKC", seg)
        if seg.startswith(".") or seg_nfkc.startswith("."):
            raise WorkspacePathError(
                f"Hidden directory segment blocked: '{seg}'",
                code="invalid_path",
            )
    return segments


def _safe_open_or_mkdir_chain(base_dir: Path, segments: List[str]) -> int:
    """Open `base_dir` and safely walk/create `segments` using `O_NOFOLLOW` dir_fds."""
    o_dir = getattr(os, "O_DIRECTORY", 0)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        cur_fd = os.open(str(base_dir), os.O_RDONLY | o_dir | o_nofollow)
    except OSError as exc:
        if exc.errno == errno.ELOOP or base_dir.is_symlink():
            raise WorkspacePathError(
                "Symlink workspace base directory blocked",
                code="symlink_escape_blocked",
            ) from exc
        raise WorkspacePathError(
            "Unable to open project docs directory",
            code="not_directory",
        ) from exc

    for seg in segments:
        try:
            os.mkdir(seg, 0o750, dir_fd=cur_fd)
        except FileExistsError:
            pass
        except OSError as exc:
            os.close(cur_fd)
            raise WorkspacePathError(
                f"Unable to create directory segment '{seg}'",
                code="invalid_path",
            ) from exc

        try:
            next_fd = os.open(seg, os.O_RDONLY | o_dir | o_nofollow, dir_fd=cur_fd)
        except OSError as exc:
            is_link = False
            try:
                st = os.lstat(seg, dir_fd=cur_fd)
                is_link = stat.S_ISLNK(st.st_mode)
            except OSError:
                pass
            os.close(cur_fd)
            if is_link or exc.errno == errno.ELOOP:
                raise WorkspacePathError(
                    f"Symlink path segment blocked: '{seg}'",
                    code="symlink_escape_blocked",
                ) from exc
            if exc.errno == errno.ENOTDIR:
                raise WorkspacePathError(
                    f"Path segment is not a directory: '{seg}'",
                    code="not_directory",
                ) from exc
            raise WorkspacePathError(
                f"Unable to open directory segment '{seg}'",
                code="invalid_path",
            ) from exc

        os.close(cur_fd)
        cur_fd = next_fd

    return cur_fd


def _ensure_docs_jail_dir(project_id: str) -> Path:
    """Resolve the project's bound docs jail dir (always `is_admin=False` per `INV-UPL-04`)."""
    try:
        jailed_root, _resolved_dir, _canon = resolve_project_safe_dir(
            project_id,
            "project",
            "",
            is_admin=False,
            scope_kind="docs",
        )
        return jailed_root.path
    except WorkspacePathError as exc:
        if exc.code != "not_directory":
            raise
        info = get_project_workspace_binding(project_id)
        docs_rel = info.get("docs_rel_path") if info else None
        if not docs_rel:
            raise
        jailed_proj, underlying_root, project_dir, canon_proj_rel = _resolve_bound_jail(
            project_id,
            scope_kind="any",
            binding=info,
        )
        docs_segs, _ = _validate_and_split_rel_segments(
            docs_rel,
            allow_empty=False,
            escape_code="path_outside_root",
            allow_zwsp=True,
        )
        proj_segs = [s for s in canon_proj_rel.split("/") if s]
        if docs_segs[: len(proj_segs)] != proj_segs:
            raise WorkspacePathError(
                "Scoped docs directory escapes bound project directory",
                code="path_outside_root",
            )
        sub_segs = docs_segs[len(proj_segs) :]
        for seg in sub_segs:
            seg_nfkc = unicodedata.normalize("NFKC", seg)
            if seg.startswith(".") or seg_nfkc.startswith("."):
                raise WorkspacePathError(
                    f"Hidden directory segment blocked: '{seg}'",
                    code="invalid_path",
                )
        if sub_segs:
            fd = _safe_open_or_mkdir_chain(project_dir, sub_segs)
            os.close(fd)
        jailed_root, _resolved_dir, _canon = resolve_project_safe_dir(
            project_id,
            "project",
            "",
            is_admin=False,
            scope_kind="docs",
        )
        if not jailed_root.path.is_relative_to(project_dir) or not jailed_root.path.is_relative_to(underlying_root.path):
            raise WorkspacePathError(
                "Scoped docs directory escapes bound project directory",
                code="path_outside_root",
            )
        return jailed_root.path


def atomic_write_safe_file(
    project_id: str,
    fixed_folder_rel: str,
    filename: str,
    data: Union[bytes, bytearray, memoryview],
) -> Dict[str, Any]:
    """Atomically write uploaded bytes strictly inside `<bound_docs_dir>/<fixed_folder_rel>/<safe_filename>`.

    Enforces `INV-UPL-04` for BOTH non-admin and admin callers:
    - Resolves bound docs dir with `is_admin=False, scope_kind="docs"`.
    - Creates intermediate fixed taxonomy folders segment-by-segment with `O_NOFOLLOW`.
    - Writes sibling temp file with `O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW` (`0o640`), `fsync`.
    - Blocks symlink destination via `lstat(..., dir_fd=...)` before `os.replace()`.
    - Never returns raw host OS paths.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data must be bytes-like")
    payload = bytes(data)

    if not get_allowed_workspace_roots():
        raise WorkspaceRootUnconfiguredError("PB_PROJECT_WORKSPACE_ROOT is not configured")

    safe_name = sanitize_upload_filename(filename)
    folder_segments = _validate_fixed_folder_segments(fixed_folder_rel)
    docs_dir = _ensure_docs_jail_dir(project_id)

    dir_fd = _safe_open_or_mkdir_chain(docs_dir, folder_segments)
    tmp_name: Optional[str] = None
    tmp_fd: Optional[int] = None
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_binary = getattr(os, "O_BINARY", 0)
    write_flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | o_nofollow | o_binary

    def _check_dest_not_symlink() -> None:
        try:
            st = os.lstat(safe_name, dir_fd=dir_fd)
        except FileNotFoundError:
            return
        if stat.S_ISLNK(st.st_mode):
            raise WorkspacePathError(
                f"Destination symlink overwrite blocked: '{safe_name}'",
                code="symlink_escape_blocked",
            )
        if stat.S_ISDIR(st.st_mode):
            raise WorkspacePathError(
                f"Destination path is a directory: '{safe_name}'",
                code="not_directory",
            )
        if not stat.S_ISREG(st.st_mode):
            raise WorkspacePathError(
                f"Destination path is not a regular file: '{safe_name}'",
                code="invalid_path",
            )

    try:
        _check_dest_not_symlink()

        for _ in range(8):
            candidate = f".pb-tmp-{uuid.uuid4().hex}"
            try:
                tmp_fd = os.open(candidate, write_flags, 0o640, dir_fd=dir_fd)
                tmp_name = candidate
                break
            except FileExistsError:
                continue
        if tmp_fd is None or tmp_name is None:
            raise WorkspacePathError("Unable to allocate temporary upload file", code="invalid_path")

        view = memoryview(payload)
        while view:
            written = os.write(tmp_fd, view)
            if written <= 0:
                raise OSError("Short write while persisting uploaded file")
            view = view[written:]
        os.fsync(tmp_fd)
        os.close(tmp_fd)
        tmp_fd = None

        _check_dest_not_symlink()
        os.replace(tmp_name, safe_name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        tmp_name = None

        try:
            os.fsync(dir_fd)
        except OSError:
            pass
    finally:
        if tmp_fd is not None:
            try:
                os.close(tmp_fd)
            except OSError:
                pass
        if tmp_name is not None:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass
        os.close(dir_fd)

    disk_rel_path = "/".join(folder_segments + [safe_name])
    return {
        "disk_synced": True,
        "disk_rel_path": disk_rel_path,
        "filename": safe_name,
        "bytes_written": len(payload),
    }


def write_uploaded_file_to_project_disk(
    project_id: str,
    fixed_folder_rel: str,
    filename: str,
    data: Union[bytes, bytearray, memoryview],
) -> Dict[str, Any]:
    """Alias for :func:`atomic_write_safe_file` (`INV-UPL-04`)."""
    return atomic_write_safe_file(project_id, fixed_folder_rel, filename, data)


__all__ = [
    "ALL_IGNORED_DIRS",
    "MAX_SAFE_FILE_BYTES",
    "VALID_PATH_ERROR_CODES",
    "VALID_SCOPE_KINDS",
    "ProjectWorkspaceNotBoundError",
    "WorkspacePathError",
    "WorkspaceRoot",
    "WorkspaceRootUnconfiguredError",
    "atomic_write_safe_file",
    "browse_directory",
    "browse_project_directory",
    "collect_project_safe_files",
    "collect_safe_files",
    "get_allowed_workspace_roots",
    "get_project_scoped_roots",
    "get_project_workspace_binding",
    "is_sensitive_filename",
    "preview_directory",
    "preview_project_directory",
    "resolve_project_safe_dir",
    "resolve_safe_dir",
    "sanitize_upload_filename",
    "write_uploaded_file_to_project_disk",
]
