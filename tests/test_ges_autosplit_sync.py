"""Tests for Smart Auto-Split 2-Layer Ingestion (GES-AUTOSPLIT).

Verifies:
1. ``discover_workspace_docs()`` collects supported Document Hub files
   (``.md``, ``.pdf``, ``.txt``, ``.docx``, ``.xlsx``, ``.pptx``, ``.csv``, ``.xml``)
   while excluding standard build/vendor dirs (``node_modules``, ``.git``, ``dist``,
   ``bin``, ``obj``, ``.venv``, ``.projectbrain``, ``graphify-out``, ``.gemini``,
   ``tools``) and ``exclude_globs`` (``*COMPONENT_GUIDE.md``, ``*LAYER_GUIDE.md``).
2. Real application code under ``src/orchestrator/`` (e.g. ``src/orchestrator/workflow.ts``)
   is parsed into CodeGraph AST (NOT silently dropped), while root-level
   ``.gemini/`` and ``tools/orchestrator/`` stay ignored.
3. ``PB_DOC_SYNC_GRAPHIFY=false`` causes ``run_graphify_sync()`` to extract with
   ``include_docs=False`` (0 doc nodes sent to ``/graphify/sync``), while
   ``--include-docs`` overrides it and ``--route-docs-to-hub`` ALWAYS forces
   ``include_docs=False``.
4. ``--route-docs-to-hub`` runs Auto-Split 2-Layer sync:
   - Layer 1: ONLY CodeGraph AST nodes go to ``POST /graphify/sync`` (with ``source_id``).
   - Layer 2: Discovered docs go in clean batches to ``POST /sources/upload-batch``
     with ``relative_paths``, ``preserve_subfolders=true``, ``source_id``, ``scope``,
     ``doc_role``, ``folder_path``, and ``doc_exclude`` honored.
   - End-to-end verified against ``make_ges_client`` (``TestClient(create_app())`` on SQLite)
     with bearer tokens resolved from ``PB_API_KEY`` / ``PB_AUTH_TOKEN`` / ``PB_TOKEN`` /
     ``OM_API_KEY``.
5. CLI parsing (``cli_main``) and usage help text for ``graphify-sync`` flags.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import httpx
import pytest

from projectbrain.graphify_engine.extractor import (
    GraphifyExtractor,
    discover_workspace_docs,
)
from projectbrain.main import (
    _resolve_graphify_include_docs,
    cli_main,
    graphify_sync,
    run_graphify_sync,
)
from tests.ges_helpers import make_ges_client, seed_account


def _make_minimal_text_pdf(text: str = "Hospital Operations Manual") -> bytes:
    """Build a minimal valid 1-page PDF containing extractable text."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("ascii")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        (
            f"5 0 obj << /Length {len(stream)} >> stream\n".encode("ascii")
            + stream
            + b"\nendstream endobj\n"
        ),
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(buf)


_MINIMAL_PDF_BYTES = _make_minimal_text_pdf()


def _seed_sample_workspace(root: Path) -> Path:
    """Create a realistic mixed code + docs + ignored-dirs workspace."""
    root.mkdir(parents=True, exist_ok=True)

    # Real application code (including src/orchestrator/workflow.ts)
    (root / "src" / "orchestrator").mkdir(parents=True, exist_ok=True)
    (root / "src" / "orchestrator" / "workflow.ts").write_text(
        "export class TriageOrchestrator {\n"
        "  public routePatient(patientId: string): string {\n"
        "    return `routed:${patientId}`;\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    (root / "src" / "service.py").write_text(
        "class BillingService:\n"
        "    def charge(self, amount: int) -> int:\n"
        "        return amount * 2\n",
        encoding="utf-8",
    )

    # Root-level tooling that MUST stay ignored
    (root / ".gemini" / "tools" / "orchestrator").mkdir(parents=True, exist_ok=True)
    (root / ".gemini" / "tools" / "orchestrator" / "client.py").write_text(
        "def internal_gemini_helper():\n    return True\n",
        encoding="utf-8",
    )
    (root / "tools" / "orchestrator").mkdir(parents=True, exist_ok=True)
    (root / "tools" / "orchestrator" / "router.py").write_text(
        "def internal_tools_router():\n    return True\n",
        encoding="utf-8",
    )

    # Documents across root & nested subfolders
    (root / "README.md").write_text(
        "# Hospital Agent Hub\n\nPrimary repository overview.\n",
        encoding="utf-8",
    )
    (root / "docs" / "architecture").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "architecture" / "triage_design.md").write_text(
        "# Triage Architecture\n\nDescribes TriageOrchestrator routing flow.\n",
        encoding="utf-8",
    )
    (root / "docs" / "notes.txt").write_text(
        "Release checklist and operational notes.\n",
        encoding="utf-8",
    )
    (root / "docs" / "manual.pdf").write_bytes(_MINIMAL_PDF_BYTES)

    # Generated guide docs intended to be excluded by --doc-exclude
    (root / "docs" / "TRIAGE_COMPONENT_GUIDE.md").write_text(
        "# Auto-generated component guide\n",
        encoding="utf-8",
    )
    (root / "docs" / "architecture" / "API_LAYER_GUIDE.md").write_text(
        "# Auto-generated layer guide\n",
        encoding="utf-8",
    )

    # Docs inside ignored build/vendor directories (MUST NOT be discovered)
    for ignored_sub in (
        "node_modules/pkg",
        ".git/hooks",
        "dist/assets",
        "bin/debug",
        "obj/release",
        ".venv/lib",
        ".projectbrain/cache",
        "graphify-out",
        ".gemini/notes",
        "tools/docs",
    ):
        d = root / ignored_sub
        d.mkdir(parents=True, exist_ok=True)
        (d / "ignored.md").write_text("# Should never be discovered\n", encoding="utf-8")

    return root


# ---------------------------------------------------------------------------
# 1. discover_workspace_docs() tests
# ---------------------------------------------------------------------------


def test_discover_workspace_docs_filters_dirs_extensions_and_globs(tmp_path: Path):
    ws = _seed_sample_workspace(tmp_path / "repo")
    # Also add csv/xml to verify full Document Hub extension support
    (ws / "docs" / "metrics.csv").write_text("k,v\na,1\n", encoding="utf-8")
    (ws / "docs" / "config.xml").write_text("<cfg><ok>true</ok></cfg>\n", encoding="utf-8")

    docs = discover_workspace_docs(
        str(ws),
        exclude_globs=["*COMPONENT_GUIDE.md", "*LAYER_GUIDE.md"],
    )

    assert docs == [
        "README.md",
        "docs/architecture/triage_design.md",
        "docs/config.xml",
        "docs/manual.pdf",
        "docs/metrics.csv",
        "docs/notes.txt",
    ]

    # Verify scoped_paths limits discovery cleanly
    scoped = discover_workspace_docs(
        str(ws),
        scoped_paths=["docs/architecture"],
        exclude_globs=["*LAYER_GUIDE.md"],
    )
    assert scoped == ["docs/architecture/triage_design.md"]


# ---------------------------------------------------------------------------
# 2. src/orchestrator/*.ts parsed into CodeGraph AST (not silently skipped)
# ---------------------------------------------------------------------------


def test_src_orchestrator_ts_is_extracted_while_tooling_stays_ignored(tmp_path: Path):
    ws = _seed_sample_workspace(tmp_path / "hospital-agent-hub")

    extractor = GraphifyExtractor()
    delta = extractor.extract_workspace(
        workspace_path=ws,
        project_id="hospital_proj",
        branch="main",
        include_docs=False,
        use_cache=False,
    )

    synced_paths = {item["file_path"] for item in delta.synced_files}
    assert "src/orchestrator/workflow.ts" in synced_paths
    assert "src/service.py" in synced_paths

    # Root-level .gemini/ and tools/orchestrator/ MUST remain ignored
    assert all(not p.startswith(".gemini/") for p in synced_paths)
    assert all(not p.startswith("tools/") for p in synced_paths)

    # Confirm AST nodes were emitted for src/orchestrator/workflow.ts
    orch_nodes = [
        n for n in delta.nodes if (n.source_file or "").replace("\\", "/") == "src/orchestrator/workflow.ts"
    ]
    assert len(orch_nodes) >= 1
    orch_labels = {n.label for n in orch_nodes}
    assert any(
        "TriageOrchestrator" in lbl or "routePatient" in lbl or "workflow" in lbl
        for lbl in orch_labels
    )


# ---------------------------------------------------------------------------
# 3. PB_DOC_SYNC_GRAPHIFY & include_docs resolution tests
# ---------------------------------------------------------------------------


def test_pb_doc_sync_graphify_false_suppresses_codegraph_doc_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ws = _seed_sample_workspace(tmp_path / "ws_env_false")
    monkeypatch.setenv("PB_DOC_SYNC_GRAPHIFY", "false")
    monkeypatch.setenv("PB_AUTH_TOKEN", "tok_test_env_auth")

    captured_calls: List[Dict[str, Any]] = []

    def _fake_post(url: str, **kwargs: Any) -> MagicMock:
        captured_calls.append({"url": url, **kwargs})
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"status": "synced", "nodes_upserted": len((kwargs.get("json") or {}).get("nodes", []))}
        return resp

    with patch("httpx.post", side_effect=_fake_post):
        res = graphify_sync(
            project_id="emr_proj",
            workspace_path=str(ws),
            branch="main",
            server_url="http://mock-pb:8080",
            source_id="backend-api",
        )

    assert res["include_docs"] is False
    assert len(captured_calls) == 1
    call = captured_calls[0]
    assert call["url"] == "http://mock-pb:8080/graphify/sync"
    assert call["headers"] == {"Authorization": "Bearer tok_test_env_auth"}
    payload = call["json"]
    assert payload["source_id"] == "backend-api"

    # Zero doc nodes or .md/.txt synced_files in CodeGraph payload
    synced_files = [sf["file_path"] for sf in payload["synced_files"]]
    assert "src/orchestrator/workflow.ts" in synced_files
    assert "src/service.py" in synced_files
    assert all(not p.endswith((".md", ".txt", ".pdf")) for p in synced_files)
    assert all(
        (n.get("file_type") or "").lower() != "document"
        and not str(n.get("source_file") or "").endswith((".md", ".txt"))
        for n in payload["nodes"]
    )


def test_include_docs_resolution_matrix(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PB_DOC_SYNC_GRAPHIFY", raising=False)
    assert _resolve_graphify_include_docs(None, False) is True
    assert _resolve_graphify_include_docs(False, False) is False
    assert _resolve_graphify_include_docs(True, True) is False  # route-docs-to-hub ALWAYS forces False

    for falsy in ("false", "0", "no", "off", "FALSE"):
        monkeypatch.setenv("PB_DOC_SYNC_GRAPHIFY", falsy)
        assert _resolve_graphify_include_docs(None, False) is False
        assert _resolve_graphify_include_docs(True, False) is True  # explicit --include-docs overrides
        assert _resolve_graphify_include_docs(True, True) is False  # --route-docs-to-hub STILL forces False


# ---------------------------------------------------------------------------
# 4. Auto-Split 2-Layer (--route-docs-to-hub) batching & end-to-end SQLite test
# ---------------------------------------------------------------------------


def test_route_docs_to_hub_batches_35_and_honors_all_tokens_and_composite_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ws = tmp_path / "batch_repo"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "app.py").write_text("def hello():\n    return 'hi'\n", encoding="utf-8")
    (ws / "docs").mkdir(parents=True)
    # Create 40 docs so default batch size 35 splits into 2 batches (35 + 5)
    for i in range(40):
        (ws / "docs" / f"guide_{i:02d}.md").write_text(f"# Guide {i}\nBody {i}\n", encoding="utf-8")

    monkeypatch.delenv("PB_API_KEY", raising=False)
    monkeypatch.delenv("PB_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("PB_TOKEN", "tok_from_pb_token")
    monkeypatch.delenv("OM_API_KEY", raising=False)

    graph_calls: List[Dict[str, Any]] = []
    batch_calls: List[Dict[str, Any]] = []

    def _fake_post(url: str, **kwargs: Any) -> MagicMock:
        resp = MagicMock()
        resp.status_code = 200
        if url.endswith("/graphify/sync"):
            graph_calls.append({"url": url, **kwargs})
            resp.json.return_value = {"status": "ok"}
        elif url.endswith("/sources/upload-batch"):
            batch_calls.append({"url": url, **kwargs})
            files_arg = kwargs.get("files") or []
            resp.json.return_value = {
                "status": "completed",
                "uploaded": [{"filename": f[1][0]} for f in files_arg],
                "skipped_unchanged": [],
                "errors": [],
            }
        else:
            raise AssertionError(f"Unexpected URL: {url}")
        return resp

    with patch("httpx.post", side_effect=_fake_post):
        res = run_graphify_sync(
            project_id="myproj@web-portal",
            workspace_path=str(ws),
            branch="main",
            server_url="http://mock-pb:8080",
            include_docs=True,  # MUST be forced False by route_docs_to_hub=True
            route_docs_to_hub=True,
            doc_folder="/repo-docs",
            doc_role="guide",
        )

    assert res["include_docs"] is False
    assert len(graph_calls) == 1
    assert graph_calls[0]["headers"] == {"Authorization": "Bearer tok_from_pb_token"}
    assert graph_calls[0]["json"]["source_id"] == "web-portal"
    assert all(not sf["file_path"].endswith(".md") for sf in graph_calls[0]["json"]["synced_files"])

    # 40 docs -> 2 batches: 35 + 5
    assert len(batch_calls) == 2
    assert len(batch_calls[0]["files"]) == 35
    assert len(batch_calls[1]["files"]) == 5
    for bc in batch_calls:
        assert bc["headers"] == {"Authorization": "Bearer tok_from_pb_token"}
        data = bc["data"]
        assert data["source_id"] == "web-portal"
        assert data["scope"] == "source"  # derived from composite project@source
        assert data["folder_path"] == "/repo-docs"
        assert data["doc_role"] == "guide"
        assert data["preserve_subfolders"] == "true"
        rel_list = json.loads(data["relative_paths"])
        assert len(rel_list) == len(bc["files"])
        assert all(p.startswith("docs/guide_") for p in rel_list)


def test_autosplit_end_to_end_against_make_ges_client_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ws = _seed_sample_workspace(tmp_path / "e2e_hospital_hub")
    graph_db = tmp_path / "e2e_graph.db"

    with make_ges_client(
        monkeypatch,
        tmp_path / "ges_env",
        local_only=True,
        extra_env={
            "PB_GRAPH_DB_PATH": str(graph_db),
            "OM_GRAPH_DB_PATH": str(graph_db),
            "PB_SILENT_RAG": "true",
            "PB_DOC_SYNC_GRAPHIFY": "false",
        },
    ) as (client, _env_info):
        seeded = seed_account(
            "autosplit_admin",
            role_preset="admin",
            allowed_projects="*",
        )
        admin_token = seeded["token"]
        monkeypatch.setenv("PB_API_KEY", admin_token)
        monkeypatch.delenv("PB_AUTH_TOKEN", raising=False)
        monkeypatch.delenv("PB_TOKEN", raising=False)
        monkeypatch.delenv("OM_API_KEY", raising=False)

        recorded_requests: List[Dict[str, Any]] = []

        def _asgi_post(url: str, **kwargs: Any) -> httpx.Response:
            path = url.replace("http://testserver", "")
            kwargs.pop("timeout", None)
            recorded_requests.append({"path": path, "json": kwargs.get("json"), "data": kwargs.get("data")})
            return client.post(path, **kwargs)

        with patch("httpx.post", side_effect=_asgi_post):
            res = run_graphify_sync(
                project_id="hospital_hub",
                workspace_path=str(ws),
                branch="main",
                server_url="http://testserver",
                source_id="agent-hub",
                route_docs_to_hub=True,
                doc_folder="/repo-docs",
                doc_role="guide",
                doc_exclude=["*COMPONENT_GUIDE.md", "*LAYER_GUIDE.md"],
            )

        assert res["status"] == "ok"
        assert res["include_docs"] is False
        assert res["source_id"] == "agent-hub"

        # Verify both Layer 1 (/graphify/sync) and Layer 2 (/sources/upload-batch) hit the real ASGI app
        paths = [r["path"] for r in recorded_requests]
        assert paths == ["/graphify/sync", "/sources/upload-batch"]

        # Layer 1 assertions: CodeGraph payload has src/orchestrator/workflow.ts & src/service.py, ZERO docs
        graph_payload = recorded_requests[0]["json"]
        assert graph_payload["source_id"] == "agent-hub"
        synced_code = {sf["file_path"] for sf in graph_payload["synced_files"]}
        assert "src/orchestrator/workflow.ts" in synced_code
        assert "src/service.py" in synced_code
        assert all(not p.endswith((".md", ".txt", ".pdf")) for p in synced_code)

        # Layer 2 assertions: Document Hub batch payload preserved relative_paths & excluded guides
        doc_form = recorded_requests[1]["data"]
        assert doc_form["source_id"] == "agent-hub"
        assert doc_form["scope"] == "source"
        assert doc_form["folder_path"] == "/repo-docs"
        assert doc_form["doc_role"] == "guide"
        assert doc_form["preserve_subfolders"] == "true"
        rel_paths = json.loads(doc_form["relative_paths"])
        assert rel_paths == [
            "README.md",
            "docs/architecture/triage_design.md",
            "docs/manual.pdf",
            "docs/notes.txt",
        ]

        doc_hub = res["doc_hub"]
        assert doc_hub["errors"] == []
        assert len(doc_hub["uploaded"]) == 4

        # Verify Document Hub persisted subfolders via GET /sources/documents
        hdr = {"Authorization": f"Bearer {admin_token}"}
        docs_resp = client.get(
            "/sources/documents",
            params={"project_id": "hospital_hub", "branch": "main", "source_id": "agent-hub"},
            headers=hdr,
        )
        assert docs_resp.status_code == 200, docs_resp.text
        listed_docs = docs_resp.json().get("documents") or []
        by_folder = {d["doc_key"]: d["folder_path"] for d in listed_docs}
        assert len(listed_docs) == 4
        assert any(fp == "/repo-docs/docs/architecture" for fp in by_folder.values())
        assert any(fp == "/repo-docs" for fp in by_folder.values())
        assert all(d["doc_role"] == "guide" for d in listed_docs)

        # Verify CodeGraph via GET /graphify/subgraph has code nodes and ZERO doc nodes
        sg_resp = client.get(
            "/graphify/subgraph",
            params={"project_id": "hospital_hub", "branch": "main", "source_id": "agent-hub"},
            headers=hdr,
        )
        assert sg_resp.status_code == 200, sg_resp.text
        sg_nodes = sg_resp.json().get("nodes") or []
        assert len(sg_nodes) >= 2
        assert any(
            (n.get("source_file") or "").replace("\\", "/") == "src/orchestrator/workflow.ts"
            for n in sg_nodes
        )
        assert all(
            (n.get("file_type") or "").lower() != "document"
            and not str(n.get("source_file") or "").endswith((".md", ".txt", ".pdf"))
            for n in sg_nodes
        )


# ---------------------------------------------------------------------------
# 5. CLI flag parsing & --help output
# ---------------------------------------------------------------------------


def test_cli_graphify_sync_parses_autosplit_flags_and_help(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    # 1. graphify-sync --help
    monkeypatch.setattr("sys.argv", ["projectbrain", "graphify-sync", "--help"])
    with pytest.raises(SystemExit) as exc_info:
        cli_main()
    assert exc_info.value.code == 0
    help_out = capsys.readouterr().out
    assert "--route-docs-to-hub" in help_out
    assert "--source-id" in help_out
    assert "--doc-scope" in help_out
    assert "--doc-folder" in help_out
    assert "--doc-role" in help_out
    assert "--doc-exclude" in help_out
    assert "--no-docs" in help_out
    assert "--include-docs" in help_out

    # 2. main --help
    monkeypatch.setattr("sys.argv", ["projectbrain", "--help"])
    cli_main()
    main_help = capsys.readouterr().out
    assert "--route-docs-to-hub" in main_help
    assert "--doc-exclude" in main_help

    # 3. Full CLI invocation forwards all flags accurately to run_graphify_sync
    monkeypatch.setattr(
        "sys.argv",
        [
            "projectbrain",
            "graphify-sync",
            "hospital_hub",
            "/tmp/fake-ws",
            "--branch",
            "develop",
            "--source-id",
            "agent-hub",
            "--url",
            "http://pb.local:8080",
            "--route-docs-to-hub",
            "--doc-scope",
            "source",
            "--doc-folder",
            "/custom-docs",
            "--doc-role",
            "architecture",
            "--doc-exclude",
            "*COMPONENT_GUIDE.md,*LAYER_GUIDE.md",
        ],
    )
    with patch("projectbrain.main.run_graphify_sync") as mock_sync:
        cli_main()
        mock_sync.assert_called_once()
        args, kwargs = mock_sync.call_args
        assert args[0] == "hospital_hub"
        assert args[1] == "/tmp/fake-ws"
        assert args[2] == "develop"
        assert args[3] == "http://pb.local:8080"
        assert kwargs["source_id"] == "agent-hub"
        assert kwargs["route_docs_to_hub"] is True
        assert kwargs["include_docs"] is None
        assert kwargs["doc_scope"] == "source"
        assert kwargs["doc_folder"] == "/custom-docs"
        assert kwargs["doc_role"] == "architecture"
        assert kwargs["doc_exclude"] == ["*COMPONENT_GUIDE.md", "*LAYER_GUIDE.md"]
