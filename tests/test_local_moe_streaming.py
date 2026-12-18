"""Wave 2 tests for Project-Brain v3.2.0 (`M3 local-moe-streaming-adapter` & `AC-SRAG-02`).

Covers:
- `OllamaAdapter.chat_stream()` via `httpx.MockTransport`:
  - incremental token yielding from NDJSON chunks
  - `PB_OLLAMA_THINK=false` & `PB_OLLAMA_MAX_TOKENS` payload flags
  - fallback to `thinking` when `content` is empty
  - explicit `TimeoutError` containing timeout duration and model name on `httpx.ReadTimeout` (`AC-MOE-02`)
- `sanitize_secret()` on blank-message `TimeoutError()` returns non-empty `"TimeoutError"`, plus secret redaction
- `AC-SRAG-02` / `INV-05`: `_compact_rag_memory_lines()` deduplication + `PB_RAG_MAX_MEM_CHARS` &
  `PB_RAG_MAX_CONTEXT_CHARS` bounds (even when first memory alone exceeds max_total), and
  `_build_rag_prompt()` Silent RAG non-leakage instruction
- `AC-MOE-01` / `INV-03`: `POST /pm/search/stream`, `POST /pm/generate-doc/stream`, and non-stream
  `POST /pm/search` SSE event ordering (`meta` -> `delta` -> `done`), `silent_rag` hiding,
  and timeout fallback (`fallback_reason` non-empty)
- Disconnect cancellation: `request.is_disconnected()` mid-stream immediately triggers upstream
  generator `aclose()` / `finally` cleanup
- `INV-06`: RBAC 401/403 before streaming starts, M9 Document ACL enforcement on stream, and
  secret redaction in SSE `error` / `fallback_reason`
- Static UI sanity check on `src/projectbrain/server/static/modules/pm_copilot.js`
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

import httpx
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from projectbrain.ai import runtime_settings as rt_mod
from projectbrain.ai.ollama import OllamaAdapter
from projectbrain.ai.runtime_settings import (
    _build_rag_prompt,
    _compact_rag_memory_lines,
    sanitize_secret,
)
from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.graphify_engine import (
    doc_governance as gov,
    doc_scope_engine,
    doc_versioning,
    learning_engine as le,
    qc_uat,
)
from projectbrain.graphify_engine.models import GraphDelta, GraphNode
from projectbrain.graphify_engine.store import get_graph_store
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

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PM_COPILOT_JS = _REPO_ROOT / "src" / "projectbrain" / "server" / "static" / "modules" / "pm_copilot.js"


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate SQLite master/tenant DBs, auth, AI env vars, and caches per test."""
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
        "GEMINI_API_KEY",
        "PB_GEMINI_KEY",
        "OPENAI_API_KEY",
        "MINIMAX_API_KEY",
        "PB_LOCAL_AI_URL",
        "PB_LOCAL_AI_API_KEY",
        "PB_OLLAMA_THINK",
        "OM_OLLAMA_THINK",
        "PB_OLLAMA_MAX_TOKENS",
        "OM_OLLAMA_MAX_TOKENS",
        "PB_OLLAMA_TIMEOUT",
        "OM_OLLAMA_TIMEOUT",
        "PB_SILENT_RAG",
        "PB_RAG_MAX_MEM_CHARS",
        "PB_RAG_MAX_CONTEXT_CHARS",
    )
    orig_os = {k: os.environ.get(k) for k in env_keys}
    for k in env_keys:
        monkeypatch.delenv(k, raising=False)

    ws = tmp_path / "moe_stream_ws"
    ws.mkdir(parents=True, exist_ok=True)
    blobs_dir = tmp_path / "doc_blobs"
    blobs_dir.mkdir(parents=True, exist_ok=True)
    master_db = tmp_path / "moe_stream_test.sqlite"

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
    monkeypatch.setenv("PB_SECRET_KEY", "test-moe-streaming-secret-key")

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


def _ndjson_bytes(*chunks: Dict[str, Any]) -> bytes:
    """Serialize Ollama NDJSON streaming chunks to bytes."""
    return "".join(json.dumps(c) + "\n" for c in chunks).encode("utf-8")


def _parse_sse_events(raw_body: str) -> List[Tuple[str, Dict[str, Any]]]:
    """Parse SSE text (`event:` + `data:` frames) into `(event_name, json_payload)` pairs."""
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


def _seed_streaming_project(
    client: TestClient,
    project_id: str = "proj_stream",
) -> Dict[str, Any]:
    """Seed rotated admin, authorized collaborator, portal-only client, docs, ACL deny, and graph nodes."""
    r_rot = client.post(
        "/auth/accounts/admin/rotate-token",
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert r_rot.status_code == 200, r_rot.text
    admin_headers = {"Authorization": f"Bearer {r_rot.json()['token']}"}

    # Internal collaborator with access to `project_id`
    collab_token = "pb_tok_pm_alice_stream"
    r_collab = client.post(
        "/auth/accounts",
        json={
            "username": "pm_alice",
            "token": collab_token,
            "role": "collaborator",
            "allowed_projects": project_id,
            "allowed_tools": "*",
            "password": "StrongPassword123!",
        },
        headers=admin_headers,
    )
    assert r_collab.status_code == 200, r_collab.text
    r_per = client.put(
        "/auth/personas/pm_alice",
        json={"primary_persona": "pm", "allowed_personas": ["pm", "qc"]},
        headers=admin_headers,
    )
    assert r_per.status_code == 200, r_per.text
    collab_headers = {"Authorization": f"Bearer {collab_token}"}

    # Unprofiled reader -> Q4 Option A maps to `client` + `portal:only`
    client_token = "pb_tok_client_portal_only"
    r_cli = client.post(
        "/auth/accounts",
        json={
            "username": "client_portal",
            "token": client_token,
            "role": "reader",
            "allowed_projects": project_id,
            "allowed_tools": "*",
            "password": "StrongPassword123!",
        },
        headers=admin_headers,
    )
    assert r_cli.status_code == 200, r_cli.text
    client_headers = {"Authorization": f"Bearer {client_token}"}

    # Authorized spec doc
    asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename="billing_policy.md",
            markdown_content=(
                "# Billing Policy\n\n"
                "## Refund Rules\n"
                "- REFUND_CAP_9000_VND applies per billing invoice.\n"
                "- Must validate invoice_status == settled before issuing refund.\n"
            ),
            project_id=project_id,
            branch="main",
            author="admin",
            doc_key="billing_policy",
            doc_version="v1.0.0",
            scope="project_shared",
            doc_role="spec",
            initial_status="active",
            title="Billing Policy",
            folder_path="/specs/billing",
            created_by_username="admin",
        )
    )

    # Confidential doc denied to pm_alice via M9 ACL
    asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename="hr_salary_secret.md",
            markdown_content=(
                "# Confidential HR Salary\n\n"
                "- TOP_SECRET_SALARY_MARKER_888 must never reach unauthorized stream responses.\n"
            ),
            project_id=project_id,
            branch="main",
            author="admin",
            doc_key="hr_salary_secret",
            doc_version="v1.0.0",
            scope="project_shared",
            doc_role="spec",
            initial_status="active",
            title="HR Salary Secret",
            folder_path="/hr",
            created_by_username="admin",
        )
    )
    doc_scope_engine.grant_document_access(
        project_id,
        subject_type="username",
        subject_value="pm_alice",
        target_type="doc_key",
        target_value="hr_salary_secret",
        effect="deny",
        access_level="read",
        granted_by_username="admin",
        notes="Deny confidential HR doc",
    )

    store = get_graph_store(project_id=project_id)
    try:
        delta = GraphDelta(
            project_id=project_id,
            branch="main",
            nodes=[
                GraphNode(
                    id="code::BillingService::process_refund",
                    project_id=project_id,
                    label="process_refund",
                    file_type="code",
                    source_file="src/services/billing_service.py",
                    metadata={
                        "kind": "function",
                        "signature": "def process_refund(invoice_id: str, amount: int)",
                    },
                )
            ],
            edges=[],
            synced_files=[{"file_path": "src/services/billing_service.py"}],
        )
        store.sync_branch_delta(project_id, "main", delta)
    finally:
        store.close()

    return {
        "project_id": project_id,
        "admin_headers": admin_headers,
        "collab_headers": collab_headers,
        "client_headers": client_headers,
    }


# =====================================================================
# 2a. OllamaAdapter.chat_stream() tests (httpx.MockTransport)
# =====================================================================


def test_ollama_chat_stream_incremental_tokens_and_env_flags(monkeypatch: pytest.MonkeyPatch):
    """chat_stream() yields incremental NDJSON tokens and sends think=false & num_predict."""
    monkeypatch.setenv("PB_OLLAMA_THINK", "false")
    monkeypatch.setenv("PB_OLLAMA_MAX_TOKENS", "512")

    captured: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        body = _ndjson_bytes(
            {"message": {"role": "assistant", "content": "Hello "}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": False},
            {"message": {"role": "assistant", "content": "MoE "}, "done": False},
            {"message": {"role": "assistant", "content": "stream!"}, "done": True},
        )
        return httpx.Response(200, content=body)

    async def _run():
        adapter = OllamaAdapter(
            base_url="http://mock-ollama:11434",
            timeout=15.0,
            transport=httpx.MockTransport(handler),
        )
        tokens: List[str] = []
        async for tok in adapter.chat_stream(
            [{"role": "user", "content": "Hi"}],
            model="qwen3.5:35b-a3b",
        ):
            tokens.append(tok)
        return tokens

    tokens = asyncio.run(_run())
    assert tokens == ["Hello ", "MoE ", "stream!"]
    assert len(captured) == 1
    req_json = captured[0]
    assert req_json["model"] == "qwen3.5:35b-a3b"
    assert req_json["stream"] is True
    assert req_json["think"] is False
    assert req_json["options"]["num_predict"] == 512


def test_ollama_chat_stream_thinking_fallback_when_content_empty():
    """chat_stream() falls back to accumulated thinking chunks when content is empty."""

    def handler(_request: httpx.Request) -> httpx.Response:
        body = _ndjson_bytes(
            {"message": {"role": "assistant", "content": "", "thinking": "Step 1. "}, "done": False},
            {"message": {"role": "assistant", "content": "", "thinking": "Final answer."}, "done": True},
        )
        return httpx.Response(200, content=body)

    async def _run():
        adapter = OllamaAdapter(
            base_url="http://mock-ollama:11434",
            timeout=10.0,
            transport=httpx.MockTransport(handler),
        )
        return [
            tok
            async for tok in adapter.chat_stream(
                [{"role": "user", "content": "Reason"}],
                model="qwen3.5:35b-a3b",
            )
        ]

    tokens = asyncio.run(_run())
    assert tokens == ["Step 1. Final answer."]


def test_ollama_chat_stream_read_timeout_raises_diagnostic_timeout_error():
    """AC-MOE-02: httpx.ReadTimeout raises TimeoutError with timeout duration and model name."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out reading stream", request=request)

    async def _run():
        adapter = OllamaAdapter(
            base_url="http://mock-ollama:11434",
            timeout=45.0,
            transport=httpx.MockTransport(handler),
        )
        async for _ in adapter.chat_stream(
            [{"role": "user", "content": "Slow query"}],
            model="qwen3.5-35b-a3b-pb",
        ):
            pass

    with pytest.raises(TimeoutError) as exc_info:
        asyncio.run(_run())

    msg = str(exc_info.value)
    assert msg.strip() != ""
    assert "45" in msg
    assert "qwen3.5-35b-a3b-pb" in msg


# =====================================================================
# 2b. sanitize_secret() diagnostics & redaction tests
# =====================================================================


def test_sanitize_secret_blank_timeout_error_and_token_redaction():
    """sanitize_secret(TimeoutError()) returns 'TimeoutError', never '', and redacts secrets."""
    diag = sanitize_secret(TimeoutError())
    assert diag == "TimeoutError"
    assert diag != ""

    blank_exc = ValueError("   ")
    assert sanitize_secret(blank_exc) == "ValueError"

    leaked = (
        "Stream failed: Authorization: Bearer eyJhbGciOi.secret_jwt_123 "
        "key=AIzaSyDummyGoogleKey123456 sk-proj-secret-abcdef123456 custom_secret_val"
    )
    cleaned = sanitize_secret(leaked, "custom_secret_val")
    assert "secret_jwt_123" not in cleaned
    assert "AIzaSyDummyGoogleKey123456" not in cleaned
    assert "sk-proj-secret-abcdef123456" not in cleaned
    assert "custom_secret_val" not in cleaned
    assert "[REDACTED]" in cleaned


# =====================================================================
# 2c. AC-SRAG-02 / INV-05: Context Budgeter & Silent RAG Prompt tests
# =====================================================================


def test_compact_rag_memory_lines_dedup_and_budget_enforcement(monkeypatch: pytest.MonkeyPatch):
    """INV-05 / AC-SRAG-02: deduplicates memories and bounds total chars <= PB_RAG_MAX_CONTEXT_CHARS."""
    monkeypatch.setenv("PB_RAG_MAX_MEM_CHARS", "750")
    monkeypatch.setenv("PB_RAG_MAX_CONTEXT_CHARS", "4000")

    # 10 large memories averaging ~2500 chars + duplicates with whitespace/case differences
    long_base = "Billing settlement requires dual verification. " * 55
    memories = [
        {
            "primary_sector": "semantic",
            "tags": "billing",
            "content": f"Memory {i}: " + long_base,
        }
        for i in range(10)
    ]
    # Add near-identical whitespace/case duplicates of Memory 0 and Memory 1
    memories.insert(
        1,
        {
            "primary_sector": "semantic",
            "tags": "billing",
            "content": ("   memory 0:   " + long_base).upper(),
        },
    )
    memories.insert(
        3,
        {
            "primary_sector": "episodic",
            "tags": "dup",
            "content": "Memory 1: " + long_base.replace(" ", "  "),
        },
    )

    lines = _compact_rag_memory_lines(memories, include_tags=True)
    joined = "\n".join(lines)
    assert len(joined) <= 4000
    assert len(lines) < 10
    # Memory 0 must appear only once (deduplicated)
    assert sum(1 for ln in lines if "memory 0:" in ln.lower()) == 1
    assert sum(1 for ln in lines if "memory 1:" in ln.lower()) == 1
    # Each line clipped near PB_RAG_MAX_MEM_CHARS (+ header prefix)
    for ln in lines:
        assert len(ln) <= 850


def test_compact_rag_memory_lines_caps_even_when_first_memory_exceeds_max_total(
    monkeypatch: pytest.MonkeyPatch,
):
    """INV-05: even if the very first memory exceeds PB_RAG_MAX_CONTEXT_CHARS, it is strictly capped."""
    monkeypatch.setenv("PB_RAG_MAX_MEM_CHARS", "0")
    monkeypatch.setenv("PB_RAG_MAX_CONTEXT_CHARS", "300")

    huge_mem = [{"primary_sector": "semantic", "tags": "huge", "content": "X" * 2000}]
    lines = _compact_rag_memory_lines(huge_mem, include_tags=True)
    assert len(lines) == 1
    assert len(lines[0]) <= 300
    assert lines[0].endswith("…")


def test_build_rag_prompt_silent_rag_non_leakage_and_nonce_wrapping(
    monkeypatch: pytest.MonkeyPatch,
):
    """INV-03 / INV-06: _build_rag_prompt forbids internal RAG term leakage and wraps in nonce tags."""
    monkeypatch.setenv("PB_RAG_MAX_MEM_CHARS", "750")
    monkeypatch.setenv("PB_RAG_MAX_CONTEXT_CHARS", "4000")

    prompt = _build_rag_prompt(
        "Explain billing refund policy",
        [{"primary_sector": "semantic", "tags": "billing", "content": "Refund cap is 9000 VND."}],
        [{"label": "process_refund", "kind": "function", "source_file": "billing_service.py"}],
    )
    assert "NEVER mention internal retrieval terms" in prompt
    assert '"RAG"' in prompt
    assert '"memory chunk"' in prompt
    assert '"vector score"' in prompt
    assert '"memory sector"' in prompt
    assert re.search(r"<pb_doc_nonce_[0-9a-f]+>", prompt) is not None
    assert re.search(r"</pb_doc_nonce_[0-9a-f]+>", prompt) is not None


# =====================================================================
# 2d. AC-MOE-01 / INV-03: SSE streaming & Silent RAG hiding tests
# =====================================================================


def test_pm_search_stream_and_generate_doc_stream_sse_sequence_and_silent_rag(
    monkeypatch: pytest.MonkeyPatch,
):
    """AC-MOE-01 / INV-03: /pm/search/stream & /pm/generate-doc/stream emit meta->delta->done & honor PB_SILENT_RAG."""
    client = TestClient(create_app())
    ctx = _seed_streaming_project(client, "proj_sse_seq")

    # Configure Ollama provider & inject MockTransport via OllamaAdapter._client
    r_ai = client.put(
        "/pm/ai-settings",
        json={"provider": "ollama", "ollama_model": "qwen3.5-35b-a3b-pb", "fallback_to_local_rag": True},
        headers=ctx["admin_headers"],
    )
    assert r_ai.status_code == 200, r_ai.text

    def ollama_handler(_request: httpx.Request) -> httpx.Response:
        body = _ndjson_bytes(
            {"message": {"role": "assistant", "content": "Refund cap "}, "done": False},
            {"message": {"role": "assistant", "content": "is 9000 VND."}, "done": True},
        )
        return httpx.Response(200, content=body)

    mock_transport = httpx.MockTransport(ollama_handler)
    monkeypatch.setattr(
        OllamaAdapter,
        "_client",
        lambda self, timeout=None: httpx.AsyncClient(
            timeout=self.timeout if timeout is None else float(timeout),
            transport=mock_transport,
        ),
    )

    # 1. PB_SILENT_RAG=true -> /pm/search/stream hides source_memories in meta, streams delta->done
    monkeypatch.setenv("PB_SILENT_RAG", "true")
    with client.stream(
        "POST",
        "/pm/search/stream",
        json={
            "project_id": ctx["project_id"],
            "query": "What is the refund cap?",
            "branch": "main",
            "include_source_code": True,
        },
        headers=ctx["collab_headers"],
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        raw_sse = resp.read().decode("utf-8")

    events = _parse_sse_events(raw_sse)
    names = [name for name, _ in events]
    assert names[0] == "meta"
    assert names[-1] == "done"
    assert all(n == "delta" for n in names[1:-1])
    assert len(names[1:-1]) == 2

    meta_payload = events[0][1]
    assert meta_payload["silent_rag"] is True
    assert meta_payload["source_memories"] == []
    assert any(g.get("label") == "process_refund" for g in meta_payload["graph_matches"])

    done_payload = events[-1][1]
    assert done_payload["silent_rag"] is True
    assert done_payload["results"] == "Refund cap is 9000 VND."
    assert done_payload["provider_used"] == "ollama"
    assert done_payload["model_used"] == "qwen3.5-35b-a3b-pb"

    # 2. Non-stream POST /pm/search includes "silent_rag": True when PB_SILENT_RAG=true
    r_non_stream = client.post(
        "/pm/search",
        json={
            "project_id": ctx["project_id"],
            "query": "What is the refund cap?",
            "branch": "main",
        },
        headers=ctx["collab_headers"],
    )
    assert r_non_stream.status_code == 200, r_non_stream.text
    non_stream_data = r_non_stream.json()
    assert non_stream_data["silent_rag"] is True
    assert isinstance(non_stream_data["source_memories"], list)

    # 3. PB_SILENT_RAG=false -> /pm/generate-doc/stream exposes source_memories in meta and streams tokens
    monkeypatch.setenv("PB_SILENT_RAG", "false")
    with client.stream(
        "POST",
        "/pm/generate-doc/stream",
        json={
            "project_id": ctx["project_id"],
            "prompt": "Draft refund policy PRD",
            "template_key": "prd",
            "branch": "main",
            "include_source_code": True,
        },
        headers=ctx["collab_headers"],
    ) as resp_doc:
        assert resp_doc.status_code == 200
        assert resp_doc.headers["content-type"].startswith("text/event-stream")
        raw_doc_sse = resp_doc.read().decode("utf-8")

    doc_events = _parse_sse_events(raw_doc_sse)
    doc_names = [name for name, _ in doc_events]
    assert doc_names[0] == "meta"
    assert doc_names[-1] == "done"
    assert "delta" in doc_names[1:-1]
    assert doc_events[0][1]["silent_rag"] is False
    assert len(doc_events[0][1]["source_memories"]) >= 1
    assert doc_events[-1][1]["document"] == "Refund cap is 9000 VND."
    assert doc_events[-1][1]["silent_rag"] is False


def test_pm_search_stream_timeout_fallback_records_sanitized_reason(
    monkeypatch: pytest.MonkeyPatch,
):
    """AC-MOE-02: ReadTimeout during /pm/search/stream falls back to Local RAG with non-empty fallback_reason."""
    client = TestClient(create_app())
    ctx = _seed_streaming_project(client, "proj_sse_timeout")
    monkeypatch.setenv("PB_OLLAMA_TIMEOUT", "30")
    monkeypatch.setenv("PB_SILENT_RAG", "true")

    r_ai = client.put(
        "/pm/ai-settings",
        json={"provider": "ollama", "ollama_model": "qwen3.5-35b-a3b-pb", "fallback_to_local_rag": True},
        headers=ctx["admin_headers"],
    )
    assert r_ai.status_code == 200, r_ai.text

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("stream read timeout", request=request)

    mock_transport = httpx.MockTransport(timeout_handler)
    monkeypatch.setattr(
        OllamaAdapter,
        "_client",
        lambda self, timeout=None: httpx.AsyncClient(
            timeout=self.timeout if timeout is None else float(timeout),
            transport=mock_transport,
        ),
    )

    with client.stream(
        "POST",
        "/pm/search/stream",
        json={
            "project_id": ctx["project_id"],
            "query": "What is the refund cap?",
            "branch": "main",
        },
        headers=ctx["collab_headers"],
    ) as resp:
        assert resp.status_code == 200
        raw_sse = resp.read().decode("utf-8")

    events = _parse_sse_events(raw_sse)
    assert events[-1][0] == "done"
    done_data = events[-1][1]
    assert done_data["provider_used"] == "local_rag"
    assert done_data["fallback_reason"]
    assert "30" in done_data["fallback_reason"]
    assert "qwen3.5-35b-a3b-pb" in done_data["fallback_reason"]
    assert "REFUND_CAP_9000_VND" in done_data["results"]


# =====================================================================
# 2e. Disconnect cancellation test
# =====================================================================


def test_pm_search_stream_disconnect_closes_upstream_generator_immediately(
    monkeypatch: pytest.MonkeyPatch,
):
    """When request.is_disconnected() returns True mid-stream, upstream generator aclose()/finally runs immediately."""
    client = TestClient(create_app())
    ctx = _seed_streaming_project(client, "proj_sse_disc")

    # Use a real Starlette Request over an ASGI scope with mocked is_disconnected()
    disconnect_calls = 0
    upstream_state = {"yielded": 0, "closed": False}

    async def fake_is_disconnected() -> bool:
        nonlocal disconnect_calls
        disconnect_calls += 1
        # Connected on meta check (#1) and first delta (#2), disconnected on second delta (#3)
        return disconnect_calls >= 3

    fake_request = Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/pm/search/stream",
            "raw_path": b"/pm/search/stream",
            "query_string": b"",
            "headers": [
                (b"authorization", ctx["collab_headers"]["Authorization"].encode("latin-1")),
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
    )
    monkeypatch.setattr(fake_request, "is_disconnected", fake_is_disconnected)

    async def fake_upstream_stream(*args, **kwargs) -> AsyncIterator[Dict[str, Any]]:
        try:
            upstream_state["yielded"] += 1
            yield {"event": "delta", "text": "chunk-1 "}
            upstream_state["yielded"] += 1
            yield {"event": "delta", "text": "chunk-2 "}
            upstream_state["yielded"] += 1
            yield {"event": "done", "answer": "chunk-1 chunk-2 ", "provider_used": "ollama"}
        finally:
            upstream_state["closed"] = True

    monkeypatch.setattr(pm_routes, "run_rag_chat_stream", fake_upstream_stream)

    async def _consume_until_disconnect():
        req_model = pm_routes.PMSearchRequest(
            project_id=ctx["project_id"],
            query="refund policy",
            branch="main",
        )
        response = await pm_routes.pm_search_stream(req_model, fake_request)
        collected: List[str] = []
        async for frame in response.body_iterator:
            collected.append(frame.decode("utf-8") if isinstance(frame, bytes) else str(frame))
        return "".join(collected)

    raw_sse = asyncio.run(_consume_until_disconnect())
    events = _parse_sse_events(raw_sse)
    event_names = [n for n, _ in events]

    assert event_names == ["meta", "delta"]
    assert events[1][1]["text"] == "chunk-1 "
    assert upstream_state["closed"] is True
    assert upstream_state["yielded"] == 2


# =====================================================================
# 2f. INV-06: Security, RBAC 401/403, M9 ACL & secret redaction tests
# =====================================================================


def test_stream_endpoints_enforce_rbac_401_403_and_m9_acl_parity(
    monkeypatch: pytest.MonkeyPatch,
):
    """INV-06: unauthenticated (401), unauthorized/portal:only (403) before streaming; M9 ACL filters stream."""
    client = TestClient(create_app())
    ctx = _seed_streaming_project(client, "proj_sse_acl")
    monkeypatch.setenv("PB_SILENT_RAG", "false")

    # 1. Unauthenticated -> HTTP 401 before streaming starts
    for path, body in (
        ("/pm/search/stream", {"project_id": ctx["project_id"], "query": "refund"}),
        ("/pm/generate-doc/stream", {"project_id": ctx["project_id"], "prompt": "PRD", "template_key": "prd"}),
    ):
        r_unauth = client.post(path, json=body)
        assert r_unauth.status_code == 401, f"Expected 401 on {path}, got {r_unauth.status_code}"
        assert not r_unauth.headers.get("content-type", "").startswith("text/event-stream")

    # 2. Portal-only client -> HTTP 403 before streaming starts
    for path, body in (
        ("/pm/search/stream", {"project_id": ctx["project_id"], "query": "refund"}),
        ("/pm/generate-doc/stream", {"project_id": ctx["project_id"], "prompt": "PRD", "template_key": "prd"}),
    ):
        r_portal = client.post(path, json=body, headers=ctx["client_headers"])
        assert r_portal.status_code == 403, f"Expected 403 for portal:only on {path}, got {r_portal.status_code}"
        assert not r_portal.headers.get("content-type", "").startswith("text/event-stream")

    # 3. Collaborator scoped to `proj_sse_acl` requesting another project -> HTTP 403
    r_cross_proj = client.post(
        "/pm/search/stream",
        json={"project_id": "other_forbidden_project", "query": "refund"},
        headers=ctx["collab_headers"],
    )
    assert r_cross_proj.status_code == 403

    # 4. M9 Document ACL on /pm/search/stream: denied doc_key `hr_salary_secret` never leaks
    with client.stream(
        "POST",
        "/pm/search/stream",
        json={
            "project_id": ctx["project_id"],
            "query": "Confidential HR Salary",
            "branch": "main",
            "doc_versions": {
                "billing_policy": "v1.0.0",
                "hr_salary_secret": "v1.0.0",
            },
        },
        headers=ctx["collab_headers"],
    ) as resp_acl:
        assert resp_acl.status_code == 200
        raw_acl_sse = resp_acl.read().decode("utf-8")

    assert "TOP_SECRET_SALARY_MARKER_888" not in raw_acl_sse
    acl_events = _parse_sse_events(raw_acl_sse)
    meta_ev = acl_events[0][1]
    assert [p["doc_key"] for p in meta_ev["pinned_documents"]] == ["billing_policy"]
    assert all(
        "TOP_SECRET_SALARY_MARKER_888" not in str(m.get("content") or "")
        for m in meta_ev["source_memories"]
    )


def test_stream_errors_redact_secret_tokens(monkeypatch: pytest.MonkeyPatch):
    """INV-06: secret tokens in upstream stream failures are redacted via sanitize_secret in SSE error events."""
    client = TestClient(create_app())
    ctx = _seed_streaming_project(client, "proj_sse_secret")

    # Disable fallback_to_local_rag so stream yields an explicit `error` SSE event
    r_ai = client.put(
        "/pm/ai-settings",
        json={"provider": "ollama", "ollama_model": "qwen3.5-35b-a3b-pb", "fallback_to_local_rag": False},
        headers=ctx["admin_headers"],
    )
    assert r_ai.status_code == 200, r_ai.text
    monkeypatch.setenv("PB_LOCAL_AI_API_KEY", "local_secret_987654321")

    async def leaky_stream(*args, **kwargs) -> AsyncIterator[Dict[str, Any]]:
        raise RuntimeError(
            "Upstream failure Bearer eySecretBearerTok123 sk-live-abcdef12345678 "
            "AIzaSyLeakTest1234567890 local_secret_987654321"
        )
        yield {}  # pragma: no cover

    monkeypatch.setattr(pm_routes, "run_rag_chat_stream", leaky_stream)

    with client.stream(
        "POST",
        "/pm/search/stream",
        json={"project_id": ctx["project_id"], "query": "billing refund", "branch": "main"},
        headers=ctx["collab_headers"],
    ) as resp:
        assert resp.status_code == 200
        raw_sse = resp.read().decode("utf-8")

    assert "eySecretBearerTok123" not in raw_sse
    assert "sk-live-abcdef12345678" not in raw_sse
    assert "AIzaSyLeakTest1234567890" not in raw_sse
    assert "local_secret_987654321" not in raw_sse

    events = _parse_sse_events(raw_sse)
    assert events[-1][0] == "error"
    assert "[REDACTED]" in events[-1][1]["error"]
    assert events[-1][1]["detail"] == events[-1][1]["error"]
    assert "[REDACTED]" in events[-1][1]["detail"]

    # Also verify /pm/generate-doc/stream SSE error event parity (`detail` + `error` redacted)
    monkeypatch.setattr(pm_routes, "run_pm_doc_generation_stream", leaky_stream)
    with client.stream(
        "POST",
        "/pm/generate-doc/stream",
        json={
            "project_id": ctx["project_id"],
            "prompt": "Draft PRD",
            "template_key": "prd",
            "branch": "main",
        },
        headers=ctx["collab_headers"],
    ) as resp_doc:
        assert resp_doc.status_code == 200
        raw_doc_sse = resp_doc.read().decode("utf-8")

    assert "eySecretBearerTok123" not in raw_doc_sse
    assert "sk-live-abcdef12345678" not in raw_doc_sse
    assert "AIzaSyLeakTest1234567890" not in raw_doc_sse
    assert "local_secret_987654321" not in raw_doc_sse
    doc_events = _parse_sse_events(raw_doc_sse)
    assert doc_events[-1][0] == "error"
    assert "[REDACTED]" in doc_events[-1][1]["error"]
    assert doc_events[-1][1]["detail"] == doc_events[-1][1]["error"]


def test_pm_generate_doc_and_stream_read_only_guard_on_save_as_doc(
    monkeypatch: pytest.MonkeyPatch,
):
    """V32-SEC-06: PB_READ_ONLY=true returns HTTP 403 when save_as_doc=True on /pm/generate-doc and /pm/generate-doc/stream."""
    client = TestClient(create_app())
    ctx = _seed_streaming_project(client, "proj_pm_readonly")
    r_ai = client.put(
        "/pm/ai-settings",
        json={"provider": "local_rag", "fallback_to_local_rag": True},
        headers=ctx["admin_headers"],
    )
    assert r_ai.status_code == 200, r_ai.text
    monkeypatch.setenv("PB_READ_ONLY", "true")

    for path in ("/pm/generate-doc", "/pm/generate-doc/stream"):
        resp = client.post(
            path,
            json={
                "project_id": ctx["project_id"],
                "prompt": "Draft billing policy PRD",
                "template_key": "prd",
                "branch": "main",
                "save_as_doc": True,
                "doc_key": "blocked_ro_prd",
            },
            headers=ctx["collab_headers"],
        )
        assert resp.status_code == 403, f"Expected 403 on {path} when PB_READ_ONLY=true, got {resp.status_code}: {resp.text}"
        assert "read-only" in resp.json()["detail"].lower()
        assert not resp.headers.get("content-type", "").startswith("text/event-stream")

    # Read-only mode must still allow non-persisting doc generation (`save_as_doc=False`)
    r_ok = client.post(
        "/pm/generate-doc",
        json={
            "project_id": ctx["project_id"],
            "prompt": "Draft billing policy PRD",
            "template_key": "prd",
            "branch": "main",
            "save_as_doc": False,
        },
        headers=ctx["collab_headers"],
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["saved_doc"] is None


# =====================================================================
# 2g. Static UI sanity check on pm_copilot.js
# =====================================================================


def test_pm_copilot_js_static_streaming_silent_rag_and_xss_safety():
    """Verify pm_copilot.js implements consumeSsePost, AbortController, renderSafeMarkdown, silent_rag, and no raw innerHTML=res.results."""
    js_src = _PM_COPILOT_JS.read_text(encoding="utf-8")

    assert "function consumeSsePost(" in js_src
    assert "new AbortController()" in js_src
    assert "PBWorkbench.renderSafeMarkdown(" in js_src
    assert "silent_rag" in js_src
    assert "'/pm/search/stream'" in js_src
    assert "'/pm/generate-doc/stream'" in js_src
    assert "parsed?.error" in js_src
    assert "#pcopContinueDocBtn" in js_src
    assert "continue_from_text" in js_src
    assert "continuations_used" in js_src

    # Ensure Silent RAG hides the source_memories accordion
    assert re.search(r"const\s+silentRag\s*=\s*Boolean\(state\.aiSettings\?\.silent_rag\s*\|\|\s*res\?\.silent_rag\)", js_src)
    assert re.search(r"const\s+docsSectionHtml\s*=\s*silentRag\s*\?\s*''", js_src)

    # Ensure no raw unescaped innerHTML assignment from LLM output fields
    assert re.search(r"\.innerHTML\s*=\s*[^;\n]*\bres\.(results|answer|document)\b", js_src) is None
    for match in re.finditer(r"\.innerHTML\s*=\s*([^\n;]+)", js_src):
        rhs = match.group(1)
        assert "res.results" not in rhs
        assert "res.answer" not in rhs
        assert "res.document" not in rhs


# =====================================================================
# 3. Auto-Continuation (done_reason='length') & Partial Draft Checkpoint
# =====================================================================


def test_ollama_auto_continuation_stream_and_chat_overlap_trim(monkeypatch: pytest.MonkeyPatch):
    """OllamaAdapter.chat_stream & chat auto-continue on done_reason='length' and trim seam overlap."""
    monkeypatch.setenv("PB_OLLAMA_MAX_CONTINUATIONS", "2")
    monkeypatch.setenv("PB_OLLAMA_CONTINUATION_TAIL_CHARS", "400")

    stream_requests: List[Dict[str, Any]] = []

    def stream_handler(request: httpx.Request) -> httpx.Response:
        req_json = json.loads(request.content.decode("utf-8"))
        stream_requests.append(req_json)
        hop = len(stream_requests)
        if hop == 1:
            body = _ndjson_bytes(
                {"message": {"role": "assistant", "content": "Section 1: Overview.\n"}, "done": False},
                {"message": {"role": "assistant", "content": "Section 2: "}, "done": True, "done_reason": "length"},
            )
        elif hop == 2:
            # Simulates repeated tail "Section 2: " at start of continuation turn
            body = _ndjson_bytes(
                {"message": {"role": "assistant", "content": "Section 2: Architecture details.\n"}, "done": False},
                {"message": {"role": "assistant", "content": "End of spec."}, "done": True, "done_reason": "stop"},
            )
        else:
            raise AssertionError(f"Unexpected continuation hop {hop}")
        return httpx.Response(200, content=body)

    async def _run_stream():
        adapter = OllamaAdapter(
            base_url="http://mock-ollama:11434",
            timeout=15.0,
            transport=httpx.MockTransport(stream_handler),
        )
        chunks = [
            tok
            async for tok in adapter.chat_stream(
                [{"role": "user", "content": "Write spec"}],
                model="qwen3.5-2b-pb",
            )
        ]
        return "".join(chunks), adapter.last_generation_meta

    stitched, meta = asyncio.run(_run_stream())
    assert len(stream_requests) == 2
    assert stream_requests[1]["messages"][1]["role"] == "assistant"
    assert "Section 2: " in stream_requests[1]["messages"][1]["content"]
    assert stitched == "Section 1: Overview.\nSection 2: Architecture details.\nEnd of spec."
    assert meta["continuations_used"] == 1
    assert meta["segments"] == 2
    assert meta["done_reason"] == "stop"
    assert meta["truncated"] is False

    chat_requests: List[Dict[str, Any]] = []

    def chat_handler(request: httpx.Request) -> httpx.Response:
        chat_requests.append(json.loads(request.content.decode("utf-8")))
        if len(chat_requests) == 1:
            return httpx.Response(
                200,
                json={"message": {"role": "assistant", "content": "Part A. Last phrase"}, "done": True, "done_reason": "length"},
            )
        return httpx.Response(
            200,
            json={"message": {"role": "assistant", "content": "Last phrase continues cleanly."}, "done": True, "done_reason": "stop"},
        )

    async def _run_chat():
        adapter = OllamaAdapter(
            base_url="http://mock-ollama:11434",
            timeout=15.0,
            transport=httpx.MockTransport(chat_handler),
        )
        text = await adapter.chat([{"role": "user", "content": "Write"}], model="qwen3.5-2b-pb")
        return text, adapter.last_generation_meta

    chat_text, chat_meta = asyncio.run(_run_chat())
    assert len(chat_requests) == 2
    assert chat_text == "Part A. Last phrase continues cleanly."
    assert chat_meta["continuations_used"] == 1
    assert chat_meta["truncated"] is False


def test_pm_generate_doc_stream_continue_from_text_and_partial_draft_checkpoint(
    monkeypatch: pytest.MonkeyPatch,
):
    """PM Doc Gen stream stitches continue_from_text and saves partial draft checkpoint when aborted mid-stream."""
    client = TestClient(create_app())
    ctx = _seed_streaming_project(client, "proj_cont_ckpt")

    r_ai = client.put(
        "/pm/ai-settings",
        json={"provider": "ollama", "ollama_model": "qwen3.5-2b-pb", "fallback_to_local_rag": False},
        headers=ctx["admin_headers"],
    )
    assert r_ai.status_code == 200, r_ai.text

    def fail_mid_stream_handler(request: httpx.Request) -> httpx.Response:
        # Yield partial NDJSON then raise network error mid-stream
        class _PartialStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _ndjson_bytes(
                    {"message": {"role": "assistant", "content": "# Partial SRS\n## 1. Intro\nStarted text."}, "done": False}
                )
                raise httpx.ReadError("simulated socket drop", request=request)

        return httpx.Response(200, stream=_PartialStream())

    transport_fail = httpx.MockTransport(fail_mid_stream_handler)
    monkeypatch.setattr(
        OllamaAdapter,
        "_client",
        lambda self, timeout=None: httpx.AsyncClient(
            timeout=self.timeout if timeout is None else float(timeout),
            transport=transport_fail,
        ),
    )

    with client.stream(
        "POST",
        "/pm/generate-doc/stream",
        json={
            "project_id": ctx["project_id"],
            "prompt": "Write SRS",
            "template_key": "srs",
            "branch": "main",
            "save_as_doc": True,
            "doc_key": "srs-checkpoint-test",
            "title": "SRS Checkpoint Test",
            "scope": "project_shared",
        },
        headers=ctx["collab_headers"],
    ) as resp_fail:
        assert resp_fail.status_code == 200
        raw_fail = resp_fail.read().decode("utf-8")

    fail_events = _parse_sse_events(raw_fail)
    err_ev = [p for n, p in fail_events if n == "error"]
    assert len(err_ev) == 1
    assert err_ev[0].get("saved_draft_checkpoint") is not None
    assert err_ev[0]["saved_draft_checkpoint"]["approval_status"] == "draft"
    assert err_ev[0]["saved_draft_checkpoint"]["doc_key"] == "srs-checkpoint-test"

    # Now resume from that partial draft via continue_from_text -> stitches cleanly & persists new version
    captured_cont_msgs: List[List[Dict[str, Any]]] = []

    def resume_handler(request: httpx.Request) -> httpx.Response:
        req_json = json.loads(request.content.decode("utf-8"))
        captured_cont_msgs.append(req_json["messages"])
        body = _ndjson_bytes(
            {"message": {"role": "assistant", "content": "Started text.\n## 2. Details\nCompleted."}, "done": True, "done_reason": "stop"}
        )
        return httpx.Response(200, content=body)

    transport_resume = httpx.MockTransport(resume_handler)
    monkeypatch.setattr(
        OllamaAdapter,
        "_client",
        lambda self, timeout=None: httpx.AsyncClient(
            timeout=self.timeout if timeout is None else float(timeout),
            transport=transport_resume,
        ),
    )

    with client.stream(
        "POST",
        "/pm/generate-doc/stream",
        json={
            "project_id": ctx["project_id"],
            "prompt": "Write SRS",
            "template_key": "srs",
            "branch": "main",
            "save_as_doc": True,
            "doc_key": "srs-checkpoint-test",
            "title": "SRS Checkpoint Test",
            "scope": "project_shared",
            "continue_from_text": "# Partial SRS\n## 1. Intro\nStarted text.",
        },
        headers=ctx["collab_headers"],
    ) as resp_resume:
        assert resp_resume.status_code == 200
        raw_resume = resp_resume.read().decode("utf-8")

    resume_events = _parse_sse_events(raw_resume)
    deltas = "".join(p["text"] for n, p in resume_events if n == "delta")
    done_p = [p for n, p in resume_events if n == "done"][0]
    assert len(captured_cont_msgs) == 1
    assert captured_cont_msgs[0][1]["role"] == "assistant"
    assert deltas == "\n## 2. Details\nCompleted."
    assert done_p["document"] == "# Partial SRS\n## 1. Intro\nStarted text.\n## 2. Details\nCompleted."
    assert done_p["saved_doc"] is not None
    assert done_p["saved_doc"]["doc_key"] == "srs-checkpoint-test"
    assert done_p["truncated"] is False
