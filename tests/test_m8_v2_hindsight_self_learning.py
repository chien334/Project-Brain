"""Comprehensive verification suite for M8 v2 Hindsight-Inspired Self-Learning Engine.

Covers every Acceptance Criterion (`AC-M8V2-01` .. `AC-M8V2-24`) and Formal Invariant
(`INV-01` .. `INV-10`) across all 4 phases:
- Phase 1: Schema 017 & tenant upgrades, metadata-only `ai_episodes`, `learned_rule_applications`
  enrichment, grounded `quarantine_mistake_memories` / `restore_quarantined_memory` (no double
  decay), negative `feedback_score` damping in `decay.py`, and `strip_memory_echo_blocks`.
- Phase 2: `MistakeSignalObserver` hooks (`submit_feedback`, `review_feedback`, `brain.oracle`,
  `brain.rca`, gateway fallback), `POST /learning/ingest-report`, and fail-closed
  `POST /client-kit/reports/ingest` (`401` unauthenticated, `403` portal, `400` batch > 50,
  `200` `source_surface='mcp_tool'`, public `/client-kit/manifest` preserved).
- Phase 3: `MistakeConsolidator` deterministic pre-triage & fallback under `local_rag` + air-gap,
  LLM mock verifying `username='system_learner'` (`SEC-07`), deterministic chronology (`INV-08`
  backfill guard), `repeats`/`changes`/`ends` transitions & history audit, source-memory
  quarantine, auto-proposing `status='pending'` `LR-n` rules (`proof_count >= 2` or
  `critical`+`verified_fact`), in-place promotion via `review_feedback` (no duplicate `LR-n`),
  visibility lattice (`internal > client_visible`), `get_attribution_report`, and idle-aware
  `run_consolidation_tick` skipping when `decay.active_q > 0`.
- Phase 4: `project_living_pages` block-level `delta_ops` (byte-for-byte untouched blocks +
  idempotent version), `partition_retracted`, zero-LLM `GET /learning/pitfalls-page` with strict
  `client_only=True` portal isolation, `403` portal isolation across all internal learning
  endpoints, MCP tools `projectbrain_get_project_pitfalls` & `projectbrain_report_mistake`,
  and `learning_hub.js` static/XSS/syntax (`node --check`) verification.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import httpx
import pytest
from fastapi.testclient import TestClient

from projectbrain.ai import mcp as pb_mcp
from projectbrain.ai.gemini import GeminiAdapter
from projectbrain.ai.ollama import OllamaAdapter
from projectbrain.ai.runtime_settings import (
    record_ai_episode,
    run_pm_doc_generation,
    run_rag_chat,
)
from projectbrain.core.config import env
from projectbrain.core.db import (
    _MASTER_ONLY_TABLES,
    _PROJECT_ROOT_TABLES,
    db,
    q,
)
from projectbrain.core.tenant_manager import (
    _effective_root_branch,
    tenant_context,
    tenant_manager,
)
from projectbrain.graphify_engine import doc_governance as gov
from projectbrain.graphify_engine import learning_engine as le
from projectbrain.graphify_engine import living_pitfalls as lp
from projectbrain.graphify_engine import mistake_consolidator as mc
from projectbrain.graphify_engine.v31_contracts import (
    NoOpMistakeSignalObserver,
    get_mistake_signal_observer,
    register_audit_hook,
    register_learned_rules_provider,
    reset_v31_contracts,
)
from projectbrain.memory import decay
from projectbrain.memory.hsg import (
    _memory_belongs_to_project,
    add_hsg_memory,
    hsg_query,
    invalidate_source_query_cache,
    quarantine_mistake_memories,
    restore_quarantined_memory,
)
from projectbrain.plugins.builtins.brain_consumer_plugins import (
    OracleKnowledgeJudgePlugin,
    RCATriageMemoryPlugin,
)
from projectbrain.server import api as server_api
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes
from projectbrain.server.security_guards import (
    strip_memory_echo_blocks,
    strip_prompt_injection_delimiters,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_017_PATH = REPO_ROOT / "src" / "projectbrain" / "migrations" / "017_m8_v2_self_learning.sql"
LEARNING_HUB_JS_PATH = (
    REPO_ROOT / "src" / "projectbrain" / "server" / "static" / "modules" / "learning_hub.js"
)


@pytest.fixture(autouse=True)
def isolated_m8v2_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Fully isolated SQLite, tenant, auth, v31 contracts, and M8 v2 env per test."""
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres
    orig_active_q = decay.active_q
    orig_last_decay = decay.last_decay

    env_attrs = (
        "allow_registration",
        "default_signup_role",
        "session_ttl_hours",
        "require_rest_auth",
        "multi_db_enabled",
        "ai_provider",
        "emb_kind",
        "gemini_key",
        "gemini_model",
        "gemini_base_url",
        "openai_key",
        "minimax_key",
        "local_ai_base_url",
        "local_ai_api_key",
        "min_score",
        "decay_ratio",
    )
    saved_attrs = {a: getattr(env, a, None) for a in env_attrs}

    env_keys = (
        "PB_DB_PATH",
        "OM_DB_PATH",
        "PB_MULTI_DB_ENABLED",
        "OM_MULTI_DB_ENABLED",
        "PB_REQUIRE_REST_AUTH",
        "PB_ALLOW_REGISTRATION",
        "PB_AI_PROVIDER",
        "PB_AI_FALLBACK_LOCAL_RAG",
        "PB_ODC_LOCAL_ONLY",
        "PB_EMBED_KIND",
        "GEMINI_API_KEY",
        "PB_GEMINI_KEY",
        "OPENAI_API_KEY",
        "MINIMAX_API_KEY",
        "PB_LOCAL_AI_URL",
        "PB_CLIENT_WRITE_RATE_LIMIT",
        "PB_READ_ONLY",
        "PB_REMOTE_URL",
        "PB_M8_PROMOTE_PROOF_THRESHOLD",
        "PB_M8_CONSOLIDATE_INTERVAL_SECONDS",
        "PB_M8_CONSOLIDATE_BATCH_SIZE",
        "PB_M8_CONSOLIDATE_MAX_CONCURRENT",
        "PB_M8_CONSOLIDATE_LLM_MODEL",
        "PB_M8_CONSOLIDATE_MAX_TOKENS",
        "PB_M8_FEEDBACK_SCORE_PENALTY",
        "PB_M8_ECHO_STRIP_ENABLED",
        "PB_M8_SYSTEM_LEARNER_USER",
    )
    saved_os = {k: os.environ.get(k) for k in env_keys}
    for k in env_keys:
        monkeypatch.delenv(k, raising=False)

    db_file = tmp_path / "m8v2_test.sqlite"
    monkeypatch.setenv("PB_DB_PATH", str(db_file))
    monkeypatch.setenv("OM_DB_PATH", str(db_file))
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.setenv("PB_ALLOW_REGISTRATION", "true")
    monkeypatch.setenv("PB_CLIENT_WRITE_RATE_LIMIT", "100")
    monkeypatch.setenv("PB_AI_PROVIDER", "local_rag")
    monkeypatch.setenv("PB_ODC_LOCAL_ONLY", "true")
    monkeypatch.setenv("PB_EMBED_KIND", "synthetic")
    monkeypatch.setenv("PB_M8_PROMOTE_PROOF_THRESHOLD", "2")
    monkeypatch.setenv("PB_M8_CONSOLIDATE_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("PB_M8_CONSOLIDATE_LLM_MODEL", "")
    monkeypatch.setenv("PB_M8_FEEDBACK_SCORE_PENALTY", "1.0")
    monkeypatch.setenv("PB_M8_ECHO_STRIP_ENABLED", "true")
    monkeypatch.setenv("PB_M8_SYSTEM_LEARNER_USER", "system_learner")

    monkeypatch.setattr(env, "database_url", f"sqlite:///{db_file}")
    monkeypatch.setattr(env, "db_path", str(db_file))
    monkeypatch.setattr(env, "multi_db_enabled", True)
    monkeypatch.setattr(env, "require_rest_auth", False)
    monkeypatch.setattr(env, "emb_kind", "synthetic")
    monkeypatch.setattr(env, "gemini_key", "")
    monkeypatch.setattr(env, "openai_key", "")
    monkeypatch.setattr(env, "minimax_key", "")
    monkeypatch.setattr(env, "local_ai_base_url", "")
    monkeypatch.setattr(env, "ai_provider", "local_rag", raising=False)
    monkeypatch.setattr(env, "min_score", 0.05)

    async def _offline_ollama(self, timeout: float = 2.0):
        return {
            "reachable": False,
            "base_url": self.base_url,
            "models": [],
            "vision_models": [],
            "error": "Connection refused",
        }

    monkeypatch.setattr(OllamaAdapter, "check_health_and_models", _offline_ollama)

    db.conn = None
    db.is_postgres = False
    tenant_manager.reset()
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    db.connect()
    auth_routes.init_auth_system()
    server_api._client_write_rate_limiter.reset()
    invalidate_source_query_cache()
    decay.active_q = 0
    decay.last_decay = 0
    reset_v31_contracts()
    register_audit_hook(gov.audit_hook)
    register_learned_rules_provider(le.learned_rules_provider)
    mc.ensure_mistake_signal_observer_registered()

    try:
        yield db_file
    finally:
        decay.active_q = orig_active_q
        decay.last_decay = orig_last_decay
        reset_v31_contracts()
        invalidate_source_query_cache()
        if db.conn is not None and db.conn is not orig_conn:
            try:
                db.conn.close()
            except Exception:
                pass
        env.database_url = orig_db_url
        env.db_path = orig_db_path
        for a, val in saved_attrs.items():
            setattr(env, a, val)
        for k, val in saved_os.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        tenant_manager.reset()
        auth_routes._ensured_conn = None
        auth_routes._ensured_db_url = None


def _seed_account(
    client: TestClient,
    username: str,
    token: str,
    role: str,
    persona: Optional[str] = None,
    allowed_projects: str = "*",
) -> Dict[str, str]:
    admin_hdr = {"Authorization": "Bearer pb_tok_admin"}
    r = client.post(
        "/auth/accounts",
        headers=admin_hdr,
        json={
            "username": username,
            "token": token,
            "role": role,
            "allowed_projects": allowed_projects,
        },
    )
    assert r.status_code == 200, r.text
    if persona:
        p = client.put(
            f"/auth/personas/{username}",
            headers=admin_hdr,
            json={"primary_persona": persona, "allowed_personas": [persona]},
        )
        assert p.status_code == 200, p.text
    return {"Authorization": f"Bearer {token}"}


@contextmanager
def _mcp_auth_ctx(
    *,
    username: str,
    role: str,
    persona: str,
    capabilities: Tuple[str, ...],
    allowed_projects: str = "*",
    auth_method: str = "bearer",
    has_default_token: bool = False,
) -> Iterator[None]:
    toks = [
        auth_routes.request_username_ctx.set(username),
        auth_routes.request_role_ctx.set(role),
        auth_routes.request_persona_ctx.set(persona),
        auth_routes.request_capabilities_ctx.set(capabilities),
        auth_routes.request_allowed_projects_ctx.set(allowed_projects),
        auth_routes.request_auth_method_ctx.set(auth_method),
        auth_routes.request_has_default_token_ctx.set(has_default_token),
    ]
    try:
        yield
    finally:
        auth_routes.request_username_ctx.reset(toks[0])
        auth_routes.request_role_ctx.reset(toks[1])
        auth_routes.request_persona_ctx.reset(toks[2])
        auth_routes.request_capabilities_ctx.reset(toks[3])
        auth_routes.request_allowed_projects_ctx.reset(toks[4])
        auth_routes.request_auth_method_ctx.reset(toks[5])
        auth_routes.request_has_default_token_ctx.reset(toks[6])


def _insert_observation(
    project_id: str,
    *,
    obs_id: str,
    subject: str,
    facet: str,
    statement: str,
    proof_count: int = 1,
    status: str = "active",
    visibility: str = "internal",
    severity: str = "medium",
    source_episode_ids: Optional[List[str]] = None,
    source_memory_ids: Optional[List[str]] = None,
    occurred_start: int = 1000000,
    occurred_end: int = 1000000,
    branch: str = "main",
    source_id: str = "__shared__",
    proposed_rule_id: Optional[str] = None,
) -> None:
    now_ms = int(time.time() * 1000)
    with tenant_context(project_id, _effective_root_branch()):
        db.execute(
            """
            INSERT INTO mistake_observations (
                observation_id, project_id, source_id, branch,
                subject, facet, statement, proof_count,
                source_episode_ids, source_memory_ids, status,
                visibility, severity, proposed_rule_id, simhash,
                occurred_start, occurred_end, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                obs_id,
                project_id,
                source_id,
                branch,
                subject,
                facet,
                statement,
                proof_count,
                json.dumps(source_episode_ids or []),
                json.dumps(source_memory_ids or []),
                status,
                visibility,
                severity,
                proposed_rule_id,
                "0" * 16,
                occurred_start,
                occurred_end,
                now_ms,
            ),
        )
        db.commit()


def _insert_mistake_episode_row(
    project_id: str,
    *,
    mistake_id: str,
    signal_source: str = "pb_test",
    claim_type: str = "verified_fact",
    subject: str = "db",
    facet: str = "migration",
    summary: str = "Missing index on tenant query",
    method_and_evidence: str = "pytest failure",
    rejected_alternative: str = "",
    source_memory_ids: Optional[List[str]] = None,
    severity: str = "medium",
    visibility: str = "internal",
    status: str = "open",
    occurred_at: int = 1500000,
    branch: str = "main",
    source_id: str = "__default__",
) -> None:
    now_ms = int(time.time() * 1000)
    with tenant_context(project_id, _effective_root_branch()):
        db.execute(
            """
            INSERT INTO mistake_episodes (
                mistake_id, project_id, source_id, branch, episode_id,
                signal_source, claim_type, source_surface, doc_key,
                subject, facet, summary, method_and_evidence,
                rejected_alternative, source_memory_ids, severity,
                visibility, status, actor_username, dedup_hash,
                occurred_at, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                mistake_id,
                project_id,
                source_id,
                branch,
                None,
                signal_source,
                claim_type,
                "mcp_tool",
                None,
                subject,
                facet,
                summary,
                method_and_evidence,
                rejected_alternative,
                json.dumps(source_memory_ids or []),
                severity,
                visibility,
                status,
                "tester",
                f"dh_{mistake_id}",
                occurred_at,
                now_ms,
            ),
        )
        db.commit()


# =========================================================================
# PHASE 1 — Episode Ledger, Quarantine, Decay & Echo-Loop Stripping
# =========================================================================


@pytest.mark.asyncio
async def test_ac01_rag_chat_records_metadata_only_episode():
    """AC-M8V2-01 + INV-06: Metadata-only ai_episodes row + learned_rule_applications enrichment."""
    proj = "proj_a"
    raw_query = "secret customer token 12345"

    # Seed HSG memory
    with tenant_context(proj, "main"):
        mem = await add_hsg_memory(
            "Customer token rotation policy requires 24h expiry.",
            tags='["auth"]',
            metadata={"project_id": proj},
        )
    mem_id = mem["id"]

    # Seed active learned rule LR-001 matching the query
    fb = le.submit_feedback(
        proj,
        source_surface="pm_search",
        feedback_type="domain_rule",
        query_text="secret customer token handling policy",
        user_correction_text="Never log customer token values in plaintext telemetry.",
        submitted_by_username="dev_anna",
        submitted_by_persona="developer",
        submitted_by_role="collaborator",
        visibility="internal",
    )
    rev = await le.review_feedback(
        proj,
        fb["id"],
        decision="approve",
        reviewer_username="lead_pm",
        reviewer_persona="pm",
        reviewer_role="collaborator",
        has_default_token=False,
    )
    rule_id = rev["rule"]["id"]
    assert rev["rule"]["rule_code"] == "LR-001"

    rag = await run_rag_chat(
        raw_query,
        memories=[{"id": mem_id, "primary_sector": "semantic", "content": "Customer token policy"}],
        graph_nodes=[],
        project_id=proj,
        persona="developer",
    )
    episode_id = rag.get("episode_id")
    assert episode_id and episode_id.startswith("ep_")

    expected_hash = hashlib.sha256(" ".join(raw_query.strip().lower().split()).encode("utf-8")).hexdigest()[:32]
    with tenant_context(proj, _effective_root_branch()):
        ep_row = db.fetchone(
            "SELECT * FROM ai_episodes WHERE project_id = ? AND episode_id = ?",
            (proj, episode_id),
        )
        assert ep_row is not None
        ep_dict = dict(ep_row)
        assert ep_dict["query_hash"] == expected_hash
        assert len(ep_dict["query_hash"]) == 32
        # INV-06: raw query text MUST NOT appear in ANY column of ai_episodes
        for col_name, col_val in ep_dict.items():
            assert raw_query not in str(col_val or ""), f"Raw query leaked into column {col_name}"
        assert mem_id in json.loads(ep_dict["retrieved_memory_ids"])
        assert rule_id in json.loads(ep_dict["applied_rule_ids"])
        assert ep_dict["outcome"] == "ok"

        app_rows = db.fetchall(
            "SELECT * FROM learned_rule_applications WHERE project_id = ? AND rule_id = ?",
            (proj, rule_id),
        )
        assert len(app_rows) >= 1
        matched_app = [dict(r) for r in app_rows if r["episode_id"] == episode_id]
        assert len(matched_app) == 1
        assert matched_app[0]["outcome"] == "applied_ok"
        assert matched_app[0]["score"] is not None
        assert float(matched_app[0]["score"]) > 0.0

    # INV-04 / INV-06: client_visible episode strips retrieved_memory_ids to []
    cli_ep_id = record_ai_episode(
        project_id=proj,
        query="public checkout sla question",
        retrieved_memory_ids=[mem_id],
        provider_used="local_rag",
        visibility="client_visible",
    )
    assert cli_ep_id is not None
    with tenant_context(proj, _effective_root_branch()):
        cli_row = db.fetchone(
            "SELECT retrieved_memory_ids, visibility FROM ai_episodes WHERE episode_id = ?",
            (cli_ep_id,),
        )
        assert cli_row["visibility"] == "client_visible"
        assert json.loads(cli_row["retrieved_memory_ids"]) == []

    # run_pm_doc_generation also records an episode
    doc_res = await run_pm_doc_generation(
        "secret customer token report",
        "status_report",
        memories=[{"id": mem_id, "primary_sector": "semantic", "content": "Customer token policy"}],
        graph_nodes=[],
        project_id=proj,
        persona="developer",
    )
    assert doc_res.get("episode_id") and doc_res["episode_id"].startswith("ep_")


@pytest.mark.asyncio
async def test_ac02_fallback_reason_redacted_in_episode(monkeypatch: pytest.MonkeyPatch):
    """AC-M8V2-02 + INV-06: Provider failure redacts API keys in ai_episodes & emits fallback signal."""
    proj = "proj_a"
    secret_key = "AIzaSySecretKey99887766554433221100"

    monkeypatch.setenv("PB_ODC_LOCAL_ONLY", "false")
    monkeypatch.setenv("PB_AI_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", secret_key)
    monkeypatch.setattr(env, "ai_provider", "gemini", raising=False)
    monkeypatch.setattr(env, "gemini_key", secret_key)

    async def _failing_gemini(self, messages, model=None):
        raise RuntimeError(
            f"Gemini upstream error 503 with key={secret_key} Authorization: Bearer sk-leak-9999 "
            + ("x" * 600)
        )

    monkeypatch.setattr(GeminiAdapter, "chat", _failing_gemini)

    rag = await run_rag_chat(
        "Explain deployment rollback procedure",
        memories=[{"id": "mem_rb", "primary_sector": "semantic", "content": "Rollback runbook"}],
        graph_nodes=[],
        project_id=proj,
        persona="developer",
    )
    assert rag["provider_used"] == "local_rag"
    episode_id = rag["episode_id"]
    assert episode_id

    with tenant_context(proj, _effective_root_branch()):
        ep = dict(
            db.fetchone("SELECT * FROM ai_episodes WHERE episode_id = ?", (episode_id,))
        )
        assert ep["outcome"] == "fallback"
        assert ep["provider_used"] == "local_rag"
        fb_reason = str(ep["fallback_reason"] or "")
        assert fb_reason != ""
        assert len(fb_reason) <= 500
        assert secret_key not in fb_reason
        assert "sk-leak-9999" not in fb_reason
        for col_val in ep.values():
            assert secret_key not in str(col_val or "")

        # Phase 2 gateway_fallback observer hook should have captured a metadata-only episode
        fb_mistakes = [
            dict(r)
            for r in db.fetchall(
                "SELECT * FROM mistake_episodes WHERE project_id = ? AND signal_source = 'gateway_fallback'",
                (proj,),
            )
        ]
        assert len(fb_mistakes) >= 1
        assert fb_mistakes[0]["episode_id"] == episode_id
        assert secret_key not in fb_mistakes[0]["summary"]
        assert "Explain deployment rollback procedure" not in fb_mistakes[0]["summary"]


@pytest.mark.asyncio
async def test_ac03_quarantine_hides_memory_without_delete():
    """AC-M8V2-03: quarantine_mistake_memories hides row from hsg_query without deleting it."""
    proj = "proj_a"
    with tenant_context(proj, "main"):
        res = await add_hsg_memory(
            "Legacy billing gateway endpoint uses port 9091 for invoice callbacks.",
            tags='["billing"]',
            metadata={"project_id": proj},
        )
        mem_bad = res["id"]
        db.execute(
            "UPDATE memories SET feedback_score = 0.0, salience = 0.8 WHERE id = ?",
            (mem_bad,),
        )
        db.commit()

    invalidate_source_query_cache(proj)
    with tenant_context(proj, "main"):
        before = await hsg_query(
            "Legacy billing gateway endpoint port 9091 invoice callbacks",
            k=10,
            f={"project_id": proj},
        )
    assert any(m["id"] == mem_bad for m in before)

    # Reset salience=0.8 after retrieval-trace reinforcement so precondition matches AC-M8V2-03
    with tenant_context(proj, "main"):
        db.execute(
            "UPDATE memories SET feedback_score = 0.0, salience = 0.8 WHERE id = ?",
            (mem_bad,),
        )
        db.commit()

    q_res = quarantine_mistake_memories(
        proj,
        [mem_bad],
        reason="review_rejected",
        superseded_by="LR-007",
    )
    assert q_res["count"] == 1
    assert mem_bad in q_res["quarantined_ids"]

    with tenant_context(proj, "main"):
        row = q.get_mem(mem_bad)
        assert row is not None, "Quarantined memory row must remain in DB for audit"
        assert float(row["feedback_score"]) < 0.0
        assert float(row["salience"]) == pytest.approx(0.6, abs=1e-5)
        meta = json.loads(row["meta"]) if isinstance(row["meta"], str) else row["meta"]
        assert meta["invalidated"] is True
        assert meta["invalidation_reason"] == "review_rejected"
        assert meta["superseded_by"] == "LR-007"
        assert meta["prev_feedback_score"] == pytest.approx(0.0)
        assert meta["prev_salience"] == pytest.approx(0.8)

        # hsg_query MUST exclude quarantined memory via _memory_passes_learned_rule_quarantine
        after = await hsg_query(
            "Legacy billing gateway endpoint port 9091 invoice callbacks",
            k=10,
            f={"project_id": proj},
        )
        assert all(m["id"] != mem_bad for m in after)

    # Repeated quarantine is idempotent (BUG-09): does NOT double-decay salience or feedback_score
    q_dup = quarantine_mistake_memories(
        proj,
        [mem_bad],
        reason="review_rejected",
        superseded_by="LR-007",
        salience_decay_step=0.2,
        salience_floor=0.1,
    )
    assert q_dup["count"] == 0
    assert mem_bad in q_dup["skipped_ids"]
    assert q_dup["skipped_reasons"][mem_bad] == "already_quarantined"
    with tenant_context(proj, "main"):
        row2 = q.get_mem(mem_bad)
        meta2 = json.loads(row2["meta"]) if isinstance(row2["meta"], str) else row2["meta"]
        assert float(row2["salience"]) == pytest.approx(0.6, abs=1e-5)
        assert float(row2["feedback_score"]) == pytest.approx(-1.0, abs=1e-5)
        assert meta2["prev_feedback_score"] == pytest.approx(0.0)
        assert meta2["prev_salience"] == pytest.approx(0.8)

    # Also verify salience_floor=0.1 is honored on a fresh low-salience memory
    with tenant_context(proj, "main"):
        res_low = await add_hsg_memory(
            "Low salience legacy gateway note.",
            metadata={"project_id": proj},
        )
        mem_low = res_low["id"]
        db.execute("UPDATE memories SET salience = 0.15 WHERE id = ?", (mem_low,))
        db.commit()
    q_low = quarantine_mistake_memories(
        proj,
        [mem_low],
        reason="floor_check",
        salience_decay_step=0.2,
        salience_floor=0.1,
    )
    assert q_low["count"] == 1
    with tenant_context(proj, "main"):
        assert float(q.get_mem(mem_low)["salience"]) == pytest.approx(0.1, abs=1e-5)


@pytest.mark.asyncio
async def test_ac04_restore_quarantined_memory_reverses_state():
    """AC-M8V2-04: restore_quarantined_memory reverses quarantine & review_feedback has no double decay."""
    proj = "proj_a"
    with tenant_context(proj, "main"):
        res = await add_hsg_memory(
            "Staging Redis cluster requires TLS enabled on port 6380.",
            tags='["redis"]',
            metadata={"project_id": proj},
        )
        mem_bad = res["id"]
        db.execute(
            "UPDATE memories SET feedback_score = 2.0, salience = 0.8 WHERE id = ?",
            (mem_bad,),
        )
        db.commit()

    quarantine_mistake_memories(
        proj,
        [mem_bad],
        reason="review_rejected",
        superseded_by="LR-009",
    )

    restored = restore_quarantined_memory(
        proj,
        mem_bad,
        actor_username="lead_pm",
        reason="verified_still_valid",
    )
    assert restored["restored"] is True
    assert float(restored["feedback_score"]) == pytest.approx(2.0)
    assert float(restored["salience"]) == pytest.approx(0.8)

    with tenant_context(proj, "main"):
        row = q.get_mem(mem_bad)
        meta = json.loads(row["meta"]) if isinstance(row["meta"], str) else row["meta"]
        assert "invalidated" not in meta
        assert "superseded_by" not in meta
        assert meta["restored_by"] == "lead_pm"
        assert float(row["feedback_score"]) == pytest.approx(2.0)
        assert float(row["salience"]) == pytest.approx(0.8)

        hits = await hsg_query(
            "Staging Redis cluster requires TLS enabled on port 6380",
            k=10,
            f={"project_id": proj},
        )
        assert any(m["id"] == mem_bad for m in hits)

    with tenant_context(proj, _effective_root_branch()):
        audit_row = db.fetchone(
            "SELECT * FROM governance_audit_logs WHERE project_id = ? AND action = 'restore_quarantined_memory' AND entity_key = ?",
            (proj, mem_bad),
        )
        assert audit_row is not None

    # Verify review_feedback approval quarantines WITHOUT double decay (0.8 -> 0.6, not 0.4)
    # Reset salience=0.8 after retrieval-trace reinforcement from hsg_query above
    with tenant_context(proj, "main"):
        db.execute(
            "UPDATE memories SET feedback_score = 2.0, salience = 0.8 WHERE id = ?",
            (mem_bad,),
        )
        db.commit()
    fb = le.submit_feedback(
        proj,
        source_surface="pm_search",
        feedback_type="wrong_fact",
        query_text="Staging Redis TLS port",
        user_correction_text="Staging Redis now uses port 6381.",
        source_memory_ids=[mem_bad],
        submitted_by_username="dev_anna",
        submitted_by_persona="developer",
        submitted_by_role="collaborator",
    )
    rev = await le.review_feedback(
        proj,
        fb["id"],
        decision="approve",
        reviewer_username="lead_pm",
        reviewer_persona="pm",
        reviewer_role="collaborator",
        has_default_token=False,
    )
    assert rev["quarantined_memories"]["count"] == 1
    with tenant_context(proj, "main"):
        after_rev = q.get_mem(mem_bad)
        assert float(after_rev["salience"]) == pytest.approx(0.6, abs=1e-5)
        after_meta = json.loads(after_rev["meta"]) if isinstance(after_rev["meta"], str) else after_rev["meta"]
        assert after_meta["prev_salience"] == pytest.approx(0.8)
        assert after_meta["invalidated"] is True
        assert after_meta["superseded_by"] == rev["rule"]["rule_code"]


@pytest.mark.asyncio
async def test_ac05_decay_honors_negative_feedback_score(monkeypatch: pytest.MonkeyPatch):
    """AC-M8V2-05: Negative feedback_score dampens salience relative to positive feedback_score."""
    proj = "proj_a"
    monkeypatch.setattr(env, "decay_ratio", 1.0)
    decay.active_q = 0
    decay.last_decay = 0

    old_ts = int(time.time() * 1000) - (72 * 3600 * 1000)
    with tenant_context(proj, "main"):
        m_neg = await add_hsg_memory(
            "Deprecated payment API v1 endpoint behavior note alpha.",
            metadata={"project_id": proj},
        )
        m_pos = await add_hsg_memory(
            "Current payment API v2 endpoint behavior note beta.",
            metadata={"project_id": proj},
        )
        neg_id = m_neg["id"]
        pos_id = m_pos["id"]
        db.execute(
            "UPDATE memories SET feedback_score = -3.0, salience = 0.8, last_seen_at = ?, updated_at = ? WHERE id = ?",
            (old_ts, old_ts, neg_id),
        )
        db.execute(
            "UPDATE memories SET feedback_score = 3.0, salience = 0.8, last_seen_at = ?, updated_at = ? WHERE id = ?",
            (old_ts, old_ts, pos_id),
        )
        db.commit()

        await decay.apply_decay()

        neg_row = q.get_mem(neg_id)
        pos_row = q.get_mem(pos_id)
        assert neg_row is not None and pos_row is not None
        assert float(neg_row["salience"]) < float(pos_row["salience"])
        assert float(neg_row["salience"]) < 0.8


@pytest.mark.asyncio
async def test_ac06_strip_memory_echo_blocks():
    """AC-M8V2-06 + INV-05: Echo-loop stripping removes all recalled blocks & prevents HSG echo."""
    noisy = (
        "<pb_learned_rules_abcd1234>Rule body LR-001</pb_learned_rules_abcd1234>\n\n"
        "[BEGIN LEARNED_RULES]Old rule body[END LEARNED_RULES]\n"
        "<hindsight_memory>Recalled fact from earlier run</hindsight_memory>\n"
        "<pb_doc_nonce_deadbeef>Injected doc snippet</pb_doc_nonce_deadbeef>\n"
        "<pb_pitfalls_cafebabe>Recalled pitfalls snippet</pb_pitfalls_cafebabe>\n"
        "Postgres port is 5432."
    )
    cleaned = strip_memory_echo_blocks(noisy)
    assert cleaned == "Postgres port is 5432."

    # Verify add_hsg_memory strips echo blocks before storing content
    proj = "proj_a"
    with tenant_context(proj, "main"):
        saved = await add_hsg_memory(noisy, metadata={"project_id": proj})
        stored_row = q.get_mem(saved["id"])
        assert stored_row is not None
        assert "Rule body LR-001" not in stored_row["content"]
        assert "Recalled fact" not in stored_row["content"]
        assert "Postgres port is 5432." in stored_row["content"]


def test_inv05_echo_only_mistake_episode_dropped():
    """INV-05: Echo-only mistake signals are dropped silently and never stored."""
    proj = "proj_a"
    obs = get_mistake_signal_observer()
    res = obs.record_mistake_signal(
        project_id=proj,
        signal_source="mcp_agent",
        summary="<pb_learned_rules_ff00aa11>Echoed rule only</pb_learned_rules_ff00aa11>",
    )
    assert res is None
    with tenant_context(proj, _effective_root_branch()):
        rows = db.fetchall("SELECT * FROM mistake_episodes WHERE project_id = ?", (proj,))
        assert rows == []


# =========================================================================
# PHASE 2 — Automated Mistake Detection, Observer & Auth Boundaries
# =========================================================================


@pytest.mark.asyncio
async def test_ac07_observer_captures_submit_feedback_and_resets():
    """AC-M8V2-07: submit_feedback & review_feedback emit mistake signals; reset restores NoOp."""
    proj = "proj_a"
    fb = le.submit_feedback(
        proj,
        source_surface="pm_search",
        feedback_type="wrong_fact",
        doc_key="billing_srs",
        query_text="Invoice rounding rule",
        ai_original_answer="Always round down to integer.",
        user_correction_text="Round half-up to 2 decimal places per ISO-4217.",
        submitted_by_username="dev_anna",
        submitted_by_persona="developer",
        submitted_by_role="collaborator",
    )

    with tenant_context(proj, _effective_root_branch()):
        rows = [
            dict(r)
            for r in db.fetchall(
                "SELECT * FROM mistake_episodes WHERE project_id = ? AND signal_source = 'human_feedback'",
                (proj,),
            )
        ]
        assert len(rows) == 1
        assert rows[0]["status"] == "open"
        assert rows[0]["claim_type"] == "agent_claim"
        assert rows[0]["subject"] == "billing_srs"
        assert rows[0]["facet"] == "wrong_fact"
        assert "ISO-4217" in rows[0]["summary"]

    # Consolidate the submitted episode first into an active observation (proof_count=1)
    c_res = await mc.consolidate_project_mistakes(proj, use_llm=False)
    assert c_res["created"] == 1

    # Approving feedback links proposed_rule_id on the existing observation WITHOUT emitting a
    # duplicate mistake_episode that would double-count proof_count into a duplicate LR-002 (BUG-03)
    rev = await le.review_feedback(
        proj,
        fb["id"],
        decision="approve",
        reviewer_username="lead_pm",
        reviewer_persona="pm",
        reviewer_role="collaborator",
        verified_correction="Round half-up to 2 decimal places per ISO-4217 (confirmed by Finance).",
        has_default_token=False,
    )
    rule_id = rev["rule"]["id"]
    with tenant_context(proj, _effective_root_branch()):
        all_fb_eps = db.fetchall(
            "SELECT * FROM mistake_episodes WHERE project_id = ? AND signal_source = 'human_feedback'",
            (proj,),
        )
        assert len(all_fb_eps) == 1
        obs_rows = mc.list_mistake_observations(proj)
        assert len(obs_rows) == 1
        assert obs_rows[0]["proposed_rule_id"] == rule_id
        assert obs_rows[0]["proof_count"] == 1

    # reset_v31_contracts restores NoOpMistakeSignalObserver
    reset_v31_contracts()
    assert isinstance(get_mistake_signal_observer(), NoOpMistakeSignalObserver)


@pytest.mark.asyncio
async def test_ac08_oracle_and_rca_emit_verified_mistake_signals(tmp_path: Path):
    """AC-M8V2-08: Failed Oracle verdict and repeated RCA incident emit verified_fact signals."""
    proj = "proj_iot"

    oracle = OracleKnowledgeJudgePlugin()
    o_res = await oracle.execute(
        request={
            "project_id": proj,
            "test_intent_id": "ble_connect_timeout",
            "error_rules": [
                {
                    "rule_id": "RULE-42",
                    "code": "AT+ERR=0x42",
                    "protocol": "at",
                    "severity": "error",
                    "pattern": r"AT\+ERR=0x42",
                }
            ],
            "telemetry_summary": {
                "uart_lines": ["AT+ERR=0x42 BLE_HANDSHAKE_FAIL"],
            },
        }
    )
    assert o_res["verdict"] == "FAIL"
    assert len(o_res["violated_rules"]) >= 1

    rca = RCATriageMemoryPlugin(config={"db_path": str(tmp_path / "rca_m8v2.db")})
    crash_log = (
        "2026-12-20T10:00:00Z [pid:1234] HardFault_Handler CFSR=0x00008200 "
        "PC=0x08001122 at ble_write_char+0x10"
    )
    r1 = await rca.execute(
        {
            "project_id": proj,
            "run_id": "run-1",
            "stacktrace_or_log": crash_log,
            "failure_artifacts": ["gdb"],
        }
    )
    r2 = await rca.execute(
        {
            "project_id": proj,
            "run_id": "run-2",
            "stacktrace_or_log": crash_log,
            "failure_artifacts": ["gdb"],
        }
    )
    assert r1["occurrence_count"] == 1
    assert r2["occurrence_count"] == 2

    with tenant_context(proj, _effective_root_branch()):
        oracle_rows = [
            dict(r)
            for r in db.fetchall(
                "SELECT * FROM mistake_episodes WHERE project_id = ? AND signal_source = 'oracle_verdict'",
                (proj,),
            )
        ]
        rca_rows = [
            dict(r)
            for r in db.fetchall(
                "SELECT * FROM mistake_episodes WHERE project_id = ? AND signal_source = 'rca_finding'",
                (proj,),
            )
        ]
        assert len(oracle_rows) >= 1
        assert oracle_rows[0]["claim_type"] == "verified_fact"
        assert oracle_rows[0]["severity"] == "high"
        assert "RULE-42" in oracle_rows[0]["method_and_evidence"] or "AT+ERR=0x42" in oracle_rows[0]["method_and_evidence"]

        assert len(rca_rows) >= 1
        # Verify whether the second RCA call (occurrence_count=2) upgraded or recorded verified_fact
        # Note: same-day dedup_hash may deduplicate r2 if summary/subject/facet are identical to r1!
        # Let's check actual claim_type recorded.
        assert any(r["claim_type"] == "verified_fact" for r in rca_rows), (
            f"Expected at least one RCA mistake_episode with claim_type='verified_fact' "
            f"when occurrence_count=2, got: {[(r['mistake_id'], r['claim_type'], r['summary']) for r in rca_rows]}"
        )


def test_ac09_learning_ingest_report_maps_to_mcp_tool(monkeypatch: pytest.MonkeyPatch):
    """AC-M8V2-09: Collaborator POST /learning/ingest-report -> 200 mcp_tool; batch > 50 -> 400."""
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    monkeypatch.setattr(env, "require_rest_auth", True)
    app = create_app()
    client = TestClient(app)
    proj = "proj_ingest"
    dev_hdr = _seed_account(client, "dev_ing", "pb_tok_dev_ing_123456", "collaborator", "developer")

    resp = client.post(
        "/learning/ingest-report",
        headers=dev_hdr,
        json={
            "project_id": proj,
            "report_kind": "pb_test",
            "subject": "checkout",
            "facet": "idempotency",
            "summary": "Duplicate charge occurs when payment retry lacks idempotency key.",
            "method_and_evidence": "pytest tests/test_checkout.py::test_retry FAILED",
            "severity": "high",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ingested_count"] == 1
    assert body["source_surface"] == "mcp_tool"
    assert len(body["mistake_ids"]) == 1

    with tenant_context(proj, _effective_root_branch()):
        row = dict(
            db.fetchone(
                "SELECT * FROM mistake_episodes WHERE mistake_id = ?",
                (body["mistake_ids"][0],),
            )
        )
        assert row["signal_source"] == "pb_test"
        assert row["source_surface"] == "mcp_tool"
        assert row["claim_type"] == "verified_fact"
        assert row["status"] == "open"

    # Batch > 50 must fail with HTTP 400
    too_many_items = [
        {"subject": "s", "facet": "f", "summary": f"Finding number {i}"}
        for i in range(51)
    ]
    bad_batch = client.post(
        "/learning/ingest-report",
        headers=dev_hdr,
        json={
            "project_id": proj,
            "report_kind": "pb_review",
            "subject": "batch",
            "summary": "Batch header",
            "items": too_many_items,
        },
    )
    assert bad_batch.status_code == 400, bad_batch.text


def test_ac10_client_kit_ingest_fails_closed_401(monkeypatch: pytest.MonkeyPatch):
    """AC-M8V2-10 + INV-09: POST /client-kit/reports/ingest fails closed 401; /client-kit/manifest stays 200."""
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    monkeypatch.setattr(env, "require_rest_auth", True)
    app = create_app()
    client = TestClient(app)
    proj = "proj_ck"

    payload = {
        "project_id": proj,
        "report_kind": "pb_review",
        "subject": "api",
        "facet": "auth",
        "summary": "Missing CSRF check on webhook admin endpoint.",
        "severity": "high",
    }

    # Unauthenticated ingest MUST return 401
    unauth = client.post("/client-kit/reports/ingest", json=payload)
    assert unauth.status_code == 401, unauth.text

    # Public client-kit manifest MUST remain 200 without auth
    manifest = client.get("/client-kit/manifest")
    assert manifest.status_code == 200, manifest.text

    # Authenticated collaborator succeeds with source_surface='mcp_tool'
    dev_hdr = _seed_account(client, "dev_ck", "pb_tok_dev_ck_123456", "collaborator", "developer")
    ok = client.post("/client-kit/reports/ingest", headers=dev_hdr, json=payload)
    assert ok.status_code == 200, ok.text
    assert ok.json()["source_surface"] == "mcp_tool"
    assert ok.json()["ingested_count"] == 1

    # Batch > 50 returns 400
    too_many = client.post(
        "/client-kit/reports/ingest",
        headers=dev_hdr,
        json={
            **payload,
            "items": [{"subject": "s", "facet": "f", "summary": f"Item {i}"} for i in range(51)],
        },
    )
    assert too_many.status_code == 400, too_many.text

    # Even with PB_REQUIRE_REST_AUTH=false, route handler enforces require_auth=True (401)
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.setattr(env, "require_rest_auth", False)
    app_dev = create_app()
    client_dev = TestClient(app_dev)
    unauth_dev = client_dev.post("/client-kit/reports/ingest", json=payload)
    assert unauth_dev.status_code == 401, unauth_dev.text


def test_ac11_portal_client_denied_report_ingest_403(monkeypatch: pytest.MonkeyPatch):
    """AC-M8V2-11 + INV-04: portal:only client gets 403 on all internal M8 v2 learning endpoints."""
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    monkeypatch.setattr(env, "require_rest_auth", True)
    app = create_app()
    client = TestClient(app)
    proj = "proj_portal_deny"
    cli_hdr = _seed_account(client, "cli_portal", "pb_tok_cli_portal_1234", "reader", "client")

    ingest_payload = {
        "project_id": proj,
        "report_kind": "mcp_agent",
        "subject": "ui",
        "facet": "xss",
        "summary": "Client attempt to inject mistake report",
    }

    assert client.post("/learning/ingest-report", headers=cli_hdr, json=ingest_payload).status_code == 403
    assert client.post("/client-kit/reports/ingest", headers=cli_hdr, json=ingest_payload).status_code == 403
    assert client.get(f"/learning/episodes?project_id={proj}", headers=cli_hdr).status_code == 403
    assert client.get(f"/learning/observations?project_id={proj}", headers=cli_hdr).status_code == 403
    assert client.post("/learning/consolidate", headers=cli_hdr, json={"project_id": proj}).status_code == 403
    assert (
        client.post(
            "/learning/memories/mem_fake/restore",
            headers=cli_hdr,
            json={"project_id": proj, "reason": "attempt"},
        ).status_code
        == 403
    )
    assert client.get(f"/learning/gateway-errors?project_id={proj}", headers=cli_hdr).status_code == 403


# =========================================================================
# PHASE 3 — Iterative Consolidator, Chronology Guard & Auto-Proposed LR-n
# =========================================================================


@pytest.mark.asyncio
async def test_ac12_consolidator_deterministic_repeats_merge(monkeypatch: pytest.MonkeyPatch):
    """AC-M8V2-12 + INV-03: Deterministic fallback merges repeating episodes with zero HTTP calls."""
    proj = "proj_a"
    monkeypatch.setenv("PB_AI_PROVIDER", "local_rag")
    monkeypatch.setenv("PB_ODC_LOCAL_ONLY", "true")

    async def _forbid_http(*args, **kwargs):
        raise AssertionError("Outbound HTTP call forbidden under INV-03 local_rag/air-gap mode")

    monkeypatch.setattr(httpx.AsyncClient, "request", _forbid_http)
    monkeypatch.setattr(httpx.AsyncClient, "post", _forbid_http)

    _insert_mistake_episode_row(
        proj,
        mistake_id="me_rep_1",
        subject="db",
        facet="migration",
        summary="Always run tenant column upgrade before creating idx_rule_apps_episode index.",
        occurred_at=1_700_000_000_000,
    )
    _insert_mistake_episode_row(
        proj,
        mistake_id="me_rep_2",
        subject="db",
        facet="migration",
        summary="Always run tenant column upgrade before creating idx_rule_apps_episode index on sqlite.",
        occurred_at=1_700_086_400_000,
    )

    res = await mc.consolidate_project_mistakes(proj, use_llm=True)
    assert res["mode"] == "deterministic_fallback"
    assert res["processed"] == 2
    assert res["created"] == 1
    assert res["repeated"] == 1

    obs_list = mc.list_mistake_observations(proj, include_history=True)
    assert len(obs_list) == 1
    obs = obs_list[0]
    assert obs["status"] == "active"
    assert obs["proof_count"] == 2
    relations = [h["relation"] for h in obs["history"]]
    assert "created" in relations
    assert "repeats" in relations


@pytest.mark.asyncio
async def test_ac13_backfill_chronology_guard_preserves_newer_state():
    """AC-M8V2-13 + INV-08: Backfill episode (occurred_at < occurred_end) never overwrites newer state."""
    proj = "proj_a"
    _insert_observation(
        proj,
        obs_id="obs_newer",
        subject="db",
        facet="driver",
        statement="Use psycopg3 pool for database connections",
        occurred_start=2_000_000,
        occurred_end=2_000_000,
        source_episode_ids=["me_orig"],
    )
    _insert_mistake_episode_row(
        proj,
        mistake_id="me_backfill",
        subject="db",
        facet="driver",
        summary="Deprecated: no longer use psycopg3 pool for database connections, use sqlite3 only",
        occurred_at=1_000_000,
    )

    res = await mc.consolidate_project_mistakes(proj, use_llm=False)
    assert res["backfill_guarded"] == 1

    obs_list = mc.list_mistake_observations(proj, include_history=True)
    assert len(obs_list) == 1
    obs = obs_list[0]
    assert obs["statement"] == "Use psycopg3 pool for database connections"
    assert obs["status"] == "active"
    assert int(obs["occurred_end"]) == 2_000_000
    assert any("1970-01-01: earlier state:" in h["new_statement"] for h in obs["history"])


@pytest.mark.asyncio
async def test_ac14_newer_ends_quarantines_obsolete_source_memories():
    """AC-M8V2-14: Newer ends/changes transitions quarantine obsolete source memories."""
    proj = "proj_a"
    with tenant_context(proj, "main"):
        m_old = await add_hsg_memory(
            "Redis cache TTL must be 5 seconds for session keys.",
            metadata={"project_id": proj},
        )
        mem_old_id = m_old["id"]

        m_chg = await add_hsg_memory(
            "Worker queue uses polling interval 60 seconds.",
            metadata={"project_id": proj},
        )
        mem_chg_id = m_chg["id"]

    # 1. Newer 'ends' transition
    _insert_observation(
        proj,
        obs_id="obs_end_target",
        subject="cache",
        facet="ttl",
        statement="Redis cache TTL must be 5 seconds for session keys",
        occurred_start=1_000_000,
        occurred_end=1_000_000,
        source_memory_ids=[mem_old_id],
    )
    _insert_mistake_episode_row(
        proj,
        mistake_id="me_ends_newer",
        subject="cache",
        facet="ttl",
        summary="Redis cache TTL 5 seconds for session keys is obsolete and no longer applies",
        occurred_at=2_000_000,
    )

    # 2. Newer 'changes' transition
    _insert_observation(
        proj,
        obs_id="obs_chg_target",
        subject="worker",
        facet="queue",
        statement="Worker queue uses polling interval 60 seconds",
        occurred_start=1_000_000,
        occurred_end=1_000_000,
        source_memory_ids=[mem_chg_id],
    )
    _insert_mistake_episode_row(
        proj,
        mistake_id="me_chg_newer",
        subject="worker",
        facet="queue",
        summary="Worker queue polling interval changed to 10 seconds instead of 60 seconds",
        occurred_at=2_000_000,
    )

    res = await mc.consolidate_project_mistakes(proj, use_llm=False)
    assert res["ended"] == 1
    assert res["changed"] == 1
    assert res["quarantined_memories"] >= 2

    ended_obs = mc.list_mistake_observations(proj, status="ended", include_history=True)
    assert len(ended_obs) == 1
    assert ended_obs[0]["observation_id"] == "obs_end_target"
    assert any(h["relation"] == "ends" for h in ended_obs[0]["history"])

    with tenant_context(proj, "main"):
        row_old = q.get_mem(mem_old_id)
        meta_old = json.loads(row_old["meta"]) if isinstance(row_old["meta"], str) else row_old["meta"]
        assert meta_old["invalidated"] is True

        row_chg = q.get_mem(mem_chg_id)
        meta_chg = json.loads(row_chg["meta"]) if isinstance(row_chg["meta"], str) else row_chg["meta"]
        assert meta_chg["invalidated"] is True
        assert meta_chg["superseded_by"] == "obs_chg_target"


@pytest.mark.asyncio
async def test_ac15_auto_proposed_pending_rule_two_person_gate():
    """AC-M8V2-15 + INV-07: proof_count>=2 proposes status='pending' rule, excluded from recall, promoted in place."""
    proj = "proj_a"
    _insert_mistake_episode_row(
        proj,
        mistake_id="me_p1",
        subject="payments",
        facet="webhook",
        summary="Verify HMAC-SHA256 webhook signature before parsing JSON body.",
        visibility="internal",
        occurred_at=1_700_000_000_000,
    )
    _insert_mistake_episode_row(
        proj,
        mistake_id="me_p2",
        subject="payments",
        facet="webhook",
        summary="Verify HMAC-SHA256 webhook signature before parsing JSON body payload.",
        visibility="internal",
        occurred_at=1_700_086_400_000,
    )

    res = await mc.consolidate_project_mistakes(proj, use_llm=False)
    assert res["proposed_rules"] == 1

    # Pending rule MUST NOT be in active list or retrieve_matching_rules
    assert le.list_learned_rules(proj, status="active") == []
    assert le.list_learned_rules(proj, status="pending", client_only=True) == []
    pending_rules = le.list_learned_rules(proj, status="pending")
    assert len(pending_rules) == 1
    p_rule = pending_rules[0]
    assert p_rule["status"] == "pending"
    assert p_rule["contributed_by_username"] == "system_learner"
    assert p_rule["approved_by_username"] == ""
    assert int(p_rule["approved_at"]) == 0

    matched_before = await le.learned_rules_provider.retrieve_matching_rules(
        project_id=proj,
        query="Verify HMAC-SHA256 webhook signature before parsing JSON body",
        persona="developer",
    )
    assert matched_before == []

    # Paired ai_feedback_records row exists with pending_review
    fb_id = p_rule["feedback_id"]
    with tenant_context(proj, _effective_root_branch()):
        fb_row = dict(
            db.fetchone("SELECT * FROM ai_feedback_records WHERE id = ?", (fb_id,))
        )
        assert fb_row["status"] == "pending_review"
        assert fb_row["submitted_by_username"] == "system_learner"

    # Attribution report handles system_learner + pending_approval cleanly (no TypeError)
    attr_rows = le.get_attribution_report(proj)
    assert len(attr_rows) == 1
    assert attr_rows[0]["contributed_by_username"] == "system_learner"
    assert attr_rows[0]["approved_by_username"] == "pending_approval"
    csv_out = le.export_attribution_csv(attr_rows)
    assert "system_learner" in csv_out
    assert "pending_approval" in csv_out

    # Seed token MUST be blocked from approving pending rule (INV-07)
    with pytest.raises(le.LearningPermissionError):
        await le.review_feedback(
            proj,
            fb_id,
            decision="approve",
            reviewer_username="lead_pm",
            reviewer_persona="pm",
            reviewer_role="collaborator",
            has_default_token=True,
        )

    # Human reviewer promotes EXISTING pending row in place without allocating a duplicate LR-n
    rev = await le.review_feedback(
        proj,
        fb_id,
        decision="approve",
        reviewer_username="lead_pm",
        reviewer_persona="pm",
        reviewer_role="collaborator",
        has_default_token=False,
    )
    assert rev["rule"]["id"] == p_rule["id"]
    assert rev["rule"]["rule_code"] == p_rule["rule_code"]
    assert rev["rule"]["status"] == "active"
    assert rev["rule"]["approved_by_username"] == "lead_pm"

    with tenant_context(proj, _effective_root_branch()):
        all_rules = db.fetchall("SELECT id, rule_code, status FROM learned_knowledge_rules WHERE project_id = ?", (proj,))
        assert len(all_rules) == 1
        assert all_rules[0]["status"] == "active"

    # Now retrieve_matching_rules returns the activated rule
    matched_after = await le.learned_rules_provider.retrieve_matching_rules(
        project_id=proj,
        query="Verify HMAC-SHA256 webhook signature before parsing JSON body",
        persona="developer",
    )
    assert len(matched_after) == 1
    assert matched_after[0]["rule_code"] == p_rule["rule_code"]


@pytest.mark.asyncio
async def test_inv07_reject_pending_auto_rule_marks_revoked():
    """INV-07: Rejecting paired feedback of a machine-proposed pending rule revokes the pending rule."""
    proj = "proj_a"
    _insert_mistake_episode_row(
        proj,
        mistake_id="me_rej_crit",
        signal_source="pb_security",
        claim_type="verified_fact",
        severity="critical",
        subject="sec",
        facet="headers",
        summary="Missing X-Frame-Options header on legacy admin panel.",
        occurred_at=1_700_000_000_000,
    )
    res = await mc.consolidate_project_mistakes(proj, use_llm=False)
    assert res["proposed_rules"] == 1
    p_rule = le.list_learned_rules(proj, status="pending")[0]

    await le.review_feedback(
        proj,
        p_rule["feedback_id"],
        decision="reject",
        reviewer_username="lead_pm",
        reviewer_persona="pm",
        reviewer_role="collaborator",
        review_notes="False positive in dev route",
        has_default_token=False,
    )
    assert le.list_learned_rules(proj, status="pending") == []
    revoked = le.list_learned_rules(proj, status="revoked")
    assert len(revoked) == 1
    assert revoked[0]["id"] == p_rule["id"]


@pytest.mark.asyncio
async def test_ac16_critical_verified_fact_bypasses_proof_threshold():
    """AC-M8V2-16: Single critical + verified_fact episode auto-proposes pending rule immediately."""
    proj = "proj_a"
    _insert_mistake_episode_row(
        proj,
        mistake_id="me_crit_1",
        signal_source="pb_security",
        claim_type="verified_fact",
        severity="critical",
        subject="auth",
        facet="bypass",
        summary="Unauthenticated POST endpoint bypassed tenant RBAC middleware.",
        method_and_evidence="scanner CVE-local-001 confirmed 200 without bearer token",
        occurred_at=1_700_000_000_000,
    )
    res = await mc.consolidate_project_mistakes(proj, use_llm=False)
    assert res["processed"] == 1
    assert res["proposed_rules"] == 1
    pending = le.list_learned_rules(proj, status="pending")
    assert len(pending) == 1
    assert pending[0]["status"] == "pending"


@pytest.mark.asyncio
async def test_ac17_visibility_lattice_internal_wins():
    """AC-M8V2-17 + INV-04: internal > client_visible across both merge directions."""
    proj = "proj_a"
    # Case 1: client_visible first, then internal -> becomes internal
    _insert_mistake_episode_row(
        proj,
        mistake_id="me_vis_1",
        subject="api",
        facet="ratelimit",
        summary="Public API rate limit returns HTTP 429 with Retry-After header.",
        visibility="client_visible",
        occurred_at=1_700_000_000_000,
    )
    _insert_mistake_episode_row(
        proj,
        mistake_id="me_vis_2",
        subject="api",
        facet="ratelimit",
        summary="Public API rate limit returns HTTP 429 with Retry-After header on burst traffic.",
        visibility="internal",
        occurred_at=1_700_086_400_000,
    )
    res = await mc.consolidate_project_mistakes(proj, use_llm=False)
    assert res["proposed_rules"] == 1
    obs = mc.list_mistake_observations(proj)[0]
    assert obs["visibility"] == "internal"
    rule = le.list_learned_rules(proj, status="pending")[0]
    assert rule["visibility"] == "internal"

    # Case 2: internal first, then client_visible -> stays internal
    proj2 = "proj_vis2"
    _insert_mistake_episode_row(
        proj2,
        mistake_id="me_vis_3",
        subject="sync",
        facet="retry",
        summary="Sync worker exponential backoff caps at 60 seconds.",
        visibility="internal",
        occurred_at=1_700_000_000_000,
    )
    _insert_mistake_episode_row(
        proj2,
        mistake_id="me_vis_4",
        subject="sync",
        facet="retry",
        summary="Sync worker exponential backoff caps at 60 seconds during outage.",
        visibility="client_visible",
        occurred_at=1_700_086_400_000,
    )
    await mc.consolidate_project_mistakes(proj2, use_llm=False)
    obs2 = mc.list_mistake_observations(proj2)[0]
    assert obs2["visibility"] == "internal"
    rule2 = le.list_learned_rules(proj2, status="pending")[0]
    assert rule2["visibility"] == "internal"


@pytest.mark.asyncio
async def test_ac18_llm_attribution_system_learner_and_busy_skip(monkeypatch: pytest.MonkeyPatch):
    """AC-M8V2-18 + INV-09: LLM calls pass username='system_learner'; tick skips when decay.active_q > 0."""
    from projectbrain.gateway import proxy as gateway_proxy

    proj = "proj_a"
    _insert_observation(
        proj,
        obs_id="obs_llm_1",
        subject="auth",
        facet="refresh",
        statement="Avoid reusing rotated refresh tokens across parallel tabs",
        occurred_start=1_700_000_000_000,
        occurred_end=1_700_000_000_000,
    )
    _insert_mistake_episode_row(
        proj,
        mistake_id="me_llm_2",
        subject="auth",
        facet="refresh",
        summary="Parallel browser tabs reused rotated refresh tokens and caused logout.",
        occurred_at=1_700_086_400_000,
    )

    monkeypatch.setenv("PB_AI_PROVIDER", "ollama")
    monkeypatch.setenv("PB_M8_CONSOLIDATE_LLM_MODEL", "ges-coder-fast")

    captured: Dict[str, Any] = {}

    async def _fake_invoke_internal_chat(
        messages,
        model_alias,
        *,
        username,
        project_id=None,
        stream=False,
        timeout=None,
    ):
        captured["messages"] = messages
        captured["model_alias"] = model_alias
        captured["username"] = username
        captured["project_id"] = project_id
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "relation": "repeats",
                                "target_observation_id": "obs_llm_1",
                                "merged_statement": "Never reuse rotated refresh tokens across parallel tabs or sessions.",
                                "reason": "Same refresh token rotation race",
                            }
                        )
                    }
                }
            ]
        }

    monkeypatch.setattr(gateway_proxy, "invoke_internal_chat", _fake_invoke_internal_chat)

    res = await mc.consolidate_project_mistakes(proj, use_llm=True)
    assert res["mode"] == "llm"
    assert res["repeated"] == 1
    assert captured["username"] == "system_learner"
    assert captured["username"] != "system"
    assert captured["model_alias"] == "ges-coder-fast"
    assert captured["project_id"] == proj
    assert re.search(r"<pb_doc_nonce_[0-9a-f]+>", captured["messages"][1]["content"])

    # Idle-aware tick guard: skips when decay.active_q > 0
    decay.active_q = 2
    tick_busy = await mc.run_consolidation_tick()
    assert tick_busy["skipped"] is True
    assert tick_busy["reason"] == "active_queries"
    assert tick_busy["active_q"] == 2

    decay.active_q = 0
    tick_idle = await mc.run_consolidation_tick()
    assert tick_idle["skipped"] is False


# =========================================================================
# PHASE 4 — Living Project Pitfalls Page, MCP Tools, UI & Regressions
# =========================================================================


def test_ac19_delta_ops_preserve_unrelated_blocks():
    """AC-M8V2-19: Block-level delta_ops preserve untouched blocks byte-for-byte & version is idempotent."""
    proj = "proj_a"
    _insert_observation(
        proj,
        obs_id="obs_1",
        subject="db",
        facet="pool",
        statement="Set pool max size to 20",
        proof_count=1,
    )
    _insert_observation(
        proj,
        obs_id="obs_2",
        subject="cache",
        facet="eviction",
        statement="Use LRU eviction for session store",
        proof_count=1,
    )

    s1 = lp.sync_project_pitfalls_page(proj)
    assert s1["version"] == 1
    assert s1["changed"] is True
    assert s1["blocks_count"] == 2

    p1 = lp.get_project_pitfalls_page(proj)
    blk2_before = next(b for b in p1["blocks"] if "obs_2" in b["based_on_observation_ids"])
    blk2_snapshot = json.dumps(blk2_before, sort_keys=True)

    # Update obs_1 only
    with tenant_context(proj, _effective_root_branch()):
        db.execute(
            "UPDATE mistake_observations SET proof_count = 2, statement = ?, updated_at = ? WHERE observation_id = ?",
            ("Set pool max size to 20 per worker process", int(time.time() * 1000) + 5000, "obs_1"),
        )
        db.commit()

    s2 = lp.sync_project_pitfalls_page(proj, changed_observation_ids=["obs_1"])
    assert s2["version"] == 2
    assert s2["changed"] is True

    p2 = lp.get_project_pitfalls_page(proj)
    blk1_after = next(b for b in p2["blocks"] if "obs_1" in b["based_on_observation_ids"])
    blk2_after = next(b for b in p2["blocks"] if "obs_2" in b["based_on_observation_ids"])
    assert "proof_count: 2" in blk1_after["body_md"]
    assert json.dumps(blk2_after, sort_keys=True) == blk2_snapshot

    # Idempotent no-op sync keeps version=2
    s3 = lp.sync_project_pitfalls_page(proj)
    assert s3["changed"] is False
    assert s3["version"] == 2


def test_ac20_partition_retracted_removes_ended_claim_block():
    """AC-M8V2-20: partition_retracted identifies ended claims and sync removes them."""
    proj = "proj_a"
    _insert_observation(
        proj,
        obs_id="obs_1",
        subject="auth",
        facet="cookie",
        statement="Legacy cookie domain must be .old.local",
    )
    _insert_observation(
        proj,
        obs_id="obs_2",
        subject="api",
        facet="pagination",
        statement="Always cap page_size at 100",
    )

    s1 = lp.sync_project_pitfalls_page(proj)
    assert s1["version"] == 1
    p1 = lp.get_project_pitfalls_page(proj)

    # End obs_1
    valid, retracted, grounding_gone = lp.partition_retracted(
        p1["blocks"],
        {"obs_1": "ended", "obs_2": "active"},
    )
    assert len(valid) == 1
    assert valid[0]["based_on_observation_ids"] == ["obs_2"]
    assert len(retracted) == 1
    assert retracted[0]["based_on_observation_ids"] == ["obs_1"]
    assert grounding_gone is False

    # Check grounding_gone=True when all blocks are retracted
    valid_all, retracted_all, gone_all = lp.partition_retracted(
        p1["blocks"],
        {"obs_1": "ended", "obs_2": "superseded"},
    )
    assert valid_all == []
    assert len(retracted_all) == 2
    assert gone_all is True

    # Persist ended status for obs_1 and sync page
    with tenant_context(proj, _effective_root_branch()):
        db.execute(
            "UPDATE mistake_observations SET status = 'ended' WHERE observation_id = 'obs_1'"
        )
        db.commit()

    s2 = lp.sync_project_pitfalls_page(proj)
    assert s2["version"] == 2
    assert s2["blocks_count"] == 1
    assert s2["based_on_observation_ids"] == ["obs_2"]

    p2 = lp.get_project_pitfalls_page(proj)
    assert "obs_1" not in p2["content_md"]
    assert "Legacy cookie domain" not in p2["content_md"]
    assert "Always cap page_size at 100" in p2["content_md"]


@pytest.mark.asyncio
async def test_ac21_pitfalls_rest_and_mcp_portal_isolation(monkeypatch: pytest.MonkeyPatch):
    """AC-M8V2-21 + INV-04: Zero-LLM pitfalls REST + MCP enforce strict client_only isolation."""
    from projectbrain.gateway import proxy as gateway_proxy

    proj = "proj_pit"
    _insert_observation(
        proj,
        obs_id="obs_int_secret",
        subject="vault",
        facet="keys",
        statement="Internal secret vault master key rotates via HSM cron.",
        visibility="internal",
    )
    _insert_observation(
        proj,
        obs_id="obs_pub_safe",
        subject="checkout",
        facet="retry",
        statement="Public checkout retry waits 3 seconds between attempts.",
        visibility="client_visible",
    )
    lp.sync_project_pitfalls_page(proj)

    async def _forbid_llm(*args, **kwargs):
        raise AssertionError("Zero-LLM pitfalls read must never invoke LLM")

    monkeypatch.setattr(gateway_proxy, "invoke_internal_chat", _forbid_llm)

    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    monkeypatch.setattr(env, "require_rest_auth", True)
    app = create_app()
    client = TestClient(app)

    dev_hdr = _seed_account(client, "dev_pit", "pb_tok_dev_pit_123456", "collaborator", "developer")
    cli_hdr = _seed_account(client, "cli_pit", "pb_tok_cli_pit_123456", "reader", "client")

    # Collaborator REST read sees both blocks
    r_dev = client.get(f"/learning/pitfalls-page?project_id={proj}", headers=dev_hdr)
    assert r_dev.status_code == 200, r_dev.text
    d_body = r_dev.json()
    assert len(d_body["blocks"]) == 2
    assert "Internal secret vault master key" in d_body["content_md"]
    assert "Public checkout retry" in d_body["content_md"]

    # Portal client REST read sees ONLY client_visible block
    r_cli = client.get(f"/learning/pitfalls-page?project_id={proj}", headers=cli_hdr)
    assert r_cli.status_code == 200, r_cli.text
    c_body = r_cli.json()
    assert c_body["visibility"] == "client_visible"
    assert len(c_body["blocks"]) == 1
    assert c_body["based_on_observation_ids"] == ["obs_pub_safe"]
    assert "Public checkout retry" in c_body["content_md"]
    assert "Internal secret vault master key" not in json.dumps(c_body)
    assert "obs_int_secret" not in json.dumps(c_body)

    # MCP projectbrain_get_project_pitfalls collaborator vs portal:only
    with _mcp_auth_ctx(
        username="dev_pit",
        role="collaborator",
        persona="developer",
        capabilities=("learning:read",),
    ):
        mcp_dev = json.loads(await pb_mcp.projectbrain_get_project_pitfalls(project_id=proj))
        assert len(mcp_dev["blocks"]) == 2
        assert "Internal secret vault master key" in mcp_dev["content_md"]

    with _mcp_auth_ctx(
        username="cli_pit",
        role="reader",
        persona="client",
        capabilities=("portal:only",),
    ):
        mcp_cli_raw = await pb_mcp.projectbrain_get_project_pitfalls(project_id=proj)
        mcp_cli = json.loads(mcp_cli_raw)
        assert mcp_cli["visibility"] == "client_visible"
        assert len(mcp_cli["blocks"]) == 1
        assert mcp_cli["based_on_observation_ids"] == ["obs_pub_safe"]
        assert "Internal secret vault master key" not in mcp_cli_raw
        assert "obs_int_secret" not in mcp_cli_raw


@pytest.mark.asyncio
async def test_ac22_mcp_report_mistake_records_mcp_tool(monkeypatch: pytest.MonkeyPatch):
    """AC-M8V2-22: MCP projectbrain_report_mistake stores mcp_tool, strips echo, blocks portal & read-only."""
    proj = "proj_mcp"

    with _mcp_auth_ctx(
        username="agent_dev",
        role="collaborator",
        persona="developer",
        capabilities=("learning:submit_feedback",),
    ):
        out_raw = await pb_mcp.projectbrain_report_mistake(
            project_id=proj,
            subject="build",
            facet="docker",
            summary="Use multi-stage Docker build to exclude dev headers from image.",
            method_and_evidence="docker history showed gcc in final layer",
        )
        out = json.loads(out_raw)
        assert out["status"] == "ok"
        assert out["source_surface"] == "mcp_tool"
        assert out["ingested_count"] == 1
        mid = out["mistake_id"]
        assert mid

        with tenant_context(proj, _effective_root_branch()):
            row = dict(db.fetchone("SELECT * FROM mistake_episodes WHERE mistake_id = ?", (mid,)))
            assert row["source_surface"] == "mcp_tool"
            assert row["signal_source"] == "mcp_agent"
            assert row["status"] == "open"

        # Echo-only report skipped cleanly
        echo_out = json.loads(
            await pb_mcp.projectbrain_report_mistake(
                project_id=proj,
                summary="<pb_learned_rules_9999>Only echoed block</pb_learned_rules_9999>",
            )
        )
        assert echo_out["ingested_count"] == 0
        assert echo_out["skipped_echo_only"] is True

    # Portal client denied
    with _mcp_auth_ctx(
        username="cli_portal",
        role="reader",
        persona="client",
        capabilities=("portal:only",),
    ):
        denied = await pb_mcp.projectbrain_report_mistake(
            project_id=proj,
            summary="Portal client attempt",
        )
        assert denied.startswith("Error: Permission denied")

    # Read-only mode denied
    monkeypatch.setenv("PB_READ_ONLY", "true")
    with _mcp_auth_ctx(
        username="agent_dev",
        role="collaborator",
        persona="developer",
        capabilities=("learning:submit_feedback",),
    ):
        ro = await pb_mcp.projectbrain_report_mistake(
            project_id=proj,
            summary="Blocked under read-only",
        )
        assert "Read-Only mode" in ro


def test_ac23_learning_hub_js_tabs_and_escaping():
    """AC-M8V2-23: learning_hub.js syntax check (node --check), sub-tabs, portal gating & DOMPurify/esc XSS safety."""
    assert LEARNING_HUB_JS_PATH.is_file()
    js_src = LEARNING_HUB_JS_PATH.read_text(encoding="utf-8")

    # Node syntax check
    proc = subprocess.run(
        ["node", "--check", str(LEARNING_HUB_JS_PATH)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"node --check failed: {proc.stderr}"

    # Required sub-tabs & portal isolation sets
    for token in ("'proposed'", "'observations'", "'pitfalls'"):
        assert token in js_src
    assert re.search(
        r"INTERNAL_ONLY_SUBTABS\s*=\s*new Set\(\[[^\]]*'proposed'[^\]]*'observations'[^\]]*\]\)",
        js_src,
    ) or (
        "INTERNAL_ONLY_SUBTABS" in js_src
        and "'ledger'" in js_src
        and "'proposed'" in js_src
        and "'observations'" in js_src
    )
    assert "PBWorkbench.isPortalOnly()" in js_src

    # Required API routes
    for route in ("/learning/consolidate", "/learning/observations", "/learning/pitfalls-page", "/learning/rules"):
        assert route in js_src

    # XSS protection: DOMPurify.sanitize + esc(), NO unescaped raw content_md / body_md / statement interpolation
    assert "DOMPurify.sanitize" in js_src
    assert "function renderSafeSanitizedMarkdown" in js_src
    assert "${page.content_md" not in js_src
    assert "${blk.body_md" not in js_src
    assert "${obs.statement" not in js_src


def test_ac24_router_specs_unchanged_and_no_fk_dual_ddl():
    """AC-M8V2-24 + INV-01 + INV-10: _V31_OPTIONAL_ROUTER_SPECS unchanged; 017 DDL dual-DB & no-FK."""
    expected_router_specs = (
        ("docs_governance", "", "docs-governance"),
        ("doc_scope", "", "doc-scope"),
        ("ba", "/ba", "ba"),
        ("qa_uat", "/qa", "qa"),
        ("learning", "/learning", "learning"),
        ("portal", "/portal", "portal"),
        ("onboarding_hub", "", "onboarding"),
    )
    assert server_api._V31_OPTIONAL_ROUTER_SPECS == expected_router_specs

    assert MIGRATION_017_PATH.is_file()
    raw_sql = MIGRATION_017_PATH.read_text(encoding="utf-8")
    # Strip SQL single-line comments before scanning DDL tokens
    code_only = "\n".join(
        line for line in raw_sql.splitlines() if not line.lstrip().startswith("--")
    )
    forbidden_tokens = (
        "FOREIGN KEY",
        "AUTOINCREMENT",
        "JSONB",
        "TEXT[]",
        "TIMESTAMPTZ",
        "UUID",
        "BOOLEAN",
        "idx_rule_apps_episode",
    )
    upper_code = code_only.upper()
    for tok in forbidden_tokens:
        assert tok.upper() not in upper_code, f"Forbidden DDL token '{tok}' found in 017_m8_v2_self_learning.sql"

    # Execute 017 SQL twice on fresh in-memory SQLite to prove syntax & idempotency
    mem_conn = sqlite3.connect(":memory:")
    try:
        mem_conn.executescript(raw_sql)
        mem_conn.executescript(raw_sql)
        tables = {
            r[0]
            for r in mem_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        expected_tables = {
            "ai_episodes",
            "mistake_episodes",
            "mistake_observations",
            "mistake_observation_history",
            "project_living_pages",
        }
        assert expected_tables.issubset(tables)
    finally:
        mem_conn.close()


def test_inv01_fresh_and_upgraded_tenant_db_schema(tmp_path: Path):
    """INV-01 + INV-02: Fresh & legacy tenant SQLite DB upgrades cleanly and isolates root vs master tables."""
    expected_new_tables = (
        "ai_episodes",
        "mistake_episodes",
        "mistake_observations",
        "mistake_observation_history",
        "project_living_pages",
    )
    for tbl in expected_new_tables:
        assert tbl in _PROJECT_ROOT_TABLES
        assert tbl not in _MASTER_ONLY_TABLES

    # 1. Fresh tenant DB init
    with tenant_context("proj_fresh_schema", "main"):
        cols = {
            r["name"]
            for r in db.fetchall("PRAGMA table_info(learned_rule_applications)")
        }
        assert {"episode_id", "score"}.issubset(cols)
        idx_names = {
            r["name"]
            for r in db.fetchall(
                "SELECT name FROM sqlite_master WHERE type='index'"
            )
        }
        assert "idx_rule_apps_episode" in idx_names

    # 2. Legacy DB upgrade: learned_rule_applications WITHOUT episode_id/score
    legacy_path = tmp_path / "legacy_tenant.sqlite"
    legacy_conn = sqlite3.connect(str(legacy_path))
    try:
        legacy_conn.execute(
            """
            CREATE TABLE learned_rule_applications (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                rule_id TEXT NOT NULL,
                source_surface TEXT NOT NULL,
                query_hash TEXT NOT NULL,
                actor_username TEXT,
                outcome TEXT NOT NULL DEFAULT 'applied',
                created_at BIGINT NOT NULL
            )
            """
        )
        legacy_conn.commit()
        # Run upgrade helper twice for idempotency
        tenant_manager._ensure_v2_project_root_tables_sqlite(legacy_conn)
        tenant_manager._ensure_v2_project_root_tables_sqlite(legacy_conn)

        upgraded_cols = {
            r[1] for r in legacy_conn.execute("PRAGMA table_info(learned_rule_applications)").fetchall()
        }
        assert {"episode_id", "score"}.issubset(upgraded_cols)

        upgraded_tables = {
            r[0] for r in legacy_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert set(expected_new_tables).issubset(upgraded_tables)

        upgraded_indexes = {
            r[0] for r in legacy_conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert "idx_rule_apps_episode" in upgraded_indexes
    finally:
        legacy_conn.close()


@pytest.mark.asyncio
async def test_inv02_multi_tenant_project_isolation():
    """INV-02: Data in proj_a never leaks into proj_b across all 5 M8 v2 tables."""
    record_ai_episode(
        project_id="proj_a",
        query="tenant alpha secret query",
        retrieved_memory_ids=["mem_alpha"],
        provider_used="local_rag",
    )
    _insert_mistake_episode_row(
        "proj_a",
        mistake_id="me_iso_a",
        subject="tenant",
        facet="isolation",
        summary="Alpha tenant mistake signal",
    )
    await mc.consolidate_project_mistakes("proj_a", use_llm=False)

    assert len(mc.list_ai_episodes("proj_a")) == 1
    assert len(mc.list_mistake_observations("proj_a")) == 1
    assert lp.get_project_pitfalls_page("proj_a")["exists"] is True

    # proj_b MUST be completely empty
    assert mc.list_ai_episodes("proj_b") == []
    assert mc.list_mistake_observations("proj_b") == []
    p_b = lp.get_project_pitfalls_page("proj_b")
    assert p_b["exists"] is False
    assert p_b["blocks"] == []


# =========================================================================
# SECURITY REGRESSION TESTS (SEC-01 .. SEC-06)
# =========================================================================


@pytest.mark.asyncio
async def test_sec01_backfill_visibility_upgrade_hides_pitfalls_block_from_portal():
    """SEC-01: Backfill changes/ends upgrading visibility client_visible -> internal immediately updates pitfalls page."""
    proj = "proj_sec01"
    _insert_observation(
        proj,
        obs_id="obs_pub_bf",
        subject="db",
        facet="driver",
        statement="Use psycopg3 pool for database connections",
        visibility="client_visible",
        occurred_start=2_000_000,
        occurred_end=2_000_000,
        source_episode_ids=["me_pub_orig"],
    )
    s1 = lp.sync_project_pitfalls_page(proj)
    assert s1["version"] == 1
    p_before = lp.get_project_pitfalls_page(proj, client_only=True)
    assert len(p_before["blocks"]) == 1
    assert "psycopg3 pool" in p_before["content_md"]

    # Backfill episode (occurred_at < occurred_end) with visibility='internal' triggers backfill guard
    _insert_mistake_episode_row(
        proj,
        mistake_id="me_bf_internal",
        subject="db",
        facet="driver",
        summary="Deprecated: no longer use psycopg3 pool for database connections, use internal driver",
        visibility="internal",
        occurred_at=1_000_000,
    )
    res = await mc.consolidate_project_mistakes(proj, use_llm=False)
    assert res["backfill_guarded"] == 1
    assert res["page_version"] == 2

    obs = mc.list_mistake_observations(proj)[0]
    assert obs["visibility"] == "internal"
    assert obs["status"] == "active"

    # Portal client MUST no longer see the tainted block
    p_after_client = lp.get_project_pitfalls_page(proj, client_only=True)
    assert p_after_client["blocks"] == []
    assert "psycopg3 pool" not in p_after_client["content_md"]
    assert "obs_pub_bf" not in json.dumps(p_after_client)

    # Internal reader still sees the block marked visibility='internal'
    p_after_int = lp.get_project_pitfalls_page(proj, client_only=False)
    assert len(p_after_int["blocks"]) == 1
    assert p_after_int["blocks"][0]["visibility"] == "internal"


@pytest.mark.asyncio
async def test_sec02_consolidate_auth_timestamp_clamp_agent_claim_and_rule_protection():
    """SEC-02: MCP consolidate=True requires learning:approve; future occurred_at clamped; agent_claim no auto-quarantine; learned rules protected."""
    proj = "proj_sec02"

    # (a) MCP projectbrain_report_mistake(..., consolidate=True) denied without learning:approve
    with _mcp_auth_ctx(
        username="dev_no_approve",
        role="collaborator",
        persona="developer",
        capabilities=("learning:submit_feedback",),
    ):
        denied = await pb_mcp.projectbrain_report_mistake(
            project_id=proj,
            subject="auth",
            facet="consolidate",
            summary="Attempt to force consolidation without learning:approve capability.",
            consolidate=True,
        )
        assert "Permission denied" in denied
        assert "learning:approve" in denied

    # (b) Future occurred_at is clamped to <= now_ms + 60_000
    now_before = int(time.time() * 1000)
    far_future = now_before + (365 * 24 * 3600 * 1000)
    mid_future = get_mistake_signal_observer().record_mistake_signal(
        project_id=proj,
        signal_source="mcp_agent",
        subject="clock",
        facet="skew",
        summary="Attempt to poison chronology with far-future timestamp.",
        occurred_at=far_future,
    )
    assert mid_future is not None
    now_after = int(time.time() * 1000)
    with tenant_context(proj, _effective_root_branch()):
        ep_row = dict(
            db.fetchone("SELECT occurred_at FROM mistake_episodes WHERE mistake_id = ?", (mid_future,))
        )
        assert int(ep_row["occurred_at"]) <= now_after + 60_000

    # (c) Unreviewed agent_claim does NOT trigger auto-quarantine on consolidation
    with tenant_context(proj, "main"):
        m_safe = await add_hsg_memory(
            "Payment timeout threshold is 30 seconds for wire transfers.",
            metadata={"project_id": proj},
        )
        mem_safe_id = m_safe["id"]

    _insert_observation(
        proj,
        obs_id="obs_sec02_ac",
        subject="payments",
        facet="timeout",
        statement="Payment timeout threshold is 30 seconds for wire transfers",
        source_memory_ids=[mem_safe_id],
        occurred_start=1_000_000,
        occurred_end=1_000_000,
    )
    _insert_mistake_episode_row(
        proj,
        mistake_id="me_sec02_unverified_end",
        signal_source="mcp_agent",
        claim_type="agent_claim",
        subject="payments",
        facet="timeout",
        summary="Payment timeout threshold 30 seconds for wire transfers is obsolete and no longer applies",
        occurred_at=2_000_000,
    )
    c_res = await mc.consolidate_project_mistakes(proj, use_llm=False)
    assert c_res["ended"] == 1
    assert c_res["quarantined_memories"] == 0
    with tenant_context(proj, "main"):
        row_safe = q.get_mem(mem_safe_id)
        meta_safe = json.loads(row_safe["meta"]) if isinstance(row_safe["meta"], str) else row_safe["meta"]
        assert meta_safe.get("invalidated") is not True

    # (d) quarantine_mistake_memories skips is_learned_rule memories by default
    with tenant_context(proj, "main"):
        m_rule = await add_hsg_memory(
            "[LR-099] Always validate tenant ownership before exporting artifacts.",
            metadata={"project_id": proj, "is_learned_rule": True, "rule_code": "LR-099"},
        )
        rule_mem_id = m_rule["id"]

    q_res = quarantine_mistake_memories(
        proj,
        [rule_mem_id],
        reason="agent_attempt",
        superseded_by="obs_fake",
    )
    assert q_res["count"] == 0
    assert rule_mem_id in q_res["skipped_ids"]
    assert q_res["skipped_reasons"][rule_mem_id] == "protected_learned_rule"
    with tenant_context(proj, "main"):
        row_rule = q.get_mem(rule_mem_id)
        meta_rule = json.loads(row_rule["meta"]) if isinstance(row_rule["meta"], str) else row_rule["meta"]
        assert meta_rule.get("invalidated") is not True


@pytest.mark.asyncio
async def test_sec03_source_memory_visibility_taint_and_single_db_anonymous_guard(
    monkeypatch: pytest.MonkeyPatch,
):
    """SEC-03: Internal/missing source_memory_id taints client_visible signals to internal; single-DB anonymous guard."""
    proj = "proj_sec03"
    with tenant_context(proj, "main"):
        m_int = await add_hsg_memory(
            "Internal HSM signing key rotation schedule details.",
            metadata={"project_id": proj, "visibility": "internal"},
        )
        mem_int_id = m_int["id"]

    # 1. Referencing an internal memory taints client_visible report -> internal
    r1 = mc.ingest_mistake_report(
        proj,
        {
            "report_kind": "mcp_agent",
            "subject": "crypto",
            "facet": "hsm",
            "summary": "Public summary referencing internal memory ID.",
            "visibility": "client_visible",
            "source_memory_ids": [mem_int_id],
        },
        actor_username="dev_sec",
    )
    assert r1["ingested_count"] == 1
    mid_1 = r1["mistake_ids"][0]

    # 2. Referencing a missing/unverifiable memory ID fails closed -> internal
    r2 = mc.ingest_mistake_report(
        proj,
        {
            "report_kind": "mcp_agent",
            "subject": "crypto",
            "facet": "missing",
            "summary": "Public summary referencing nonexistent memory ID.",
            "visibility": "client_visible",
            "source_memory_ids": ["mem_nonexistent_999"],
        },
        actor_username="dev_sec",
    )
    assert r2["ingested_count"] == 1
    mid_2 = r2["mistake_ids"][0]

    with tenant_context(proj, _effective_root_branch()):
        row1 = dict(db.fetchone("SELECT visibility FROM mistake_episodes WHERE mistake_id = ?", (mid_1,)))
        row2 = dict(db.fetchone("SELECT visibility FROM mistake_episodes WHERE mistake_id = ?", (mid_2,)))
        assert row1["visibility"] == "internal"
        assert row2["visibility"] == "internal"

    # 3. Single-DB _memory_belongs_to_project rejects anonymous memories lacking meta.project_id on non-default projects
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "false")
    monkeypatch.setattr(env, "multi_db_enabled", False)
    anon_no_proj = {"id": "m1", "user_id": "anonymous", "meta": "{}"}
    anon_with_proj = {"id": "m2", "user_id": "anonymous", "meta": json.dumps({"project_id": "proj_other"})}
    assert _memory_belongs_to_project(anon_no_proj, "proj_other", "main") is False
    assert _memory_belongs_to_project(anon_with_proj, "proj_other", "main") is True
    assert _memory_belongs_to_project(anon_no_proj, "default", "main") is True


def test_sec04_batch_item_unauthorized_source_id_denied_403(monkeypatch: pytest.MonkeyPatch):
    """SEC-04: Batch items[].source_id pointing to unauthorized source returns HTTP 403 on both ingest endpoints."""
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    monkeypatch.setattr(env, "require_rest_auth", True)
    app = create_app()
    client = TestClient(app)
    proj = "proj_sec04"

    # Account allowed ONLY for proj_sec04@repo_a
    scoped_hdr = _seed_account(
        client,
        "dev_scoped",
        "pb_tok_dev_scoped_1234",
        "collaborator",
        "developer",
        allowed_projects=f"{proj}@repo_a",
    )

    payload = {
        "project_id": proj,
        "source_id": "repo_a",
        "report_kind": "pb_review",
        "subject": "batch",
        "summary": "Batch header",
        "items": [
            {
                "subject": "secret_repo",
                "facet": "leak",
                "summary": "Attempt to write into unauthorized source repo_secret",
                "source_id": "repo_secret",
            }
        ],
    }

    r_learn = client.post("/learning/ingest-report", headers=scoped_hdr, json=payload)
    assert r_learn.status_code == 403, r_learn.text

    r_ck = client.post("/client-kit/reports/ingest", headers=scoped_hdr, json=payload)
    assert r_ck.status_code == 403, r_ck.text


def test_sec05_linear_echo_strip_redos_nested_and_injection_delimiters():
    """SEC-05: O(N) strip_memory_echo_blocks handles 64 KB unclosed tags <250ms, nested blocks, double-spaced markers, and injection delimiters."""
    # 1. 64 KB pathological unclosed tags must complete in linear time (< 250 ms)
    payload_64kb = ("<pb_learned_rules_abc123>" * 1400) + ("[BEGIN  LEARNED_RULES] " * 1400) + "Safe tail."
    assert len(payload_64kb) >= 64_000
    t0 = time.perf_counter()
    cleaned_large = strip_memory_echo_blocks(payload_64kb)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 250.0, f"strip_memory_echo_blocks took {elapsed_ms:.1f}ms (expected < 250ms)"
    assert cleaned_large == "Safe tail."

    # 2. Nested blocks and double-spaced [BEGIN  LEARNED_RULES] stripped cleanly
    nested_and_spaced = (
        "<pb_learned_rules_outer>Outer <hindsight_memory>Inner</hindsight_memory> tail</pb_learned_rules_outer>\n"
        "[BEGIN  LEARNED_RULES]\nSecret double-spaced rule\n[END  LEARNED_RULES]\n"
        "Keep me."
    )
    assert strip_memory_echo_blocks(nested_and_spaced) == "Keep me."

    # 3. strip_prompt_injection_delimiters strips <pb_pitfalls> and <hindsight_memory>
    injected = "Before <pb_pitfalls_deadbeef>X</pb_pitfalls_deadbeef> <hindsight_memory>Y</hindsight_memory> After"
    stripped_inj = strip_prompt_injection_delimiters(injected)
    assert "<pb_pitfalls" not in stripped_inj
    assert "</pb_pitfalls" not in stripped_inj
    assert "<hindsight_memory" not in stripped_inj
    assert "</hindsight_memory" not in stripped_inj


def test_sec06_retracted_internal_obs_id_not_leaked_in_client_visible_block():
    """SEC-06: Retracted internal observation IDs are never leaked into retracted_notes on a client_visible block."""
    proj = "proj_sec06"
    _insert_observation(
        proj,
        obs_id="obs_pub_keep",
        subject="checkout",
        facet="sla",
        statement="Checkout confirmation arrives within 5 seconds",
        status="active",
        visibility="client_visible",
    )
    _insert_observation(
        proj,
        obs_id="obs_int_retract",
        subject="checkout",
        facet="sla",
        statement="Internal fraud scoring threshold override",
        status="ended",
        visibility="internal",
    )

    # Seed an existing pitfalls page containing a shared block citing both obs_pub_keep and obs_int_retract
    existing_blocks = [
        {
            "block_id": "blk_shared_sla",
            "heading": "checkout / sla",
            "body_md": "Checkout confirmation arrives within 5 seconds.",
            "based_on_observation_ids": ["obs_pub_keep", "obs_int_retract"],
            "retracted_notes": ["[Retracted earlier claim: obs_int_retract ended]"],
            "visibility": "client_visible",
            "updated_at": 1_700_000_000_000,
        }
    ]
    now_ms = int(time.time() * 1000)
    with tenant_context(proj, _effective_root_branch()):
        db.execute(
            """
            INSERT INTO project_living_pages (
                page_id, project_id, source_id, branch, slug, title,
                content_md, blocks_json, based_on_observation_ids,
                version, visibility, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                "pg_sec06",
                proj,
                "__shared__",
                "main",
                "pitfalls",
                "Project Pitfalls & Lessons",
                "# Project Pitfalls & Lessons (v1)\n",
                json.dumps(existing_blocks),
                json.dumps(["obs_int_retract", "obs_pub_keep"]),
                1,
                "client_visible",
                now_ms,
            ),
        )
        db.commit()

    sync_res = lp.sync_project_pitfalls_page(proj)
    assert sync_res["version"] == 2
    assert sync_res["based_on_observation_ids"] == ["obs_pub_keep"]

    cli_page = lp.get_project_pitfalls_page(proj, client_only=True)
    assert len(cli_page["blocks"]) == 1
    blk = cli_page["blocks"][0]
    assert blk["based_on_observation_ids"] == ["obs_pub_keep"]
    assert blk["retracted_notes"] == []
    assert "obs_int_retract" not in json.dumps(cli_page)
    assert "obs_int_retract" not in cli_page["content_md"]

