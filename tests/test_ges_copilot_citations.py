"""Tests for GES-CIT-BE: Verifiable Source Document Citations, Provenance & Permission-Gated View/Download."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest
from fastapi.testclient import TestClient

from projectbrain.ai.ollama import OllamaAdapter
from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_context, tenant_manager
from projectbrain.graphify_engine import (
    doc_governance as gov,
    doc_scope_engine,
    doc_versioning,
    learning_engine as le,
    qc_uat,
)
from projectbrain.graphify_engine.v31_contracts import (
    register_audit_hook,
    register_learned_rules_provider,
    register_uat_status_provider,
    reset_v31_contracts,
)
from projectbrain.memory.hsg import invalidate_query_cache, invalidate_source_query_cache
from projectbrain.plugins import reset_default_registry
from projectbrain.server import api as server_api
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes, pm as pm_routes
from projectbrain.server.security_guards import clear_webhook_nonce_cache


@pytest.fixture(autouse=True)
def isolated_citations_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate SQLite DBs, blob dir, auth, AI env vars, and caches per test."""
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_emb_kind = env.emb_kind
    orig_min_score = env.min_score
    orig_root_branch = env.root_branch
    orig_multi_db = getattr(env, "multi_db_enabled", True)
    orig_require_rest = getattr(env, "require_rest_auth", False)
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres

    env_attrs = (
        "allow_registration",
        "default_signup_role",
        "gemini_key",
        "openai_key",
        "minimax_key",
        "local_ai_base_url",
        "local_ai_api_key",
        "ai_provider",
    )
    saved_attrs = {a: getattr(env, a, None) for a in env_attrs}

    env_keys = (
        "PB_DB_PATH",
        "OM_DB_PATH",
        "PB_GRAPH_DB_PATH",
        "OM_GRAPH_DB_PATH",
        "PB_DOC_BLOBS_DIR",
        "PB_STORE_RAW_DOC_BLOBS",
        "PB_MULTI_DB_ENABLED",
        "OM_MULTI_DB_ENABLED",
        "PB_REQUIRE_REST_AUTH",
        "PB_ALLOW_REGISTRATION",
        "PB_READ_ONLY",
        "OM_READ_ONLY",
        "PB_SECRET_KEY",
        "PB_SILENT_RAG",
        "PB_REQUIRE_DOC_APPROVAL",
        "GEMINI_API_KEY",
        "PB_GEMINI_KEY",
        "OPENAI_API_KEY",
        "MINIMAX_API_KEY",
        "PB_LOCAL_AI_URL",
        "PB_LOCAL_AI_API_KEY",
    )
    orig_os = {k: os.environ.get(k) for k in env_keys}
    for k in env_keys:
        monkeypatch.delenv(k, raising=False)

    ws = tmp_path / "citations_ws"
    ws.mkdir(parents=True, exist_ok=True)
    blobs_dir = tmp_path / "doc_blobs"
    blobs_dir.mkdir(parents=True, exist_ok=True)
    master_db = tmp_path / "citations_test.sqlite"

    monkeypatch.chdir(ws)
    monkeypatch.setenv("PB_DB_PATH", str(master_db))
    monkeypatch.setenv("OM_DB_PATH", str(master_db))
    monkeypatch.setenv("PB_GRAPH_DB_PATH", str(master_db))
    monkeypatch.setenv("OM_GRAPH_DB_PATH", str(master_db))
    monkeypatch.setenv("PB_DOC_BLOBS_DIR", str(blobs_dir))
    monkeypatch.setenv("PB_STORE_RAW_DOC_BLOBS", "true")
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("OM_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    monkeypatch.setenv("PB_ALLOW_REGISTRATION", "false")
    monkeypatch.setenv("PB_READ_ONLY", "false")
    monkeypatch.setenv("OM_READ_ONLY", "false")
    monkeypatch.setenv("PB_SECRET_KEY", "test-ges-citations-secret-key")
    monkeypatch.setenv("PB_SILENT_RAG", "true")

    monkeypatch.setattr(env, "database_url", f"sqlite:///{master_db}")
    monkeypatch.setattr(env, "db_path", str(master_db))
    monkeypatch.setattr(env, "emb_kind", "synthetic")
    monkeypatch.setattr(env, "min_score", 0.0)
    monkeypatch.setattr(env, "root_branch", "main")
    monkeypatch.setattr(env, "multi_db_enabled", True)
    monkeypatch.setattr(env, "require_rest_auth", True)
    monkeypatch.setattr(env, "gemini_key", "")
    monkeypatch.setattr(env, "openai_key", "")
    monkeypatch.setattr(env, "minimax_key", "")
    monkeypatch.setattr(env, "local_ai_base_url", "")
    monkeypatch.setattr(env, "local_ai_api_key", "")
    monkeypatch.setattr(env, "ai_provider", "local_rag", raising=False)

    async def _offline_ollama(self, timeout: float = 2.0):
        return {
            "reachable": False,
            "base_url": self.base_url,
            "models": [],
            "vision_models": [],
            "error": "Connection refused",
        }

    monkeypatch.setattr(OllamaAdapter, "check_health_and_models", _offline_ollama)

    tenant_manager.reset()
    db.conn = None
    db.is_postgres = False
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    db.connect()
    tenant_manager.bind_master_db(db)
    tenant_manager.ensure_master_catalog()
    auth_routes.init_auth_system()
    server_api._client_write_rate_limiter.reset()
    clear_webhook_nonce_cache()
    reset_default_registry()
    invalidate_query_cache()
    invalidate_source_query_cache()
    reset_v31_contracts()
    register_audit_hook(gov.audit_hook)
    register_uat_status_provider(qc_uat.uat_status_provider)
    register_learned_rules_provider(le.learned_rules_provider)

    try:
        yield {"workspace": ws, "blobs_dir": blobs_dir}
    finally:
        clear_webhook_nonce_cache()
        reset_default_registry()
        reset_v31_contracts()
        tenant_manager.reset()
        invalidate_query_cache()
        invalidate_source_query_cache()
        temp_conn = db.conn
        if temp_conn is not None and temp_conn is not orig_conn:
            try:
                temp_conn.close()
            except Exception:
                pass
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        env.database_url = orig_db_url
        env.db_path = orig_db_path
        env.emb_kind = orig_emb_kind
        env.min_score = orig_min_score
        env.root_branch = orig_root_branch
        env.multi_db_enabled = orig_multi_db
        env.require_rest_auth = orig_require_rest
        for attr, val in saved_attrs.items():
            setattr(env, attr, val)
        for key, prev_val in orig_os.items():
            if prev_val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev_val


def _parse_sse_events(raw_body: str) -> List[Tuple[str, Dict[str, Any]]]:
    events: List[Tuple[str, Dict[str, Any]]] = []
    normalized = raw_body.replace("\r\n", "\n")
    for frame in normalized.split("\n\n"):
        block = frame.strip()
        if not block:
            continue
        ev_name = "message"
        data_lines: List[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                ev_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        if data_lines:
            events.append((ev_name, json.loads("\n".join(data_lines))))
    return events


def _seed_citations_fixture(
    client: TestClient,
    project_id: str = "hospital-suite",
) -> Dict[str, Any]:
    r_rot = client.post(
        "/auth/accounts/admin/rotate-token",
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert r_rot.status_code == 200, r_rot.text
    admin_headers = {"Authorization": f"Bearer {r_rot.json()['token']}"}

    def _make_user(
        username: str,
        token: str,
        role: str,
        persona: str,
        capabilities: List[str] | None = None,
    ) -> Dict[str, str]:
        r = client.post(
            "/auth/accounts",
            json={
                "username": username,
                "token": token,
                "role": role,
                "allowed_projects": project_id,
                "allowed_tools": "*",
                "password": "StrongPassword123!",
            },
            headers=admin_headers,
        )
        assert r.status_code == 200, r.text
        persona_payload: Dict[str, Any] = {
            "primary_persona": persona,
            "allowed_personas": [persona],
        }
        if capabilities is not None:
            persona_payload["capabilities"] = capabilities
        rp = client.put(
            f"/auth/personas/{username}",
            json=persona_payload,
            headers=admin_headers,
        )
        assert rp.status_code == 200, rp.text
        return {"Authorization": f"Bearer {token}"}

    dev_headers = _make_user("dev_an", "pb_tok_dev_an", "collaborator", "developer")
    dev_nodl_headers = _make_user(
        "dev_nodl",
        "pb_tok_dev_nodl",
        "collaborator",
        "developer",
        capabilities=["doc:write", "doc:comment", "code:sync"],
    )
    trainee_headers = _make_user("trainee_hoa", "pb_tok_trainee_hoa", "reader", "trainee")

    # 1. Ingest v1.0.0 uploaded by ba_01 (active)
    asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename="THIET-KE.md",
            markdown_content=(
                "# Zalo Mini App Spec\n\n"
                "## 2.1 Authentication Flow\n"
                "Use Zalo OAuth2 PKCE exchange for mini app login.\n"
            ),
            project_id=project_id,
            branch="main",
            author="ba_01",
            created_by_username="ba_01",
            doc_key="zalo-miniapp-spec",
            doc_version="v1.0.0",
            scope="source",
            doc_role="spec",
            initial_status="active",
            title="THIET-KE.md",
            folder_path="/zalo-mini-app",
            change_summary="Initial Zalo Mini App design specification",
        )
    )
    # Ensure distinct created_at timestamps between v1.0.0 and v1.1.0
    time.sleep(0.02)

    # 2. Update to v1.1.0 uploaded by pm_01 (draft first), then approve + activate
    asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename="THIET-KE.md",
            markdown_content=(
                "# Zalo Mini App Spec\n\n"
                "## 2.1 Authentication Flow\n"
                "Use Zalo OAuth2 PKCE exchange with webhook HMAC validation.\n\n"
                "## 3. Webhook Events\n"
                "Zalo OA webhook payload schema includes event_id, app_id, and signature.\n"
            ),
            project_id=project_id,
            branch="main",
            author="pm_01",
            created_by_username="pm_01",
            doc_key="zalo-miniapp-spec",
            doc_version="v1.1.0",
            scope="source",
            doc_role="spec",
            initial_status="draft",
            title="THIET-KE.md",
            folder_path="/zalo-mini-app",
            change_summary="Updated Zalo OA webhook payload schema",
        )
    )
    asyncio.run(
        doc_versioning.activate_document_version(
            project_id=project_id,
            doc_key="zalo-miniapp-spec",
            version="v1.1.0",
            branch="main",
            actor_username="pm_minh",
            actor_role="collaborator",
            actor_persona="pm",
            approval_status="approved",
            approved_by="pm_minh",
            reason="Approved for hospital suite release",
        )
    )

    with tenant_context(project_id, "main"):
        v11_row = db.fetchone(
            "SELECT created_at, approved_at, approved_by, created_by_username "
            "FROM document_versions WHERE project_id=? AND doc_key=? AND version=?",
            (project_id, "zalo-miniapp-spec", "v1.1.0"),
        )
    assert v11_row is not None

    # 3. Unauthorized M9 ACL doc denied to both developer & trainee
    asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename="hr-salary-internal.md",
            markdown_content=(
                "# HR Salary Internal\n\n"
                "## Compensation Bands\n"
                "SECRET_WEBHOOK_SALARY_MARKER_777 Zalo OA webhook bonus band.\n"
            ),
            project_id=project_id,
            branch="main",
            author="admin",
            created_by_username="admin",
            doc_key="hr-salary-internal",
            doc_version="v1.0.0",
            scope="source",
            doc_role="spec",
            initial_status="active",
            title="HR Salary Internal",
            folder_path="/hr",
        )
    )
    for subj in ("dev_an", "dev_nodl", "trainee_hoa"):
        doc_scope_engine.grant_document_access(
            project_id,
            subject_type="username",
            subject_value=subj,
            target_type="doc_key",
            target_value="hr-salary-internal",
            effect="deny",
            access_level="read",
            granted_by_username="admin",
            notes="Confidential HR doc",
        )

    # 4. Unapproved draft-only doc (must never appear in trainee citations or content)
    asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename="draft-roadmap.md",
            markdown_content=(
                "# Draft Roadmap\n\n"
                "## Unapproved Plan\n"
                "Zalo OA webhook future draft roadmap details.\n"
            ),
            project_id=project_id,
            branch="main",
            author="pm_01",
            created_by_username="pm_01",
            doc_key="draft-roadmap",
            doc_version="v1.0.0",
            scope="source",
            doc_role="roadmap",
            initial_status="draft",
            title="Draft Roadmap",
            folder_path="/plans",
        )
    )

    # 5. Approved doc with a newer draft version (trainee must ONLY see v1.0.0, NEVER v1.1.0!)
    asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename="onboarding-guide.md",
            markdown_content=(
                "# Onboarding Guide\n\n"
                "## Setup\n"
                "Zalo OA onboarding guide approved v1.\n"
            ),
            project_id=project_id,
            branch="main",
            author="ba_01",
            created_by_username="ba_01",
            doc_key="onboarding-guide",
            doc_version="v1.0.0",
            scope="source",
            doc_role="general",
            initial_status="active",
            title="Onboarding Guide",
            folder_path="/onboarding",
        )
    )
    asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename="onboarding-guide.md",
            markdown_content=(
                "# Onboarding Guide\n\n"
                "## Secret Draft\n"
                "UNAPPROVED_DRAFT_ONBOARDING_999 Zalo OA secret draft.\n"
            ),
            project_id=project_id,
            branch="main",
            author="pm_01",
            created_by_username="pm_01",
            doc_key="onboarding-guide",
            doc_version="v1.1.0",
            scope="source",
            doc_role="general",
            initial_status="draft",
            title="Onboarding Guide",
            folder_path="/onboarding",
            change_summary="Draft update not yet approved",
        )
    )

    # Set provider to local_rag so tests run deterministically offline
    r_ai = client.put(
        "/pm/ai-settings",
        json={"provider": "local_rag", "fallback_to_local_rag": True},
        headers=admin_headers,
    )
    assert r_ai.status_code == 200, r_ai.text

    return {
        "project_id": project_id,
        "admin_headers": admin_headers,
        "dev_headers": dev_headers,
        "dev_nodl_headers": dev_nodl_headers,
        "trainee_headers": trainee_headers,
        "v11_meta": dict(v11_row),
    }


def _find_citation(docs: List[Dict[str, Any]], doc_key: str) -> Dict[str, Any]:
    matches = [d for d in docs if d.get("doc_key") == doc_key]
    assert matches, f"Expected citation for '{doc_key}' in {docs}"
    return matches[0]


def test_silent_rag_search_and_stream_return_rich_citations_developer(
    monkeypatch: pytest.MonkeyPatch,
):
    """PB_SILENT_RAG=true hides source_memories while exposing full provenance & gated links to developer."""
    monkeypatch.setenv("PB_SILENT_RAG", "true")
    client = TestClient(create_app())
    ctx = _seed_citations_fixture(client)
    proj = ctx["project_id"]
    v11_meta = ctx["v11_meta"]

    # 1. Non-stream POST /pm/search
    r_search = client.post(
        "/pm/search",
        json={
            "project_id": proj,
            "query": "Zalo OA webhook payload schema authentication",
            "branch": "main",
        },
        headers=ctx["dev_headers"],
    )
    assert r_search.status_code == 200, r_search.text
    data = r_search.json()
    assert data["silent_rag"] is True
    assert data["source_memories"] == []
    assert "SECRET_WEBHOOK_SALARY_MARKER_777" not in json.dumps(data)

    docs = data["source_documents"]
    assert len(docs) >= 1
    doc_keys = {d["doc_key"] for d in docs}
    assert "zalo-miniapp-spec" in doc_keys
    assert "hr-salary-internal" not in doc_keys

    cit = _find_citation(docs, "zalo-miniapp-spec")
    assert cit["title"] == "THIET-KE.md"
    assert cit["filename"] == "THIET-KE.md"
    assert cit["folder_path"] == "/zalo-mini-app"
    assert cit["source_id"] == "__default__"
    assert cit["scope"] == "source"
    assert cit["doc_role"] == "spec"
    assert cit["version"] == "v1.1.0"
    assert cit["status"] == "approved"
    assert cit["uploaded_by"] == "pm_01"
    assert cit["created_at"] == int(v11_meta["created_at"])
    assert cit["approved_by"] == "pm_minh"
    assert cit["approved_at"] == int(v11_meta["approved_at"])
    assert cit["version_count"] == 2
    assert cit["has_changes"] is True
    assert cit["previous_version"] == "v1.0.0"
    assert cit["change_summary"] == "Updated Zalo OA webhook payload schema"
    assert isinstance(cit["cited_sections"], list) and len(cit["cited_sections"]) >= 1
    assert any(
        s in ("2.1 Authentication Flow", "3. Webhook Events")
        for s in cit["cited_sections"]
    )
    assert cit["can_view"] is True
    assert cit["can_download"] is True
    assert cit["can_diff"] is True
    assert cit["view_url"] == "/app/docs?doc_key=zalo-miniapp-spec&version=v1.1.0"
    assert (
        cit["content_api"]
        == f"/sources/documents/zalo-miniapp-spec/versions/v1.1.0/content?project_id={proj}&branch=main"
    )
    assert (
        cit["download_api"]
        == f"/sources/documents/zalo-miniapp-spec/versions/v1.1.0/download?project_id={proj}&branch=main"
    )
    assert (
        cit["diff_url"]
        == "/app/docs?doc_key=zalo-miniapp-spec&diff_from=v1.0.0&diff_to=v1.1.0"
    )

    # Developer can BOTH view AND download via returned API URLs
    r_content = client.get(cit["content_api"], headers=ctx["dev_headers"])
    assert r_content.status_code == 200, r_content.text
    assert "webhook payload schema" in r_content.json()["markdown_content"].lower()

    r_dl = client.get(cit["download_api"], headers=ctx["dev_headers"])
    assert r_dl.status_code == 200, r_dl.text
    assert "attachment" in r_dl.headers.get("content-disposition", "").lower()

    # 2. Streaming POST /pm/search/stream -> both meta and done carry source_documents
    with client.stream(
        "POST",
        "/pm/search/stream",
        json={
            "project_id": proj,
            "query": "Zalo OA webhook payload schema authentication",
            "branch": "main",
        },
        headers=ctx["dev_headers"],
    ) as resp:
        assert resp.status_code == 200
        raw_sse = resp.read().decode("utf-8")

    events = _parse_sse_events(raw_sse)
    assert events[0][0] == "meta"
    assert events[-1][0] == "done"
    assert events[0][1]["silent_rag"] is True
    assert events[0][1]["source_memories"] == []
    meta_cit = _find_citation(events[0][1]["source_documents"], "zalo-miniapp-spec")
    done_cit = _find_citation(events[-1][1]["source_documents"], "zalo-miniapp-spec")
    assert meta_cit["version"] == "v1.1.0"
    assert meta_cit["version_count"] == 2
    assert meta_cit["can_download"] is True
    assert meta_cit["download_api"] == cit["download_api"]
    assert done_cit == meta_cit
    assert "hr-salary-internal" not in {d["doc_key"] for d in events[0][1]["source_documents"]}


def test_generate_doc_and_stream_return_source_documents_in_silent_rag(
    monkeypatch: pytest.MonkeyPatch,
):
    """POST /pm/generate-doc and /pm/generate-doc/stream always include source_documents even when PB_SILENT_RAG=true."""
    monkeypatch.setenv("PB_SILENT_RAG", "true")
    client = TestClient(create_app())
    ctx = _seed_citations_fixture(client)
    proj = ctx["project_id"]

    r_doc = client.post(
        "/pm/generate-doc",
        json={
            "project_id": proj,
            "prompt": "Zalo OA webhook payload schema PRD",
            "template_key": "prd",
            "branch": "main",
        },
        headers=ctx["dev_headers"],
    )
    assert r_doc.status_code == 200, r_doc.text
    doc_data = r_doc.json()
    assert doc_data["silent_rag"] is True
    assert doc_data["source_memories"] == []
    cit = _find_citation(doc_data["source_documents"], "zalo-miniapp-spec")
    assert cit["version"] == "v1.1.0"
    assert cit["uploaded_by"] == "pm_01"
    assert cit["can_download"] is True

    with client.stream(
        "POST",
        "/pm/generate-doc/stream",
        json={
            "project_id": proj,
            "prompt": "Zalo OA webhook payload schema PRD",
            "template_key": "prd",
            "branch": "main",
        },
        headers=ctx["dev_headers"],
    ) as resp:
        assert resp.status_code == 200
        raw_sse = resp.read().decode("utf-8")

    events = _parse_sse_events(raw_sse)
    assert events[0][0] == "meta"
    assert events[-1][0] == "done"
    assert events[0][1]["source_memories"] == []
    assert _find_citation(events[0][1]["source_documents"], "zalo-miniapp-spec")["version"] == "v1.1.0"
    assert _find_citation(events[-1][1]["source_documents"], "zalo-miniapp-spec")["version"] == "v1.1.0"


def test_trainee_view_only_gating_and_download_403_and_acl_draft_isolation(
    monkeypatch: pytest.MonkeyPatch,
):
    """Trainee can view approved docs (200), gets can_download=False/download_api=None, 403 on download, and zero ACL/draft leaks."""
    monkeypatch.setenv("PB_SILENT_RAG", "true")
    client = TestClient(create_app())
    ctx = _seed_citations_fixture(client)
    proj = ctx["project_id"]

    # Inject a synthetic rogue memory referencing draft-roadmap + hr-salary-internal
    # to prove citation builder STILL blocks them via M9 ACL + approved_only even if retrieved.
    orig_search = pm_routes.mem.search

    async def _search_with_rogue_hits(*args, **kwargs):
        hits = list(await orig_search(*args, **kwargs))
        hits.append(
            {
                "id": "rogue_draft",
                "content": "Draft roadmap secret",
                "score": 0.99,
                "source_id": "__default__",
                "metadata": {
                    "doc_key": "draft-roadmap",
                    "doc_version": "v1.0.0",
                    "unit_heading": "Unapproved Plan",
                    "source_id": "__default__",
                    "branch": "main",
                },
            }
        )
        hits.append(
            {
                "id": "rogue_acl",
                "content": "HR salary secret",
                "score": 0.99,
                "source_id": "__default__",
                "metadata": {
                    "doc_key": "hr-salary-internal",
                    "doc_version": "v1.0.0",
                    "unit_heading": "Compensation Bands",
                    "source_id": "__default__",
                    "branch": "main",
                },
            }
        )
        hits.append(
            {
                "id": "rogue_traversal",
                "content": "Bad path",
                "score": 0.99,
                "source_id": "__default__",
                "metadata": {"doc_key": "../etc/passwd", "doc_version": "v1.0.0"},
            }
        )
        return hits

    monkeypatch.setattr(pm_routes.mem, "search", _search_with_rogue_hits)

    # 1. /pm/search as trainee
    r_search = client.post(
        "/pm/search",
        json={
            "project_id": proj,
            "query": "Zalo OA webhook payload schema onboarding",
            "branch": "main",
        },
        headers=ctx["trainee_headers"],
    )
    assert r_search.status_code == 200, r_search.text
    data = r_search.json()
    assert data["silent_rag"] is True
    assert data["source_memories"] == []

    doc_keys = {d["doc_key"] for d in data["source_documents"]}
    assert "zalo-miniapp-spec" in doc_keys
    assert "onboarding-guide" in doc_keys
    assert "hr-salary-internal" not in doc_keys
    assert "draft-roadmap" not in doc_keys
    assert "../etc/passwd" not in doc_keys

    cit = _find_citation(data["source_documents"], "zalo-miniapp-spec")
    assert cit["version"] == "v1.1.0"
    assert cit["status"] == "approved"
    assert cit["uploaded_by"] == "pm_01"
    assert cit["can_view"] is True
    assert cit["can_download"] is False
    assert cit["download_api"] is None
    # Superseded v1.0.0 is NOT exposed to approved_only trainee
    assert cit["version_count"] == 1
    assert cit["previous_version"] is None
    assert cit["has_changes"] is False
    assert cit["can_diff"] is False
    assert cit["diff_url"] is None

    # Onboarding doc MUST resolve to approved v1.0.0, NEVER draft v1.1.0
    onb = _find_citation(data["source_documents"], "onboarding-guide")
    assert onb["version"] == "v1.0.0"
    assert onb["can_download"] is False
    assert onb["download_api"] is None
    assert onb["version_count"] == 1
    assert onb["can_diff"] is False

    # Trainee CAN view approved doc via content_api (HTTP 200)
    r_view = client.get(cit["content_api"], headers=ctx["trainee_headers"])
    assert r_view.status_code == 200, r_view.text
    assert "webhook payload schema" in r_view.json()["markdown_content"].lower()

    # Trainee CANNOT download even when constructing the /download URL manually (HTTP 403)
    manual_dl_url = f"/sources/documents/zalo-miniapp-spec/versions/v1.1.0/download?project_id={proj}&branch=main"
    r_dl_blocked = client.get(manual_dl_url, headers=ctx["trainee_headers"])
    assert r_dl_blocked.status_code == 403, r_dl_blocked.text
    assert "export:download" in r_dl_blocked.json()["detail"]

    # Trainee CANNOT view unapproved draft v1.0.0 of draft-roadmap OR draft v1.1.0 of onboarding-guide
    r_draft_only = client.get(
        f"/sources/documents/draft-roadmap/versions/v1.0.0/content?project_id={proj}&branch=main",
        headers=ctx["trainee_headers"],
    )
    assert r_draft_only.status_code == 403, r_draft_only.text

    r_draft_newer = client.get(
        f"/sources/documents/onboarding-guide/versions/v1.1.0/content?project_id={proj}&branch=main",
        headers=ctx["trainee_headers"],
    )
    assert r_draft_newer.status_code == 403, r_draft_newer.text

    # 2. /pm/search/stream parity for trainee
    with client.stream(
        "POST",
        "/pm/search/stream",
        json={
            "project_id": proj,
            "query": "Zalo OA webhook payload schema",
            "branch": "main",
        },
        headers=ctx["trainee_headers"],
    ) as resp:
        assert resp.status_code == 200
        raw_sse = resp.read().decode("utf-8")

    events = _parse_sse_events(raw_sse)
    assert events[0][0] == "meta"
    assert events[-1][0] == "done"
    assert events[0][1]["source_memories"] == []
    s_keys = {d["doc_key"] for d in events[0][1]["source_documents"]}
    assert "zalo-miniapp-spec" in s_keys
    assert "hr-salary-internal" not in s_keys
    assert "draft-roadmap" not in s_keys
    s_cit = _find_citation(events[0][1]["source_documents"], "zalo-miniapp-spec")
    assert s_cit["can_view"] is True
    assert s_cit["can_download"] is False
    assert s_cit["download_api"] is None


def test_revoked_export_download_blocks_non_auditor_developer():
    """Any authenticated user without `export:download` (not just auditor/trainee) gets can_download=False and HTTP 403 on /download."""
    client = TestClient(create_app())
    ctx = _seed_citations_fixture(client)
    proj = ctx["project_id"]

    r_search = client.post(
        "/pm/search",
        json={
            "project_id": proj,
            "query": "Zalo OA webhook payload schema",
            "branch": "main",
        },
        headers=ctx["dev_nodl_headers"],
    )
    assert r_search.status_code == 200, r_search.text
    cit = _find_citation(r_search.json()["source_documents"], "zalo-miniapp-spec")
    assert cit["can_view"] is True
    assert cit["can_download"] is False
    assert cit["download_api"] is None

    # Content viewing still succeeds
    r_view = client.get(cit["content_api"], headers=ctx["dev_nodl_headers"])
    assert r_view.status_code == 200, r_view.text

    # Direct download blocked with HTTP 403
    r_dl = client.get(
        f"/sources/documents/zalo-miniapp-spec/versions/v1.1.0/download?project_id={proj}&branch=main",
        headers=ctx["dev_nodl_headers"],
    )
    assert r_dl.status_code == 403, r_dl.text
    assert "export:download" in r_dl.json()["detail"]


def test_anonymous_mode_allows_view_and_download_citations(
    monkeypatch: pytest.MonkeyPatch,
):
    """When PB_REQUIRE_REST_AUTH=false and caller is anonymous, citations allow view & download."""
    client = TestClient(create_app())
    ctx = _seed_citations_fixture(client)
    proj = ctx["project_id"]

    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.setattr(env, "require_rest_auth", False)

    r_search = client.post(
        "/pm/search",
        json={
            "project_id": proj,
            "query": "Zalo OA webhook payload schema",
            "branch": "main",
        },
    )
    assert r_search.status_code == 200, r_search.text
    data = r_search.json()
    assert data["silent_rag"] is True
    assert data["source_memories"] == []
    cit = _find_citation(data["source_documents"], "zalo-miniapp-spec")
    assert cit["can_view"] is True
    assert cit["can_download"] is True
    assert cit["download_api"] is not None
    assert client.get(cit["download_api"]).status_code == 200


def test_child_source_and_working_set_and_pinned_doc_citations():
    """Verify child source_id query parameter propagation, working set inclusion, and pinned version metadata."""
    client = TestClient(create_app())
    ctx = _seed_citations_fixture(client)
    proj = ctx["project_id"]

    # Ingest a child source doc
    asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename="webhook-worker.md",
            markdown_content=(
                "# Webhook Worker Design\n\n"
                "## Retry Backoff\n"
                "Exponential retry queue for Zalo webhook deliveries.\n"
            ),
            project_id=proj,
            branch="main",
            source_id="backend-api",
            author="dev_an",
            created_by_username="dev_an",
            doc_key="webhook-worker",
            doc_version="v1.0.0",
            scope="source",
            doc_role="spec",
            initial_status="active",
            title="Webhook Worker Design",
            folder_path="/services",
        )
    )

    # Create a working set containing zalo-miniapp-spec
    ws = doc_scope_engine.create_working_set(
        proj,
        name="Release Review",
        owner_username="dev_an",
        doc_keys=["zalo-miniapp-spec"],
        is_shared=False,
    )

    r_search = client.post(
        "/pm/search",
        json={
            "project_id": proj,
            "query": "Exponential retry queue",
            "branch": "main",
            "working_set_id": ws["id"],
            "doc_versions": {"zalo-miniapp-spec": "v1.0.0"},
        },
        headers=ctx["dev_headers"],
    )
    assert r_search.status_code == 200, r_search.text
    docs = r_search.json()["source_documents"]
    # Explicit pin to v1.0.0 must be preserved (no earlier previous_version)
    pinned_cit = _find_citation(docs, "zalo-miniapp-spec")
    assert pinned_cit["version"] == "v1.0.0"
    assert pinned_cit["uploaded_by"] == "ba_01"
    assert pinned_cit["previous_version"] is None
    assert pinned_cit["can_diff"] is False
    assert pinned_cit["diff_url"] is None

    # Child source doc must include source_id=backend-api in content_api/download_api and resolve 200
    r_child = client.post(
        "/pm/search",
        json={
            "project_id": proj,
            "query": "Exponential retry queue Zalo webhook deliveries",
            "branch": "main",
            "source_id": "backend-api",
            "use_active_working_set": False,
        },
        headers=ctx["dev_headers"],
    )
    assert r_child.status_code == 200, r_child.text
    child_cit = _find_citation(r_child.json()["source_documents"], "webhook-worker")
    assert child_cit["source_id"] == "backend-api"
    assert "source_id=backend-api" in child_cit["content_api"]
    assert "source_id=backend-api" in child_cit["download_api"]
    assert client.get(child_cit["content_api"], headers=ctx["dev_headers"]).status_code == 200
    assert client.get(child_cit["download_api"], headers=ctx["dev_headers"]).status_code == 200
