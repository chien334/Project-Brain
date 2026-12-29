# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""
Hierarchical Structure-Aware Chunker, Multi-Signal Cross-Linker, and Unified KB Builder.

Part of Hybrid Graphify Engine v1.5.0 (PLAN-UNIFIED-KB-02).
Implements AC-KB-03 through AC-KB-09:
- Hierarchical document chunking preserving code fences and markdown tables
- Multi-key symbol, route, MCP, and CLI indexer
- Bidirectional cross-linking (EXTRACTED 1.0, INFERRED 0.60-0.90)
- Code-doc drift detection (signature mismatch, removed symbols, mtime)
- HSG cognitive memory and associative waypoints persistence
- Unified traceability inspector (trace_code_and_docs)
- Repository-wide coverage analytics (get_kb_coverage_report)
"""

from __future__ import annotations

import ast
import asyncio
import concurrent.futures
import hashlib
import inspect
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union
from pydantic import BaseModel, Field

from projectbrain.graphify_engine.models import (
    GraphDelta,
    GraphEdge,
    GraphHyperedge,
    GraphNode,
)
from projectbrain.graphify_engine.store import GraphStore, get_graph_store
from projectbrain.graphify_engine.extractor import GraphifyExtractor
from projectbrain.graphify_engine.doc_pipeline import (
    DocumentPipeline,
    OFFICE_EXTENSIONS,
    PAPER_EXTENSIONS,
)
try:
    from projectbrain.graphify_engine.doc_pipeline import DOC_TEXT_EXTENSIONS
except ImportError:
    DOC_TEXT_EXTENSIONS = {".md", ".markdown", ".txt", ".rst", ".adoc"}
from projectbrain.memory.hsg import add_hsg_memory
from projectbrain.core.db import db
from projectbrain.core.config import env
from projectbrain.core.tenant_manager import tenant_context

logger = logging.getLogger("kb_linker")
logger.setLevel(logging.INFO)


class KBBuildCancelledError(RuntimeError):
    """Raised when a unified KB build is cancelled cooperatively."""


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return max(minimum, int(raw))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float, minimum: float = 0.0) -> float:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return max(minimum, float(raw))
    except (TypeError, ValueError):
        return default


HEAVY_IGNORED_DIRS: Set[str] = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "dist",
    "build",
    "out",
    "out-tsc",
    "target",
    "bin",
    "obj",
    "vendor",
    "coverage",
    ".next",
    ".nuxt",
    "worktrees",
    "graphify-out",
    "wwwroot",
    ".idea",
    ".vscode",
    ".codegraph",
    ".projectbrain",
    ".agents",
    ".agent",
    ".gemini",
    "tools",
    "orchestrator",
}

DEFAULT_PRUNED_REL_PREFIXES: Tuple[str, ...] = (
    "docs/kb/wiki",
    "docs/kb/exports",
    "docs/kb/GRAPH_REPORT.md",
)

SOURCE_EXTENSIONS: Set[str] = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".cs",
    ".go",
    ".java",
    ".rb",
}

MULTILANG_SOURCE_EXTENSIONS: Set[str] = SOURCE_EXTENSIONS - {".py"}

DOC_EXTENSIONS: Set[str] = (
    set(DOC_TEXT_EXTENSIONS)
    | {".md", ".markdown", ".txt", ".rst", ".adoc"}
    | set(OFFICE_EXTENSIONS)
    | set(PAPER_EXTENSIONS)
)

DEFAULT_MAX_SOURCE_FILES: int = _env_int("PB_KB_MAX_SOURCE_FILES", 5000)
DEFAULT_MAX_DOC_FILES: int = _env_int("PB_KB_MAX_DOC_FILES", 500)
DEFAULT_MAX_FILE_BYTES: int = _env_int("PB_KB_MAX_FILE_BYTES", 10 * 1024 * 1024)
DEFAULT_MAX_WAYPOINTS: int = _env_int("PB_KB_MAX_WAYPOINTS", 5000, minimum=0)
DEFAULT_MAX_CHUNKS_PER_SYMBOL_WP: int = _env_int("PB_KB_MAX_CHUNKS_PER_SYMBOL_WP", 10, minimum=1)
DEFAULT_EMBED_TIMEOUT_SECONDS: float = _env_float("PB_KB_EMBED_TIMEOUT_SECONDS", 10.0, minimum=0.1)

_CONTROL_KEYWORDS: Set[str] = {
    "if", "for", "while", "switch", "catch", "return", "throw", "new",
    "using", "lock", "foreach", "elif", "else", "try", "finally", "typeof",
    "sizeof", "nameof", "await", "yield", "super", "this", "function", "class",
}


def _check_cancelled(cancel_event: Optional[threading.Event], phase: str = "") -> None:
    if cancel_event is not None and cancel_event.is_set():
        msg = f"KB build cancelled during {phase}" if phase else "KB build cancelled"
        raise KBBuildCancelledError(msg)


def _emit_progress(
    progress_callback: Optional[Callable[[int, str, str], None]],
    percent: int,
    stage: str,
    message: str,
) -> None:
    if progress_callback is None:
        return
    try:
        pct = max(0, min(100, int(percent)))
        progress_callback(pct, stage, message)
    except Exception as exc:
        logger.debug("progress_callback ignored error: %s", exc)


def _normalize_rel_path(raw_path: Optional[str]) -> Optional[str]:
    """Normalize a workspace-relative POSIX path, rejecting absolute or traversal paths."""
    if raw_path is None:
        return None
    val = str(raw_path).replace("\\", "/").strip()
    if not val or val in (".", "./"):
        return ""
    if val.startswith("/") or re.match(r"^[A-Za-z]:/", val):
        return None
    parts = [p for p in val.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def _matches_prefix(rel_path: str, prefix: str) -> bool:
    if prefix == "":
        return True
    norm = rel_path.replace("\\", "/").strip("/")
    pref = prefix.replace("\\", "/").strip("/")
    return norm == pref or norm.startswith(pref + "/")


def _is_within_workspace(path: Path, workspace_root: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(workspace_root.resolve(strict=False))
        return True
    except ValueError:
        return False


def _entry_to_dict(entry: Any) -> Optional[Dict[str, Any]]:
    if isinstance(entry, dict):
        return entry
    if hasattr(entry, "model_dump"):
        return entry.model_dump()
    if hasattr(entry, "dict"):
        return entry.dict()
    return None


def _parse_kb_layout(
    kb_layout: Optional[Dict[str, Any]],
    folder_mapping: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Normalize flexible per-project kb_layout and folder_mapping configurations."""
    norm_folder_mapping: Dict[str, str] = {}
    if isinstance(folder_mapping, dict):
        for k, v in folder_mapping.items():
            nk = _normalize_rel_path(k)
            if nk is not None and v is not None and str(v).strip():
                norm_folder_mapping[nk] = str(v).strip()

    layout_dict = _entry_to_dict(kb_layout) if kb_layout is not None else None
    raw_entries = (layout_dict or {}).get("entries") if isinstance(layout_dict, dict) else None
    if isinstance(layout_dict, dict) and isinstance(layout_dict.get("folder_mapping"), dict):
        for k, v in layout_dict["folder_mapping"].items():
            nk = _normalize_rel_path(k)
            if nk is not None and nk not in norm_folder_mapping and v is not None and str(v).strip():
                norm_folder_mapping[nk] = str(v).strip()

    ignore_prefixes: Set[str] = set()
    if isinstance(layout_dict, dict) and isinstance(layout_dict.get("ignore"), (list, tuple, set)):
        for ig in layout_dict["ignore"]:
            nig = _normalize_rel_path(ig)
            if nig is not None and nig != "":
                ignore_prefixes.add(nig)

    source_entries: List[Dict[str, Any]] = []
    doc_entries: List[Dict[str, Any]] = []
    has_entries = isinstance(raw_entries, list) and len(raw_entries) > 0

    if has_entries:
        for raw_e in raw_entries:
            e = _entry_to_dict(raw_e)
            if not e:
                continue
            raw_p = (
                e.get("path")
                if e.get("path") is not None
                else (
                    e.get("rel_path")
                    if e.get("rel_path") is not None
                    else (
                        e.get("folder")
                        if e.get("folder") is not None
                        else (e.get("directory") if e.get("directory") is not None else e.get("root"))
                    )
                )
            )
            norm_p = _normalize_rel_path(raw_p)
            if norm_p is None:
                continue
            enabled = e.get("enabled", True)
            role_raw = str(
                e.get("role")
                or e.get("kind")
                or e.get("type")
                or e.get("category")
                or e.get("kb_layer")
                or e.get("layer")
                or ""
            ).strip().lower()

            if enabled is False or role_raw in ("ignore", "ignored", "exclude", "excluded", "skip", "disabled"):
                if norm_p != "":
                    ignore_prefixes.add(norm_p)
                continue

            entry_meta = {
                "path": norm_p,
                "role": role_raw or "source",
                "doc_group": str(e.get("doc_group") or e.get("group") or "").strip(),
                "custom_label": str(e.get("custom_label") or e.get("label") or "").strip(),
                "kb_layer": str(e.get("kb_layer") or e.get("layer") or role_raw or "").strip(),
            }
            if role_raw in ("source", "code", "src", "backend", "frontend", "tests", "test", "spec"):
                source_entries.append(entry_meta)
            elif role_raw in ("docs", "doc", "documentation", "wiki", "specs", "requirements", "adr", "runbook", "runbooks", "api_docs", "knowledge"):
                doc_entries.append(entry_meta)
            elif role_raw in ("both", "mixed", "all"):
                source_entries.append(entry_meta)
                doc_entries.append(entry_meta)

    return {
        "has_entries": has_entries,
        "source_entries": source_entries,
        "doc_entries": doc_entries,
        "ignore_prefixes": ignore_prefixes,
        "folder_mapping": norm_folder_mapping,
    }


def _resolve_doc_layout_meta(rel_file: str, layout_info: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve doc_group, custom_label, kb_layer, and preserved folder path for a document."""
    norm_file = rel_file.replace("\\", "/").lstrip("/")
    rel_folder = "" if "/" not in norm_file else norm_file.rsplit("/", 1)[0]

    best_entry: Optional[Dict[str, Any]] = None
    best_len = -1
    for entry in layout_info.get("doc_entries") or []:
        ep = entry.get("path", "")
        if _matches_prefix(norm_file, ep) and len(ep) > best_len:
            best_entry = entry
            best_len = len(ep)

    mapped_label = ""
    best_map_len = -1
    for prefix, label in (layout_info.get("folder_mapping") or {}).items():
        if _matches_prefix(norm_file, prefix) and len(prefix) > best_map_len:
            mapped_label = label
            best_map_len = len(prefix)

    doc_group = (
        (best_entry.get("doc_group") if best_entry else "")
        or mapped_label
        or (rel_folder.split("/")[0] if rel_folder else "root")
    )
    custom_label = (best_entry.get("custom_label") if best_entry else "") or mapped_label or ""
    kb_layer = (best_entry.get("kb_layer") if best_entry else "") or "docs"
    meta: Dict[str, Any] = {
        "doc_group": doc_group,
        "custom_label": custom_label,
        "kb_layer": kb_layer,
        "folder_path": rel_folder,
        "rel_path": norm_file,
    }
    if best_entry is not None:
        meta["entry_path"] = best_entry.get("path", "")
    return meta


def _build_pruned_rel_prefixes(
    workspace_path: Path,
    extra_dirs: Optional[List[Path]] = None,
    layout_ignore: Optional[Set[str]] = None,
) -> Set[str]:
    prefixes: Set[str] = set(DEFAULT_PRUNED_REL_PREFIXES)
    if layout_ignore:
        prefixes.update(p for p in layout_ignore if p)
    ws_resolved = workspace_path.resolve(strict=False)
    for d in extra_dirs or []:
        try:
            rel = d.resolve(strict=False).relative_to(ws_resolved)
            rel_s = str(rel).replace("\\", "/").strip("/")
            if rel_s and rel_s != ".":
                prefixes.add(rel_s)
        except ValueError:
            continue
    return prefixes


def _walk_pruned_files(
    workspace_path: Path,
    entry_paths: Optional[List[str]],
    extensions: Optional[Set[str]],
    pruned_rel_prefixes: Set[str],
    max_files: int,
    max_file_bytes: int,
    cancel_event: Optional[threading.Event] = None,
    phase: str = "scanning",
) -> Tuple[List[Tuple[Path, str]], Dict[str, Any]]:
    """
    Top-down pruned os.walk(followlinks=False) enforcing heavy dir pruning,
    symlink rejection, workspace jailing, file size caps, max file count caps,
    and cooperative cancellation.
    """
    ws_root = workspace_path.resolve(strict=False)
    roots: List[str] = [""] if entry_paths is None else entry_paths
    results: List[Tuple[Path, str]] = []
    seen_rel: Set[str] = set()
    skipped_large: List[str] = []
    skipped_symlinks = 0
    cap_hit = False

    def _is_ignored_rel(rel_p: str) -> bool:
        return any(_matches_prefix(rel_p, pref) for pref in pruned_rel_prefixes if pref)

    for entry_rel in roots:
        _check_cancelled(cancel_event, phase)
        if len(results) >= max_files:
            cap_hit = True
            break

        if entry_rel and _is_ignored_rel(entry_rel):
            continue

        scan_target = ws_root if entry_rel == "" else (ws_root / entry_rel)
        if not scan_target.exists() or os.path.islink(scan_target):
            if os.path.islink(scan_target):
                skipped_symlinks += 1
            continue
        if not _is_within_workspace(scan_target, ws_root):
            continue

        # Single-file kb_layout entry support
        if scan_target.is_file():
            rel_file = str(scan_target.resolve(strict=False).relative_to(ws_root)).replace("\\", "/")
            if rel_file in seen_rel or _is_ignored_rel(rel_file):
                continue
            ext = scan_target.suffix.lower()
            if extensions is not None and ext not in extensions:
                continue
            try:
                if scan_target.stat().st_size > max_file_bytes:
                    skipped_large.append(rel_file)
                    logger.warning("Skipping oversized file (>%d bytes): %s", max_file_bytes, rel_file)
                    continue
            except OSError:
                continue
            seen_rel.add(rel_file)
            results.append((scan_target, rel_file))
            continue

        for root, dirs, files in os.walk(scan_target, followlinks=False):
            _check_cancelled(cancel_event, phase)
            if len(results) >= max_files:
                cap_hit = True
                dirs[:] = []
                break

            root_path = Path(root)
            try:
                rel_root = str(root_path.relative_to(ws_root)).replace("\\", "/")
                if rel_root == ".":
                    rel_root = ""
            except ValueError:
                dirs[:] = []
                continue

            if rel_root and _is_ignored_rel(rel_root):
                dirs[:] = []
                continue

            # Prune dirs IN-PLACE top-down before descending
            pruned_dirs: List[str] = []
            for d in sorted(dirs):
                if d.startswith(".") or d in HEAVY_IGNORED_DIRS:
                    continue
                child_abs = root_path / d
                if os.path.islink(child_abs):
                    skipped_symlinks += 1
                    continue
                child_rel = f"{rel_root}/{d}" if rel_root else d
                if _is_ignored_rel(child_rel):
                    continue
                pruned_dirs.append(d)
            dirs[:] = pruned_dirs

            for f in sorted(files):
                _check_cancelled(cancel_event, phase)
                if len(results) >= max_files:
                    cap_hit = True
                    break

                abs_file = root_path / f
                if os.path.islink(abs_file):
                    skipped_symlinks += 1
                    continue
                if not _is_within_workspace(abs_file, ws_root):
                    continue

                ext = Path(f).suffix.lower()
                if extensions is not None and ext not in extensions:
                    continue

                rel_file = f"{rel_root}/{f}" if rel_root else f
                if rel_file in seen_rel or _is_ignored_rel(rel_file):
                    continue

                try:
                    fsize = abs_file.stat().st_size
                except OSError:
                    continue
                if fsize > max_file_bytes:
                    skipped_large.append(rel_file)
                    logger.warning("Skipping oversized file (>%d bytes): %s", max_file_bytes, rel_file)
                    continue

                seen_rel.add(rel_file)
                results.append((abs_file, rel_file))

    return results, {
        "scanned": len(results),
        "cap_hit": cap_hit,
        "skipped_large_files": skipped_large,
        "skipped_symlinks": skipped_symlinks,
    }


def _is_blank_or_boilerplate_pdf_text(content: str) -> bool:
    """Detect PDFs that produced no real text layer (likely scanned/image-only)."""
    if not content:
        return True
    cleaned = re.sub(r"<!--.*?-->", "", content, flags=re.DOTALL)
    cleaned = re.sub(r"^#{1,6}\s*Page\s+\d+\s*$", "", cleaned, flags=re.MULTILINE | re.IGNORECASE)
    cleaned = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", cleaned)
    cleaned = re.sub(r"!\[\s*Image\s*\]", "", cleaned, flags=re.IGNORECASE)
    return len(re.sub(r"\s+", "", cleaned)) < 10

# High-frequency generic words excluded from unbackticked heuristic linking
GENERIC_STOP_WORDS: Set[str] = {
    "get", "set", "id", "run", "main", "app", "db", "data", "test",
    "to", "is", "as", "in", "for", "on", "all", "out", "by", "or",
    "and", "if", "not", "new", "old", "key", "val", "item", "node",
    "edge", "list", "dict", "str", "int", "bool", "file", "path",
    "type", "name", "root", "base", "args", "kwargs", "self", "cls",
    "true", "false", "none", "def", "class", "from", "import", "return",
    "with", "open", "read", "write", "close", "save", "load", "find",
}


class DocChunk(BaseModel):
    """Hierarchically scoped document segment."""
    chunk_id: str
    doc_node_id: str
    doc_path: str
    heading_breadcrumb: str  # e.g., "Architecture Overview > Storage > PostgreSQL Multi-Schema"
    level: int               # Heading depth (1, 2, 3...)
    start_line: int
    end_line: int
    content: str
    sha256: str
    tokens: int
    sector: str = "semantic"
    metadata: Dict[str, Any] = Field(default_factory=dict)


class CodeSymbolRef(BaseModel):
    """Reference index item for AST code & test symbols."""
    node_id: str
    symbol_name: str
    symbol_type: str         # "class" | "function" | "method" | "route" | "mcp_tool" | "cli" | "test"
    file_path: str
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    signature: Optional[str] = None
    community_id: Optional[int] = None
    docstring: Optional[str] = None
    mtime: Optional[float] = None
    sha256: Optional[str] = None


class CrossLinkEdge(BaseModel):
    """Bidirectional cross-domain relationship."""
    source_id: str
    target_id: str
    relation: str            # "documents_symbol" | "documented_in" | "specifies_endpoint" | "verifies_symbol" | "verifies_requirement" | "conceptually_related_to"
    confidence: str          # "EXTRACTED" | "INFERRED"
    confidence_score: float  # 1.0 for EXTRACTED, 0.60-0.90 for INFERRED
    evidence: str            # e.g., "Explicit symbol backtick mention in heading"
    metadata: Dict[str, Any] = Field(default_factory=dict)


class CodeDocDrift(BaseModel):
    """Detected misalignment between documentation and code."""
    symbol_id: str
    doc_chunk_id: str
    drift_type: str          # "code_newer_than_doc" | "signature_mismatch" | "removed_symbol_in_doc"
    severity: str            # "high" | "medium" | "low"
    detail: str
    source_file: str
    doc_path: str


class KBTraceResult(BaseModel):
    """Unified inspection output for any target query."""
    query: str
    code_nodes: List[Dict[str, Any]] = Field(default_factory=list)
    doc_chunks: List[Dict[str, Any]] = Field(default_factory=list)
    tests: List[Dict[str, Any]] = Field(default_factory=list)
    callers: List[str] = Field(default_factory=list)
    callees: List[str] = Field(default_factory=list)
    coverage_status: str     # "documented" | "inferred" | "undocumented"
    drift: List[CodeDocDrift] = Field(default_factory=list)


class KBCoverageReport(BaseModel):
    """Repository-wide documentation & test traceability analytics."""
    project_id: str
    branch: str = "main"
    total_symbols: int = 0
    documented_symbols: int = 0
    documented_pct: float = 0.0
    inferred_symbols: int = 0
    inferred_pct: float = 0.0
    undocumented_symbols: int = 0
    undocumented_pct: float = 0.0
    api_coverage_pct: float = 0.0
    mcp_coverage_pct: float = 0.0
    test_linked_symbols: int = 0
    test_linked_pct: float = 0.0
    total_doc_chunks: int = 0
    cross_domain_edges: int = 0
    cross_source_edges: int = 0
    cross_source_drifted_count: int = 0
    cross_source_drift_items: List[Dict[str, Any]] = Field(default_factory=list)
    orphan_docs: List[str] = Field(default_factory=list)
    undocumented_key_symbols: List[Dict[str, Any]] = Field(default_factory=list)
    drift_items: List[CodeDocDrift] = Field(default_factory=list)


class CodeDocLinker:
    """
    Hierarchical document chunker, symbol indexer, and multi-signal linking engine.
    """

    def __init__(
        self,
        workspace_path: Union[str, Path] = ".",
        device: str = "auto",
        ocr_device: str = "auto",
        ocr_engine: str = "auto",
        semantic_engine: str = "auto",
    ):
        self.workspace_path = Path(workspace_path).resolve()
        self.device = device
        self.ocr_device = ocr_device
        self.ocr_engine = ocr_engine
        self.semantic_engine = semantic_engine

    def chunk_markdown_document(
        self,
        doc_path: str,
        content: str,
        doc_node_id: Optional[str] = None,
        max_chunk_chars: int = 3000,
    ) -> List[DocChunk]:
        """
        Structure-aware Markdown chunker:
        - Splits by H1, H2, H3, H4 breadcrumb headers.
        - Preserves code fences (``` ... ``` or ~~~ ... ~~~) and Markdown tables (| ... |) without splitting.
        - Sub-chunks large sections (> max_chunk_chars) only at paragraph boundaries outside fences/tables.
        - Calculates lines, tokens, and deterministic SHA256 hashes for idempotent deduplication.
        """
        if not content or not content.strip():
            return []

        clean_doc_path = str(doc_path).replace("\\", "/")
        fallback_title = Path(clean_doc_path).stem.replace("_", " ").title()
        doc_id = doc_node_id or f"doc:{clean_doc_path}"

        lines = content.splitlines(keepends=True)

        # First pass: identify line intervals that are protected (code blocks and tables)
        # 1-based indexing for lines
        protected_lines: Set[int] = set()
        table_lines: Set[int] = set()

        in_fence = False
        fence_marker = ""

        for idx, line in enumerate(lines, start=1):
            stripped = line.strip()
            # Code fence toggle
            if stripped.startswith("```") or stripped.startswith("~~~"):
                marker = stripped[:3]
                if not in_fence:
                    in_fence = True
                    fence_marker = marker
                    protected_lines.add(idx)
                else:
                    if marker == fence_marker:
                        in_fence = False
                        fence_marker = ""
                        protected_lines.add(idx)
                    else:
                        protected_lines.add(idx)
            elif in_fence:
                protected_lines.add(idx)

            # Table line check
            if not in_fence and stripped.startswith("|") and stripped.endswith("|"):
                table_lines.add(idx)

        # Second pass: group into heading-bounded sections
        heading_re = re.compile(r"^(#{1,6})\s+(.*?)(?:\s+#+)?$")
        breadcrumb_stack: List[Tuple[int, str]] = []

        class Section:
            def __init__(self, breadcrumb: str, level: int, start_line: int):
                self.breadcrumb = breadcrumb
                self.level = level
                self.start_line = start_line
                self.end_line = start_line
                self.lines: List[Tuple[int, str]] = []

        sections: List[Section] = []
        current_section = Section(fallback_title, 1, 1)

        for idx, line in enumerate(lines, start=1):
            stripped = line.strip()

            if idx not in protected_lines and idx not in table_lines:
                match = heading_re.match(stripped)
                if match:
                    depth = len(match.group(1))
                    title = match.group(2).strip()

                    # Pop headers deeper than or equal to current depth
                    while breadcrumb_stack and breadcrumb_stack[-1][0] >= depth:
                        breadcrumb_stack.pop()
                    breadcrumb_stack.append((depth, title))

                    new_breadcrumb = " > ".join(t for _, t in breadcrumb_stack)

                    # Flush current section if it has content
                    if current_section.lines:
                        sections.append(current_section)

                    current_section = Section(new_breadcrumb, depth, idx)

            current_section.lines.append((idx, line))
            current_section.end_line = idx

        if current_section.lines:
            sections.append(current_section)

        # Third pass: produce DocChunks, sub-chunking sections exceeding max_chunk_chars
        chunks: List[DocChunk] = []

        for sec in sections:
            sec_text = "".join(l for _, l in sec.lines)
            if len(sec_text) <= max_chunk_chars:
                # Direct chunk
                start_l = sec.lines[0][0]
                end_l = sec.lines[-1][0]
                chunk_hash = hashlib.sha256(sec_text.encode("utf-8")).hexdigest()
                cid_seed = f"{clean_doc_path}:{start_l}:{chunk_hash[:12]}"
                chunk_id = f"chunk_{hashlib.sha256(cid_seed.encode('utf-8')).hexdigest()[:16]}"
                tokens = max(1, len(sec_text.split()))

                chunks.append(
                    DocChunk(
                        chunk_id=chunk_id,
                        doc_node_id=doc_id,
                        doc_path=clean_doc_path,
                        heading_breadcrumb=sec.breadcrumb,
                        level=sec.level,
                        start_line=start_l,
                        end_line=end_l,
                        content=sec_text,
                        sha256=chunk_hash,
                        tokens=tokens,
                        sector="semantic",
                        metadata={
                            "doc_path": clean_doc_path,
                            "heading_breadcrumb": sec.breadcrumb,
                            "level": sec.level,
                            "start_line": start_l,
                            "end_line": end_l,
                            "tokens": tokens,
                            "sha256": chunk_hash,
                        },
                    )
                )
            else:
                # Sub-chunk at safe paragraph boundaries outside fences & tables
                parts: List[List[Tuple[int, str]]] = []
                cur_part: List[Tuple[int, str]] = []
                cur_part_chars = 0

                for lno, ltext in sec.lines:
                    cur_part.append((lno, ltext))
                    cur_part_chars += len(ltext)

                    # Safe split boundary: blank line outside code fence & table
                    is_safe_split = (
                        lno not in protected_lines
                        and lno not in table_lines
                        and ltext.strip() == ""
                    )

                    if is_safe_split and cur_part_chars >= max_chunk_chars:
                        parts.append(cur_part)
                        cur_part = []
                        cur_part_chars = 0

                if cur_part:
                    parts.append(cur_part)

                for p_idx, part_lines in enumerate(parts, start=1):
                    p_text = "".join(l for _, l in part_lines)
                    p_start = part_lines[0][0]
                    p_end = part_lines[-1][0]
                    p_breadcrumb = f"{sec.breadcrumb} (Part {p_idx})" if len(parts) > 1 else sec.breadcrumb
                    p_hash = hashlib.sha256(p_text.encode("utf-8")).hexdigest()
                    cid_seed = f"{clean_doc_path}:{p_start}:{p_hash[:12]}"
                    p_chunk_id = f"chunk_{hashlib.sha256(cid_seed.encode('utf-8')).hexdigest()[:16]}"
                    p_tokens = max(1, len(p_text.split()))

                    chunks.append(
                        DocChunk(
                            chunk_id=p_chunk_id,
                            doc_node_id=doc_id,
                            doc_path=clean_doc_path,
                            heading_breadcrumb=p_breadcrumb,
                            level=sec.level,
                            start_line=p_start,
                            end_line=p_end,
                            content=p_text,
                            sha256=p_hash,
                            tokens=p_tokens,
                            sector="semantic",
                            metadata={
                                "doc_path": clean_doc_path,
                                "heading_breadcrumb": p_breadcrumb,
                                "level": sec.level,
                                "start_line": p_start,
                                "end_line": p_end,
                                "tokens": p_tokens,
                                "sha256": p_hash,
                            },
                        )
                    )

        return chunks

    def build_symbol_index(
        self,
        graph_data: Union[GraphDelta, Dict[str, Any]],
        kb_layout: Optional[Dict[str, Any]] = None,
        max_source_files: int = DEFAULT_MAX_SOURCE_FILES,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
        cancel_event: Optional[threading.Event] = None,
        pruned_rel_prefixes: Optional[Set[str]] = None,
    ) -> Dict[str, List[CodeSymbolRef]]:
        """
        Multi-key index over AST code and test nodes across Python and multi-language stacks:
        - Exact symbol names
        - Class.method qualified names
        - Snake_case and camelCase normalized keys
        - Relative file paths
        - FastAPI / ASP.NET / NestJS / Express / Go / Spring / Rails routes and FastMCP tool names
        - CLI subcommands
        """
        _check_cancelled(cancel_event, "symbol_index")
        raw_nodes: List[Dict[str, Any]] = []
        if isinstance(graph_data, GraphDelta):
            for n in graph_data.nodes:
                raw_nodes.append(n.to_dict() if hasattr(n, "to_dict") else n.model_dump())
        elif isinstance(graph_data, dict):
            raw_nodes = graph_data.get("nodes", [])

        raw_node_ids = {n.get("id") for n in raw_nodes if n.get("id")}

        # Map existing graph nodes for lookup: (rel_path, label) -> node_id
        node_id_map: Dict[Tuple[str, str], str] = {}
        for n in raw_nodes:
            src_f = (n.get("source_file") or "").replace("\\", "/")
            lbl = n.get("label") or ""
            nid = n.get("id") or ""
            clean_lbl = lbl.rstrip("()").lstrip(".")
            for l_key in (lbl, clean_lbl, clean_lbl.split(".")[-1]):
                if not l_key:
                    continue
                if src_f:
                    node_id_map[(src_f, l_key)] = nid
                    node_id_map[(src_f, f"{l_key}()")] = nid
                    node_id_map[(src_f, f".{l_key}()")] = nid
                node_id_map[("", l_key)] = nid
                node_id_map[("", f"{l_key}()")] = nid
                node_id_map[("", f".{l_key}()")] = nid
            if nid:
                node_id_map[(src_f, nid)] = nid
                node_id_map[("", nid)] = nid

        symbols: List[CodeSymbolRef] = []

        layout_info = _parse_kb_layout(kb_layout)
        eff_pruned = set(pruned_rel_prefixes) if pruned_rel_prefixes is not None else _build_pruned_rel_prefixes(
            self.workspace_path,
            layout_ignore=layout_info["ignore_prefixes"],
        )
        if layout_info["has_entries"]:
            entry_paths: Optional[List[str]] = [e["path"] for e in layout_info["source_entries"]]
        else:
            entry_paths = None

        source_files, scan_stats = _walk_pruned_files(
            workspace_path=self.workspace_path,
            entry_paths=entry_paths,
            extensions=SOURCE_EXTENSIONS,
            pruned_rel_prefixes=eff_pruned,
            max_files=max(1, int(max_source_files)),
            max_file_bytes=max(1, int(max_file_bytes)),
            cancel_event=cancel_event,
            phase="symbol_index",
        )
        self.last_source_scan_stats = scan_stats

        # Scan workspace Python + multi-language files with pruned traversal & safety caps
        for abs_file, rel_file in source_files:
            _check_cancelled(cancel_event, "symbol_index")
            f = abs_file.name
            ext = abs_file.suffix.lower()

            try:
                file_bytes = abs_file.read_bytes()
                if len(file_bytes) > max_file_bytes:
                    continue
                file_sha = hashlib.sha256(file_bytes).hexdigest()
                file_mtime = abs_file.stat().st_mtime
                content = file_bytes.decode("utf-8", errors="replace")
            except Exception as e:
                logger.debug("Failed reading source file %s: %s", rel_file, e)
                continue

            if ext != ".py":
                is_ml_test = (
                    rel_file.startswith(("tests/", "test/", "__tests__/", "spec/"))
                    or "/tests/" in rel_file
                    or "/__tests__/" in rel_file
                    or ".spec." in f
                    or ".test." in f
                    or f.endswith(("Tests.cs", "Test.cs", "_test.go", "Tests.java", "Test.java", "_spec.rb", "_test.rb"))
                )
                symbols.extend(
                    self._extract_multilang_symbols(
                        rel_file=rel_file,
                        content=content,
                        ext=ext,
                        file_mtime=file_mtime,
                        file_sha=file_sha,
                        raw_node_ids=raw_node_ids,
                        node_id_map=node_id_map,
                        is_test_file=is_ml_test,
                    )
                )
                continue

            try:
                tree = ast.parse(content, filename=str(abs_file))
            except Exception as e:
                logger.debug("AST parsing failed on %s: %s", rel_file, e)
                continue

            is_test_file = rel_file.startswith("tests/") or f.startswith("test_")

            # Extract route prefix if router = APIRouter(prefix=...)
            file_router_prefix = ""
            for n_ast in ast.walk(tree):
                if isinstance(n_ast, ast.Assign):
                    for target in n_ast.targets:
                        if isinstance(target, ast.Name) and target.id == "router":
                            if isinstance(n_ast.value, ast.Call):
                                for kw in n_ast.value.keywords:
                                    if kw.arg == "prefix" and isinstance(kw.value, ast.Constant):
                                        file_router_prefix = str(kw.value.value).rstrip("/")

            if not file_router_prefix:
                if rel_file.endswith("routes/memory.py"):
                    file_router_prefix = "/memory"
                elif rel_file.endswith("routes/mcp_registry.py"):
                    file_router_prefix = "/memory/mcp"
                elif rel_file.endswith("routes/codegraph.py"):
                    file_router_prefix = "/codegraph"
                elif rel_file.endswith("routes/auth.py"):
                    file_router_prefix = "/auth"
                elif rel_file.endswith("routes/pm.py"):
                    file_router_prefix = "/pm"

            file_slug = Path(rel_file).stem.lower().replace("-", "_")

            # Walk AST to extract classes, functions, methods, routes, MCP tools, and CLI subcommands
            for node in ast.iter_child_nodes(tree):
                # Classes
                if isinstance(node, ast.ClassDef):
                    cls_name = node.name
                    cls_slug = cls_name.lower().replace("-", "_")
                    cls_type = "test" if (is_test_file or cls_name.startswith("Test")) else "class"
                    exp_cls_id = f"{file_slug}_{cls_slug}"
                    cls_nid = (
                        exp_cls_id if exp_cls_id in raw_node_ids
                        else (node_id_map.get((rel_file, cls_name))
                        or node_id_map.get(("", cls_name))
                        or f"cls_{cls_name}")
                    )

                    symbols.append(
                        CodeSymbolRef(
                            node_id=cls_nid,
                            symbol_name=cls_name,
                            symbol_type=cls_type,
                            file_path=rel_file,
                            start_line=node.lineno,
                            end_line=getattr(node, "end_lineno", node.lineno),
                            signature=f"class {cls_name}",
                            docstring=ast.get_docstring(node),
                            mtime=file_mtime,
                            sha256=file_sha,
                        )
                    )

                    # Methods inside class
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            meth_name = item.name
                            meth_slug = meth_name.lower().replace("-", "_")
                            qual_name = f"{cls_name}.{meth_name}"
                            meth_type = "test" if (is_test_file or meth_name.startswith("test_")) else "method"
                            exp_meth_id = f"{file_slug}_{cls_slug}_{meth_slug}"
                            meth_nid = (
                                exp_meth_id if exp_meth_id in raw_node_ids
                                else (node_id_map.get((rel_file, qual_name))
                                or node_id_map.get((rel_file, meth_name))
                                or node_id_map.get((rel_file, f".{meth_name}()"))
                                or node_id_map.get((rel_file, f"{meth_name}()"))
                                or node_id_map.get(("", qual_name))
                                or node_id_map.get(("", meth_name))
                                or node_id_map.get(("", f".{meth_name}()"))
                                or f"fn_{cls_name}_{meth_name}")
                            )
                            meth_sig = self._format_ast_signature(item)

                            symbols.append(
                                CodeSymbolRef(
                                    node_id=meth_nid,
                                    symbol_name=qual_name,
                                    symbol_type=meth_type,
                                    file_path=rel_file,
                                    start_line=item.lineno,
                                    end_line=getattr(item, "end_lineno", item.lineno),
                                    signature=meth_sig,
                                    docstring=ast.get_docstring(item),
                                    mtime=file_mtime,
                                    sha256=file_sha,
                                )
                            )

                # Top-level functions
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    fn_name = node.name
                    fn_slug = fn_name.lower().replace("-", "_")
                    fn_type = "test" if (is_test_file or fn_name.startswith("test_")) else "function"
                    exp_fn_id = f"{file_slug}_{fn_slug}"
                    fn_nid = (
                        exp_fn_id if exp_fn_id in raw_node_ids
                        else (node_id_map.get((rel_file, fn_name))
                        or node_id_map.get((rel_file, f"{fn_name}()"))
                        or node_id_map.get(("", fn_name))
                        or node_id_map.get(("", f"{fn_name}()"))
                        or f"fn_{fn_name}")
                    )
                    fn_sig = self._format_ast_signature(node)

                    # Check for FastAPI route decorators
                    route_info = self._extract_route_decorator(node)
                    if route_info:
                        route_method, raw_route_path = route_info
                        full_route_path = f"{file_router_prefix}{raw_route_path}" if file_router_prefix and not raw_route_path.startswith(file_router_prefix) else raw_route_path
                        if not full_route_path.startswith("/"):
                            full_route_path = "/" + full_route_path
                        route_nid = (
                            node_id_map.get((rel_file, full_route_path))
                            or node_id_map.get(("", full_route_path))
                            or f"route_{route_method}_{full_route_path.strip('/').replace('/', '_')}"
                        )
                        symbols.append(
                            CodeSymbolRef(
                                node_id=route_nid,
                                symbol_name=f"{route_method} {full_route_path}",
                                symbol_type="route",
                                file_path=rel_file,
                                start_line=node.lineno,
                                end_line=getattr(node, "end_lineno", node.lineno),
                                signature=fn_sig,
                                docstring=ast.get_docstring(node),
                                mtime=file_mtime,
                                sha256=file_sha,
                            )
                        )

                    # Check for FastMCP tool decorators
                    mcp_name = self._get_mcp_tool_name(node)
                    if mcp_name:
                        mcp_nid = (
                            node_id_map.get((rel_file, mcp_name))
                            or node_id_map.get(("", mcp_name))
                            or f"mcp_{mcp_name}"
                        )
                        symbols.append(
                            CodeSymbolRef(
                                node_id=mcp_nid,
                                symbol_name=mcp_name,
                                symbol_type="mcp_tool",
                                file_path=rel_file,
                                start_line=node.lineno,
                                end_line=getattr(node, "end_lineno", node.lineno),
                                signature=fn_sig,
                                docstring=ast.get_docstring(node),
                                mtime=file_mtime,
                                sha256=file_sha,
                            )
                        )

                    symbols.append(
                        CodeSymbolRef(
                            node_id=fn_nid,
                            symbol_name=fn_name,
                            symbol_type=fn_type,
                            file_path=rel_file,
                            start_line=node.lineno,
                            end_line=getattr(node, "end_lineno", node.lineno),
                            signature=fn_sig,
                            docstring=ast.get_docstring(node),
                            mtime=file_mtime,
                            sha256=file_sha,
                        )
                    )

                # CLI Command detection (e.g. parser.add_parser("build-kb"))
                elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                    cli_cmd = self._extract_cli_command(node.value)
                    if cli_cmd:
                        symbols.append(
                            CodeSymbolRef(
                                node_id=f"cli_{cli_cmd.replace('-', '_')}",
                                symbol_name=cli_cmd,
                                symbol_type="cli",
                                file_path=rel_file,
                                start_line=node.lineno,
                                end_line=getattr(node, "end_lineno", node.lineno),
                                signature=f"projectbrain {cli_cmd}",
                                docstring=f"CLI subcommand: {cli_cmd}",
                                mtime=file_mtime,
                                sha256=file_sha,
                            )
                        )

        # Build multi-key dictionary index
        index: Dict[str, List[CodeSymbolRef]] = {}

        def add_index_key(key: str, sym: CodeSymbolRef):
            k = key.strip()
            if not k:
                return
            if k not in index:
                index[k] = []
            if sym not in index[k]:
                index[k].append(sym)

        for s in symbols:
            name = s.symbol_name

            # 1. Exact symbol name
            add_index_key(name, s)

            # 2. Lowercase name
            add_index_key(name.lower(), s)

            # 3. File path keys
            add_index_key(s.file_path, s)
            add_index_key(Path(s.file_path).name, s)
            add_index_key(f"{s.file_path}::{name}", s)

            # 4. Qualified variations (e.g. Class.method or method alone)
            if "." in name:
                cls_part, meth_part = name.split(".", 1)
                add_index_key(meth_part, s)
                add_index_key(f"{cls_part}.{meth_part}", s)

            # 5. Route variations (e.g. "GET /graphify/diff" and "/graphify/diff")
            if s.symbol_type == "route":
                parts = name.split(" ", 1)
                if len(parts) == 2:
                    add_index_key(parts[1], s)
                    add_index_key(parts[1].strip("/"), s)

            # 6. Snake_case and CamelCase normalizations
            snake = self._to_snake_case(name)
            if snake != name:
                add_index_key(snake, s)

            camel = self._to_camel_case(name)
            if camel != name:
                add_index_key(camel, s)

            # 7. FastMCP tool prefixes
            if s.symbol_type == "mcp_tool" and name.startswith("projectbrain_"):
                add_index_key(name.replace("projectbrain_", ""), s)

        self.last_symbols = list(symbols)
        return index

    def link_chunks_to_code(
        self,
        chunks: List[DocChunk],
        symbol_index: Dict[str, List[CodeSymbolRef]],
        graph_data: Union[GraphDelta, Dict[str, Any]],
        device: Optional[str] = None,
        semantic_engine: Optional[str] = None,
        semantic_top_k: int = 5,
        min_similarity: float = 0.60,
        cancel_event: Optional[threading.Event] = None,
        embed_timeout_seconds: float = DEFAULT_EMBED_TIMEOUT_SECONDS,
    ) -> Tuple[List[CrossLinkEdge], List[CodeDocDrift]]:
        """
        Emit EXTRACTED (1.0) and INFERRED (0.60-0.90) edges connecting doc chunks to code symbols.
        Detects drift when source file hash/mtime is newer or symbol signature mismatches.
        """
        _check_cancelled(cancel_event, "linking")
        edges: List[CrossLinkEdge] = []
        drift_items: List[CodeDocDrift] = []

        seen_edges: Set[Tuple[str, str, str]] = set()

        def add_edge(edge: CrossLinkEdge):
            k = (edge.source_id, edge.target_id, edge.relation)
            if k not in seen_edges:
                seen_edges.add(k)
                edges.append(edge)

        # Regex patterns for explicit code references in markdown
        backtick_re = re.compile(r"`([^`\n]+)`")
        func_call_re = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)")
        route_re = re.compile(r"\b(GET|POST|PUT|DELETE|PATCH)\s+([/\w\-{}:]+)")

        for chunk in chunks:
            _check_cancelled(cancel_event, "linking")
            # 1. Explicit backtick matches
            backticked_candidates = backtick_re.findall(chunk.content)
            backticked_candidates.extend(backtick_re.findall(chunk.heading_breadcrumb))

            for raw_cand in backticked_candidates:
                cand = raw_cand.strip()
                clean_name = re.sub(r"\(.*?\)", "", cand).strip()

                matched_symbols: List[CodeSymbolRef] = []
                if cand in symbol_index:
                    matched_symbols = symbol_index[cand]
                elif clean_name in symbol_index:
                    matched_symbols = symbol_index[clean_name]

                if matched_symbols:
                    for sym in matched_symbols:
                        # Bidirectional EXTRACTED edges
                        add_edge(
                            CrossLinkEdge(
                                source_id=chunk.chunk_id,
                                target_id=sym.node_id,
                                relation="documents_symbol",
                                confidence="EXTRACTED",
                                confidence_score=1.0,
                                evidence=f"Explicit backtick reference `{cand}` in {chunk.heading_breadcrumb}",
                                metadata={
                                    "doc_path": chunk.doc_path,
                                    "symbol_name": sym.symbol_name,
                                    "symbol_type": sym.symbol_type,
                                    "source_file": sym.file_path,
                                    "line": sym.start_line,
                                    "heading": chunk.heading_breadcrumb,
                                },
                            )
                        )
                        add_edge(
                            CrossLinkEdge(
                                source_id=sym.node_id,
                                target_id=chunk.chunk_id,
                                relation="documented_in",
                                confidence="EXTRACTED",
                                confidence_score=1.0,
                                evidence=f"Documented in {chunk.doc_path} ({chunk.heading_breadcrumb})",
                                metadata={
                                    "doc_path": chunk.doc_path,
                                    "symbol_name": sym.symbol_name,
                                    "symbol_type": sym.symbol_type,
                                    "source_file": sym.file_path,
                                    "line": sym.start_line,
                                    "heading": chunk.heading_breadcrumb,
                                },
                            )
                        )
                        if sym.symbol_type in ("route", "mcp_tool"):
                            add_edge(
                                CrossLinkEdge(
                                    source_id=chunk.chunk_id,
                                    target_id=sym.node_id,
                                    relation="specifies_endpoint",
                                    confidence="EXTRACTED",
                                    confidence_score=1.0,
                                    evidence=f"Explicit endpoint specification `{cand}` in {chunk.heading_breadcrumb}",
                                    metadata={
                                        "doc_path": chunk.doc_path,
                                        "symbol_name": sym.symbol_name,
                                        "symbol_type": sym.symbol_type,
                                        "source_file": sym.file_path,
                                        "line": sym.start_line,
                                        "heading": chunk.heading_breadcrumb,
                                    },
                                )
                            )

                        # Code newer than doc check
                        try:
                            doc_abs = self.workspace_path / chunk.doc_path
                            if doc_abs.exists() and sym.mtime is not None:
                                doc_mtime = doc_abs.stat().st_mtime
                                if sym.mtime > (doc_mtime + 60):
                                    drift_items.append(
                                        CodeDocDrift(
                                            symbol_id=sym.node_id,
                                            doc_chunk_id=chunk.chunk_id,
                                            drift_type="code_newer_than_doc",
                                            severity="low",
                                            detail=f"Source file {sym.file_path} modified at {sym.mtime} is newer than doc {chunk.doc_path} at {doc_mtime}",
                                            source_file=sym.file_path,
                                            doc_path=chunk.doc_path,
                                        )
                                    )
                        except Exception:
                            pass
                else:
                    # Check for removed_symbol_in_doc (orphan code reference)
                    is_code_like = (
                        cand.startswith("src/")
                        or cand.endswith(".py")
                        or ("." in cand and re.match(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$", cand))
                        or re.match(r"^[A-Za-z_][A-Za-z0-9_]*\(\)$", cand)
                        or (len(cand) >= 5 and re.match(r"^[A-Z][a-zA-Z0-9]+$", cand) and cand not in ("Markdown", "Python", "FastAPI", "SQLite", "PostgreSQL", "Docker", "Mermaid", "GraphStore"))
                    )
                    if is_code_like and not cand.startswith(("http", "json.", "os.", "sys.", "typing.")):
                        drift_items.append(
                            CodeDocDrift(
                                symbol_id=cand,
                                doc_chunk_id=chunk.chunk_id,
                                drift_type="removed_symbol_in_doc",
                                severity="medium",
                                detail=f"Doc chunk references `{cand}` which does not exist in codebase AST index",
                                source_file="",
                                doc_path=chunk.doc_path,
                            )
                        )

            # 2. Check function calls for signature_mismatch
            for fn_name, raw_args in func_call_re.findall(chunk.content):
                if fn_name in symbol_index and fn_name not in GENERIC_STOP_WORDS:
                    for sym in symbol_index[fn_name]:
                        if sym.signature and sym.symbol_type in ("function", "method"):
                            doc_arg_tokens = [a.strip() for a in raw_args.split(",") if a.strip()]
                            doc_kw_names = []
                            for a in doc_arg_tokens:
                                if "=" in a:
                                    param_name = a.split("=")[0].strip()
                                    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", param_name):
                                        doc_kw_names.append(param_name)
                                elif re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", a) and a not in ("True", "False", "None"):
                                    doc_kw_names.append(a)

                            ast_sig_params = self._extract_param_names_from_signature(sym.signature)
                            mismatches = [p for p in doc_kw_names if p not in ast_sig_params and p not in ("self", "cls")]
                            if mismatches:
                                drift_items.append(
                                    CodeDocDrift(
                                        symbol_id=sym.node_id,
                                        doc_chunk_id=chunk.chunk_id,
                                        drift_type="signature_mismatch",
                                        severity="high",
                                        detail=f"Signature mismatch for `{sym.symbol_name}`: doc references argument(s) {mismatches} but AST signature is {sym.signature}",
                                        source_file=sym.file_path,
                                        doc_path=chunk.doc_path,
                                    )
                                )

            # 3. Explicit HTTP routes in chunk text
            for method, route_path in route_re.findall(chunk.content):
                full_route = f"{method} {route_path}"
                matched = symbol_index.get(full_route) or symbol_index.get(route_path) or symbol_index.get(route_path.strip("/"))
                if matched:
                    for sym in matched:
                        add_edge(
                            CrossLinkEdge(
                                source_id=chunk.chunk_id,
                                target_id=sym.node_id,
                                relation="specifies_endpoint",
                                confidence="EXTRACTED",
                                confidence_score=1.0,
                                evidence=f"Explicit route mention `{full_route}` in doc chunk",
                                metadata={
                                    "doc_path": chunk.doc_path,
                                    "symbol_name": sym.symbol_name,
                                    "symbol_type": sym.symbol_type,
                                    "source_file": sym.file_path,
                                    "line": sym.start_line,
                                    "heading": chunk.heading_breadcrumb,
                                },
                            )
                        )
                        add_edge(
                            CrossLinkEdge(
                                source_id=chunk.chunk_id,
                                target_id=sym.node_id,
                                relation="documents_symbol",
                                confidence="EXTRACTED",
                                confidence_score=1.0,
                                evidence=f"Documents route `{full_route}` in doc chunk",
                                metadata={
                                    "doc_path": chunk.doc_path,
                                    "symbol_name": sym.symbol_name,
                                    "symbol_type": sym.symbol_type,
                                    "source_file": sym.file_path,
                                    "line": sym.start_line,
                                    "heading": chunk.heading_breadcrumb,
                                },
                            )
                        )
                        add_edge(
                            CrossLinkEdge(
                                source_id=sym.node_id,
                                target_id=chunk.chunk_id,
                                relation="documented_in",
                                confidence="EXTRACTED",
                                confidence_score=1.0,
                                evidence=f"Documented in {chunk.doc_path}",
                                metadata={
                                    "doc_path": chunk.doc_path,
                                    "symbol_name": sym.symbol_name,
                                    "symbol_type": sym.symbol_type,
                                    "source_file": sym.file_path,
                                    "line": sym.start_line,
                                    "heading": chunk.heading_breadcrumb,
                                },
                            )
                        )

            # Direct endpoint path mentions (e.g. `POST /graphify/sync` or `/api/patients` in table)
            for raw_path in re.findall(r"(?:/|`/)((?:api|v\d+|graphify|sources|kb|memory|codegraph|auth|pm)[a-zA-Z0-9_\-/{}:]*)", chunk.content):
                r_cand = "/" + raw_path.strip("` \n\t")
                matched = symbol_index.get(r_cand) or symbol_index.get(r_cand.strip("/"))
                if matched:
                    for sym in matched:
                        add_edge(
                            CrossLinkEdge(
                                source_id=chunk.chunk_id,
                                target_id=sym.node_id,
                                relation="specifies_endpoint",
                                confidence="EXTRACTED",
                                confidence_score=1.0,
                                evidence=f"Explicit route path `{r_cand}` in doc chunk",
                                metadata={
                                    "doc_path": chunk.doc_path,
                                    "symbol_name": sym.symbol_name,
                                    "symbol_type": sym.symbol_type,
                                    "source_file": sym.file_path,
                                    "line": sym.start_line,
                                    "heading": chunk.heading_breadcrumb,
                                },
                            )
                        )
                        add_edge(
                            CrossLinkEdge(
                                source_id=chunk.chunk_id,
                                target_id=sym.node_id,
                                relation="documents_symbol",
                                confidence="EXTRACTED",
                                confidence_score=1.0,
                                evidence=f"Documents route path `{r_cand}`",
                                metadata={
                                    "doc_path": chunk.doc_path,
                                    "symbol_name": sym.symbol_name,
                                    "symbol_type": sym.symbol_type,
                                    "source_file": sym.file_path,
                                    "line": sym.start_line,
                                    "heading": chunk.heading_breadcrumb,
                                },
                            )
                        )
                        add_edge(
                            CrossLinkEdge(
                                source_id=sym.node_id,
                                target_id=chunk.chunk_id,
                                relation="documented_in",
                                confidence="EXTRACTED",
                                confidence_score=1.0,
                                evidence=f"Documented in {chunk.doc_path}",
                                metadata={
                                    "doc_path": chunk.doc_path,
                                    "symbol_name": sym.symbol_name,
                                    "symbol_type": sym.symbol_type,
                                    "source_file": sym.file_path,
                                    "line": sym.start_line,
                                    "heading": chunk.heading_breadcrumb,
                                },
                            )
                        )

            # 4. High-precision INFERRED lexical token links (conceptually_related_to, 0.60-0.90)
            prose_text = re.sub(r"```[\s\S]*?```", "", chunk.content)
            prose_words = set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b", prose_text))

            for word in prose_words:
                if word in GENERIC_STOP_WORDS:
                    continue
                if word in symbol_index:
                    for sym in symbol_index[word]:
                        if (chunk.chunk_id, sym.node_id, "documents_symbol") in seen_edges:
                            continue
                        score = 0.85 if word in chunk.heading_breadcrumb else 0.70
                        add_edge(
                            CrossLinkEdge(
                                source_id=chunk.chunk_id,
                                target_id=sym.node_id,
                                relation="conceptually_related_to",
                                confidence="INFERRED",
                                confidence_score=score,
                                evidence=f"Prose conceptual overlap with `{word}` in {chunk.heading_breadcrumb}",
                                metadata={"doc_path": chunk.doc_path, "symbol_name": sym.symbol_name},
                            )
                        )

        # 4b. GPU / Vectorized BLAS semantic similarity pass for INFERRED conceptually_related_to links
        _check_cancelled(cancel_event, "semantic_linking")
        eff_device = device if device is not None else self.device
        eff_semantic_engine = (
            semantic_engine
            if semantic_engine is not None
            else getattr(self, "semantic_engine", "auto")
        )
        self._link_semantic_similarity(
            chunks=chunks,
            symbol_index=symbol_index,
            add_edge=add_edge,
            seen_edges=seen_edges,
            device=eff_device,
            semantic_engine=eff_semantic_engine,
            top_k=semantic_top_k,
            min_similarity=min_similarity,
            cancel_event=cancel_event,
            embed_timeout_seconds=embed_timeout_seconds,
        )

        # 5. Hierarchical Class-to-Method and Enclosing Scope Inferred Linkage
        class_syms_by_nid = {s.node_id: s for s in getattr(self, "last_symbols", []) if s.symbol_type in ("class", "test")}
        methods_by_class: Dict[str, List[CodeSymbolRef]] = {}
        for s in getattr(self, "last_symbols", []):
            if s.symbol_type in ("method", "test") and "." in s.symbol_name:
                c_name = s.symbol_name.split(".", 1)[0]
                methods_by_class.setdefault(c_name, []).append(s)

        for edge in list(edges):
            if edge.relation == "documents_symbol" and edge.target_id in class_syms_by_nid:
                c_sym = class_syms_by_nid[edge.target_id]
                for m in methods_by_class.get(c_sym.symbol_name, []):
                    if (edge.source_id, m.node_id, "documents_symbol") not in seen_edges and (edge.source_id, m.node_id, "conceptually_related_to") not in seen_edges:
                        add_edge(
                            CrossLinkEdge(
                                source_id=edge.source_id,
                                target_id=m.node_id,
                                relation="conceptually_related_to",
                                confidence="INFERRED",
                                confidence_score=0.80,
                                evidence=f"Method of documented class `{c_sym.symbol_name}`",
                                metadata={
                                    "doc_path": edge.metadata.get("doc_path", ""),
                                    "symbol_name": m.symbol_name,
                                    "symbol_type": m.symbol_type,
                                    "source_file": m.file_path,
                                    "line": m.start_line,
                                },
                            )
                        )
                        add_edge(
                            CrossLinkEdge(
                                source_id=m.node_id,
                                target_id=edge.source_id,
                                relation="conceptually_related_to",
                                confidence="INFERRED",
                                confidence_score=0.80,
                                evidence=f"Documented via enclosing class `{c_sym.symbol_name}`",
                                metadata={
                                    "doc_path": edge.metadata.get("doc_path", ""),
                                    "symbol_name": m.symbol_name,
                                    "symbol_type": m.symbol_type,
                                    "source_file": m.file_path,
                                    "line": m.start_line,
                                },
                            )
                        )

        return edges, drift_items

    @staticmethod
    def _normalize_bipartite_topk(raw_matches: Any, n_queries: int) -> List[List[Tuple[int, float]]]:
        if raw_matches is None:
            return [[] for _ in range(n_queries)]
        if isinstance(raw_matches, tuple) and len(raw_matches) == 2:
            indices, scores = raw_matches
            return [
                [(int(ti), float(sc)) for ti, sc in zip(row_i, row_s) if int(ti) >= 0]
                for row_i, row_s in zip(indices, scores)
            ]
        if isinstance(raw_matches, list):
            if not raw_matches:
                return [[] for _ in range(n_queries)]
            first = raw_matches[0]
            if isinstance(first, list):
                return [[(int(ti), float(sc)) for ti, sc in row] for row in raw_matches]
            if isinstance(first, tuple) and len(first) == 3:
                grouped: List[List[Tuple[int, float]]] = [[] for _ in range(n_queries)]
                for qi, ti, sc in raw_matches:
                    if 0 <= int(qi) < n_queries:
                        grouped[int(qi)].append((int(ti), float(sc)))
                return grouped
        return [[] for _ in range(n_queries)]

    @staticmethod
    def _vectorized_bipartite_tfidf_topk(
        query_texts: List[str],
        target_texts: List[str],
        top_k: int = 5,
        min_similarity: float = 0.62,
    ) -> List[List[Tuple[int, float]]]:
        """Fast vectorized NumPy BLAS TF-IDF cosine similarity between doc chunks and code symbols."""
        nq, nt = len(query_texts), len(target_texts)
        if nq == 0 or nt == 0:
            return [[] for _ in range(nq)]
        try:
            import numpy as np
        except ImportError:
            return [[] for _ in range(nq)]

        token_re = re.compile(r"[a-zA-Z0-9_]{3,}")
        all_docs = query_texts + target_texts
        doc_tokens: List[List[str]] = []
        df: Dict[str, int] = {}
        for txt in all_docs:
            toks = [
                t.lower()
                for t in token_re.findall(txt)
                if t.lower() not in GENERIC_STOP_WORDS
            ]
            doc_tokens.append(toks)
            for t in set(toks):
                df[t] = df.get(t, 0) + 1

        if not df:
            return [[] for _ in range(nq)]

        sorted_terms = sorted(df.keys())
        vocab = {tok: idx for idx, tok in enumerate(sorted_terms)}
        total_docs = float(len(all_docs))
        idf = np.array(
            [np.log((1.0 + total_docs) / (1.0 + df[tok])) + 1.0 for tok in sorted_terms],
            dtype=np.float32,
        )

        def _encode(start: int, count: int) -> Any:
            mat = np.zeros((count, len(vocab)), dtype=np.float32)
            for row_i in range(count):
                for tok in doc_tokens[start + row_i]:
                    mat[row_i, vocab[tok]] += 1.0
            mat *= idf[None, :]
            norms = np.linalg.norm(mat, axis=1, keepdims=True)
            norms = np.where(norms > 0, norms, 1.0)
            mat /= norms
            return mat

        q_mat = _encode(0, nq)
        t_mat = _encode(nq, nt)
        t_mat_t = t_mat.T

        k_lim = min(top_k, nt)
        results: List[List[Tuple[int, float]]] = []
        batch_size = 256
        for start_i in range(0, nq, batch_size):
            sim_batch = q_mat[start_i:start_i + batch_size] @ t_mat_t
            for row in sim_batch:
                if k_lim <= 0:
                    results.append([])
                    continue
                cand_idx = np.argpartition(row, -k_lim)[-k_lim:]
                cand_idx = cand_idx[np.argsort(row[cand_idx])[::-1]]
                results.append(
                    [(int(j), float(row[j])) for j in cand_idx if float(row[j]) >= min_similarity]
                )
        return results

    def _link_semantic_similarity(
        self,
        chunks: List[DocChunk],
        symbol_index: Dict[str, List[CodeSymbolRef]],
        add_edge: Any,
        seen_edges: Set[Tuple[str, str, str]],
        device: str = "auto",
        semantic_engine: str = "auto",
        top_k: int = 5,
        min_similarity: float = 0.60,
        cancel_event: Optional[threading.Event] = None,
        embed_timeout_seconds: float = DEFAULT_EMBED_TIMEOUT_SECONDS,
    ) -> None:
        """
        Accelerate INFERRED `conceptually_related_to` linking across large chunk/symbol sets
        using GraphGPUAccelerator (`embed_texts` + `cosine_similarity_topk`) with fast
        vectorized NumPy BLAS TF-IDF fallback and bounded embedding timeouts.
        """
        _check_cancelled(cancel_event, "semantic_linking")
        if not chunks or not symbol_index:
            return

        eff_engine = (semantic_engine or "auto").strip().lower()
        if eff_engine == "off":
            return

        unique_symbols: List[CodeSymbolRef] = []
        seen_sym_ids: Set[str] = set()
        for sym_list in symbol_index.values():
            for sym in sym_list:
                if sym.node_id not in seen_sym_ids:
                    seen_sym_ids.add(sym.node_id)
                    unique_symbols.append(sym)

        if not unique_symbols:
            return

        chunk_texts = [f"{c.heading_breadcrumb} {c.content[:400]}".strip() for c in chunks]
        sym_texts = [
            " ".join(
                p
                for p in (
                    s.symbol_name,
                    s.symbol_type,
                    s.file_path,
                    s.signature or "",
                    s.docstring or "",
                )
                if p
            )
            for s in unique_symbols
        ]

        matches: Optional[List[List[Tuple[int, float]]]] = None
        used_gpu_embeddings = False
        backend_tag = "numpy-blas-tfidf"

        emb_kind = (
            os.getenv("PB_EMBED_KIND")
            or os.getenv("OM_EMBED_KIND")
            or getattr(env, "emb_kind", "synthetic")
            or "synthetic"
        ).strip().lower()

        skip_heavy_embed = (
            eff_engine in ("tfidf", "numpy", "blas")
            or (eff_engine == "auto" and (device == "cpu" or emb_kind == "synthetic"))
        )

        if not skip_heavy_embed:
            def _run_gpu_embed() -> Tuple[Optional[List[List[Tuple[int, float]]]], str, bool]:
                from projectbrain.graphify_engine.gpu_accelerator import GraphGPUAccelerator  # type: ignore

                if not (hasattr(GraphGPUAccelerator, "embed_texts") and hasattr(GraphGPUAccelerator, "cosine_similarity_topk")):
                    return None, "numpy-blas-tfidf", False

                n_chunks = len(chunk_texts)
                joint_texts = chunk_texts + sym_texts
                try:
                    joint_res = GraphGPUAccelerator.embed_texts(
                        joint_texts,
                        engine=semantic_engine,
                        device=device,
                    )
                except TypeError:
                    joint_res = GraphGPUAccelerator.embed_texts(joint_texts)

                emb_meta: Dict[str, Any] = {}
                if isinstance(joint_res, tuple) and len(joint_res) == 2 and isinstance(joint_res[1], dict):
                    joint_vecs, emb_meta = joint_res
                else:
                    joint_vecs = joint_res

                if emb_meta.get("disabled"):
                    return [], "disabled", True

                q_vecs = joint_vecs[:n_chunks]
                t_vecs = joint_vecs[n_chunks:]

                try:
                    raw_sim = GraphGPUAccelerator.cosine_similarity_topk(
                        q_vecs,
                        t_vecs,
                        top_k=min(top_k, len(unique_symbols)),
                        min_score=min_similarity,
                        device=device,
                    )
                except TypeError:
                    try:
                        raw_sim = GraphGPUAccelerator.cosine_similarity_topk(
                            q_vecs,
                            t_vecs,
                            top_k=min(top_k, len(unique_symbols)),
                            threshold=min_similarity,
                        )
                    except TypeError:
                        raw_sim = GraphGPUAccelerator.cosine_similarity_topk(
                            q_vecs,
                            t_vecs,
                            top_k=min(top_k, len(unique_symbols)),
                        )

                sim_meta: Dict[str, Any] = {}
                if isinstance(raw_sim, tuple) and len(raw_sim) == 2 and isinstance(raw_sim[1], dict):
                    raw_pairs, sim_meta = raw_sim
                else:
                    raw_pairs = raw_sim
                norm = self._normalize_bipartite_topk(raw_pairs, len(chunks))
                tag = str(sim_meta.get("backend_used") or emb_meta.get("engine_used") or "gpu-embeddings")
                return norm, tag, False

            executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            try:
                fut = executor.submit(_run_gpu_embed)
                res_matches, res_tag, disabled = fut.result(timeout=max(0.1, float(embed_timeout_seconds)))
                if disabled:
                    return
                if res_matches is not None:
                    matches = res_matches
                    backend_tag = res_tag
                    used_gpu_embeddings = True
            except concurrent.futures.TimeoutError:
                logger.warning(
                    "GraphGPUAccelerator.embed_texts timed out after %.1fs; falling back to fast BLAS TF-IDF linker.",
                    embed_timeout_seconds,
                )
            except ImportError as exc:
                logger.debug("GraphGPUAccelerator unavailable (%s); using BLAS TF-IDF linker.", exc)
            except Exception as exc:
                logger.debug("GraphGPUAccelerator semantic linking failed (%s); falling back to BLAS.", exc)
            finally:
                executor.shutdown(wait=False, cancel_futures=True)

        _check_cancelled(cancel_event, "semantic_linking")
        if matches is None:
            matches = self._vectorized_bipartite_tfidf_topk(
                chunk_texts,
                sym_texts,
                top_k=min(top_k, len(unique_symbols)),
                min_similarity=max(0.62, min_similarity) if eff_engine == "auto" and min_similarity >= 0.60 else min_similarity,
            )
            backend_tag = "numpy-blas-tfidf"
        for c_idx, neighs in enumerate(matches):
            chunk = chunks[c_idx]
            for s_idx, raw_score in neighs:
                if not (0 <= s_idx < len(unique_symbols)):
                    continue
                if raw_score < min_similarity:
                    continue
                sym = unique_symbols[s_idx]
                if (chunk.chunk_id, sym.node_id, "documents_symbol") in seen_edges:
                    continue
                if (chunk.chunk_id, sym.node_id, "conceptually_related_to") in seen_edges:
                    continue
                clamped_score = round(min(0.90, max(0.60, float(raw_score))), 4)
                add_edge(
                    CrossLinkEdge(
                        source_id=chunk.chunk_id,
                        target_id=sym.node_id,
                        relation="conceptually_related_to",
                        confidence="INFERRED",
                        confidence_score=clamped_score,
                        evidence=f"Semantic similarity ({backend_tag}, score={clamped_score:.2f}) in {chunk.heading_breadcrumb}",
                        metadata={
                            "doc_path": chunk.doc_path,
                            "symbol_name": sym.symbol_name,
                            "symbol_type": sym.symbol_type,
                            "source_file": sym.file_path,
                            "backend": backend_tag,
                        },
                    )
                )

    def link_tests_to_code(
        self,
        graph_data: Union[GraphDelta, Dict[str, Any]],
        chunks: List[DocChunk],
        cancel_event: Optional[threading.Event] = None,
    ) -> List[CrossLinkEdge]:
        """
        Emit verifies_symbol and verifies_requirement edges from test AST nodes.
        """
        _check_cancelled(cancel_event, "test_linking")
        test_edges: List[CrossLinkEdge] = []
        seen_edges: Set[Tuple[str, str, str]] = set()

        raw_nodes: List[Dict[str, Any]] = []
        raw_edges: List[Dict[str, Any]] = []

        if isinstance(graph_data, GraphDelta):
            raw_nodes = [n.to_dict() if hasattr(n, "to_dict") else n.model_dump() for n in graph_data.nodes]
            raw_edges = [e.to_dict() if hasattr(e, "to_dict") else e.model_dump() for e in graph_data.edges]
        elif isinstance(graph_data, dict):
            raw_nodes = graph_data.get("nodes", [])
            raw_edges = graph_data.get("edges", [])

        # Build symbol lookup by id and label
        code_nodes_by_label: Dict[str, List[Dict[str, Any]]] = {}
        code_nodes_by_id: Dict[str, Dict[str, Any]] = {}
        for n in raw_nodes:
            lbl = n.get("label") or ""
            nid = n.get("id") or ""
            if nid:
                code_nodes_by_id[nid] = n
            if lbl:
                code_nodes_by_label.setdefault(lbl, []).append(n)

        # Map requirements (AC-*) to doc chunks
        ac_to_chunks: Dict[str, List[DocChunk]] = {}
        ac_re = re.compile(r"\b(AC-[A-Z0-9\-]+)\b")
        for chunk in chunks:
            matches = set(ac_re.findall(chunk.content) + ac_re.findall(chunk.heading_breadcrumb))
            for ac in matches:
                ac_to_chunks.setdefault(ac, []).append(chunk)

        # Scan test nodes
        test_nodes = [
            n for n in raw_nodes
            if (n.get("source_file") or "").startswith("tests/")
            or (n.get("label") or "").startswith("test_")
        ]

        for tnode in test_nodes:
            _check_cancelled(cancel_event, "test_linking")
            tnid = tnode.get("id") or ""
            tlabel = tnode.get("label") or ""
            tfile = tnode.get("source_file") or ""

            # 1. Map test calls to target code nodes from graph edges
            for edge in raw_edges:
                if edge.get("source") == tnid and edge.get("relation") in ("calls", "imports"):
                    target_id = edge.get("target")
                    if target_id and target_id in code_nodes_by_id:
                        k = (tnid, target_id, "verifies_symbol")
                        if k not in seen_edges:
                            seen_edges.add(k)
                            test_edges.append(
                                CrossLinkEdge(
                                    source_id=tnid,
                                    target_id=target_id,
                                    relation="verifies_symbol",
                                    confidence="EXTRACTED",
                                    confidence_score=1.0,
                                    evidence=f"Test {tlabel} invokes target node {target_id}",
                                    metadata={"test_file": tfile},
                                )
                            )

            # 2. Test name heuristic: test_chunk_markdown_document -> chunk_markdown_document
            clean_test_target = tlabel.replace("test_", "")
            if clean_test_target in code_nodes_by_label:
                for cnode in code_nodes_by_label[clean_test_target]:
                    target_id = cnode.get("id")
                    if target_id and (tnid, target_id, "verifies_symbol") not in seen_edges:
                        seen_edges.add((tnid, target_id, "verifies_symbol"))
                        test_edges.append(
                            CrossLinkEdge(
                                source_id=tnid,
                                target_id=target_id,
                                relation="verifies_symbol",
                                confidence="EXTRACTED",
                                confidence_score=1.0,
                                evidence=f"Test function {tlabel} directly targets symbol {clean_test_target}",
                                metadata={"test_file": tfile},
                            )
                        )

            # 3. Requirement verification (verifies_requirement)
            tmeta = tnode.get("metadata") or {}
            docstr = tmeta.get("docstring") or ""
            ac_matches = set(ac_re.findall(docstr) + ac_re.findall(tlabel))
            for ac in ac_matches:
                if ac in ac_to_chunks:
                    for chunk in ac_to_chunks[ac]:
                        k = (tnid, chunk.chunk_id, "verifies_requirement")
                        if k not in seen_edges:
                            seen_edges.add(k)
                            test_edges.append(
                                CrossLinkEdge(
                                    source_id=tnid,
                                    target_id=chunk.chunk_id,
                                    relation="verifies_requirement",
                                    confidence="EXTRACTED",
                                    confidence_score=1.0,
                                    evidence=f"Test {tlabel} verifies requirement {ac} documented in {chunk.doc_path}",
                                    metadata={"requirement": ac, "test_file": tfile},
                                )
                            )

        return test_edges

    @staticmethod
    def _normalize_route_path(prefix: str, path: str, controller_name: str = "") -> str:
        raw_p = (prefix or "").strip()
        sub_p = (path or "").strip()
        if controller_name:
            ctrl_slug = re.sub(r"Controller$", "", controller_name, flags=re.IGNORECASE).lower()
            raw_p = re.sub(r"\[controller\]", ctrl_slug, raw_p, flags=re.IGNORECASE)
            sub_p = re.sub(r"\[controller\]", ctrl_slug, sub_p, flags=re.IGNORECASE)
        combined = "/".join(p.strip("/") for p in (raw_p, sub_p) if p and p.strip("/"))
        return "/" + combined if combined else "/"

    @classmethod
    def _extract_multilang_symbols(
        cls,
        rel_file: str,
        content: str,
        ext: str,
        file_mtime: float,
        file_sha: str,
        raw_node_ids: Set[str],
        node_id_map: Dict[Tuple[str, str], str],
        is_test_file: bool = False,
    ) -> List[CodeSymbolRef]:
        """Lightweight O(N) line-based regex symbol & REST route extraction for non-Python stacks."""
        extracted: List[CodeSymbolRef] = []
        file_slug = re.sub(r"[^a-z0-9_]+", "_", rel_file.lower()).strip("_") or Path(rel_file).stem.lower()
        lines = content.splitlines()
        seen_keys: Set[Tuple[str, str]] = set()

        def _emit(
            sym_name: str,
            sym_type: str,
            line_no: int,
            signature: str,
            fallback_nid: str,
        ) -> None:
            k = (sym_type, sym_name)
            if not sym_name or k in seen_keys:
                return
            seen_keys.add(k)
            nid = (
                fallback_nid if fallback_nid in raw_node_ids
                else (
                    node_id_map.get((rel_file, sym_name))
                    or node_id_map.get((rel_file, sym_name.split(".")[-1]))
                    or node_id_map.get(("", sym_name))
                    or fallback_nid
                )
            )
            extracted.append(
                CodeSymbolRef(
                    node_id=nid,
                    symbol_name=sym_name,
                    symbol_type=sym_type,
                    file_path=rel_file,
                    start_line=line_no,
                    end_line=line_no,
                    signature=signature[:200],
                    docstring=None,
                    mtime=file_mtime,
                    sha256=file_sha,
                )
            )

        current_class = ""
        current_route_prefix = ""
        pending_route: Optional[Tuple[str, str, int]] = None

        # Precompile per-family line regexes (no nested quantifiers to avoid backtracking)
        if ext in (".ts", ".tsx", ".js", ".jsx"):
            ctrl_re = re.compile(r"@Controller\s*\(\s*(?:['\"`]([^'\"`]*)['\"`])?\s*\)")
            cls_re = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_][A-Za-z0-9_]*)\b")
            iface_re = re.compile(r"^\s*(?:export\s+)?(?:interface|enum)\s+([A-Za-z_][A-Za-z0-9_]*)\b")
            type_re = re.compile(r"^\s*(?:export\s+)?type\s+([A-Za-z_][A-Za-z0-9_]*)\s*=")
            fn_re = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)")
            arrow_re = re.compile(r"^\s*(?:export\s+)?const\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:async\s*)?\(([^)]*)\)\s*(?::[^=]+)?=>")
            nest_route_re = re.compile(r"@(Get|Post|Put|Delete|Patch|Options|Head)\s*\(\s*(?:['\"`]([^'\"`]*)['\"`])?\s*\)")
            express_route_re = re.compile(r"\b(?:app|router|server)\s*\.\s*(get|post|put|delete|patch|options|head)\s*\(\s*['\"`]([^'\"`]+)['\"`]")
            method_re = re.compile(r"^\s*(?:public\s+|private\s+|protected\s+|static\s+|async\s+|override\s+)*([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)\s*(?::\s*[^{;=]+)?\{")

            for lineno, line in enumerate(lines, start=1):
                m = ctrl_re.search(line)
                if m:
                    current_route_prefix = m.group(1) or ""
                    continue
                m = nest_route_re.search(line)
                if m:
                    pending_route = (m.group(1).upper(), m.group(2) or "", lineno)
                    r_path = cls._normalize_route_path(current_route_prefix, m.group(2) or "")
                    r_slug = re.sub(r"[^a-z0-9]+", "_", r_path.lower()).strip("_") or "root"
                    _emit(f"{m.group(1).upper()} {r_path}", "route", lineno, f"{m.group(1).upper()} {r_path}", f"route_{file_slug}_{m.group(1).lower()}_{r_slug}")
                    continue
                m = express_route_re.search(line)
                if m:
                    rmethod = m.group(1).upper()
                    r_path = cls._normalize_route_path(current_route_prefix, m.group(2))
                    r_slug = re.sub(r"[^a-z0-9]+", "_", r_path.lower()).strip("_") or "root"
                    _emit(f"{rmethod} {r_path}", "route", lineno, f"{rmethod} {r_path}", f"route_{file_slug}_{rmethod.lower()}_{r_slug}")
                m = cls_re.match(line)
                if m:
                    current_class = m.group(1)
                    ctype = "test" if is_test_file else "class"
                    _emit(current_class, ctype, lineno, f"class {current_class}", f"cls_{file_slug}_{current_class.lower()}")
                    continue
                m = iface_re.match(line) or type_re.match(line)
                if m:
                    iname = m.group(1)
                    _emit(iname, "interface", lineno, f"interface {iname}", f"iface_{file_slug}_{iname.lower()}")
                    continue
                m = fn_re.match(line) or arrow_re.match(line)
                if m:
                    fname, params = m.group(1), m.group(2).strip()
                    ftype = "test" if (is_test_file or fname.startswith("test")) else "function"
                    _emit(fname, ftype, lineno, f"({params})", f"fn_{file_slug}_{fname.lower()}")
                    pending_route = None
                    continue
                if current_class:
                    m = method_re.match(line)
                    if m:
                        mname, params = m.group(1), m.group(2).strip()
                        if mname not in _CONTROL_KEYWORDS and mname != "constructor":
                            qname = f"{current_class}.{mname}"
                            mtype = "test" if is_test_file else "method"
                            _emit(qname, mtype, lineno, f"({params})", f"meth_{file_slug}_{current_class.lower()}_{mname.lower()}")
                            pending_route = None

        elif ext == ".cs":
            cs_route_attr_re = re.compile(r"\[\s*Route\s*\(\s*\"([^\"]+)\"\s*\)\s*\]")
            cs_http_attr_re = re.compile(r"\[\s*Http(Get|Post|Put|Delete|Patch|Head|Options)\s*(?:\(\s*\"([^\"]*)\"\s*\))?\s*\]")
            cs_map_re = re.compile(r"\b(?:app|endpoints|group|routes)\s*\.\s*Map(Get|Post|Put|Delete|Patch)\s*\(\s*\"([^\"]+)\"")
            cs_cls_re = re.compile(r"^\s*(?:public|internal|private|protected|static|abstract|sealed|partial|\s)+(class|record|struct|interface|enum)\s+([A-Za-z_][A-Za-z0-9_]*)\b")
            cs_meth_re = re.compile(r"^\s*(?:public|internal|private|protected|static|virtual|override|async|new|\s)+[A-Za-z_][A-Za-z0-9_<>,\.\[\]\?]*(?:\s+[A-Za-z_][A-Za-z0-9_<>,\.\[\]\?]*)?\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)\s*(?:\{|=>|where\b|$)")

            deferred_http_attrs: List[Tuple[str, str, int]] = []
            for lineno, line in enumerate(lines, start=1):
                m = cs_route_attr_re.search(line)
                if m:
                    current_route_prefix = m.group(1)
                    continue
                m = cs_http_attr_re.search(line)
                if m:
                    deferred_http_attrs.append((m.group(1).upper(), m.group(2) or "", lineno))
                    continue
                m = cs_map_re.search(line)
                if m:
                    rmethod = m.group(1).upper()
                    r_path = cls._normalize_route_path("", m.group(2))
                    r_slug = re.sub(r"[^a-z0-9]+", "_", r_path.lower()).strip("_") or "root"
                    _emit(f"{rmethod} {r_path}", "route", lineno, f"{rmethod} {r_path}", f"route_{file_slug}_{rmethod.lower()}_{r_slug}")
                m = cs_cls_re.match(line)
                if m:
                    kind, cname = m.group(1), m.group(2)
                    current_class = cname
                    if deferred_http_attrs:
                        for h_method, h_sub, h_line in deferred_http_attrs:
                            r_path = cls._normalize_route_path(current_route_prefix, h_sub, cname)
                            r_slug = re.sub(r"[^a-z0-9]+", "_", r_path.lower()).strip("_") or "root"
                            _emit(f"{h_method} {r_path}", "route", h_line, f"{h_method} {r_path}", f"route_{file_slug}_{h_method.lower()}_{r_slug}")
                        deferred_http_attrs.clear()
                    sym_type = "interface" if kind == "interface" else ("test" if is_test_file else "class")
                    prefix_tag = "iface" if kind == "interface" else "cls"
                    _emit(cname, sym_type, lineno, f"{kind} {cname}", f"{prefix_tag}_{file_slug}_{cname.lower()}")
                    continue
                m = cs_meth_re.match(line)
                if m:
                    mname, params = m.group(1), m.group(2).strip()
                    if mname not in _CONTROL_KEYWORDS and mname != current_class:
                        qname = f"{current_class}.{mname}" if current_class else mname
                        mtype = "test" if is_test_file else ("method" if current_class else "function")
                        _emit(qname, mtype, lineno, f"({params})", f"meth_{file_slug}_{current_class.lower()}_{mname.lower()}" if current_class else f"fn_{file_slug}_{mname.lower()}")
                        if deferred_http_attrs:
                            for h_method, h_sub, h_line in deferred_http_attrs:
                                r_path = cls._normalize_route_path(current_route_prefix, h_sub, current_class)
                                r_slug = re.sub(r"[^a-z0-9]+", "_", r_path.lower()).strip("_") or "root"
                                _emit(f"{h_method} {r_path}", "route", h_line, f"{h_method} {r_path}", f"route_{file_slug}_{h_method.lower()}_{r_slug}")
                            deferred_http_attrs.clear()

            for h_method, h_sub, h_line in deferred_http_attrs:
                r_path = cls._normalize_route_path(current_route_prefix, h_sub, current_class)
                r_slug = re.sub(r"[^a-z0-9]+", "_", r_path.lower()).strip("_") or "root"
                _emit(f"{h_method} {r_path}", "route", h_line, f"{h_method} {r_path}", f"route_{file_slug}_{h_method.lower()}_{r_slug}")

        elif ext == ".go":
            go_type_re = re.compile(r"^type\s+([A-Za-z_][A-Za-z0-9_]*)\s+(struct|interface)\b")
            go_func_re = re.compile(r"^func\s+(?:\(\s*[A-Za-z0-9_]+\s+\*?([A-Za-z_][A-Za-z0-9_]*)\s*\)\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)")
            go_route_re = re.compile(r"\b(?:r|router|mux|app|e|g|v\d+|group)\s*\.\s*(GET|POST|PUT|DELETE|PATCH|HandleFunc|Handle)\s*\(\s*\"([^\"]+)\"")

            for lineno, line in enumerate(lines, start=1):
                m = go_type_re.match(line)
                if m:
                    tname, tkind = m.group(1), m.group(2)
                    stype = "interface" if tkind == "interface" else "class"
                    _emit(tname, stype, lineno, f"type {tname} {tkind}", f"{'iface' if stype == 'interface' else 'cls'}_{file_slug}_{tname.lower()}")
                    continue
                m = go_func_re.match(line)
                if m:
                    recv, fname, params = m.group(1), m.group(2), m.group(3).strip()
                    qname = f"{recv}.{fname}" if recv else fname
                    ftype = "test" if (is_test_file or fname.startswith("Test")) else ("method" if recv else "function")
                    _emit(qname, ftype, lineno, f"({params})", f"{'meth' if recv else 'fn'}_{file_slug}_{qname.lower().replace('.', '_')}")
                m = go_route_re.search(line)
                if m:
                    raw_m = m.group(1).upper()
                    rmethod = "ANY" if raw_m in ("HANDLEFUNC", "HANDLE") else raw_m
                    r_path = cls._normalize_route_path("", m.group(2))
                    r_slug = re.sub(r"[^a-z0-9]+", "_", r_path.lower()).strip("_") or "root"
                    _emit(f"{rmethod} {r_path}", "route", lineno, f"{rmethod} {r_path}", f"route_{file_slug}_{rmethod.lower()}_{r_slug}")

        elif ext == ".java":
            jv_cls_re = re.compile(r"^\s*(?:public|protected|private|abstract|final|static|\s)*(class|interface|record|enum)\s+([A-Za-z_][A-Za-z0-9_]*)\b")
            jv_req_map_re = re.compile(r"@(Get|Post|Put|Delete|Patch|Request)Mapping(?:\s*\(\s*(?:(?:value|path)\s*=\s*)?[\"']([^\"']*)[\"'][^)]*\))?")
            jv_meth_re = re.compile(r"^\s*(?:public|protected|private)\s+(?:static\s+|final\s+|synchronized\s+|abstract\s+)*[A-Za-z_][A-Za-z0-9_<>,\.\[\]\?]*\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)")

            pending_java_route: Optional[Tuple[str, str, int]] = None
            for lineno, line in enumerate(lines, start=1):
                m = jv_req_map_re.search(line)
                if m:
                    rm = m.group(1).upper()
                    rp = m.group(2) or ""
                    if rm == "REQUEST" and not current_class:
                        current_route_prefix = rp
                    else:
                        rm_norm = "ANY" if rm == "REQUEST" else rm
                        pending_java_route = (rm_norm, rp, lineno)
                    continue
                m = jv_cls_re.match(line)
                if m:
                    kind, cname = m.group(1), m.group(2)
                    current_class = cname
                    if pending_java_route and pending_java_route[0] == "ANY":
                        current_route_prefix = pending_java_route[1]
                        pending_java_route = None
                    sym_type = "interface" if kind == "interface" else ("test" if is_test_file else "class")
                    _emit(cname, sym_type, lineno, f"{kind} {cname}", f"{'iface' if sym_type == 'interface' else 'cls'}_{file_slug}_{cname.lower()}")
                    continue
                m = jv_meth_re.match(line)
                if m:
                    mname, params = m.group(1), m.group(2).strip()
                    if mname not in _CONTROL_KEYWORDS and mname != current_class:
                        qname = f"{current_class}.{mname}" if current_class else mname
                        _emit(qname, "test" if is_test_file else "method", lineno, f"({params})", f"meth_{file_slug}_{current_class.lower()}_{mname.lower()}" if current_class else f"fn_{file_slug}_{mname.lower()}")
                        if pending_java_route:
                            rm_norm, rp, rl = pending_java_route
                            r_path = cls._normalize_route_path(current_route_prefix, rp)
                            r_slug = re.sub(r"[^a-z0-9]+", "_", r_path.lower()).strip("_") or "root"
                            _emit(f"{rm_norm} {r_path}", "route", rl, f"{rm_norm} {r_path}", f"route_{file_slug}_{rm_norm.lower()}_{r_slug}")
                            pending_java_route = None

        elif ext == ".rb":
            rb_cls_re = re.compile(r"^\s*(class|module)\s+([A-Za-z_][A-Za-z0-9_:]*)\b")
            rb_def_re = re.compile(r"^\s*def\s+(?:self\.)?([A-Za-z_][A-Za-z0-9_?!]*)(?:\s*\(([^)]*)\))?")
            rb_route_re = re.compile(r"^\s*(get|post|put|patch|delete)\s+['\"]([^'\"]+)['\"]")

            for lineno, line in enumerate(lines, start=1):
                m = rb_cls_re.match(line)
                if m:
                    current_class = m.group(2)
                    _emit(current_class, "test" if is_test_file else "class", lineno, f"{m.group(1)} {current_class}", f"cls_{file_slug}_{current_class.lower().replace(':', '_')}")
                    continue
                m = rb_def_re.match(line)
                if m:
                    mname, params = m.group(1), (m.group(2) or "").strip()
                    qname = f"{current_class}.{mname}" if current_class else mname
                    _emit(qname, "test" if is_test_file else ("method" if current_class else "function"), lineno, f"({params})", f"meth_{file_slug}_{qname.lower().replace('.', '_').replace(':', '_')}")
                    continue
                m = rb_route_re.match(line)
                if m:
                    rmethod = m.group(1).upper()
                    r_path = cls._normalize_route_path("", m.group(2))
                    r_slug = re.sub(r"[^a-z0-9]+", "_", r_path.lower()).strip("_") or "root"
                    _emit(f"{rmethod} {r_path}", "route", lineno, f"{rmethod} {r_path}", f"route_{file_slug}_{rmethod.lower()}_{r_slug}")

        return extracted

    # Helper methods for AST inspection
    @staticmethod
    def _format_ast_signature(node: Union[ast.FunctionDef, ast.AsyncFunctionDef]) -> str:
        params = []
        for a in node.args.posonlyargs:
            params.append(a.arg)
        if node.args.posonlyargs:
            params.append("/")
        for a in node.args.args:
            params.append(a.arg)
        if node.args.vararg:
            params.append(f"*{node.args.vararg.arg}")
        elif node.args.kwonlyargs:
            params.append("*")
        for a in node.args.kwonlyargs:
            params.append(a.arg)
        if node.args.kwarg:
            params.append(f"**{node.args.kwarg.arg}")
        return f"({', '.join(params)})"

    @staticmethod
    def _extract_param_names_from_signature(sig: str) -> List[str]:
        cleaned = sig.strip("() ")
        names = []
        for part in cleaned.split(","):
            part = part.strip()
            if not part or part in ("/", "*"):
                continue
            name = part.split("=")[0].split(":")[0].strip().lstrip("*")
            if name:
                names.append(name)
        return names

    @staticmethod
    def _extract_route_decorator(node: Union[ast.FunctionDef, ast.AsyncFunctionDef]) -> Optional[Tuple[str, str]]:
        for dec in node.decorator_list:
            if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute):
                attr = dec.func.attr.upper()
                if attr in ("GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"):
                    if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
                        return attr, dec.args[0].value
        return None

    @staticmethod
    def _get_mcp_tool_name(node: Union[ast.FunctionDef, ast.AsyncFunctionDef]) -> Optional[str]:
        for dec in node.decorator_list:
            if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute):
                if dec.func.attr == "tool":
                    for kw in dec.keywords:
                        if kw.arg == "name" and isinstance(kw.value, ast.Constant):
                            return str(kw.value.value)
                    if dec.args and isinstance(dec.args[0], ast.Constant):
                        return str(dec.args[0].value)
                    return node.name
            elif isinstance(dec, ast.Attribute) and dec.attr == "tool":
                return node.name
        return None

    @classmethod
    def _is_mcp_tool(cls, node: Union[ast.FunctionDef, ast.AsyncFunctionDef]) -> bool:
        return cls._get_mcp_tool_name(node) is not None

    @staticmethod
    def _extract_cli_command(call_node: ast.Call) -> Optional[str]:
        if isinstance(call_node.func, ast.Attribute) and call_node.func.attr == "add_parser":
            if call_node.args and isinstance(call_node.args[0], ast.Constant) and isinstance(call_node.args[0].value, str):
                return call_node.args[0].value
        return None

    @staticmethod
    def _to_snake_case(name: str) -> str:
        s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
        return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()

    @staticmethod
    def _to_camel_case(name: str) -> str:
        parts = name.split("_")
        return parts[0] + "".join(p.capitalize() for p in parts[1:])


class UnifiedKBBuilder:
    """
    High-level orchestrator executing end-to-end KB synthesis, chunking, linking,
    cognitive memory persistence, and traceability inspection.
    """

    def __init__(
        self,
        workspace_path: Union[str, Path] = ".",
        registry: Optional[Any] = None,
        device: str = "auto",
        ocr_device: str = "auto",
        ocr_engine: str = "auto",
        semantic_engine: str = "auto",
        store: Optional[GraphStore] = None,
    ):
        self.workspace_path = Path(workspace_path).resolve()
        self.device = device
        self.ocr_device = ocr_device
        self.ocr_engine = ocr_engine
        self.semantic_engine = semantic_engine
        self.linker = CodeDocLinker(
            workspace_path=self.workspace_path,
            device=device,
            ocr_device=ocr_device,
            ocr_engine=ocr_engine,
            semantic_engine=semantic_engine,
        )
        self.store: Optional[GraphStore] = store
        self.last_drift_items: List[CodeDocDrift] = []
        if registry is not None:
            self.registry = registry
        else:
            try:
                from projectbrain.plugins.registry import get_default_registry
                self.registry = get_default_registry()
            except Exception:
                self.registry = None

    @staticmethod
    def _merge_delta_dict(target: GraphDelta, raw_delta: Optional[Dict[str, Any]], project_id: str) -> None:
        if not isinstance(raw_delta, dict):
            return
        seen_nodes = {n.id for n in target.nodes}
        for n in raw_delta.get("nodes") or []:
            node_obj = n if isinstance(n, GraphNode) else GraphNode(**{**n, "project_id": n.get("project_id") or project_id})
            if node_obj.id not in seen_nodes:
                target.nodes.append(node_obj)
                seen_nodes.add(node_obj.id)
        seen_edges = {(e.source, e.target, e.relation) for e in target.edges}
        for e in raw_delta.get("edges") or []:
            edge_obj = e if isinstance(e, GraphEdge) else GraphEdge(**{**e, "project_id": e.get("project_id") or project_id})
            ek = (edge_obj.source, edge_obj.target, edge_obj.relation)
            if ek not in seen_edges:
                target.edges.append(edge_obj)
                seen_edges.add(ek)

    @staticmethod
    def _resolve_exporters(active_registry: Optional[Any], project_id: str) -> Dict[str, Any]:
        exporters_by_fmt: Dict[str, Any] = {}
        if active_registry is None or not hasattr(active_registry, "resolve_all"):
            return exporters_by_fmt
        try:
            for exp in active_registry.resolve_all("doc_exporter", project_id=project_id):
                fmt = (
                    getattr(exp, "export_format", None)
                    or exp.metadata.plugin_id.rsplit(".", 1)[-1]
                ).lower()
                if fmt not in exporters_by_fmt:
                    exporters_by_fmt[fmt] = exp
        except Exception as e:
            logger.debug("doc_exporter plugin resolution skipped: %s", e)
        return exporters_by_fmt

    @staticmethod
    def _preload_existing_chunk_memories(
        project_id: str,
        branch: str,
        chunk_ids: Set[str],
    ) -> Dict[str, str]:
        """Single upfront preload query mapping chunk_id -> memory id (replaces O(N) LIKE scans)."""
        existing_map: Dict[str, str] = {}
        if not chunk_ids:
            return existing_map
        uid = f"{project_id}:{branch}"
        try:
            with tenant_context(project_id, branch):
                rows = db.fetchall(
                    "SELECT id, meta FROM memories WHERE user_id IN (?, ?, ?, ?) AND meta IS NOT NULL",
                    (uid, project_id, "anonymous", "default"),
                )
        except Exception as e:
            logger.debug("Preload existing chunk memories error: %s", e)
            return existing_map

        for row in rows or []:
            if not isinstance(row, dict):
                continue
            raw_meta = row.get("meta")
            if not raw_meta:
                continue
            try:
                meta_obj = json.loads(raw_meta) if isinstance(raw_meta, str) else raw_meta
            except Exception:
                continue
            if not isinstance(meta_obj, dict):
                continue
            meta_proj = meta_obj.get("project_id")
            if meta_proj and str(meta_proj) != project_id:
                continue
            cid = meta_obj.get("chunk_id")
            rid = row.get("id")
            if cid and rid and cid in chunk_ids and str(cid) not in existing_map:
                existing_map[str(cid)] = str(rid)
        return existing_map

    @staticmethod
    def _upsert_waypoints_batch(
        project_id: str,
        branch: str,
        graph_delta: GraphDelta,
        cross_edges: List[CrossLinkEdge],
        chunk_memory_map: Dict[str, str],
        cancel_event: Optional[threading.Event] = None,
        max_waypoints: int = DEFAULT_MAX_WAYPOINTS,
        max_chunks_per_symbol: int = DEFAULT_MAX_CHUNKS_PER_SYMBOL_WP,
    ) -> int:
        """Dialect-safe (SQLite + PostgreSQL) deduplicated and capped waypoint upsert."""
        if max_waypoints <= 0 or not chunk_memory_map:
            return 0
        now_ms = int(time.time() * 1000)

        sym_to_chunks: Dict[str, List[str]] = {}
        sym_to_chunk_seen: Dict[str, Set[str]] = {}
        for edge in cross_edges:
            if edge.relation in ("documents_symbol", "conceptually_related_to"):
                if edge.source_id not in chunk_memory_map:
                    continue
                seen_set = sym_to_chunk_seen.setdefault(edge.target_id, set())
                if edge.source_id in seen_set or len(seen_set) >= max_chunks_per_symbol:
                    continue
                seen_set.add(edge.source_id)
                sym_to_chunks.setdefault(edge.target_id, []).append(edge.source_id)

        upsert_sql = (
            "INSERT INTO waypoints (src_id, dst_id, dst_sector, user_id, weight, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (src_id, dst_id) DO UPDATE SET "
            "dst_sector = EXCLUDED.dst_sector, user_id = EXCLUDED.user_id, "
            "weight = EXCLUDED.weight, updated_at = EXCLUDED.updated_at"
        )
        seen_pairs: Set[Tuple[str, str]] = set()
        inserted = 0

        with tenant_context(project_id, branch):
            for edge in graph_delta.edges:
                _check_cancelled(cancel_event, "waypoints")
                if inserted >= max_waypoints:
                    break
                if edge.relation not in ("calls", "imports"):
                    continue
                src_sym_chunks = sym_to_chunks.get(edge.source)
                tgt_sym_chunks = sym_to_chunks.get(edge.target)
                if not src_sym_chunks or not tgt_sym_chunks:
                    continue
                for c1 in src_sym_chunks:
                    if inserted >= max_waypoints:
                        break
                    m1 = chunk_memory_map.get(c1)
                    if not m1:
                        continue
                    for c2 in tgt_sym_chunks:
                        if inserted >= max_waypoints:
                            break
                        if c1 == c2:
                            continue
                        m2 = chunk_memory_map.get(c2)
                        if not m2 or m1 == m2:
                            continue
                        pk = (m1, m2)
                        if pk in seen_pairs:
                            continue
                        seen_pairs.add(pk)
                        try:
                            db.execute(
                                upsert_sql,
                                (m1, m2, "semantic", "system", 1.0, now_ms, now_ms),
                            )
                            inserted += 1
                        except Exception as e:
                            logger.debug("Failed to upsert waypoint %s -> %s: %s", m1, m2, e)
        return inserted

    def build_unified_kb_sync(
        self,
        project_id: str = "project-brain",
        branch: str = "main",
        persist_memory: bool = True,
        output_dir: Optional[str] = None,
        generate_office_exports: bool = True,
        store: Optional[GraphStore] = None,
        db_path: Optional[str] = None,
        registry: Optional[Any] = None,
        device: str = "auto",
        ocr_device: str = "auto",
        ocr_engine: str = "auto",
        workers: Optional[int] = None,
        semantic_engine: str = "auto",
        kb_layout: Optional[Dict[str, Any]] = None,
        folder_mapping: Optional[Dict[str, str]] = None,
        cancel_event: Optional[threading.Event] = None,
        progress_callback: Optional[Callable[[int, str, str], None]] = None,
        skip_heavy_ocr: bool = True,
        per_file_timeout_seconds: float = 20.0,
        max_doc_files: int = DEFAULT_MAX_DOC_FILES,
        max_source_files: int = DEFAULT_MAX_SOURCE_FILES,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    ) -> Dict[str, Any]:
        """Synchronous entry point safe to invoke from background worker threads."""
        coro = self.build_unified_kb(
            project_id=project_id,
            branch=branch,
            persist_memory=persist_memory,
            output_dir=output_dir,
            generate_office_exports=generate_office_exports,
            store=store,
            db_path=db_path,
            registry=registry,
            device=device,
            ocr_device=ocr_device,
            ocr_engine=ocr_engine,
            workers=workers,
            semantic_engine=semantic_engine,
            kb_layout=kb_layout,
            folder_mapping=folder_mapping,
            cancel_event=cancel_event,
            progress_callback=progress_callback,
            skip_heavy_ocr=skip_heavy_ocr,
            per_file_timeout_seconds=per_file_timeout_seconds,
            max_doc_files=max_doc_files,
            max_source_files=max_source_files,
            max_file_bytes=max_file_bytes,
        )
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()

    async def build_unified_kb(
        self,
        project_id: str = "project-brain",
        branch: str = "main",
        persist_memory: bool = True,
        output_dir: Optional[str] = None,
        generate_office_exports: bool = True,
        store: Optional[GraphStore] = None,
        db_path: Optional[str] = None,
        registry: Optional[Any] = None,
        device: str = "auto",
        ocr_device: str = "auto",
        ocr_engine: str = "auto",
        workers: Optional[int] = None,
        semantic_engine: str = "auto",
        kb_layout: Optional[Dict[str, Any]] = None,
        folder_mapping: Optional[Dict[str, str]] = None,
        cancel_event: Optional[threading.Event] = None,
        progress_callback: Optional[Callable[[int, str, str], None]] = None,
        skip_heavy_ocr: bool = True,
        per_file_timeout_seconds: float = 20.0,
        max_doc_files: int = DEFAULT_MAX_DOC_FILES,
        max_source_files: int = DEFAULT_MAX_SOURCE_FILES,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    ) -> Dict[str, Any]:
        """
        Non-hanging end-to-end execution:
        1. Pruned workspace discovery honoring kb_layout, folder_mapping, symlinks & safety caps.
        2. Extract AST workspace graph with Leiden clustering (via etl_parser plugins).
        3. Synthesize Markdown wiki and multimodal Office exports via doc_exporter plugins.
        4. Ingest and hierarchically chunk project docs with per-file timeouts & skip_heavy_ocr.
        5. Build multi-language symbol index & emit cross-linking edges (bounded semantic linking).
        6. Persist chunks to HSG cognitive memory (preloaded idempotency) & dialect-safe waypoints.
        7. Enrich GraphNode.metadata in GraphStore and persist manifest.
        """
        _check_cancelled(cancel_event, "startup")
        _emit_progress(progress_callback, 5, "scanning", "Scanning workspace files...")

        eff_device = self.device if (device == "auto" and self.device != "auto") else device
        eff_ocr_device = self.ocr_device if (ocr_device == "auto" and self.ocr_device != "auto") else ocr_device
        eff_ocr_engine = self.ocr_engine if (ocr_engine == "auto" and self.ocr_engine != "auto") else ocr_engine
        eff_semantic_engine = (
            getattr(self, "semantic_engine", "auto")
            if (semantic_engine == "auto" and getattr(self, "semantic_engine", "auto") != "auto")
            else semantic_engine
        )
        eff_max_source_files = max(1, int(max_source_files or DEFAULT_MAX_SOURCE_FILES))
        eff_max_doc_files = max(1, int(max_doc_files or DEFAULT_MAX_DOC_FILES))
        eff_max_file_bytes = max(1, int(max_file_bytes or DEFAULT_MAX_FILE_BYTES))
        eff_per_file_timeout = float(per_file_timeout_seconds) if per_file_timeout_seconds is not None else 20.0
        active_registry = registry if registry is not None else self.registry

        # 1. Resolve storage backends and tenant isolation (never mutate global env.database_url / db.conn!)
        if store is not None:
            self.store = store
        else:
            self.store = get_graph_store(
                db_path=db_path,
                project_id=project_id,
                registry=active_registry,
            )

        self.store.ensure_root_schema()
        if not self.store.is_root_branch(branch):
            self.store.ensure_branch_schema(project_id, branch)

        if persist_memory and getattr(db, "conn", None) is None:
            try:
                db.connect()
            except Exception as conn_exc:
                logger.warning("Database connection initialization warning: %s", conn_exc)

        base_out_dir = Path(output_dir or "docs/kb")
        wiki_dir = base_out_dir / "wiki"
        exports_dir = base_out_dir / "exports"

        layout_info = _parse_kb_layout(kb_layout, folder_mapping=folder_mapping)
        pruned_rel_prefixes = _build_pruned_rel_prefixes(
            self.workspace_path,
            extra_dirs=[wiki_dir, exports_dir, base_out_dir / "GRAPH_REPORT.md"],
            layout_ignore=layout_info["ignore_prefixes"],
        )

        # Pruned top-down discovery for source and doc trees
        if layout_info["has_entries"]:
            source_entry_paths: Optional[List[str]] = [e["path"] for e in layout_info["source_entries"]]
            doc_entry_paths: Optional[List[str]] = [e["path"] for e in layout_info["doc_entries"]]
        else:
            source_entry_paths = None
            doc_entry_paths = None

        etl_parsers: List[Any] = []
        if active_registry is not None and hasattr(active_registry, "resolve_all"):
            try:
                etl_parsers = active_registry.resolve_all("etl_parser", project_id=project_id)
            except Exception as e:
                logger.debug("etl_parser plugin resolution skipped: %s", e)

        extra_etl_parsers = [
            p
            for p in etl_parsers
            if getattr(getattr(p, "metadata", None), "plugin_id", "")
            not in ("etl.graphify_ast", "etl.multimodal_doc")
            and not (
                skip_heavy_ocr
                and "ocr" in str(getattr(getattr(p, "metadata", None), "plugin_id", "")).lower()
            )
        ]

        source_files, source_scan_stats = await asyncio.to_thread(
            _walk_pruned_files,
            self.workspace_path,
            source_entry_paths,
            SOURCE_EXTENSIONS,
            pruned_rel_prefixes,
            eff_max_source_files,
            eff_max_file_bytes,
            cancel_event,
            "scanning",
        )
        doc_files, doc_scan_stats = await asyncio.to_thread(
            _walk_pruned_files,
            self.workspace_path,
            doc_entry_paths,
            DOC_EXTENSIONS,
            pruned_rel_prefixes,
            eff_max_doc_files,
            eff_max_file_bytes,
            cancel_event,
            "scanning",
        )

        extra_etl_files: List[Tuple[Path, str]] = []
        if extra_etl_parsers:
            all_extra, _ = await asyncio.to_thread(
                _walk_pruned_files,
                self.workspace_path,
                doc_entry_paths,
                None,
                pruned_rel_prefixes | {"docs/kb"},
                eff_max_doc_files,
                eff_max_file_bytes,
                cancel_event,
                "scanning",
            )
            extra_etl_files = [
                (p, rel) for p, rel in all_extra
                if not rel.startswith("docs/kb")
            ]

        skipped_large_files: List[str] = list(
            dict.fromkeys(
                list(source_scan_stats.get("skipped_large_files") or [])
                + list(doc_scan_stats.get("skipped_large_files") or [])
            )
        )
        skipped_timeout_files: List[str] = []
        ocr_skipped_files: List[str] = []

        source_rel_paths = [rel for _, rel in source_files]
        _check_cancelled(cancel_event, "scanning")
        _emit_progress(
            progress_callback,
            15,
            "code_graph",
            f"Discovered {len(source_files)} source files and {len(doc_files)} documents; extracting code graph...",
        )

        # 2. Extract AST workspace graph (code and tests) via ETLParserPlugin
        ast_plugin = None
        for p in etl_parsers:
            pid = getattr(getattr(p, "metadata", None), "plugin_id", "")
            if pid == "etl.multimodal_doc":
                continue
            if pid == "etl.graphify_ast" or (
                hasattr(p, "can_parse") and p.can_parse(str(self.workspace_path), format_hint="workspace")
            ):
                ast_plugin = p
                break

        extractor = GraphifyExtractor(
            cache_dir=ast_plugin.config.get("cache_dir") if ast_plugin and isinstance(getattr(ast_plugin, "config", None), dict) else None,
            device=eff_device,
            workers=workers,
            semantic_engine=eff_semantic_engine,
        )
        _check_cancelled(cancel_event, "code_graph")
        if ast_plugin is not None and (
            getattr(getattr(ast_plugin, "metadata", None), "plugin_id", "") != "etl.graphify_ast"
            or "parse" in getattr(ast_plugin, "__dict__", {})
            or type(ast_plugin).__name__ != "GraphifyASTETLPlugin"
        ):
            parsed_ast = await ast_plugin.parse(
                str(self.workspace_path),
                source_name=str(self.workspace_path),
                project_id=project_id,
                branch=branch,
                metadata={
                    "include_docs": False,
                    "device": eff_device,
                    "workers": workers,
                    "scoped_paths": source_rel_paths,
                },
            )
            graph_delta = GraphDelta(project_id=project_id, branch=branch)
            self._merge_delta_dict(graph_delta, parsed_ast.get("graph_delta"), project_id)
        elif (ast_plugin is not None or active_registry is None) and source_rel_paths:
            use_cache = bool(ast_plugin.config.get("use_cache", True)) if ast_plugin else True
            graph_delta = await asyncio.to_thread(
                extractor.extract_workspace,
                workspace_path=self.workspace_path,
                project_id=project_id,
                branch=branch,
                scoped_paths=source_rel_paths,
                include_docs=False,
                use_cache=use_cache,
                device=eff_device,
                workers=workers,
                semantic_engine=eff_semantic_engine,
            )
        else:
            graph_delta = GraphDelta(project_id=project_id, branch=branch)

        _check_cancelled(cancel_event, "code_graph")
        _emit_progress(
            progress_callback,
            25,
            "code_graph",
            f"Code graph ready ({len(graph_delta.nodes)} nodes, {len(graph_delta.edges)} edges)",
        )

        # 3. Initial Doc Exports via DocExporterPlugin (with safe fallback)
        exporters_by_fmt = self._resolve_exporters(active_registry, project_id)
        export_ctx = {
            "workspace_path": str(self.workspace_path),
            "project_id": project_id,
            "branch": branch,
        }

        synthesizer = None
        if not exporters_by_fmt and active_registry is None:
            try:
                from projectbrain.graphify_engine.doc_synthesizer import ProjectDocSynthesizer
                synthesizer = ProjectDocSynthesizer(workspace_path=self.workspace_path)
            except ImportError:
                synthesizer = None

        def _run_initial_exports() -> None:
            if "wiki" in exporters_by_fmt:
                exporters_by_fmt["wiki"].export(graph_delta, str(wiki_dir), context=export_ctx)
            elif synthesizer is not None:
                synthesizer.synthesize_wiki(graph_delta, output_dir=wiki_dir)

            if generate_office_exports:
                if "docx" in exporters_by_fmt:
                    exporters_by_fmt["docx"].export(
                        graph_delta,
                        str(exports_dir / "ProjectBrain_Architecture_Spec.docx"),
                        context=export_ctx,
                    )
                elif synthesizer is not None:
                    synthesizer.export_docx_specification(
                        graph_delta,
                        output_path=exports_dir / "ProjectBrain_Architecture_Spec.docx",
                    )

                if "pptx" in exporters_by_fmt:
                    exporters_by_fmt["pptx"].export(
                        graph_delta,
                        str(exports_dir / "ProjectBrain_Architecture_Deck.pptx"),
                        context=export_ctx,
                    )
                elif synthesizer is not None:
                    synthesizer.export_pptx_architecture_deck(
                        graph_delta,
                        output_path=exports_dir / "ProjectBrain_Architecture_Deck.pptx",
                    )

        try:
            await asyncio.to_thread(_run_initial_exports)
        except Exception as e:
            logger.warning("DocExporterPlugin initial export warning: %s", e)

        _check_cancelled(cancel_event, "documents")

        # 4. Ingest and hierarchically chunk all project documentation + domain ETL parsers
        doc_pipeline = DocumentPipeline(extractor=extractor)
        if skip_heavy_ocr:
            ocr_options: Optional[Dict[str, Any]] = {"engine": "off"}
        else:
            ocr_options = doc_pipeline._build_ocr_options(
                ocr_engine=None if eff_ocr_engine == "auto" else eff_ocr_engine,
                ocr_device=None if eff_ocr_device == "auto" else eff_ocr_device,
            )

        if extra_etl_parsers and extra_etl_files:
            for abs_file, rel_file in extra_etl_files:
                _check_cancelled(cancel_event, "documents")
                ext = abs_file.suffix.lower()
                preview = ""
                if ext not in OFFICE_EXTENSIONS and ext != ".pdf":
                    try:
                        preview = await asyncio.to_thread(
                            lambda p=abs_file: p.read_text(encoding="utf-8", errors="replace")[:512]
                        )
                    except Exception:
                        preview = ""
                for ep in extra_etl_parsers:
                    try:
                        if ep.can_parse(rel_file, content_preview=preview):
                            ep_coro = ep.parse(
                                str(abs_file),
                                source_name=rel_file,
                                project_id=project_id,
                                branch=branch,
                            )
                            ep_res = (
                                await asyncio.wait_for(ep_coro, timeout=eff_per_file_timeout)
                                if eff_per_file_timeout > 0
                                else await ep_coro
                            )
                            ep_delta = ep_res.get("graph_delta")
                            if isinstance(ep_delta, dict):
                                ep_layout_meta = _resolve_doc_layout_meta(rel_file, layout_info)
                                for ep_node in ep_delta.get("nodes") or []:
                                    if isinstance(ep_node, dict) and ep_node.get("file_type") == "document":
                                        ep_meta = ep_node.setdefault("metadata", {})
                                        if isinstance(ep_meta, dict):
                                            for lk, lv in ep_layout_meta.items():
                                                ep_meta.setdefault(lk, lv)
                            self._merge_delta_dict(graph_delta, ep_delta, project_id)
                    except (asyncio.TimeoutError, TimeoutError):
                        logger.warning("Extra ETL parser timed out on %s", rel_file)
                        if rel_file not in skipped_timeout_files:
                            skipped_timeout_files.append(rel_file)
                    except Exception as ep_exc:
                        logger.debug(
                            "Extra ETL parser %s skipped %s: %s",
                            getattr(getattr(ep, "metadata", None), "plugin_id", "?"),
                            rel_file,
                            ep_exc,
                        )

        all_chunks: List[DocChunk] = []
        total_docs = len(doc_files)
        if total_docs == 0:
            _emit_progress(progress_callback, 55, "documents", "No documents matched for indexing")

        for d_idx, (abs_file, rel_file) in enumerate(doc_files, start=1):
            _check_cancelled(cancel_event, "documents")
            pct = 30 + int((d_idx / max(1, total_docs)) * 25)
            _emit_progress(
                progress_callback,
                pct,
                "documents",
                f"Indexing document {d_idx}/{total_docs}: {abs_file.name}",
            )

            ext = abs_file.suffix.lower()
            doc_layout_meta = _resolve_doc_layout_meta(rel_file, layout_info)

            async def _extract_single_doc(
                _path: Path = abs_file,
                _ext: str = ext,
                _opts: Optional[Dict[str, Any]] = ocr_options,
            ) -> str:
                if _ext in DOC_TEXT_EXTENSIONS or _ext in (".md", ".markdown", ".txt", ".rst", ".adoc"):
                    return await asyncio.to_thread(_path.read_text, encoding="utf-8", errors="replace")
                raw_bytes = await asyncio.to_thread(_path.read_bytes)
                if _opts is not None:
                    return await doc_pipeline._extract_content(_path, raw_bytes, ocr_options=_opts)
                return await doc_pipeline._extract_content(_path, raw_bytes)

            try:
                content = (
                    await asyncio.wait_for(_extract_single_doc(), timeout=eff_per_file_timeout)
                    if eff_per_file_timeout > 0
                    else await _extract_single_doc()
                )
            except (asyncio.TimeoutError, TimeoutError):
                logger.warning(
                    "Timed out after %.1fs extracting document %s; skipping.",
                    eff_per_file_timeout,
                    rel_file,
                )
                if rel_file not in skipped_timeout_files:
                    skipped_timeout_files.append(rel_file)
                continue
            except Exception as e:
                logger.debug("Failed to ingest doc %s: %s", rel_file, e)
                continue

            if ext == ".pdf" and skip_heavy_ocr and _is_blank_or_boilerplate_pdf_text(content):
                ocr_skipped_files.append(rel_file)
                logger.info("Skipping heavy OCR for image-only/scanned PDF: %s", rel_file)
                continue

            try:
                chunks = await asyncio.to_thread(
                    self.linker.chunk_markdown_document,
                    doc_path=rel_file,
                    content=content,
                    doc_node_id=f"doc:{rel_file}",
                )
                for c in chunks:
                    c.metadata.update(doc_layout_meta)
                all_chunks.extend(chunks)
            except Exception as e:
                logger.debug("Failed to chunk doc %s: %s", rel_file, e)

        _check_cancelled(cancel_event, "linking")
        _emit_progress(
            progress_callback,
            60,
            "linking",
            f"Building symbol index and linking {len(all_chunks)} document chunks...",
        )

        # 5. Build symbol index and emit cross-linking edges & drift via KnowledgeLinkerPlugin
        linker_plugins: List[Any] = []
        if active_registry is not None and hasattr(active_registry, "resolve_all"):
            try:
                linker_plugins = active_registry.resolve_all("knowledge_linker", project_id=project_id)
            except Exception as e:
                logger.debug("knowledge_linker plugin resolution skipped: %s", e)

        code_doc_plugin = next(
            (lp for lp in linker_plugins if getattr(getattr(lp, "metadata", None), "plugin_id", "") == "linker.code_doc"),
            None,
        )

        cross_edges: List[CrossLinkEdge] = []
        drift_items: List[CodeDocDrift] = []
        test_edges: List[CrossLinkEdge] = []

        if code_doc_plugin is not None or active_registry is None:
            if code_doc_plugin is not None and (
                "link" in getattr(code_doc_plugin, "__dict__", {})
                or type(code_doc_plugin).__name__ != "CodeDocLinkerPlugin"
            ):
                custom_res = await asyncio.to_thread(
                    code_doc_plugin.link,
                    project_id=project_id,
                    branch=branch,
                    graph_data=graph_delta,
                    chunks=all_chunks,
                    context={"workspace_path": str(self.workspace_path)},
                )
                for e_dict in custom_res.get("edges") or []:
                    cross_edges.append(e_dict if isinstance(e_dict, CrossLinkEdge) else CrossLinkEdge(**e_dict))
                for d_dict in custom_res.get("drift_items") or []:
                    drift_items.append(d_dict if isinstance(d_dict, CodeDocDrift) else CodeDocDrift(**d_dict))
            else:
                symbol_index = await asyncio.to_thread(
                    self.linker.build_symbol_index,
                    graph_delta,
                    kb_layout=kb_layout,
                    max_source_files=eff_max_source_files,
                    max_file_bytes=eff_max_file_bytes,
                    cancel_event=cancel_event,
                    pruned_rel_prefixes=pruned_rel_prefixes,
                )
                _check_cancelled(cancel_event, "linking")
                cross_edges, drift_items = await asyncio.to_thread(
                    self.linker.link_chunks_to_code,
                    all_chunks,
                    symbol_index,
                    graph_delta,
                    device=eff_device,
                    semantic_engine=eff_semantic_engine,
                    cancel_event=cancel_event,
                )
                _check_cancelled(cancel_event, "linking")
                test_edges = await asyncio.to_thread(
                    self.linker.link_tests_to_code,
                    graph_delta,
                    all_chunks,
                    cancel_event=cancel_event,
                )

        for lp in linker_plugins:
            _check_cancelled(cancel_event, "linking")
            lpid = getattr(getattr(lp, "metadata", None), "plugin_id", "")
            if lpid == "linker.code_doc":
                continue
            try:
                lp_res = await asyncio.to_thread(
                    lp.link,
                    project_id=project_id,
                    branch=branch,
                    graph_data=graph_delta,
                    chunks=all_chunks,
                    context={"workspace_path": str(self.workspace_path)},
                )
                if isinstance(lp_res, dict):
                    self._merge_delta_dict(graph_delta, lp_res.get("graph_delta"), project_id)
                    for e_dict in lp_res.get("edges") or []:
                        if isinstance(e_dict, CrossLinkEdge):
                            cross_edges.append(e_dict)
                        elif isinstance(e_dict, dict) and {"source_id", "target_id", "relation", "confidence", "confidence_score", "evidence"} <= set(e_dict.keys()):
                            cross_edges.append(CrossLinkEdge(**e_dict))
            except Exception as lp_exc:
                logger.debug("KnowledgeLinkerPlugin %s warning: %s", lpid, lp_exc)

        all_link_edges = cross_edges + test_edges
        self.last_drift_items = list(drift_items)

        _check_cancelled(cancel_event, "linking")
        _emit_progress(
            progress_callback,
            75,
            "linking",
            f"Linked {len(all_link_edges)} cross-domain edges ({len(drift_items)} drift alerts)",
        )

        # 6. Post-link trace matrix export via DocExporterPlugin
        if generate_office_exports and ("xlsx" in exporters_by_fmt or synthesizer is not None):
            def _export_mid_matrix() -> None:
                matrix_path = exports_dir / "ProjectBrain_Traceability_Matrix.xlsx"
                xlsx_linker_index = {
                    "links": [e.model_dump() for e in all_link_edges],
                    "chunks": [c.model_dump() for c in all_chunks],
                    "coverage": {},
                }
                if "xlsx" in exporters_by_fmt:
                    exporters_by_fmt["xlsx"].export(
                        graph_delta,
                        str(matrix_path),
                        linker_index=xlsx_linker_index,
                        context=export_ctx,
                    )
                elif synthesizer is not None:
                    synthesizer.export_xlsx_traceability_matrix(
                        graph_data=graph_delta,
                        output_path=matrix_path,
                        linker_index=xlsx_linker_index,
                    )
            try:
                await asyncio.to_thread(_export_mid_matrix)
            except Exception as e:
                logger.warning("Traceability matrix export warning: %s", e)

        _check_cancelled(cancel_event, "syncing")
        _emit_progress(
            progress_callback,
            82,
            "syncing",
            "Persisting HSG memories and associative waypoints...",
        )

        # 7. HSG Cognitive Memory & Waypoints Associative Graph Persistence (Preloaded + Dialect-Safe)
        chunk_memory_map: Dict[str, str] = {}
        if persist_memory and all_chunks:
            all_chunk_ids = {c.chunk_id for c in all_chunks}
            chunk_memory_map = await asyncio.to_thread(
                self._preload_existing_chunk_memories,
                project_id,
                branch,
                all_chunk_ids,
            )

            linked_by_chunk: Dict[str, List[str]] = {}
            for e in cross_edges:
                if e.relation in ("documents_symbol", "specifies_endpoint", "conceptually_related_to"):
                    linked_by_chunk.setdefault(e.source_id, []).append(e.target_id)

            tenant_uid = f"{project_id}:{branch}"
            with tenant_context(project_id, branch):
                for chunk in all_chunks:
                    _check_cancelled(cancel_event, "syncing")
                    if chunk.chunk_id in chunk_memory_map:
                        continue
                    linked_code_ids = linked_by_chunk.get(chunk.chunk_id, [])
                    mem_meta = {
                        "chunk_id": chunk.chunk_id,
                        "doc_path": chunk.doc_path,
                        "heading": chunk.heading_breadcrumb,
                        "sha256": chunk.sha256,
                        "doc_node_id": chunk.doc_node_id,
                        "linked_code_node_ids": linked_code_ids,
                        "project_id": project_id,
                        "branch": branch,
                        "doc_group": chunk.metadata.get("doc_group", ""),
                        "custom_label": chunk.metadata.get("custom_label", ""),
                        "kb_layer": chunk.metadata.get("kb_layer", "docs"),
                        "folder_path": chunk.metadata.get("folder_path", ""),
                    }
                    try:
                        mem_res = await add_hsg_memory(
                            content=chunk.content,
                            tags=f"doc,{chunk.doc_path}",
                            metadata=mem_meta,
                            user_id=tenant_uid,
                        )
                        mem_id = mem_res.get("id")
                        if mem_id:
                            chunk_memory_map[chunk.chunk_id] = mem_id
                    except Exception as e:
                        logger.debug("add_hsg_memory error for chunk %s: %s", chunk.chunk_id, e)

            _check_cancelled(cancel_event, "syncing")
            await asyncio.to_thread(
                self._upsert_waypoints_batch,
                project_id,
                branch,
                graph_delta,
                cross_edges,
                chunk_memory_map,
                cancel_event,
            )

        _check_cancelled(cancel_event, "syncing")
        _emit_progress(progress_callback, 90, "syncing", "Syncing enriched graph store and computing coverage...")

        # 8. Enrich GraphNode.metadata in GraphStore
        doc_by_sym: Dict[str, List[str]] = {}
        inf_by_sym: Dict[str, List[str]] = {}
        for edge in cross_edges:
            if edge.relation == "documents_symbol":
                doc_by_sym.setdefault(edge.target_id, []).append(edge.source_id)
            elif edge.relation == "conceptually_related_to":
                inf_by_sym.setdefault(edge.target_id, []).append(edge.source_id)

        test_by_sym: Dict[str, List[str]] = {}
        for edge in test_edges:
            if edge.relation == "verifies_symbol":
                test_by_sym.setdefault(edge.target_id, []).append(edge.source_id)

        drift_by_sym: Dict[str, List[str]] = {}
        for d in drift_items:
            drift_by_sym.setdefault(d.symbol_id, []).append(d.detail)

        # Add route, mcp_tool, cli, and missing multi-language symbols into graph_delta.nodes
        existing_node_ids = {n.id for n in graph_delta.nodes}
        for s in getattr(self.linker, "last_symbols", []):
            is_ml_sym = Path(s.file_path).suffix.lower() in MULTILANG_SOURCE_EXTENSIONS
            if s.node_id not in existing_node_ids and (
                s.symbol_type in ("route", "mcp_tool", "cli") or is_ml_sym
            ):
                graph_delta.nodes.append(
                    GraphNode(
                        id=s.node_id,
                        project_id=project_id,
                        label=s.symbol_name,
                        file_type="code",
                        source_file=s.file_path,
                        source_location=f"L{s.start_line}-L{s.end_line}",
                        metadata={
                            "kind": s.symbol_type,
                            "symbol_type": s.symbol_type,
                            "signature": s.signature,
                            "docstring": s.docstring,
                            "route": s.symbol_type == "route",
                            "mcp": s.symbol_type == "mcp_tool",
                            "cli": s.symbol_type == "cli",
                        },
                    )
                )
                existing_node_ids.add(s.node_id)

        # Update metadata on code nodes
        for node in graph_delta.nodes:
            if node.file_type == "code":
                docs = doc_by_sym.get(node.id, [])
                infs = inf_by_sym.get(node.id, [])
                tests = test_by_sym.get(node.id, [])
                drifts = drift_by_sym.get(node.id, [])
                mems = [chunk_memory_map[cid] for cid in docs if cid in chunk_memory_map]

                cov = "documented" if docs else ("inferred" if infs else "undocumented")

                node.metadata.update({
                    "documented_by": docs,
                    "inferred_by": infs,
                    "memory_chunk_ids": mems,
                    "verified_by_tests": tests,
                    "doc_coverage": cov,
                    "drift_alerts": drifts,
                })

        # Add DocChunks as document nodes into graph_delta (preserving layout metadata)
        for chunk in all_chunks:
            linked_syms = [
                e.target_id
                for e in cross_edges
                if e.source_id == chunk.chunk_id and e.relation == "documents_symbol"
            ]
            doc_node_meta: Dict[str, Any] = {
                "chunk_id": chunk.chunk_id,
                "heading_breadcrumb": chunk.heading_breadcrumb,
                "memory_id": chunk_memory_map.get(chunk.chunk_id),
                "documents_symbols": linked_syms,
                "start_line": chunk.start_line,
                "end_line": chunk.end_line,
                "sha256": chunk.sha256,
                "tokens": chunk.tokens,
                "snippet": chunk.content[:300],
                "content": chunk.content,
            }
            for k in ("doc_group", "custom_label", "kb_layer", "folder_path", "rel_path", "entry_path"):
                if k in chunk.metadata:
                    doc_node_meta[k] = chunk.metadata[k]
            doc_node = GraphNode(
                id=chunk.chunk_id,
                project_id=project_id,
                label=chunk.heading_breadcrumb,
                file_type="document",
                source_file=chunk.doc_path,
                source_location=f"L{chunk.start_line}-L{chunk.end_line}",
                metadata=doc_node_meta,
            )
            graph_delta.nodes.append(doc_node)

        # Add cross-domain edges into graph_delta
        for edge in all_link_edges:
            graph_delta.edges.append(
                GraphEdge(
                    project_id=project_id,
                    source=edge.source_id,
                    target=edge.target_id,
                    relation=edge.relation,
                    confidence=edge.confidence,
                    confidence_score=edge.confidence_score,
                    source_file=edge.metadata.get("doc_path") or edge.metadata.get("test_file"),
                    weight=edge.confidence_score,
                )
            )

        # Persist into GraphStore
        _check_cancelled(cancel_event, "syncing")
        await asyncio.to_thread(
            self.store.sync_branch_delta,
            project_id=project_id,
            branch_name=branch,
            delta=graph_delta,
            partial=False,
        )

        # 9. Compute repository coverage report & write manifest
        _check_cancelled(cancel_event, "syncing")
        coverage_report = await asyncio.to_thread(
            self.get_kb_coverage_report,
            project_id=project_id,
            branch=branch,
        )
        coverage_report.drift_items = list(drift_items)
        coverage_report.orphan_docs = list(set([d.symbol_id for d in drift_items if d.drift_type == "removed_symbol_in_doc"]))

        # Export full traceability matrix workbook with populated real coverage stats
        if generate_office_exports and ("xlsx" in exporters_by_fmt or synthesizer is not None):
            def _export_final_matrix() -> None:
                matrix_path = exports_dir / "ProjectBrain_Traceability_Matrix.xlsx"
                final_linker_index = {
                    "links": [e.model_dump() for e in all_link_edges],
                    "chunks": [c.model_dump() for c in all_chunks],
                    "coverage": coverage_report.model_dump(),
                }
                if "xlsx" in exporters_by_fmt:
                    exporters_by_fmt["xlsx"].export(
                        graph_delta,
                        str(matrix_path),
                        linker_index=final_linker_index,
                        context=export_ctx,
                    )
                elif synthesizer is not None:
                    synthesizer.export_xlsx_traceability_matrix(
                        graph_data=graph_delta,
                        output_path=matrix_path,
                        linker_index=final_linker_index,
                    )
            try:
                await asyncio.to_thread(_export_final_matrix)
            except Exception as e:
                logger.warning("Traceability matrix export warning: %s", e)

        # Invoke any additional custom doc_exporter plugins beyond the standard 4 formats
        for fmt, exp_plugin in exporters_by_fmt.items():
            if fmt in ("wiki", "docx", "pptx", "xlsx"):
                continue
            try:
                custom_out = exports_dir / f"ProjectBrain_Export.{fmt}"
                await asyncio.to_thread(
                    exp_plugin.export,
                    graph_delta,
                    str(custom_out),
                    linker_index={
                        "links": [e.model_dump() for e in all_link_edges],
                        "chunks": [c.model_dump() for c in all_chunks],
                        "coverage": coverage_report.model_dump(),
                    },
                    context=export_ctx,
                )
            except Exception as e:
                logger.warning("Custom DocExporterPlugin (%s) warning: %s", fmt, e)

        _check_cancelled(cancel_event, "finalizing")
        manifest_path = base_out_dir / "kb_manifest.json"
        manifest_data = {
            "project_id": project_id,
            "branch": branch,
            "build_timestamp": int(time.time()),
            "stats": coverage_report.model_dump(),
            "drift_count": len(drift_items),
            "scan_stats": {
                "source_files_scanned": source_scan_stats.get("scanned", 0),
                "doc_files_scanned": doc_scan_stats.get("scanned", 0),
                "source_cap_hit": bool(source_scan_stats.get("cap_hit", False)),
                "doc_cap_hit": bool(doc_scan_stats.get("cap_hit", False)),
                "skipped_large_files": skipped_large_files,
                "skipped_timeout_files": skipped_timeout_files,
                "ocr_skipped_files": ocr_skipped_files,
            },
            "artifacts": {
                "wiki_dir": str(wiki_dir),
                "exports_dir": str(exports_dir),
                "manifest_path": str(manifest_path),
            },
        }

        def _write_manifest() -> None:
            base_out_dir.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(json.dumps(manifest_data, indent=2), encoding="utf-8")

        await asyncio.to_thread(_write_manifest)
        _emit_progress(progress_callback, 100, "completed", "Unified KB build complete")

        return {
            "status": "success",
            "project_id": project_id,
            "branch": branch,
            "total_chunks": len(all_chunks),
            "total_cross_edges": len(all_link_edges),
            "drift_count": len(drift_items),
            "cross_source_edges": coverage_report.cross_source_edges,
            "cross_source_drifted_count": coverage_report.cross_source_drifted_count,
            "coverage": coverage_report.model_dump(),
            "manifest_path": str(manifest_path),
            "source_files_scanned": source_scan_stats.get("scanned", 0),
            "doc_files_scanned": doc_scan_stats.get("scanned", 0),
            "source_cap_hit": bool(source_scan_stats.get("cap_hit", False)),
            "doc_cap_hit": bool(doc_scan_stats.get("cap_hit", False)),
            "skipped_large_files": skipped_large_files,
            "skipped_timeout_files": skipped_timeout_files,
            "ocr_skipped_files": ocr_skipped_files,
            "cancelled": False,
        }

    def _resolve_default_store(self) -> GraphStore:
        """Lazily initialize and cache the default GraphStore when none was injected."""
        if self.store is None:
            db_path = (
                os.getenv("OM_DB_PATH")
                or os.getenv("PB_DB_PATH")
                or (
                    str(self.workspace_path / ".projectbrain" / "kb" / "projectbrain_kb.db")
                    if (self.workspace_path / ".projectbrain" / "kb" / "projectbrain_kb.db").exists()
                    else None
                )
            )
            self.store = get_graph_store(db_path=db_path)
        return self.store

    @staticmethod
    def _normalize_graph_items(items: List[Any]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for item in items:
            if isinstance(item, dict):
                out.append(item)
            elif hasattr(item, "model_dump"):
                out.append(item.model_dump())
            elif hasattr(item, "dict"):
                out.append(item.dict())
        return out

    @staticmethod
    def _supports_source_id_kwarg(fn: Any) -> bool:
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return False
        if "source_id" in sig.parameters:
            return True
        return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())

    def trace_code_and_docs(
        self,
        project_id: str,
        target: str,
        branch: str = "main",
        source_id: Optional[str] = None,
        store: Optional[GraphStore] = None,
        graph_data: Optional[Dict[str, Any]] = None,
    ) -> KBTraceResult:
        """
        Given ANY symbol, file path, route, or doc heading, returns unified code+doc+test view.
        """
        eff_source_id = source_id.strip() if isinstance(source_id, str) and source_id.strip() else None
        store_scoped_by_source = False

        if graph_data is not None:
            subgraph = graph_data
        else:
            active_store = store if store is not None else self._resolve_default_store()
            if eff_source_id is not None and self._supports_source_id_kwarg(active_store.get_resolved_subgraph):
                subgraph = active_store.get_resolved_subgraph(
                    project_id,
                    branch,
                    limit=100000,
                    source_id=eff_source_id,
                )
                store_scoped_by_source = True
            else:
                subgraph = active_store.get_resolved_subgraph(project_id, branch, limit=100000)

        nodes = self._normalize_graph_items(subgraph.get("nodes", []))
        edges = self._normalize_graph_items(subgraph.get("edges", []))

        if eff_source_id is not None:
            filtered_nodes: List[Dict[str, Any]] = []
            for n in nodes:
                meta = n.get("metadata") or {}
                raw_node_src = n.get("source_id") if n.get("source_id") is not None else meta.get("source_id")
                node_src = str(raw_node_src).strip() if raw_node_src is not None else ""
                if store_scoped_by_source:
                    if not node_src or node_src == eff_source_id:
                        filtered_nodes.append(n)
                else:
                    if eff_source_id == "__default__":
                        if not node_src or node_src == "__default__":
                            filtered_nodes.append(n)
                    elif node_src == eff_source_id:
                        filtered_nodes.append(n)
            nodes = filtered_nodes

        scoped_node_ids = {n.get("id") for n in nodes}

        target_clean = target.strip()
        target_lower = target_clean.lower()

        # Identify target node(s)
        matched_code_nodes: List[Dict[str, Any]] = []
        matched_doc_nodes: List[Dict[str, Any]] = []
        matched_test_nodes: List[Dict[str, Any]] = []

        for n in nodes:
            nid = n.get("id") or ""
            lbl = n.get("label") or ""
            src = n.get("source_file") or ""
            ftype = n.get("file_type") or "code"
            meta = n.get("metadata") or {}

            # Direct match criteria
            is_match = (
                nid == target_clean
                or lbl == target_clean
                or lbl.lower() == target_lower
                or src == target_clean
                or src.endswith(target_clean)
                or target_clean in lbl
                or (ftype == "document" and (
                    target_clean in meta.get("heading_breadcrumb", "")
                    or target_clean in meta.get("content", "")
                    or target_clean in meta.get("snippet", "")
                ))
            )

            if is_match:
                if ftype == "document":
                    matched_doc_nodes.append(n)
                elif src.startswith("tests/") or lbl.startswith("test_"):
                    matched_test_nodes.append(n)
                else:
                    matched_code_nodes.append(n)

        # Collect linked nodes across edges
        matched_code_ids = {n["id"] for n in matched_code_nodes}
        matched_doc_ids = {n["id"] for n in matched_doc_nodes}

        callers: List[str] = []
        callees: List[str] = []

        for e in edges:
            src = e.get("source")
            tgt = e.get("target")
            rel = e.get("relation")
            if eff_source_id is not None and (src not in scoped_node_ids or tgt not in scoped_node_ids):
                continue

            # Document links
            if src in matched_code_ids and rel in ("documented_in", "specified_by"):
                for n in nodes:
                    if n.get("id") == tgt and n not in matched_doc_nodes:
                        matched_doc_nodes.append(n)
            elif tgt in matched_code_ids and rel in ("documents_symbol", "conceptually_related_to", "specifies_endpoint"):
                for n in nodes:
                    if n.get("id") == src and n not in matched_doc_nodes:
                        matched_doc_nodes.append(n)

            # Test links
            if tgt in matched_code_ids and rel == "verifies_symbol":
                for n in nodes:
                    if n.get("id") == src and n not in matched_test_nodes:
                        matched_test_nodes.append(n)
            elif tgt in matched_doc_ids and rel == "verifies_requirement":
                for n in nodes:
                    if n.get("id") == src and n not in matched_test_nodes:
                        matched_test_nodes.append(n)

            # Call graph links
            if tgt in matched_code_ids and rel in ("calls", "imports"):
                callers.append(src)
            elif src in matched_code_ids and rel in ("calls", "imports"):
                callees.append(tgt)

        # Determine coverage status
        coverage_status = "undocumented"
        for n in matched_code_nodes:
            cov = (n.get("metadata") or {}).get("doc_coverage")
            if cov == "documented":
                coverage_status = "documented"
                break
            elif cov == "inferred" and coverage_status != "documented":
                coverage_status = "inferred"

        # Check drift
        drift_list: List[CodeDocDrift] = []
        for n in matched_code_nodes:
            meta = n.get("metadata") or {}
            for d_str in meta.get("drift_alerts", []):
                drift_list.append(
                    CodeDocDrift(
                        symbol_id=n.get("id", ""),
                        doc_chunk_id="",
                        drift_type="signature_mismatch",
                        severity="high",
                        detail=d_str,
                        source_file=n.get("source_file", ""),
                        doc_path="",
                    )
                )

        # Also pull from self.last_drift_items if matching
        for d in self.last_drift_items:
            matches_matched = d.symbol_id in matched_code_ids or d.doc_chunk_id in matched_doc_ids
            matches_unscoped = eff_source_id is None and target_clean in d.symbol_id
            if matches_matched or matches_unscoped:
                if d not in drift_list:
                    drift_list.append(d)

        # Format doc chunks nicely
        formatted_doc_chunks = []
        for d in matched_doc_nodes:
            meta = d.get("metadata") or {}
            formatted_doc_chunks.append({
                "chunk_id": d.get("id", ""),
                "heading_breadcrumb": meta.get("heading_breadcrumb", d.get("label", "")),
                "doc_path": d.get("source_file", ""),
                "start_line": meta.get("start_line", 0),
                "end_line": meta.get("end_line", 0),
                "memory_id": meta.get("memory_id", ""),
                "snippet": meta.get("snippet", ""),
                "content": meta.get("content", ""),
            })

        return KBTraceResult(
            query=target,
            code_nodes=matched_code_nodes,
            doc_chunks=formatted_doc_chunks,
            tests=matched_test_nodes,
            callers=list(set(callers)),
            callees=list(set(callees)),
            coverage_status=coverage_status,
            drift=drift_list,
        )

    def get_kb_coverage_report(
        self,
        project_id: str,
        branch: str = "main",
    ) -> KBCoverageReport:
        """
        Compute repository-wide documentation, test linkage, and drift analytics.
        """
        active_store = self._resolve_default_store()

        subgraph = active_store.get_resolved_subgraph(project_id, branch, limit=100000)
        nodes = subgraph.get("nodes", [])
        edges = subgraph.get("edges", [])

        code_nodes = [
            n for n in nodes
            if n.get("file_type") == "code"
            and not (n.get("source_file") or "").startswith("tests/")
            and not (n.get("label") or "").startswith("test_")
            and not (n.get("label") or "").endswith((".py", ".ts", ".tsx", ".js", ".jsx", ".cs", ".go", ".java", ".rb"))
            and (n.get("metadata") or {}).get("kind") not in ("module", "file", "rationale")
            and not (n.get("id") or "").startswith(("import_", "rationale_"))
            and "_rationale_" not in (n.get("id") or "")
        ]

        doc_nodes = [n for n in nodes if n.get("file_type") == "document"]

        total_symbols = len(code_nodes)
        documented_count = 0
        inferred_count = 0
        test_linked_count = 0

        total_routes = 0
        doc_routes = 0
        total_mcps = 0
        doc_mcps = 0

        undocumented_key_symbols: List[Dict[str, Any]] = []

        for n in code_nodes:
            meta = n.get("metadata") or {}
            cov = meta.get("doc_coverage") or "undocumented"
            tests = meta.get("verified_by_tests") or []

            is_route = (meta.get("kind") == "route") or (meta.get("symbol_type") == "route") or bool(meta.get("route")) or (n.get("id") or "").startswith("route_")
            is_mcp = (meta.get("kind") == "mcp_tool") or (meta.get("symbol_type") == "mcp_tool") or bool(meta.get("mcp"))

            if is_route:
                total_routes += 1
            if is_mcp:
                total_mcps += 1

            if cov == "documented":
                documented_count += 1
                if is_route:
                    doc_routes += 1
                if is_mcp:
                    doc_mcps += 1
            elif cov == "inferred":
                inferred_count += 1
            else:
                undocumented_key_symbols.append({
                    "id": n.get("id"),
                    "label": n.get("label"),
                    "source_file": n.get("source_file"),
                })

            if tests:
                test_linked_count += 1

        undocumented_count = max(0, total_symbols - documented_count - inferred_count)

        doc_pct = round((documented_count / total_symbols * 100), 2) if total_symbols > 0 else 0.0
        inf_pct = round((inferred_count / total_symbols * 100), 2) if total_symbols > 0 else 0.0
        undoc_pct = round((undocumented_count / total_symbols * 100), 2) if total_symbols > 0 else 0.0
        api_pct = round((doc_routes / total_routes * 100), 2) if total_routes > 0 else 0.0
        mcp_pct = round((doc_mcps / total_mcps * 100), 2) if total_mcps > 0 else 0.0
        test_pct = round((test_linked_count / total_symbols * 100), 2) if total_symbols > 0 else 0.0

        cross_domain_edges = sum(
            1 for e in edges
            if e.get("relation") in ("documents_symbol", "documented_in", "specifies_endpoint", "verifies_symbol", "verifies_requirement", "conceptually_related_to")
        )

        orphan_docs = list(set([d.symbol_id for d in self.last_drift_items if d.drift_type == "removed_symbol_in_doc"]))

        cross_source_edges = 0
        cross_source_drifted_count = 0
        cross_source_drift_items: List[Dict[str, Any]] = []
        try:
            from projectbrain.core.tenant_manager import tenant_manager

            cs_rels = tenant_manager.list_cross_source_relations(project_id)
            non_rejected = [r for r in cs_rels if r.get("status") != "rejected"]
            cross_source_edges = len(non_rejected)
            for r in non_rejected:
                if r.get("status") == "drifted":
                    c_meta = r.get("contract_metadata") or {}
                    cross_source_drift_items.append(
                        {
                            "id": r.get("id"),
                            "project_id": r.get("project_id"),
                            "src_source_id": r.get("src_source_id"),
                            "src_branch": r.get("src_branch"),
                            "dst_source_id": r.get("dst_source_id"),
                            "dst_branch": r.get("dst_branch"),
                            "relation_type": r.get("relation_type"),
                            "contract_key": r.get("contract_key"),
                            "status": r.get("status"),
                            "drift_reason": c_meta.get("drift_reason") or "Provider contract drifted",
                            "src_file_path": r.get("src_file_path"),
                            "dst_doc_key": r.get("dst_doc_key"),
                            "updated_at": r.get("updated_at"),
                        }
                    )
            cross_source_drifted_count = len(cross_source_drift_items)
        except Exception as exc:
            logger.debug("Cross-source coverage lookup skipped for %s: %s", project_id, exc)

        return KBCoverageReport(
            project_id=project_id,
            branch=branch,
            total_symbols=total_symbols,
            documented_symbols=documented_count,
            documented_pct=doc_pct,
            inferred_symbols=inferred_count,
            inferred_pct=inf_pct,
            undocumented_symbols=undocumented_count,
            undocumented_pct=undoc_pct,
            api_coverage_pct=api_pct,
            mcp_coverage_pct=mcp_pct,
            test_linked_symbols=test_linked_count,
            test_linked_pct=test_pct,
            total_doc_chunks=len(doc_nodes),
            cross_domain_edges=cross_domain_edges,
            cross_source_edges=cross_source_edges,
            cross_source_drifted_count=cross_source_drifted_count,
            cross_source_drift_items=cross_source_drift_items,
            orphan_docs=orphan_docs,
            undocumented_key_symbols=undocumented_key_symbols[:20],
            drift_items=list(self.last_drift_items),
        )
