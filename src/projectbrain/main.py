# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
import logging
import os
import sys
from typing import List, Dict, Optional, Any
from .core.db import db, q
from .core.vector_store import vector_store
from .memory.hsg import hsg_query, add_hsg_memory, invalidate_query_cache
from .ops.ingest import ingest_document
from .openai_handler import OpenAIRegistrar

logger = logging.getLogger("projectbrain")

class Memory:
    def __init__(self, user: str = None, mode: str = None, url: str = None, api_key: str = None):
        self.default_user = user
        self.mode = mode or os.getenv("PB_MODE") or os.getenv("OM_MODE", "local")
        self.url = url or os.getenv("PB_URL") or os.getenv("PB_API_URL") or os.getenv("OM_URL") or os.getenv("OM_API_URL") or "http://localhost:8080"
        self.api_key = api_key or os.getenv("PB_API_KEY") or os.getenv("OM_API_KEY", "")
        
        if self.mode == "local":
            db.connect()
            self._openai = OpenAIRegistrar(self)

    @property
    def openai(self):
        if self.mode == "remote":
            raise NotImplementedError("OpenAI handler integration is not available in remote mode.")
        return self._openai

    async def add(self, content: str, user_id: str = None, **kwargs) -> Dict[str, Any]:
        uid = user_id or self.default_user
        if self.mode == "remote":
            import httpx
            headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
            async with httpx.AsyncClient(timeout=120.0) as client:
                resp = await client.post(
                    f"{self.url}/memory/add",
                    json={
                        "content": content,
                        "user_id": uid,
                        "tags": kwargs.get("tags") or [],
                        "metadata": kwargs.get("meta") or {}
                    },
                    headers=headers
                )
                resp.raise_for_status()
                data = resp.json()
                return data.get("data") or data
        else:
            res = await ingest_document("text", content, meta=kwargs.get("meta"), user_id=uid, tags=kwargs.get("tags"))
            if "root_memory_id" in res:
                res["id"] = res["root_memory_id"]
            return res

    async def search(
        self,
        query: str,
        user_id: str = None,
        limit: int = 10,
        source_id: Optional[str] = None,
        include_shared_docs: bool = True,
        relation_depth: int = 1,
        relation_types: Optional[List[str]] = None,
        doc_keys: Optional[List[str]] = None,
        denied_doc_keys: Optional[List[str]] = None,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        uid = user_id or self.default_user
        if self.mode == "remote":
            import httpx
            headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
            payload: Dict[str, Any] = {
                "query": query,
                "user_id": uid,
                "limit": limit,
                "source_id": source_id,
                "include_shared_docs": include_shared_docs,
                "relation_depth": relation_depth,
                "relation_types": relation_types,
                "filters": kwargs,
            }
            if doc_keys is not None:
                payload["doc_keys"] = doc_keys
            if denied_doc_keys is not None:
                payload["denied_doc_keys"] = denied_doc_keys
            async with httpx.AsyncClient() as client:
                resp = await client.post(
                    f"{self.url}/memory/search",
                    json=payload,
                    headers=headers
                )
                resp.raise_for_status()
                return resp.json().get("results") or []
        else:
            filters = kwargs.copy()
            filters["user_id"] = uid
            if source_id is not None:
                filters["source_id"] = source_id
            filters.setdefault("include_shared_docs", include_shared_docs)
            filters.setdefault("relation_depth", relation_depth)
            if relation_types is not None and "relation_types" not in filters:
                filters["relation_types"] = relation_types
            return await hsg_query(
                query,
                limit,
                filters,
                doc_keys=doc_keys,
                denied_doc_keys=denied_doc_keys,
            )

    async def get(self, memory_id: str):
        if self.mode == "remote":
            import httpx
            headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
            async with httpx.AsyncClient() as client:
                resp = await client.get(f"{self.url}/memory/{memory_id}", headers=headers)
                if resp.status_code == 404:
                    return None
                resp.raise_for_status()
                return resp.json().get("data")
        else:
            row = q.get_mem(memory_id)
            if not row: return None
            d = dict(row)
            for k in ["vector", "norm_vector", "compressed_vec", "mean_vec"]:
                if k in d: d.pop(k)
            return d

    async def delete(self, memory_id: str):
        if self.mode == "remote":
            import httpx
            headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
            async with httpx.AsyncClient() as client:
                resp = await client.delete(f"{self.url}/memory/{memory_id}", headers=headers)
                resp.raise_for_status()
            invalidate_query_cache()
        else:
            await vector_store.deleteVectors(memory_id)
            q.del_mem(memory_id)
            invalidate_query_cache()

    async def delete_all(self, user_id: str = None):
        uid = user_id or self.default_user
        if self.mode == "remote":
            import httpx
            headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
            async with httpx.AsyncClient() as client:
                resp = await client.post(
                    f"{self.url}/memory/delete_all",
                    json={"user_id": uid},
                    headers=headers
                )
                resp.raise_for_status()
            invalidate_query_cache()
        else:
            if uid:
                if "%" in uid or "_" in uid:
                    rows = db.fetchall("SELECT id FROM memories WHERE user_id LIKE ?", (uid,))
                else:
                    rows = db.fetchall("SELECT id FROM memories WHERE user_id=?", (uid,))
                for r in rows:
                    await vector_store.deleteVectors(r["id"])
                q.del_mem_by_user(uid)
            invalidate_query_cache()

    def history(self, user_id: str = None, limit: int = 20, offset: int = 0) -> List[Dict[str, Any]]:
        uid = user_id or self.default_user
        if self.mode == "remote":
            import httpx
            headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
            with httpx.Client() as client:
                resp = client.get(
                    f"{self.url}/memory/history",
                    params={"user_id": uid, "limit": limit, "offset": offset},
                    headers=headers
                )
                resp.raise_for_status()
                return resp.json().get("history") or []
        else:
            rows = q.all_mem_by_user(uid, limit, offset)
            res = []
            for r in rows:
                d = dict(r)
                for k in ["vector", "norm_vector", "compressed_vec", "mean_vec"]:
                    if k in d: d.pop(k)
                res.append(d)
            return res

    def source(self, name: str):
        """
        get a pre-configured source connector.

        usage:
            github = mem.source("github")
            await github.connect(token="ghp_...")
            await github.ingest_all(repo="owner/repo")

        available sources: github, notion, google_drive, google_sheets,
                          google_slides, onedrive, web_crawler
        """
        from . import connectors

        sources = {
            "github": connectors.github_connector,
            "notion": connectors.notion_connector,
            "google_drive": connectors.google_drive_connector,
            "google_sheets": connectors.google_sheets_connector,
            "google_slides": connectors.google_slides_connector,
            "onedrive": connectors.onedrive_connector,
            "web_crawler": connectors.web_crawler_connector,
        }

        if name not in sources:
            raise ValueError(f"unknown source: {name}. available: {list(sources.keys())}")

        return sources[name](user_id=self.default_user)

def run_mcp():
    import asyncio
    from .ai.mcp import run_mcp_server
    try:
        asyncio.run(run_mcp_server())
    except KeyboardInterrupt:
        pass

def run_server():
    import uvicorn
    from .server.api import create_app
    app = create_app()
    # Read port from env or default to 8080
    port = int(os.getenv("PB_PORT") or os.getenv("OM_PORT", 8080))
    print(f"Starting ProjectBrain Server on port {port}...")
    uvicorn.run(app, host="0.0.0.0", port=port)

def run_codegraph_sync(project_id: str, server_url: str = None, project_path: str = None, branch: str = None, sync_memories: bool = False, upload_db: bool = False):
    import sqlite3
    import httpx
    import os
    
    target_dir = project_path if (project_path and os.path.isdir(project_path)) else os.getcwd()
    
    if project_path:
        if os.path.isdir(project_path):
            db_path = os.path.join(project_path, ".codegraph", "codegraph.db")
        else:
            db_path = project_path
    else:
        db_path = os.path.join(os.getcwd(), ".codegraph", "codegraph.db")
        
    force_python = os.getenv("PB_USE_PURE_PYTHON_PARSER", "false").lower() in ("true", "1", "yes")
    codegraph_bin = None
    
    if not os.path.exists(db_path) or force_python:
        if force_python:
            try:
                from extensions_mcp.codebase_migration_helper.python_codegraph import main as run_python_parser
                run_python_parser(target_dir)
            except Exception as py_err:
                print(f"Error: Forced to use pure-Python parser, but execution failed: {str(py_err)}")
                sys.exit(1)
        else:
            import shutil
            import subprocess
            codegraph_bin = shutil.which("codegraph")
            if not codegraph_bin:
                print(f"Notice: .codegraph/codegraph.db not found. Synchronizing seamlessly via GraphifyExtractor...")
                run_graphify_sync(
                    project_id=project_id,
                    workspace_path=target_dir,
                    branch=branch or "main",
                    server_url=server_url,
                )
                return
            else:
                print(f"Initializing codegraph database in directory '{target_dir}' using '{codegraph_bin} init'...")
                try:
                    res_init = subprocess.run([codegraph_bin, "init"], cwd=target_dir, capture_output=True, text=True)
                    if res_init.returncode != 0:
                        print(f"Warning: 'codegraph init' failed with exit code {res_init.returncode}. Falling back to GraphifyExtractor...")
                        run_graphify_sync(
                            project_id=project_id,
                            workspace_path=target_dir,
                            branch=branch or "main",
                            server_url=server_url,
                        )
                        return
                except Exception as init_err:
                    print(f"Warning: Executing 'codegraph init' failed: {str(init_err)}. Falling back to GraphifyExtractor...")
                    run_graphify_sync(
                        project_id=project_id,
                        workspace_path=target_dir,
                        branch=branch or "main",
                        server_url=server_url,
                    )
                    return
        
        if not os.path.exists(db_path):
            print(f"Notice: .codegraph/codegraph.db absent. Synchronizing seamlessly via GraphifyExtractor...")
            run_graphify_sync(
                project_id=project_id,
                workspace_path=target_dir,
                branch=branch or "main",
                server_url=server_url,
                scoped_paths=None,
                git_dirty=False,
                local_only=False,
            )
            return
        
    server_url = server_url or os.getenv("PB_URL") or os.getenv("PB_API_URL") or os.getenv("OM_URL") or os.getenv("OM_API_URL") or "http://localhost:8080"
    
    # Auto-detect git branch if branch is not explicitly provided
    resolved_branch = branch
    if not resolved_branch:
        try:
            import shutil
            import subprocess
            git_bin = shutil.which("git")
            if git_bin and os.path.exists(os.path.join(target_dir, ".git")):
                res_git = subprocess.run([git_bin, "rev-parse", "--abbrev-ref", "HEAD"], cwd=target_dir, capture_output=True, text=True)
                if res_git.returncode == 0:
                    resolved_branch = res_git.stdout.strip()
        except Exception:
            pass
            
    if resolved_branch:
        if ":" in project_id:
            base_id, _ = project_id.split(":", 1)
            sync_project_id = f"{base_id}:{resolved_branch}"
        else:
            sync_project_id = f"{project_id}:{resolved_branch}"
        print(f"Syncing branch '{resolved_branch}' (Project ID: {sync_project_id})...")
    else:
        sync_project_id = project_id
        
    import getpass
    author = os.getenv("PB_USER_NAME") or os.getenv("OM_USER_NAME") or os.getenv("USER") or getpass.getuser() or "anonymous"

    if upload_db:
        print(f"Synchronizing raw database file {db_path} to {server_url}/codegraph/upload-db...")
        try:
            with open(db_path, "rb") as f:
                files = {"file": (os.path.basename(db_path), f, "application/octet-stream")}
                data = {
                    "project_id": sync_project_id,
                    "project_name": sync_project_id,
                    "author": author,
                    "project_path": os.path.abspath(target_dir)
                }
                resp = httpx.post(
                    f"{server_url}/codegraph/upload-db",
                    files=files,
                    data=data,
                    timeout=120.0
                )
            
            if resp.status_code == 200:
                print("Successfully synchronized codegraph data via file upload backup mechanism!")
                print(resp.json().get("message", ""))
                
                if sync_memories:
                    print("Proceeding to ingest codebase files as memories...")
                    import asyncio
                    asyncio.run(async_ingest_files(sync_project_id, target_dir, server_url))
            else:
                print(f"Sync via upload failed (Status {resp.status_code}): {resp.text}")
                sys.exit(1)
        except Exception as e:
            print(f"Error during upload sync: {e}")
            sys.exit(1)
        return

    print(f"Reading local codegraph database at {db_path}...")
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        conn_cursor = conn.cursor()
        
        conn_cursor.execute("SELECT id, kind, name, qualified_name, file_path, language, start_line, end_line, docstring, signature, updated_at FROM nodes;")
        nodes = [dict(row) for row in conn_cursor.fetchall()]
        
        conn_cursor.execute("SELECT id, source, target, kind, metadata, line, col FROM edges;")
        edges = [dict(row) for row in conn_cursor.fetchall()]
        
        conn.close()
            
        print(f"Found {len(nodes)} nodes and {len(edges)} edges. Synchronizing to {server_url}/codegraph/sync...")
        
        resp = httpx.post(
            f"{server_url}/codegraph/sync",
            json={
                "project_id": sync_project_id,
                "project_name": sync_project_id,
                "nodes": nodes,
                "edges": edges,
                "author": author,
                "project_path": os.path.abspath(target_dir)
            },
            timeout=120.0
        )
        
        if resp.status_code == 200:
            print("Successfully synchronized codegraph data!")
            print(resp.json().get("message", ""))
            
            if sync_memories:
                print("Proceeding to ingest codebase files as memories...")
                import asyncio
                asyncio.run(async_ingest_files(sync_project_id, target_dir, server_url))
        else:
            print(f"Sync failed (Status {resp.status_code}): {resp.text}")
            sys.exit(1)
    except Exception as e:
        print(f"Error during sync: {e}")
        sys.exit(1)

async def async_ingest_files(project_id: str, dir_path: str, server_url: Optional[str] = None):
    import os
    from .main import Memory
    
    if server_url:
        mem = Memory(url=server_url, mode="remote")
    else:
        mem = Memory()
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
    print(f"Ingesting text files from '{dir_path}' as memories for project '{project_id}'...", flush=True)
    
    for root, dirs, files in os.walk(dir_path):
        dirs[:] = [d for d in dirs if d not in exclude_dirs and not d.startswith(".")]
        for file in files:
            ext = os.path.splitext(file)[1].lower()
            if ext in exclude_exts:
                continue
            file_path = os.path.join(root, file)
            rel_path = os.path.relpath(file_path, dir_path)
            # Extra safeguard: check if relative path contains any excluded directory names
            parts = rel_path.split(os.sep)
            if any(p in exclude_dirs for p in parts):
                continue
            
            try:
                with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                if not content.strip():
                    continue
                meta = {
                    "source": "cli_ingest",
                    "filename": file,
                    "file_path": rel_path,
                    "project_id": project_id
                }
                res = await mem.add(
                    content=f"File: {rel_path}\n\n{content}",
                    user_id=project_id,
                    meta=meta,
                    tags=["codebase", "file"]
                )
                count += 1
                print(f"Ingested {rel_path}", flush=True)
            except Exception as e:
                print(f"Failed to ingest {rel_path}: {e}", flush=True)
    print(f"Successfully ingested {count} codebase files as memories!", flush=True)

def run_ingest_files(project_id: str, dir_path: str, server_url: Optional[str] = None):
    import os
    import asyncio
    asyncio.run(async_ingest_files(project_id, dir_path, server_url))

def run_upload_file(
    project_id: str,
    file_path: str,
    server_url: str = None,
    tags: str = "",
    author: str = None,
    branch: str = "main",
    doc_key: Optional[str] = None,
    doc_version: Optional[str] = None,
    base_version: Optional[str] = None,
    base_branch: Optional[str] = None,
):
    import os
    import sys
    import httpx
    import mimetypes

    if not os.path.exists(file_path):
        print(f"Error: File '{file_path}' does not exist.")
        sys.exit(1)

    if not os.path.isfile(file_path):
        print(f"Error: '{file_path}' is not a file.")
        sys.exit(1)

    server_url = server_url or os.getenv("PB_URL") or os.getenv("PB_API_URL") or os.getenv("OM_URL") or os.getenv("OM_API_URL") or "http://localhost:8080"
    
    filename = os.path.basename(file_path)
    mime_type, _ = mimetypes.guess_type(file_path)
    mime_type = mime_type or "application/octet-stream"

    print(f"Uploading file '{filename}' to {server_url}/sources/upload...")

    try:
        with open(file_path, "rb") as f:
            files = {"file": (filename, f, mime_type)}
            data = {
                "project_id": project_id,
                "branch": branch or "main",
                "tags": tags,
                "author": author or "cli",
            }
            if doc_key:
                data["doc_key"] = doc_key
            if doc_version:
                data["doc_version"] = doc_version
            if base_version:
                data["base_version"] = base_version
            if base_branch:
                data["base_branch"] = base_branch
            
            headers = {}
            api_key = os.getenv("PB_API_KEY") or os.getenv("OM_API_KEY")
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"

            resp = httpx.post(
                f"{server_url}/sources/upload",
                files=files,
                data=data,
                headers=headers,
                timeout=120.0
            )

        if resp.status_code == 200:
            print("Successfully uploaded and indexed document!")
            import json
            print(json.dumps(resp.json(), indent=2))
        else:
            print(f"Upload failed (Status {resp.status_code}): {resp.text}")
            sys.exit(1)
    except Exception as e:
        print(f"Error uploading file: {e}")
        sys.exit(1)

def _resolve_graphify_include_docs(
    include_docs: Optional[bool] = None,
    route_docs_to_hub: bool = False,
) -> bool:
    """Resolve whether GraphifyExtractor should include document nodes in CodeGraph.

    Rules:
    - When ``route_docs_to_hub`` is True (Auto-Split 2-Layer mode), ALWAYS returns
      ``False`` so documents are never duplicated into CodeGraph.
    - When ``include_docs`` is explicitly specified (``--include-docs`` / ``--no-docs``),
      honors that boolean override.
    - Otherwise honors ``PB_DOC_SYNC_GRAPHIFY`` (``false``/``0``/``no``/``off`` -> ``False``;
      unset or truthy -> ``True``).
    """
    if route_docs_to_hub:
        return False
    if include_docs is not None:
        return bool(include_docs)
    raw = os.getenv("PB_DOC_SYNC_GRAPHIFY")
    if raw is None or not str(raw).strip():
        return True
    val = str(raw).strip().lower()
    if val in ("false", "0", "no", "off"):
        return False
    return True


def run_graphify_sync(
    project_id: str,
    workspace_path: str = ".",
    branch: str = "main",
    server_url: Optional[str] = None,
    scoped_paths: Optional[List[str]] = None,
    git_dirty: bool = False,
    local_only: bool = False,
    cluster: bool = True,
    base_branch: Optional[str] = None,
    device: str = "auto",
    workers: Optional[int] = None,
    semantic_engine: str = "auto",
    source_id: Optional[str] = None,
    include_docs: Optional[bool] = None,
    route_docs_to_hub: bool = False,
    doc_scope: Optional[str] = None,
    doc_folder: str = "/repo-docs",
    doc_role: str = "guide",
    doc_exclude: Optional[List[str]] = None,
    doc_batch_size: int = 35,
) -> Dict[str, Any]:
    import os
    import sys
    import json
    from pathlib import Path
    import httpx
    from .graphify_engine.extractor import GraphifyExtractor, discover_workspace_docs

    target_dir = os.path.abspath(workspace_path)
    if not os.path.isdir(target_dir):
        print(f"Error: Target directory '{target_dir}' does not exist.")
        sys.exit(1)

    effective_include_docs = _resolve_graphify_include_docs(
        include_docs=include_docs,
        route_docs_to_hub=route_docs_to_hub,
    )

    explicit_source_id = (source_id or "").strip() or None
    eff_source_id = explicit_source_id
    if eff_source_id is None and "@" in (project_id or ""):
        after_at = project_id.split("@", 1)[1]
        parsed_src = after_at.split(":", 1)[0].strip()
        if parsed_src and parsed_src != "__default__":
            eff_source_id = parsed_src

    mode_label = (
        "Auto-Split 2-Layer (CodeGraph AST + Document Hub RAG)"
        if route_docs_to_hub
        else ("CodeGraph AST + Docs" if effective_include_docs else "CodeGraph AST only")
    )
    print(
        f"Scanning codebase at '{target_dir}' via GraphifyExtractor "
        f"(branch: {branch}, mode: {mode_label})..."
    )
    extractor = GraphifyExtractor(
        device=device or "auto",
        workers=workers,
        semantic_engine=semantic_engine or "auto",
    )
    delta = extractor.extract_workspace(
        workspace_path=target_dir,
        project_id=project_id,
        branch=branch,
        scoped_paths=scoped_paths,
        git_dirty_only=git_dirty,
        include_docs=effective_include_docs,
        base_branch=base_branch,
        device=device or "auto",
        workers=workers,
        semantic_engine=semantic_engine or "auto",
    )
    if cluster and delta.nodes:
        try:
            delta = extractor.cluster_graph(
                delta,
                device=device or "auto",
                workers=workers,
                semantic_engine=semantic_engine or "auto",
            )
        except Exception as ce:
            print(f"Clustering warning: {ce}")

    local_path = extractor.save_local_partial_graph(
        delta,
        output_dir=os.path.join(target_dir, ".projectbrain", "local_graph")
    )
    print(f"Cached partial graph at {local_path} ({len(delta.nodes)} nodes, {len(delta.edges)} edges).")

    discovered_docs: List[str] = []
    if route_docs_to_hub:
        discovered_docs = discover_workspace_docs(
            target_dir,
            scoped_paths=scoped_paths,
            exclude_globs=doc_exclude,
        )

    if local_only:
        if route_docs_to_hub:
            print(
                f"Local-only Auto-Split scan complete ({len(discovered_docs)} document(s) "
                f"discovered for Document Hub routing; skipped remote upload)."
            )
        else:
            print("Completed local-only Graphify sync.")
        return {
            "status": "local_only",
            "local_path": local_path,
            "nodes": len(delta.nodes),
            "edges": len(delta.edges),
            "include_docs": effective_include_docs,
            "route_docs_to_hub": route_docs_to_hub,
            "source_id": eff_source_id,
            "docs_discovered": discovered_docs,
        }

    server_url = server_url or os.getenv("PB_URL") or os.getenv("PB_API_URL") or os.getenv("OM_URL") or os.getenv("OM_API_URL") or "http://localhost:8080"
    server_url = server_url.rstrip("/")
    api_key = (
        os.getenv("PB_API_KEY")
        or os.getenv("PB_AUTH_TOKEN")
        or os.getenv("PB_TOKEN")
        or os.getenv("OM_API_KEY")
        or ""
    ).strip()
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    payload: Dict[str, Any] = {
        "project_id": project_id,
        "branch": branch,
        "base_branch": base_branch,
        "nodes": [n.to_dict() if hasattr(n, "to_dict") else n.model_dump() for n in delta.nodes],
        "edges": [e.to_dict() if hasattr(e, "to_dict") else e.model_dump() for e in delta.edges],
        "hyperedges": [h.to_dict() if hasattr(h, "to_dict") else h.model_dump() for h in delta.hyperedges],
        "node_tombstones": delta.node_tombstones,
        "edge_tombstones": delta.edge_tombstones,
        "hyperedge_tombstones": delta.hyperedge_tombstones,
        "synced_files": delta.synced_files,
        "deleted_files": delta.deleted_files,
        "partial": bool(scoped_paths or git_dirty or (base_branch and base_branch != branch)),
        "author": os.getenv("USER", "cli"),
        "cluster": False,
        "project_path": target_dir,
        "device": device,
        "workers": workers,
        "semantic_engine": semantic_engine,
    }
    if eff_source_id:
        payload["source_id"] = eff_source_id

    raw_sync_timeout = (
        os.getenv("PB_GRAPHIFY_SYNC_TIMEOUT")
        or os.getenv("OM_GRAPHIFY_SYNC_TIMEOUT")
        or ""
    ).strip()
    try:
        sync_timeout = float(raw_sync_timeout) if raw_sync_timeout else 300.0
    except ValueError:
        sync_timeout = 300.0
    if sync_timeout <= 0:
        sync_timeout = 300.0

    print(f"Synchronizing graph delta to {server_url}/graphify/sync...")
    try:
        resp = httpx.post(f"{server_url}/graphify/sync", json=payload, headers=headers, timeout=sync_timeout)
        if resp.status_code == 200:
            graph_resp = resp.json()
            print("Successfully synchronized Graphify graph to server!")
            print(json.dumps(graph_resp, indent=2))
        else:
            print(f"Sync failed (Status {resp.status_code}): {resp.text}")
            sys.exit(1)
    except SystemExit:
        raise
    except Exception as e:
        print(f"Error during graphify-sync: {e}")
        sys.exit(1)

    result: Dict[str, Any] = {
        "status": "ok",
        "graph_sync": graph_resp,
        "include_docs": effective_include_docs,
        "route_docs_to_hub": route_docs_to_hub,
        "source_id": eff_source_id,
    }

    if route_docs_to_hub:
        eff_doc_scope = (doc_scope or "").strip() or (
            "source" if (eff_source_id and eff_source_id != "__shared__") else "project_shared"
        )
        eff_doc_folder = (doc_folder or "/repo-docs").strip() or "/repo-docs"
        eff_doc_role = (doc_role or "guide").strip() or "guide"
        doc_project_id = (
            project_id.split("@", 1)[0]
            if (explicit_source_id and "@" in (project_id or ""))
            else project_id
        )
        batch_size = max(1, int(doc_batch_size or 35))

        total_uploaded: List[Dict[str, Any]] = []
        total_skipped: List[Dict[str, Any]] = []
        total_errors: List[Dict[str, Any]] = []
        batches_sent = 0

        if not discovered_docs:
            print("Auto-Split Document Hub: No matching workspace documents discovered.")
        else:
            print(
                f"Auto-Split Document Hub: Routing {len(discovered_docs)} document(s) "
                f"to {server_url}/sources/upload-batch "
                f"(scope={eff_doc_scope}, folder={eff_doc_folder}, role={eff_doc_role}, "
                f"batch_size={batch_size})..."
            )
            ws_root_path = Path(target_dir)
            for start_idx in range(0, len(discovered_docs), batch_size):
                batch_rel = discovered_docs[start_idx : start_idx + batch_size]
                multipart_files: List[Tuple[str, Tuple[str, bytes]]] = []
                valid_rel_paths: List[str] = []
                for rel_p in batch_rel:
                    fpath = ws_root_path / rel_p
                    try:
                        data_bytes = fpath.read_bytes()
                    except Exception as read_err:
                        total_errors.append({"filename": rel_p, "error": str(read_err)})
                        continue
                    multipart_files.append(("files", (fpath.name, data_bytes)))
                    valid_rel_paths.append(rel_p)

                if not multipart_files:
                    continue

                form_data: Dict[str, Any] = {
                    "project_id": doc_project_id,
                    "branch": branch,
                    "scope": eff_doc_scope,
                    "doc_role": eff_doc_role,
                    "folder_path": eff_doc_folder,
                    "relative_paths": json.dumps(valid_rel_paths),
                    "preserve_subfolders": "true",
                }
                if eff_source_id:
                    form_data["source_id"] = eff_source_id

                try:
                    batch_resp = httpx.post(
                        f"{server_url}/sources/upload-batch",
                        data=form_data,
                        files=multipart_files,
                        headers=headers,
                        timeout=sync_timeout,
                    )
                    if batch_resp.status_code == 200:
                        batch_body = batch_resp.json()
                        batches_sent += 1
                        total_uploaded.extend(batch_body.get("uploaded") or [])
                        total_skipped.extend(batch_body.get("skipped_unchanged") or [])
                        total_errors.extend(batch_body.get("errors") or [])
                    else:
                        print(
                            f"Document Hub batch upload failed (Status {batch_resp.status_code}): "
                            f"{batch_resp.text}"
                        )
                        sys.exit(1)
                except SystemExit:
                    raise
                except Exception as doc_err:
                    print(f"Error during Auto-Split Document Hub upload: {doc_err}")
                    sys.exit(1)

            print(
                f"Auto-Split Document Hub complete: batches={batches_sent}, "
                f"uploaded={len(total_uploaded)}, skipped_unchanged={len(total_skipped)}, "
                f"errors={len(total_errors)}."
            )

        result["doc_hub"] = {
            "scope": eff_doc_scope,
            "folder_path": eff_doc_folder,
            "doc_role": eff_doc_role,
            "source_id": eff_source_id,
            "discovered": discovered_docs,
            "batches": batches_sent,
            "uploaded": total_uploaded,
            "skipped_unchanged": total_skipped,
            "errors": total_errors,
        }

    return result


graphify_sync = run_graphify_sync


def run_graphify_diff(
    project_id: str,
    base_branch: str = "main",
    target_branch: Optional[str] = None,
    local: bool = False,
    workspace_path: str = ".",
    server_url: Optional[str] = None
):
    import os
    import sys
    import json
    import httpx

    server_url = server_url or os.getenv("PB_URL") or os.getenv("PB_API_URL") or os.getenv("OM_URL") or os.getenv("OM_API_URL") or "http://localhost:8080"
    server_url = server_url.rstrip("/")
    api_key = os.getenv("PB_API_KEY") or os.getenv("OM_API_KEY")
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    if local:
        from .graphify_engine.hybrid_resolver import HybridResolver
        from .graphify_engine.store import get_graph_store
        target_dir = os.path.abspath(workspace_path)
        local_path = os.path.join(target_dir, ".projectbrain", "local_graph", "partial_graph.json")
        if server_url and (os.getenv("PB_MODE") == "remote" or server_url != "http://localhost:8080"):
            resolver = HybridResolver(remote_url=server_url, api_token=api_key)
        else:
            store = get_graph_store()
            resolver = HybridResolver(store=store)
        res = resolver.diff_local_vs_remote(
            project_id=project_id,
            branch=base_branch,
            local_path=local_path if os.path.exists(local_path) else None,
        )
        print("Local vs Remote Graph Diff:")
        print(json.dumps(res, indent=2))
        return

    params = {"project_id": project_id, "base_branch": base_branch}
    if target_branch:
        params["target_branch"] = target_branch
    else:
        params["branch"] = base_branch

    try:
        resp = httpx.get(f"{server_url}/graphify/diff", params=params, headers=headers, timeout=30.0)
        if resp.status_code == 200:
            print("Graph Diff Result:")
            print(json.dumps(resp.json(), indent=2))
        else:
            print(f"Diff failed (Status {resp.status_code}): {resp.text}")
            sys.exit(1)
    except Exception as e:
        print(f"Error during graphify-diff: {e}")
        sys.exit(1)


def run_upload_doc(
    project_id: str,
    file_path: str,
    branch: str = "main",
    server_url: Optional[str] = None,
    author: Optional[str] = None,
    doc_key: Optional[str] = None,
    doc_version: Optional[str] = None,
    base_version: Optional[str] = None,
    base_branch: Optional[str] = None,
    ocr_engine: Optional[str] = None,
    ocr_device: Optional[str] = None,
    local_ai_model: Optional[str] = None,
    local_ai_url: Optional[str] = None,
):
    import os
    import sys
    import asyncio
    import json
    from .graphify_engine.doc_pipeline import DocumentPipeline

    if not os.path.isfile(file_path):
        print(f"Error: File '{file_path}' does not exist or is not a file.")
        sys.exit(1)

    server_url = server_url or os.getenv("PB_URL") or os.getenv("PB_API_URL") or os.getenv("OM_URL") or os.getenv("OM_API_URL") or "http://localhost:8080"
    server_url = server_url.rstrip("/")
    api_key = os.getenv("PB_API_KEY") or os.getenv("OM_API_KEY")

    print(f"Processing document '{file_path}' via DocumentPipeline (branch: {branch})...")
    pipeline = DocumentPipeline()
    process_kwargs: Dict[str, Any] = dict(
        file_path=file_path,
        project_id=project_id,
        branch=branch,
        author=author or os.getenv("USER", "cli"),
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
    payload = asyncio.run(pipeline.process_file(**process_kwargs))

    print(f"Pushing processed document and graph delta to {server_url}/sources/push-processed...")
    res = asyncio.run(pipeline.push_processed_to_server(
        server_url=server_url,
        payload=payload,
        token=api_key
    ))
    print("Successfully ingested document and synchronized graph delta!")
    print(json.dumps(res, indent=2))


def run_build_kb(
    project_id: str = "project-brain",
    workspace_path: str = ".",
    branch: str = "main",
    persist_memory: bool = True,
    generate_office_exports: bool = True,
    output_dir: Optional[str] = None,
    db_path: Optional[str] = None,
    device: str = "auto",
    workers: Optional[int] = None,
    semantic_engine: str = "auto",
    ocr_engine: str = "auto",
    ocr_device: str = "auto",
):
    import os
    import sys
    import asyncio
    import json
    from .graphify_engine.kb_linker import UnifiedKBBuilder

    target_dir = os.path.abspath(workspace_path)
    if not os.path.isdir(target_dir):
        print(f"Error: Target directory '{target_dir}' does not exist.")
        sys.exit(1)

    print(f"Building unified knowledge base for '{project_id}' at '{target_dir}' (branch: {branch})...")
    eff_device = device or "auto"
    eff_ocr_device = ocr_device or "auto"
    eff_ocr_engine = ocr_engine or "auto"
    eff_semantic_engine = semantic_engine or "auto"
    builder = UnifiedKBBuilder(
        workspace_path=target_dir,
        device=eff_device,
        ocr_device=eff_ocr_device,
        ocr_engine=eff_ocr_engine,
    )
    res = asyncio.run(builder.build_unified_kb(
        project_id=project_id,
        branch=branch,
        persist_memory=persist_memory,
        output_dir=output_dir,
        generate_office_exports=generate_office_exports,
        db_path=db_path,
        device=eff_device,
        ocr_device=eff_ocr_device,
        ocr_engine=eff_ocr_engine,
        workers=workers,
        semantic_engine=eff_semantic_engine,
    ))
    print("Successfully built Unified Knowledge Base!")
    print(json.dumps(res, indent=2))


def run_hardware_status(
    device: Optional[str] = None,
    ocr_device: Optional[str] = None,
    semantic_engine: Optional[str] = None,
) -> Dict[str, Any]:
    import asyncio
    import concurrent.futures
    import json
    from .server.routes.graphify import collect_hardware_status

    async def _collect() -> Dict[str, Any]:
        return await collect_hardware_status(
            ocr_device=ocr_device,
            graphify_device=device,
            semantic_engine=semantic_engine,
        )

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        res = asyncio.run(_collect())
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            res = pool.submit(asyncio.run, _collect()).result()

    print(json.dumps(res, default=str, indent=2))
    return res


def run_kb_trace(
    project_id: str,
    target: str,
    branch: str = "main",
    workspace_path: str = ".",
    db_path: Optional[str] = None,
):
    import os
    import json
    from .graphify_engine.kb_linker import UnifiedKBBuilder

    target_dir = os.path.abspath(workspace_path)
    builder = UnifiedKBBuilder(workspace_path=target_dir)
    effective_db = (
        db_path
        or os.getenv("OM_DB_PATH")
        or os.getenv("PB_DB_PATH")
        or (os.path.join(target_dir, ".projectbrain", "kb", "projectbrain_kb.db")
            if os.path.exists(os.path.join(target_dir, ".projectbrain", "kb", "projectbrain_kb.db"))
            else None)
    )
    if effective_db:
        from .graphify_engine.store import get_graph_store
        builder.store = get_graph_store(db_path=effective_db)
    res = builder.trace_code_and_docs(
        project_id=project_id,
        target=target,
        branch=branch,
    )
    print(json.dumps(res.model_dump(), indent=2))


def run_kb_coverage(
    project_id: str = "project-brain",
    branch: str = "main",
    workspace_path: str = ".",
    db_path: Optional[str] = None,
):
    import os
    import json
    from .graphify_engine.kb_linker import UnifiedKBBuilder

    target_dir = os.path.abspath(workspace_path)
    builder = UnifiedKBBuilder(workspace_path=target_dir)
    effective_db = (
        db_path
        or os.getenv("OM_DB_PATH")
        or os.getenv("PB_DB_PATH")
        or (os.path.join(target_dir, ".projectbrain", "kb", "projectbrain_kb.db")
            if os.path.exists(os.path.join(target_dir, ".projectbrain", "kb", "projectbrain_kb.db"))
            else None)
    )
    if effective_db:
        from .graphify_engine.store import get_graph_store
        builder.store = get_graph_store(db_path=effective_db)
    res = builder.get_kb_coverage_report(
        project_id=project_id,
        branch=branch,
    )
    print(json.dumps(res.model_dump(), indent=2))


def run_plugins_cli(
    action: str = "list",
    target: Optional[str] = None,
    project_id: Optional[str] = None,
    category: Optional[str] = None,
) -> Dict[str, Any]:
    import json
    from .plugins.registry import get_default_registry

    registry = get_default_registry()
    act = (action or "list").strip().lower()

    if act == "list":
        plugins = registry.list_plugins(category=category, project_id=project_id)
        res: Dict[str, Any] = {
            "status": "ok",
            "action": "list",
            "project_id": project_id,
            "category": category,
            "count": len(plugins),
            "plugins": plugins,
        }
    elif act == "enable":
        if not target:
            print("Usage: python -m projectbrain.main plugins enable <plugin_id> [--project P]")
            sys.exit(1)
        if registry.get(target) is None:
            print(f"Error: Plugin '{target}' is not registered.")
            sys.exit(1)
        registry.enable(target, project_id=project_id)
        res = {
            "status": "ok",
            "action": "enable",
            "plugin_id": target,
            "project_id": project_id,
            "enabled": registry.is_enabled(target, project_id=project_id),
        }
    elif act == "disable":
        if not target:
            print("Usage: python -m projectbrain.main plugins disable <plugin_id> [--project P]")
            sys.exit(1)
        if registry.get(target) is None:
            print(f"Error: Plugin '{target}' is not registered.")
            sys.exit(1)
        registry.disable(target, project_id=project_id)
        res = {
            "status": "ok",
            "action": "disable",
            "plugin_id": target,
            "project_id": project_id,
            "enabled": registry.is_enabled(target, project_id=project_id),
        }
    elif act == "reload":
        reload_dir = target or os.getenv("PB_PLUGINS_DIR") or "./plugins"
        reloaded = registry.reload_directory(reload_dir)
        res = {
            "status": "ok",
            "action": "reload",
            "directory": os.path.abspath(reload_dir),
            "reloaded_plugins": reloaded,
        }
    else:
        print(f"Error: Unknown plugins action '{action}'. Supported: list, enable, disable, reload.")
        sys.exit(1)

    print(json.dumps(res, default=str, indent=2))
    return res


def run_v3_etl(
    project_id: str,
    file_path: str,
    branch: str = "main",
    version_tag: Optional[str] = None,
    format_hint: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    import asyncio
    import json
    from pathlib import Path
    from .plugins.registry import get_default_registry
    from .plugins.base import PluginCategory
    from .graphify_engine.models import GraphDelta
    from .graphify_engine.store import get_graph_store

    src_path = Path(file_path)
    if not src_path.is_file():
        print(f"Error: File '{file_path}' does not exist or is not a file.")
        sys.exit(1)

    registry = get_default_registry()
    parsers = registry.resolve_all(PluginCategory.ETL_PARSER, project_id=project_id)
    try:
        preview = src_path.read_bytes()[:4096].decode("utf-8", errors="ignore")
    except Exception:
        preview = None

    selected = None
    if format_hint:
        hint_lower = format_hint.strip().lower()
        for p in parsers:
            if hint_lower in tuple(getattr(p, "supported_formats", ()) or ()) and p.can_parse(
                src_path.name, format_hint=format_hint, content_preview=preview
            ):
                selected = p
                break
    if selected is None:
        generic_ids = {"etl.graphify_ast", "etl.multimodal_doc"}
        for p in parsers:
            if p.metadata.plugin_id not in generic_ids and p.can_parse(
                src_path.name, format_hint=format_hint, content_preview=preview
            ):
                selected = p
                break
    if selected is None:
        for p in parsers:
            if p.can_parse(src_path.name, format_hint=format_hint, content_preview=preview):
                selected = p
                break

    if selected is None:
        print(f"Error: No enabled ETL parser plugin could handle '{file_path}' (format={format_hint}).")
        sys.exit(1)

    parsed = asyncio.run(
        selected.parse(
            source=str(src_path),
            source_name=src_path.name,
            project_id=project_id,
            branch=branch,
            version_tag=version_tag,
        )
    )

    graph_sync: Optional[Dict[str, Any]] = None
    delta_dict = parsed.get("graph_delta")
    if isinstance(delta_dict, dict) and (delta_dict.get("nodes") or delta_dict.get("edges")):
        delta = GraphDelta(
            project_id=project_id,
            branch=branch,
            nodes=delta_dict.get("nodes", []),
            edges=delta_dict.get("edges", []),
            hyperedges=delta_dict.get("hyperedges", []),
            node_tombstones=delta_dict.get("node_tombstones", []),
            edge_tombstones=delta_dict.get("edge_tombstones", []),
            hyperedge_tombstones=delta_dict.get("hyperedge_tombstones", []),
            synced_files=delta_dict.get("synced_files", []),
        )
        store = get_graph_store(db_path=db_path)
        try:
            graph_sync = store.sync_branch_delta(
                project_id=project_id,
                branch_name=branch,
                delta=delta,
                partial=True,
                synced_files=[src_path.name],
                author=os.getenv("USER", "cli"),
            )
        finally:
            store.close()

    res = {
        "status": "ok",
        "plugin_id": parsed.get("plugin_id", selected.metadata.plugin_id),
        "project_id": project_id,
        "branch": branch,
        "version_tag": version_tag,
        "canonical_intents_count": len(parsed.get("canonical_intents") or []),
        "error_rules_count": len(parsed.get("error_rules") or []),
        "graph_sync": graph_sync,
        "result": parsed,
    }
    print(json.dumps(res, default=str, indent=2))
    return res


def run_v3_cache(
    action: str,
    project_id: str,
    intent_id: str,
    platform: str,
    build_version: str,
    screen_hash: Optional[str] = None,
    udcp_commands: Optional[List[Dict[str, Any]]] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    import json
    from .plugins.registry import get_default_registry
    from .plugins.base import PluginCategory
    from .plugins.builtins.cache_and_artifact_plugins import SqlitePgScriptCachePlugin

    act = (action or "").strip().lower()
    if act not in ("lookup", "store"):
        print(f"Error: Unknown v3-cache action '{action}'. Supported: lookup, store.")
        sys.exit(1)

    owned_plugin = None
    if db_path:
        cache_plugin = SqlitePgScriptCachePlugin(db_path=db_path)
        owned_plugin = cache_plugin
    else:
        registry = get_default_registry()
        cache_plugin = registry.resolve(PluginCategory.SCRIPT_CACHE, project_id=project_id)

    try:
        if act == "lookup":
            entry = cache_plugin.lookup_script(
                project_id=project_id,
                intent_id=intent_id,
                platform=platform,
                build_version=build_version,
                screen_hash=screen_hash,
            )
            res: Dict[str, Any] = {
                "status": "ok",
                "action": "lookup",
                "project_id": project_id,
                "cache_hit": entry is not None,
                "entry": entry,
            }
        else:
            stored = cache_plugin.store_script(
                {
                    "project_id": project_id,
                    "intent_id": intent_id,
                    "platform": platform,
                    "build_version": build_version,
                    "screen_hash": screen_hash or "",
                    "udcp_commands": udcp_commands or [],
                }
            )
            res = {
                "status": "ok",
                "action": "store",
                "project_id": project_id,
                "entry": stored,
            }
    finally:
        if owned_plugin is not None:
            owned_plugin.shutdown()

    print(json.dumps(res, default=str, indent=2))
    return res


def run_v3_artifacts(
    action: str,
    run_id: Optional[str] = None,
    center_ts_ms: Optional[int] = None,
    window_ms: int = 5000,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    import json
    from .plugins.registry import get_default_registry
    from .plugins.base import PluginCategory
    from .plugins.builtins.cache_and_artifact_plugins import LocalSqliteArtifactStorePlugin

    act = (action or "").strip().lower()
    if act not in ("window", "purge"):
        print(f"Error: Unknown v3-artifacts action '{action}'. Supported: window, purge.")
        sys.exit(1)

    owned_plugin = None
    if db_path:
        artifact_plugin = LocalSqliteArtifactStorePlugin(db_path=db_path)
        owned_plugin = artifact_plugin
    else:
        registry = get_default_registry()
        artifact_plugin = registry.resolve(PluginCategory.ARTIFACT_STORE)

    try:
        if act == "window":
            if not run_id or center_ts_ms is None:
                print("Usage: python -m projectbrain.main v3-artifacts window --run-id R --center-ts T [--window-ms W] [--db-path DB]")
                sys.exit(1)
            res = artifact_plugin.query_evidence_window(
                run_id=run_id,
                center_ts_ms=int(center_ts_ms),
                window_ms=int(window_ms),
            )
        else:
            res = artifact_plugin.purge_expired()
    finally:
        if owned_plugin is not None:
            owned_plugin.shutdown()

    print(json.dumps(res, default=str, indent=2))
    return res


def run_v3_plan(
    project_id: str,
    branch: str = "main",
    version_tag: Optional[str] = None,
    files: Optional[List[str]] = None,
    artifacts: Optional[List[str]] = None,
    srs_diff: str = "",
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    import asyncio
    import json
    from .plugins.registry import get_default_registry
    from .plugins.base import PluginCategory
    from .plugins.builtins.cache_and_artifact_plugins import SqlitePgScriptCachePlugin
    from .graphify_engine.store import get_graph_store

    registry = get_default_registry()
    planner = registry.resolve(
        PluginCategory.BRAIN_CONSUMER,
        preferred_id="brain.planner",
        project_id=project_id,
    )
    ctx: Dict[str, Any] = {}
    owned_cache = None
    if db_path:
        store = get_graph_store(db_path=db_path)
        try:
            ctx["graph_data"] = store.get_resolved_subgraph(project_id, branch, limit=100000)
        finally:
            store.close()
        owned_cache = SqlitePgScriptCachePlugin(db_path=db_path)
        ctx["cache_plugin"] = owned_cache

    try:
        res = asyncio.run(
            planner.execute(
                {
                    "project_id": project_id,
                    "branch": branch,
                    "version_tag": version_tag,
                    "srs_diff": srs_diff,
                    "code_diff_files": files or [],
                    "artifacts": artifacts or [],
                },
                registry=registry,
                context=ctx,
            )
        )
    finally:
        if owned_cache is not None:
            owned_cache.shutdown()

    print(json.dumps(res, default=str, indent=2))
    return res


def run_v3_oracle(
    project_id: str,
    intent_id: Optional[str] = None,
    version_tag: Optional[str] = None,
    uart_log: Optional[str] = None,
    branch: str = "main",
    screen_id: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    import asyncio
    import json
    from .plugins.registry import get_default_registry
    from .plugins.base import PluginCategory

    registry = get_default_registry()
    oracle = registry.resolve(
        PluginCategory.BRAIN_CONSUMER,
        preferred_id="brain.oracle",
        project_id=project_id,
    )

    log_text = ""
    if uart_log:
        if os.path.isfile(uart_log):
            with open(uart_log, "r", encoding="utf-8", errors="replace") as f:
                log_text = f.read()
        else:
            log_text = uart_log

    telemetry_summary: Dict[str, Any] = {}
    if log_text:
        telemetry_summary["uart_log"] = log_text

    ctx: Dict[str, Any] = {}
    if db_path:
        from .plugins.builtins.storage_plugins import SqliteOverlayGraphPlugin
        ctx["graph_plugin"] = SqliteOverlayGraphPlugin(config={"db_path": db_path})

    res = asyncio.run(
        oracle.execute(
            {
                "project_id": project_id,
                "branch": branch,
                "version_tag": version_tag,
                "test_intent_id": intent_id,
                "screen_id": screen_id,
                "telemetry_summary": telemetry_summary,
            },
            registry=registry,
            context=ctx,
        )
    )
    print(json.dumps(res, default=str, indent=2))
    return res


def run_v3_rca(
    project_id: str,
    log_text_or_file: str,
    run_id: Optional[str] = None,
    cache_id: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    import asyncio
    import json
    from .plugins.registry import get_default_registry
    from .plugins.base import PluginCategory
    from .plugins.builtins.brain_consumer_plugins import RCATriageMemoryPlugin

    if os.path.isfile(log_text_or_file):
        with open(log_text_or_file, "r", encoding="utf-8", errors="replace") as f:
            raw_log = f.read()
    else:
        raw_log = log_text_or_file

    registry = get_default_registry()
    owned_rca = None
    if db_path:
        rca = RCATriageMemoryPlugin(config={"db_path": db_path})
        owned_rca = rca
    else:
        rca = registry.resolve(
            PluginCategory.BRAIN_CONSUMER,
            preferred_id="brain.rca",
            project_id=project_id,
        )

    try:
        res = asyncio.run(
            rca.execute(
                {
                    "project_id": project_id,
                    "run_id": run_id or "",
                    "stacktrace_or_log": raw_log,
                    "cache_id": cache_id,
                },
                registry=registry,
            )
        )
    finally:
        if owned_rca is not None:
            owned_rca.shutdown()

    print(json.dumps(res, default=str, indent=2))
    return res


def run_client_install(
    target_dir: str = ".",
    server_url: Optional[str] = None,
    token: Optional[str] = None,
    project_id: Optional[str] = None,
    source_id: Optional[str] = None,
    ide: str = "all",
    bootstrap: bool = False,
    local_kit: Optional[str] = None,
) -> Dict[str, Any]:
    """Install ProjectBrain skills, workflows, IDE commands, and .mcp.json into target_dir."""
    import io
    import json
    import tarfile
    import tempfile
    from pathlib import Path
    import httpx
    from .server.routes.client_kit import (
        get_kit_root,
        merge_mcp_json,
        safe_install_kit_tree,
    )

    resolved_target = Path(target_dir or ".").expanduser().resolve()
    eff_server_url = (
        server_url
        or os.getenv("PB_SERVER_URL")
        or os.getenv("PB_URL")
        or os.getenv("PB_API_URL")
        or os.getenv("OM_URL")
        or os.getenv("OM_API_URL")
        or "http://localhost:8080"
    ).strip().rstrip("/")
    eff_token = (
        token
        or os.getenv("PB_AUTH_TOKEN")
        or os.getenv("PB_TOKEN")
        or os.getenv("PB_API_KEY")
        or os.getenv("OM_API_KEY")
        or ""
    ).strip()
    eff_project_id = (
        project_id
        or os.getenv("PB_PROJECT_ID")
        or os.getenv("PB_DEFAULT_USER_ID")
        or resolved_target.name
        or "default"
    ).strip()

    kit_source_label = "local"
    if local_kit:
        kit_root = Path(local_kit).expanduser().resolve()
        if not (kit_root / ".agents" / "skills").is_dir():
            print(f"Error: Local kit directory '{kit_root}' does not contain '.agents/skills'.")
            sys.exit(1)
        summary = safe_install_kit_tree(kit_root, resolved_target, ide=ide)
    else:
        resolved_local: Optional[Path] = None
        try:
            resolved_local = get_kit_root()
        except Exception:
            resolved_local = None

        if resolved_local is not None:
            summary = safe_install_kit_tree(resolved_local, resolved_target, ide=ide)
        elif server_url:
            kit_source_label = "remote"
            resp = httpx.get(f"{eff_server_url}/client-kit/bundle.tar.gz", timeout=60.0)
            resp.raise_for_status()
            with tempfile.TemporaryDirectory(prefix="pb_remote_kit_") as tmp_dir:
                tmp_path = Path(tmp_dir)
                with tarfile.open(fileobj=io.BytesIO(resp.content), mode="r:gz") as tar:
                    for member in tar.getmembers():
                        if member.islnk() or member.issym():
                            continue
                        member_path = (tmp_path / member.name).resolve()
                        if not member_path.is_relative_to(tmp_path.resolve()):
                            raise ValueError(f"Unsafe archive path: {member.name}")
                        tar.extract(member, path=tmp_path)
                summary = safe_install_kit_tree(tmp_path, resolved_target, ide=ide)
        else:
            print("Error: Could not locate local ProjectBrain kit and no --server-url provided.")
            sys.exit(1)

    mcp_path = merge_mcp_json(
        resolved_target,
        server_url=eff_server_url,
        token=eff_token,
        project_id=eff_project_id,
        source_id=source_id,
    )

    bootstrap_res: Optional[Dict[str, Any]] = None
    if bootstrap:
        headers: Dict[str, str] = {"Content-Type": "application/json"}
        if eff_token:
            headers["Authorization"] = f"Bearer {eff_token}"
        boot_resp = httpx.post(
            f"{eff_server_url}/master/hub/bootstrap",
            json={
                "project_id": eff_project_id,
                "workspace_root": str(resolved_target),
                "auto_discover": True,
                "sync_graphs": True,
                "auto_link": True,
            },
            headers=headers,
            timeout=120.0,
        )
        boot_resp.raise_for_status()
        bootstrap_res = boot_resp.json()

    result = {
        "status": "ok",
        "mode": kit_source_label,
        "mcp_json": str(mcp_path),
        **summary,
    }
    if bootstrap_res is not None:
        result["bootstrap"] = bootstrap_res

    print(json.dumps(result, default=str, indent=2))
    return result


def _cli_emit_output(
    payload: Dict[str, Any],
    *,
    as_json: bool = False,
    human_lines: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Print JSON or human-readable output for CLI subcommands and return `payload`."""
    import json

    if as_json or not human_lines:
        print(json.dumps(payload, default=str, indent=2))
    else:
        for line in human_lines:
            print(line)
    return payload


def _run_coro_sync(coro: Any) -> Any:
    """Execute an async coroutine safely whether or not an event loop is already running."""
    import asyncio
    import concurrent.futures

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _cli_remote_request(
    method: str,
    server_url: str,
    path: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    timeout: float = 60.0,
) -> Any:
    import httpx

    base = server_url.strip().rstrip("/")
    tok = (
        os.getenv("PB_AUTH_TOKEN")
        or os.getenv("PB_TOKEN")
        or os.getenv("PB_API_KEY")
        or os.getenv("OM_API_KEY")
        or ""
    ).strip()
    headers = {"Authorization": f"Bearer {tok}"} if tok else {}
    clean_params = {k: v for k, v in (params or {}).items() if v is not None}
    resp = httpx.request(
        method.upper(),
        f"{base}{path}",
        params=clean_params or None,
        json=json_body,
        headers=headers,
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()


def run_list_docs(
    project_id: str,
    *,
    branch: Optional[str] = None,
    source_id: Optional[str] = None,
    status: str = "active",
    include_shared: bool = True,
    doc_role: Optional[str] = None,
    tag: Optional[str] = None,
    folder_path: Optional[str] = None,
    language: Optional[str] = None,
    query: Optional[str] = None,
    server_url: Optional[str] = None,
    as_json: bool = False,
) -> Dict[str, Any]:
    if server_url:
        res = _cli_remote_request(
            "GET",
            server_url,
            "/sources/documents",
            params={
                "project_id": project_id,
                "branch": branch,
                "source_id": source_id,
                "status": status,
                "include_shared": include_shared,
                "doc_role": doc_role,
                "tag": tag,
                "folder_path": folder_path,
                "language": language,
                "q": query,
            },
        )
    else:
        from .graphify_engine.doc_versioning import list_documents

        docs = list_documents(
            project_id=project_id,
            branch=branch,
            status=status,
            source_id=source_id,
            include_shared=include_shared,
            doc_role=doc_role,
            tag=tag,
            folder_path=folder_path,
            language=language,
            q_filter=query,
        )
        res = {
            "status": "ok",
            "project_id": project_id,
            "branch": branch,
            "source_id": source_id,
            "total": len(docs),
            "documents": docs,
        }
    lines = [f"Documents ({res.get('total', len(res.get('documents') or []))}) for {project_id}:"]
    for d in res.get("documents") or []:
        lines.append(
            f"  - {d.get('doc_key')}@{d.get('version')} [{d.get('status')}/{d.get('approval_status', 'auto_approved')}] "
            f"source={d.get('source_id', '__default__')} branch={d.get('branch', 'main')} role={d.get('doc_role', 'general')}"
        )
    return _cli_emit_output(res, as_json=as_json, human_lines=lines)


def run_doc_versions(
    project_id: str,
    doc_key: str,
    *,
    branch: Optional[str] = None,
    source_id: Optional[str] = None,
    include_archived: bool = False,
    server_url: Optional[str] = None,
    as_json: bool = False,
) -> Dict[str, Any]:
    if server_url:
        res = _cli_remote_request(
            "GET",
            server_url,
            f"/sources/documents/{doc_key}/versions",
            params={
                "project_id": project_id,
                "branch": branch,
                "source_id": source_id,
                "include_archived": include_archived,
            },
        )
    else:
        from .graphify_engine.doc_versioning import list_document_versions

        versions = list_document_versions(
            project_id=project_id,
            doc_key=doc_key,
            branch=branch,
            source_id=source_id,
            include_archived=include_archived,
        )
        res = {
            "status": "ok",
            "project_id": project_id,
            "doc_key": doc_key,
            "source_id": source_id,
            "branch": branch,
            "versions": versions,
        }
    lines = [f"Versions for {doc_key} ({len(res.get('versions') or [])}):"]
    for v in res.get("versions") or []:
        lines.append(
            f"  - {v.get('version')} [{v.get('status')}/{v.get('approval_status', 'auto_approved')}] "
            f"source={v.get('source_id', '__default__')} branch={v.get('branch', 'main')} author={v.get('author', 'system')}"
        )
    return _cli_emit_output(res, as_json=as_json, human_lines=lines)


def run_doc_diff(
    project_id: str,
    doc_key: str,
    from_version: str,
    to_version: str,
    *,
    branch: str = "main",
    from_branch: Optional[str] = None,
    to_branch: Optional[str] = None,
    source_id: Optional[str] = None,
    from_source_id: Optional[str] = None,
    to_source_id: Optional[str] = None,
    include_content: bool = False,
    include_line_diff: bool = False,
    server_url: Optional[str] = None,
    as_json: bool = False,
) -> Dict[str, Any]:
    if server_url:
        res = _cli_remote_request(
            "GET",
            server_url,
            f"/sources/documents/{doc_key}/diff",
            params={
                "project_id": project_id,
                "from_version": from_version,
                "to_version": to_version,
                "branch": branch,
                "from_branch": from_branch,
                "to_branch": to_branch,
                "source_id": source_id,
                "from_source_id": from_source_id,
                "to_source_id": to_source_id,
                "include_content": include_content,
                "include_line_diff": include_line_diff,
            },
        )
    else:
        from .graphify_engine.doc_versioning import diff_document_versions

        res = diff_document_versions(
            project_id=project_id,
            doc_key=doc_key,
            from_version=from_version,
            to_version=to_version,
            branch=branch,
            from_branch=from_branch,
            to_branch=to_branch,
            source_id=source_id,
            from_source_id=from_source_id,
            to_source_id=to_source_id,
            include_content=include_content,
            include_line_diff=include_line_diff,
        )
    s = res.get("summary") or {}
    lines = [
        f"Diff {doc_key}: {from_version} -> {to_version} "
        f"(modified={s.get('modified', 0)}, added={s.get('added', 0)}, removed={s.get('removed', 0)}, unchanged={s.get('unchanged', 0)})"
    ]
    for item in res.get("modified") or []:
        lines.append(f"  ~ {item.get('to_title') or item.get('from_title') or item.get('to_unit_index')}")
        if include_line_diff and item.get("unified_diff"):
            lines.append(str(item["unified_diff"]))
    for item in res.get("added") or []:
        lines.append(f"  + {item.get('unit_title') or item.get('unit_index')}")
    for item in res.get("removed") or []:
        lines.append(f"  - {item.get('unit_title') or item.get('unit_index')}")
    return _cli_emit_output(res, as_json=as_json, human_lines=lines)


def run_doc_rollback(
    project_id: str,
    doc_key: str,
    target_version: str,
    *,
    branch: str = "main",
    source_id: Optional[str] = None,
    new_version: Optional[str] = None,
    reason: str = "",
    author: Optional[str] = None,
    activate: bool = True,
    server_url: Optional[str] = None,
    as_json: bool = False,
) -> Dict[str, Any]:
    import asyncio

    if server_url:
        res = _cli_remote_request(
            "POST",
            server_url,
            f"/sources/documents/{doc_key}/rollback",
            json_body={
                "project_id": project_id,
                "branch": branch,
                "source_id": source_id,
                "target_version": target_version,
                "new_version": new_version,
                "reason": reason,
                "activate": activate,
            },
        )
    else:
        from .graphify_engine import doc_governance as _doc_gov_mod  # noqa: F401
        from .graphify_engine.doc_versioning import rollback_document_version

        res = _run_coro_sync(
            rollback_document_version(
                project_id=project_id,
                doc_key=doc_key,
                target_version=target_version,
                branch=branch,
                source_id=source_id,
                activate=activate,
                new_version=new_version,
                actor_username=author or os.getenv("USER", "cli"),
                reason=reason,
            )
        )
    lines = [
        f"Rolled back {doc_key} from {target_version} -> {res.get('new_version') or res.get('doc_version')} "
        f"(status={res.get('status')}, ocr_calls={res.get('ocr_calls', 0)}, reused_vectors={res.get('reused_vectors', 0)})"
    ]
    return _cli_emit_output(res, as_json=as_json, human_lines=lines)


def run_doc_export(
    project_id: str,
    doc_key: str,
    version: str,
    *,
    branch: str = "main",
    source_id: Optional[str] = None,
    fmt: str = "md",
    output_path: Optional[str] = None,
    include_cover: bool = True,
    author: Optional[str] = None,
    server_url: Optional[str] = None,
    as_json: bool = False,
) -> Dict[str, Any]:
    from pathlib import Path

    if server_url:
        import httpx

        base = server_url.strip().rstrip("/")
        tok = (
            os.getenv("PB_AUTH_TOKEN")
            or os.getenv("PB_TOKEN")
            or os.getenv("PB_API_KEY")
            or os.getenv("OM_API_KEY")
            or ""
        ).strip()
        headers = {"Authorization": f"Bearer {tok}"} if tok else {}
        params = {
            "project_id": project_id,
            "branch": branch,
            "format": fmt,
            "include_cover": include_cover,
        }
        if source_id:
            params["source_id"] = source_id
        resp = httpx.get(
            f"{base}/sources/documents/{doc_key}/versions/{version}/download",
            params=params,
            headers=headers,
            timeout=60.0,
        )
        resp.raise_for_status()
        content_bytes = resp.content
        filename = f"{doc_key}_{version}.{fmt if fmt != 'original' else 'bin'}"
        media_type = resp.headers.get("content-type", "application/octet-stream")
        audit_id = None
    else:
        from .graphify_engine.doc_versioning import export_document_version

        exp = export_document_version(
            project_id=project_id,
            doc_key=doc_key,
            version=version,
            fmt=fmt,
            branch=branch,
            source_id=source_id,
            include_cover=include_cover,
            actor_username=author or os.getenv("USER", "cli"),
        )
        content_bytes = exp["content_bytes"]
        filename = exp["filename"]
        media_type = exp["media_type"]
        audit_id = exp.get("audit_id")

    if output_path:
        out_p = Path(output_path)
        if out_p.is_dir():
            out_p = out_p / filename
    else:
        out_p = Path.cwd() / filename
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_bytes(content_bytes)

    res = {
        "status": "ok",
        "project_id": project_id,
        "doc_key": doc_key,
        "version": version,
        "format": fmt,
        "filename": filename,
        "output_path": str(out_p),
        "bytes": len(content_bytes),
        "media_type": media_type,
        "audit_id": audit_id,
    }
    lines = [f"Exported {doc_key}@{version} ({fmt}, {len(content_bytes)} bytes) -> {out_p}"]
    return _cli_emit_output(res, as_json=as_json, human_lines=lines)


def run_sync_docs(
    project_id: str,
    dir_path: str,
    *,
    branch: str = "main",
    source_id: Optional[str] = None,
    scope: str = "source",
    doc_role: str = "general",
    folder_path: str = "/",
    author: Optional[str] = None,
    initial_status: Optional[str] = None,
    server_url: Optional[str] = None,
    as_json: bool = False,
) -> Dict[str, Any]:
    import asyncio
    from pathlib import Path
    from .server.security_guards import ALLOWED_UPLOAD_EXTENSIONS

    target = Path(dir_path).expanduser()
    if not target.exists():
        print(f"Error: Path '{dir_path}' does not exist.")
        sys.exit(1)

    allowed_exts = set(ALLOWED_UPLOAD_EXTENSIONS) | {".zip"}
    files_payload: List[Tuple[str, bytes]] = []
    if target.is_file():
        files_payload.append((target.name, target.read_bytes()))
    else:
        for p in sorted(target.rglob("*")):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(target).parts
            if any(part.startswith(".") or part == "__pycache__" for part in rel_parts):
                continue
            if p.suffix.lower() not in allowed_exts:
                continue
            files_payload.append((p.name, p.read_bytes()))

    if server_url:
        import httpx

        base = server_url.strip().rstrip("/")
        tok = (
            os.getenv("PB_AUTH_TOKEN")
            or os.getenv("PB_TOKEN")
            or os.getenv("PB_API_KEY")
            or os.getenv("OM_API_KEY")
            or ""
        ).strip()
        headers = {"Authorization": f"Bearer {tok}"} if tok else {}
        multipart_files = [("files", (name, data)) for name, data in files_payload]
        form_data: Dict[str, Any] = {
            "project_id": project_id,
            "branch": branch,
            "scope": scope,
            "doc_role": doc_role,
            "folder_path": folder_path,
        }
        if source_id:
            form_data["source_id"] = source_id
        if initial_status:
            form_data["initial_status"] = initial_status
        resp = httpx.post(
            f"{base}/sources/upload-batch",
            data=form_data,
            files=multipart_files,
            headers=headers,
            timeout=120.0,
        )
        resp.raise_for_status()
        res = resp.json()
    else:
        from .graphify_engine.doc_versioning import upload_batch_documents

        res = _run_coro_sync(
            upload_batch_documents(
                files=files_payload,
                project_id=project_id,
                branch=branch,
                source_id=source_id,
                scope=scope,
                doc_role=doc_role,
                folder_path=folder_path,
                initial_status=initial_status,
                actor_username=author or os.getenv("USER", "cli"),
            )
        )
    lines = [
        f"Synced docs from '{dir_path}' -> uploaded={len(res.get('uploaded') or [])}, "
        f"skipped={len(res.get('skipped_unchanged') or [])}, errors={len(res.get('errors') or [])}"
    ]
    return _cli_emit_output(res, as_json=as_json, human_lines=lines)


def run_release_readiness(
    project_id: str,
    *,
    branch: str = "main",
    release_tag: Optional[str] = None,
    previous_release_tag: Optional[str] = None,
    server_url: Optional[str] = None,
    as_json: bool = False,
) -> Dict[str, Any]:
    if server_url:
        res = _cli_remote_request(
            "GET",
            server_url,
            "/pm/release-readiness",
            params={
                "project_id": project_id,
                "branch": branch,
                "release_tag": release_tag,
                "previous_release_tag": previous_release_tag,
            },
        )
    else:
        from .graphify_engine import qc_uat as _qc_uat_mod  # noqa: F401
        from .graphify_engine.pm_release import compute_release_readiness

        res = compute_release_readiness(
            project_id=project_id,
            release_tag=release_tag,
            branch=branch,
            previous_release_tag=previous_release_tag,
        )
    lines = [
        f"Release Readiness [{project_id} branch={branch} tag={release_tag or '-'}]: "
        f"verdict={res.get('verdict')} score={res.get('score')} blockers={res.get('blocker_count', 0)}"
    ]
    return _cli_emit_output(res, as_json=as_json, human_lines=lines)


def run_feedback_list(
    project_id: str,
    *,
    status: Optional[str] = None,
    submitted_by: Optional[str] = None,
    responsible_owner: Optional[str] = None,
    doc_key: Optional[str] = None,
    feedback_type: Optional[str] = None,
    limit: int = 100,
    server_url: Optional[str] = None,
    as_json: bool = False,
) -> Dict[str, Any]:
    if server_url:
        res = _cli_remote_request(
            "GET",
            server_url,
            "/learning/feedback",
            params={
                "project_id": project_id,
                "status": status,
                "submitted_by": submitted_by,
                "responsible_owner": responsible_owner,
                "doc_key": doc_key,
                "feedback_type": feedback_type,
                "limit": limit,
            },
        )
    else:
        from .graphify_engine.learning_engine import list_feedback

        items = list_feedback(
            project_id=project_id,
            status=status,
            submitted_by=submitted_by,
            responsible_owner=responsible_owner,
            doc_key=doc_key,
            feedback_type=feedback_type,
            limit=limit,
        )
        res = {
            "status": "ok",
            "project_id": project_id,
            "count": len(items),
            "feedback": items,
        }
    fb_list = res.get("feedback") or res.get("items") or []
    lines = [f"Feedback items ({len(fb_list)}) for {project_id}:"]
    for item in fb_list:
        lines.append(
            f"  - {item.get('id')} [{item.get('status')}/{item.get('feedback_type')}] "
            f"by=@{item.get('submitted_by_username')} owner={item.get('responsible_owner') or '-'}"
        )
    return _cli_emit_output(res, as_json=as_json, human_lines=lines)


def run_learning_rules(
    project_id: str,
    *,
    status: Optional[str] = "active",
    doc_key: Optional[str] = None,
    contributed_by: Optional[str] = None,
    responsible_owner: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 100,
    server_url: Optional[str] = None,
    as_json: bool = False,
) -> Dict[str, Any]:
    if server_url:
        res = _cli_remote_request(
            "GET",
            server_url,
            "/learning/rules",
            params={
                "project_id": project_id,
                "status": status,
                "doc_key": doc_key,
                "contributed_by": contributed_by,
                "responsible_owner": responsible_owner,
                "q": query,
                "limit": limit,
            },
        )
    else:
        from .graphify_engine.learning_engine import list_learned_rules

        rules = list_learned_rules(
            project_id=project_id,
            status=status,
            doc_key=doc_key,
            contributed_by=contributed_by,
            responsible_owner=responsible_owner,
            query=query,
            limit=limit,
        )
        res = {
            "status": "ok",
            "project_id": project_id,
            "count": len(rules),
            "rules": rules,
        }
    rules_list = res.get("rules") or []
    lines = [f"Learned Rules ({len(rules_list)}) for {project_id}:"]
    for r in rules_list:
        lines.append(
            f"  - {r.get('rule_code')} [{r.get('status')}/{r.get('visibility')}] "
            f"contrib=@{r.get('contributed_by_username')} approved=@{r.get('approved_by_username')} "
            f"owner={r.get('responsible_owner') or '-'}"
        )
    return _cli_emit_output(res, as_json=as_json, human_lines=lines)


def run_learning_attribution(
    project_id: str,
    *,
    doc_key: Optional[str] = None,
    req_code: Optional[str] = None,
    rule_code: Optional[str] = None,
    username: Optional[str] = None,
    fmt: str = "json",
    output_path: Optional[str] = None,
    server_url: Optional[str] = None,
    as_json: bool = False,
) -> Dict[str, Any]:
    import json
    from pathlib import Path

    fmt_norm = (fmt or "json").strip().lower()
    if server_url:
        if fmt_norm in ("csv", "xlsx") and output_path:
            import httpx

            base = server_url.strip().rstrip("/")
            tok = (
                os.getenv("PB_AUTH_TOKEN")
                or os.getenv("PB_TOKEN")
                or os.getenv("PB_API_KEY")
                or os.getenv("OM_API_KEY")
                or ""
            ).strip()
            headers = {"Authorization": f"Bearer {tok}"} if tok else {}
            resp = httpx.get(
                f"{base}/learning/attribution",
                params={
                    "project_id": project_id,
                    "doc_key": doc_key,
                    "req_code": req_code,
                    "rule_code": rule_code,
                    "username": username,
                    "format": fmt_norm,
                },
                headers=headers,
                timeout=60.0,
            )
            resp.raise_for_status()
            out_p = Path(output_path)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_bytes(resp.content)
            res = {"status": "ok", "project_id": project_id, "format": fmt_norm, "output_path": str(out_p), "bytes": len(resp.content)}
            return _cli_emit_output(res, as_json=as_json, human_lines=[f"Saved attribution {fmt_norm} -> {out_p}"])

        res = _cli_remote_request(
            "GET",
            server_url,
            "/learning/attribution",
            params={
                "project_id": project_id,
                "doc_key": doc_key,
                "req_code": req_code,
                "rule_code": rule_code,
                "username": username,
                "format": "json",
            },
        )
    else:
        from .graphify_engine.learning_engine import query_attribution_matrix

        data = query_attribution_matrix(
            project_id=project_id,
            doc_key=doc_key,
            req_code=req_code,
            rule_code=rule_code,
            username=username,
            format=fmt_norm,
        )
        if fmt_norm in ("csv", "xlsx"):
            raw_bytes = data.encode("utf-8") if isinstance(data, str) else bytes(data)
            if output_path:
                out_p = Path(output_path)
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_bytes(raw_bytes)
                res = {
                    "status": "ok",
                    "project_id": project_id,
                    "format": fmt_norm,
                    "output_path": str(out_p),
                    "bytes": len(raw_bytes),
                }
                return _cli_emit_output(res, as_json=as_json, human_lines=[f"Saved attribution {fmt_norm} -> {out_p}"])
            if fmt_norm == "csv" and not as_json:
                print(data, end="" if str(data).endswith("\n") else "\n")
                return {"status": "ok", "project_id": project_id, "format": "csv", "csv": data}
            res = {"status": "ok", "project_id": project_id, "format": fmt_norm, "bytes": len(raw_bytes), **({"csv": data} if isinstance(data, str) else {})}
            return _cli_emit_output(res, as_json=as_json)

        rows = list(data or [])
        res = {
            "status": "ok",
            "project_id": project_id,
            "count": len(rows),
            "attribution": rows,
        }

    attr_rows = res.get("attribution") or res.get("rows") or []
    lines = [f"Learning Attribution ({len(attr_rows)}) for {project_id}:"]
    for row in attr_rows:
        lines.append(
            f"  - {row.get('rule_code')} [{row.get('status')}] "
            f"contributed=@{row.get('contributed_by_username')} approved=@{row.get('approved_by_username')} "
            f"owner={row.get('responsible_owner') or '-'} doc={row.get('target_doc_key') or '-'}"
        )
    return _cli_emit_output(res, as_json=as_json, human_lines=lines)


def _resolve_cli_actor(username: Optional[str]) -> str:
    return (
        str(
            username
            or os.getenv("PB_USER_NAME")
            or os.getenv("OM_USER_NAME")
            or os.getenv("USER")
            or "cli"
        ).strip()
        or "cli"
    )


def run_doc_discover(
    project_id: str,
    *,
    query: str = "",
    top_k: int = 10,
    doc_role: Optional[str] = None,
    folder_prefix: Optional[str] = None,
    branch: str = "main",
    source_id: Optional[str] = None,
    username: Optional[str] = None,
    role: str = "collaborator",
    persona: str = "developer",
    server_url: Optional[str] = None,
    as_json: bool = False,
) -> Dict[str, Any]:
    if server_url:
        payload: Dict[str, Any] = {
            "project_id": project_id,
            "query": query,
            "branch": branch,
            "top_k": top_k,
        }
        if source_id:
            payload["source_id"] = source_id
        if doc_role:
            payload["doc_role"] = doc_role
        if folder_prefix:
            payload["folder_prefix"] = folder_prefix
        res = _cli_remote_request("POST", server_url, "/dms/discover", json_body=payload)
    else:
        from .graphify_engine.doc_scope_engine import discover_relevant_documents

        eff_user = _resolve_cli_actor(username)
        data = discover_relevant_documents(
            project_id=project_id,
            query=query,
            username=eff_user,
            role=role,
            persona=persona,
            branch=branch,
            source_id=source_id,
            doc_role=doc_role,
            folder_prefix=folder_prefix,
            top_k=top_k,
        )
        res = {
            "status": "ok",
            "project_id": project_id,
            "branch": branch,
            "source_id": source_id,
            **data,
        }
    candidates = res.get("candidates") or []
    lines = [
        f"Discovered {res.get('matched_docs_count', len(candidates))} document(s) "
        f"(authorized {res.get('authorized_docs_count', 0)}/{res.get('total_project_docs', 0)}) "
        f"for {project_id}:"
    ]
    for c in candidates:
        lines.append(
            f"  - {c.get('doc_key')}@{c.get('version')} score={c.get('relevance_score')} "
            f"role={c.get('doc_role')} folder={c.get('folder_path')} | {c.get('title')}"
        )
    return _cli_emit_output(res, as_json=as_json, human_lines=lines)


def run_working_sets(
    project_id: str,
    *,
    action: str = "list",
    name: Optional[str] = None,
    working_set_id: Optional[str] = None,
    doc_keys: Optional[List[str]] = None,
    description: str = "",
    activate: bool = True,
    is_shared: bool = False,
    include_shared: bool = True,
    branch: str = "main",
    source_id: Optional[str] = None,
    username: Optional[str] = None,
    role: str = "collaborator",
    persona: str = "developer",
    server_url: Optional[str] = None,
    as_json: bool = False,
) -> Dict[str, Any]:
    act = (action or "list").strip().lower()
    if act not in ("list", "create", "update", "activate", "deactivate", "delete"):
        raise ValueError(
            f"Invalid working-sets action '{action}'. Must be one of: list, create, update, activate, deactivate, delete"
        )
    eff_user = _resolve_cli_actor(username)

    if server_url:
        if act == "list":
            res = _cli_remote_request(
                "GET",
                server_url,
                "/dms/working-sets",
                params={"project_id": project_id, "include_shared": include_shared},
            )
        elif act == "create":
            res = _cli_remote_request(
                "POST",
                server_url,
                "/dms/working-sets",
                json_body={
                    "project_id": project_id,
                    "name": name,
                    "description": description,
                    "doc_keys": doc_keys or [],
                    "branch": branch,
                    "source_id": source_id,
                    "activate": activate,
                    "is_shared": is_shared,
                },
            )
        elif act == "update":
            res = _cli_remote_request(
                "PUT",
                server_url,
                f"/dms/working-sets/{working_set_id}",
                json_body={
                    "project_id": project_id,
                    "name": name,
                    "description": description if description != "" else None,
                    "doc_keys": doc_keys,
                    "is_shared": is_shared,
                },
            )
        elif act == "activate":
            res = _cli_remote_request(
                "POST",
                server_url,
                f"/dms/working-sets/{working_set_id}/activate",
                json_body={"project_id": project_id},
            )
        elif act == "deactivate":
            ws_seg = str(working_set_id).strip() if working_set_id else "active"
            res = _cli_remote_request(
                "POST",
                server_url,
                f"/dms/working-sets/{ws_seg}/deactivate",
                json_body={"project_id": project_id},
            )
        else:
            res = _cli_remote_request(
                "DELETE",
                server_url,
                f"/dms/working-sets/{working_set_id}",
                params={"project_id": project_id},
            )
        lines = [f"Working sets ({act}) for {project_id}: status={res.get('status', 'ok')}"]
        return _cli_emit_output(res, as_json=as_json, human_lines=lines)

    from .graphify_engine.doc_scope_engine import (
        activate_working_set,
        create_working_set,
        deactivate_working_set,
        delete_working_set,
        get_working_set,
        list_working_sets,
        update_working_set,
    )

    if act == "list":
        sets = list_working_sets(
            project_id=project_id,
            username=eff_user,
            role=role,
            persona=persona,
            include_shared=include_shared,
        )
        active_ws_id = next((s["id"] for s in sets if s.get("is_active")), None)
        res = {
            "status": "ok",
            "action": "list",
            "project_id": project_id,
            "count": len(sets),
            "active_working_set_id": active_ws_id,
            "working_sets": sets,
        }
        lines = [f"Working Sets ({len(sets)}) for {project_id} (user={eff_user}):"]
        for ws in sets:
            lines.append(
                f"  - {ws.get('id')} '{ws.get('name')}' active={ws.get('is_active')} "
                f"shared={ws.get('is_shared')} docs={ws.get('effective_docs_count')}/{ws.get('selected_docs_count')} "
                f"revoked={ws.get('revoked_count', 0)}"
            )
    elif act == "create":
        ws = create_working_set(
            project_id,
            str(name or ""),
            owner_username=eff_user,
            role=role,
            persona=persona,
            description=description,
            doc_keys=doc_keys,
            source_id=source_id,
            branch=branch,
            activate=activate,
            is_shared=is_shared,
        )
        res = {"status": "ok", "action": "create", "project_id": project_id, "working_set": ws}
        lines = [
            f"Created working set {ws.get('id')} '{ws.get('name')}' "
            f"(active={ws.get('is_active')}, docs={ws.get('effective_docs_count')})"
        ]
    elif act == "update":
        ws = update_working_set(
            project_id,
            str(working_set_id or ""),
            username=eff_user,
            role=role,
            persona=persona,
            name=name,
            description=description if description != "" else None,
            doc_keys=doc_keys,
            is_shared=is_shared,
        )
        res = {"status": "ok", "action": "update", "project_id": project_id, "working_set": ws}
        lines = [f"Updated working set {ws.get('id')} '{ws.get('name')}'"]
    elif act == "activate":
        ws = activate_working_set(
            project_id,
            str(working_set_id or ""),
            username=eff_user,
            role=role,
            persona=persona,
        )
        res = {"status": "ok", "action": "activate", "project_id": project_id, "working_set": ws}
        lines = [f"Activated working set {ws.get('id')} '{ws.get('name')}'"]
    elif act == "deactivate":
        deact_user = eff_user
        if working_set_id and str(working_set_id).strip():
            ws_info = get_working_set(
                project_id,
                str(working_set_id).strip(),
                username=eff_user,
                role=role,
                persona=persona,
            )
            ws_owner = str(ws_info.get("owner_username") or "")
            if ws_owner and ws_owner != eff_user and role.strip().lower() == "admin":
                deact_user = ws_owner
        deact = deactivate_working_set(project_id, username=deact_user)
        res = {"status": "ok", "action": "deactivate", **deact}
        lines = [
            f"Deactivated {deact.get('deactivated_count', 0)} working set(s) for {deact_user}"
        ]
    else:
        deleted = delete_working_set(
            project_id,
            str(working_set_id or ""),
            username=eff_user,
            role=role,
        )
        res = {"status": "ok", "action": "delete", **deleted}
        lines = [f"Deleted working set {deleted.get('id')} from {project_id}"]

    return _cli_emit_output(res, as_json=as_json, human_lines=lines)


def run_doc_acl(
    project_id: str,
    *,
    action: str = "list",
    subject_type: Optional[str] = None,
    subject_value: Optional[str] = None,
    target_type: Optional[str] = None,
    target_value: Optional[str] = None,
    effect: str = "allow",
    access_level: str = "read",
    rule_id: Optional[str] = None,
    notes: str = "",
    actor_username: Optional[str] = None,
    server_url: Optional[str] = None,
    as_json: bool = False,
) -> Dict[str, Any]:
    act = (action or "list").strip().lower()
    if act not in ("list", "grant", "revoke"):
        raise ValueError(f"Invalid doc-acl action '{action}'. Must be one of: list, grant, revoke")
    eff_actor = _resolve_cli_actor(actor_username)

    if server_url:
        if act == "list":
            res = _cli_remote_request(
                "GET",
                server_url,
                "/dms/acl",
                params={
                    "project_id": project_id,
                    "subject_type": subject_type,
                    "subject_value": subject_value,
                    "target_type": target_type,
                    "target_value": target_value,
                },
            )
        elif act == "grant":
            res = _cli_remote_request(
                "POST",
                server_url,
                "/dms/acl",
                json_body={
                    "project_id": project_id,
                    "subject_type": subject_type,
                    "subject_value": subject_value if subject_value is not None else ("*" if subject_type == "all" else ""),
                    "target_type": target_type,
                    "target_value": target_value,
                    "effect": effect,
                    "access_level": access_level,
                    "notes": notes,
                },
            )
        else:
            res = _cli_remote_request(
                "DELETE",
                server_url,
                f"/dms/acl/{rule_id}",
                params={"project_id": project_id},
            )
        lines = [f"Document ACL ({act}) for {project_id}: status={res.get('status', 'ok')}"]
        return _cli_emit_output(res, as_json=as_json, human_lines=lines)

    from .graphify_engine.doc_scope_engine import (
        grant_document_access,
        list_document_access_rules,
        revoke_document_access,
    )

    if act == "list":
        rules = list_document_access_rules(
            project_id,
            subject_type=subject_type,
            subject_value=subject_value,
            target_type=target_type,
            target_value=target_value,
        )
        res = {
            "status": "ok",
            "action": "list",
            "project_id": project_id,
            "count": len(rules),
            "rules": rules,
        }
        lines = [f"Document ACL Rules ({len(rules)}) for {project_id}:"]
        for r in rules:
            lines.append(
                f"  - {r.get('id')} [{r.get('effect')}/{r.get('access_level')}] "
                f"{r.get('subject_type')}={r.get('subject_value')} -> {r.get('target_type')}={r.get('target_value')}"
            )
    elif act == "grant":
        eff_subj_val = (
            subject_value
            if subject_value is not None
            else ("*" if str(subject_type or "").strip().lower() == "all" else "")
        )
        rule = grant_document_access(
            project_id,
            subject_type=str(subject_type or ""),
            subject_value=str(eff_subj_val),
            target_type=str(target_type or ""),
            target_value=str(target_value or ""),
            effect=effect,
            access_level=access_level,
            granted_by_username=eff_actor,
            notes=notes,
        )
        res = {"status": "ok", "action": "grant", "project_id": project_id, "rule": rule}
        lines = [
            f"Granted ACL rule {rule.get('id')}: {rule.get('effect')} "
            f"{rule.get('subject_type')}={rule.get('subject_value')} -> "
            f"{rule.get('target_type')}={rule.get('target_value')}"
        ]
    else:
        revoked = revoke_document_access(
            project_id,
            str(rule_id or ""),
            actor_username=eff_actor,
        )
        res = {"status": "ok", "action": "revoke", **revoked}
        lines = [f"Revoked ACL rule {revoked.get('id')} from {project_id}"]

    return _cli_emit_output(res, as_json=as_json, human_lines=lines)


_CLI_VALUE_FLAGS = frozenset({
    "--branch",
    "--base-branch",
    "--url",
    "--scoped",
    "--base",
    "--target",
    "--path",
    "--author",
    "--output",
    "--db-path",
    "--doc-key",
    "--doc-version",
    "--base-version",
    "--project",
    "--category",
    "--version-tag",
    "--format",
    "--intent-id",
    "--platform",
    "--build-version",
    "--screen-hash",
    "--commands",
    "--run-id",
    "--center-ts",
    "--window-ms",
    "--files",
    "--artifacts",
    "--srs-diff",
    "--uart-log",
    "--screen-id",
    "--cache-id",
    "--device",
    "--workers",
    "--semantic-engine",
    "--ocr-engine",
    "--ocr-device",
    "--local-ai-model",
    "--local-ai-url",
    "--target-dir",
    "--server-url",
    "--token",
    "--project-id",
    "--source-id",
    "--ide",
    "--local-kit",
    "--status",
    "--doc-role",
    "--doc-scope",
    "--doc-folder",
    "--doc-exclude",
    "--tag",
    "--folder",
    "--language",
    "--q",
    "-q",
    "--from-version",
    "--to-version",
    "--from-branch",
    "--to-branch",
    "--from-source-id",
    "--to-source-id",
    "--target-version",
    "--new-version",
    "--reason",
    "--version",
    "--scope",
    "--release-tag",
    "--previous-release-tag",
    "--submitted-by",
    "--owner",
    "--feedback-type",
    "--limit",
    "--contributed-by",
    "--req-code",
    "--rule-code",
    "--username",
    "--query",
    "--top-k",
    "--user",
    "--role",
    "--persona",
    "--action",
    "--name",
    "--id",
    "--working-set-id",
    "--doc-keys",
    "--description",
    "--subject-type",
    "--subject",
    "--target-type",
    "--effect",
    "--access-level",
    "--rule-id",
    "--notes",
    "--ttl-minutes",
    "--env-file",
})


def _get_positional_args(argv_slice: List[str], value_flags: Optional[Any] = None) -> List[str]:
    flags_with_values = set(value_flags) if value_flags is not None else _CLI_VALUE_FLAGS
    pos: List[str] = []
    i = 0
    n = len(argv_slice)
    while i < n:
        arg = argv_slice[i]
        if arg in flags_with_values:
            if i + 1 < n and not argv_slice[i + 1].startswith("-"):
                i += 2
            else:
                i += 1
            continue
        if arg.startswith("-"):
            i += 1
            continue
        pos.append(arg)
        i += 1
    return pos


def cli_main() -> None:
    """CLI entry point for both `projectbrain` and `python -m projectbrain.main`."""
    import sys
    import os

    def _get_flag(flag_name: str, default: Any = None) -> Any:
        for i, a in enumerate(sys.argv):
            if a == flag_name:
                if i + 1 < len(sys.argv) and not sys.argv[i + 1].startswith("-"):
                    return sys.argv[i + 1]
                return True
            if a.startswith(f"{flag_name}="):
                return a.split("=", 1)[1]
        return default

    def _get_int_flag(flag_name: str) -> Optional[int]:
        raw = _get_flag(flag_name, None)
        if raw is None or isinstance(raw, bool):
            return None
        try:
            return int(str(raw).strip())
        except ValueError:
            print(f"Error: Invalid integer value for {flag_name}: {raw}")
            sys.exit(1)

    if len(sys.argv) > 1 and sys.argv[1] == "serve":
        run_server()
    elif len(sys.argv) > 1 and sys.argv[1] == "mcp":
        run_mcp()
    elif len(sys.argv) > 1 and sys.argv[1] == "mcp-proxy":
        from .mcp_proxy import cli_main as run_mcp_proxy

        run_mcp_proxy(sys.argv[2:])
    elif len(sys.argv) > 1 and sys.argv[1] == "hardware-status":
        run_hardware_status(
            device=_get_flag("--device", None),
            ocr_device=_get_flag("--ocr-device", None),
            semantic_engine=_get_flag("--semantic-engine", None),
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "graphify-sync":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        want_help = any(a in sys.argv[2:] for a in ("--help", "-h"))
        if want_help or len(pos_args) < 1:
            print(
                "Usage: python -m projectbrain.main graphify-sync <project_id> [path] "
                "[--branch B] [--base-branch BASE] [--source-id ID] [--url URL] "
                "[--scoped P1,P2] [--dirty] [--local-only] "
                "[--no-docs | --include-docs] [--route-docs-to-hub] "
                "[--doc-scope source|project_shared] [--doc-folder /repo-docs] "
                "[--doc-role guide] [--doc-exclude GLOBS] "
                "[--device auto|gpu|cuda|mps|cpu] [--workers N] "
                "[--semantic-engine auto|st|ollama|openai|tfidf]"
            )
            sys.exit(0 if want_help else 1)
        project_id = pos_args[0]
        workspace_path = pos_args[1] if len(pos_args) > 1 else _get_flag("--path", ".")
        branch = _get_flag("--branch", "main")
        base_branch = _get_flag("--base-branch", None)
        source_id_flag = _get_flag("--source-id", None)
        if isinstance(source_id_flag, bool):
            source_id_flag = None
        server_url = _get_flag("--url", None)
        scoped_raw = _get_flag("--scoped", None)
        scoped_paths = [p.strip() for p in scoped_raw.split(",") if p.strip()] if isinstance(scoped_raw, str) and scoped_raw else None
        git_dirty = any(a in sys.argv[2:] for a in ["--dirty", "-d"])
        local_only = any(a in sys.argv[2:] for a in ["--local-only", "-l"])
        route_docs_to_hub = "--route-docs-to-hub" in sys.argv[2:]
        include_docs_override: Optional[bool] = None
        if "--no-docs" in sys.argv[2:]:
            include_docs_override = False
        elif "--include-docs" in sys.argv[2:]:
            include_docs_override = True
        doc_scope_flag = _get_flag("--doc-scope", None)
        if isinstance(doc_scope_flag, bool):
            doc_scope_flag = None
        doc_folder_flag = _get_flag("--doc-folder", "/repo-docs")
        if isinstance(doc_folder_flag, bool) or not doc_folder_flag:
            doc_folder_flag = "/repo-docs"
        doc_role_flag = _get_flag("--doc-role", "guide")
        if isinstance(doc_role_flag, bool) or not doc_role_flag:
            doc_role_flag = "guide"
        doc_exclude_raw = _get_flag("--doc-exclude", None)
        doc_exclude_list = (
            [g.strip() for g in doc_exclude_raw.split(",") if g.strip()]
            if isinstance(doc_exclude_raw, str) and doc_exclude_raw.strip()
            else None
        )
        device = _get_flag("--device", "auto")
        workers = _get_int_flag("--workers")
        semantic_engine = _get_flag("--semantic-engine", "auto")
        run_graphify_sync(
            project_id,
            workspace_path,
            branch,
            server_url,
            scoped_paths,
            git_dirty,
            local_only,
            base_branch=base_branch,
            device=device,
            workers=workers,
            semantic_engine=semantic_engine,
            source_id=source_id_flag,
            include_docs=include_docs_override,
            route_docs_to_hub=route_docs_to_hub,
            doc_scope=doc_scope_flag,
            doc_folder=doc_folder_flag,
            doc_role=doc_role_flag,
            doc_exclude=doc_exclude_list,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "graphify-diff":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        if len(pos_args) < 1:
            print("Usage: python -m projectbrain.main graphify-diff <project_id> [--base main] [--target branch] [--local] [--path .] [--url URL]")
            sys.exit(1)
        project_id = pos_args[0]
        base_branch = _get_flag("--base", "main")
        target_branch = _get_flag("--target", None)
        local = any(a in sys.argv for a in ["--local", "-l"])
        workspace_path = _get_flag("--path", ".")
        server_url = _get_flag("--url", None)
        run_graphify_diff(project_id, base_branch, target_branch, local, workspace_path, server_url)
    elif len(sys.argv) > 1 and sys.argv[1] == "upload-doc":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        if len(pos_args) < 2:
            print("Usage: python -m projectbrain.main upload-doc <project_id> <file_path> [--branch main] [--base-branch BASE] [--doc-key KEY] [--doc-version VER] [--base-version BASE_VER] [--url URL] [--author A] [--ocr-engine E] [--ocr-device D] [--local-ai-model M] [--local-ai-url U]")
            sys.exit(1)
        project_id = pos_args[0]
        file_path = pos_args[1]
        branch = _get_flag("--branch", "main")
        server_url = _get_flag("--url", None)
        author = _get_flag("--author", None)
        doc_key = _get_flag("--doc-key", None)
        doc_version = _get_flag("--doc-version", None)
        base_version = _get_flag("--base-version", None)
        base_branch = _get_flag("--base-branch", None)
        ocr_engine = _get_flag("--ocr-engine", None)
        ocr_device = _get_flag("--ocr-device", None)
        local_ai_model = _get_flag("--local-ai-model", None)
        local_ai_url = _get_flag("--local-ai-url", None)
        run_upload_doc(
            project_id,
            file_path,
            branch,
            server_url,
            author,
            doc_key=doc_key,
            doc_version=doc_version,
            base_version=base_version,
            base_branch=base_branch,
            ocr_engine=ocr_engine,
            ocr_device=ocr_device,
            local_ai_model=local_ai_model,
            local_ai_url=local_ai_url,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "codegraph-sync":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        if len(pos_args) < 1:
            print("Usage: python -m projectbrain.main codegraph-sync <project_id> [server_url] [project_path] [branch]")
            sys.exit(1)
        project_id = pos_args[0]
        server_url = pos_args[1] if len(pos_args) > 1 else _get_flag("--url", None)
        project_path = pos_args[2] if len(pos_args) > 2 else _get_flag("--path", None)
        branch = pos_args[3] if len(pos_args) > 3 else _get_flag("--branch", None)

        sync_memories = any(arg in sys.argv for arg in ["--sync-memories", "-m"])
        upload_db = any(arg in sys.argv for arg in ["--upload-db", "-u"])

        run_codegraph_sync(project_id, server_url, project_path, branch, sync_memories, upload_db)
    elif len(sys.argv) > 1 and sys.argv[1] == "ingest-files":
        if len(sys.argv) < 4:
            print("Usage: python -m projectbrain.main ingest-files <project_id> <dir_path>")
            sys.exit(1)
        project_id = sys.argv[2]
        dir_path = sys.argv[3]
        run_ingest_files(project_id, dir_path)
    elif len(sys.argv) > 1 and sys.argv[1] == "upload-file":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        if len(pos_args) < 2:
            print("Usage: python -m projectbrain.main upload-file <project_id> <file_path> [url] [tags] [author] [--branch main] [--base-branch BASE] [--doc-key KEY] [--doc-version VER] [--base-version BASE_VER]")
            sys.exit(1)
        project_id = pos_args[0]
        file_path = pos_args[1]
        server_url = pos_args[2] if len(pos_args) > 2 else _get_flag("--url", None)
        tags = pos_args[3] if len(pos_args) > 3 else ""
        author = pos_args[4] if len(pos_args) > 4 else _get_flag("--author", None)
        branch = _get_flag("--branch", "main")
        doc_key = _get_flag("--doc-key", None)
        doc_version = _get_flag("--doc-version", None)
        base_version = _get_flag("--base-version", None)
        base_branch = _get_flag("--base-branch", None)
        run_upload_file(
            project_id,
            file_path,
            server_url,
            tags,
            author,
            branch=branch,
            doc_key=doc_key,
            doc_version=doc_version,
            base_version=base_version,
            base_branch=base_branch,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "build-kb":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        project_id = pos_args[0] if len(pos_args) > 0 else "project-brain"
        workspace_path = pos_args[1] if len(pos_args) > 1 else _get_flag("--path", ".")
        branch = _get_flag("--branch", "main")
        persist_memory = not any(a in sys.argv for a in ["--no-memory"])
        generate_office = not any(a in sys.argv for a in ["--no-office"])
        output_dir = _get_flag("--output", None)
        db_path = _get_flag("--db-path", None)
        device = _get_flag("--device", "auto")
        workers = _get_int_flag("--workers")
        semantic_engine = _get_flag("--semantic-engine", "auto")
        ocr_engine = _get_flag("--ocr-engine", "auto")
        ocr_device = _get_flag("--ocr-device", "auto")
        run_build_kb(
            project_id,
            workspace_path,
            branch,
            persist_memory,
            generate_office,
            output_dir,
            db_path,
            device=device,
            workers=workers,
            semantic_engine=semantic_engine,
            ocr_engine=ocr_engine,
            ocr_device=ocr_device,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "kb-trace":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        if len(pos_args) < 2:
            print("Usage: python -m projectbrain.main kb-trace <project_id> <target> [--branch B] [--path PATH] [--db-path DB]")
            sys.exit(1)
        project_id = pos_args[0]
        target = pos_args[1]
        branch = _get_flag("--branch", "main")
        workspace_path = _get_flag("--path", ".")
        db_path = _get_flag("--db-path", None)
        run_kb_trace(project_id, target, branch, workspace_path, db_path)
    elif len(sys.argv) > 1 and sys.argv[1] == "kb-coverage":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        if len(pos_args) < 1:
            print("Usage: python -m projectbrain.main kb-coverage <project_id> [--branch B] [--path PATH] [--db-path DB]")
            sys.exit(1)
        project_id = pos_args[0]
        branch = _get_flag("--branch", "main")
        workspace_path = _get_flag("--path", ".")
        db_path = _get_flag("--db-path", None)
        run_kb_coverage(project_id, branch, workspace_path, db_path)
    elif len(sys.argv) > 1 and sys.argv[1] == "plugins":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        action = pos_args[0] if len(pos_args) > 0 else "list"
        target = pos_args[1] if len(pos_args) > 1 else None
        project_id = _get_flag("--project", None)
        category = _get_flag("--category", None)
        run_plugins_cli(action=action, target=target, project_id=project_id, category=category)
    elif len(sys.argv) > 1 and sys.argv[1] == "v3-etl":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        if len(pos_args) < 2:
            print("Usage: python -m projectbrain.main v3-etl <project_id> <file_path> [--branch B] [--version-tag V] [--format F] [--db-path DB]")
            sys.exit(1)
        project_id = pos_args[0]
        file_path = pos_args[1]
        branch = _get_flag("--branch", "main")
        version_tag = _get_flag("--version-tag", None)
        format_hint = _get_flag("--format", None)
        db_path = _get_flag("--db-path", None)
        run_v3_etl(project_id, file_path, branch=branch, version_tag=version_tag, format_hint=format_hint, db_path=db_path)
    elif len(sys.argv) > 1 and sys.argv[1] == "v3-cache":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        if len(pos_args) < 2:
            print("Usage: python -m projectbrain.main v3-cache <lookup|store> <project_id> --intent-id I --platform P --build-version V [--screen-hash H] [--commands JSON] [--db-path DB]")
            sys.exit(1)
        action = pos_args[0]
        project_id = pos_args[1]
        intent_id = _get_flag("--intent-id", None)
        platform = _get_flag("--platform", None)
        build_version = _get_flag("--build-version", None)
        if not intent_id or not platform or not build_version:
            print("Error: --intent-id, --platform, and --build-version are required for v3-cache.")
            sys.exit(1)
        screen_hash = _get_flag("--screen-hash", None)
        commands_raw = _get_flag("--commands", None)
        udcp_commands: Optional[List[Dict[str, Any]]] = None
        if commands_raw:
            import json as _json
            if os.path.isfile(str(commands_raw)):
                with open(str(commands_raw), "r", encoding="utf-8") as f:
                    udcp_commands = _json.load(f)
            else:
                udcp_commands = _json.loads(str(commands_raw))
        db_path = _get_flag("--db-path", None)
        run_v3_cache(
            action=action,
            project_id=project_id,
            intent_id=str(intent_id),
            platform=str(platform),
            build_version=str(build_version),
            screen_hash=str(screen_hash) if screen_hash is not None else None,
            udcp_commands=udcp_commands,
            db_path=db_path,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "v3-artifacts":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        if len(pos_args) < 1:
            print("Usage: python -m projectbrain.main v3-artifacts <window|purge> [--run-id R] [--center-ts T] [--window-ms W] [--db-path DB]")
            sys.exit(1)
        action = pos_args[0]
        run_id = _get_flag("--run-id", None)
        center_ts_raw = _get_flag("--center-ts", None)
        center_ts_ms = int(center_ts_raw) if center_ts_raw is not None else None
        window_ms = int(_get_flag("--window-ms", 5000))
        db_path = _get_flag("--db-path", None)
        run_v3_artifacts(
            action=action,
            run_id=str(run_id) if run_id is not None else None,
            center_ts_ms=center_ts_ms,
            window_ms=window_ms,
            db_path=db_path,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "v3-plan":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        if len(pos_args) < 1:
            print("Usage: python -m projectbrain.main v3-plan <project_id> [--branch B] [--version-tag V] [--files f1,f2] [--artifacts a1,a2] [--srs-diff TEXT] [--db-path DB]")
            sys.exit(1)
        project_id = pos_args[0]
        branch = _get_flag("--branch", "main")
        version_tag = _get_flag("--version-tag", None)
        files_raw = _get_flag("--files", None)
        files_list = [f.strip() for f in str(files_raw).split(",") if f.strip()] if files_raw else []
        artifacts_raw = _get_flag("--artifacts", None)
        artifacts_list = [a.strip() for a in str(artifacts_raw).split(",") if a.strip()] if artifacts_raw else []
        srs_diff = _get_flag("--srs-diff", "") or ""
        db_path = _get_flag("--db-path", None)
        run_v3_plan(
            project_id=project_id,
            branch=branch,
            version_tag=version_tag,
            files=files_list,
            artifacts=artifacts_list,
            srs_diff=str(srs_diff),
            db_path=db_path,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "v3-oracle":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        if len(pos_args) < 1:
            print("Usage: python -m projectbrain.main v3-oracle <project_id> [--intent-id I] [--version-tag V] [--uart-log L] [--branch B] [--screen-id S] [--db-path DB]")
            sys.exit(1)
        project_id = pos_args[0]
        intent_id = _get_flag("--intent-id", None)
        version_tag = _get_flag("--version-tag", None)
        uart_log = _get_flag("--uart-log", None)
        branch = _get_flag("--branch", "main")
        screen_id = _get_flag("--screen-id", None)
        db_path = _get_flag("--db-path", None)
        run_v3_oracle(
            project_id=project_id,
            intent_id=intent_id,
            version_tag=version_tag,
            uart_log=uart_log,
            branch=branch,
            screen_id=screen_id,
            db_path=db_path,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "v3-rca":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        if len(pos_args) < 2:
            print("Usage: python -m projectbrain.main v3-rca <project_id> <log_text_or_file> [--run-id R] [--cache-id C] [--db-path DB]")
            sys.exit(1)
        project_id = pos_args[0]
        log_text_or_file = pos_args[1]
        run_id = _get_flag("--run-id", None)
        cache_id = _get_flag("--cache-id", None)
        db_path = _get_flag("--db-path", None)
        run_v3_rca(
            project_id=project_id,
            log_text_or_file=log_text_or_file,
            run_id=run_id,
            cache_id=cache_id,
            db_path=db_path,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "client-install":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        target_dir = _get_flag("--target-dir", None) or (pos_args[0] if pos_args else ".")
        server_url = _get_flag("--server-url", None) or _get_flag("--url", None)
        token = _get_flag("--token", None)
        project_id = _get_flag("--project-id", None)
        source_id = _get_flag("--source-id", None)
        ide = _get_flag("--ide", "all")
        local_kit = _get_flag("--local-kit", None)
        bootstrap = "--bootstrap" in sys.argv
        run_client_install(
            target_dir=str(target_dir),
            server_url=str(server_url) if isinstance(server_url, str) else None,
            token=str(token) if isinstance(token, str) else None,
            project_id=str(project_id) if isinstance(project_id, str) else None,
            source_id=str(source_id) if isinstance(source_id, str) else None,
            ide=str(ide) if isinstance(ide, str) else "all",
            bootstrap=bootstrap,
            local_kit=str(local_kit) if isinstance(local_kit, str) else None,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "list-docs":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        project_id = _get_flag("--project-id", None) or (pos_args[0] if pos_args else None)
        if not project_id or isinstance(project_id, bool):
            print("Usage: python -m projectbrain.main list-docs <project_id> [--branch B] [--source-id S] [--status active|all|draft|approved|deprecated|archived] [--doc-role R] [--tag T] [--folder P] [--language L] [-q QUERY] [--no-shared] [--json] [--url URL]")
            sys.exit(1)
        run_list_docs(
            project_id=str(project_id),
            branch=_get_flag("--branch", None),
            source_id=_get_flag("--source-id", None),
            status=str(_get_flag("--status", "active")),
            include_shared="--no-shared" not in sys.argv,
            doc_role=_get_flag("--doc-role", None),
            tag=_get_flag("--tag", None),
            folder_path=_get_flag("--folder", None),
            language=_get_flag("--language", None),
            query=_get_flag("--q", None) or _get_flag("-q", None),
            server_url=_get_flag("--url", None),
            as_json="--json" in sys.argv,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "doc-versions":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        proj_flag = _get_flag("--project-id", None)
        project_id = proj_flag if isinstance(proj_flag, str) and proj_flag else (pos_args[0] if len(pos_args) > 0 else None)
        p_off = 0 if (isinstance(proj_flag, str) and proj_flag) else 1
        doc_key = _get_flag("--doc-key", None) or (pos_args[p_off] if len(pos_args) > p_off else None)
        if not project_id or not doc_key or isinstance(project_id, bool) or isinstance(doc_key, bool):
            print("Usage: python -m projectbrain.main doc-versions <project_id> <doc_key> [--branch B] [--source-id S] [--include-archived] [--json] [--url URL]")
            sys.exit(1)
        run_doc_versions(
            project_id=str(project_id),
            doc_key=str(doc_key),
            branch=_get_flag("--branch", None),
            source_id=_get_flag("--source-id", None),
            include_archived="--include-archived" in sys.argv,
            server_url=_get_flag("--url", None),
            as_json="--json" in sys.argv,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "doc-diff":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        proj_flag = _get_flag("--project-id", None)
        project_id = proj_flag if isinstance(proj_flag, str) and proj_flag else (pos_args[0] if len(pos_args) > 0 else None)
        idx = 0 if (isinstance(proj_flag, str) and proj_flag) else 1
        dk_flag = _get_flag("--doc-key", None)
        doc_key = dk_flag if isinstance(dk_flag, str) and dk_flag else (pos_args[idx] if len(pos_args) > idx else None)
        if not (isinstance(dk_flag, str) and dk_flag):
            idx += 1
        fv_flag = _get_flag("--from-version", None)
        from_version = fv_flag if isinstance(fv_flag, str) and fv_flag else (pos_args[idx] if len(pos_args) > idx else None)
        if not (isinstance(fv_flag, str) and fv_flag):
            idx += 1
        tv_flag = _get_flag("--to-version", None)
        to_version = tv_flag if isinstance(tv_flag, str) and tv_flag else (pos_args[idx] if len(pos_args) > idx else None)
        if not all(isinstance(x, str) and x for x in (project_id, doc_key, from_version, to_version)):
            print("Usage: python -m projectbrain.main doc-diff <project_id> <doc_key> <from_version> <to_version> [--branch main] [--from-branch B1] [--to-branch B2] [--source-id S] [--from-source-id S1] [--to-source-id S2] [--include-content] [--line-diff] [--json] [--url URL]")
            sys.exit(1)
        run_doc_diff(
            project_id=str(project_id),
            doc_key=str(doc_key),
            from_version=str(from_version),
            to_version=str(to_version),
            branch=str(_get_flag("--branch", "main")),
            from_branch=_get_flag("--from-branch", None),
            to_branch=_get_flag("--to-branch", None),
            source_id=_get_flag("--source-id", None),
            from_source_id=_get_flag("--from-source-id", None),
            to_source_id=_get_flag("--to-source-id", None),
            include_content="--include-content" in sys.argv,
            include_line_diff="--line-diff" in sys.argv,
            server_url=_get_flag("--url", None),
            as_json="--json" in sys.argv,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "doc-rollback":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        proj_flag = _get_flag("--project-id", None)
        project_id = proj_flag if isinstance(proj_flag, str) and proj_flag else (pos_args[0] if len(pos_args) > 0 else None)
        idx = 0 if (isinstance(proj_flag, str) and proj_flag) else 1
        dk_flag = _get_flag("--doc-key", None)
        doc_key = dk_flag if isinstance(dk_flag, str) and dk_flag else (pos_args[idx] if len(pos_args) > idx else None)
        if not (isinstance(dk_flag, str) and dk_flag):
            idx += 1
        tv_flag = _get_flag("--target-version", None)
        target_version = tv_flag if isinstance(tv_flag, str) and tv_flag else (pos_args[idx] if len(pos_args) > idx else None)
        if not all(isinstance(x, str) and x for x in (project_id, doc_key, target_version)):
            print("Usage: python -m projectbrain.main doc-rollback <project_id> <doc_key> <target_version> [--branch main] [--source-id S] [--new-version V] [--reason TEXT] [--author A] [--draft] [--json] [--url URL]")
            sys.exit(1)
        run_doc_rollback(
            project_id=str(project_id),
            doc_key=str(doc_key),
            target_version=str(target_version),
            branch=str(_get_flag("--branch", "main")),
            source_id=_get_flag("--source-id", None),
            new_version=_get_flag("--new-version", None),
            reason=str(_get_flag("--reason", "") or ""),
            author=_get_flag("--author", None),
            activate="--draft" not in sys.argv,
            server_url=_get_flag("--url", None),
            as_json="--json" in sys.argv,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "doc-export":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        proj_flag = _get_flag("--project-id", None)
        project_id = proj_flag if isinstance(proj_flag, str) and proj_flag else (pos_args[0] if len(pos_args) > 0 else None)
        idx = 0 if (isinstance(proj_flag, str) and proj_flag) else 1
        dk_flag = _get_flag("--doc-key", None)
        doc_key = dk_flag if isinstance(dk_flag, str) and dk_flag else (pos_args[idx] if len(pos_args) > idx else None)
        if not (isinstance(dk_flag, str) and dk_flag):
            idx += 1
        v_flag = _get_flag("--doc-version", None) or _get_flag("--version", None)
        version = v_flag if isinstance(v_flag, str) and v_flag else (pos_args[idx] if len(pos_args) > idx else None)
        if not all(isinstance(x, str) and x for x in (project_id, doc_key, version)):
            print("Usage: python -m projectbrain.main doc-export <project_id> <doc_key> <version> [--branch main] [--source-id S] [--format md|docx|pdf|original] [--output PATH] [--no-cover] [--author A] [--json] [--url URL]")
            sys.exit(1)
        run_doc_export(
            project_id=str(project_id),
            doc_key=str(doc_key),
            version=str(version),
            branch=str(_get_flag("--branch", "main")),
            source_id=_get_flag("--source-id", None),
            fmt=str(_get_flag("--format", "md")),
            output_path=_get_flag("--output", None),
            include_cover="--no-cover" not in sys.argv,
            author=_get_flag("--author", None),
            server_url=_get_flag("--url", None),
            as_json="--json" in sys.argv,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "sync-docs":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        proj_flag = _get_flag("--project-id", None)
        project_id = proj_flag if isinstance(proj_flag, str) and proj_flag else (pos_args[0] if len(pos_args) > 0 else None)
        idx = 0 if (isinstance(proj_flag, str) and proj_flag) else 1
        dir_path = _get_flag("--path", None) or (pos_args[idx] if len(pos_args) > idx else None)
        if not all(isinstance(x, str) and x for x in (project_id, dir_path)):
            print("Usage: python -m projectbrain.main sync-docs <project_id> <dir_path> [--branch main] [--source-id S] [--scope source|project_shared] [--doc-role general] [--folder /] [--author A] [--draft] [--json] [--url URL]")
            sys.exit(1)
        run_sync_docs(
            project_id=str(project_id),
            dir_path=str(dir_path),
            branch=str(_get_flag("--branch", "main")),
            source_id=_get_flag("--source-id", None),
            scope=str(_get_flag("--scope", "source")),
            doc_role=str(_get_flag("--doc-role", "general")),
            folder_path=str(_get_flag("--folder", "/")),
            author=_get_flag("--author", None),
            initial_status="draft" if "--draft" in sys.argv else None,
            server_url=_get_flag("--url", None),
            as_json="--json" in sys.argv,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "release-readiness":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        project_id = _get_flag("--project-id", None) or (pos_args[0] if pos_args else None)
        if not project_id or isinstance(project_id, bool):
            print("Usage: python -m projectbrain.main release-readiness <project_id> [--branch main] [--release-tag T] [--previous-release-tag T0] [--json] [--url URL]")
            sys.exit(1)
        run_release_readiness(
            project_id=str(project_id),
            branch=str(_get_flag("--branch", "main")),
            release_tag=_get_flag("--release-tag", None),
            previous_release_tag=_get_flag("--previous-release-tag", None),
            server_url=_get_flag("--url", None),
            as_json="--json" in sys.argv,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "feedback-list":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        project_id = _get_flag("--project-id", None) or (pos_args[0] if pos_args else None)
        if not project_id or isinstance(project_id, bool):
            print("Usage: python -m projectbrain.main feedback-list <project_id> [--status S] [--submitted-by U] [--owner O] [--doc-key K] [--feedback-type T] [--limit N] [--json] [--url URL]")
            sys.exit(1)
        limit_val = _get_int_flag("--limit")
        run_feedback_list(
            project_id=str(project_id),
            status=_get_flag("--status", None),
            submitted_by=_get_flag("--submitted-by", None),
            responsible_owner=_get_flag("--owner", None),
            doc_key=_get_flag("--doc-key", None),
            feedback_type=_get_flag("--feedback-type", None),
            limit=limit_val if limit_val is not None else 100,
            server_url=_get_flag("--url", None),
            as_json="--json" in sys.argv,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "learning-rules":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        project_id = _get_flag("--project-id", None) or (pos_args[0] if pos_args else None)
        if not project_id or isinstance(project_id, bool):
            print("Usage: python -m projectbrain.main learning-rules <project_id> [--status active|all|needs_revalidation|revoked|superseded] [--doc-key K] [--contributed-by U] [--owner O] [-q QUERY] [--limit N] [--json] [--url URL]")
            sys.exit(1)
        limit_val = _get_int_flag("--limit")
        run_learning_rules(
            project_id=str(project_id),
            status=_get_flag("--status", "active"),
            doc_key=_get_flag("--doc-key", None),
            contributed_by=_get_flag("--contributed-by", None),
            responsible_owner=_get_flag("--owner", None),
            query=_get_flag("--q", None) or _get_flag("-q", None),
            limit=limit_val if limit_val is not None else 100,
            server_url=_get_flag("--url", None),
            as_json="--json" in sys.argv,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "learning-attribution":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        project_id = _get_flag("--project-id", None) or (pos_args[0] if pos_args else None)
        if not project_id or isinstance(project_id, bool):
            print("Usage: python -m projectbrain.main learning-attribution <project_id> [--doc-key K] [--req-code R] [--rule-code LR] [--username U] [--format json|csv|xlsx] [--output PATH] [--json] [--url URL]")
            sys.exit(1)
        run_learning_attribution(
            project_id=str(project_id),
            doc_key=_get_flag("--doc-key", None),
            req_code=_get_flag("--req-code", None),
            rule_code=_get_flag("--rule-code", None),
            username=_get_flag("--username", None),
            fmt=str(_get_flag("--format", "json")),
            output_path=_get_flag("--output", None),
            server_url=_get_flag("--url", None),
            as_json="--json" in sys.argv,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "doc-discover":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        project_id = _get_flag("--project-id", None) or (pos_args[0] if pos_args else None)
        query_val = (
            _get_flag("--query", None)
            or _get_flag("--q", None)
            or _get_flag("-q", None)
            or (pos_args[1] if len(pos_args) > 1 else "")
        )
        if not project_id or isinstance(project_id, bool) or isinstance(query_val, bool):
            print("Usage: python -m projectbrain.main doc-discover <project_id> --query <q> [--top-k 10] [--doc-role R] [--folder P] [--branch main] [--source-id S] [--user U] [--json] [--url URL]")
            sys.exit(1)
        top_k_val = _get_int_flag("--top-k")
        run_doc_discover(
            project_id=str(project_id),
            query=str(query_val or ""),
            top_k=top_k_val if top_k_val is not None else 10,
            doc_role=_get_flag("--doc-role", None),
            folder_prefix=_get_flag("--folder", None),
            branch=str(_get_flag("--branch", "main")),
            source_id=_get_flag("--source-id", None),
            username=_get_flag("--user", None) or _get_flag("--username", None),
            role=str(_get_flag("--role", "collaborator")),
            persona=str(_get_flag("--persona", "developer")),
            server_url=_get_flag("--url", None),
            as_json="--json" in sys.argv,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "working-sets":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        project_id = _get_flag("--project-id", None) or (pos_args[0] if pos_args else None)
        act_val = str(_get_flag("--action", "list")).strip().lower()
        name_val = _get_flag("--name", None)
        ws_id_val = _get_flag("--id", None) or _get_flag("--working-set-id", None)
        if (
            not project_id
            or isinstance(project_id, bool)
            or act_val not in ("list", "create", "update", "activate", "deactivate", "delete")
            or (act_val == "create" and (not name_val or isinstance(name_val, bool)))
            or (act_val in ("update", "activate", "delete") and (not ws_id_val or isinstance(ws_id_val, bool)))
        ):
            print("Usage: python -m projectbrain.main working-sets <project_id> [--action list|create|update|activate|deactivate|delete] [--name N] [--id ID] [--doc-keys a,b,c] [--description TEXT] [--shared] [--no-activate] [--no-shared] [--user U] [--json] [--url URL]")
            sys.exit(1)
        raw_doc_keys = _get_flag("--doc-keys", None)
        parsed_doc_keys: Optional[List[str]] = None
        if isinstance(raw_doc_keys, str):
            parsed_doc_keys = [k.strip() for k in raw_doc_keys.split(",") if k.strip()]
        run_working_sets(
            project_id=str(project_id),
            action=act_val,
            name=str(name_val) if isinstance(name_val, str) else None,
            working_set_id=str(ws_id_val) if isinstance(ws_id_val, str) else None,
            doc_keys=parsed_doc_keys,
            description=str(_get_flag("--description", "") or ""),
            activate="--no-activate" not in sys.argv,
            is_shared="--shared" in sys.argv,
            include_shared="--no-shared" not in sys.argv,
            branch=str(_get_flag("--branch", "main")),
            source_id=_get_flag("--source-id", None),
            username=_get_flag("--user", None) or _get_flag("--username", None),
            role=str(_get_flag("--role", "collaborator")),
            persona=str(_get_flag("--persona", "developer")),
            server_url=_get_flag("--url", None),
            as_json="--json" in sys.argv,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "doc-acl":
        pos_args = _get_positional_args(sys.argv[2:], _CLI_VALUE_FLAGS)
        project_id = _get_flag("--project-id", None) or (pos_args[0] if pos_args else None)
        act_val = str(_get_flag("--action", "list")).strip().lower()
        subj_type = _get_flag("--subject-type", None)
        subj_val = _get_flag("--subject", None)
        tgt_type = _get_flag("--target-type", None)
        tgt_val = _get_flag("--target", None)
        rule_id_val = _get_flag("--rule-id", None) or _get_flag("--id", None)
        invalid_grant = act_val == "grant" and (
            not isinstance(subj_type, str)
            or not subj_type.strip()
            or not isinstance(tgt_type, str)
            or not tgt_type.strip()
            or not isinstance(tgt_val, str)
            or not tgt_val.strip()
            or (subj_type.strip().lower() != "all" and (not isinstance(subj_val, str) or not subj_val.strip()))
        )
        invalid_revoke = act_val == "revoke" and (not isinstance(rule_id_val, str) or not rule_id_val.strip())
        if (
            not project_id
            or isinstance(project_id, bool)
            or act_val not in ("list", "grant", "revoke")
            or invalid_grant
            or invalid_revoke
        ):
            print("Usage: python -m projectbrain.main doc-acl <project_id> [--action list|grant|revoke] [--subject-type username|persona|role|all] [--subject S] [--target-type doc_key|folder_prefix|doc_role|source_id] [--target T] [--effect allow|deny] [--access-level read|comment|write|approve] [--rule-id ID] [--user U] [--json] [--url URL]")
            sys.exit(1)
        run_doc_acl(
            project_id=str(project_id),
            action=act_val,
            subject_type=str(subj_type) if isinstance(subj_type, str) else None,
            subject_value=str(subj_val) if isinstance(subj_val, str) else None,
            target_type=str(tgt_type) if isinstance(tgt_type, str) else None,
            target_value=str(tgt_val) if isinstance(tgt_val, str) else None,
            effect=str(_get_flag("--effect", "allow")),
            access_level=str(_get_flag("--access-level", "read")),
            rule_id=str(rule_id_val) if isinstance(rule_id_val, str) else None,
            notes=str(_get_flag("--notes", "") or ""),
            actor_username=_get_flag("--user", None) or _get_flag("--username", None),
            server_url=_get_flag("--url", None),
            as_json="--json" in sys.argv,
        )
    elif len(sys.argv) > 1 and sys.argv[1] == "reset-password":
        import argparse

        parser = argparse.ArgumentParser(
            prog="projectbrain reset-password",
            description="Reset an account password or generate a single-use recovery code for /login (air-gapped ODC recovery).",
        )
        parser.add_argument(
            "--username",
            default="admin",
            help="Account username to reset (default: admin)",
        )
        parser.add_argument(
            "--generate-recovery-code",
            action="store_true",
            help="Generate a single-use time-limited recovery code for the /login UI instead of prompting for a password directly",
        )
        parser.add_argument(
            "--ttl-minutes",
            type=int,
            default=15,
            help="Recovery code validity window in minutes, 5..60 (default: 15)",
        )
        parser.add_argument(
            "--password-stdin",
            action="store_true",
            help="Read the new password from stdin for non-interactive automation",
        )
        parser.add_argument(
            "--env-file",
            default="",
            help="Path to .env file such as .env.ges containing DATABASE_URL",
        )
        args = parser.parse_args(sys.argv[2:])
        from .server.password_recovery import run_reset_password_cli

        sys.exit(run_reset_password_cli(args))
    elif len(sys.argv) > 1 and sys.argv[1] == "verify-seal":
        import argparse
        import json

        parser = argparse.ArgumentParser(
            prog="projectbrain verify-seal",
            description="Verify immutable source ownership and Ed25519 provenance seal.",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            help="Emit verification report as JSON",
        )
        parser.add_argument(
            "--strict",
            action="store_true",
            help="Print strict-mode failure message to stderr when seal is not VERIFIED",
        )
        args = parser.parse_args(sys.argv[2:])
        from .core.ownership_seal import verify_source_seal

        report = verify_source_seal()
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print("=== Project-Brain GES — Xác thực Bản quyền & Niêm phong Nguồn (Ed25519) ===")
            print(f"Trạng thái / Status:          {report['status']}")
            print(f"Hợp lệ / Verified:            {report['verified']}")
            print(f"Chủ sở hữu / Owner:           {report['owner']}")
            print(f"Khóa mã nguồn / Locked:       {report['owner_locked_in_source']}")
            print(f"Provenance ID:                {report['provenance_id']}")
            print(f"Thuật toán / Algorithm:       {report['algorithm']}")
            if report["public_key_fingerprint"]:
                print(
                    f"Public Key Fingerprint:       {report['public_key_fingerprint_short']} "
                    f"({report['public_key_fingerprint']})"
                )
            if report["merkle_root"]:
                print(f"Merkle Root:                  {report['merkle_root']}")
            if report["signed_at"]:
                print(f"Thời điểm ký / Signed At:     {report['signed_at']}")
            print(f"Số tệp niêm phong / Sealed:   {report['sealed_file_count']}")
            print(f"Tệp bị thay đổi / Mismatched: {report['mismatched_count']}")
            print(f"Tệp bị thiếu / Missing:       {report['missing_count']}")
            print(f"Lý do / Reason:               {report['reason']}")
            if report["env_override_blocked"]:
                print(
                    "Cảnh báo / Blocked .env overrides: "
                    + ", ".join(report["blocked_env_vars"])
                )
            if report["mismatched_files"]:
                print("Danh sách tệp thay đổi / Mismatched files:")
                for rel in report["mismatched_files"]:
                    print(f"  - {rel}")
            if report["missing_files"]:
                print("Danh sách tệp thiếu / Missing files:")
                for rel in report["missing_files"]:
                    print(f"  - {rel}")
        if not report["verified"] and args.strict:
            print(
                f"[STRICT] Source ownership seal verification failed: "
                f"status={report['status']}, reason={report['reason']}",
                file=sys.stderr,
            )
        sys.exit(0 if report["verified"] else 2)
    else:
        print("ProjectBrain Python SDK / Server")
        print("Usage:")
        print("  python -m projectbrain.main serve                                         # Start REST API & Dashboard")
        print("  python -m projectbrain.main mcp                                           # Start stdio MCP server")
        print("  python -m projectbrain.main mcp-proxy --url URL --token TOK [--transport auto|streamable-http|sse] [--project-id P] [--check]")
        print("  python -m projectbrain.main hardware-status [--device auto|gpu|cuda|mps|cpu] [--ocr-device D] [--semantic-engine E]")
        print("  python -m projectbrain.main graphify-sync <project_id> [path] [--branch B] [--source-id ID] [--url URL] [--scoped P1,P2] [--dirty] [--local-only] [--no-docs|--include-docs] [--route-docs-to-hub] [--doc-scope S] [--doc-folder F] [--doc-role R] [--doc-exclude GLOBS] [--device D] [--workers N] [--semantic-engine E]")
        print("  python -m projectbrain.main graphify-diff <project_id> [--base main] [--target branch] [--local] [--path .] [--url URL]")
        print("  python -m projectbrain.main upload-doc <project_id> <file_path> [--branch main] [--url URL] [--author A] [--ocr-engine E] [--ocr-device D] [--local-ai-model M] [--local-ai-url U]")
        print("  python -m projectbrain.main codegraph-sync <project_id> [url] [path] [branch] [-m] [-u] # Sync local codegraph and memories to server (use -u to upload sqlite db file)")
        print("  python -m projectbrain.main ingest-files <project_id> <dir_path>           # Ingest codebase files into memories")
        print("  python -m projectbrain.main upload-file <project_id> <file_path> [url] [tags] [author] # Upload a document to RAG server")
        print("  python -m projectbrain.main build-kb [project_id] [path] [--branch B] [--no-memory] [--no-office] [--output DIR] [--db-path DB] [--device D] [--workers N] [--semantic-engine E] [--ocr-engine OE] [--ocr-device OD]")
        print("  python -m projectbrain.main kb-trace <project_id> <target> [--branch B] [--path PATH] [--db-path DB]")
        print("  python -m projectbrain.main kb-coverage <project_id> [--branch B] [--path PATH] [--db-path DB]")
        print("  python -m projectbrain.main plugins [list|enable|disable|reload] [target] [--project P] [--category C]")
        print("  python -m projectbrain.main v3-etl <project_id> <file_path> [--branch B] [--version-tag V] [--format F] [--db-path DB]")
        print("  python -m projectbrain.main v3-cache <lookup|store> <project_id> --intent-id I --platform P --build-version V [--db-path DB]")
        print("  python -m projectbrain.main v3-artifacts <window|purge> [--run-id R] [--center-ts T] [--window-ms W] [--db-path DB]")
        print("  python -m projectbrain.main v3-plan <project_id> [--branch B] [--version-tag V] [--files f1,f2] [--artifacts a1,a2] [--db-path DB]")
        print("  python -m projectbrain.main v3-oracle <project_id> [--intent-id I] [--version-tag V] [--uart-log L] [--db-path DB]")
        print("  python -m projectbrain.main v3-rca <project_id> <log_text_or_file> [--run-id R] [--db-path DB]")
        print("  python -m projectbrain.main client-install [--target-dir .] [--server-url URL] [--token TOK] [--project-id P] [--source-id S] [--ide all|claude|cursor|antigravity|codex] [--local-kit DIR] [--bootstrap]")
        print("  python -m projectbrain.main list-docs <project_id> [--branch B] [--source-id S] [--status active|all] [--doc-role R] [--json]")
        print("  python -m projectbrain.main doc-versions <project_id> <doc_key> [--branch B] [--source-id S] [--include-archived] [--json]")
        print("  python -m projectbrain.main doc-diff <project_id> <doc_key> <from_version> <to_version> [--branch main] [--source-id S] [--include-content] [--line-diff] [--json]")
        print("  python -m projectbrain.main doc-rollback <project_id> <doc_key> <target_version> [--branch main] [--source-id S] [--reason TEXT] [--draft] [--json]")
        print("  python -m projectbrain.main doc-export <project_id> <doc_key> <version> [--branch main] [--source-id S] [--format md|docx|pdf|original] [--output PATH] [--json]")
        print("  python -m projectbrain.main sync-docs <project_id> <dir_path> [--branch main] [--source-id S] [--scope source|project_shared] [--json]")
        print("  python -m projectbrain.main release-readiness <project_id> [--branch main] [--release-tag T] [--previous-release-tag T0] [--json]")
        print("  python -m projectbrain.main feedback-list <project_id> [--status S] [--doc-key K] [--owner O] [--json]")
        print("  python -m projectbrain.main learning-rules <project_id> [--status active|all] [--doc-key K] [-q QUERY] [--json]")
        print("  python -m projectbrain.main learning-attribution <project_id> [--doc-key K] [--req-code R] [--rule-code LR] [--format json|csv|xlsx] [--output PATH] [--json]")
        print("  python -m projectbrain.main doc-discover <project_id> --query <q> [--top-k 10] [--doc-role R] [--folder P] [--user U] [--json]")
        print("  python -m projectbrain.main working-sets <project_id> [--action list|create|activate|deactivate|delete] [--name N] [--id ID] [--doc-keys a,b,c] [--user U] [--json]")
        print("  python -m projectbrain.main doc-acl <project_id> [--action list|grant|revoke] [--subject-type username|persona|role|all] [--subject S] [--target-type doc_key|folder_prefix|doc_role|source_id] [--target T] [--effect allow|deny] [--rule-id ID] [--json]")
        print("  python -m projectbrain.main reset-password [--username admin] [--generate-recovery-code] [--ttl-minutes 15] [--password-stdin] [--env-file .env.ges]")
        print("  python -m projectbrain.main verify-seal [--json] [--strict]")


if __name__ == "__main__":
    cli_main()
