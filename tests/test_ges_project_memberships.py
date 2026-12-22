"""Comprehensive tests for Multi-Project Scoped Memberships
(`INV-MEM-01..05`: `lead`, `member`, `kb_reader`, `doc_reader`).

Strictly uses generic identifiers only:
`parent-program`, `child-alpha`, `child-beta`, `child-gamma`, `web-fe`, `api-be`.
All tests run in isolated SQLite Master/Project DBs and temporary directories.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.db import db
from projectbrain.gateway import role_catalog
from projectbrain.graphify_engine import doc_versioning
from projectbrain.graphify_engine.models import GraphDelta, GraphEdge, GraphNode
from projectbrain.graphify_engine.store import get_graph_store

from ges_helpers import login_session, make_ges_client, rotate_admin_token, seed_account

PARENT_PROGRAM = "parent-program"
CHILD_ALPHA = "child-alpha"
CHILD_BETA = "child-beta"
CHILD_GAMMA = "child-gamma"
USER_PW = "MemberTest!1234"


def _bearer(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _parse_sse_data_events(raw_text: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for line in raw_text.splitlines():
        if line.startswith("data:"):
            payload_str = line[5:].strip()
            if payload_str.startswith("{") and payload_str.endswith("}"):
                events.append(json.loads(payload_str))
    return events


def _mcp_init_session(
    client: TestClient,
    token: str,
    *,
    project_id: Optional[str] = None,
) -> Dict[str, str]:
    headers: Dict[str, str] = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
    }
    url = f"/mcp-http?project_id={project_id}" if project_id else "/mcp-http"
    r_init = client.post(
        url,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest-membership", "version": "1.0"},
            },
        },
        headers=headers,
    )
    assert r_init.status_code == 200, f"MCP initialize failed: {r_init.status_code} {r_init.text}"
    sid = r_init.headers.get("mcp-session-id")
    assert sid, f"Missing Mcp-Session-Id: {dict(r_init.headers)}"
    sess_headers = {**headers, "Mcp-Session-Id": sid}
    r_notif = client.post(
        url,
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=sess_headers,
    )
    assert r_notif.status_code == 202, r_notif.text
    return sess_headers


def _mcp_call(
    client: TestClient,
    sess_headers: Dict[str, str],
    tool_name: str,
    arguments: Dict[str, Any],
    *,
    query_project_id: Optional[str] = None,
    rpc_id: int = 10,
):
    url = f"/mcp-http?project_id={query_project_id}" if query_project_id else "/mcp-http"
    return client.post(
        url,
        json={
            "jsonrpc": "2.0",
            "id": rpc_id,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        },
        headers=sess_headers,
    )


def _setup_three_bound_projects(
    client: TestClient,
    admin_hdr: Dict[str, str],
    ws_root: Path,
) -> None:
    for proj in (CHILD_ALPHA, CHILD_BETA, CHILD_GAMMA):
        _write_text(ws_root / PARENT_PROGRAM / proj / "source" / "web-fe" / "index.ts", f"export const p = '{proj}';\n")
        _write_text(ws_root / PARENT_PROGRAM / proj / "document" / "01-requirements" / "brd.md", f"# {proj} BRD\nSpec.\n")
        r_cr = client.post(
            "/master/projects",
            json={"project_id": proj, "name": proj, "root_branch": "main"},
            headers=admin_hdr,
        )
        assert r_cr.status_code == 200, r_cr.text
        r_b = client.patch(
            f"/master/projects/{proj}",
            json={
                "parent_program": PARENT_PROGRAM,
                "workspace_root_id": "primary",
                "workspace_rel_path": f"{PARENT_PROGRAM}/{proj}",
                "source_rel_path": f"{PARENT_PROGRAM}/{proj}/source",
                "docs_rel_path": f"{PARENT_PROGRAM}/{proj}/document",
                "strict_fixed_doc_folders": True,
                "sync_uploads_to_disk": True,
            },
            headers=admin_hdr,
        )
        assert r_b.status_code == 200, r_b.text

        # Seed one document and one graph node inside each project for read checks
        asyncio.run(
            doc_versioning.ingest_document_versioned(
                filename=f"{proj}_brd.md",
                markdown_content=f"# {proj} Requirements\nCore domain specification for {proj}.\n",
                project_id=proj,
                branch="main",
                author="admin",
                created_by_username="admin",
                doc_key=f"{proj}_brd",
                doc_version="v1.0.0",
                scope="source",
                doc_role="brd",
                initial_status="active",
                title=f"{proj} BRD",
                folder_path="/01-requirements",
                change_summary="seed",
            )
        )
        store = get_graph_store()
        try:
            store.sync_branch_delta(
                project_id=proj,
                branch_name="main",
                delta=GraphDelta(
                    project_id=proj,
                    branch="main",
                    nodes=[
                        GraphNode(
                            id=f"svc:{proj}:api",
                            project_id=proj,
                            label=f"{proj} API Service",
                            source_file="src/api.py",
                            file_type="code",
                        )
                    ],
                    edges=[],
                ),
                partial=True,
                synced_files=["src/api.py"],
                author="admin",
            )
        finally:
            store.close()


# ---------------------------------------------------------------------------
# 1. End-to-End Cross-Project Membership Matrix (INV-MEM-01..04)
# ---------------------------------------------------------------------------


def test_inv_mem_01_04_dev_fe_kb_reader_doc_reader_and_home_preserved(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / "ws_memberships"
    ws_root.mkdir(parents=True, exist_ok=True)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _setup_three_bound_projects(client, admin_hdr, ws_root)

        dev_fe_def = role_catalog.get_role("dev_fe")
        assert dev_fe_def is not None
        # Seed Employee A (dev_fe) via PM Team endpoint (DB role catalog) with allowed_projects=[child-alpha]
        r_cr_emp = client.post(
            "/pm/team/users",
            json={
                "username": "emp_a_fe",
                "password": USER_PW,
                "role_preset": "dev_fe",
                "allowed_projects": [CHILD_ALPHA],
                "issue_pat": True,
            },
            headers=admin_hdr,
        )
        assert r_cr_emp.status_code == 201, r_cr_emp.text
        emp_tok = login_session(client, "emp_a_fe", USER_PW)
        emp_a = {"token": emp_tok}
        emp_hdr = _bearer(emp_tok)

        # Legacy allowed_projects fallback emits 'member' on GET /auth/me (INV-MEM-04)
        me_before = client.get("/auth/me", headers=emp_hdr).json()["account"]
        assert me_before["project_memberships"] == {CHILD_ALPHA: "member"}

        # Admin grants kb_reader on child-beta and doc_reader on child-gamma
        r_g_beta = client.put(
            f"/pm/team/projects/{CHILD_BETA}/memberships/emp_a_fe",
            json={"membership_role": "kb_reader"},
            headers=admin_hdr,
        )
        assert r_g_beta.status_code == 200, r_g_beta.text
        assert r_g_beta.json()["membership"]["membership_role"] == "kb_reader"

        r_g_gamma = client.put(
            f"/pm/team/projects/{CHILD_GAMMA}/memberships/emp_a_fe",
            json={"membership_role": "doc_reader"},
            headers=admin_hdr,
        )
        assert r_g_gamma.status_code == 200, r_g_gamma.text
        assert r_g_gamma.json()["membership"]["membership_role"] == "doc_reader"

        # Invalid role rejected with 400
        r_bad_role = client.put(
            f"/pm/team/projects/{CHILD_BETA}/memberships/emp_a_fe",
            json={"membership_role": "super_owner"},
            headers=admin_hdr,
        )
        assert r_bad_role.status_code == 400, r_bad_role.text

        # GET /auth/me reflects exact merged project_memberships map
        me_after = client.get("/auth/me", headers=emp_hdr).json()["account"]
        assert me_after["project_memberships"] == {
            CHILD_ALPHA: "member",
            CHILD_BETA: "kb_reader",
            CHILD_GAMMA: "doc_reader",
        }

        # --- child-beta (kb_reader): ALLOWED read-only Docs + CodeGraph/Graphify + MCP reads ---
        assert client.get(f"/sources/documents?project_id={CHILD_BETA}", headers=emp_hdr).status_code == 200
        assert client.get(f"/codegraph/data?project_id={CHILD_BETA}", headers=emp_hdr).status_code == 200
        assert client.get(f"/graphify/subgraph?project_id={CHILD_BETA}", headers=emp_hdr).status_code == 200

        # --- child-beta (kb_reader): DENIED 403 on write/build/disk/doc-build/team ---
        kb_denied_calls = [
            ("GET", f"/graphify/workspace-roots?project_id={CHILD_BETA}", None),
            ("GET", f"/graphify/build-jobs?project_id={CHILD_BETA}", None),
            ("GET", f"/sources/workspace/roots?project_id={CHILD_BETA}", None),
            (
                "POST",
                "/sources/doc-build/dry-run",
                {"project_id": CHILD_BETA, "root_id": "project", "rel_path": ""},
            ),
            (
                "POST",
                "/sources/doc-build/jobs",
                {"project_id": CHILD_BETA, "root_id": "project", "rel_path": ""},
            ),
            ("GET", f"/sources/doc-build/jobs?project_id={CHILD_BETA}", None),
            ("GET", f"/pm/team/projects/{CHILD_BETA}/memberships", None),
        ]
        for method, url, payload in kb_denied_calls:
            resp = (
                client.get(url, headers=emp_hdr)
                if method == "GET"
                else client.post(url, json=payload, headers=emp_hdr)
            )
            assert resp.status_code == 403, f"kb_reader should be denied {method} {url}, got {resp.status_code}: {resp.text}"

        r_kb_upl = client.post(
            "/sources/upload",
            files={"file": ("hack.md", b"# Hack\n", "text/markdown")},
            data={"project_id": CHILD_BETA, "branch": "main", "folder_path": "/01-requirements", "doc_role": "prd"},
            headers=emp_hdr,
        )
        assert r_kb_upl.status_code == 403, r_kb_upl.text

        # --- MCP /mcp-http for kb_reader on child-beta ---
        sess_beta = _mcp_init_session(client, emp_a["token"], project_id=CHILD_BETA)
        r_cg = _mcp_call(
            client,
            sess_beta,
            "projectbrain_query_codegraph",
            {"project_id": CHILD_BETA, "query": "api"},
            query_project_id=CHILD_BETA,
            rpc_id=20,
        )
        assert r_cg.status_code == 200, f"kb_reader query_codegraph failed: {r_cg.status_code} {r_cg.text}"

        r_disc = _mcp_call(
            client,
            sess_beta,
            "projectbrain_discover_documents",
            {"project_id": CHILD_BETA, "query": "BRD"},
            query_project_id=CHILD_BETA,
            rpc_id=21,
        )
        assert r_disc.status_code == 200, f"kb_reader discover_documents failed: {r_disc.status_code} {r_disc.text}"

        # Write MCP tools denied 403 on child-beta
        for write_tool in ("projectbrain_store", "projectbrain_sync_codegraph"):
            r_w = _mcp_call(
                client,
                sess_beta,
                write_tool,
                {"project_id": CHILD_BETA, "content": "forbidden"},
                query_project_id=CHILD_BETA,
                rpc_id=22,
            )
            assert r_w.status_code == 403, f"kb_reader {write_tool} must be 403, got {r_w.status_code}: {r_w.text}"

        # Cross-project query param bypass attempt: ?project_id=child-alpha + JSON-RPC argument project_id=child-beta!
        sess_alpha = _mcp_init_session(client, emp_a["token"], project_id=CHILD_ALPHA)
        for bypass_tool in ("projectbrain_store", "projectbrain_sync_codegraph"):
            r_byp = _mcp_call(
                client,
                sess_alpha,
                bypass_tool,
                {"project_id": CHILD_BETA, "content": "bypass attempt"},
                query_project_id=CHILD_ALPHA,
                rpc_id=23,
            )
            assert r_byp.status_code == 403, (
                f"Bypass ?project_id={CHILD_ALPHA} + arg {CHILD_BETA} on {bypass_tool} "
                f"MUST be 403, got {r_byp.status_code}: {r_byp.text}"
            )

        # --- child-gamma (doc_reader): ALLOWED read-only Docs + 3 Docs MCP read tools ---
        assert client.get(f"/sources/documents?project_id={CHILD_GAMMA}", headers=emp_hdr).status_code == 200
        assert client.get(f"/codegraph/data?project_id={CHILD_GAMMA}", headers=emp_hdr).status_code == 403
        assert client.get(f"/graphify/subgraph?project_id={CHILD_GAMMA}", headers=emp_hdr).status_code == 403
        assert client.get(f"/pm/team/projects/{CHILD_GAMMA}/memberships", headers=emp_hdr).status_code == 403
        assert (
            client.post(
                "/sources/doc-build/dry-run",
                json={"project_id": CHILD_GAMMA, "root_id": "project", "rel_path": ""},
                headers=emp_hdr,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/sources/upload",
                files={"file": ("gamma_hack.md", b"# Gamma\n", "text/markdown")},
                data={"project_id": CHILD_GAMMA, "branch": "main", "folder_path": "/01-requirements", "doc_role": "prd"},
                headers=emp_hdr,
            ).status_code
            == 403
        )

        sess_gamma = _mcp_init_session(client, emp_a["token"], project_id=CHILD_GAMMA)
        for allowed_doc_tool, args in (
            ("projectbrain_discover_documents", {"project_id": CHILD_GAMMA, "query": "BRD"}),
            ("projectbrain_get_document_content", {"project_id": CHILD_GAMMA, "doc_key": f"{CHILD_GAMMA}_brd"}),
            ("projectbrain_query", {"project_id": CHILD_GAMMA, "query": "specification"}),
        ):
            r_ok_doc = _mcp_call(
                client, sess_gamma, allowed_doc_tool, args, query_project_id=CHILD_GAMMA, rpc_id=30
            )
            assert r_ok_doc.status_code == 200, (
                f"doc_reader {allowed_doc_tool} failed: {r_ok_doc.status_code} {r_ok_doc.text}"
            )

        for denied_gamma_tool in (
            "projectbrain_query_codegraph",
            "projectbrain_query_graphify",
            "projectbrain_store",
        ):
            r_den = _mcp_call(
                client,
                sess_gamma,
                denied_gamma_tool,
                {"project_id": CHILD_GAMMA, "query": "api"},
                query_project_id=CHILD_GAMMA,
                rpc_id=31,
            )
            assert r_den.status_code == 403, (
                f"doc_reader {denied_gamma_tool} MUST be 403, got {r_den.status_code}: {r_den.text}"
            )

        # --- Home project child-alpha preserved (INV-MEM-03) ---
        r_home_upl = client.post(
            "/sources/upload",
            files={"file": ("home_note.md", b"# Home Note\nAlpha write intact.\n", "text/markdown")},
            data={"project_id": CHILD_ALPHA, "branch": "main", "folder_path": "/01-requirements", "doc_role": "prd"},
            headers=emp_hdr,
        )
        assert r_home_upl.status_code == 200, r_home_upl.text

        # Grant sub-project 'lead' on child-alpha -> gains graph:build & docs:import_server inside child-alpha only
        r_lead = client.put(
            f"/pm/team/projects/{CHILD_ALPHA}/memberships/emp_a_fe",
            json={"membership_role": "lead"},
            headers=admin_hdr,
        )
        assert r_lead.status_code == 200, r_lead.text
        assert client.get(f"/graphify/workspace-roots?project_id={CHILD_ALPHA}", headers=emp_hdr).status_code == 200
        assert client.get(f"/sources/workspace/roots?project_id={CHILD_ALPHA}", headers=emp_hdr).status_code == 200
        # Still denied workspace access on child-beta (kb_reader)!
        assert client.get(f"/graphify/workspace-roots?project_id={CHILD_BETA}", headers=emp_hdr).status_code == 403


# ---------------------------------------------------------------------------
# 2. INV-MEM-05: Non-escalation for BA & Foreign-Project Masking for PM
# ---------------------------------------------------------------------------


def test_inv_mem_05_ba_no_codegraph_escalation_and_pm_foreign_masking(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / "ws_mem_guard"
    ws_root.mkdir(parents=True, exist_ok=True)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _setup_three_bound_projects(client, admin_hdr, ws_root)

        ba_def = role_catalog.get_role("ba")
        assert ba_def is not None
        assert "projectbrain_query_codegraph" not in ba_def["mcp_tools"]

        ba_user = seed_account(
            "ba_cross_check",
            password=USER_PW,
            role_preset="ba",
            allowed_projects=[CHILD_ALPHA],
            allowed_tools=ba_def["allowed_tools"],
        )
        emp_shared = seed_account(
            "dev_shared_user",
            password=USER_PW,
            role_preset="developer",
            allowed_projects=[CHILD_ALPHA],
        )
        pm_alpha = seed_account(
            "pm_only_alpha",
            password=USER_PW,
            role_preset="pm",
            allowed_projects=[CHILD_ALPHA],
        )

        # Grant kb_reader on child-beta to BA -> MUST NOT gain projectbrain_query_codegraph!
        r_ba_kb = client.put(
            f"/pm/team/projects/{CHILD_BETA}/memberships/ba_cross_check",
            json={"membership_role": "kb_reader"},
            headers=admin_hdr,
        )
        assert r_ba_kb.status_code == 200, r_ba_kb.text

        sess_ba = _mcp_init_session(client, ba_user["token"], project_id=CHILD_BETA)
        r_ba_cg = _mcp_call(
            client,
            sess_ba,
            "projectbrain_query_codegraph",
            {"project_id": CHILD_BETA, "query": "api"},
            query_project_id=CHILD_BETA,
            rpc_id=40,
        )
        assert r_ba_cg.status_code == 403, (
            f"BA granted kb_reader MUST STILL be denied query_codegraph, got {r_ba_cg.status_code}: {r_ba_cg.text}"
        )

        # Share dev_shared_user into child-beta & child-gamma via Admin
        for proj, m_role in ((CHILD_BETA, "kb_reader"), (CHILD_GAMMA, "doc_reader")):
            r_sh = client.put(
                f"/pm/team/projects/{proj}/memberships/dev_shared_user",
                json={"membership_role": m_role},
                headers=admin_hdr,
            )
            assert r_sh.status_code == 200, r_sh.text

        # PM scoped only to child-alpha calls GET /pm/team/users -> foreign projects hidden!
        pm_hdr = _bearer(pm_alpha["token"])
        r_users = client.get("/pm/team/users", headers=pm_hdr)
        assert r_users.status_code == 200, r_users.text
        users_map = {u["username"]: u for u in r_users.json()["users"]}
        assert "dev_shared_user" in users_map
        shared_row = users_map["dev_shared_user"]
        assert CHILD_BETA not in json.dumps(shared_row.get("allowed_projects"))
        assert CHILD_GAMMA not in json.dumps(shared_row.get("allowed_projects"))
        assert CHILD_BETA not in (shared_row.get("project_memberships") or {})
        assert CHILD_GAMMA not in (shared_row.get("project_memberships") or {})

        # PM denied managing foreign project memberships or global admin account
        assert (
            client.get(f"/pm/team/projects/{CHILD_BETA}/memberships", headers=pm_hdr).status_code == 403
        )
        assert (
            client.put(
                f"/pm/team/projects/{CHILD_BETA}/memberships/dev_shared_user",
                json={"membership_role": "member"},
                headers=pm_hdr,
            ).status_code
            == 403
        )
        assert (
            client.put(
                f"/pm/team/projects/{CHILD_ALPHA}/memberships/admin",
                json={"membership_role": "member"},
                headers=pm_hdr,
            ).status_code
            == 403
        )

        # Revoking membership removes project from allowed_projects cleanly
        r_del = client.delete(
            f"/pm/team/projects/{CHILD_BETA}/memberships/dev_shared_user",
            headers=admin_hdr,
        )
        assert r_del.status_code == 200, r_del.text
        acct_row = db.fetchone(
            "SELECT allowed_projects FROM mcp_accounts WHERE username = ?",
            ("dev_shared_user",),
        )
        assert acct_row is not None
        assert CHILD_BETA not in str(acct_row["allowed_projects"])
        assert CHILD_ALPHA in str(acct_row["allowed_projects"])


# ---------------------------------------------------------------------------
# 3. Adversarial Security Regression Tests (SEC-01, SEC-02, SEC-03, SEC-06, SEC-08)
# ---------------------------------------------------------------------------


def _extract_mcp_tool_text(resp) -> str:
    """Extract concatenated text payload from an MCP JSON or SSE tools/call response."""
    raw_text = resp.text or ""
    content_type = (resp.headers.get("content-type") or "").lower()
    rpc_objs: List[Dict[str, Any]] = []
    if "text/event-stream" in content_type or "data:" in raw_text:
        rpc_objs = _parse_sse_data_events(raw_text)
    if not rpc_objs:
        try:
            parsed = resp.json()
            if isinstance(parsed, dict):
                rpc_objs = [parsed]
        except Exception:
            return raw_text

    chunks: List[str] = []
    for obj in rpc_objs:
        res = obj.get("result")
        if isinstance(res, dict):
            for item in res.get("content") or []:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    chunks.append(item["text"])
        err = obj.get("error")
        if isinstance(err, dict) and err.get("message"):
            chunks.append(str(err["message"]))
    return "\n".join(chunks) if chunks else raw_text


def _extract_jsonrpc_error_code(resp) -> Optional[int]:
    try:
        body = resp.json()
    except Exception:
        events = _parse_sse_data_events(resp.text or "")
        body = events[-1] if events else {}
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and isinstance(err.get("code"), int):
            return err["code"]
    return None


def _error_code_from_resp(resp) -> str:
    try:
        body = resp.json()
    except Exception:
        return ""
    detail = body.get("detail")
    if isinstance(detail, dict):
        return str(detail.get("error") or "")
    return str(detail or "")


def test_sec01_mcp_database_topology_redaction_and_no_enumeration(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """SEC-01: kb_reader calling projectbrain_database_topology receives strictly
    redacted topology (ZERO parent_program, ZERO unredacted workspace/source/docs
    rel paths, ZERO filesystem DB descriptors) and omitting project_id cannot
    enumerate foreign/sibling projects.
    """
    ws_root = tmp_path / "ws_sec01"
    ws_root.mkdir(parents=True, exist_ok=True)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _setup_three_bound_projects(client, admin_hdr, ws_root)

        # Register a bound source in child-beta to ensure source paths are also redacted
        r_src = client.post(
            "/master/sources",
            json={
                "project_id": CHILD_BETA,
                "source_id": "web-fe",
                "display_name": "Web FE",
                "source_type": "frontend",
                "workspace_root_id": "primary",
                "workspace_rel_path": f"{PARENT_PROGRAM}/{CHILD_BETA}/source/web-fe",
            },
            headers=admin_hdr,
        )
        assert r_src.status_code == 200, r_src.text

        # Seed cross-project collaborator: member on child-alpha, kb_reader on child-beta, doc_reader on child-gamma
        emp = seed_account(
            "emp_sec01_fe",
            password=USER_PW,
            role_preset="developer",
            allowed_projects=[CHILD_ALPHA],
        )
        assert (
            client.put(
                f"/pm/team/projects/{CHILD_BETA}/memberships/emp_sec01_fe",
                json={"membership_role": "kb_reader"},
                headers=admin_hdr,
            ).status_code
            == 200
        )
        assert (
            client.put(
                f"/pm/team/projects/{CHILD_GAMMA}/memberships/emp_sec01_fe",
                json={"membership_role": "doc_reader"},
                headers=admin_hdr,
            ).status_code
            == 200
        )

        # 1. kb_reader calls projectbrain_database_topology scoped to child-beta
        sess_beta = _mcp_init_session(client, emp["token"], project_id=CHILD_BETA)
        r_topo = _mcp_call(
            client,
            sess_beta,
            "projectbrain_database_topology",
            {"project_id": CHILD_BETA},
            query_project_id=CHILD_BETA,
            rpc_id=101,
        )
        assert r_topo.status_code == 200, f"kb_reader topology failed: {r_topo.status_code} {r_topo.text}"
        tool_text = _extract_mcp_tool_text(r_topo)
        assert PARENT_PROGRAM not in tool_text, f"SEC-01 leak: parent_program exposed: {tool_text}"
        assert str(ws_root) not in tool_text, f"SEC-01 leak: ws_root exposed: {tool_text}"
        assert str(tmp_path) not in tool_text, f"SEC-01 leak: tmp_path exposed: {tool_text}"
        assert f"{CHILD_BETA}/source" not in tool_text
        assert f"{CHILD_BETA}/document" not in tool_text

        topo = json.loads(tool_text)
        master_db = topo.get("master_database") or {}
        master_desc = str(master_db.get("descriptor") or "")
        assert "/" not in master_desc and "\\" not in master_desc and ".db" not in master_desc.lower(), (
            f"SEC-01 leak: filesystem DB path in master_database.descriptor: {master_desc!r}"
        )

        projects = topo.get("projects") or []
        proj_ids = [p.get("project_id") for p in projects]
        assert proj_ids == [CHILD_BETA], f"Expected only [{CHILD_BETA}], got {proj_ids}"
        p_beta = projects[0]
        assert not p_beta.get("parent_program"), f"SEC-01 leak: parent_program={p_beta.get('parent_program')!r}"
        for rel_field in ("workspace_rel_path", "source_rel_path", "docs_rel_path"):
            val = str(p_beta.get(rel_field) or "")
            assert PARENT_PROGRAM not in val, f"SEC-01 leak in {rel_field}: {val!r}"
            assert f"{CHILD_BETA}/" not in val, f"SEC-01 unredacted {rel_field}: {val!r}"
        p_desc = str(p_beta.get("db_descriptor") or "")
        assert p_desc == "" or ("/" not in p_desc and "\\" not in p_desc and ".db" not in p_desc.lower()), (
            f"SEC-01 leak: filesystem DB path in db_descriptor: {p_desc!r}"
        )
        for src in p_beta.get("sources") or []:
            src_json = json.dumps(src)
            assert PARENT_PROGRAM not in src_json
            assert f"{CHILD_BETA}/source" not in src_json

        # 2. Omitting project_id on project-scoped account cannot enumerate foreign/sibling projects
        sess_unscoped = _mcp_init_session(client, emp["token"], project_id=None)
        r_enum = _mcp_call(
            client,
            sess_unscoped,
            "projectbrain_database_topology",
            {},
            query_project_id=None,
            rpc_id=102,
        )
        assert r_enum.status_code == 403, (
            f"SEC-01: omitting project_id on scoped account MUST return 403, got {r_enum.status_code}: {r_enum.text}"
        )
        assert _extract_jsonrpc_error_code(r_enum) == -32003
        assert CHILD_ALPHA not in r_enum.text
        assert CHILD_BETA not in r_enum.text
        assert CHILD_GAMMA not in r_enum.text
        assert PARENT_PROGRAM not in r_enum.text

        # 3. Wildcard collaborator with explicit doc_reader on child-gamma omits project_id ->
        #    child-gamma MUST be excluded and topology MUST remain redacted (zero descriptors/paths).
        wild_emp = seed_account(
            "emp_sec01_wild",
            password=USER_PW,
            role_preset="developer",
            allowed_projects=["*"],
        )
        assert (
            client.put(
                f"/pm/team/projects/{CHILD_GAMMA}/memberships/emp_sec01_wild",
                json={"membership_role": "doc_reader"},
                headers=admin_hdr,
            ).status_code
            == 200
        )
        sess_wild = _mcp_init_session(client, wild_emp["token"], project_id=None)
        r_wild_topo = _mcp_call(
            client,
            sess_wild,
            "projectbrain_database_topology",
            {},
            query_project_id=None,
            rpc_id=103,
        )
        # Middleware denies when wildcard account holds a doc_reader restriction and omits project_id,
        # OR handler filters out child-gamma and redacts all descriptors/paths.
        if r_wild_topo.status_code == 200:
            wild_text = _extract_mcp_tool_text(r_wild_topo)
            assert PARENT_PROGRAM not in wild_text
            assert str(ws_root) not in wild_text
            assert str(tmp_path) not in wild_text
            wild_topo = json.loads(wild_text)
            wild_pids = [p.get("project_id") for p in (wild_topo.get("projects") or [])]
            assert CHILD_GAMMA not in wild_pids
            for p_item in wild_topo.get("projects") or []:
                assert not p_item.get("parent_program")
                assert not p_item.get("db_descriptor")
        else:
            assert r_wild_topo.status_code == 403
            assert CHILD_GAMMA not in r_wild_topo.text or "doc_reader_restricted" in r_wild_topo.text


def test_sec02_cross_project_collaborator_mutating_rest_and_idor_blocked(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """SEC-02 & SEC-08: Cross-project collaborator (member on child-alpha, kb_reader
    on child-beta, doc_reader on child-gamma) is blocked (403) on mutating REST
    endpoints, hub jail bypass, doc_reader source reads, and cross-project relation
    IDOR; GET /codegraph/projects excludes child-gamma and redacts project_path.
    """
    ws_root = tmp_path / "ws_sec02"
    ws_root.mkdir(parents=True, exist_ok=True)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _setup_three_bound_projects(client, admin_hdr, ws_root)

        # Seed sources + cross-source relation inside child-beta via Admin
        for sid, stype in (("web-fe", "frontend"), ("api-be", "backend")):
            r_s = client.post(
                "/master/sources",
                json={
                    "project_id": CHILD_BETA,
                    "source_id": sid,
                    "display_name": sid,
                    "source_type": stype,
                    "workspace_root_id": "primary",
                    "workspace_rel_path": f"{PARENT_PROGRAM}/{CHILD_BETA}/source/{sid}",
                },
                headers=admin_hdr,
            )
            assert r_s.status_code == 200, r_s.text

        r_rel = client.post(
            "/master/relations",
            json={
                "project_id": CHILD_BETA,
                "src_source_id": "web-fe",
                "dst_source_id": "api-be",
                "relation_type": "calls_api",
                "src_branch": "main",
                "dst_branch": "main",
                "contract_key": "GET /api/orders",
            },
            headers=admin_hdr,
        )
        assert r_rel.status_code == 200, r_rel.text
        rel_beta_id = r_rel.json()["relation"]["id"]

        # Seed real host project_path entries in codegraph projects table to prove redaction
        db.connect()
        for proj in (CHILD_ALPHA, CHILD_BETA, CHILD_GAMMA):
            db.execute(
                """
                INSERT OR REPLACE INTO projects (
                    id, name, description, created_at, updated_at, sync_ip, sync_author, project_path
                ) VALUES (?, ?, ?, 1700000000, 1700000000, '127.0.0.1', 'admin', ?)
                """,
                (proj, proj, f"{proj} desc", f"/srv/workspace/{PARENT_PROGRAM}/{proj}/source"),
            )
        db.commit()

        # Cross-project collaborator: member on child-alpha, kb_reader on child-beta, doc_reader on child-gamma
        emp = seed_account(
            "emp_sec02_collab",
            password=USER_PW,
            role_preset="developer",
            allowed_projects=[CHILD_ALPHA],
        )
        emp_hdr = _bearer(emp["token"])
        assert (
            client.put(
                f"/pm/team/projects/{CHILD_BETA}/memberships/emp_sec02_collab",
                json={"membership_role": "kb_reader"},
                headers=admin_hdr,
            ).status_code
            == 200
        )
        assert (
            client.put(
                f"/pm/team/projects/{CHILD_GAMMA}/memberships/emp_sec02_collab",
                json={"membership_role": "doc_reader"},
                headers=admin_hdr,
            ).status_code
            == 200
        )

        # 1. POST /graphify/sync targeting child-beta -> 403
        r_gsync = client.post(
            "/graphify/sync",
            json={
                "project_id": CHILD_BETA,
                "branch": "main",
                "nodes": [
                    {
                        "id": "svc:child-beta:pwn",
                        "project_id": CHILD_BETA,
                        "label": "Pwn",
                        "source_file": "src/pwn.py",
                        "file_type": "code",
                    }
                ],
                "edges": [],
            },
            headers=emp_hdr,
        )
        assert r_gsync.status_code == 403, f"POST /graphify/sync must be 403, got {r_gsync.status_code}: {r_gsync.text}"

        # 2. DELETE /graphify/branches?project_id=child-beta&branch=main -> 403
        r_gdel = client.delete(
            f"/graphify/branches?project_id={CHILD_BETA}&branch=main",
            headers=emp_hdr,
        )
        assert r_gdel.status_code == 403, f"DELETE /graphify/branches must be 403, got {r_gdel.status_code}: {r_gdel.text}"

        # 3. DELETE /codegraph/projects/child-beta -> 403
        r_cgdel = client.delete(
            f"/codegraph/projects/{CHILD_BETA}",
            headers=emp_hdr,
        )
        assert r_cgdel.status_code == 403, f"DELETE /codegraph/projects must be 403, got {r_cgdel.status_code}: {r_cgdel.text}"

        # 4. DELETE /master/sources/api-be?project_id=child-beta -> 403 (source intact)
        r_srcdel = client.delete(
            f"/master/sources/api-be?project_id={CHILD_BETA}",
            headers=emp_hdr,
        )
        assert r_srcdel.status_code == 403, f"DELETE /master/sources must be 403, got {r_srcdel.status_code}: {r_srcdel.text}"
        r_src_check = client.get(f"/master/sources?project_id={CHILD_BETA}", headers=admin_hdr)
        assert any(s["source_id"] == "api-be" for s in r_src_check.json()["sources"])

        # 5. POST /master/hub/discover targeting /srv/workspace/parent-program/child-beta -> 403 jail bypass blocked
        for hub_payload in (
            {"workspace_root": f"/srv/workspace/{PARENT_PROGRAM}/{CHILD_BETA}"},
            {"workspace_root": f"/srv/workspace/{PARENT_PROGRAM}/{CHILD_BETA}", "project_id": CHILD_BETA},
            {"workspace_root": f"/srv/workspace/{PARENT_PROGRAM}/{CHILD_BETA}", "project_id": CHILD_ALPHA},
        ):
            r_hub = client.post(
                "/master/hub/discover",
                json=hub_payload,
                headers=emp_hdr,
            )
            assert r_hub.status_code == 403, (
                f"POST /master/hub/discover {hub_payload} must be 403, got {r_hub.status_code}: {r_hub.text}"
            )

        # 6. GET /codegraph/projects excludes child-gamma (doc_reader) and redacts project_path
        r_cg_list = client.get("/codegraph/projects", headers=emp_hdr)
        assert r_cg_list.status_code == 200, r_cg_list.text
        assert PARENT_PROGRAM not in r_cg_list.text
        assert "/srv/workspace" not in r_cg_list.text
        cg_projects = r_cg_list.json()["projects"]
        cg_ids = [p["id"] for p in cg_projects]
        assert CHILD_GAMMA not in cg_ids, f"doc_reader project {CHILD_GAMMA} must be excluded: {cg_ids}"
        assert CHILD_ALPHA in cg_ids
        assert CHILD_BETA in cg_ids
        for p in cg_projects:
            assert p.get("project_path") in (None, ""), f"project_path leaked: {p!r}"

        # 7. GET /master/sources?project_id=child-gamma -> 403 doc_reader_restricted
        r_gamma_src = client.get(f"/master/sources?project_id={CHILD_GAMMA}", headers=emp_hdr)
        assert r_gamma_src.status_code == 403, r_gamma_src.text
        assert _error_code_from_resp(r_gamma_src) == "doc_reader_restricted"

        # 8. DELETE /master/relations/<rel_id> belonging to child-beta (project_id omitted) -> 403, zero IDOR!
        r_rel_del = client.delete(
            f"/master/relations/{rel_beta_id}",
            headers=emp_hdr,
        )
        assert r_rel_del.status_code == 403, (
            f"DELETE /master/relations/{rel_beta_id} (omitting project_id) MUST be 403, "
            f"got {r_rel_del.status_code}: {r_rel_del.text}"
        )
        # Also verify PATCH /master/relations/<rel_id> (omitting project_id) -> 403
        r_rel_patch = client.patch(
            f"/master/relations/{rel_beta_id}",
            json={"status": "disabled"},
            headers=emp_hdr,
        )
        assert r_rel_patch.status_code == 403, r_rel_patch.text

        # Relation must still exist in child-beta
        r_rel_verify = client.get(f"/master/relations?project_id={CHILD_BETA}", headers=admin_hdr)
        assert r_rel_verify.status_code == 200, r_rel_verify.text
        assert any(r["id"] == rel_beta_id for r in r_rel_verify.json()["relations"])

        # SEC-08 hygiene: composite '@' / ':' project IDs rejected on membership write
        for bad_pid in (f"{CHILD_ALPHA}:main", f"{CHILD_ALPHA}@main"):
            r_bad_pid = client.put(
                f"/pm/team/projects/{bad_pid}/memberships/emp_sec02_collab",
                json={"membership_role": "member"},
                headers=admin_hdr,
            )
            assert r_bad_pid.status_code == 400, f"Composite project_id {bad_pid!r} should be 400: {r_bad_pid.text}"


def test_sec03_mcp_dual_arg_smuggling_and_toggle_plugin_admin_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """SEC-03: Dual-argument smuggling (project_id=child-alpha + user_id=child-beta)
    on POST /mcp-http?project_id=child-alpha returns 403 (-32003), and
    projectbrain_toggle_plugin is denied 403 for non-admin accounts.
    """
    ws_root = tmp_path / "ws_sec03"
    ws_root.mkdir(parents=True, exist_ok=True)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _setup_three_bound_projects(client, admin_hdr, ws_root)

        emp = seed_account(
            "emp_sec03_fe",
            password=USER_PW,
            role_preset="developer",
            allowed_projects=[CHILD_ALPHA],
        )
        assert (
            client.put(
                f"/pm/team/projects/{CHILD_BETA}/memberships/emp_sec03_fe",
                json={"membership_role": "kb_reader"},
                headers=admin_hdr,
            ).status_code
            == 200
        )
        assert (
            client.put(
                f"/pm/team/projects/{CHILD_GAMMA}/memberships/emp_sec03_fe",
                json={"membership_role": "doc_reader"},
                headers=admin_hdr,
            ).status_code
            == 200
        )

        sess_alpha = _mcp_init_session(client, emp["token"], project_id=CHILD_ALPHA)

        # Dual-argument smuggling: ?project_id=child-alpha + {project_id: child-alpha, user_id: child-beta}
        for tool_name, args in (
            ("projectbrain_list", {"project_id": CHILD_ALPHA, "user_id": CHILD_BETA, "limit": 10}),
            ("projectbrain_ingest", {"project_id": CHILD_ALPHA, "user_id": CHILD_BETA, "source": "git"}),
            ("projectbrain_list", {"project_id": CHILD_ALPHA, "user_id": CHILD_GAMMA, "limit": 10}),
        ):
            r_smug = _mcp_call(
                client,
                sess_alpha,
                tool_name,
                args,
                query_project_id=CHILD_ALPHA,
                rpc_id=301,
            )
            assert r_smug.status_code == 403, (
                f"SEC-03 smuggling {tool_name}({args}) MUST return 403, got {r_smug.status_code}: {r_smug.text}"
            )
            assert _extract_jsonrpc_error_code(r_smug) == -32003, (
                f"Expected JSON-RPC error code -32003, got {r_smug.text}"
            )

        # projectbrain_toggle_plugin MUST be denied 403 for non-admin even on home project (member)
        r_plug_alpha = _mcp_call(
            client,
            sess_alpha,
            "projectbrain_toggle_plugin",
            {"plugin_id": "dummy_plugin", "enabled": False, "project_id": CHILD_ALPHA},
            query_project_id=CHILD_ALPHA,
            rpc_id=302,
        )
        assert r_plug_alpha.status_code == 403, (
            f"SEC-03: non-admin projectbrain_toggle_plugin MUST be 403, got {r_plug_alpha.status_code}: {r_plug_alpha.text}"
        )
        assert _extract_jsonrpc_error_code(r_plug_alpha) == -32003

        # Also denied 403 on child-beta (kb_reader)
        sess_beta = _mcp_init_session(client, emp["token"], project_id=CHILD_BETA)
        r_plug_beta = _mcp_call(
            client,
            sess_beta,
            "projectbrain_toggle_plugin",
            {"plugin_id": "dummy_plugin", "enabled": False, "project_id": CHILD_BETA},
            query_project_id=CHILD_BETA,
            rpc_id=303,
        )
        assert r_plug_beta.status_code == 403, r_plug_beta.text
        assert _extract_jsonrpc_error_code(r_plug_beta) == -32003


def test_sec06_default_ba_wildcard_tools_kb_reader_denied_codegraph(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """SEC-06: Default BA account retaining preset default allowed_tools='*'
    granted kb_reader on child-beta MUST STILL be denied 403 on
    projectbrain_query_codegraph via /mcp-http.
    """
    ws_root = tmp_path / "ws_sec06"
    ws_root.mkdir(parents=True, exist_ok=True)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _setup_three_bound_projects(client, admin_hdr, ws_root)

        # Seed default BA account explicitly with wildcard allowed_tools='*'
        ba_wild = seed_account(
            "ba_sec06_wild",
            password=USER_PW,
            role_preset="ba",
            allowed_projects=[CHILD_ALPHA],
            allowed_tools="*",
        )
        acct_row = db.fetchone(
            "SELECT allowed_tools FROM mcp_accounts WHERE username = ?",
            ("ba_sec06_wild",),
        )
        assert acct_row is not None and str(acct_row["allowed_tools"]).strip() == "*"

        # Grant kb_reader on child-beta
        r_grant = client.put(
            f"/pm/team/projects/{CHILD_BETA}/memberships/ba_sec06_wild",
            json={"membership_role": "kb_reader"},
            headers=admin_hdr,
        )
        assert r_grant.status_code == 200, r_grant.text

        sess_ba = _mcp_init_session(client, ba_wild["token"], project_id=CHILD_BETA)

        # CodeGraph tools MUST be denied 403 even though allowed_tools='*'
        for code_tool in ("projectbrain_query_codegraph", "projectbrain_query_graphify"):
            r_den = _mcp_call(
                client,
                sess_ba,
                code_tool,
                {"project_id": CHILD_BETA, "query": "api"},
                query_project_id=CHILD_BETA,
                rpc_id=601,
            )
            assert r_den.status_code == 403, (
                f"SEC-06: BA (allowed_tools='*') with kb_reader MUST be denied {code_tool}, "
                f"got {r_den.status_code}: {r_den.text}"
            )
            assert _extract_jsonrpc_error_code(r_den) == -32003

        # Document read tools remain allowed 200
        r_doc = _mcp_call(
            client,
            sess_ba,
            "projectbrain_discover_documents",
            {"project_id": CHILD_BETA, "query": "BRD"},
            query_project_id=CHILD_BETA,
            rpc_id=602,
        )
        assert r_doc.status_code == 200, f"BA kb_reader should still read docs: {r_doc.status_code} {r_doc.text}"

