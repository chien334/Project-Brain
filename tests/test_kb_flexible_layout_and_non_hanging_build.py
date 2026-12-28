"""Comprehensive Test Suite for Flexible KB Layout & Non-Hanging Build.

Covers:
1. Flexible KB Layout Taxonomy (`doc_taxonomy.py`):
   - `auto_discover_kb_layout` multi-repo pruning (`worktrees/`, `node_modules/`),
     root docs (`"."`), nested `*/docs`, symlinks, and schema validity.
   - `normalize_kb_layout_config` custom `doc_group` slugs + adversarial rejections
     (`..`, `/etc/passwd`, `C:\\Windows`, NUL/BiDi chars, invalid layers, >100 entries).
   - `classify_kb_rel_path` `ignore` precedence and longest-prefix boundary safety
     (`doc` vs `docker`, root `"."` isolation).
2. Non-Hanging `UnifiedKBBuilder` (`kb_linker.py`):
   - Multi-repo build with `worktrees/`, `node_modules/`, symlink loop, oversized file,
     `.cs` + `.ts` + `.md`/`.txt`/`.rst` files -> fast finish, pruned dirs skipped,
     `.cs`/`.ts` symbols & routes indexed, symlinks & oversized files skipped,
     and global `db.conn` / `env.database_url` untouched.
   - Cooperative cancellation (`cancel_event.set()`) raises `KBBuildCancelledError`.
   - Per-file extraction timeout skips stalled doc (`skipped_timeout_files`) and completes.
3. KB Routes Security, Path Jail, Layout API & Background Job (`routes/kb.py`):
   - RBAC: `POST /kb/build`, `PUT /kb/layout`, `POST /kb/layout/auto-discover` block
     `client`/`trainee`/`auditor`/`reader` with 403; `PB_READ_ONLY=true` blocks mutations (403).
   - Path jail: allows project bound under `PB_PROJECT_WORKSPACE_ROOT` (outside `Path.cwd()`),
     blocks `..`, `.env`, symlinks outside root, and cross-project escape (400/403).
   - `GET /kb/layout`, `POST /kb/layout/auto-discover`, `PUT /kb/layout` round-trip
     persistence + `folder_mapping_json` sync.
   - `POST /kb/build` with `background=True` -> 202 `kbbj_*` -> completes ->
     `GET /kb/build/jobs/{id}` returns stats; foreign `project_id` returns 404;
     `POST /kb/build/jobs/{id}/cancel` cancels cleanly; watchdog timeout
     (`PB_KB_BUILD_TIMEOUT_SECONDS`) terminates in `"failed"` (never stuck `"running"`).
4. Consistent `folder_mapping` & Doc Build Per-File Timeout
   (`sources.py`, `doc_versioning.py`, `doc_build_runner.py`):
   - Saved `folder_mapping` applies consistently in `upload_batch_documents` and
     `_scan_existing_folder`, AND `doc_build_runner` flexible `preserve` mode preserves
     custom folders when `strict_fixed_doc_folders=0`.
   - Per-file timeout (`PB_DOC_BUILD_FILE_TIMEOUT_SECONDS`) skips stalled files cleanly
     in `DocBuildRunner` without hanging the build.
5. UI Presence & Hygiene Check (`index.html`):
   - Verifies `#kbLayoutPanel`, `#btnKbAutoDiscover`, `#btnKbSaveLayout`,
     `#kbPreserveDocFolders`, `#kbSkipHeavyOcr`, `#kbBuildJobsBar`, and zero inline `on*=`.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.graphify_engine import doc_build_runner, doc_taxonomy
from projectbrain.graphify_engine.doc_pipeline import DocumentPipeline
from projectbrain.graphify_engine.doc_taxonomy import (
    auto_discover_kb_layout,
    classify_kb_rel_path,
    normalize_kb_layout_config,
)
from projectbrain.graphify_engine.doc_versioning import upload_batch_documents
from projectbrain.graphify_engine.kb_linker import (
    KBBuildCancelledError,
    UnifiedKBBuilder,
)
from projectbrain.graphify_engine.store import SqliteOverlayGraphStore
from projectbrain.server.routes import auth as auth_routes
from projectbrain.server.routes import kb as kb_routes
from projectbrain.server.routes.sources import _scan_existing_folder

from tests.ges_helpers import (
    login_session,
    make_ges_client,
    rotate_admin_token,
    seed_account,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_ROOT = REPO_ROOT / "src" / "projectbrain" / "server" / "static"


# ---------------------------------------------------------------------------
# Shared Helpers & Fixtures
# ---------------------------------------------------------------------------


def _hdr(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _extra_ws_env(
    tmp_path: Path,
    ws_root: Path,
    **overrides: str,
) -> Dict[str, str]:
    ws_root.mkdir(parents=True, exist_ok=True)
    graph_db = tmp_path / "kb_graph_test.db"
    env_map: Dict[str, str] = {
        "PB_GRAPH_DB_PATH": str(graph_db),
        "OM_GRAPH_DB_PATH": str(graph_db),
        "PB_PROJECT_WORKSPACE_ROOT": str(ws_root),
        "PB_EXTRA_WORKSPACE_ROOTS": "",
        "PB_READ_ONLY": "false",
        "OM_READ_ONLY": "false",
    }
    env_map.update(overrides)
    return env_map


def _bind_project(
    project_id: str,
    ws_root: Path,
    *,
    rel_name: Optional[str] = None,
    strict_fixed: bool = True,
    folder_mapping: Optional[Dict[str, str]] = None,
    docs_subpath: Optional[str] = None,
) -> Path:
    tenant_manager.ensure_project_database(project_id, name=f"Project {project_id}")
    tenant_manager.ensure_branch_schema(
        project_id,
        "main",
        base_branch="main",
        has_graph=True,
        has_doc=True,
        record_lineage=False,
    )
    slug = rel_name or project_id
    proj_dir = ws_root / slug
    proj_dir.mkdir(parents=True, exist_ok=True)
    docs_rel = f"{slug}/{docs_subpath}" if docs_subpath else slug
    fields: Dict[str, Any] = {
        "workspace_root_id": "primary",
        "workspace_rel_path": slug,
        "source_rel_path": slug,
        "docs_rel_path": docs_rel,
        "strict_fixed_doc_folders": 1 if strict_fixed else 0,
    }
    if folder_mapping is not None:
        fields["folder_mapping_json"] = json.dumps(folder_mapping, ensure_ascii=False)
    tenant_manager.update_project_workspace_binding(project_id, **fields)
    return proj_dir


def _seed_reader_account(username: str, allowed_projects: str = "*") -> Dict[str, Any]:
    """Create a plain base-role `reader` account (distinct from trainee/auditor/client)."""
    acc = seed_account(username, role_preset="trainee", allowed_projects=allowed_projects)
    db.execute(
        "UPDATE mcp_accounts SET role = ?, role_preset = NULL WHERE username = ?",
        ("reader", username),
    )
    db.execute(
        "UPDATE account_persona_profiles SET primary_persona = ?, capabilities_json = ? WHERE username = ?",
        ("developer", json.dumps(["copilot:ask"]), username),
    )
    return acc


def _poll_kb_job(
    client: TestClient,
    job_id: str,
    project_id: str,
    headers: Dict[str, str],
    *,
    timeout: float = 20.0,
) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: Dict[str, Any] = {}
    while time.monotonic() < deadline:
        res = client.get(
            f"/kb/build/jobs/{job_id}",
            params={"project_id": project_id},
            headers=headers,
        )
        assert res.status_code == 200, f"GET job failed: {res.status_code} {res.text}"
        last = res.json()
        if last.get("status") in ("completed", "failed", "cancelled"):
            return last
        time.sleep(0.05)
    raise AssertionError(f"KB build job {job_id} did not reach terminal state: {last!r}")


def _poll_doc_build_job_http(
    client: TestClient,
    job_id: str,
    headers: Dict[str, str],
    *,
    timeout: float = 20.0,
) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: Dict[str, Any] = {}
    while time.monotonic() < deadline:
        res = client.get(f"/sources/doc-build/jobs/{job_id}", headers=headers)
        assert res.status_code == 200, f"GET doc-build job failed: {res.status_code} {res.text}"
        last = res.json()
        if last.get("status") in ("done", "failed", "cancelled"):
            return last
        time.sleep(0.05)
    raise AssertionError(f"Doc build job {job_id} did not finish: {last!r}")


def _parse_sse_frames(raw_text: str) -> List[Dict[str, Any]]:
    frames: List[Dict[str, Any]] = []
    for block in raw_text.replace("\r\n", "\n").split("\n\n"):
        lines = [ln for ln in block.split("\n") if ln.strip()]
        if not lines or all(ln.startswith(":") for ln in lines):
            continue
        evt_name = "message"
        data_lines: List[str] = []
        for ln in lines:
            if ln.startswith(":"):
                continue
            if ln.startswith("event:"):
                evt_name = ln[6:].strip()
            elif ln.startswith("data:"):
                data_lines.append(ln[5:].lstrip())
        raw_data = "\n".join(data_lines)
        frames.append({"event": evt_name, "data": json.loads(raw_data) if raw_data else {}})
    return frames


@pytest.fixture(autouse=True)
def _clean_kb_build_registry():
    with kb_routes._KB_BUILD_JOBS_LOCK:
        kb_routes._KB_BUILD_JOBS.clear()
    yield
    with kb_routes._KB_BUILD_JOBS_LOCK:
        for job in kb_routes._KB_BUILD_JOBS.values():
            ev = job.get("cancel_event")
            if isinstance(ev, threading.Event):
                ev.set()
        kb_routes._KB_BUILD_JOBS.clear()


# ===========================================================================
# 1. Flexible KB Layout Taxonomy (`doc_taxonomy.py`)
# ===========================================================================


def test_auto_discover_kb_layout_multi_repo_pruning_and_nested_docs(tmp_path: Path) -> None:
    """Verify multi-repo discovery prunes worktrees/node_modules, detects root & nested docs."""
    repo = tmp_path / "multi_repo"
    repo.mkdir()

    # Heavy ignored directories that MUST be auto-tagged "ignore" and never descended into
    _write_text(repo / "worktrees" / "wt-01" / "src" / "hidden.py", "def should_skip():\n    pass\n")
    _write_text(repo / "worktrees" / "wt-01" / "docs" / "ignored.md", "# Ignored worktree doc\n")
    _write_text(repo / "node_modules" / "leftpad" / "index.js", "module.exports = () => {};\n")
    _write_text(repo / "node_modules" / "leftpad" / "README.md", "# Ignored package readme\n")

    # Root-level docs
    _write_text(repo / "README.md", "# Multi-Repo Root\n")
    (repo / "roadmap.xlsx").write_bytes(b"PK\x03\x04fake-xlsx-placeholder")

    # Top-level doc folders
    _write_text(repo / "docs" / "overview.md", "# Overview\n")
    _write_text(repo / "specs" / "orders_api.md", "# Orders API Spec\n")
    _write_text(repo / "design-system" / "tokens.md", "# Design Tokens\n")

    # Multi-repo source stacks with nested */docs
    _write_text(
        repo / "backend-cs" / "OrdersController.cs",
        "public class OrdersController { public int Count() => 1; }\n",
    )
    _write_text(repo / "backend-cs" / "docs" / "backend_guide.md", "# Backend C# Guide\n")
    _write_text(
        repo / "frontend-ts" / "App.tsx",
        "export function App() { return null; }\n",
    )
    _write_text(repo / "tests" / "test_orders.py", "def test_ok():\n    assert True\n")

    # Symlinked directory pointing outside repo MUST be ignored safely
    outside = tmp_path / "outside_dir"
    _write_text(outside / "leak.md", "# Outside\n")
    (repo / "symlinked_docs").symlink_to(outside, target_is_directory=True)

    discovered = auto_discover_kb_layout(repo, max_depth=2)
    entries_by_path = {e["path"]: e for e in discovered["entries"]}

    # worktrees & node_modules auto-tagged "ignore" and pruned without descending
    assert "worktrees" in discovered["pruned_dirs"]
    assert "node_modules" in discovered["pruned_dirs"]
    assert "worktrees" in discovered["excluded_dirs"]
    assert "node_modules" in discovered["excluded_dirs"]
    assert entries_by_path["worktrees"]["layer"] == "ignore"
    assert entries_by_path["worktrees"]["file_count"] == 0
    assert entries_by_path["node_modules"]["layer"] == "ignore"
    assert entries_by_path["node_modules"]["file_count"] == 0
    assert not any(
        p.startswith("worktrees/") or p.startswith("node_modules/")
        for p in entries_by_path
    )
    assert "symlinked_docs" not in entries_by_path

    # Root docs "."
    assert "." in entries_by_path
    assert entries_by_path["."]["layer"] == "docs"
    assert entries_by_path["."]["doc_count"] >= 2

    # Top-level docs, nested */docs, source, and tests
    assert entries_by_path["docs"]["layer"] == "docs"
    assert entries_by_path["specs"]["layer"] == "docs"
    assert entries_by_path["design-system"]["layer"] == "docs"
    assert entries_by_path["backend-cs"]["layer"] == "source"
    assert entries_by_path["backend-cs/docs"]["layer"] == "docs"
    assert entries_by_path["frontend-ts"]["layer"] == "source"
    assert entries_by_path["tests"]["layer"] == "tests"

    # Discovered layout must normalize cleanly without raising
    normalized = normalize_kb_layout_config(discovered)
    assert len(normalized["entries"]) == len(discovered["entries"])
    assert discovered["discovery_ms"] >= 0.0


def test_normalize_kb_layout_config_custom_slugs_and_rejections() -> None:
    """Verify custom doc_group slugs succeed while traversal/abs/NUL/invalid/overflow fail."""
    valid_cfg = normalize_kb_layout_config(
        {
            "entries": [
                {
                    "path": ".",
                    "layer": "docs",
                    "doc_group": "auto",
                    "custom_label": "Root Docs",
                },
                {
                    "path": "design-system",
                    "layer": "docs",
                    "doc_group": "design-system",
                    "custom_label": "Design System",
                    "preserve_folder": True,
                },
                {
                    "path": "arch/notes",
                    "layer": "docs",
                    "doc_group": "architecture",
                },
                {
                    "path": "specs",
                    "layer": "docs",
                    "doc_group": "03-architecture",
                },
                {
                    "path": "worktrees",
                    "layer": "ignore",
                },
            ],
            "preserve_doc_folders": True,
            "skip_heavy_ocr": True,
            "excluded_dirs": ["worktrees", "node_modules"],
        }
    )
    by_path = {e["path"]: e for e in valid_cfg["entries"]}
    assert by_path["design-system"]["doc_group"] == "design-system"
    assert by_path["arch/notes"]["doc_group"] == "architecture"
    assert by_path["specs"]["doc_group"] == "03-architecture"
    assert by_path["."]["path"] == "."

    # Exactly 100 entries is allowed
    max_ok = normalize_kb_layout_config(
        {"entries": [{"path": f"dir_{i}", "layer": "docs"} for i in range(100)]}
    )
    assert len(max_ok["entries"]) == 100

    # Adversarial & boundary rejections
    bad_paths = [
        "../secret",
        "docs/../../etc",
        "\uff0e\uff0e/secret",
        "/etc/passwd",
        "C:\\Windows",
        "C:/Windows/System32",
        "docs/\x00evil",
        "docs/\u202eevil",
    ]
    for bad_path in bad_paths:
        with pytest.raises(ValueError, match=r"(?i)invalid|absolute|traversal|control"):
            normalize_kb_layout_config(
                {"entries": [{"path": bad_path, "layer": "docs"}]}
            )

    # Invalid layers
    for bad_layer in ("executable", "admin", "", "docs\x00"):
        with pytest.raises(ValueError, match=r"(?i)layer"):
            normalize_kb_layout_config(
                {"entries": [{"path": "docs", "layer": bad_layer}]}
            )

    # Invalid doc_group slugs
    for bad_group in ("../escape", "UPPER SPACE!", "-bad-leading"):
        with pytest.raises(ValueError, match=r"(?i)doc_group"):
            normalize_kb_layout_config(
                {"entries": [{"path": "docs", "layer": "docs", "doc_group": bad_group}]}
            )

    # > 100 entries rejected
    with pytest.raises(ValueError, match=r"100"):
        normalize_kb_layout_config(
            {"entries": [{"path": f"dir_{i}", "layer": "docs"} for i in range(101)]}
        )


def test_classify_kb_rel_path_ignore_precedence_and_prefix_boundary() -> None:
    """Verify ignore precedence, longest-prefix matching, and segment boundary safety."""
    layout = normalize_kb_layout_config(
        {
            "entries": [
                {"path": ".", "layer": "docs", "doc_group": "auto", "custom_label": "Root"},
                {"path": "doc", "layer": "docs", "doc_group": "design-system", "custom_label": "Doc"},
                {"path": "docker", "layer": "source", "doc_group": "auto", "custom_label": "Docker"},
                {"path": "backend-cs", "layer": "source", "doc_group": "auto"},
                {"path": "backend-cs/docs", "layer": "docs", "doc_group": "architecture"},
                {"path": "docs", "layer": "docs", "doc_group": "01-requirements"},
                {"path": "docs/archive", "layer": "ignore", "doc_group": "auto"},
                {"path": "docs/archive/reinclude", "layer": "docs", "doc_group": "03-architecture"},
            ]
        }
    )

    # Boundary safety: "doc" MUST NOT match "docker/*"
    doc_cls = classify_kb_rel_path("doc/intro.md", layout)
    assert doc_cls["layer"] == "docs"
    assert doc_cls["doc_group"] == "design-system"
    assert doc_cls["matched_path"] == "doc"

    docker_cls = classify_kb_rel_path("docker/Dockerfile", layout)
    assert docker_cls["layer"] == "source"
    assert docker_cls["matched_path"] == "docker"

    # Also verify boundary safety when "docker" is NOT explicitly listed
    layout_doc_only = normalize_kb_layout_config(
        {"entries": [{"path": "doc", "layer": "docs", "doc_group": "design-system"}]}
    )
    docker_unlisted = classify_kb_rel_path("docker/compose.yml", layout_doc_only)
    assert docker_unlisted["matched_path"] is None
    assert docker_unlisted["layer"] == "source"

    # Longest-prefix match: backend-cs/docs beats backend-cs
    nested_doc = classify_kb_rel_path("backend-cs/docs/service.md", layout)
    assert nested_doc["layer"] == "docs"
    assert nested_doc["doc_group"] == "architecture"
    assert nested_doc["matched_path"] == "backend-cs/docs"

    nested_code = classify_kb_rel_path("backend-cs/Orders.cs", layout)
    assert nested_code["layer"] == "source"
    assert nested_code["matched_path"] == "backend-cs"

    # Ignore precedence: enabled "ignore" beats both shorter and longer non-ignore prefixes
    ignored_archive = classify_kb_rel_path("docs/archive/old.md", layout)
    assert ignored_archive["layer"] == "ignore"
    assert ignored_archive["matched_path"] == "docs/archive"

    ignored_even_nested = classify_kb_rel_path("docs/archive/reinclude/file.md", layout)
    assert ignored_even_nested["layer"] == "ignore"
    assert ignored_even_nested["matched_path"] == "docs/archive"

    # Root "." entry matches root files only, not nested paths
    root_doc = classify_kb_rel_path("README.md", layout)
    assert root_doc["layer"] == "docs"
    assert root_doc["matched_path"] == "."


# ===========================================================================
# 2. Non-Hanging `UnifiedKBBuilder` (`kb_linker.py`)
# ===========================================================================


def test_unified_kb_builder_multi_repo_pruning_multilang_and_db_isolation(tmp_path: Path) -> None:
    """Verify multi-repo build prunes heavy dirs, handles symlink loop & oversized files,
    indexes .cs/.ts symbols & routes + .md/.txt/.rst docs, and never mutates global db/env.
    """
    ws = tmp_path / "kb_multi_repo"
    ws.mkdir()

    # Ignored heavy directories
    _write_text(
        ws / "worktrees" / "wt1" / "WorktreeOnly.cs",
        "public class ShouldNeverBeIndexedFromWorktree { public void Ghost() {} }\n",
    )
    _write_text(
        ws / "node_modules" / "pkg" / "ignored.ts",
        "export class ShouldNeverBeIndexedFromNodeModules {}\n",
    )

    # C# backend with route + class + method
    _write_text(
        ws / "backend-cs" / "OrdersController.cs",
        'using Microsoft.AspNetCore.Mvc;\n'
        '[Route("api/[controller]")]\n'
        'public class OrdersController\n'
        '{\n'
        '    [HttpGet("summary")]\n'
        '    public int GetOrderSummary(int tenantId)\n'
        '    {\n'
        '        return tenantId;\n'
        '    }\n'
        '}\n',
    )

    # TypeScript frontend/BFF with controller, route, class, function
    _write_text(
        ws / "frontend-ts" / "ordersApi.ts",
        "@Controller('orders')\n"
        "export class OrdersService {\n"
        "    @Post('create')\n"
        "    createOrder(payload: string): boolean {\n"
        "        return Boolean(payload);\n"
        "    }\n"
        "}\n\n"
        "export function formatOrderTotal(amount: number): string {\n"
        "    return `$${amount}`;\n"
        "}\n",
    )

    # Multi-format text documentation (.md, .txt, .rst)
    _write_text(
        ws / "docs" / "orders_spec.md",
        "# Orders Service Specification\n\n"
        "The `OrdersController` exposes `GET /api/orders/summary` and pairs with "
        "`OrdersService` and `formatOrderTotal`.\n",
    )
    _write_text(
        ws / "docs" / "release_notes.txt",
        "# Release Notes\n\nPlain text release notes for `OrdersService`.\n",
    )
    _write_text(
        ws / "docs" / "deployment.rst",
        "# Deployment Guide\n\nRestructuredText guide referencing `OrdersController`.\n",
    )

    # Oversized document file (> max_file_bytes=4096)
    _write_text(ws / "docs" / "oversized_dump.md", "# Big\n" + ("x" * 8192))

    # Symlink loop inside workspace AND external symlink file
    (ws / "backend-cs" / "loop_to_root").symlink_to(ws, target_is_directory=True)
    outside_secret = _write_text(tmp_path / "outside_secret.md", "# Secret Outside\n")
    (ws / "docs" / "symlink_outside.md").symlink_to(outside_secret)

    # Capture global DB state BEFORE build to assert zero mutation
    orig_db_conn = db.conn
    orig_db_url = env.database_url

    store_db = tmp_path / "isolated_graph.db"
    unrelated_db_path = tmp_path / "should_not_replace_global.db"
    store = SqliteOverlayGraphStore(db_path=str(store_db))
    out_dir = ws / "docs" / "kb"

    t0 = time.monotonic()
    try:
        builder = UnifiedKBBuilder(workspace_path=ws)
        result = asyncio.run(
            builder.build_unified_kb(
                project_id="multi_repo_kb",
                branch="main",
                persist_memory=False,
                output_dir=str(out_dir),
                generate_office_exports=False,
                store=store,
                db_path=str(unrelated_db_path),
                max_file_bytes=4096,
                skip_heavy_ocr=True,
            )
        )
        elapsed = time.monotonic() - t0
        subgraph = store.get_resolved_subgraph("multi_repo_kb", "main", limit=5000)
    finally:
        store.close()

    # Fast completion (no hang on symlink loop / worktrees / node_modules)
    assert elapsed < 20.0, f"KB build took too long: {elapsed:.2f}s"
    assert result["status"] == "success"
    assert result["cancelled"] is False
    assert "docs/oversized_dump.md" in result["skipped_large_files"]

    # Global db.conn & env.database_url MUST NOT be mutated!
    assert db.conn is orig_db_conn
    assert env.database_url == orig_db_url

    nodes = subgraph.get("nodes", [])
    source_files = {str(n.get("source_file") or "") for n in nodes}
    labels = {str(n.get("label") or "") for n in nodes}

    # Pruned directories, symlink targets, and oversized file excluded
    assert not any("worktrees" in sf for sf in source_files)
    assert not any("node_modules" in sf for sf in source_files)
    assert not any("symlink_outside.md" in sf for sf in source_files)
    assert not any("oversized_dump.md" in sf for sf in source_files)
    assert "ShouldNeverBeIndexedFromWorktree" not in labels
    assert "ShouldNeverBeIndexedFromNodeModules" not in labels

    # .cs & .ts symbols and REST routes indexed
    symbol_names = {s.symbol_name for s in getattr(builder.linker, "last_symbols", [])}
    assert "OrdersController" in labels
    assert any("GetOrderSummary" in lbl for lbl in labels)
    assert "OrdersController.GetOrderSummary" in symbol_names
    assert "GET /api/orders/summary" in labels
    assert "OrdersService" in labels
    assert any("formatOrderTotal" in lbl for lbl in labels)
    assert "formatOrderTotal" in symbol_names
    assert "POST /orders/create" in labels

    # .md, .txt, and .rst documents all chunked and indexed
    doc_sources = {
        str(n.get("source_file") or "")
        for n in nodes
        if n.get("file_type") == "document"
    }
    assert "docs/orders_spec.md" in doc_sources
    assert "docs/release_notes.txt" in doc_sources
    assert "docs/deployment.rst" in doc_sources
    assert result["total_chunks"] >= 3
    assert result["total_cross_edges"] >= 1


def test_unified_kb_builder_cooperative_cancellation(tmp_path: Path) -> None:
    """Verify cancel_event.set() raises KBBuildCancelledError promptly both pre-start & mid-build."""
    ws = tmp_path / "cancel_ws"
    _write_text(ws / "src" / "app.py", "def compute(x):\n    return x + 1\n")
    _write_text(ws / "docs" / "readme.md", "# App\nDocuments `compute`.\n")

    store = SqliteOverlayGraphStore(db_path=str(tmp_path / "cancel_graph.db"))
    try:
        builder = UnifiedKBBuilder(workspace_path=ws)

        # Case 1: Cancelled before startup
        pre_cancel = threading.Event()
        pre_cancel.set()
        with pytest.raises(KBBuildCancelledError):
            asyncio.run(
                builder.build_unified_kb(
                    project_id="cancel_proj",
                    persist_memory=False,
                    output_dir=str(ws / "docs" / "kb"),
                    generate_office_exports=False,
                    store=store,
                    cancel_event=pre_cancel,
                )
            )

        # Case 2: Cancelled mid-build via progress callback
        mid_cancel = threading.Event()
        phases_seen: List[str] = []

        def _cancel_on_second_progress(pct: int, phase: str, msg: str) -> None:
            phases_seen.append(phase)
            if len(phases_seen) >= 2:
                mid_cancel.set()

        t0 = time.monotonic()
        with pytest.raises(KBBuildCancelledError):
            asyncio.run(
                builder.build_unified_kb(
                    project_id="cancel_proj",
                    persist_memory=False,
                    output_dir=str(ws / "docs" / "kb"),
                    generate_office_exports=False,
                    store=store,
                    cancel_event=mid_cancel,
                    progress_callback=_cancel_on_second_progress,
                )
            )
        assert time.monotonic() - t0 < 5.0
        assert len(phases_seen) >= 2
    finally:
        store.close()


def test_unified_kb_builder_per_file_extraction_timeout_skips_stalled_doc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify a stalled doc extractor triggers per-file timeout, records skipped_timeout_files,
    and finishes indexing the remaining documents cleanly.
    """
    ws = tmp_path / "timeout_ws"
    _write_text(ws / "src" / "service.py", "class BillingEngine:\n    pass\n")
    _write_text(ws / "docs" / "healthy.md", "# Healthy Doc\nDescribes `BillingEngine`.\n")
    # Binary doc extension (.pdf) flows through DocumentPipeline._extract_content
    stalled_pdf = ws / "docs" / "stalled_scan.pdf"
    stalled_pdf.parent.mkdir(parents=True, exist_ok=True)
    stalled_pdf.write_bytes(b"%PDF-1.4\n%stalled-test-fixture\n")

    async def _fake_extract_content(self, file_path: Path, raw_bytes: bytes, **kwargs: Any) -> str:
        if file_path.name == "stalled_scan.pdf":
            await asyncio.sleep(5.0)
            return "# Never reached"
        return "# Fast extracted content"

    monkeypatch.setattr(DocumentPipeline, "_extract_content", _fake_extract_content)

    store = SqliteOverlayGraphStore(db_path=str(tmp_path / "timeout_graph.db"))
    t0 = time.monotonic()
    try:
        builder = UnifiedKBBuilder(workspace_path=ws)
        result = asyncio.run(
            builder.build_unified_kb(
                project_id="timeout_proj",
                persist_memory=False,
                output_dir=str(ws / "docs" / "kb"),
                generate_office_exports=False,
                store=store,
                per_file_timeout_seconds=0.15,
                skip_heavy_ocr=True,
            )
        )
    finally:
        store.close()

    elapsed = time.monotonic() - t0
    assert elapsed < 4.0, f"Per-file timeout did not short-circuit stalled doc: {elapsed:.2f}s"
    assert result["status"] == "success"
    assert "docs/stalled_scan.pdf" in result["skipped_timeout_files"]
    assert result["total_chunks"] >= 1


# ===========================================================================
# 3. KB Routes Security, Path Jail, Layout API & Background Job (`routes/kb.py`)
# ===========================================================================


def test_kb_routes_rbac_and_read_only_enforcement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify RBAC blocks client/trainee/auditor/reader with 403 and PB_READ_ONLY blocks mutations."""
    ws_root = tmp_path / "ext_ws_rbac"
    unrelated_cwd = tmp_path / "unrelated_cwd"
    unrelated_cwd.mkdir()
    monkeypatch.chdir(unrelated_cwd)

    with make_ges_client(
        monkeypatch,
        tmp_path / "ges_rbac",
        extra_env=_extra_ws_env(tmp_path / "ges_rbac", ws_root),
    ) as (client, _):
        proj_dir = _bind_project("rbac_proj", ws_root)
        _write_text(proj_dir / "docs" / "spec.md", "# Spec\nHello.\n")
        _write_text(proj_dir / "src" / "main.py", "def run_job():\n    return True\n")

        seed_account("admin", role_preset="admin", allowed_projects="*")
        admin_sess = login_session(client, "admin")
        admin_tok = rotate_admin_token(client, admin_sess)

        dev_acc = seed_account("dev_u", role_preset="developer", allowed_projects="rbac_proj")
        client_acc = seed_account("client_u", role_preset="client", allowed_projects="rbac_proj")
        trainee_acc = seed_account("trainee_u", role_preset="trainee", allowed_projects="rbac_proj")
        auditor_acc = seed_account("auditor_u", role_preset="auditor", allowed_projects="rbac_proj")
        reader_acc = _seed_reader_account("reader_u", allowed_projects="rbac_proj")

        blocked_roles = [
            ("client", client_acc["token"]),
            ("trainee", trainee_acc["token"]),
            ("auditor", auditor_acc["token"]),
            ("reader", reader_acc["token"]),
        ]
        layout_payload = {
            "project_id": "rbac_proj",
            "kb_layout": {
                "entries": [{"path": "docs", "layer": "docs", "doc_group": "01-requirements"}]
            },
        }
        for role_label, tok in blocked_roles:
            r_build = client.post(
                "/kb/build",
                json={"project_id": "rbac_proj", "generate_office_exports": False},
                headers=_hdr(tok),
            )
            assert r_build.status_code == 403, f"{role_label} should get 403 on POST /kb/build, got {r_build.status_code}"

            r_put = client.put("/kb/layout", json=layout_payload, headers=_hdr(tok))
            assert r_put.status_code == 403, f"{role_label} should get 403 on PUT /kb/layout, got {r_put.status_code}"

            r_disc = client.post(
                "/kb/layout/auto-discover",
                json={"project_id": "rbac_proj"},
                headers=_hdr(tok),
            )
            assert r_disc.status_code == 403, (
                f"{role_label} should get 403 on POST /kb/layout/auto-discover, got {r_disc.status_code}"
            )

        # Authorized collaborator (developer with kb:build) succeeds on auto-discover & PUT /kb/layout
        r_dev_disc = client.post(
            "/kb/layout/auto-discover",
            json={"project_id": "rbac_proj"},
            headers=_hdr(dev_acc["token"]),
        )
        assert r_dev_disc.status_code == 200, r_dev_disc.text

        r_dev_put = client.put(
            "/kb/layout",
            json=layout_payload,
            headers=_hdr(dev_acc["token"]),
        )
        assert r_dev_put.status_code == 200, r_dev_put.text

        # PB_READ_ONLY=true blocks all mutating routes even for admin
        monkeypatch.setenv("PB_READ_ONLY", "true")
        r_ro_build = client.post(
            "/kb/build",
            json={"project_id": "rbac_proj", "generate_office_exports": False},
            headers=_hdr(admin_tok),
        )
        assert r_ro_build.status_code == 403

        r_ro_put = client.put(
            "/kb/layout",
            json=layout_payload,
            headers=_hdr(admin_tok),
        )
        assert r_ro_put.status_code == 403

        r_ro_cancel = client.post(
            "/kb/build/jobs/kbbj_nonexistent/cancel",
            params={"project_id": "rbac_proj"},
            headers=_hdr(admin_tok),
        )
        assert r_ro_cancel.status_code == 403

        # Read-only GET /kb/layout remains accessible
        r_ro_get = client.get(
            "/kb/layout",
            params={"project_id": "rbac_proj"},
            headers=_hdr(admin_tok),
        )
        assert r_ro_get.status_code == 200


def test_kb_routes_path_jail_bound_workspace_and_escape_blocking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify path jail allows bound project under PB_PROJECT_WORKSPACE_ROOT outside cwd,
    and blocks .., .env, symlinks outside root, and cross-project escape.
    """
    ws_root = tmp_path / "jailed_root"
    unrelated_cwd = tmp_path / "different_cwd"
    unrelated_cwd.mkdir()
    outside_target = tmp_path / "outside_secret_tree"
    _write_text(outside_target / "secret.md", "# Top Secret\n")

    # Change cwd far away from PB_PROJECT_WORKSPACE_ROOT
    monkeypatch.chdir(unrelated_cwd)

    with make_ges_client(
        monkeypatch,
        tmp_path / "ges_jail",
        extra_env=_extra_ws_env(tmp_path / "ges_jail", ws_root),
    ) as (client, _):
        alpha_dir = _bind_project("proj_alpha", ws_root)
        beta_dir = _bind_project("proj_beta", ws_root)

        _write_text(alpha_dir / "docs" / "guide.md", "# Alpha Guide\n")
        _write_text(alpha_dir / "src" / "alpha.py", "def alpha_fn():\n    return 1\n")
        _write_text(beta_dir / "docs" / "beta_secret.md", "# Beta Secret\n")

        # Sensitive .env directory & escaping symlink inside proj_alpha
        (alpha_dir / ".env").mkdir(exist_ok=True)
        (alpha_dir / "escape_link").symlink_to(outside_target, target_is_directory=True)

        dev_alpha = seed_account("dev_alpha", role_preset="developer", allowed_projects="proj_alpha")
        hdr = _hdr(dev_alpha["token"])

        # 1. Bound workspace outside Path.cwd() works when omitted AND when explicitly passed
        r_ok_auto = client.post(
            "/kb/layout/auto-discover",
            json={"project_id": "proj_alpha"},
            headers=hdr,
        )
        assert r_ok_auto.status_code == 200, r_ok_auto.text
        assert Path(r_ok_auto.json()["workspace_path"]).resolve() == alpha_dir.resolve()

        r_ok_explicit = client.post(
            "/kb/layout/auto-discover",
            json={"project_id": "proj_alpha", "workspace_path": str(alpha_dir)},
            headers=hdr,
        )
        assert r_ok_explicit.status_code == 200, r_ok_explicit.text

        # 2. Traversal `..` blocked (400)
        r_trav = client.post(
            "/kb/layout/auto-discover",
            json={"project_id": "proj_alpha", "workspace_path": "../proj_beta"},
            headers=hdr,
        )
        assert r_trav.status_code == 400

        # 3. Sensitive `.env` blocked (400)
        r_env = client.post(
            "/kb/layout/auto-discover",
            json={"project_id": "proj_alpha", "workspace_path": str(alpha_dir / ".env")},
            headers=hdr,
        )
        assert r_env.status_code == 400

        # 4. Symlink escaping root blocked (400/403)
        r_sym = client.post(
            "/kb/layout/auto-discover",
            json={"project_id": "proj_alpha", "workspace_path": str(alpha_dir / "escape_link")},
            headers=hdr,
        )
        assert r_sym.status_code in (400, 403), f"Expected 400/403 for symlink escape, got {r_sym.status_code}"

        # 5. Cross-project escape (proj_alpha collaborator trying to scan/build proj_beta) blocked (403)
        r_xproj_disc = client.post(
            "/kb/layout/auto-discover",
            json={"project_id": "proj_alpha", "workspace_path": str(beta_dir)},
            headers=hdr,
        )
        assert r_xproj_disc.status_code == 403

        r_xproj_build = client.post(
            "/kb/build",
            json={
                "project_id": "proj_alpha",
                "workspace_path": str(beta_dir),
                "generate_office_exports": False,
            },
            headers=hdr,
        )
        assert r_xproj_build.status_code == 403


def test_kb_layout_get_discover_put_roundtrip_and_folder_mapping_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify GET /kb/layout, POST /kb/layout/auto-discover, PUT /kb/layout persistence & folder_mapping_json sync."""
    ws_root = tmp_path / "layout_ws_root"
    with make_ges_client(
        monkeypatch,
        tmp_path / "ges_layout",
        extra_env=_extra_ws_env(tmp_path / "ges_layout", ws_root),
    ) as (client, _):
        proj_dir = _bind_project("layout_proj", ws_root, strict_fixed=True)
        _write_text(proj_dir / "docs" / "overview.md", "# Overview\n")
        _write_text(proj_dir / "specs" / "architecture.md", "# Architecture\n")
        _write_text(proj_dir / "design-system" / "colors.md", "# Colors\n")
        _write_text(proj_dir / "backend" / "app.py", "def handler():\n    return 200\n")
        _write_text(proj_dir / "worktrees" / "wt" / "skip.py", "x = 1\n")

        dev_acc = seed_account("dev_layout", role_preset="developer", allowed_projects="layout_proj")
        hdr = _hdr(dev_acc["token"])

        # Initial GET
        r_init = client.get("/kb/layout", params={"project_id": "layout_proj"}, headers=hdr)
        assert r_init.status_code == 200, r_init.text
        init_body = r_init.json()
        assert init_body["project_id"] == "layout_proj"
        assert init_body["kb_layout"] == {}
        assert init_body["strict_fixed_doc_folders"] is True
        assert Path(init_body["workspace_path"]).resolve() == proj_dir.resolve()

        # Auto-discover
        r_disc = client.post(
            "/kb/layout/auto-discover",
            json={"project_id": "layout_proj", "max_depth": 2},
            headers=hdr,
        )
        assert r_disc.status_code == 200, r_disc.text
        disc_entries = {e["path"]: e for e in r_disc.json()["discovered"]["entries"]}
        assert disc_entries["worktrees"]["layer"] == "ignore"
        assert disc_entries["specs"]["layer"] == "docs"
        assert disc_entries["backend"]["layer"] == "source"

        # PUT custom layout with sync_doc_folder_mapping=True and strict_fixed_doc_folders=False
        desired_layout = {
            "entries": [
                {
                    "path": "specs",
                    "layer": "docs",
                    "doc_group": "03-architecture",
                    "custom_label": "Architecture Specs",
                    "preserve_folder": True,
                    "enabled": True,
                },
                {
                    "path": "design-system",
                    "layer": "docs",
                    "doc_group": "design-system",
                    "custom_label": "Design System",
                    "preserve_folder": True,
                    "enabled": True,
                },
                {
                    "path": "backend",
                    "layer": "source",
                    "doc_group": "auto",
                    "enabled": True,
                },
                {
                    "path": "worktrees",
                    "layer": "ignore",
                    "doc_group": "auto",
                    "enabled": True,
                },
            ],
            "preserve_doc_folders": True,
            "skip_heavy_ocr": True,
            "excluded_dirs": ["worktrees"],
        }
        r_put = client.put(
            "/kb/layout",
            json={
                "project_id": "layout_proj",
                "kb_layout": desired_layout,
                "sync_doc_folder_mapping": True,
                "strict_fixed_doc_folders": False,
            },
            headers=hdr,
        )
        assert r_put.status_code == 200, r_put.text

        # GET round-trip verifies both kb_layout and synced folder_mapping_json
        r_after = client.get("/kb/layout", params={"project_id": "layout_proj"}, headers=hdr)
        assert r_after.status_code == 200, r_after.text
        after_body = r_after.json()
        assert after_body["strict_fixed_doc_folders"] is False
        saved_entries = {e["path"]: e for e in after_body["kb_layout"]["entries"]}
        assert saved_entries["specs"]["doc_group"] == "03-architecture"
        assert saved_entries["design-system"]["doc_group"] == "design-system"
        assert saved_entries["worktrees"]["layer"] == "ignore"
        # Canonical doc_group entry ("specs" -> "03-architecture") synced to folder_mapping_json
        assert after_body["folder_mapping"].get("specs") == "03-architecture"

        # Invalid layout rejected with 400
        r_bad = client.put(
            "/kb/layout",
            json={
                "project_id": "layout_proj",
                "kb_layout": {"entries": [{"path": "../escape", "layer": "docs"}]},
            },
            headers=hdr,
        )
        assert r_bad.status_code == 400


def test_kb_build_background_job_lifecycle_cancel_and_watchdog_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify background=True returns 202 kbbj_*, completes with stats, isolates foreign project_id (404),
    cancels cleanly, and watchdog timeout marks job 'failed' (never stuck 'running').
    """
    ws_root = tmp_path / "bg_ws_root"
    with make_ges_client(
        monkeypatch,
        tmp_path / "ges_bg",
        extra_env=_extra_ws_env(tmp_path / "ges_bg", ws_root),
    ) as (client, _):
        alpha_dir = _bind_project("bg_alpha", ws_root)
        _bind_project("bg_beta", ws_root)

        _write_text(
            alpha_dir / "src" / "pricing.py",
            "class PricingEngine:\n    def quote(self, qty: int) -> int:\n        return qty * 10\n",
        )
        _write_text(
            alpha_dir / "docs" / "pricing.md",
            "# Pricing\nThe `PricingEngine` calculates quotes via `PricingEngine.quote`.\n",
        )

        dev_both = seed_account("dev_bg", role_preset="developer", allowed_projects="bg_alpha,bg_beta")
        hdr = _hdr(dev_both["token"])

        # 1. Happy path background build -> 202 kbbj_* -> completed with stats
        r_bg = client.post(
            "/kb/build",
            json={
                "project_id": "bg_alpha",
                "branch": "main",
                "background": True,
                "persist_memory": False,
                "generate_office_exports": False,
            },
            headers=hdr,
        )
        assert r_bg.status_code == 202, r_bg.text
        bg_body = r_bg.json()
        job_id = bg_body["job_id"]
        assert job_id.startswith("kbbj_")
        assert bg_body["project_id"] == "bg_alpha"

        done_job = _poll_kb_job(client, job_id, "bg_alpha", hdr)
        assert done_job["status"] == "completed", done_job
        assert done_job["progress"] == 100
        assert isinstance(done_job.get("result"), dict)
        assert done_job["result"]["status"] == "success"
        assert done_job["result"]["source_files_scanned"] >= 1
        assert done_job["result"]["doc_files_scanned"] >= 1
        assert done_job["result"]["total_chunks"] >= 1

        # Foreign project_id returns 404 on both GET and cancel
        r_foreign = client.get(
            f"/kb/build/jobs/{job_id}",
            params={"project_id": "bg_beta"},
            headers=hdr,
        )
        assert r_foreign.status_code == 404

        r_foreign_cancel = client.post(
            f"/kb/build/jobs/{job_id}/cancel",
            params={"project_id": "bg_beta"},
            headers=hdr,
        )
        assert r_foreign_cancel.status_code == 404

        # 2. Cooperative cancellation via POST /kb/build/jobs/{id}/cancel
        started_ev = threading.Event()

        async def _cancellable_build(self, **kwargs: Any) -> Dict[str, Any]:
            c_ev = kwargs.get("cancel_event")
            cb = kwargs.get("progress_callback")
            if callable(cb):
                cb(15, "scanning", "Waiting for cancellation...")
            started_ev.set()
            for _ in range(200):
                if c_ev is not None and c_ev.is_set():
                    raise KBBuildCancelledError("Cancelled by test")
                await asyncio.sleep(0.02)
            return {"status": "success"}

        monkeypatch.setattr(UnifiedKBBuilder, "build_unified_kb", _cancellable_build)

        r_cancel_start = client.post(
            "/kb/build",
            json={
                "project_id": "bg_alpha",
                "background": True,
                "persist_memory": False,
                "generate_office_exports": False,
            },
            headers=hdr,
        )
        assert r_cancel_start.status_code == 202, r_cancel_start.text
        cancel_job_id = r_cancel_start.json()["job_id"]
        assert started_ev.wait(timeout=5.0)

        r_cancel = client.post(
            f"/kb/build/jobs/{cancel_job_id}/cancel",
            params={"project_id": "bg_alpha"},
            headers=hdr,
        )
        assert r_cancel.status_code == 200, r_cancel.text
        assert r_cancel.json()["status"] in ("cancelling", "cancelled")

        cancelled_job = _poll_kb_job(client, cancel_job_id, "bg_alpha", hdr, timeout=10.0)
        assert cancelled_job["status"] == "cancelled", cancelled_job

        # 3. Watchdog timeout (PB_KB_BUILD_TIMEOUT_SECONDS) terminates in "failed" (never stuck "running")
        monkeypatch.setenv("PB_KB_BUILD_TIMEOUT_SECONDS", "0.2")

        async def _hanging_build(self, **kwargs: Any) -> Dict[str, Any]:
            await asyncio.sleep(10.0)
            return {"status": "success"}

        monkeypatch.setattr(UnifiedKBBuilder, "build_unified_kb", _hanging_build)

        r_to = client.post(
            "/kb/build",
            json={
                "project_id": "bg_alpha",
                "background": True,
                "persist_memory": False,
                "generate_office_exports": False,
            },
            headers=hdr,
        )
        assert r_to.status_code == 202, r_to.text
        to_job_id = r_to.json()["job_id"]

        timed_out_job = _poll_kb_job(client, to_job_id, "bg_alpha", hdr, timeout=5.0)
        assert timed_out_job["status"] == "failed", timed_out_job
        assert timed_out_job["phase"] == "timeout"
        assert timed_out_job["error"] == "timeout"
        assert timed_out_job["finished_at"] is not None


# ===========================================================================
# 4. Consistent `folder_mapping` & Doc Build Per-File Timeout
#    (`sources.py`, `doc_versioning.py`, `doc_build_runner.py`)
# ===========================================================================


def test_folder_mapping_consistent_across_scan_upload_and_doc_build_preserve_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify saved folder_mapping applies consistently in _scan_existing_folder,
    upload_batch_documents, AND doc_build_runner flexible preserve mode (strict_fixed_doc_folders=0).
    """
    ws_root = tmp_path / "flex_doc_ws"
    fresh_runner = doc_build_runner.DocBuildRunner()
    monkeypatch.setattr(doc_build_runner, "_DEFAULT_RUNNER", fresh_runner)

    with make_ges_client(
        monkeypatch,
        tmp_path / "ges_flex_docs",
        extra_env=_extra_ws_env(tmp_path / "ges_flex_docs", ws_root),
    ) as (client, _):
        seed_account("admin", role_preset="admin", allowed_projects="*")
        admin_sess = login_session(client, "admin")
        admin_tok = rotate_admin_token(client, admin_sess)
        admin_hdr = _hdr(admin_tok)

        custom_map = {
            "custom-specs": "03-architecture",
            "ux-notes": "02-design",
        }
        proj_dir = _bind_project(
            "flex_proj",
            ws_root,
            strict_fixed=False,
            folder_mapping=custom_map,
            docs_subpath="docs_root",
        )
        docs_root = proj_dir / "docs_root"
        _write_text(docs_root / "custom-specs" / "notes_alpha.md", "# Alpha Notes\nCustom architecture doc.\n")
        _write_text(docs_root / "ux-notes" / "flows_beta.md", "# Beta Flows\nCustom UX doc.\n")

        # A. `_scan_existing_folder` automatically loads saved project folder_mapping
        scan_res = _scan_existing_folder(
            docs_root,
            recursive=True,
            max_files=200,
            include_unsupported=False,
            project_id="flex_proj",
        )
        scanned_by_rel = {f["relative_path"]: f for f in scan_res["files"]}
        assert scanned_by_rel["custom-specs/notes_alpha.md"]["suggested_doc_group"] == "03-architecture"
        assert scanned_by_rel["ux-notes/flows_beta.md"]["suggested_doc_group"] == "02-design"

        # B. `upload_batch_documents` automatically loads saved project folder_mapping in taxonomy mode
        up_res = asyncio.run(
            upload_batch_documents(
                files=[("plain_memo.md", b"# Plain Memo\nNo filename keyword here.\n")],
                project_id="flex_proj",
                branch="main",
                folder_mode="taxonomy",
                relative_paths=["custom-specs/plain_memo.md"],
                actor_username="tester",
            )
        )
        assert len(up_res["uploaded"]) == 1, up_res
        uploaded_item = up_res["uploaded"][0]
        assert uploaded_item["doc_group"] == "03-architecture"
        assert uploaded_item["folder_path"] == "/03-architecture"

        # C. `doc_build_runner` flexible preserve mode when strict_fixed_doc_folders=0
        #    MUST preserve custom folders `/custom-specs` and `/ux-notes` while assigning mapped doc_group!
        r_sub = client.post(
            "/sources/doc-build/jobs",
            json={
                "project_id": "flex_proj",
                "branch": "main",
                "root_id": "primary",
                "rel_path": "flex_proj/docs_root",
                "folder_mode": "preserve",
                "target_folder_path": "/",
                "recursive": True,
            },
            headers=admin_hdr,
        )
        assert r_sub.status_code == 202, r_sub.text
        job_id = r_sub.json()["job_id"]

        done = _poll_doc_build_job_http(client, job_id, admin_hdr)
        assert done["status"] == "done", done
        assert done["imported_count"] == 2, done
        assert done["error_count"] == 0, done

        with client.stream("GET", f"/sources/doc-build/jobs/{job_id}/stream", headers=admin_hdr) as r_sse:
            assert r_sse.status_code == 200
            raw_sse = "".join(r_sse.iter_text())
        frames = _parse_sse_frames(raw_sse)
        file_events = [f["data"] for f in frames if f["event"] == "file_done"]
        by_rel = {ev["relative_path"]: ev for ev in file_events}
        assert by_rel["custom-specs/notes_alpha.md"]["folder_path"] == "/custom-specs"
        assert by_rel["custom-specs/notes_alpha.md"]["doc_group"] == "03-architecture"
        assert by_rel["ux-notes/flows_beta.md"]["folder_path"] == "/ux-notes"
        assert by_rel["ux-notes/flows_beta.md"]["doc_group"] == "02-design"


def test_doc_build_runner_per_file_timeout_skips_stalled_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify PB_DOC_BUILD_FILE_TIMEOUT_SECONDS clamping and per-file timeout skipping in DocBuildRunner."""
    monkeypatch.delenv("PB_DOC_BUILD_FILE_TIMEOUT_SECONDS", raising=False)
    assert doc_build_runner.get_doc_build_file_timeout_seconds() == 45.0
    monkeypatch.setenv("PB_DOC_BUILD_FILE_TIMEOUT_SECONDS", "12")
    assert doc_build_runner.get_doc_build_file_timeout_seconds() == 12.0
    monkeypatch.setenv("PB_DOC_BUILD_FILE_TIMEOUT_SECONDS", "1")
    assert doc_build_runner.get_doc_build_file_timeout_seconds() == 5.0
    monkeypatch.setenv("PB_DOC_BUILD_FILE_TIMEOUT_SECONDS", "9999")
    assert doc_build_runner.get_doc_build_file_timeout_seconds() == 600.0

    ws_root = tmp_path / "doc_timeout_ws"
    fresh_runner = doc_build_runner.DocBuildRunner()
    monkeypatch.setattr(doc_build_runner, "_DEFAULT_RUNNER", fresh_runner)
    monkeypatch.setattr(doc_build_runner, "get_doc_build_file_timeout_seconds", lambda: 0.15)

    real_upload = doc_build_runner.upload_batch_documents

    async def _stalling_upload(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        files = kwargs.get("files") or (args[0] if args else [])
        if files and files[0][0] == "stalled_doc.md":
            await asyncio.sleep(5.0)
        return await real_upload(*args, **kwargs)

    monkeypatch.setattr(doc_build_runner, "upload_batch_documents", _stalling_upload)

    with make_ges_client(
        monkeypatch,
        tmp_path / "ges_doc_timeout",
        extra_env=_extra_ws_env(tmp_path / "ges_doc_timeout", ws_root),
    ) as (client, _):
        seed_account("admin", role_preset="admin", allowed_projects="*")
        admin_sess = login_session(client, "admin")
        admin_tok = rotate_admin_token(client, admin_sess)
        admin_hdr = _hdr(admin_tok)

        proj_dir = _bind_project(
            "doc_to_proj",
            ws_root,
            strict_fixed=False,
            docs_subpath="docs",
        )
        _write_text(proj_dir / "docs" / "fast_doc.md", "# Fast Doc\nQuick ingestion.\n")
        _write_text(proj_dir / "docs" / "stalled_doc.md", "# Stalled Doc\nWill time out.\n")

        t0 = time.monotonic()
        r_sub = client.post(
            "/sources/doc-build/jobs",
            json={
                "project_id": "doc_to_proj",
                "branch": "main",
                "root_id": "primary",
                "rel_path": "doc_to_proj/docs",
                "folder_mode": "preserve",
                "target_folder_path": "/",
                "recursive": True,
            },
            headers=admin_hdr,
        )
        assert r_sub.status_code == 202, r_sub.text
        job_id = r_sub.json()["job_id"]

        done = _poll_doc_build_job_http(client, job_id, admin_hdr, timeout=10.0)
        elapsed = time.monotonic() - t0

        assert elapsed < 4.0, f"DocBuildRunner stalled instead of timing out per file: {elapsed:.2f}s"
        assert done["status"] == "done", done
        assert done["imported_count"] == 1
        assert done["error_count"] == 1

        with client.stream("GET", f"/sources/doc-build/jobs/{job_id}/stream", headers=admin_hdr) as r_sse:
            assert r_sse.status_code == 200
            raw_sse = "".join(r_sse.iter_text())
        frames = _parse_sse_frames(raw_sse)
        file_events = {
            f["data"]["filename"]: f["data"]
            for f in frames
            if f["event"] == "file_done"
        }
        assert file_events["fast_doc.md"]["status"] == "imported"
        assert file_events["stalled_doc.md"]["status"] == "failed (timeout)"


# ===========================================================================
# 5. UI Presence & Hygiene Check (`index.html` & JS syntax)
# ===========================================================================


def test_ui_kb_layout_panel_elements_and_zero_inline_handlers() -> None:
    """Verify index.html renders all KB flexible layout & job bar IDs with zero inline on*= handlers."""
    index_path = STATIC_ROOT / "index.html"
    html = index_path.read_text(encoding="utf-8")

    required_ids = (
        "kbLayoutPanel",
        "btnKbAutoDiscover",
        "btnKbSaveLayout",
        "kbPreserveDocFolders",
        "kbSkipHeavyOcr",
        "kbBuildJobsBar",
    )
    for dom_id in required_ids:
        assert re.search(rf'\bid\s*=\s*["\']{re.escape(dom_id)}["\']', html), (
            f"Missing required DOM element #{dom_id} in index.html"
        )

    # Zero inline event handler attributes (on*=) anywhere in index.html
    inline_handler_re = re.compile(r"<[^>]+?\s+on[a-z]+\s*=", re.IGNORECASE)
    matches = inline_handler_re.findall(html)
    assert not matches, f"Found forbidden inline on*= handlers in index.html: {matches[:5]}"

    # Also verify modified frontend JS modules parse cleanly via node --check when node is available
    node_bin = shutil.which("node")
    if node_bin:
        for rel_js in ("app.js", "modules/graph_builder.js", "modules/doc_build_panel.js"):
            js_path = STATIC_ROOT / rel_js
            proc = subprocess.run(
                [node_bin, "--check", str(js_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, f"node --check failed for {rel_js}: {proc.stderr}"
