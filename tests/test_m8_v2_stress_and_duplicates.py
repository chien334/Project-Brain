"""Comprehensive stress, multi-iteration & duplicate-scenario suite for M8 v2 Self-Learning.

Covers all 12 fixed bug classes (`BUG-01..BUG-09`, `L-01`, `L-02`), `P1`/`P2` multi-DB &
custom `root_branch` invariants, and end-to-end live lifespan + MCP parity + runtime metadata:
- `BUG-01` + `L-02`: Post-proposal visibility taint & legacy `submit_feedback` internal taint
- `BUG-02`: Same-day repeated & duplicate learning (iterations 1..5, open dedup, post-consolidation repeats,
  distinct episode_id / actor_username / doc_key)
- `BUG-03`: No duplicate `LR-002` on human approval + repeated consolidation passes
- `BUG-04`: `ends` lifecycle (pending auto-revoke + block approval; verified active `needs_revalidation` + purge)
- `BUG-05`: Vietnamese Unicode tokenization, simhash separation, CJK preservation, diacritic ranking
- `BUG-06` + `BUG-07`: `_END_MARKERS` false-positive guards & Qwen/DeepSeek `<think>` JSON parsing
- `BUG-08` + `BUG-09` + `L-01`: single `changes` keeps `proof_count=1`, idempotent quarantine,
  `mcp_agent` empty-evidence `verified_fact` -> `agent_claim` downgrade
- `P1` + `P2`: custom `root_branch='develop'`, non-`main` `run_consolidation_tick()`, atomic pitfalls upsert,
  `source_id` fallback to `__shared__`, case-insensitive `subject` filter
- E2E live app lifespan (`with TestClient(app) as client:`), full HTTP multi-iteration lifecycle,
  MCP local/remote JSON shape parity, and `run_pm_doc_generation` runtime metadata parity.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

from projectbrain.ai import mcp as pb_mcp
from projectbrain.ai.ollama import OllamaAdapter
from projectbrain.ai.runtime_settings import run_pm_doc_generation
from projectbrain.core.config import env
from projectbrain.core.db import db, q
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
    get_mistake_signal_observer,
    register_audit_hook,
    register_learned_rules_provider,
    reset_v31_contracts,
)
from projectbrain.memory import decay
from projectbrain.memory.hsg import (
    add_hsg_memory,
    compute_simhash,
    invalidate_source_query_cache,
    quarantine_mistake_memories,
)
from projectbrain.server import api as server_api
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes
from projectbrain.utils.text import tokenize


@pytest.fixture(autouse=True)
def isolated_stress_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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
        "openai_key",
        "minimax_key",
        "local_ai_base_url",
        "local_ai_api_key",
        "min_score",
        "root_branch",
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
        "PB_ODC_LOCAL_ONLY",
        "PB_EMBED_KIND",
        "PB_ROOT_BRANCH",
        "PB_READ_ONLY",
        "PB_REMOTE_URL",
        "PB_CLIENT_WRITE_RATE_LIMIT",
        "PB_M8_PROMOTE_PROOF_THRESHOLD",
        "PB_M8_CONSOLIDATE_INTERVAL_SECONDS",
        "PB_M8_CONSOLIDATE_LLM_MODEL",
        "PB_M8_FEEDBACK_SCORE_PENALTY",
        "PB_M8_ECHO_STRIP_ENABLED",
        "PB_M8_SYSTEM_LEARNER_USER",
    )
    saved_os = {k: os.environ.get(k) for k in env_keys}
    for k in env_keys:
        monkeypatch.delenv(k, raising=False)

    db_file = tmp_path / "m8v2_stress.sqlite"
    monkeypatch.setenv("PB_DB_PATH", str(db_file))
    monkeypatch.setenv("OM_DB_PATH", str(db_file))
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.setenv("PB_ALLOW_REGISTRATION", "true")
    monkeypatch.setenv("PB_CLIENT_WRITE_RATE_LIMIT", "200")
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


# =========================================================================
# 1. BUG-02: Same-Day Repeated & Duplicate Learning (Iterations 1..5)
# =========================================================================


@pytest.mark.asyncio
async def test_bug02_same_day_repeated_and_duplicate_learning_5_iterations():
    """BUG-02: Rapid open double-submit dedups; post-consolidation same-day repeats advance proof_count 1->5; distinct dimensions record independently."""
    proj = "proj_bug02"
    obs = get_mistake_signal_observer()
    base_ts = int(time.time() * 1000) - 60_000  # same UTC day, safely in the past

    # 1. Rapid open double-submit with identical fields deduplicates cleanly
    m1 = obs.record_mistake_signal(
        project_id=proj,
        signal_source="pb_test",
        subject="checkout",
        facet="idempotency",
        summary="Payment retry without idempotency key causes duplicate invoice charge.",
        method_and_evidence="pytest test_retry failed",
        claim_type="verified_fact",
        actor_username="alice",
        occurred_at=base_ts,
    )
    m1_dup = obs.record_mistake_signal(
        project_id=proj,
        signal_source="pb_test",
        subject="checkout",
        facet="idempotency",
        summary="Payment retry without idempotency key causes duplicate invoice charge.",
        method_and_evidence="pytest test_retry failed",
        claim_type="verified_fact",
        actor_username="alice",
        occurred_at=base_ts + 500,
    )
    assert m1 is not None
    assert m1_dup is None  # deduplicated while still open

    # 2. Post-consolidation same-day repeats (iterations 1..5) advance proof_count 1 -> 2 -> 3 -> 4 -> 5
    # and auto-propose LR-001 ONCE at proof_count == 2 with zero duplicate LR-n rules
    c1 = await mc.consolidate_project_mistakes(proj, use_llm=False)
    assert c1["created"] == 1
    assert c1["proposed_rules"] == 0
    assert mc.list_mistake_observations(proj)[0]["proof_count"] == 1

    for iteration in range(2, 6):
        mid = obs.record_mistake_signal(
            project_id=proj,
            signal_source="pb_test",
            subject="checkout",
            facet="idempotency",
            summary="Payment retry without idempotency key causes duplicate invoice charge.",
            method_and_evidence=f"pytest run #{iteration} failed",
            claim_type="verified_fact",
            actor_username="alice",
            occurred_at=base_ts + (iteration * 1000),
        )
        assert mid is not None, f"Iteration {iteration} should create a fresh episode after prior was consolidated"
        c_res = await mc.consolidate_project_mistakes(proj, use_llm=False)
        assert c_res["repeated"] == 1
        assert mc.list_mistake_observations(proj)[0]["proof_count"] == iteration
        if iteration == 2:
            assert c_res["proposed_rules"] == 1
        else:
            assert c_res["proposed_rules"] == 0

    all_rules = le.list_learned_rules(proj, status="pending")
    assert len(all_rules) == 1
    assert all_rules[0]["rule_code"] == "LR-001"

    # 3. Same-day open signals with distinct episode_id, actor_username, or doc_key record independently
    proj_dim = "proj_bug02_dims"
    e_ep1 = obs.record_mistake_signal(
        project_id=proj_dim,
        signal_source="mcp_agent",
        subject="orders",
        facet="validation",
        summary="Order total must reject negative line quantities.",
        episode_id="ep_001",
        actor_username="alice",
        doc_key="api_orders",
        occurred_at=base_ts,
    )
    e_ep2 = obs.record_mistake_signal(
        project_id=proj_dim,
        signal_source="mcp_agent",
        subject="orders",
        facet="validation",
        summary="Order total must reject negative line quantities.",
        episode_id="ep_002",
        actor_username="alice",
        doc_key="api_orders",
        occurred_at=base_ts + 100,
    )
    e_bob = obs.record_mistake_signal(
        project_id=proj_dim,
        signal_source="mcp_agent",
        subject="orders",
        facet="validation",
        summary="Order total must reject negative line quantities.",
        episode_id="ep_001",
        actor_username="bob",
        doc_key="api_orders",
        occurred_at=base_ts + 200,
    )
    e_doc2 = obs.record_mistake_signal(
        project_id=proj_dim,
        signal_source="mcp_agent",
        subject="orders",
        facet="validation",
        summary="Order total must reject negative line quantities.",
        episode_id="ep_001",
        actor_username="alice",
        doc_key="api_payments",
        occurred_at=base_ts + 300,
    )
    recorded_ids = [e_ep1, e_ep2, e_bob, e_doc2]
    assert all(mid is not None for mid in recorded_ids)
    assert len(set(recorded_ids)) == 4


# =========================================================================
# 2. BUG-01 + L-02: Post-Proposal Visibility Taint & Legacy Feedback Taint
# =========================================================================


@pytest.mark.asyncio
async def test_bug01_and_l02_post_proposal_visibility_taint_and_legacy_feedback_taint():
    """BUG-01 + L-02: Post-proposal internal episode taints observation, pending rule, feedback, pitfalls page & merges M2; legacy submit_feedback also taints."""
    proj = "proj_bug01"
    with tenant_context(proj, "main"):
        m1 = await add_hsg_memory(
            "Public checkout retry waits 2 seconds before retrying payment.",
            metadata={"project_id": proj, "visibility": "client_visible"},
        )
        m2 = await add_hsg_memory(
            "Internal payment gateway retry secret circuit-breaker threshold is 5.",
            metadata={"project_id": proj, "visibility": "internal"},
        )
        m1_id, m2_id = m1["id"], m2["id"]

    now_ms = int(time.time() * 1000) - 30_000
    obs = get_mistake_signal_observer()

    # Ep 1 + Ep 2 (client_visible, M1) -> pending LR-001 with client_visible
    assert obs.record_mistake_signal(
        project_id=proj,
        signal_source="pb_test",
        claim_type="verified_fact",
        subject="checkout",
        facet="retry",
        summary="Checkout retry interval should wait 5 seconds before retrying payment.",
        method_and_evidence="test_retry_1",
        source_memory_ids=[m1_id],
        visibility="client_visible",
        actor_username="alice",
        occurred_at=now_ms,
    )
    await mc.consolidate_project_mistakes(proj, use_llm=False)

    assert obs.record_mistake_signal(
        project_id=proj,
        signal_source="pb_test",
        claim_type="verified_fact",
        subject="checkout",
        facet="retry",
        summary="Checkout retry interval should wait 5 seconds before retrying payment.",
        method_and_evidence="test_retry_2",
        source_memory_ids=[m1_id],
        visibility="client_visible",
        actor_username="bob",
        occurred_at=now_ms + 1000,
    )
    c2 = await mc.consolidate_project_mistakes(proj, use_llm=False)
    assert c2["proposed_rules"] == 1
    p_rule_before = le.list_learned_rules(proj, status="pending")[0]
    assert p_rule_before["visibility"] == "client_visible"
    assert len(lp.get_project_pitfalls_page(proj, client_only=True)["blocks"]) == 1

    # Ep 3 (internal, M2) -> MUST taint observation + pending rule + feedback to internal, hide pitfalls, merge M2
    assert obs.record_mistake_signal(
        project_id=proj,
        signal_source="pb_test",
        claim_type="verified_fact",
        subject="checkout",
        facet="retry",
        summary="Checkout retry interval should wait 5 seconds before retrying payment.",
        method_and_evidence="internal trace on M2",
        source_memory_ids=[m2_id],
        visibility="internal",
        actor_username="carol",
        occurred_at=now_ms + 2000,
    )
    await mc.consolidate_project_mistakes(proj, use_llm=False)

    obs_after = mc.list_mistake_observations(proj)[0]
    assert obs_after["visibility"] == "internal"
    assert set([m1_id, m2_id]).issubset(set(obs_after["source_memory_ids"]))

    p_rule_after = le.list_learned_rules(proj, status="pending")[0]
    assert p_rule_after["visibility"] == "internal"

    with tenant_context(proj, _effective_root_branch()):
        fb_row = dict(
            db.fetchone("SELECT * FROM ai_feedback_records WHERE id = ?", (p_rule_after["feedback_id"],))
        )
        assert fb_row["visibility"] == "internal"
        fb_mems = json.loads(fb_row["source_memory_ids_json"])
        assert m1_id in fb_mems and m2_id in fb_mems

    # Portal pitfalls view MUST hide the now-internal block
    assert lp.get_project_pitfalls_page(proj, client_only=True)["blocks"] == []

    # Approving LR-001 keeps visibility='internal' AND quarantines BOTH M1 and M2
    rev = await le.review_feedback(
        proj,
        p_rule_after["feedback_id"],
        decision="approve",
        reviewer_username="lead_pm",
        reviewer_persona="pm",
        reviewer_role="collaborator",
        visibility="client_visible",  # attempt downgrade -> lattice keeps internal!
        has_default_token=False,
    )
    assert rev["rule"]["visibility"] == "internal"
    assert set(rev["quarantined_memories"]["quarantined_ids"]) >= {m1_id, m2_id}
    with tenant_context(proj, "main"):
        for mid in (m1_id, m2_id):
            row = q.get_mem(mid)
            meta = json.loads(row["meta"]) if isinstance(row["meta"], str) else row["meta"]
            assert meta.get("invalidated") is True

    # L-02: Legacy submit_feedback citing an internal memory tightens client_visible -> internal
    with tenant_context(proj, "main"):
        m_int_leg = await add_hsg_memory(
            "Internal secrets vault endpoint details.",
            metadata={"project_id": proj, "visibility": "internal"},
        )
    fb_leg = le.submit_feedback(
        proj,
        source_surface="pm_search",
        feedback_type="wrong_fact",
        query_text="Vault details",
        user_correction_text="Use rotated HSM credentials.",
        source_memory_ids=[m_int_leg["id"]],
        submitted_by_username="dev_leg",
        submitted_by_persona="developer",
        submitted_by_role="collaborator",
        visibility="client_visible",
    )
    assert fb_leg["visibility"] == "internal"


# =========================================================================
# 3. BUG-03: No Duplicate LR-002 on Human Approval
# =========================================================================


@pytest.mark.asyncio
async def test_bug03_no_duplicate_lr002_on_human_approval():
    """BUG-03: alice submits -> consolidate (proof_count=1) -> bob approves LR-001 -> consolidate 3x -> proof_count stays 1, only LR-001 exists."""
    proj = "proj_bug03"
    fb = le.submit_feedback(
        proj,
        source_surface="pm_search",
        feedback_type="domain_rule",
        doc_key="sla_doc",
        query_text="Refund SLA",
        user_correction_text="Enterprise refunds settle within 2 business days.",
        submitted_by_username="alice",
        submitted_by_persona="developer",
        submitted_by_role="collaborator",
    )
    c1 = await mc.consolidate_project_mistakes(proj, use_llm=False)
    assert c1["created"] == 1
    assert mc.list_mistake_observations(proj)[0]["proof_count"] == 1

    rev = await le.review_feedback(
        proj,
        fb["id"],
        decision="approve",
        reviewer_username="bob",
        reviewer_persona="pm",
        reviewer_role="collaborator",
        has_default_token=False,
    )
    assert rev["rule"]["rule_code"] == "LR-001"

    # Run consolidation 3 consecutive times -> zero new rules, proof_count stays 1
    for _ in range(3):
        c_rep = await mc.consolidate_project_mistakes(proj, use_llm=False)
        assert c_rep["proposed_rules"] == 0

    obs = mc.list_mistake_observations(proj)
    assert len(obs) == 1
    assert obs[0]["proof_count"] == 1
    assert obs[0]["proposed_rule_id"] == rev["rule"]["id"]

    with tenant_context(proj, _effective_root_branch()):
        rules = db.fetchall("SELECT rule_code, status FROM learned_knowledge_rules WHERE project_id = ?", (proj,))
        assert len(rules) == 1
        assert rules[0]["rule_code"] == "LR-001"
        assert rules[0]["status"] == "active"


# =========================================================================
# 4. BUG-04: `ends` Lifecycle (Pending Auto-Revoke + Active Needs-Revalidation)
# =========================================================================


@pytest.mark.asyncio
async def test_bug04_ends_lifecycle_pending_revoke_and_active_revalidation():
    """BUG-04: ends auto-revokes pending LR-n & blocks approval; verified_fact ends moves active LR-n to needs_revalidation & purges HSG."""
    obs_api = get_mistake_signal_observer()
    now_ms = int(time.time() * 1000) - 40_000

    # Part A: Pending LR-n auto-revoked when observation ends, and approval is blocked
    proj_a = "proj_bug04_pending"
    for i in range(2):
        assert obs_api.record_mistake_signal(
            project_id=proj_a,
            signal_source="pb_test",
            claim_type="verified_fact",
            subject="cache",
            facet="ttl",
            summary="Session Redis TTL must be configured to 15 seconds.",
            method_and_evidence=f"run {i}",
            actor_username=f"dev_{i}",
            occurred_at=now_ms + (i * 1000),
        )
        await mc.consolidate_project_mistakes(proj_a, use_llm=False)

    p_rule = le.list_learned_rules(proj_a, status="pending")[0]
    fb_id = p_rule["feedback_id"]

    # Newer 'ends' episode ends the observation -> auto-revokes pending rule & closes feedback
    assert obs_api.record_mistake_signal(
        project_id=proj_a,
        signal_source="pb_test",
        claim_type="verified_fact",
        subject="cache",
        facet="ttl",
        summary="Session Redis TTL 15 seconds is now deprecated and no longer applies.",
        method_and_evidence="migrated to sliding TTL",
        actor_username="lead_dev",
        occurred_at=now_ms + 5000,
    )
    c_end = await mc.consolidate_project_mistakes(proj_a, use_llm=False)
    assert c_end["ended"] == 1
    assert le.list_learned_rules(proj_a, status="pending") == []
    revoked = le.list_learned_rules(proj_a, status="revoked")
    assert len(revoked) == 1 and revoked[0]["id"] == p_rule["id"]

    with pytest.raises((ValueError, le.LearningValidationError)):
        await le.review_feedback(
            proj_a,
            fb_id,
            decision="approve",
            reviewer_username="lead_pm",
            reviewer_persona="pm",
            reviewer_role="collaborator",
            has_default_token=False,
        )

    # Part B: Active LR-n transitions to needs_revalidation + purges rule HSG memory on verified_fact ends
    proj_b = "proj_bug04_active"
    for i in range(2):
        assert obs_api.record_mistake_signal(
            project_id=proj_b,
            signal_source="pb_test",
            claim_type="verified_fact",
            subject="auth",
            facet="cookie",
            summary="Auth session cookie SameSite attribute must be Lax.",
            method_and_evidence=f"run {i}",
            actor_username=f"dev_{i}",
            occurred_at=now_ms + (i * 1000),
        )
        await mc.consolidate_project_mistakes(proj_b, use_llm=False)

    p_rule_b = le.list_learned_rules(proj_b, status="pending")[0]
    rev_b = await le.review_feedback(
        proj_b,
        p_rule_b["feedback_id"],
        decision="approve",
        reviewer_username="lead_pm",
        reviewer_persona="pm",
        reviewer_role="collaborator",
        has_default_token=False,
    )
    active_rule_id = rev_b["rule"]["id"]
    hsg_mem_id = rev_b["rule"].get("hsg_memory_id")
    assert rev_b["rule"]["status"] == "active"

    # Verified_fact ends episode -> active rule moves to needs_revalidation & HSG purged
    assert obs_api.record_mistake_signal(
        project_id=proj_b,
        signal_source="pb_test",
        claim_type="verified_fact",
        subject="auth",
        facet="cookie",
        summary="Auth session cookie SameSite Lax requirement is now obsolete and no longer applies.",
        method_and_evidence="verified_spec_update",
        actor_username="sec_lead",
        occurred_at=now_ms + 5000,
    )
    c_end_b = await mc.consolidate_project_mistakes(proj_b, use_llm=False)
    assert c_end_b["ended"] == 1

    reval_rules = le.list_learned_rules(proj_b, status="needs_revalidation")
    assert len(reval_rules) == 1
    assert reval_rules[0]["id"] == active_rule_id
    if hsg_mem_id:
        with tenant_context(proj_b, "main", source_id="__shared__"):
            assert q.get_mem(hsg_mem_id) is None


# =========================================================================
# 5. BUG-05: Vietnamese Unicode Tokenization, Simhash & Rule Matching
# =========================================================================


@pytest.mark.asyncio
async def test_bug05_vietnamese_unicode_tokenization_simhash_and_rule_matching():
    """BUG-05: Vietnamese diacritic tokenization, no simhash collision, CJK preserved, strict rule matching & diacritic ranking."""
    # 1. Tokenization
    assert tokenize("lỗi đăng nhập hệ thống") == ["loi", "dang", "nhap", "he", "thong"]
    cjk_toks = tokenize("用户登录失败")
    assert len(cjk_toks) >= 1 and any("用" in t or "用户登录失败" in t for t in cjk_toks)

    # 2. No simhash collision on unrelated Vietnamese sentences
    sh_a = compute_simhash("lỗi đăng nhập hệ thống xác thực người dùng")
    sh_b = compute_simhash("tạo đơn hàng mới cho khách hàng doanh nghiệp")
    assert sh_a != sh_b

    # 3. Rule matching precision: unrelated Vietnamese queries must NOT match 'lỗi đăng nhập hệ thống'
    proj = "proj_bug05_vi"
    fb_login = le.submit_feedback(
        proj,
        source_surface="pm_search",
        feedback_type="domain_rule",
        query_text="lỗi đăng nhập hệ thống",
        user_correction_text="Kiểm tra token hết hạn khi xử lý lỗi đăng nhập hệ thống.",
        submitted_by_username="alice",
        submitted_by_persona="developer",
        submitted_by_role="collaborator",
    )
    await le.review_feedback(
        proj,
        fb_login["id"],
        decision="approve",
        reviewer_username="bob",
        reviewer_persona="pm",
        reviewer_role="collaborator",
        has_default_token=False,
    )

    for unrelated_q in ("tạo đơn hàng mới", "không có", "lỗi"):
        hits = await le.learned_rules_provider.retrieve_matching_rules(
            project_id=proj,
            query=unrelated_q,
            persona="developer",
        )
        assert hits == [], f"Unrelated query {unrelated_q!r} falsely matched rule: {hits}"

    # Related query DOES match
    hits_ok = await le.learned_rules_provider.retrieve_matching_rules(
        project_id=proj,
        query="lỗi đăng nhập hệ thống",
        persona="developer",
    )
    assert len(hits_ok) == 1

    # 4. Exact-diacritic 'mã hóa dữ liệu' outranks 'mà hòa dù liều'
    proj_rank = "proj_bug05_rank"
    fb_exact = le.submit_feedback(
        proj_rank,
        source_surface="pm_search",
        feedback_type="domain_rule",
        query_text="mã hóa dữ liệu",
        user_correction_text="Sử dụng AES-256-GCM để mã hóa dữ liệu nhạy cảm.",
        submitted_by_username="alice",
        submitted_by_persona="developer",
        submitted_by_role="collaborator",
    )
    r_exact = await le.review_feedback(
        proj_rank,
        fb_exact["id"],
        decision="approve",
        reviewer_username="bob",
        reviewer_persona="pm",
        reviewer_role="collaborator",
        has_default_token=False,
    )
    fb_near = le.submit_feedback(
        proj_rank,
        source_surface="pm_search",
        feedback_type="domain_rule",
        query_text="mà hòa dù liều",
        user_correction_text="Ghi chú không liên quan mà hòa dù liều.",
        submitted_by_username="alice",
        submitted_by_persona="developer",
        submitted_by_role="collaborator",
    )
    r_near = await le.review_feedback(
        proj_rank,
        fb_near["id"],
        decision="approve",
        reviewer_username="bob",
        reviewer_persona="pm",
        reviewer_role="collaborator",
        has_default_token=False,
    )

    ranked = await le.learned_rules_provider.retrieve_matching_rules(
        project_id=proj_rank,
        query="mã hóa dữ liệu",
        persona="developer",
    )
    assert len(ranked) >= 1
    assert ranked[0]["rule_code"] == r_exact["rule"]["rule_code"]
    if len(ranked) >= 2:
        assert ranked[0]["score"] > ranked[1]["score"]
        assert ranked[1]["rule_code"] == r_near["rule"]["rule_code"]


# =========================================================================
# 6. BUG-06 + BUG-07: `_END_MARKERS` False-Positive Guard & `<think>` JSON
# =========================================================================


@pytest.mark.asyncio
async def test_bug06_and_bug07_end_markers_false_positives_and_think_json_extraction():
    """BUG-06: Negation/recurrence phrasing never falsely triggers ends. BUG-07: Qwen/DeepSeek <think> JSON extraction."""
    # BUG-06: None of these recurrence/bug phrases should classify as 'ends'
    cases = [
        (
            "api",
            "tax",
            "Tax calculator returns wrong tax rate for EU orders",
            "Reviewer said tax calculator returns wrong tax rate for EU orders",
        ),
        (
            "api",
            "tax",
            "Tax calculator returns wrong tax rate for EU orders",
            "Service still returns wrong tax rate for EU orders",
        ),
        (
            "payment",
            "invoice",
            "Thanh toán bị lỗi sai thuế VAT cho đơn hàng doanh nghiệp",
            "Vẫn gặp lỗi sai thuế VAT cho đơn hàng doanh nghiệp khi thanh toán",
        ),
        (
            "audit",
            "cleanup",
            "Nightly cleanup job removed audit log entries prematurely",
            "Nightly cleanup job again removed audit log entries prematurely",
        ),
    ]
    for idx, (subj, facet, orig_stmt, follow_up) in enumerate(cases):
        proj = f"proj_bug06_{idx}"
        obs_api = get_mistake_signal_observer()
        base_ts = int(time.time() * 1000) - 20_000
        assert obs_api.record_mistake_signal(
            project_id=proj,
            signal_source="pb_test",
            claim_type="verified_fact",
            subject=subj,
            facet=facet,
            summary=orig_stmt,
            method_and_evidence="run 1",
            actor_username="alice",
            occurred_at=base_ts,
        )
        await mc.consolidate_project_mistakes(proj, use_llm=False)

        assert obs_api.record_mistake_signal(
            project_id=proj,
            signal_source="pb_test",
            claim_type="verified_fact",
            subject=subj,
            facet=facet,
            summary=follow_up,
            method_and_evidence="run 2",
            actor_username="bob",
            occurred_at=base_ts + 2000,
        )
        res = await mc.consolidate_project_mistakes(proj, use_llm=False)
        assert res["ended"] == 0, f"False-positive 'ends' triggered for: {follow_up!r}"
        obs_list = mc.list_mistake_observations(proj)
        assert all(o["status"] == "active" for o in obs_list)

    # BUG-07: Qwen/DeepSeek <think> blocks & trailing braces in _extract_llm_json
    # (a) Closed <think> containing JSON example before actual answer
    closed_think = (
        '<think>Maybe {"relation":"ends","target_observation_id":"obs_fake"}? '
        "No, it is clearly a repeat.</think>\n"
        '{"relation": "repeats", "target_observation_id": "obs_1", '
        '"merged_statement": "Merged clean", "reason": "same issue"}'
    )
    parsed_a = mc._extract_llm_json(closed_think)
    assert parsed_a is not None
    assert parsed_a["relation"] == "repeats"
    assert parsed_a["target_observation_id"] == "obs_1"

    # (b) Valid JSON followed by trailing {obs_1} note
    trailing_brace = (
        '{"relation": "changes", "target_observation_id": "obs_1", '
        '"merged_statement": "Updated truth", "reason": "changed"} '
        "Note referencing {obs_1}."
    )
    parsed_b = mc._extract_llm_json(trailing_brace)
    assert parsed_b is not None
    assert parsed_b["relation"] == "changes"
    assert parsed_b["target_observation_id"] == "obs_1"

    # (c) Unclosed truncated <think> block must return None (trigger deterministic fallback)
    unclosed_think = (
        '<think>Let me analyze: {"relation": "ends", "target_observation_id": "obs_1"} '
        "still thinking without closing tag..."
    )
    assert mc._extract_llm_json(unclosed_think) is None


# =========================================================================
# 7. BUG-08, BUG-09 & L-01: Changes Proof Count, Idempotent Quarantine & Claim Downgrade
# =========================================================================


@pytest.mark.asyncio
async def test_bug08_bug09_l01_changes_proof_count_idempotent_quarantine_and_claim_downgrade():
    """BUG-08: single changes keeps proof_count=1. BUG-09: idempotent quarantine. L-01: mcp_agent empty evidence downgrades to agent_claim."""
    proj = "proj_bug0809l01"
    obs_api = get_mistake_signal_observer()
    now_ms = int(time.time() * 1000) - 30_000

    with tenant_context(proj, "main"):
        m_mem = await add_hsg_memory(
            "Worker queue polling interval is 60 seconds.",
            metadata={"project_id": proj},
        )
        mem_id = m_mem["id"]
        db.execute("UPDATE memories SET feedback_score = 1.0, salience = 0.8 WHERE id = ?", (mem_id,))
        db.commit()

    # BUG-08: Single 'changes' transition keeps proof_count == 1 (does not inflate to 2 and auto-propose)
    assert obs_api.record_mistake_signal(
        project_id=proj,
        signal_source="pb_test",
        claim_type="verified_fact",
        subject="worker",
        facet="poll",
        summary="Worker queue polling interval uses 60 seconds timeout.",
        method_and_evidence="run 1",
        source_memory_ids=[mem_id],
        occurred_at=now_ms,
    )
    await mc.consolidate_project_mistakes(proj, use_llm=False)

    assert obs_api.record_mistake_signal(
        project_id=proj,
        signal_source="pb_test",
        claim_type="verified_fact",
        subject="worker",
        facet="poll",
        summary="Worker queue polling interval changed to 10 seconds instead of 60 seconds timeout.",
        method_and_evidence="run 2",
        occurred_at=now_ms + 2000,
    )
    c_chg = await mc.consolidate_project_mistakes(proj, use_llm=False)
    assert c_chg["changed"] == 1
    assert c_chg["proposed_rules"] == 0
    obs_list = mc.list_mistake_observations(proj)
    assert obs_list[0]["proof_count"] == 1

    # BUG-09: Memory already quarantined by 'changes' above -> calling quarantine again is a no-op
    with tenant_context(proj, "main"):
        sal_after_first = float(q.get_mem(mem_id)["salience"])
        fs_after_first = float(q.get_mem(mem_id)["feedback_score"])
    q_second = quarantine_mistake_memories(proj, [mem_id], reason="duplicate_attempt")
    assert q_second["count"] == 0
    assert q_second["skipped_reasons"][mem_id] == "already_quarantined"
    with tenant_context(proj, "main"):
        assert float(q.get_mem(mem_id)["salience"]) == pytest.approx(sal_after_first)
        assert float(q.get_mem(mem_id)["feedback_score"]) == pytest.approx(fs_after_first)

    # L-01: mcp_agent with empty method_and_evidence downgrades verified_fact -> agent_claim & does NOT auto-quarantine
    proj_l01 = "proj_l01"
    with tenant_context(proj_l01, "main"):
        m_l01 = await add_hsg_memory(
            "Batch export limit is 5000 rows per file.",
            metadata={"project_id": proj_l01},
        )
        m_l01_id = m_l01["id"]

    assert obs_api.record_mistake_signal(
        project_id=proj_l01,
        signal_source="pb_test",
        claim_type="verified_fact",
        subject="export",
        facet="limit",
        summary="Batch export limit is 5000 rows per file.",
        method_and_evidence="test_export",
        source_memory_ids=[m_l01_id],
        occurred_at=now_ms,
    )
    await mc.consolidate_project_mistakes(proj_l01, use_llm=False)

    ing = mc.ingest_mistake_report(
        proj_l01,
        {
            "report_kind": "mcp_agent",
            "claim_type": "verified_fact",  # self-asserted without evidence -> MUST downgrade!
            "subject": "export",
            "facet": "limit",
            "summary": "Batch export limit 5000 rows per file is obsolete and no longer applies.",
            "method_and_evidence": "   ",
            "occurred_at": now_ms + 3000,
        },
        actor_username="coding_agent",
    )
    assert ing["ingested_count"] == 1
    with tenant_context(proj_l01, _effective_root_branch()):
        ep_row = dict(
            db.fetchone("SELECT claim_type FROM mistake_episodes WHERE mistake_id = ?", (ing["mistake_ids"][0],))
        )
        assert ep_row["claim_type"] == "agent_claim"

    c_l01 = await mc.consolidate_project_mistakes(proj_l01, use_llm=False)
    assert c_l01["ended"] == 1
    assert c_l01["quarantined_memories"] == 0
    with tenant_context(proj_l01, "main"):
        row_l01 = q.get_mem(m_l01_id)
        meta_l01 = json.loads(row_l01["meta"]) if isinstance(row_l01["meta"], str) else row_l01["meta"]
        assert meta_l01.get("invalidated") is not True


# =========================================================================
# 8. P1 / P2: Custom `root_branch='develop'`, Non-`main` Tick, Upsert, Fallback & Subject Filter
# =========================================================================


@pytest.mark.asyncio
async def test_p1_p2_custom_root_branch_non_main_tick_atomic_upsert_subsource_and_subject_filter():
    """P1/P2: root_branch='develop', non-main tick, atomic upsert, __shared__ sub-source fallback, case-insensitive subject filter."""
    # 1. Custom root_branch='develop' project
    proj_dev = "proj_dev_root"
    tenant_manager.ensure_project_database(proj_dev, root_branch="develop")
    obs_api = get_mistake_signal_observer()
    now_ms = int(time.time() * 1000) - 10_000

    mid_dev = obs_api.record_mistake_signal(
        project_id=proj_dev,
        signal_source="pb_test",
        claim_type="verified_fact",
        subject="AuthService",
        facet="jwt",
        summary="Always verify JWT audience claim on develop branch.",
        method_and_evidence="pytest jwt",
        branch="develop",
        occurred_at=now_ms,
    )
    assert mid_dev is not None

    # 2. Non-main feature branch on same project -> discovered & consolidated by run_consolidation_tick()
    mid_feat = obs_api.record_mistake_signal(
        project_id=proj_dev,
        signal_source="pb_test",
        claim_type="verified_fact",
        subject="BillingWorker",
        facet="cron",
        summary="Feature branch cron job requires distributed lock.",
        method_and_evidence="pytest cron",
        branch="feat/billing-v2",
        occurred_at=now_ms + 500,
    )
    assert mid_feat is not None

    tick = await mc.run_consolidation_tick()
    assert tick["skipped"] is False

    # Verify BOTH develop (custom root_branch) and feat/billing-v2 consolidated
    dev_obs = mc.list_mistake_observations(proj_dev, branch="develop")
    feat_obs = mc.list_mistake_observations(proj_dev, branch="feat/billing-v2")
    assert len(dev_obs) == 1
    assert len(feat_obs) == 1

    # 3. Case-insensitive subject substring filter
    ci_hits = mc.list_mistake_observations(proj_dev, branch="develop", subject="auth")
    assert len(ci_hits) == 1
    assert ci_hits[0]["subject"] == "AuthService"

    # 4. Atomic pitfalls upsert (repeated syncs never raise IntegrityError and stay idempotent)
    s1 = lp.sync_project_pitfalls_page(proj_dev, branch="develop")
    s2 = lp.sync_project_pitfalls_page(proj_dev, branch="develop")
    assert s1["version"] >= 1
    assert s2["changed"] is False
    assert s2["version"] == s1["version"]

    # 5. Sub-source fallback: querying source_id='repo_mobile' falls back to '__shared__' page
    sub_page = lp.get_project_pitfalls_page(proj_dev, source_id="repo_mobile", branch="develop")
    assert sub_page["exists"] is True
    assert sub_page["source_id"] == "__shared__"
    assert len(sub_page["blocks"]) == 1
    assert "JWT audience claim" in sub_page["content_md"]

    # 6. MCP tool resolves custom root_branch='develop' automatically when branch is omitted
    with _mcp_auth_ctx(
        username="dev_user",
        role="collaborator",
        persona="developer",
        capabilities=("learning:read",),
    ):
        mcp_raw = await pb_mcp.projectbrain_get_project_pitfalls(
            project_id=proj_dev,
            source_id="repo_mobile",
        )
        mcp_data = json.loads(mcp_raw)
        assert mcp_data["status"] == "success"
        assert mcp_data["exists"] is True
        assert mcp_data["branch"] == "develop"
        assert "JWT audience claim" in mcp_data["content_md"]


# =========================================================================
# 9. E2E Live App Lifespan + Multi-Iteration HTTP + MCP Parity + Doc-Gen Metadata
# =========================================================================


@pytest.mark.asyncio
async def test_e2e_live_app_lifespan_multi_iteration_mcp_parity_and_doc_gen_metadata(
    monkeypatch: pytest.MonkeyPatch,
):
    """Full live app lifespan HTTP flow, MCP local/remote JSON shape parity, and doc_generation metadata parity."""
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    monkeypatch.setattr(env, "require_rest_auth", True)
    proj = "proj_e2e_full"

    # Seed HSG memory that will be quarantined and restored via live REST routes
    with tenant_context(proj, "main"):
        m_seed = await add_hsg_memory(
            "Webhook retries use linear 1s delay without jitter.",
            metadata={"project_id": proj, "visibility": "internal"},
        )
        mem_id = m_seed["id"]
        db.execute("UPDATE memories SET feedback_score = 2.0, salience = 0.8 WHERE id = ?", (mem_id,))
        db.commit()

    app = create_app()
    with TestClient(app) as client:
        dev_hdr = _seed_account(client, "alice_e2e", "pb_tok_alice_e2e_1234", "collaborator", "developer")
        pm_hdr = _seed_account(client, "pm_e2e", "pb_tok_pm_e2e_123456", "collaborator", "pm")

        # Iteration 1: ingest via /learning/ingest-report + consolidate
        r_ing1 = client.post(
            "/learning/ingest-report",
            headers=dev_hdr,
            json={
                "project_id": proj,
                "report_kind": "pb_test",
                "subject": "webhook",
                "facet": "retry",
                "summary": "Webhook retries must use exponential backoff with random jitter.",
                "method_and_evidence": "pytest webhook_retry #1",
                "source_memory_ids": [mem_id],
                "severity": "high",
                "visibility": "internal",
            },
        )
        assert r_ing1.status_code == 200, r_ing1.text
        assert r_ing1.json()["ingested_count"] == 1

        r_c1 = client.post("/learning/consolidate", headers=pm_hdr, json={"project_id": proj, "use_llm": False})
        assert r_c1.status_code == 200, r_c1.text
        assert r_c1.json()["created"] == 1

        # Iteration 2: same-day repeat via /client-kit/reports/ingest + consolidate -> proposes pending LR-001
        r_ing2 = client.post(
            "/client-kit/reports/ingest",
            headers=dev_hdr,
            json={
                "project_id": proj,
                "report_kind": "pb_test",
                "subject": "webhook",
                "facet": "retry",
                "summary": "Webhook retries must use exponential backoff with random jitter.",
                "method_and_evidence": "pytest webhook_retry #2",
                "source_memory_ids": [mem_id],
                "severity": "high",
                "visibility": "internal",
            },
        )
        assert r_ing2.status_code == 200, r_ing2.text
        assert r_ing2.json()["ingested_count"] == 1

        r_c2 = client.post("/learning/consolidate", headers=pm_hdr, json={"project_id": proj, "use_llm": False})
        assert r_c2.status_code == 200, r_c2.text
        assert r_c2.json()["repeated"] == 1
        assert r_c2.json()["proposed_rules"] == 1

        # Pending rule visible in GET /learning/rules?status=pending & approved via /learning/feedback/{id}/review
        r_pend = client.get(f"/learning/rules?project_id={proj}&status=pending", headers=pm_hdr)
        assert r_pend.status_code == 200, r_pend.text
        p_rules = r_pend.json()["rules"]
        assert len(p_rules) == 1
        fb_id = p_rules[0]["feedback_id"]
        rule_id = p_rules[0]["id"]

        r_app = client.post(
            f"/learning/feedback/{fb_id}/review",
            headers=pm_hdr,
            json={"project_id": proj, "decision": "approve", "review_notes": "Confirmed by SRE"},
        )
        assert r_app.status_code == 200, r_app.text
        assert r_app.json()["rule"]["id"] == rule_id
        assert r_app.json()["rule"]["status"] == "active"

        # GET /learning/pitfalls-page with sub-source fallback (source_id=repo_sub -> __shared__)
        r_pit = client.get(
            f"/learning/pitfalls-page?project_id={proj}&source_id=repo_sub",
            headers=dev_hdr,
        )
        assert r_pit.status_code == 200, r_pit.text
        pit_body = r_pit.json()
        assert pit_body["status"] == "success"
        assert pit_body["exists"] is True
        assert pit_body["source_id"] == "__shared__"
        assert "exponential backoff with random jitter" in pit_body["content_md"]

        # Restore quarantined memory -> then verified_fact 'ends' re-quarantines + retracts pitfalls block -> restore again
        r_res1 = client.post(
            f"/learning/memories/{mem_id}/restore",
            headers=pm_hdr,
            json={"project_id": proj, "reason": "prepare_ends_test"},
        )
        assert r_res1.status_code == 200, r_res1.text

        r_end_ing = client.post(
            "/learning/ingest-report",
            headers=dev_hdr,
            json={
                "project_id": proj,
                "report_kind": "pb_test",
                "subject": "webhook",
                "facet": "retry",
                "summary": "Webhook retries exponential backoff with random jitter is now deprecated and no longer applies.",
                "method_and_evidence": "verified_migration_to_queue",
                "source_memory_ids": [mem_id],
                "severity": "high",
                "visibility": "internal",
            },
        )
        assert r_end_ing.status_code == 200, r_end_ing.text

        r_c3 = client.post("/learning/consolidate", headers=pm_hdr, json={"project_id": proj, "use_llm": False})
        assert r_c3.status_code == 200, r_c3.text
        assert r_c3.json()["ended"] == 1
        assert r_c3.json()["quarantined_memories"] >= 1

        # Pitfalls block retracted
        r_pit_after = client.get(f"/learning/pitfalls-page?project_id={proj}", headers=dev_hdr)
        assert r_pit_after.status_code == 200
        assert r_pit_after.json()["blocks"] == []

        # Restore quarantined memory via HTTP
        r_res2 = client.post(
            f"/learning/memories/{mem_id}/restore",
            headers=pm_hdr,
            json={"project_id": proj, "reason": "audit_restore"},
        )
        assert r_res2.status_code == 200, r_res2.text
        assert r_res2.json()["restored"] is True
        assert float(r_res2.json()["feedback_score"]) == pytest.approx(2.0)

    # MCP local vs remote JSON shape parity + default facet='general'
    with _mcp_auth_ctx(
        username="dev_mcp",
        role="collaborator",
        persona="developer",
        capabilities=("learning:read", "learning:submit_feedback"),
    ):
        local_pit = json.loads(await pb_mcp.projectbrain_get_project_pitfalls(project_id=proj))
        assert local_pit["status"] == "success"
        assert "page" in local_pit and "page_id" in local_pit
        assert local_pit["page"]["page_id"] == local_pit["page_id"]

        async def _fake_remote_get(method, path, params=None, json_body=None):
            return {"status": "success", "page": local_pit["page"], **local_pit["page"]}

        monkeypatch.setattr(pb_mcp, "is_pb_remote_mode", lambda: True)
        monkeypatch.setattr(pb_mcp, "_pb_remote_v3_request", _fake_remote_get)
        remote_pit = json.loads(await pb_mcp.projectbrain_get_project_pitfalls(project_id=proj))
        assert set(local_pit.keys()) == set(remote_pit.keys())
        assert remote_pit["status"] == "success"
        assert remote_pit["page_id"] == local_pit["page_id"]

        monkeypatch.setattr(pb_mcp, "is_pb_remote_mode", lambda: False)
        rep = json.loads(
            await pb_mcp.projectbrain_report_mistake(
                project_id=proj,
                summary="Default facet parity check for MCP report mistake.",
            )
        )
        assert rep["ingested_count"] == 1
        with tenant_context(proj, _effective_root_branch()):
            row = dict(db.fetchone("SELECT facet FROM mistake_episodes WHERE mistake_id = ?", (rep["mistake_id"],)))
            assert row["facet"] == "general"

    # run_pm_doc_generation -> learned_rule_applications.source_surface == 'doc_generation' & query_hash parity
    proj_doc = "proj_doc_meta"
    fb_doc = le.submit_feedback(
        proj_doc,
        source_surface="pm_search",
        feedback_type="domain_rule",
        query_text="Quarterly Release Notes Checklist",
        user_correction_text="Include rollback plan section in every quarterly release notes document.",
        submitted_by_username="alice",
        submitted_by_persona="developer",
        submitted_by_role="collaborator",
    )
    rev_doc = await le.review_feedback(
        proj_doc,
        fb_doc["id"],
        decision="approve",
        reviewer_username="bob",
        reviewer_persona="pm",
        reviewer_role="collaborator",
        has_default_token=False,
    )
    doc_prompt = "  Quarterly   Release Notes   Checklist  "
    doc_res = await run_pm_doc_generation(
        doc_prompt,
        "release_notes",
        memories=[{"id": "m_doc1", "primary_sector": "semantic", "content": "Release checklist"}],
        graph_nodes=[],
        project_id=proj_doc,
        persona="developer",
    )
    ep_id = doc_res["episode_id"]
    expected_qhash = hashlib.sha256(" ".join(doc_prompt.strip().lower().split()).encode("utf-8")).hexdigest()[:32]
    with tenant_context(proj_doc, _effective_root_branch()):
        ep_row = dict(db.fetchone("SELECT * FROM ai_episodes WHERE episode_id = ?", (ep_id,)))
        assert ep_row["source_surface"] == "doc_generation"
        assert ep_row["query_hash"] == expected_qhash

        app_row = dict(
            db.fetchone(
                "SELECT * FROM learned_rule_applications WHERE project_id = ? AND rule_id = ? AND episode_id = ?",
                (proj_doc, rev_doc["rule"]["id"], ep_id),
            )
        )
        assert app_row["source_surface"] == "doc_generation"
        assert app_row["query_hash"] == expected_qhash
        assert app_row["outcome"] == "applied_ok"
