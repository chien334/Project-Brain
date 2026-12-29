# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Project-jailed workflow artifact storage with strict magic-byte validation.

Implements Phase 2 artifact handling (``INV-WF-06``, ``INV-WF-11``, Plan §2.4):
- Strict content-type, extension, and magic-byte verification:
  - ``image/png`` (``\\x89PNG\\r\\n\\x1a\\n``)
  - ``image/jpeg`` (``\\xff\\xd8\\xff``)
  - ``image/webp`` (``RIFF....WEBP``)
  - ``application/json`` (valid UTF-8 JSON, no NUL bytes)
  - ``text/plain`` (valid UTF-8 text, no NUL bytes, blocks ``<svg``, ``<script``,
    ``<!doctype html``, ``<html``, ``<iframe``, ``<object``, ``<embed``)
- Explicitly rejects ``image/svg+xml``, ``text/html``, active script/markup files,
  and spoofed extensions/magic bytes with ``ArtifactError(code="unsupported_artifact_type", status_code=400)``.
- Enforces ``PB_WF_MAX_SCREENSHOT_BYTES`` (default 5 MiB) -> ``413 artifact_too_large``.
- Stores raw bytes + ``.meta.json`` sidecar strictly inside
  ``PB_WF_ARTIFACTS_ROOT / <project_id> / <run_id> /`` via
  ``resolve_project_jailed_path()``, returning ``403`` on cross-project access
  and ``404`` when missing.
- Safe retention cleanup via ``purge_expired_artifacts(retention_days)``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import time
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException

from ..core.config import env, pb_getenv
from ..server.security_guards import (
    resolve_project_jailed_path,
    sanitize_download_filename,
    sanitize_project_slug,
)

logger = logging.getLogger("projectbrain.workflows.artifacts")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_MAX_ARTIFACT_BYTES: int = 5 * 1024 * 1024  # 5 MiB
DEFAULT_RETENTION_DAYS: int = 30
DEFAULT_ARTIFACTS_ROOT: str = "./data/workflow_artifacts"

ARTIFACT_ID_RE = re.compile(r"^art_[0-9a-f]{16,64}$")
SAFE_SLUG_RE = re.compile(r"^[a-zA-Z0-9._-]{1,128}$")

ALLOWED_ARTIFACT_CONTENT_TYPES: frozenset[str] = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/webp",
        "application/json",
        "text/plain",
    }
)

_CANONICAL_EXT_BY_TYPE: Dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "application/json": ".json",
    "text/plain": ".txt",
}

_ALLOWED_EXTS_BY_TYPE: Dict[str, frozenset[str]] = {
    "image/png": frozenset({".png"}),
    "image/jpeg": frozenset({".jpg", ".jpeg"}),
    "image/webp": frozenset({".webp"}),
    "application/json": frozenset({".json"}),
    "text/plain": frozenset({".txt", ".log", ".csv"}),
}

_FORBIDDEN_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".svg",
        ".svgz",
        ".html",
        ".htm",
        ".xhtml",
        ".xml",
        ".js",
        ".mjs",
        ".cjs",
        ".css",
        ".exe",
        ".dll",
        ".bat",
        ".cmd",
        ".ps1",
        ".sh",
    }
)

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"

_DANGEROUS_TEXT_MARKUP_RE = re.compile(
    r"<\s*(?:svg|script|html|iframe|object|embed)\b|<!\s*doctype\s+html\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Exception
# ---------------------------------------------------------------------------


class ArtifactError(ValueError):
    """Structured error raised on invalid, oversized, missing, or cross-project artifacts."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "artifact_error",
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = int(status_code)


# ---------------------------------------------------------------------------
# Dynamic Configuration Helpers
# ---------------------------------------------------------------------------


def _get_artifacts_root() -> Path:
    raw = pb_getenv("PB_WF_ARTIFACTS_ROOT")
    if raw is not None and str(raw).strip():
        return Path(str(raw).strip())
    fallback = getattr(env, "wf_artifacts_root", DEFAULT_ARTIFACTS_ROOT) or DEFAULT_ARTIFACTS_ROOT
    return Path(str(fallback).strip())


def _get_max_artifact_bytes() -> int:
    raw = pb_getenv("PB_WF_MAX_SCREENSHOT_BYTES")
    if raw is not None and str(raw).strip():
        try:
            parsed = int(str(raw).strip())
            if parsed > 0:
                return parsed
        except (TypeError, ValueError):
            pass
    fallback = getattr(env, "wf_max_screenshot_bytes", DEFAULT_MAX_ARTIFACT_BYTES)
    try:
        parsed_fb = int(fallback)
        return parsed_fb if parsed_fb > 0 else DEFAULT_MAX_ARTIFACT_BYTES
    except (TypeError, ValueError):
        return DEFAULT_MAX_ARTIFACT_BYTES


def _get_default_retention_days() -> int:
    raw = pb_getenv("PB_WF_ARTIFACT_RETENTION_DAYS")
    if raw is not None and str(raw).strip():
        try:
            parsed = int(str(raw).strip())
            if parsed >= 0:
                return parsed
        except (TypeError, ValueError):
            pass
    fallback = getattr(env, "wf_artifact_retention_days", DEFAULT_RETENTION_DAYS)
    try:
        parsed_fb = int(fallback)
        return parsed_fb if parsed_fb >= 0 else DEFAULT_RETENTION_DAYS
    except (TypeError, ValueError):
        return DEFAULT_RETENTION_DAYS


# ---------------------------------------------------------------------------
# Validation Helpers
# ---------------------------------------------------------------------------


def _validate_safe_id(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise ArtifactError(f"{name} must be a non-empty string.", code=f"invalid_{name}", status_code=400)
    cleaned = value.strip()
    if (
        not cleaned
        or cleaned in (".", "..")
        or ".." in cleaned
        or not SAFE_SLUG_RE.fullmatch(cleaned)
    ):
        raise ArtifactError(
            f"Invalid {name}: must match {SAFE_SLUG_RE.pattern} without path traversal.",
            code=f"invalid_{name}",
            status_code=400,
        )
    return cleaned


def _normalize_content_type(content_type: Any) -> str:
    if not isinstance(content_type, str) or not content_type.strip():
        raise ArtifactError(
            "Artifact content_type is required.",
            code="unsupported_artifact_type",
            status_code=400,
        )
    base = content_type.split(";", 1)[0].strip().lower()
    if base not in ALLOWED_ARTIFACT_CONTENT_TYPES:
        raise ArtifactError(
            f"Unsupported artifact content_type '{base}'.",
            code="unsupported_artifact_type",
            status_code=400,
        )
    return base


def _validate_filename_and_extension(filename: Any, norm_content_type: str) -> Tuple[str, str]:
    """Sanitize filename and enforce extension alignment with ``norm_content_type``."""
    if not isinstance(filename, str) or not filename.strip() or "\x00" in filename:
        raise ArtifactError(
            "Artifact filename must be a non-empty string.",
            code="invalid_artifact_filename",
            status_code=400,
        )
    # Strip any client-supplied directory components before sanitizing.
    leaf = PurePosixPath(filename.strip().replace("\\", "/")).name
    safe_name = sanitize_download_filename(leaf)
    if not safe_name or safe_name in (".", ".."):
        raise ArtifactError(
            "Artifact filename is invalid after sanitization.",
            code="invalid_artifact_filename",
            status_code=400,
        )

    ext = Path(safe_name).suffix.lower()
    if ext in _FORBIDDEN_EXTENSIONS:
        raise ArtifactError(
            f"Artifact file extension '{ext}' is forbidden.",
            code="unsupported_artifact_type",
            status_code=400,
        )

    allowed_exts = _ALLOWED_EXTS_BY_TYPE[norm_content_type]
    if ext:
        if ext not in allowed_exts:
            raise ArtifactError(
                f"Artifact extension '{ext}' does not match content_type '{norm_content_type}'.",
                code="unsupported_artifact_type",
                status_code=400,
            )
    else:
        ext = _CANONICAL_EXT_BY_TYPE[norm_content_type]
        safe_name = f"{safe_name}{ext}"

    return safe_name[:128], _CANONICAL_EXT_BY_TYPE[norm_content_type]


def _validate_magic_and_payload(raw: bytes, norm_content_type: str) -> None:
    """Strictly verify magic bytes or UTF-8/JSON content safety (INV-WF-11)."""
    if norm_content_type == "image/png":
        if not raw.startswith(_PNG_MAGIC):
            raise ArtifactError(
                "Invalid PNG magic bytes.",
                code="unsupported_artifact_type",
                status_code=400,
            )
        return

    if norm_content_type == "image/jpeg":
        if not raw.startswith(_JPEG_MAGIC):
            raise ArtifactError(
                "Invalid JPEG magic bytes.",
                code="unsupported_artifact_type",
                status_code=400,
            )
        return

    if norm_content_type == "image/webp":
        if len(raw) < 12 or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
            raise ArtifactError(
                "Invalid WEBP magic bytes.",
                code="unsupported_artifact_type",
                status_code=400,
            )
        return

    if norm_content_type == "application/json":
        if b"\x00" in raw:
            raise ArtifactError(
                "Binary NUL bytes are not allowed in JSON artifacts.",
                code="unsupported_artifact_type",
                status_code=400,
            )
        try:
            text = raw.decode("utf-8")
            json.loads(text)
        except Exception as exc:
            raise ArtifactError(
                f"Invalid UTF-8 JSON artifact payload: {exc}",
                code="unsupported_artifact_type",
                status_code=400,
            ) from exc
        return

    if norm_content_type == "text/plain":
        if b"\x00" in raw:
            raise ArtifactError(
                "Binary NUL bytes are not allowed in text/plain artifacts.",
                code="unsupported_artifact_type",
                status_code=400,
            )
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ArtifactError(
                "text/plain artifact must be valid UTF-8.",
                code="unsupported_artifact_type",
                status_code=400,
            ) from exc
        if _DANGEROUS_TEXT_MARKUP_RE.search(text):
            raise ArtifactError(
                "Active HTML/SVG/script markup is forbidden in text/plain artifacts.",
                code="unsupported_artifact_type",
                status_code=400,
            )
        return

    raise ArtifactError(
        f"Unsupported artifact content_type '{norm_content_type}'.",
        code="unsupported_artifact_type",
        status_code=400,
    )


def _jail_path(root: Path, project_id: str, relative_name: str) -> Path:
    try:
        return resolve_project_jailed_path(
            root,
            project_id,
            relative_name,
            allow_subdirs=True,
        )
    except HTTPException as exc:
        raise ArtifactError(
            str(exc.detail),
            code="invalid_artifact_path",
            status_code=int(exc.status_code),
        ) from exc


def _read_meta_file(meta_path: Path) -> Optional[Dict[str, Any]]:
    try:
        if meta_path.is_symlink() or not meta_path.is_file():
            return None
        parsed = json.loads(meta_path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _find_meta_in_project_dir(project_dir: Path, meta_filename: str, root_resolved: Path) -> Optional[Path]:
    """Search ``project_dir/<run_id>/<meta_filename>`` without following symlinks."""
    if not project_dir.exists() or project_dir.is_symlink() or not project_dir.is_dir():
        return None
    try:
        proj_resolved = project_dir.resolve()
        if not proj_resolved.is_relative_to(root_resolved):
            return None
    except OSError:
        return None

    try:
        entries = list(project_dir.iterdir())
    except OSError:
        return None

    for run_dir in entries:
        if run_dir.is_symlink() or not run_dir.is_dir():
            continue
        candidate = run_dir / meta_filename
        if candidate.is_symlink() or not candidate.is_file():
            continue
        try:
            cand_resolved = candidate.resolve()
            if cand_resolved.is_relative_to(proj_resolved):
                return cand_resolved
        except OSError:
            continue
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def store_artifact(
    *,
    project_id: str,
    run_id: str,
    step_run_id: str,
    filename: str,
    data: bytes,
    content_type: str,
) -> Dict[str, Any]:
    """Validate and store a workflow artifact inside the project filesystem jail."""
    if not isinstance(project_id, str) or not project_id.strip():
        raise ArtifactError("project_id is required.", code="invalid_project_id", status_code=400)
    clean_project_id = project_id.strip()
    try:
        sanitize_project_slug(clean_project_id)
    except HTTPException as exc:
        raise ArtifactError(str(exc.detail), code="invalid_project_id", status_code=400) from exc

    clean_run_id = _validate_safe_id(run_id, "run_id")
    clean_step_run_id = _validate_safe_id(step_run_id, "step_run_id")

    if not isinstance(data, (bytes, bytearray)):
        raise ArtifactError("Artifact data must be bytes.", code="invalid_artifact_payload", status_code=400)
    raw = bytes(data)
    if len(raw) == 0:
        raise ArtifactError("Artifact payload must not be empty.", code="empty_artifact", status_code=400)

    max_bytes = _get_max_artifact_bytes()
    if len(raw) > max_bytes:
        raise ArtifactError(
            f"Artifact size {len(raw)} bytes exceeds limit of {max_bytes} bytes.",
            code="artifact_too_large",
            status_code=413,
        )

    norm_type = _normalize_content_type(content_type)
    safe_filename, canonical_ext = _validate_filename_and_extension(filename, norm_type)
    _validate_magic_and_payload(raw, norm_type)

    artifact_id = f"art_{secrets.token_hex(16)}"
    stored_filename = f"{artifact_id}{canonical_ext}"
    meta_filename = f"{artifact_id}.meta.json"
    sha256_hex = hashlib.sha256(raw).hexdigest()
    created_at = int(time.time())

    root = _get_artifacts_root()
    root.mkdir(parents=True, exist_ok=True)

    blob_path = _jail_path(root, clean_project_id, f"{clean_run_id}/{stored_filename}")
    meta_path = _jail_path(root, clean_project_id, f"{clean_run_id}/{meta_filename}")

    blob_path.parent.mkdir(parents=True, exist_ok=True)
    # Re-validate after mkdir to defeat symlink races on newly created parent dirs.
    blob_path = _jail_path(root, clean_project_id, f"{clean_run_id}/{stored_filename}")
    meta_path = _jail_path(root, clean_project_id, f"{clean_run_id}/{meta_filename}")

    meta_record: Dict[str, Any] = {
        "artifact_id": artifact_id,
        "project_id": clean_project_id,
        "run_id": clean_run_id,
        "step_run_id": clean_step_run_id,
        "filename": safe_filename,
        "stored_filename": stored_filename,
        "content_type": norm_type,
        "size_bytes": len(raw),
        "sha256": sha256_hex,
        "created_at": created_at,
    }

    blob_path.write_bytes(raw)
    meta_path.write_text(
        json.dumps(meta_record, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )

    return {
        "artifact_id": artifact_id,
        "project_id": clean_project_id,
        "run_id": clean_run_id,
        "step_run_id": clean_step_run_id,
        "filename": safe_filename,
        "content_type": norm_type,
        "size_bytes": len(raw),
        "sha256": sha256_hex,
        "created_at": created_at,
    }


def open_artifact_jailed(artifact_id: str, *, project_id: str) -> Tuple[Path, str, str]:
    """Verify project ownership and return ``(safe_path, content_type, safe_filename)``.

    Raises:
    - ``ArtifactError(status_code=400)`` on malformed ``artifact_id`` or ``project_id``.
    - ``ArtifactError(status_code=403)`` when the artifact belongs to another project.
    - ``ArtifactError(status_code=404)`` when the artifact does not exist.
    """
    if not isinstance(artifact_id, str) or not ARTIFACT_ID_RE.fullmatch(artifact_id.strip()):
        raise ArtifactError(
            "Invalid artifact_id format.",
            code="invalid_artifact_id",
            status_code=400,
        )
    clean_art_id = artifact_id.strip()

    if not isinstance(project_id, str) or not project_id.strip():
        raise ArtifactError("project_id is required.", code="invalid_project_id", status_code=400)
    clean_project_id = project_id.strip()
    try:
        proj_slug = sanitize_project_slug(clean_project_id)
    except HTTPException as exc:
        raise ArtifactError(str(exc.detail), code="invalid_project_id", status_code=400) from exc

    root = _get_artifacts_root()
    if not root.exists() or root.is_symlink() or not root.is_dir():
        raise ArtifactError(
            f"Artifact '{clean_art_id}' not found.",
            code="artifact_not_found",
            status_code=404,
        )

    root_resolved = root.resolve()
    meta_filename = f"{clean_art_id}.meta.json"
    own_proj_dir = root_resolved / proj_slug

    meta_path = _find_meta_in_project_dir(own_proj_dir, meta_filename, root_resolved)
    if meta_path is not None:
        meta = _read_meta_file(meta_path)
        if not meta:
            raise ArtifactError(
                f"Artifact '{clean_art_id}' metadata is unreadable.",
                code="artifact_not_found",
                status_code=404,
            )
        if str(meta.get("project_id") or "") != clean_project_id:
            raise ArtifactError(
                "Artifact belongs to a different project.",
                code="artifact_forbidden",
                status_code=403,
            )
        run_id = _validate_safe_id(meta.get("run_id"), "run_id")
        stored_name = str(meta.get("stored_filename") or "").strip()
        if not stored_name or "/" in stored_name or "\\" in stored_name or ".." in stored_name:
            raise ArtifactError(
                "Artifact metadata contains invalid stored filename.",
                code="artifact_not_found",
                status_code=404,
            )
        safe_path = _jail_path(root_resolved, clean_project_id, f"{run_id}/{stored_name}")
        if safe_path.is_symlink() or not safe_path.is_file():
            raise ArtifactError(
                f"Artifact '{clean_art_id}' payload file is missing.",
                code="artifact_not_found",
                status_code=404,
            )
        content_type = _normalize_content_type(meta.get("content_type"))
        safe_filename = sanitize_download_filename(str(meta.get("filename") or stored_name))
        return safe_path, content_type, safe_filename

    # Check if the artifact exists under another project to return explicit 403.
    try:
        proj_dirs = list(root_resolved.iterdir())
    except OSError:
        proj_dirs = []
    for other_dir in proj_dirs:
        if other_dir.name == proj_slug or other_dir.is_symlink() or not other_dir.is_dir():
            continue
        other_meta = _find_meta_in_project_dir(other_dir, meta_filename, root_resolved)
        if other_meta is not None:
            raise ArtifactError(
                "Access denied: artifact belongs to a different project.",
                code="artifact_forbidden",
                status_code=403,
            )

    raise ArtifactError(
        f"Artifact '{clean_art_id}' not found.",
        code="artifact_not_found",
        status_code=404,
    )


def purge_expired_artifacts(retention_days: Optional[int] = None) -> int:
    """Safely remove expired artifact files inside ``PB_WF_ARTIFACTS_ROOT``."""
    eff_days = _get_default_retention_days() if retention_days is None else retention_days
    if isinstance(eff_days, bool) or not isinstance(eff_days, int) or eff_days < 0:
        raise ArtifactError(
            "retention_days must be a non-negative integer.",
            code="invalid_retention_days",
            status_code=400,
        )

    root = _get_artifacts_root()
    if not root.exists() or root.is_symlink() or not root.is_dir():
        return 0

    root_resolved = root.resolve()
    cutoff = time.time() - (eff_days * 86400)
    deleted_count = 0

    try:
        proj_dirs = list(root_resolved.iterdir())
    except OSError:
        return 0

    for proj_dir in proj_dirs:
        if proj_dir.is_symlink() or not proj_dir.is_dir():
            continue
        try:
            proj_resolved = proj_dir.resolve()
            if not proj_resolved.is_relative_to(root_resolved):
                continue
            run_dirs = list(proj_resolved.iterdir())
        except OSError:
            continue

        for run_dir in run_dirs:
            if run_dir.is_symlink() or not run_dir.is_dir():
                continue
            try:
                run_resolved = run_dir.resolve()
                if not run_resolved.is_relative_to(proj_resolved):
                    continue
                files = list(run_resolved.iterdir())
            except OSError:
                continue

            handled_paths: set[Path] = set()
            for entry in files:
                if entry.is_symlink() or not entry.is_file():
                    continue
                if not entry.name.endswith(".meta.json"):
                    continue
                handled_paths.add(entry)
                meta = _read_meta_file(entry)
                blob_path: Optional[Path] = None
                if meta and isinstance(meta.get("stored_filename"), str):
                    cand_name = meta["stored_filename"].strip()
                    if cand_name and "/" not in cand_name and "\\" not in cand_name and ".." not in cand_name:
                        cand_blob = run_resolved / cand_name
                        if not cand_blob.is_symlink() and cand_blob.is_file():
                            blob_path = cand_blob
                            handled_paths.add(cand_blob)

                timestamps: list[float] = []
                try:
                    timestamps.append(entry.stat().st_mtime)
                except OSError:
                    pass
                if blob_path is not None:
                    try:
                        timestamps.append(blob_path.stat().st_mtime)
                    except OSError:
                        pass
                if meta and isinstance(meta.get("created_at"), (int, float)):
                    timestamps.append(float(meta["created_at"]))

                effective_ts = min(timestamps) if timestamps else 0.0
                if effective_ts <= cutoff:
                    removed_any = False
                    if blob_path is not None:
                        try:
                            blob_path.unlink(missing_ok=True)
                            removed_any = True
                        except OSError:
                            pass
                    try:
                        entry.unlink(missing_ok=True)
                        removed_any = True
                    except OSError:
                        pass
                    if removed_any:
                        deleted_count += 1

            # Clean up any orphaned raw files without a .meta.json sidecar.
            for entry in files:
                if entry in handled_paths or entry.is_symlink() or not entry.is_file():
                    continue
                try:
                    if entry.stat().st_mtime <= cutoff:
                        entry.unlink(missing_ok=True)
                        deleted_count += 1
                except OSError:
                    pass

            # Remove empty run_dir safely.
            try:
                if not any(run_resolved.iterdir()):
                    run_resolved.rmdir()
            except OSError:
                pass

        # Remove empty proj_dir safely.
        try:
            if not any(proj_resolved.iterdir()):
                proj_resolved.rmdir()
        except OSError:
            pass

    return deleted_count


__all__ = [
    "ALLOWED_ARTIFACT_CONTENT_TYPES",
    "ARTIFACT_ID_RE",
    "DEFAULT_ARTIFACTS_ROOT",
    "DEFAULT_MAX_ARTIFACT_BYTES",
    "DEFAULT_RETENTION_DAYS",
    "ArtifactError",
    "open_artifact_jailed",
    "purge_expired_artifacts",
    "store_artifact",
]
