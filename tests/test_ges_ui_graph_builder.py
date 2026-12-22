"""Comprehensive Phase 1 integration & security pytest suite for UI Graph Builder (P1-11).

Covers all Phase 1 acceptance criteria & security invariants (`INV-WF-01..06, 10, 11, 12`):
1. 10-Role + `client` RBAC Matrix (`INV-WF-05`):
   - Unauthenticated -> `401` on all 8 routes even when `PB_REQUIRE_REST_AUTH=false`.
   - `admin`, `pm`, `tech_lead` (scoped to `proj_a`) -> ALLOWED (`200`/`202`) on all 8 routes.
   - `developer`, `dev_fe`, `dev_be`, `ba`, `qc`, `trainee`, `auditor` -> `403` on build/browse/preview/cancel,
     while ALLOWED (`200`) on read-only `GET /build-jobs`, `GET /build-jobs/{id}`, `GET /build-jobs/{id}/stream`.
   - `client` (`portal:only`) -> `403` on ALL 8 routes (both build and view).
   - Cross-project (`pm` scoped only to `proj_b` accessing `proj_a`) -> `403` on all 8 routes.
2. Fail-Closed Workspace Root & Traversal/Symlink HTTP Mapping (`INV-WF-01..04`):
   - Unconfigured `PB_PROJECT_WORKSPACE_ROOT` -> `503 workspace_root_unconfigured`.
   - Traversal (`../outside`, `a/../../b`, NUL byte `\x00`) -> `400 invalid_path`.
   - Symlink escape directory -> `403 symlink_escape_blocked`.
   - `/workspace-roots`, `/workspace-browse`, `/workspace-preview` NEVER leak raw host paths.
3. End-to-End 5-Phase Async Build + SSE Streaming + Replay + DLP (`INV-WF-10, INV-WF-12`):
   - `?token=`, `?access_token=`, `?api_key=` on `/stream` -> `400 query_token_forbidden`.
   - Full `POST /graphify/build-jobs` -> `202` -> SSE stream headers, monotonic `id:`, `phase`, `progress`,
     `log`, `graph_preview` (`nodes <= 350`, `edges <= 500`), and terminal `done`.
   - `Last-Event-ID` replay returns only `seq > last_event_id`.
   - Secrets (`sk-proj-...`, `api_key=qk-...`, `pb_tok_...`) & host absolute paths masked in logs & SSE payloads.
   - `auto_split_docs=True` cleanly ingests Markdown docs into Document Hub.
4. Concurrency, Duplicate Lock (`409`), Batch (`1..20`), Cancel & Crash Recovery:
   - Duplicate active `(project_id, source_id, branch)` -> `409` with `active_job_id`.
   - Batch size `< 1` or `> 20` -> `400`; valid batch of 2 repos -> `202` with shared `batch_group_id`.
   - Cancel queued/running job -> `200`, terminal `cancelled`; cancel terminal job -> `409`.
   - `recover_stale_build_jobs()` transitions leftover `queued`/`running`/`cancelling` rows to `failed`
     (`interrupted_by_server_restart`) and runs automatically during server lifespan startup.
5. Air-Gap CSP & Zero-CDN Check (`INV-WF-11`):
   - `Content-Security-Policy` on `/` and `/health` excludes `unpkg.com` and external script CDNs.
   - `/static/vendor/vis-network.min.js` serves `200 OK` locally.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.graphify_engine import build_runner as build_runner_mod
from projectbrain.graphify_engine.build_runner import (
    build_preview_snapshot,
    get_build_runner,
)
from projectbrain.server.api import create_app
from projectbrain.server.routes import auth as auth_routes

from ges_helpers import (
    login_session,
    make_ges_client,
    make_ges_env,
    rotate_admin_token,
    seed_account,
)

PROJECT_A = "proj_a"
PROJECT_B = "proj_b"
USER_PW = "GraphBuild!1234"


# ---------------------------------------------------------------------------
# Helpers & Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolate_graph_builder_state(monkeypatch: pytest.MonkeyPatch):
    """Reset GraphBuildRunner singleton and workspace env vars around every test."""
    monkeypatch.delenv("PB_PROJECT_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("PB_EXTRA_WORKSPACE_ROOTS", raising=False)
    monkeypatch.delenv("PB_MAX_CONCURRENT_GRAPH_BUILDS", raising=False)
    monkeypatch.delenv("PB_GRAPH_PREVIEW_MAX_NODES", raising=False)
    monkeypatch.delenv("PB_GRAPH_PREVIEW_MAX_EDGES", raising=False)
    monkeypatch.setenv("PB_GRAPH_BACKEND", "sqlite")
    monkeypatch.setattr(build_runner_mod, "_DEFAULT_RUNNER", None)
    yield
    monkeypatch.setattr(build_runner_mod, "_DEFAULT_RUNNER", None)


def _bearer(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _bind_project_ws(
    project_id: str,
    ws_rel: str,
    *,
    source_rel: Optional[str] = None,
) -> None:
    """Bind a project workspace subdirectory in isolated SQLite Master DB for non-admin jailing."""
    tenant_manager.ensure_project_database(project_id, name=project_id)
    tenant_manager.update_project_workspace_binding(
        project_id,
        workspace_root_id="primary",
        workspace_rel_path=ws_rel,
        source_rel_path=source_rel or ws_rel,
    )


def _write_text(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _make_sample_workspace(tmp_path: Path) -> Tuple[Path, Path]:
    """Create a realistic isolated workspace root plus an outside secret directory."""
    ws_root = tmp_path / "server_workspace"
    ws_root.mkdir(parents=True, exist_ok=True)

    outside = tmp_path / "outside_secret"
    outside.mkdir(parents=True, exist_ok=True)
    outside_py = _write_text(
        outside / "leaked.py",
        "def stolen_outside_secret():\n    return 'TOP_SECRET_OUTSIDE'\n",
    )

    # Primary repo with Python + TypeScript code, Markdown docs, sensitive file, and symlink
    proj_a_dir = ws_root / "proj_a_ws"
    proj_a_dir.mkdir(parents=True, exist_ok=True)
    proj_b_dir = ws_root / "proj_b_ws"
    proj_b_dir.mkdir(parents=True, exist_ok=True)
    _write_text(proj_b_dir / "README.md", "# Project B\n")

    repo_alpha = proj_a_dir / "repo-alpha"
    _write_text(repo_alpha / ".git" / "HEAD", "ref: refs/heads/main\n")
    _write_text(
        repo_alpha / "src" / "auth_service.py",
        (
            "class AuthService:\n"
            "    def verify_token(self, token: str) -> bool:\n"
            "        return bool(token)\n"
            "\n"
            "    def issue_session(self, user_id: str) -> str:\n"
            "        return f'sess:{user_id}'\n"
        ),
    )
    _write_text(
        repo_alpha / "src" / "order_controller.py",
        (
            "from src.auth_service import AuthService\n"
            "\n"
            "class OrderController:\n"
            "    def __init__(self):\n"
            "        self.auth = AuthService()\n"
            "\n"
            "    def create_order(self, token: str, item: str) -> dict:\n"
            "        if not self.auth.verify_token(token):\n"
            "            raise PermissionError('denied')\n"
            "        return {'item': item, 'ok': True}\n"
        ),
    )
    _write_text(
        repo_alpha / "web" / "api_client.ts",
        (
            "export interface OrderPayload { item: string; }\n"
            "export function submitOrder(payload: OrderPayload): string {\n"
            "  return payload.item;\n"
            "}\n"
        ),
    )
    _write_text(
        repo_alpha / "docs" / "architecture.md",
        "# Alpha Architecture\n\nOrderController delegates token validation to AuthService.\n",
    )
    _write_text(
        repo_alpha / "README.md",
        "# Repo Alpha\n\nSample service for end-to-end Graph Builder verification.\n",
    )
    _write_text(
        repo_alpha / ".env",
        "DATABASE_PASSWORD=super_secret_env_value\n",
    )
    (repo_alpha / "escaped_link.py").symlink_to(outside_py)

    # Second repo for batch build tests
    repo_beta = proj_a_dir / "repo-beta"
    _write_text(repo_beta / ".git" / "HEAD", "ref: refs/heads/develop\n")
    _write_text(
        repo_beta / "worker.py",
        "def process_event(event_id: str) -> bool:\n    return bool(event_id)\n",
    )
    _write_text(
        repo_beta / "docs" / "runbook.md",
        "# Beta Runbook\n\nOperational runbook for worker service.\n",
    )

    # Symlink directory pointing outside workspace root
    (proj_a_dir / "escape_dir").symlink_to(outside, target_is_directory=True)

    return ws_root.resolve(), outside.resolve()


def _insert_job_row(
    job_id: str,
    *,
    project_id: str = PROJECT_A,
    source_id: str = "svc-seeded",
    branch: str = "main",
    status: str = "queued",
    phase: Optional[str] = None,
    requested_by: str = "pm_alpha",
) -> str:
    now = int(time.time())
    eff_phase = phase or status
    started_at = now if status in ("running", "cancelling", "done", "failed") else None
    finished_at = now if status in ("done", "failed", "cancelled") else None
    db.execute(
        """
        INSERT INTO graph_build_jobs (
            job_id, project_id, source_id, branch, root_id, rel_path, mode,
            auto_split_docs, auto_link_sources, cluster_communities, batch_group_id,
            status, phase, progress_pct, total_files, processed_files, current_file,
            nodes_count, edges_count, docs_split_count, docs_ingested_count,
            cross_links_count, skipped_symlinks, skipped_sensitive,
            error_code, error_detail, logs_tail_json, preview_snapshot_json,
            requested_by, requested_role, requested_persona,
            cancel_requested_at, cancel_requested_by, started_at, finished_at,
            created_at, updated_at
        ) VALUES (
            ?, ?, ?, ?, 'primary', 'repo-alpha', 'full',
            1, 1, 0, NULL,
            ?, ?, ?, 2, 0, NULL,
            0, 0, 0, 0,
            0, 0, 0,
            NULL, NULL, '[]', NULL,
            ?, 'collaborator', 'pm',
            NULL, NULL, ?, ?,
            ?, ?
        )
        """,
        (
            job_id,
            project_id,
            source_id,
            branch,
            status,
            eff_phase,
            100 if status == "done" else 0,
            requested_by,
            started_at,
            finished_at,
            now,
            now,
        ),
    )
    db.commit()
    return job_id


def _parse_sse_frames(raw_text: str) -> List[Dict[str, Any]]:
    """Parse raw SSE text into structured event dicts, skipping `: keepalive` comments."""
    frames: List[Dict[str, Any]] = []
    normalized = raw_text.replace("\r\n", "\n")
    for block in normalized.split("\n\n"):
        lines = [ln for ln in block.split("\n") if ln.strip() != ""]
        if not lines:
            continue
        if all(ln.startswith(":") for ln in lines):
            continue
        evt_id: Optional[int] = None
        evt_name = "message"
        data_lines: List[str] = []
        for ln in lines:
            if ln.startswith(":"):
                continue
            if ln.startswith("id:"):
                evt_id = int(ln[3:].strip())
            elif ln.startswith("event:"):
                evt_name = ln[6:].strip()
            elif ln.startswith("data:"):
                data_lines.append(ln[5:].lstrip())
        raw_data = "\n".join(data_lines)
        parsed_data = json.loads(raw_data) if raw_data else {}
        frames.append(
            {
                "id": evt_id,
                "event": evt_name,
                "data": parsed_data,
                "raw_data": raw_data,
            }
        )
    return frames


def _wait_job_terminal(
    client: TestClient,
    job_id: str,
    headers: Dict[str, str],
    *,
    timeout: float = 20.0,
) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    last_body: Dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/graphify/build-jobs/{job_id}", headers=headers)
        assert resp.status_code == 200, f"GET build-job failed: {resp.status_code} {resp.text}"
        last_body = resp.json()
        if last_body.get("status") in {"done", "failed", "cancelled"}:
            return last_body
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for job {job_id} to finish; last state: {last_body!r}")


def _seed_all_role_tokens(client: TestClient, project_id: str = PROJECT_A) -> Dict[str, str]:
    """Seed all 10 ODC roles (`admin..auditor`, including `dev_fe` & `dev_be`) + `client`."""
    admin_tok = rotate_admin_token(client, "pb_tok_admin")
    tokens: Dict[str, str] = {"admin": admin_tok}

    for preset in ("pm", "tech_lead", "developer", "ba", "qc", "trainee", "auditor", "client"):
        acct = seed_account(
            f"u_{preset}_{project_id}",
            password=USER_PW,
            role_preset=preset,
            allowed_projects=[project_id],
        )
        tokens[preset] = acct["token"]

    # Provision `dev_fe` and `dev_be` through the real PM Team endpoint using the role catalog.
    pm_headers = _bearer(tokens["pm"])
    for spec_dev in ("dev_fe", "dev_be"):
        uname = f"u_{spec_dev}_{project_id}"
        resp = client.post(
            "/pm/team/users",
            json={
                "username": uname,
                "password": USER_PW,
                "role_preset": spec_dev,
                "allowed_projects": [project_id],
                "issue_pat": True,
            },
            headers=pm_headers,
        )
        assert resp.status_code == 201, f"Failed creating {spec_dev}: {resp.status_code} {resp.text}"
        created = resp.json()
        assert created["user"]["role_preset"] == spec_dev
        tokens[spec_dev] = login_session(client, uname, USER_PW)

    return tokens


# ---------------------------------------------------------------------------
# 1. 10-Role + `client` RBAC Matrix (INV-WF-05)
# ---------------------------------------------------------------------------


class TestRBACMatrixAllRoles:
    def test_unauthenticated_401_on_all_8_routes_even_with_rest_auth_disabled(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        ws_root, _ = _make_sample_workspace(tmp_path)
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=False,
            extra_env={
                "PB_REQUIRE_REST_AUTH": "false",
                "PB_PROJECT_WORKSPACE_ROOT": str(ws_root),
            },
        ) as (client, _):
            monkeypatch.setattr(env, "require_rest_auth", False)
            assert auth_routes._is_rest_auth_required() is False

            job_id = _insert_job_row("gbj_unauth_probe", project_id=PROJECT_A, status="done")

            calls = [
                ("GET", f"/graphify/workspace-roots?project_id={PROJECT_A}", None),
                ("GET", f"/graphify/workspace-browse?root_id=primary&project_id={PROJECT_A}", None),
                (
                    "POST",
                    "/graphify/workspace-preview",
                    {"root_id": "primary", "rel_path": "repo-alpha", "project_id": PROJECT_A},
                ),
                (
                    "POST",
                    "/graphify/build-jobs",
                    {
                        "project_id": PROJECT_A,
                        "source_id": "svc-unauth",
                        "root_id": "primary",
                        "rel_path": "repo-alpha",
                    },
                ),
                ("GET", f"/graphify/build-jobs?project_id={PROJECT_A}", None),
                ("GET", f"/graphify/build-jobs/{job_id}", None),
                ("GET", f"/graphify/build-jobs/{job_id}/stream", None),
                ("POST", f"/graphify/build-jobs/{job_id}/cancel", {"reason": "noauth"}),
            ]

            for method, url, payload in calls:
                if method == "GET":
                    resp = client.get(url)
                else:
                    resp = client.post(url, json=payload)
                assert resp.status_code == 401, (
                    f"Expected 401 on unauthenticated {method} {url} with PB_REQUIRE_REST_AUTH=false, "
                    f"got {resp.status_code}: {resp.text}"
                )

    @pytest.mark.parametrize("role_name", ["admin", "pm", "tech_lead"])
    def test_builder_roles_allowed_on_all_8_routes(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        role_name: str,
    ) -> None:
        ws_root, _ = _make_sample_workspace(tmp_path)
        with make_ges_client(
            monkeypatch,
            tmp_path,
            extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
        ) as (client, _):
            _bind_project_ws(PROJECT_A, "proj_a_ws")
            tokens = _seed_all_role_tokens(client, PROJECT_A)
            headers = _bearer(tokens[role_name])
            eff_root = "primary" if role_name == "admin" else "project"
            eff_rel = "proj_a_ws/repo-alpha" if role_name == "admin" else "repo-alpha"

            r_roots = client.get(f"/graphify/workspace-roots?project_id={PROJECT_A}", headers=headers)
            assert r_roots.status_code == 200, r_roots.text

            r_browse = client.get(
                f"/graphify/workspace-browse?root_id={eff_root}&project_id={PROJECT_A}",
                headers=headers,
            )
            assert r_browse.status_code == 200, r_browse.text

            r_preview = client.post(
                "/graphify/workspace-preview",
                json={"root_id": eff_root, "rel_path": eff_rel, "project_id": PROJECT_A},
                headers=headers,
            )
            assert r_preview.status_code == 200, r_preview.text

            r_build = client.post(
                "/graphify/build-jobs",
                json={
                    "project_id": PROJECT_A,
                    "source_id": f"svc-{role_name.replace('_', '-')}",
                    "root_id": eff_root,
                    "rel_path": eff_rel,
                    "auto_split_docs": False,
                    "auto_link_sources": False,
                },
                headers=headers,
            )
            assert r_build.status_code == 202, r_build.text
            job_id = r_build.json()["job_id"]

            final_job = _wait_job_terminal(client, job_id, headers)
            assert final_job["status"] == "done"

            r_list = client.get(f"/graphify/build-jobs?project_id={PROJECT_A}", headers=headers)
            assert r_list.status_code == 200, r_list.text
            assert any(j["job_id"] == job_id for j in r_list.json()["jobs"])

            r_get = client.get(f"/graphify/build-jobs/{job_id}", headers=headers)
            assert r_get.status_code == 200, r_get.text

            with client.stream("GET", f"/graphify/build-jobs/{job_id}/stream", headers=headers) as r_sse:
                assert r_sse.status_code == 200
                assert r_sse.headers.get("content-type", "").startswith("text/event-stream")
                frames = _parse_sse_frames(r_sse.read().decode("utf-8"))
                assert frames and frames[-1]["event"] == "done"

            queued_id = _insert_job_row(
                f"gbj_q_{role_name}",
                project_id=PROJECT_A,
                source_id=f"svc-q-{role_name}",
                status="queued",
            )
            r_cancel = client.post(
                f"/graphify/build-jobs/{queued_id}/cancel",
                json={"reason": f"cancel_by_{role_name}"},
                headers=headers,
            )
            assert r_cancel.status_code == 200, r_cancel.text
            assert r_cancel.json()["status"] == "cancelled"

    def test_readonly_internal_roles_403_on_build_and_200_on_view_routes(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        ws_root, _ = _make_sample_workspace(tmp_path)
        with make_ges_client(
            monkeypatch,
            tmp_path,
            extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
        ) as (client, _):
            _bind_project_ws(PROJECT_A, "proj_a_ws")
            tokens = _seed_all_role_tokens(client, PROJECT_A)
            pm_headers = _bearer(tokens["pm"])

            # Seed one real completed build job + one queued job for cancel attempts
            r_build = client.post(
                "/graphify/build-jobs",
                json={
                    "project_id": PROJECT_A,
                    "source_id": "svc-shared-view",
                    "root_id": "project",
                    "rel_path": "repo-alpha",
                    "auto_split_docs": False,
                    "auto_link_sources": False,
                },
                headers=pm_headers,
            )
            assert r_build.status_code == 202, r_build.text
            done_job_id = r_build.json()["job_id"]
            _wait_job_terminal(client, done_job_id, pm_headers)
            queued_job_id = _insert_job_row(
                "gbj_ro_cancel_target",
                project_id=PROJECT_A,
                source_id="svc-cancel-target",
                status="queued",
            )

            non_builder_roles = ("developer", "dev_fe", "dev_be", "ba", "qc", "trainee", "auditor")
            for role_name in non_builder_roles:
                headers = _bearer(tokens[role_name])

                # 5 builder/mutating routes -> MUST be 403
                assert (
                    client.get(f"/graphify/workspace-roots?project_id={PROJECT_A}", headers=headers).status_code
                    == 403
                ), f"{role_name} unexpectedly allowed on /workspace-roots"
                assert (
                    client.get(
                        f"/graphify/workspace-browse?root_id=primary&project_id={PROJECT_A}",
                        headers=headers,
                    ).status_code
                    == 403
                ), f"{role_name} unexpectedly allowed on /workspace-browse"
                assert (
                    client.post(
                        "/graphify/workspace-preview",
                        json={"root_id": "primary", "rel_path": "repo-alpha", "project_id": PROJECT_A},
                        headers=headers,
                    ).status_code
                    == 403
                ), f"{role_name} unexpectedly allowed on /workspace-preview"
                assert (
                    client.post(
                        "/graphify/build-jobs",
                        json={
                            "project_id": PROJECT_A,
                            "source_id": f"svc-denied-{role_name}",
                            "root_id": "primary",
                            "rel_path": "repo-alpha",
                        },
                        headers=headers,
                    ).status_code
                    == 403
                ), f"{role_name} unexpectedly allowed on POST /build-jobs"
                assert (
                    client.post(
                        f"/graphify/build-jobs/{queued_job_id}/cancel",
                        json={"reason": "should_fail"},
                        headers=headers,
                    ).status_code
                    == 403
                ), f"{role_name} unexpectedly allowed on POST /build-jobs/{{id}}/cancel"

                # 3 read-only viewer routes -> MUST be 200
                r_list = client.get(f"/graphify/build-jobs?project_id={PROJECT_A}", headers=headers)
                assert r_list.status_code == 200, f"{role_name} denied GET /build-jobs: {r_list.text}"
                assert any(j["job_id"] == done_job_id for j in r_list.json()["jobs"])

                r_get = client.get(f"/graphify/build-jobs/{done_job_id}", headers=headers)
                assert r_get.status_code == 200, f"{role_name} denied GET /build-jobs/{{id}}: {r_get.text}"

                with client.stream(
                    "GET", f"/graphify/build-jobs/{done_job_id}/stream", headers=headers
                ) as r_sse:
                    assert r_sse.status_code == 200, f"{role_name} denied GET /stream"
                    assert r_sse.headers.get("content-type", "").startswith("text/event-stream")
                    frames = _parse_sse_frames(r_sse.read().decode("utf-8"))
                    assert frames and frames[-1]["event"] == "done"

    def test_client_portal_only_403_on_all_8_routes(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        ws_root, _ = _make_sample_workspace(tmp_path)
        with make_ges_client(
            monkeypatch,
            tmp_path,
            extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
        ) as (client, _):
            tokens = _seed_all_role_tokens(client, PROJECT_A)
            client_headers = _bearer(tokens["client"])
            job_id = _insert_job_row("gbj_client_probe", project_id=PROJECT_A, status="done")

            calls = [
                ("GET", f"/graphify/workspace-roots?project_id={PROJECT_A}", None),
                ("GET", f"/graphify/workspace-browse?root_id=primary&project_id={PROJECT_A}", None),
                (
                    "POST",
                    "/graphify/workspace-preview",
                    {"root_id": "primary", "rel_path": "repo-alpha", "project_id": PROJECT_A},
                ),
                (
                    "POST",
                    "/graphify/build-jobs",
                    {
                        "project_id": PROJECT_A,
                        "source_id": "svc-client",
                        "root_id": "primary",
                        "rel_path": "repo-alpha",
                    },
                ),
                ("GET", f"/graphify/build-jobs?project_id={PROJECT_A}", None),
                ("GET", f"/graphify/build-jobs/{job_id}", None),
                ("GET", f"/graphify/build-jobs/{job_id}/stream", None),
                ("POST", f"/graphify/build-jobs/{job_id}/cancel", {"reason": "client_attempt"}),
            ]
            for method, url, payload in calls:
                resp = client.get(url, headers=client_headers) if method == "GET" else client.post(
                    url, json=payload, headers=client_headers
                )
                assert resp.status_code == 403, (
                    f"Expected 403 for portal:only client on {method} {url}, got {resp.status_code}: {resp.text}"
                )

    def test_cross_project_pm_scoped_to_proj_b_blocked_from_proj_a(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        ws_root, _ = _make_sample_workspace(tmp_path)
        with make_ges_client(
            monkeypatch,
            tmp_path,
            extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
        ) as (client, _):
            _bind_project_ws(PROJECT_A, "proj_a_ws")
            _bind_project_ws(PROJECT_B, "proj_b_ws")
            pm_b = seed_account(
                "pm_beta_only",
                password=USER_PW,
                role_preset="pm",
                allowed_projects=[PROJECT_B],
            )
            pm_b_headers = _bearer(pm_b["token"])

            proj_a_done = _insert_job_row("gbj_proj_a_done", project_id=PROJECT_A, status="done")
            proj_a_queued = _insert_job_row("gbj_proj_a_queued", project_id=PROJECT_A, status="queued")

            # Sanity: pm_b CAN access its own project proj_b
            assert (
                client.get(f"/graphify/workspace-roots?project_id={PROJECT_B}", headers=pm_b_headers).status_code
                == 200
            )
            assert (
                client.get(f"/graphify/build-jobs?project_id={PROJECT_B}", headers=pm_b_headers).status_code
                == 200
            )

            # All 8 routes targeting proj_a MUST return 403
            cross_project_calls = [
                ("GET", f"/graphify/workspace-roots?project_id={PROJECT_A}", None),
                ("GET", f"/graphify/workspace-browse?root_id=primary&project_id={PROJECT_A}", None),
                (
                    "POST",
                    "/graphify/workspace-preview",
                    {"root_id": "primary", "rel_path": "repo-alpha", "project_id": PROJECT_A},
                ),
                (
                    "POST",
                    "/graphify/build-jobs",
                    {
                        "project_id": PROJECT_A,
                        "source_id": "svc-xproj",
                        "root_id": "primary",
                        "rel_path": "repo-alpha",
                    },
                ),
                ("GET", f"/graphify/build-jobs?project_id={PROJECT_A}", None),
                ("GET", f"/graphify/build-jobs/{proj_a_done}", None),
                ("GET", f"/graphify/build-jobs/{proj_a_done}/stream", None),
                ("POST", f"/graphify/build-jobs/{proj_a_queued}/cancel", {"reason": "xproj_cancel"}),
            ]
            for method, url, payload in cross_project_calls:
                resp = client.get(url, headers=pm_b_headers) if method == "GET" else client.post(
                    url, json=payload, headers=pm_b_headers
                )
                assert resp.status_code == 403, (
                    f"Expected 403 for cross-project PM (proj_b -> proj_a) on {method} {url}, "
                    f"got {resp.status_code}: {resp.text}"
                )

    def test_developer_with_custom_graph_build_cap_still_receives_403(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """P1-1: Even if a custom DB row grants graph:build to a developer, canonical preset guard blocks (403)."""
        ws_root, _ = _make_sample_workspace(tmp_path)
        with make_ges_client(
            monkeypatch,
            tmp_path,
            extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
        ) as (client, _):
            dev = seed_account(
                "dev_custom_cap",
                password=USER_PW,
                role_preset="developer",
                allowed_projects=[PROJECT_A],
            )
            row = db.fetchone(
                "SELECT capabilities_json FROM account_persona_profiles WHERE username = ?",
                ("dev_custom_cap",),
            )
            assert row is not None
            caps = json.loads(row["capabilities_json"] or "[]")
            if "graph:build" not in caps:
                caps.append("graph:build")
            db.execute(
                "UPDATE account_persona_profiles SET capabilities_json = ? WHERE username = ?",
                (json.dumps(caps), "dev_custom_cap"),
            )
            db.commit()

            # Ensure the resolved account actually carries graph:build in capabilities
            resolved = auth_routes._resolve_token(dev["token"], touch_timestamps=False)
            assert resolved is not None
            assert resolved.get("role_preset") == "developer"
            assert "graph:build" in (resolved.get("capabilities") or [])

            headers = _bearer(dev["token"])
            queued_id = _insert_job_row(
                "gbj_dev_override_cancel",
                project_id=PROJECT_A,
                source_id="svc-override-cancel",
                status="queued",
            )

            builder_calls = [
                ("GET", f"/graphify/workspace-roots?project_id={PROJECT_A}", None),
                ("GET", f"/graphify/workspace-browse?root_id=primary&project_id={PROJECT_A}", None),
                (
                    "POST",
                    "/graphify/workspace-preview",
                    {"root_id": "primary", "rel_path": "repo-alpha", "project_id": PROJECT_A},
                ),
                (
                    "POST",
                    "/graphify/build-jobs",
                    {
                        "project_id": PROJECT_A,
                        "source_id": "svc-dev-override",
                        "root_id": "primary",
                        "rel_path": "repo-alpha",
                    },
                ),
                ("POST", f"/graphify/build-jobs/{queued_id}/cancel", {"reason": "dev_override"}),
            ]
            for method, url, payload in builder_calls:
                resp = (
                    client.get(url, headers=headers)
                    if method == "GET"
                    else client.post(url, json=payload, headers=headers)
                )
                assert resp.status_code == 403, (
                    f"Expected 403 for developer with custom graph:build cap on {method} {url}, "
                    f"got {resp.status_code}: {resp.text}"
                )

            # Read-only build job viewing remains permitted
            r_list = client.get(f"/graphify/build-jobs?project_id={PROJECT_A}", headers=headers)
            assert r_list.status_code == 200, r_list.text


# ---------------------------------------------------------------------------
# 2. Fail-Closed Workspace Root & Traversal/Symlink HTTP Mapping (INV-WF-01..04)
# ---------------------------------------------------------------------------


class TestWorkspaceGuardHttpMapping:
    def test_unconfigured_workspace_root_returns_503_on_workspace_and_build_routes(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path) as (client, _):
            pm = seed_account("pm_unconf", role_preset="pm", allowed_projects=[PROJECT_A])
            headers = _bearer(pm["token"])

            r_roots = client.get(f"/graphify/workspace-roots?project_id={PROJECT_A}", headers=headers)
            assert r_roots.status_code == 503
            assert r_roots.json()["detail"]["error"] == "workspace_root_unconfigured"

            r_browse = client.get(
                f"/graphify/workspace-browse?root_id=primary&project_id={PROJECT_A}",
                headers=headers,
            )
            assert r_browse.status_code == 503
            assert r_browse.json()["detail"]["error"] == "workspace_root_unconfigured"

            r_preview = client.post(
                "/graphify/workspace-preview",
                json={"root_id": "primary", "rel_path": "", "project_id": PROJECT_A},
                headers=headers,
            )
            assert r_preview.status_code == 503
            assert r_preview.json()["detail"]["error"] == "workspace_root_unconfigured"

            r_build = client.post(
                "/graphify/build-jobs",
                json={
                    "project_id": PROJECT_A,
                    "source_id": "svc-unconf",
                    "root_id": "primary",
                    "rel_path": "",
                },
                headers=headers,
            )
            assert r_build.status_code == 503
            assert r_build.json()["detail"]["error"] == "workspace_root_unconfigured"

    def test_traversal_nul_byte_400_and_symlink_escape_403(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        ws_root, _ = _make_sample_workspace(tmp_path)
        with make_ges_client(
            monkeypatch,
            tmp_path,
            extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
        ) as (client, _):
            _bind_project_ws(PROJECT_A, "proj_a_ws")
            pm = seed_account("pm_guard", role_preset="pm", allowed_projects=[PROJECT_A])
            headers = _bearer(pm["token"])
            admin_tok = rotate_admin_token(client, "pb_tok_admin")
            admin_headers = _bearer(admin_tok)

            # Non-admin traversal -> 403 path_outside_root (INV-JAIL-03); admin traversal -> 400 invalid_path
            for bad_path in ("../outside_secret", "repo-alpha/../../outside_secret"):
                r_prev = client.post(
                    "/graphify/workspace-preview",
                    json={"root_id": "project", "rel_path": bad_path, "project_id": PROJECT_A},
                    headers=headers,
                )
                assert r_prev.status_code == 403, f"preview {bad_path!r}: {r_prev.status_code} {r_prev.text}"
                assert r_prev.json()["detail"]["error"] == "path_outside_root"

                r_bld = client.post(
                    "/graphify/build-jobs",
                    json={
                        "project_id": PROJECT_A,
                        "source_id": "svc-bad",
                        "root_id": "project",
                        "rel_path": bad_path,
                    },
                    headers=headers,
                )
                assert r_bld.status_code == 403, f"build {bad_path!r}: {r_bld.status_code} {r_bld.text}"
                assert r_bld.json()["detail"]["error"] == "path_outside_root"

                r_adm_prev = client.post(
                    "/graphify/workspace-preview",
                    json={"root_id": "primary", "rel_path": bad_path, "project_id": PROJECT_A},
                    headers=admin_headers,
                )
                assert r_adm_prev.status_code == 400, f"admin preview {bad_path!r}: {r_adm_prev.text}"
                assert r_adm_prev.json()["detail"]["error"] == "invalid_path"

            # NUL byte via POST endpoints -> 400 invalid_path
            r_prev_nul = client.post(
                "/graphify/workspace-preview",
                json={"root_id": "project", "rel_path": "repo-alpha\x00evil", "project_id": PROJECT_A},
                headers=headers,
            )
            assert r_prev_nul.status_code == 400, r_prev_nul.text
            assert r_prev_nul.json()["detail"]["error"] == "invalid_path"

            r_bld_nul = client.post(
                "/graphify/build-jobs",
                json={
                    "project_id": PROJECT_A,
                    "source_id": "svc-bad",
                    "root_id": "project",
                    "rel_path": "repo-alpha\x00evil",
                },
                headers=headers,
            )
            assert r_bld_nul.status_code == 400, r_bld_nul.text
            assert r_bld_nul.json()["detail"]["error"] == "invalid_path"

            # Traversal & URL-encoded NUL byte via GET /workspace-browse
            for bad_qs in ("../outside_secret", "repo-alpha/../../outside_secret"):
                r_br = client.get(
                    f"/graphify/workspace-browse?root_id=project&rel_path={bad_qs}&project_id={PROJECT_A}",
                    headers=headers,
                )
                assert r_br.status_code == 403, f"browse {bad_qs!r}: {r_br.status_code} {r_br.text}"
                assert r_br.json()["detail"]["error"] == "path_outside_root"

            r_br_nul = client.get(
                f"/graphify/workspace-browse?root_id=project&rel_path=repo-alpha%00evil&project_id={PROJECT_A}",
                headers=headers,
            )
            assert r_br_nul.status_code == 400, r_br_nul.text
            assert r_br_nul.json()["detail"]["error"] == "invalid_path"

            # Symlink escape directory -> 403 symlink_escape_blocked on all 3 endpoints
            r_br_sym = client.get(
                f"/graphify/workspace-browse?root_id=project&rel_path=escape_dir&project_id={PROJECT_A}",
                headers=headers,
            )
            assert r_br_sym.status_code == 403, r_br_sym.text
            assert r_br_sym.json()["detail"]["error"] == "symlink_escape_blocked"

            r_prev_sym = client.post(
                "/graphify/workspace-preview",
                json={"root_id": "project", "rel_path": "escape_dir", "project_id": PROJECT_A},
                headers=headers,
            )
            assert r_prev_sym.status_code == 403, r_prev_sym.text
            assert r_prev_sym.json()["detail"]["error"] == "symlink_escape_blocked"

            r_bld_sym = client.post(
                "/graphify/build-jobs",
                json={
                    "project_id": PROJECT_A,
                    "source_id": "svc-sym",
                    "root_id": "project",
                    "rel_path": "escape_dir",
                },
                headers=headers,
            )
            assert r_bld_sym.status_code == 403, r_bld_sym.text
            assert r_bld_sym.json()["detail"]["error"] == "symlink_escape_blocked"

    def test_workspace_endpoints_never_leak_raw_host_paths(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        ws_root, _ = _make_sample_workspace(tmp_path)
        with make_ges_client(
            monkeypatch,
            tmp_path,
            extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
        ) as (client, _):
            _bind_project_ws(PROJECT_A, "proj_a_ws")
            pm = seed_account("pm_noleak", role_preset="pm", allowed_projects=[PROJECT_A])
            headers = _bearer(pm["token"])

            raw_tmp_str = str(tmp_path)
            raw_root_str = str(ws_root)

            r_roots = client.get(f"/graphify/workspace-roots?project_id={PROJECT_A}", headers=headers)
            assert r_roots.status_code == 200
            assert raw_tmp_str not in r_roots.text
            assert raw_root_str not in r_roots.text
            roots = r_roots.json()["roots"]
            assert len(roots) == 1
            assert set(roots[0].keys()) == {"root_id", "label", "is_primary", "available"}
            assert roots[0]["root_id"] == "project"

            r_browse = client.get(
                f"/graphify/workspace-browse?root_id=project&project_id={PROJECT_A}",
                headers=headers,
            )
            assert r_browse.status_code == 200
            assert raw_tmp_str not in r_browse.text
            assert raw_root_str not in r_browse.text
            # Symlink escape_dir must not even be listed
            assert "escape_dir" not in [e["name"] for e in r_browse.json()["entries"]]

            r_prev = client.post(
                "/graphify/workspace-preview",
                json={"root_id": "project", "rel_path": "repo-alpha", "project_id": PROJECT_A},
                headers=headers,
            )
            assert r_prev.status_code == 200
            assert raw_tmp_str not in r_prev.text
            assert raw_root_str not in r_prev.text


# ---------------------------------------------------------------------------
# 3. End-to-End 5-Phase Async Build + SSE Streaming + Replay + DLP
# ---------------------------------------------------------------------------


class TestEndToEndAsyncBuildSseReplayAndDlp:
    @pytest.mark.parametrize(
        "qs_param",
        [
            "token=pb_tok_forbidden_query",
            "access_token=pb_sess_forbidden_query",
            "api_key=pb_pat_forbidden_query",
        ],
    )
    def test_stream_rejects_query_tokens_400_query_token_forbidden(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        qs_param: str,
    ) -> None:
        ws_root, _ = _make_sample_workspace(tmp_path)
        with make_ges_client(
            monkeypatch,
            tmp_path,
            extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
        ) as (client, _):
            pm = seed_account("pm_qtok", role_preset="pm", allowed_projects=[PROJECT_A])
            job_id = _insert_job_row("gbj_qtok_probe", project_id=PROJECT_A, status="done")

            # Rejected even without Authorization header
            r_no_hdr = client.get(f"/graphify/build-jobs/{job_id}/stream?{qs_param}")
            assert r_no_hdr.status_code == 400, r_no_hdr.text
            assert r_no_hdr.json()["detail"]["error"] == "query_token_forbidden"

            # Rejected even WITH a valid Authorization header
            r_with_hdr = client.get(
                f"/graphify/build-jobs/{job_id}/stream?{qs_param}",
                headers=_bearer(pm["token"]),
            )
            assert r_with_hdr.status_code == 400, r_with_hdr.text
            assert r_with_hdr.json()["detail"]["error"] == "query_token_forbidden"

    def test_full_5_phase_build_sse_stream_last_event_id_replay_and_doc_split(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        ws_root, _ = _make_sample_workspace(tmp_path)
        with make_ges_client(
            monkeypatch,
            tmp_path,
            extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
        ) as (client, _):
            _bind_project_ws(PROJECT_A, "proj_a_ws")
            pm = seed_account("pm_e2e", role_preset="pm", allowed_projects=[PROJECT_A])
            headers = _bearer(pm["token"])

            r_submit = client.post(
                "/graphify/build-jobs",
                json={
                    "project_id": PROJECT_A,
                    "source_id": "svc-alpha",
                    "root_id": "project",
                    "rel_path": "repo-alpha",
                    "branch": "main",
                    "mode": "full",
                    "auto_split_docs": True,
                    "auto_link_sources": True,
                },
                headers=headers,
            )
            assert r_submit.status_code == 202, r_submit.text
            submitted = r_submit.json()
            job_id = submitted["job_id"]
            assert job_id.startswith("gbj_")
            assert submitted["stream_url"] == f"/graphify/build-jobs/{job_id}/stream"

            # Consume full SSE stream via Authorization header
            with client.stream("GET", f"/graphify/build-jobs/{job_id}/stream", headers=headers) as r_sse:
                assert r_sse.status_code == 200
                assert r_sse.headers.get("content-type", "").lower().startswith("text/event-stream")
                assert r_sse.headers.get("x-accel-buffering") == "no"
                assert r_sse.headers.get("cache-control") == "no-cache"
                raw_stream = r_sse.read().decode("utf-8")

            # Host absolute path must never appear in SSE payload
            assert str(tmp_path) not in raw_stream
            assert str(ws_root) not in raw_stream

            frames = _parse_sse_frames(raw_stream)
            assert len(frames) >= 6, f"Expected full 5-phase SSE stream, got {len(frames)} frames"

            # Strictly monotonic integer sequence IDs
            seq_ids = [f["id"] for f in frames]
            assert all(isinstance(s, int) and s >= 1 for s in seq_ids)
            assert seq_ids == sorted(seq_ids) and len(set(seq_ids)) == len(seq_ids)

            event_types = {f["event"] for f in frames}
            for required_evt in ("phase", "progress", "log", "graph_preview", "done"):
                assert required_evt in event_types, f"Missing SSE event type {required_evt!r} in {event_types}"
            assert frames[-1]["event"] == "done"

            phases_seen = [f["data"].get("phase") for f in frames if f["event"] == "phase"]
            for expected_phase in ("scanning", "extracting_ast", "splitting_docs", "persisting", "done"):
                assert expected_phase in phases_seen, f"Missing phase {expected_phase!r} in {phases_seen}"

            # Validate graph_preview bounds (<= 350 nodes, <= 500 edges)
            previews = [f["data"] for f in frames if f["event"] == "graph_preview"]
            assert previews, "Expected at least one graph_preview SSE event"
            for snap in previews:
                assert len(snap["nodes"]) <= 350
                assert len(snap["edges"]) <= 500
                assert snap["shown_nodes"] == len(snap["nodes"])
                assert snap["shown_edges"] == len(snap["edges"])

            done_data = frames[-1]["data"]
            assert done_data["status"] == "done"
            assert done_data["nodes_count"] > 0
            assert done_data["docs_split_count"] >= 2
            assert done_data["docs_ingested_count"] >= 2
            assert done_data["skipped_sensitive"] >= 1
            assert done_data["skipped_symlinks"] >= 1

            # Verify persisted GET /build-jobs/{job_id} matches
            r_job = client.get(f"/graphify/build-jobs/{job_id}", headers=headers)
            assert r_job.status_code == 200
            job_meta = r_job.json()
            assert job_meta["status"] == "done"
            assert job_meta["progress_pct"] == 100
            assert job_meta["docs_split_count"] >= 2
            assert job_meta["docs_ingested_count"] >= 2
            assert isinstance(job_meta["preview_snapshot"], dict)
            assert str(tmp_path) not in r_job.text

            # Last-Event-ID replay returns strictly seq > last_event_id
            mid_seq = seq_ids[len(seq_ids) // 2]
            replay_headers = {**headers, "Last-Event-ID": str(mid_seq)}
            with client.stream(
                "GET", f"/graphify/build-jobs/{job_id}/stream", headers=replay_headers
            ) as r_replay:
                assert r_replay.status_code == 200
                replay_frames = _parse_sse_frames(r_replay.read().decode("utf-8"))

            replay_ids = [f["id"] for f in replay_frames]
            assert replay_frames, "Expected tail events after mid Last-Event-ID"
            assert all(s > mid_seq for s in replay_ids)
            assert replay_ids == [s for s in seq_ids if s > mid_seq]
            assert replay_frames[-1]["event"] == "done"

            # Replaying from the final done seq yields 0 duplicate frames and closes cleanly
            tail_headers = {**headers, "Last-Event-ID": str(seq_ids[-1])}
            with client.stream(
                "GET", f"/graphify/build-jobs/{job_id}/stream", headers=tail_headers
            ) as r_tail:
                assert r_tail.status_code == 200
                tail_frames = _parse_sse_frames(r_tail.read().decode("utf-8"))
            assert tail_frames == []

    def test_preview_snapshot_enforces_hard_350_node_and_500_edge_caps(self) -> None:
        nodes = [
            {
                "id": f"n_{i}",
                "label": f"Service{i}",
                "kind": "service" if i < 200 else "function",
                "source_file": f"src/mod_{i}.py",
            }
            for i in range(500)
        ]
        edges = [
            {
                "id": f"e_{i}",
                "source": f"n_{i % 200}",
                "target": f"n_{(i + 1 + (i // 200)) % 200}",
                "relation": "calls",
            }
            for i in range(800)
        ]
        snap = build_preview_snapshot(
            nodes,
            edges,
            max_nodes=999,
            max_edges=999,
            job_id="gbj_cap_test",
            source_id="svc-big",
            is_partial=True,
        )
        assert snap["total_nodes"] == 500
        assert snap["total_edges"] == 800
        assert len(snap["nodes"]) == 350
        assert snap["shown_nodes"] == 350
        assert len(snap["edges"]) == 500
        assert snap["shown_edges"] == 500

    def test_dlp_masks_secrets_and_host_paths_in_logs_and_sse_payloads(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        ws_root, _ = _make_sample_workspace(tmp_path)
        sk_secret = "sk-proj-AbCdEf1234567890GhIjKlMnOpQrStUv"
        qk_secret = "qk-9X8y7Z6w5V4u3T2s1R0qPoNmLkJiHg"
        pb_secret = "pb_tok_SecretLeakTest987654321"

        # Add a repo containing a secret-looking filename + fail a doc ingestion with secrets & host path
        secret_repo = ws_root / "proj_a_ws" / "repo-dlp"
        _write_text(
            secret_repo / f"client-{sk_secret}.py",
            "def ping():\n    return 'pong'\n",
        )
        _write_text(
            secret_repo / "docs" / "trigger_err.md",
            "# Trigger doc warning\n",
        )

        async def _failing_doc_ingest(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError(
                f"Failed reading {ws_root}/proj_a_ws/repo-dlp/docs/trigger_err.md with "
                f"key {sk_secret} api_key={qk_secret} token={pb_secret}"
            )

        monkeypatch.setattr(build_runner_mod, "ingest_document_versioned", _failing_doc_ingest)

        with make_ges_client(
            monkeypatch,
            tmp_path,
            extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
        ) as (client, _):
            _bind_project_ws(PROJECT_A, "proj_a_ws")
            pm = seed_account("pm_dlp", role_preset="pm", allowed_projects=[PROJECT_A])
            headers = _bearer(pm["token"])

            r_sub = client.post(
                "/graphify/build-jobs",
                json={
                    "project_id": PROJECT_A,
                    "source_id": "svc-dlp",
                    "root_id": "project",
                    "rel_path": "repo-dlp",
                    "auto_split_docs": True,
                    "auto_link_sources": False,
                },
                headers=headers,
            )
            assert r_sub.status_code == 202, r_sub.text
            job_id = r_sub.json()["job_id"]

            with client.stream("GET", f"/graphify/build-jobs/{job_id}/stream", headers=headers) as r_sse:
                assert r_sse.status_code == 200
                raw_sse = r_sse.read().decode("utf-8")

            r_meta = client.get(f"/graphify/build-jobs/{job_id}", headers=headers)
            assert r_meta.status_code == 200
            raw_meta = r_meta.text

            for raw_payload in (raw_sse, raw_meta):
                assert sk_secret not in raw_payload
                assert qk_secret not in raw_payload
                assert pb_secret not in raw_payload
                assert str(tmp_path) not in raw_payload
                assert str(ws_root) not in raw_payload

            # Confirm the warning log was emitted and masked (not silently omitted)
            frames = _parse_sse_frames(raw_sse)
            warn_logs = [
                f["data"].get("message", "")
                for f in frames
                if f["event"] == "log" and f["data"].get("level") == "warning"
            ]
            assert any("<workspace>" in msg for msg in warn_logs), f"Expected <workspace> redaction in {warn_logs}"
            assert any("REDACTED" in msg or "***" in msg for msg in warn_logs), (
                f"Expected DLP redaction marker in {warn_logs}"
            )


# ---------------------------------------------------------------------------
# 4. Concurrency, Duplicate Lock (409), Batch (1..20), Cancel & Crash Recovery
# ---------------------------------------------------------------------------


class TestConcurrencyLockBatchCancelAndRecovery:
    def test_duplicate_active_build_lock_returns_409_with_active_job_id(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        ws_root, _ = _make_sample_workspace(tmp_path)
        entered = threading.Event()
        release = threading.Event()
        orig_collect = build_runner_mod.collect_safe_files

        def _gated_collect(root_id: str, rel_path: str, *args: Any, **kwargs: Any) -> Dict[str, Any]:
            if rel_path.endswith("repo-alpha"):
                entered.set()
                release.wait(timeout=10.0)
            return orig_collect(root_id, rel_path, *args, **kwargs)

        monkeypatch.setattr(build_runner_mod, "collect_safe_files", _gated_collect)

        with make_ges_client(
            monkeypatch,
            tmp_path,
            extra_env={
                "PB_PROJECT_WORKSPACE_ROOT": str(ws_root),
                "PB_MAX_CONCURRENT_GRAPH_BUILDS": "2",
            },
        ) as (client, _):
            _bind_project_ws(PROJECT_A, "proj_a_ws")
            pm = seed_account("pm_lock", role_preset="pm", allowed_projects=[PROJECT_A])
            headers = _bearer(pm["token"])

            try:
                r1 = client.post(
                    "/graphify/build-jobs",
                    json={
                        "project_id": PROJECT_A,
                        "source_id": "svc-lock",
                        "branch": "main",
                        "root_id": "project",
                        "rel_path": "repo-alpha",
                        "auto_split_docs": False,
                        "auto_link_sources": False,
                    },
                    headers=headers,
                )
                assert r1.status_code == 202, r1.text
                job1_id = r1.json()["job_id"]
                assert entered.wait(timeout=5.0), "Job 1 did not enter scanning phase in time"

                # Duplicate (project_id, source_id, branch) -> 409 with active_job_id
                r_dup = client.post(
                    "/graphify/build-jobs",
                    json={
                        "project_id": PROJECT_A,
                        "source_id": "svc-lock",
                        "branch": "main",
                        "root_id": "project",
                        "rel_path": "repo-alpha",
                    },
                    headers=headers,
                )
                assert r_dup.status_code == 409, r_dup.text
                detail = r_dup.json()["detail"]
                assert detail["error"] == "build_lock_conflict"
                assert detail["active_job_id"] == job1_id

                # Different branch on same source_id is NOT locked -> 202
                r_other_branch = client.post(
                    "/graphify/build-jobs",
                    json={
                        "project_id": PROJECT_A,
                        "source_id": "svc-lock",
                        "branch": "develop",
                        "root_id": "project",
                        "rel_path": "repo-beta",
                        "auto_split_docs": False,
                        "auto_link_sources": False,
                    },
                    headers=headers,
                )
                assert r_other_branch.status_code == 202, r_other_branch.text
                other_job_id = r_other_branch.json()["job_id"]
            finally:
                release.set()

            assert _wait_job_terminal(client, job1_id, headers)["status"] == "done"
            assert _wait_job_terminal(client, other_job_id, headers)["status"] == "done"

            # After job 1 finishes, the lock is released and a new build succeeds (202)
            r_after = client.post(
                "/graphify/build-jobs",
                json={
                    "project_id": PROJECT_A,
                    "source_id": "svc-lock",
                    "branch": "main",
                    "root_id": "project",
                    "rel_path": "repo-beta",
                    "auto_split_docs": False,
                    "auto_link_sources": False,
                },
                headers=headers,
            )
            assert r_after.status_code == 202, r_after.text
            assert _wait_job_terminal(client, r_after.json()["job_id"], headers)["status"] == "done"

    def test_batch_submission_validation_and_shared_batch_group_id(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        ws_root, _ = _make_sample_workspace(tmp_path)
        with make_ges_client(
            monkeypatch,
            tmp_path,
            extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
        ) as (client, _):
            _bind_project_ws(PROJECT_A, "proj_a_ws")
            pm = seed_account("pm_batch", role_preset="pm", allowed_projects=[PROJECT_A])
            headers = _bearer(pm["token"])

            # Empty batch -> 400
            r_empty = client.post(
                "/graphify/build-jobs",
                json={"project_id": PROJECT_A, "items": []},
                headers=headers,
            )
            assert r_empty.status_code in (400, 422), r_empty.text

            # > 20 items -> 400 invalid_batch_size
            too_many = [
                {
                    "source_id": f"svc-{i}",
                    "root_id": "project",
                    "rel_path": "repo-alpha",
                }
                for i in range(21)
            ]
            r_over = client.post(
                "/graphify/build-jobs",
                json={"project_id": PROJECT_A, "items": too_many},
                headers=headers,
            )
            assert r_over.status_code in (400, 422), r_over.text
            if r_over.status_code == 400:
                assert r_over.json()["detail"]["error"] == "invalid_batch_size"

            # Valid batch of 2 repos -> 202 with shared batch_group_id
            r_batch = client.post(
                "/graphify/build-jobs",
                json={
                    "project_id": PROJECT_A,
                    "items": [
                        {
                            "source_id": "svc-alpha",
                            "root_id": "project",
                            "rel_path": "repo-alpha",
                            "branch": "main",
                            "auto_split_docs": False,
                            "auto_link_sources": False,
                        },
                        {
                            "source_id": "svc-beta",
                            "root_id": "project",
                            "rel_path": "repo-beta",
                            "branch": "develop",
                            "auto_split_docs": False,
                            "auto_link_sources": False,
                        },
                    ],
                },
                headers=headers,
            )
            assert r_batch.status_code == 202, r_batch.text
            batch_body = r_batch.json()
            group_id = batch_body["batch_group_id"]
            assert isinstance(group_id, str) and group_id.startswith("gbg_")
            assert len(batch_body["jobs"]) == 2
            assert batch_body["rejected"] == []
            assert all(j["batch_group_id"] == group_id for j in batch_body["jobs"])

            for job in batch_body["jobs"]:
                final = _wait_job_terminal(client, job["job_id"], headers)
                assert final["status"] == "done"
                assert final["batch_group_id"] == group_id

    def test_cancel_running_and_queued_jobs_and_409_when_terminal(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        ws_root, _ = _make_sample_workspace(tmp_path)
        entered = threading.Event()
        release = threading.Event()
        orig_collect = build_runner_mod.collect_safe_files

        def _gated_collect(root_id: str, rel_path: str, *args: Any, **kwargs: Any) -> Dict[str, Any]:
            entered.set()
            release.wait(timeout=10.0)
            return orig_collect(root_id, rel_path, *args, **kwargs)

        monkeypatch.setattr(build_runner_mod, "collect_safe_files", _gated_collect)

        with make_ges_client(
            monkeypatch,
            tmp_path,
            extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
        ) as (client, _):
            _bind_project_ws(PROJECT_A, "proj_a_ws")
            pm = seed_account("pm_cancel", role_preset="pm", allowed_projects=[PROJECT_A])
            headers = _bearer(pm["token"])

            # 1. Cancel a running job cooperatively
            try:
                r_sub = client.post(
                    "/graphify/build-jobs",
                    json={
                        "project_id": PROJECT_A,
                        "source_id": "svc-cancel-run",
                        "root_id": "project",
                        "rel_path": "repo-alpha",
                        "auto_split_docs": False,
                        "auto_link_sources": False,
                    },
                    headers=headers,
                )
                assert r_sub.status_code == 202, r_sub.text
                run_job_id = r_sub.json()["job_id"]
                assert entered.wait(timeout=5.0), "Running job did not reach gated scan"

                r_cancel = client.post(
                    f"/graphify/build-jobs/{run_job_id}/cancel",
                    json={"reason": "operator_cancelled"},
                    headers=headers,
                )
                assert r_cancel.status_code == 200, r_cancel.text
                assert r_cancel.json()["status"] in ("cancelling", "cancelled")
            finally:
                release.set()

            final_cancelled = _wait_job_terminal(client, run_job_id, headers)
            assert final_cancelled["status"] == "cancelled"
            assert final_cancelled["error_code"] == "cancelled"

            # Cancelling again once terminal -> 409
            r_again = client.post(
                f"/graphify/build-jobs/{run_job_id}/cancel",
                json={"reason": "duplicate_cancel"},
                headers=headers,
            )
            assert r_again.status_code == 409, r_again.text
            assert r_again.json()["detail"]["error"] == "build_job_already_terminal"

            # 2. Cancel a queued job immediately -> 200 cancelled, then 409 on retry
            queued_id = _insert_job_row(
                "gbj_queued_cancel",
                project_id=PROJECT_A,
                source_id="svc-queued",
                status="queued",
            )
            r_q_cancel = client.post(
                f"/graphify/build-jobs/{queued_id}/cancel",
                json={"reason": "abort_queued"},
                headers=headers,
            )
            assert r_q_cancel.status_code == 200, r_q_cancel.text
            assert r_q_cancel.json()["status"] == "cancelled"

            r_q_again = client.post(
                f"/graphify/build-jobs/{queued_id}/cancel",
                json={"reason": "abort_again"},
                headers=headers,
            )
            assert r_q_again.status_code == 409, r_q_again.text

    def test_recover_stale_build_jobs_direct_and_on_lifespan_startup(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        make_ges_env(monkeypatch, tmp_path)

        q_id = _insert_job_row("gbj_stale_queued", project_id=PROJECT_A, status="queued")
        r_id = _insert_job_row("gbj_stale_running", project_id=PROJECT_A, status="running")
        c_id = _insert_job_row("gbj_stale_cancelling", project_id=PROJECT_A, status="cancelling")
        d_id = _insert_job_row("gbj_already_done", project_id=PROJECT_A, status="done")

        runner = get_build_runner()
        recovered = runner.recover_stale_build_jobs()
        assert recovered == 3

        for stale_id in (q_id, r_id, c_id):
            row = runner.get_job(stale_id)
            assert row is not None
            assert row["status"] == "failed"
            assert row["phase"] == "failed"
            assert row["error_code"] == "server_restarted"
            assert row["error_detail"] == "interrupted_by_server_restart"
            assert row["finished_at"] is not None

        done_row = runner.get_job(d_id)
        assert done_row is not None
        assert done_row["status"] == "done"
        assert done_row["error_code"] is None

        # Verify lifespan startup also invokes recover_stale_build_jobs automatically
        boot_stale_id = _insert_job_row("gbj_lifespan_stale", project_id=PROJECT_A, status="running")
        app = create_app()
        with TestClient(app) as client:
            r_health = client.get("/health")
            assert r_health.status_code == 200
        recovered_row = get_build_runner().get_job(boot_stale_id)
        assert recovered_row is not None
        assert recovered_row["status"] == "failed"
        assert recovered_row["error_detail"] == "interrupted_by_server_restart"


# ---------------------------------------------------------------------------
# 5. Air-Gap CSP & Zero-CDN Check (INV-WF-11)
# ---------------------------------------------------------------------------


class TestAirGapCspAndZeroCdn:
    def test_csp_header_has_no_unpkg_and_no_external_script_cdn(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path) as (client, _):
            for path in ("/", "/health", "/login"):
                resp = client.get(path, follow_redirects=False)
                assert resp.status_code in (200, 307), f"Unexpected status on {path}: {resp.status_code}"
                csp = resp.headers.get("content-security-policy", "")
                assert csp, f"Missing Content-Security-Policy header on {path}"
                assert "unpkg.com" not in csp.lower(), f"unpkg.com found in CSP on {path}: {csp}"
                assert "cdn.jsdelivr.net" not in csp.lower(), f"jsdelivr CDN found in CSP on {path}: {csp}"

                directives = {
                    part.strip().split(" ", 1)[0].lower(): part.strip()
                    for part in csp.split(";")
                    if part.strip()
                }
                script_src = directives.get("script-src", "")
                assert "'self'" in script_src
                assert "http://" not in script_src and "https://" not in script_src, (
                    f"External script CDN allowed in script-src: {script_src}"
                )

            # SPA HTML must not load vis-network from unpkg.com
            r_login = client.get("/login")
            assert r_login.status_code == 200
            assert "unpkg.com" not in r_login.text.lower()
            assert "/static/vendor/vis-network.min.js" in r_login.text

    def test_vendored_vis_network_served_locally_200(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path) as (client, _):
            resp = client.get("/static/vendor/vis-network.min.js")
            assert resp.status_code == 200, f"Expected 200 for local vis-network bundle, got {resp.status_code}"
            assert len(resp.content) > 10_000, "Local vis-network bundle appears truncated or empty"
            body_head = resp.content[:4096].decode("utf-8", errors="ignore")
            assert "vis-network" in body_head.lower() or "vis" in body_head
