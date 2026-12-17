"""Comprehensive v3.1.0 Security, RBAC, Persona & Router Gate Test Suite (TASK-V31-06).

Covers:
- Swagger /docs/* auth bypass fix & protected v3.1 prefixes (/dms, /ba, /qa, /portal, /learning, /notifications)
- Q4 Locked Option A: unprofiled reader -> client (portal:only); unprofiled admin/collaborator -> developer
- Default-deny portal:only on REST & MCP + 3-route _CLIENT_ALLOWED_WRITE_PATTERNS + rate limiting
- Account dict enrichment (primary_persona, allowed_personas, capabilities, auth_method, credential_id, has_default_token)
- Down-scoped PAT (pb_pat_*) role_scope="reader" cannot escalate via capabilities_json
- _require_capability (role rank, capability check, composite project@source, omitted project_id, __none__, seed-token guard, 403 audit)
- Persona management routes: GET /auth/personas, PUT /auth/personas/{u} (admin-only + AuditHook),
  POST /auth/me/active-persona (self-service within allowed_personas, never expands role/caps)
- Cascade-delete account_persona_profiles on DELETE /auth/accounts/{username}
- POST /auth/login HttpOnly; SameSite=Lax; Secure cookie, token-login rate limit (429), masked tokens in GET /auth/accounts
- PB_TRUSTED_PROXIES X-Forwarded-For validation
- Security headers (nosniff, DENY, Referrer-Policy, CSP), PB_CORS_ALLOW_ORIGINS, sanitized 500 correlation_id
- _WRITE_TOOL_KEYWORDS v3.1 blocking & MCP ContextVar propagation
- Dynamic optional v3.1 router mounting (_include_optional_v31_routers)
"""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from fastapi import APIRouter, Request
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.graphify_engine import doc_versioning, v31_contracts
from projectbrain.graphify_engine.v31_contracts import (
    AuditHook,
    get_audit_hook,
    register_audit_hook,
    register_learned_rules_provider,
    register_uat_status_provider,
    reset_v31_contracts,
)
from projectbrain.plugins import reset_default_registry
from projectbrain.server import api as server_api
from projectbrain.server.api import (
    SSEFilter,
    _CLIENT_ALLOWED_WRITE_PATTERNS,
    _WRITE_TOOL_KEYWORDS,
    _include_optional_v31_routers,
    _is_write_tool,
    create_app,
)
from projectbrain.server.routes import auth as auth_routes


class _CaptureAuditHook(AuditHook):
    def __init__(self) -> None:
        self.records: List[Dict[str, Any]] = []

    def record_audit(self, **kwargs: Any) -> str:
        self.records.append(dict(kwargs))
        return f"aud_cap_{len(self.records)}"


@pytest.fixture(autouse=True)
def isolated_v31_iam_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    orig_db_url = env.database_url
    orig_db_path = env.db_path
    orig_conn = db.conn
    orig_is_postgres = db.is_postgres
    orig_require_rest = getattr(env, "require_rest_auth", False)
    orig_multi_db = getattr(env, "multi_db_enabled", True)
    orig_emb_kind = env.emb_kind
    orig_min_score = env.min_score
    orig_audit_hook = v31_contracts._audit_hook
    orig_learned_provider = v31_contracts._learned_rules_provider
    orig_uat_provider = v31_contracts._uat_status_provider

    env_keys = (
        "PB_DB_PATH",
        "OM_DB_PATH",
        "PB_MULTI_DB_ENABLED",
        "OM_MULTI_DB_ENABLED",
        "PB_DOC_BLOB_ROOT",
        "OM_EMBED_PROVIDER",
        "PB_REQUIRE_DOC_APPROVAL",
        "PB_REQUIRE_REST_AUTH",
        "PB_ALLOW_REGISTRATION",
        "PB_DEFAULT_SIGNUP_ROLE",
        "PB_SESSION_TTL_HOURS",
        "PB_TRUSTED_PROXIES",
        "PB_CORS_ALLOW_ORIGINS",
        "PB_CORS_ORIGINS",
        "PB_TOKEN_LOGIN_RATE_LIMIT",
        "PB_TOKEN_LOGIN_WINDOW_SECONDS",
        "PB_CLIENT_WRITE_RATE_LIMIT",
        "PB_CLIENT_WRITE_WINDOW_SECONDS",
    )
    orig_env = {k: os.environ.get(k) for k in env_keys}

    temp_db_path = tmp_path / "security_iam_v31.db"
    monkeypatch.setenv("PB_DB_PATH", str(temp_db_path))
    monkeypatch.setenv("OM_DB_PATH", str(temp_db_path))
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("OM_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("PB_DOC_BLOB_ROOT", str(tmp_path / "doc_blobs"))
    monkeypatch.setenv("OM_EMBED_PROVIDER", "synthetic")
    monkeypatch.setenv("PB_REQUIRE_DOC_APPROVAL", "false")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "false")
    monkeypatch.setenv("PB_ALLOW_REGISTRATION", "true")
    monkeypatch.setenv("PB_DEFAULT_SIGNUP_ROLE", "collaborator")
    monkeypatch.delenv("PB_TRUSTED_PROXIES", raising=False)
    monkeypatch.delenv("PB_CORS_ALLOW_ORIGINS", raising=False)
    monkeypatch.delenv("PB_CORS_ORIGINS", raising=False)
    monkeypatch.delenv("PB_TOKEN_LOGIN_RATE_LIMIT", raising=False)
    monkeypatch.delenv("PB_CLIENT_WRITE_RATE_LIMIT", raising=False)

    monkeypatch.setattr(env, "database_url", f"sqlite:///{temp_db_path}")
    monkeypatch.setattr(env, "db_path", str(temp_db_path))
    monkeypatch.setattr(env, "multi_db_enabled", True)
    monkeypatch.setattr(env, "emb_kind", "synthetic")
    monkeypatch.setattr(env, "min_score", 0.0)
    monkeypatch.setattr(env, "require_rest_auth", False)

    tenant_manager.reset()
    reset_default_registry()
    db.conn = None
    db.is_postgres = False
    auth_routes._ensured_conn = None
    auth_routes._ensured_db_url = None
    db.connect()
    tenant_manager.bind_master_db(db)
    tenant_manager.ensure_master_catalog()
    auth_routes.init_auth_system()
    server_api._client_write_rate_limiter.reset()
    reset_v31_contracts()

    try:
        yield temp_db_path
    finally:
        tenant_manager.reset()
        reset_default_registry()
        register_audit_hook(orig_audit_hook)
        register_learned_rules_provider(orig_learned_provider)
        register_uat_status_provider(orig_uat_provider)
        temp_conn = db.conn
        if temp_conn is not None and temp_conn is not orig_conn:
            try:
                temp_conn.close()
            except Exception:
                pass
        env.database_url = orig_db_url
        env.db_path = orig_db_path
        env.multi_db_enabled = orig_multi_db
        env.emb_kind = orig_emb_kind
        env.min_score = orig_min_score
        env.require_rest_auth = orig_require_rest
        for key, prev_val in orig_env.items():
            if prev_val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev_val
        db.conn = orig_conn
        db.is_postgres = orig_is_postgres
        auth_routes._ensured_conn = None
        auth_routes._ensured_db_url = None


def _seed_user(
    client: TestClient,
    username: str,
    token: str,
    role: str,
    *,
    allowed_projects: str = "*",
    allowed_tools: str = "*",
    password: str = "StrongPass123!",
) -> None:
    res = client.post(
        "/auth/accounts",
        json={
            "username": username,
            "token": token,
            "role": role,
            "allowed_projects": allowed_projects,
            "allowed_tools": allowed_tools,
            "password": password,
        },
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert res.status_code == 200, res.text


def _install_stub_v31_router_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install lightweight in-memory optional v3.1 router modules to test mounting & middleware."""
    dg_mod = types.ModuleType("projectbrain.server.routes.docs_governance")
    dg_router = APIRouter(tags=["docs-governance"])

    @dg_router.get("/dms/baselines")
    async def _get_baselines():
        return {"baselines": []}

    @dg_router.post("/dms/baselines")
    async def _post_baselines():
        return {"created": True}

    @dg_router.get("/notifications/feed")
    async def _get_notifications():
        return {"items": []}

    @dg_router.get("/sources/documents/{doc_key}/versions/{version}/comments")
    async def _get_comments(doc_key: str, version: str):
        return {"doc_key": doc_key, "version": version, "comments": []}

    @dg_router.post("/sources/documents/{doc_key}/versions/{version}/comments")
    async def _post_comment(doc_key: str, version: str, request: Request):
        body = await request.json()
        return {"status": "ok", "doc_key": doc_key, "version": version, "body": body.get("body")}

    @dg_router.get("/sources/documents/{doc_key}/audit")
    async def _get_doc_audit(doc_key: str):
        return {"doc_key": doc_key, "logs": []}

    @dg_router.get("/sources/documents/{doc_key}/versions/{version}/content")
    async def _get_doc_content(doc_key: str, version: str):
        return {"doc_key": doc_key, "version": version, "markdown_content": "# Approved"}

    @dg_router.get("/sources/documents/{doc_key}/versions/{version}/download")
    async def _get_doc_download(doc_key: str, version: str):
        return {"doc_key": doc_key, "version": version, "download": True}

    dg_mod.router = dg_router

    ba_mod = types.ModuleType("projectbrain.server.routes.ba")
    ba_router = APIRouter(tags=["ba"])

    @ba_router.get("/ba/requirements")
    async def _get_reqs():
        return {"requirements": []}

    @ba_router.post("/ba/requirements")
    async def _post_reqs():
        return {"created": True}

    @ba_router.get("/sources/documents/{doc_key}/impact")
    async def _get_impact(doc_key: str):
        return {"doc_key": doc_key, "impact": []}

    ba_mod.router = ba_router

    qa_mod = types.ModuleType("projectbrain.server.routes.qa_uat")
    qa_router = APIRouter(prefix="/qa", tags=["qa"])

    @qa_router.get("/uat/cycles")
    async def _get_uat():
        return {"cycles": []}

    @qa_router.post("/uat/cycles")
    async def _post_uat():
        return {"created": True}

    qa_mod.router = qa_router

    learn_mod = types.ModuleType("projectbrain.server.routes.learning")
    learn_router = APIRouter(prefix="/learning", tags=["learning"])

    @learn_router.get("/rules")
    async def _get_rules():
        return {"rules": []}

    @learn_router.get("/feedback")
    async def _get_feedback():
        return {"feedback": []}

    @learn_router.post("/feedback")
    async def _post_feedback(request: Request):
        payload = await request.json()
        return {"status": "pending_review", "project_id": payload.get("project_id")}

    @learn_router.post("/feedback/{fid}/review")
    async def _review_feedback(fid: str):
        return {"reviewed": fid}

    @learn_router.post("/rules/{rid}/rate")
    async def _rate_rule(rid: str):
        return {"rated": rid}

    @learn_router.post("/rules/{rid}/revoke")
    async def _revoke_rule(rid: str):
        return {"revoked": rid}

    @learn_router.get("/attribution")
    async def _get_attribution():
        return {"rows": []}

    learn_mod.router = learn_router

    portal_mod = types.ModuleType("projectbrain.server.routes.portal")
    portal_router = APIRouter(prefix="/portal", tags=["portal"])

    @portal_router.get("/summary")
    async def _get_portal_summary():
        return {"summary": "ok"}

    @portal_router.get("/release-pack.zip")
    async def _get_release_pack():
        return {"zip": "ok"}

    @portal_router.post("/uat/cycles/{cycle_id}/client-signoff")
    async def _post_client_signoff(cycle_id: str, request: Request):
        payload = await request.json()
        return {"status": "signed", "cycle_id": cycle_id, "project_id": payload.get("project_id")}

    portal_mod.router = portal_router

    for name, mod in (
        ("projectbrain.server.routes.docs_governance", dg_mod),
        ("projectbrain.server.routes.ba", ba_mod),
        ("projectbrain.server.routes.qa_uat", qa_mod),
        ("projectbrain.server.routes.learning", learn_mod),
        ("projectbrain.server.routes.portal", portal_mod),
    ):
        monkeypatch.setitem(sys.modules, name, mod)


# ============================================================================
# 1. Swagger Bypass Fix, Protected Prefixes & Dynamic v3.1 Router Mounting
# ============================================================================


def test_swagger_auth_bypass_fixed_and_v31_prefixes_protected(
    monkeypatch: pytest.MonkeyPatch,
):
    _install_stub_v31_router_modules(monkeypatch)
    app = create_app()

    # Add synthetic /docs/secret endpoint to verify path.startswith("/docs/") cannot bypass auth
    @app.get("/docs/secret")
    async def _docs_secret():
        return {"secret": "leaked"}

    client = TestClient(app)
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")

    # Exact 4 Swagger/OpenAPI endpoints remain accessible without auth
    for swagger_path in ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"):
        res = client.get(swagger_path)
        assert res.status_code == 200, f"Expected 200 for {swagger_path}, got {res.status_code}"

    # /docs/secret and all v3.1 routes MUST return 401 when unauthenticated
    for protected_path in (
        "/docs/secret",
        "/dms/baselines",
        "/ba/requirements",
        "/qa/uat/cycles",
        "/portal/summary",
        "/learning/rules",
        "/learning/feedback",
        "/notifications/feed",
    ):
        res = client.get(protected_path)
        assert res.status_code == 401, f"Expected 401 on {protected_path}, got {res.status_code}"


def test_include_optional_v31_routers_skips_missing_and_mounts_present(
    monkeypatch: pytest.MonkeyPatch,
):
    # Ensure missing optional modules skip cleanly without ImportError
    for suffix in ("docs_governance", "ba", "qa_uat", "learning", "portal"):
        monkeypatch.delitem(sys.modules, f"projectbrain.server.routes.{suffix}", raising=False)
    app_bare = create_app()
    assert app_bare is not None

    # Now provide stub modules and ensure exact path mounting without double prefixes
    _install_stub_v31_router_modules(monkeypatch)
    app_full = create_app()
    paths = {getattr(r, "path", "") for r in app_full.routes}
    for expected in (
        "/dms/baselines",
        "/ba/requirements",
        "/sources/documents/{doc_key}/impact",
        "/qa/uat/cycles",
        "/learning/feedback",
        "/portal/summary",
    ):
        assert expected in paths, f"Missing expected mounted path: {expected}"


# ============================================================================
# 2. Persona Capabilities Mapping & Q4 Locked Option A
# ============================================================================


def test_canonical_persona_capabilities_matrix():
    caps = auth_routes.PERSONA_CAPABILITIES
    for internal_p in ("pm", "ba", "qc", "tech_lead", "developer", "admin"):
        assert "export:download" in caps[internal_p]
        assert "portal:only" not in caps[internal_p]

    for p in ("pm", "ba", "tech_lead", "admin"):
        assert "learning:approve" in caps[p]
        assert "doc:approve" in caps[p]
    assert "learning:approve" not in caps["developer"]
    assert "learning:approve" not in caps["qc"]
    assert "doc:approve" not in caps["developer"]
    assert "doc:approve" not in caps["qc"]

    for p in ("qc", "pm", "admin"):
        assert "uat:signoff" in caps[p]
    assert "uat:signoff" not in caps["client"]

    assert "uat:client_signoff" in caps["client"]
    assert "portal:only" in caps["client"]
    assert "release:gate" in caps["pm"]
    assert "release:gate" in caps["admin"]


def test_q4_locked_option_a_unprofiled_reader_defaults_to_client():
    app = create_app()
    client = TestClient(app)

    _seed_user(client, "legacy_reader", "pb_tok_legacy_reader", "reader")
    _seed_user(client, "legacy_collab", "pb_tok_legacy_collab", "collaborator")

    # Unprofiled reader -> primary_persona="client", portal:only capabilities
    r_me = client.get("/auth/me", headers={"Authorization": "Bearer pb_tok_legacy_reader"})
    assert r_me.status_code == 200
    r_acc = r_me.json()["account"]
    assert r_acc["primary_persona"] == "client"
    assert r_acc["allowed_personas"] == ["client"]
    assert "portal:only" in r_acc["capabilities"]
    assert "doc:comment" in r_acc["capabilities"]
    assert "uat:client_signoff" in r_acc["capabilities"]
    assert r_acc["auth_method"] == "account_token"
    assert r_acc["credential_id"] == "acct_tok:legacy_reader"
    assert r_acc["has_default_token"] is False

    # Unprofiled collaborator -> primary_persona="developer"
    c_me = client.get("/auth/me", headers={"Authorization": "Bearer pb_tok_legacy_collab"})
    assert c_me.status_code == 200
    c_acc = c_me.json()["account"]
    assert c_acc["primary_persona"] == "developer"
    assert "portal:only" not in c_acc["capabilities"]

    # Default admin seed token -> primary_persona="developer", has_default_token=True
    a_me = client.get("/auth/me", headers={"Authorization": "Bearer pb_tok_admin"})
    assert a_me.status_code == 200
    a_acc = a_me.json()["account"]
    assert a_acc["primary_persona"] == "developer"
    assert a_acc["has_default_token"] is True


# ============================================================================
# 3. Default-Deny portal:only on REST & MCP + 3-POST Whitelist
# ============================================================================


@pytest.mark.asyncio
async def test_portal_only_default_deny_rest_and_mcp_and_whitelist(
    monkeypatch: pytest.MonkeyPatch,
):
    _install_stub_v31_router_modules(monkeypatch)
    app = create_app()
    client = TestClient(app)

    _seed_user(client, "portal_client", "pb_tok_portal_client", "reader", allowed_projects="proj_a")
    _seed_user(client, "internal_ro", "pb_tok_internal_ro", "reader", allowed_projects="*")
    # Explicitly profile internal_ro as developer (no portal:only)
    r_prof = client.put(
        "/auth/personas/internal_ro",
        json={"primary_persona": "developer", "allowed_personas": ["developer"]},
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert r_prof.status_code == 200, r_prof.text
    assert "portal:only" not in r_prof.json()["capabilities"]

    # Seed an approved active spec_1@v1 document for proj_a so /content & /download return 200
    await doc_versioning.ingest_document_versioned(
        filename="spec_1.md",
        file_bytes=b"# Spec 1\n\n## Overview\nApproved portal specification.\n",
        project_id="proj_a",
        branch="main",
        doc_key="spec_1",
        doc_version="v1",
        doc_role="spec",
        title="Spec 1 v1",
        initial_status="draft",
    )
    await doc_versioning.activate_document_version(
        project_id="proj_a",
        doc_key="spec_1",
        version="v1",
        branch="main",
        approval_status="approved",
        approved_by="admin",
    )

    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    c_hdr = {"Authorization": "Bearer pb_tok_portal_client"}
    ro_hdr = {"Authorization": "Bearer pb_tok_internal_ro"}

    # Allowed GET allowlist for portal:only
    for ok_get in (
        "/auth/me",
        "/auth/sessions",
        "/portal/summary",
        "/portal/release-pack.zip",
        "/notifications/feed?project_id=proj_a",
        "/sources/documents?project_id=proj_a",
        "/sources/documents/spec_1/versions?project_id=proj_a",
        "/sources/documents/spec_1/versions/v1/content?project_id=proj_a",
        "/sources/documents/spec_1/versions/v1/download?project_id=proj_a",
        "/sources/documents/spec_1/versions/v1/comments?project_id=proj_a",
        "/learning/rules?project_id=proj_a",
        "/learning/feedback?project_id=proj_a",
    ):
        resp = client.get(ok_get, headers=c_hdr)
        assert resp.status_code == 200, f"Allowed client GET {ok_get} got {resp.status_code}: {resp.text}"

    # /sources/documents/{doc_key}/diff is also permitted through middleware (!= 403; 404 only if doc not uploaded yet)
    diff_resp = client.get(
        "/sources/documents/spec_1/diff?project_id=proj_a&from_version=v1&to_version=v2",
        headers=c_hdr,
    )
    assert diff_resp.status_code in (200, 404), f"Allowed client GET diff got {diff_resp.status_code}: {diff_resp.text}"

    # Explicitly DENIED GET routes for portal:only (403)
    for blocked_get in (
        "/plugins",
        "/pm/ai-settings",
        "/master/topology",
        "/kb/coverage?project_id=proj_a",
        "/kb/exports/list?project_id=proj_a",
        "/kb/exports/download?project_id=proj_a&filename=out.md",
        "/ba/requirements?project_id=proj_a",
        "/qa/uat/cycles?project_id=proj_a",
        "/memory/stats?user_id=proj_a",
        "/codegraph/projects",
        "/graphify/stats?project_id=proj_a",
        "/sources/documents/spec_1/audit?project_id=proj_a",
        "/sources/documents/spec_1/impact?project_id=proj_a",
        "/sources/documents/search-history?project_id=proj_a&q=test",
        "/dms/baselines?project_id=proj_a",
        "/learning/attribution?project_id=proj_a",
    ):
        resp = client.get(blocked_get, headers=c_hdr)
        assert resp.status_code == 403, f"Expected 403 for portal:only on GET {blocked_get}, got {resp.status_code}"

    # Internal reader WITHOUT portal:only CAN read /plugins (200)
    assert client.get("/plugins", headers=ro_hdr).status_code == 200

    # Allowed 3 POSTs in _CLIENT_ALLOWED_WRITE_PATTERNS (with project_id matching allowed_projects)
    assert (
        client.post(
            "/sources/documents/spec_1/versions/v1/comments",
            json={"project_id": "proj_a", "body": "Looks good to client"},
            headers=c_hdr,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/learning/feedback",
            json={"project_id": "proj_a", "user_correction_text": "Clarify SLA"},
            headers=c_hdr,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/portal/uat/cycles/cyc_1/client-signoff",
            json={"project_id": "proj_a", "client_signoff_status": "approved"},
            headers=c_hdr,
        ).status_code
        == 200
    )

    # Project isolation on whitelisted client POSTs: wrong project_id or omitted project_id -> 403
    assert (
        client.post(
            "/learning/feedback",
            json={"project_id": "proj_other", "user_correction_text": "Cross-tenant"},
            headers=c_hdr,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/learning/feedback",
            json={"user_correction_text": "Missing project"},
            headers=c_hdr,
        ).status_code
        == 403
    )

    # Length cap enforced on client write patterns
    assert (
        client.post(
            "/learning/feedback",
            json={"project_id": "proj_a", "user_correction_text": "x" * 4001},
            headers=c_hdr,
        ).status_code
        == 400
    )

    # All other POST/PUT/PATCH/DELETE routes blocked with 403 for portal:only
    for method, path, payload in (
        ("POST", "/learning/feedback/fb_1/review", {"project_id": "proj_a", "decision": "approve"}),
        ("POST", "/learning/rules/r_1/rate", {"project_id": "proj_a", "outcome": "flagged_wrong"}),
        ("POST", "/learning/rules/r_1/revoke", {"project_id": "proj_a", "reason": "x"}),
        ("POST", "/dms/baselines", {"project_id": "proj_a"}),
        ("POST", "/ba/requirements", {"project_id": "proj_a"}),
        ("POST", "/qa/uat/cycles", {"project_id": "proj_a"}),
        ("POST", "/plugins/reload", {}),
        ("POST", "/memory/search", {"query": "secret", "user_id": "proj_a"}),
        ("PUT", "/auth/me", {"display_name": "Hacked"}),
        ("DELETE", "/auth/accounts/portal_client", {}),
    ):
        resp = client.request(method, path, json=payload, headers=c_hdr)
        assert resp.status_code == 403, f"Expected 403 for portal:only on {method} {path}, got {resp.status_code}"

    # Verify _CLIENT_ALLOWED_WRITE_PATTERNS module constant exports the 3 exact regexes
    assert len(_CLIENT_ALLOWED_WRITE_PATTERNS) == 3

    # Block portal:only accounts on BOTH /mcp and /mcp-http (403)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as ac:
        r_sse = await ac.get("/mcp/sse", headers=c_hdr)
        assert r_sse.status_code == 403
        r_msg = await ac.post(
            "/mcp/messages/?session_id=s1",
            json={"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "projectbrain_query"}, "id": 1},
            headers=c_hdr,
        )
        assert r_msg.status_code == 403
        r_http = await ac.post(
            "/mcp-http",
            json={"jsonrpc": "2.0", "method": "initialize", "params": {}, "id": 1},
            headers=c_hdr,
        )
        assert r_http.status_code == 403

        # Internal developer reader is NOT portal:only, so read-only MCP query passes middleware (!= 403)
        r_ro_mcp = await ac.post(
            "/mcp/messages/?session_id=s1",
            json={"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "projectbrain_query"}, "id": 2},
            headers=ro_hdr,
        )
        assert r_ro_mcp.status_code != 403


# ============================================================================
# 4. Persona Management, Active Persona Switch & Cascade Delete
# ============================================================================


def test_persona_management_admin_only_self_switch_and_cascade_delete():
    hook = _CaptureAuditHook()
    register_audit_hook(hook)

    app = create_app()
    client = TestClient(app)

    _seed_user(client, "alice_eng", "pb_tok_alice_eng", "collaborator")
    _seed_user(client, "bob_reader", "pb_tok_bob_reader", "reader")

    admin_hdr = {"Authorization": "Bearer pb_tok_admin"}
    alice_hdr = {"Authorization": "Bearer pb_tok_alice_eng"}
    bob_hdr = {"Authorization": "Bearer pb_tok_bob_reader"}

    # Non-admin blocked from PUT /auth/personas/{u} (403)
    assert (
        client.put(
            "/auth/personas/alice_eng",
            json={"primary_persona": "pm", "allowed_personas": ["pm"]},
            headers=alice_hdr,
        ).status_code
        == 403
    )
    assert (
        client.put(
            "/auth/personas/bob_reader",
            json={"primary_persona": "developer", "allowed_personas": ["developer"]},
            headers=bob_hdr,
        ).status_code
        == 403
    )

    # Admin updates alice_eng with explicit capabilities & allowed_personas=["developer", "ba"]
    upd = client.put(
        "/auth/personas/alice_eng",
        json={
            "primary_persona": "developer",
            "allowed_personas_json": ["developer", "ba"],
            "capabilities_json": ["doc:write", "req:write", "export:download"],
            "ui_preferences_json": {"locale": "vi"},
            "project_id": "proj_iam",
        },
        headers=admin_hdr,
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["primary_persona"] == "developer"
    assert upd.json()["allowed_personas"] == ["developer", "ba"]
    assert upd.json()["ui_preferences"] == {"locale": "vi"}
    assert any(r["action"] == "persona_updated" and r["entity_key"] == "alice_eng" for r in hook.records)

    # GET /auth/personas: admin sees all; non-admin sees only own profile
    g_admin = client.get("/auth/personas", headers=admin_hdr)
    assert g_admin.status_code == 200
    assert len(g_admin.json()["personas"]) >= 3

    g_alice = client.get("/auth/personas", headers=alice_hdr)
    assert g_alice.status_code == 200
    assert [p["username"] for p in g_alice.json()["personas"]] == ["alice_eng"]

    # Self-service POST /auth/me/active-persona succeeds within allowed_personas, NEVER expands caps/role
    sw_ok = client.post("/auth/me/active-persona", json={"persona": "ba"}, headers=alice_hdr)
    assert sw_ok.status_code == 200, sw_ok.text
    sw_acc = sw_ok.json()["account"]
    assert sw_acc["primary_persona"] == "ba"
    assert sw_acc["role"] == "collaborator"
    assert set(sw_acc["capabilities"]) == {"doc:write", "req:write", "export:download"}

    # Switching outside allowed_personas -> 403
    sw_deny = client.post("/auth/me/active-persona", json={"persona": "pm"}, headers=alice_hdr)
    assert sw_deny.status_code == 403

    # Cascade delete on DELETE /auth/accounts/{username}
    assert db.fetchone("SELECT username FROM account_persona_profiles WHERE username = ?", ("alice_eng",)) is not None
    del_res = client.delete("/auth/accounts/alice_eng", headers=admin_hdr)
    assert del_res.status_code == 200
    assert db.fetchone("SELECT username FROM account_persona_profiles WHERE username = ?", ("alice_eng",)) is None


# ============================================================================
# 5. PAT role_scope Down-Scoping & _require_capability
# ============================================================================


def test_pat_role_scope_cannot_escalate_and_require_capability(
    monkeypatch: pytest.MonkeyPatch,
):
    hook = _CaptureAuditHook()
    register_audit_hook(hook)

    app = create_app()

    @app.get("/_test/cap-check")
    async def _cap_check(
        request: Request,
        min_role: str = "reader",
        capability: str = "",
        project_id: str = "",
        source_id: str = "",
        block_seed: bool = False,
    ):
        acc = auth_routes._require_capability(
            request,
            min_role=min_role,
            capability=capability or None,
            project_id=project_id or None,
            source_id=source_id or None,
            block_default_seed_token=block_seed,
        )
        return {"ok": True, "username": (acc or {}).get("username")}

    client = TestClient(app)
    _seed_user(client, "pm_user", "pb_tok_pm_user", "collaborator", allowed_projects="proj_x@backend")
    assert (
        client.put(
            "/auth/personas/pm_user",
            json={
                "primary_persona": "pm",
                "allowed_personas": ["pm"],
                "capabilities": ["doc:write", "doc:approve", "release:gate", "learning:approve", "export:download"],
            },
            headers={"Authorization": "Bearer pb_tok_admin"},
        ).status_code
        == 200
    )

    # Mint a down-scoped PAT with role_scope="reader"
    pat_res = client.post(
        "/auth/api-keys",
        json={"name": "ro-ci", "role_scope": "reader", "allowed_projects": "proj_x@backend"},
        headers={"Authorization": "Bearer pb_tok_pm_user"},
    )
    assert pat_res.status_code == 200, pat_res.text
    raw_pat = pat_res.json()["api_key"]
    pat_hdr = {"Authorization": f"Bearer {raw_pat}"}

    # Inspect /auth/me with down-scoped PAT: capabilities_json must NOT elevate above reader
    me_pat = client.get("/auth/me", headers=pat_hdr)
    assert me_pat.status_code == 200
    pat_acc = me_pat.json()["account"]
    assert pat_acc["role"] == "reader"
    assert pat_acc["auth_method"] == "api_key"
    assert pat_acc["credential_id"].startswith("key_")
    assert "doc:write" not in pat_acc["capabilities"]
    assert "doc:approve" not in pat_acc["capabilities"]
    assert "release:gate" not in pat_acc["capabilities"]
    assert "learning:approve" not in pat_acc["capabilities"]
    assert "export:download" in pat_acc["capabilities"]

    # _require_capability checks
    # 1. Anonymous works when PB_REQUIRE_REST_AUTH=false
    assert client.get("/_test/cap-check?min_role=collaborator").status_code == 200

    # 2. PAT role_scope="reader" blocked on min_role="collaborator" and capability="doc:approve" (403 + audit)
    r_role = client.get("/_test/cap-check?min_role=collaborator&project_id=proj_x&source_id=backend", headers=pat_hdr)
    assert r_role.status_code == 403
    r_cap = client.get("/_test/cap-check?min_role=reader&capability=doc:approve&project_id=proj_x&source_id=backend", headers=pat_hdr)
    assert r_cap.status_code == 403
    assert any(r["action"] == "capability_denied" and r["status"] == "denied" for r in hook.records)

    # 3. Composite project@source allowed vs wrong source vs omitted project_id
    assert client.get("/_test/cap-check?min_role=reader&capability=export:download&project_id=proj_x&source_id=backend", headers=pat_hdr).status_code == 200
    assert client.get("/_test/cap-check?min_role=reader&capability=export:download&project_id=proj_x&source_id=frontend", headers=pat_hdr).status_code == 403
    assert client.get("/_test/cap-check?min_role=reader&capability=export:download", headers=pat_hdr).status_code == 403

    # 4. allowed_projects == "__none__" denies everything
    _seed_user(client, "none_user", "pb_tok_none_user", "collaborator", allowed_projects="__none__")
    assert (
        client.get(
            "/_test/cap-check?min_role=reader&project_id=proj_x",
            headers={"Authorization": "Bearer pb_tok_none_user"},
        ).status_code
        == 403
    )

    # 5. Seed-token guard blocks default pb_tok_admin when block_default_seed_token=True
    assert (
        client.get(
            "/_test/cap-check?min_role=admin&capability=doc:approve&project_id=proj_x&block_seed=true",
            headers={"Authorization": "Bearer pb_tok_admin"},
        ).status_code
        == 403
    )
    # After rotating admin token, has_default_token becomes False and check passes
    rot = client.post("/auth/accounts/admin/rotate-token", headers={"Authorization": "Bearer pb_tok_admin"})
    assert rot.status_code == 200
    new_admin_tok = rot.json()["token"]
    assert (
        client.get(
            "/_test/cap-check?min_role=admin&capability=doc:approve&project_id=proj_x&block_seed=true",
            headers={"Authorization": f"Bearer {new_admin_tok}"},
        ).status_code
        == 200
    )


# ============================================================================
# 6. Login Rate Limiting, Cookie Flags, Trusted Proxy, Headers, CORS, 500 & MCP
# ============================================================================


def test_login_cookie_rate_limit_trusted_proxy_headers_cors_and_sanitized_500(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("PB_CORS_ALLOW_ORIGINS", "https://portal.example.com")
    monkeypatch.setenv("PB_TOKEN_LOGIN_RATE_LIMIT", "3")
    monkeypatch.setenv("PB_TOKEN_LOGIN_WINDOW_SECONDS", "60")

    app = create_app()

    @app.get("/_test/boom")
    async def _boom():
        raise RuntimeError("SECRET_DB_DSN=postgres://user:pw@db/prod")

    client = TestClient(app, raise_server_exceptions=False)
    https_client = TestClient(app, base_url="https://testserver")

    # Cookie flags: HttpOnly, SameSite=Lax, Secure only on HTTPS
    r_http = client.post("/auth/login", json={"token": "pb_tok_admin"})
    assert r_http.status_code == 200
    cookie_http = r_http.headers.get("set-cookie", "").lower()
    assert "httponly" in cookie_http
    assert "samesite=lax" in cookie_http
    assert "secure" not in cookie_http

    r_https = https_client.post("/auth/login", json={"token": "pb_tok_admin"})
    assert r_https.status_code == 200
    cookie_https = r_https.headers.get("set-cookie", "").lower()
    assert "httponly" in cookie_https
    assert "samesite=lax" in cookie_https
    assert "secure" in cookie_https

    # 4th token login within sliding window -> 429 + Retry-After
    assert client.post("/auth/login", json={"token": "pb_tok_bad"}).status_code == 401
    r_429 = client.post("/auth/login", json={"token": "pb_tok_bad"})
    assert r_429.status_code == 429
    assert "Retry-After" in r_429.headers

    # Security headers & CORS
    r_health = client.get("/health", headers={"Origin": "https://portal.example.com"})
    assert r_health.status_code == 200
    assert r_health.headers.get("x-content-type-options") == "nosniff"
    assert r_health.headers.get("x-frame-options") == "DENY"
    assert r_health.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
    csp = r_health.headers.get("content-security-policy", "")
    assert "default-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert r_health.headers.get("access-control-allow-origin") == "https://portal.example.com"

    # Unhandled 500 sanitized with correlation_id (no stacktrace or secret leaked)
    r_500 = client.get("/_test/boom")
    assert r_500.status_code == 500
    body_500 = r_500.json()
    assert "correlation_id" in body_500
    assert "SECRET_DB_DSN" not in r_500.text

    # Masked tokens in GET /auth/accounts for non-admin/anonymous (fresh cookie-free client)
    anon_client = TestClient(app)
    r_anon_accts = anon_client.get("/auth/accounts")
    assert r_anon_accts.status_code == 200
    assert "*" in r_anon_accts.json()["accounts"][0]["token"]
    assert "pb_tok_admin" not in r_anon_accts.text

    # PB_TRUSTED_PROXIES for _client_ip
    class _ClientAddr:
        host = "10.1.2.3"

    class _FakeReq:
        def __init__(self, headers: Dict[str, str]):
            self.headers = headers
            self.client = _ClientAddr()

    fake_req = _FakeReq({"X-Forwarded-For": "198.51.100.77"})
    monkeypatch.delenv("PB_TRUSTED_PROXIES", raising=False)
    assert auth_routes._client_ip(fake_req) == "10.1.2.3"
    monkeypatch.setenv("PB_TRUSTED_PROXIES", "10.0.0.0/8")
    assert auth_routes._client_ip(fake_req) == "198.51.100.77"


@pytest.mark.asyncio
async def test_write_tool_keywords_and_mcp_contextvar_propagation():
    expected_new_kw = (
        "rollback",
        "approve",
        "publish",
        "transition",
        "archive",
        "deprecate",
        "restore",
        "signoff",
        "baseline",
        "freeze",
        "comment",
        "patch",
        "waive",
        "feedback",
        "learn",
        "revoke",
    )
    for kw in expected_new_kw:
        assert kw in _WRITE_TOOL_KEYWORDS
        assert _is_write_tool(f"projectbrain_{kw}_doc") is True

    assert _is_write_tool("projectbrain_query_learned_rules", {"name": "projectbrain_query_learned_rules", "annotations": {"readOnlyHint": True}}) is False
    assert _is_write_tool("projectbrain_rollback_document_version") is True
    assert _is_write_tool("projectbrain_revoke_rule") is True

    # Verify SSEFilter strips v3.1 write tools for reader
    chunk = (
        b'event: message\ndata: {"jsonrpc":"2.0","result":{"tools":['
        b'{"name":"projectbrain_query"},'
        b'{"name":"projectbrain_rollback_document_version"},'
        b'{"name":"projectbrain_revoke_rule"}'
        b']},"id":1}\n\n'
    )
    filtered = SSEFilter("reader", "*").process_chunk(chunk).decode("utf-8")
    assert "projectbrain_query" in filtered
    assert "projectbrain_rollback_document_version" not in filtered
    assert "projectbrain_revoke_rule" not in filtered

    # Verify /mcp/messages/ blocks rollback/revoke for internal developer reader & propagates ContextVars
    app = create_app()
    sync_client = TestClient(app)
    _seed_user(sync_client, "dev_ro", "pb_tok_dev_ro", "reader", allowed_projects="proj_mcp")
    assert (
        sync_client.put(
            "/auth/personas/dev_ro",
            json={"primary_persona": "developer", "allowed_personas": ["developer"]},
            headers={"Authorization": "Bearer pb_tok_admin"},
        ).status_code
        == 200
    )

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as ac:
        hdr = {"Authorization": "Bearer pb_tok_dev_ro"}
        for tool_name in ("projectbrain_rollback_document_version", "projectbrain_revoke_rule"):
            res = await ac.post(
                "/mcp/messages/?session_id=s1&project_id=proj_mcp",
                json={"jsonrpc": "2.0", "method": "tools/call", "params": {"name": tool_name}, "id": 1},
                headers=hdr,
            )
            assert res.status_code == 403
            assert "Read-only accounts cannot execute modifying tool" in res.json()["error"]["message"]

        # ContextVars are populated inside REST handler and reset afterwards
        rest_ctx_app = create_app()

        @rest_ctx_app.get("/dms/_test_ctx")
        async def _check_ctx():
            return server_api.get_current_request_auth_context()

        rest_c = TestClient(rest_ctx_app)
        ctx_res = rest_c.get("/dms/_test_ctx", headers=hdr)
        assert ctx_res.status_code == 200
        ctx_data = ctx_res.json()
        assert ctx_data["username"] == "dev_ro"
        assert ctx_data["role"] == "reader"
        assert ctx_data["primary_persona"] == "developer"
        assert ctx_data["allowed_projects"] == "proj_mcp"
        assert ctx_data["auth_method"] == "account_token"
        assert ctx_data["has_default_token"] is False

        # ContextVars populated inside MCP ASGI dispatch and reset afterwards
        captured_mcp_ctx: Dict[str, Any] = {}

        async def _fake_sse_app(scope, receive, send):
            captured_mcp_ctx.update(server_api.get_current_request_auth_context())
            await server_api._send_json_response(send, 200, {"jsonrpc": "2.0", "result": {}, "id": 99})

        mw = server_api._McpAsgiMiddleware(app, {"sse_app": _fake_sse_app, "http_app": _fake_sse_app})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mw), base_url="http://test") as ac_ctx:
            r_ctx = await ac_ctx.post(
                "/mcp/messages/?session_id=s2&project_id=proj_mcp",
                json={"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "projectbrain_query"}, "id": 99},
                headers=hdr,
            )
            assert r_ctx.status_code == 200
        assert captured_mcp_ctx["username"] == "dev_ro"
        assert captured_mcp_ctx["role"] == "reader"
        assert captured_mcp_ctx["primary_persona"] == "developer"
        assert captured_mcp_ctx["allowed_projects"] == "proj_mcp"
        assert "export:download" in captured_mcp_ctx["capabilities"]

        # ContextVars reset cleanly after request finishes
        assert server_api.request_username_ctx.get() is None
        assert server_api.request_persona_ctx.get() is None
