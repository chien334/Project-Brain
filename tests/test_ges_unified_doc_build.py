"""Comprehensive tests for Saved Build Bindings & Unified 5-Phase Live SSE
Document Build (`INV-BLD-01..04`).

Strictly uses generic identifiers only:
`parent-program`, `child-alpha`, `child-beta`, `web-fe`, `api-be`.
All tests run in isolated SQLite Master/Project DBs and temporary directories.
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
from projectbrain.graphify_engine import doc_build_runner as doc_build_runner_mod
from projectbrain.graphify_engine.doc_taxonomy import FIXED_ROOT_FOLDER_IDS
from projectbrain.server.api import create_app

from ges_helpers import make_ges_client, make_ges_env, rotate_admin_token, seed_account

PARENT_PROGRAM = "parent-program"
CHILD_ALPHA = "child-alpha"
USER_PW = "DocBuild!1234"


@pytest.fixture(autouse=True)
def _isolate_build_runners(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PB_PROJECT_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("PB_EXTRA_WORKSPACE_ROOTS", raising=False)
    monkeypatch.delenv("PB_MAX_CONCURRENT_DOC_BUILDS", raising=False)
    monkeypatch.setenv("PB_GRAPH_BACKEND", "sqlite")
    monkeypatch.setattr(build_runner_mod, "_DEFAULT_RUNNER", None)
    monkeypatch.setattr(doc_build_runner_mod, "_DEFAULT_RUNNER", None)
    yield
    monkeypatch.setattr(build_runner_mod, "_DEFAULT_RUNNER", None)
    monkeypatch.setattr(doc_build_runner_mod, "_DEFAULT_RUNNER", None)


def _bearer(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _error_code(resp) -> str:
    body = resp.json()
    detail = body.get("detail")
    if isinstance(detail, dict):
        return str(detail.get("error") or "")
    return str(detail or "")


def _write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _parse_sse_frames(raw_text: str) -> List[Dict[str, Any]]:
    frames: List[Dict[str, Any]] = []
    normalized = raw_text.replace("\r\n", "\n")
    for block in normalized.split("\n\n"):
        lines = [ln for ln in block.split("\n") if ln.strip()]
        if not lines or all(ln.startswith(":") for ln in lines):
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
        parsed = json.loads(raw_data) if raw_data else {}
        frames.append({"id": evt_id, "event": evt_name, "data": parsed, "raw_data": raw_data})
    return frames


def _wait_terminal(
    client: TestClient,
    url: str,
    headers: Dict[str, str],
    *,
    timeout: float = 20.0,
) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: Dict[str, Any] = {}
    while time.monotonic() < deadline:
        r = client.get(url, headers=headers)
        assert r.status_code == 200, f"GET {url} failed: {r.status_code} {r.text}"
        last = r.json()
        if last.get("status") in ("done", "failed", "cancelled"):
            return last
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for terminal state at {url}: {last!r}")


def _setup_bound_alpha(
    client: TestClient,
    admin_hdr: Dict[str, str],
    ws_root: Path,
) -> Tuple[Path, Path, Path]:
    outside_dir = ws_root.parent / "outside_doc_build"
    outside_dir.mkdir(parents=True, exist_ok=True)
    outside_md = _write_text(outside_dir / "escape.md", "# Escape\nOutside workspace.\n")

    src_dir = ws_root / PARENT_PROGRAM / CHILD_ALPHA / "source"
    docs_dir = ws_root / PARENT_PROGRAM / CHILD_ALPHA / "document"

    _write_text(src_dir / "web-fe" / "client.ts", "export function fetchOrders() { return []; }\n")
    _write_text(src_dir / "api-be" / "server.py", "def list_orders():\n    return []\n")

    _write_text(docs_dir / "01-requirements" / "brd_orders.md", "# Orders BRD\nInitial requirements.\n")
    _write_text(docs_dir / "03-architecture" / "adr_001.md", "# ADR 001\nDual dialect SQLite/PG.\n")
    _write_text(docs_dir / ".env", "API_KEY=should_be_skipped\n")
    (docs_dir / "link_escape.md").symlink_to(outside_md)

    r_cr = client.post(
        "/master/projects",
        json={"project_id": CHILD_ALPHA, "name": CHILD_ALPHA, "root_branch": "main"},
        headers=admin_hdr,
    )
    assert r_cr.status_code == 200, r_cr.text
    r_bind = client.patch(
        f"/master/projects/{CHILD_ALPHA}",
        json={
            "parent_program": PARENT_PROGRAM,
            "workspace_root_id": "primary",
            "workspace_rel_path": f"{PARENT_PROGRAM}/{CHILD_ALPHA}",
            "source_rel_path": f"{PARENT_PROGRAM}/{CHILD_ALPHA}/source",
            "docs_rel_path": f"{PARENT_PROGRAM}/{CHILD_ALPHA}/document",
            "strict_fixed_doc_folders": True,
            "sync_uploads_to_disk": True,
        },
        headers=admin_hdr,
    )
    assert r_bind.status_code == 200, r_bind.text
    return src_dir, docs_dir, outside_dir


# ---------------------------------------------------------------------------
# 1. INV-BLD-01: Persistent master_project_sources build bindings
# ---------------------------------------------------------------------------


def test_inv_bld_01_graph_build_persists_saved_source_bindings_and_redacts_non_admin(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / "ws_bld_01"
    ws_root.mkdir(parents=True, exist_ok=True)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _setup_bound_alpha(client, admin_hdr, ws_root)

        pm = seed_account("pm_bld_01", password=USER_PW, role_preset="pm", allowed_projects=[CHILD_ALPHA])
        pm_hdr = _bearer(pm["token"])

        r_sub = client.post(
            "/graphify/build-jobs",
            json={
                "project_id": CHILD_ALPHA,
                "source_id": "web-fe",
                "root_id": "project",
                "rel_path": "web-fe",
                "branch": "main",
                "mode": "delta",
                "auto_split_docs": True,
                "auto_link_sources": True,
            },
            headers=pm_hdr,
        )
        assert r_sub.status_code == 202, r_sub.text
        job_id = r_sub.json()["job_id"]
        done = _wait_terminal(client, f"/graphify/build-jobs/{job_id}", pm_hdr)
        assert done["status"] == "done"

        # Admin sees canonical root-relative workspace_rel_path + persisted flags & timestamps
        r_admin_src = client.get(f"/master/sources?project_id={CHILD_ALPHA}", headers=admin_hdr)
        assert r_admin_src.status_code == 200, r_admin_src.text
        admin_item = next(s for s in r_admin_src.json()["sources"] if s["source_id"] == "web-fe")
        assert admin_item["workspace_root_id"] == "primary"
        assert admin_item["workspace_rel_path"] == f"{PARENT_PROGRAM}/{CHILD_ALPHA}/source/web-fe"
        assert admin_item["default_mode"] == "delta"
        assert int(admin_item["auto_split_docs"]) == 1
        assert int(admin_item["auto_link_sources"]) == 1
        assert admin_item["last_job_id"] == job_id
        assert admin_item["last_built_at"] is not None

        # Non-admin sees prefix-redacted jailed path
        r_pm_src = client.get(f"/master/sources?project_id={CHILD_ALPHA}", headers=pm_hdr)
        assert r_pm_src.status_code == 200, r_pm_src.text
        assert PARENT_PROGRAM not in r_pm_src.text
        assert str(ws_root) not in r_pm_src.text
        pm_item = next(s for s in r_pm_src.json()["sources"] if s["source_id"] == "web-fe")
        assert pm_item["workspace_root_id"] == "project"
        assert pm_item["workspace_rel_path"] == "web-fe"
        assert pm_item["last_job_id"] == job_id


# ---------------------------------------------------------------------------
# 2. INV-BLD-02 & INV-BLD-04: Saved Doc Build Targets CRUD & 11-Folder Dry-Run
# ---------------------------------------------------------------------------


def test_inv_bld_02_04_doc_build_targets_crud_and_11_folder_dry_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / "ws_bld_02"
    ws_root.mkdir(parents=True, exist_ok=True)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _setup_bound_alpha(client, admin_hdr, ws_root)

        ba = seed_account("ba_bld_02", password=USER_PW, role_preset="ba", allowed_projects=[CHILD_ALPHA])
        ba_hdr = _bearer(ba["token"])

        # POST create target
        r_cr = client.post(
            "/sources/doc-build/targets",
            json={
                "project_id": CHILD_ALPHA,
                "display_name": "Alpha Primary Docs",
                "root_id": "project",
                "rel_path": "",
                "branch": "main",
                "folder_mode": "taxonomy",
                "selected_groups": ["01-requirements", "03-architecture"],
            },
            headers=ba_hdr,
        )
        assert r_cr.status_code == 201, r_cr.text
        assert PARENT_PROGRAM not in r_cr.text
        assert str(ws_root) not in r_cr.text
        target_id = r_cr.json()["target_id"]
        assert r_cr.json()["workspace_root_id"] == "project"

        # GET list (non-admin redacted vs admin canonical)
        r_list_ba = client.get(f"/sources/doc-build/targets?project_id={CHILD_ALPHA}", headers=ba_hdr)
        assert r_list_ba.status_code == 200, r_list_ba.text
        assert PARENT_PROGRAM not in r_list_ba.text
        assert any(t["target_id"] == target_id for t in r_list_ba.json()["targets"])

        r_list_adm = client.get(f"/sources/doc-build/targets?project_id={CHILD_ALPHA}", headers=admin_hdr)
        assert r_list_adm.status_code == 200, r_list_adm.text
        adm_tgt = next(t for t in r_list_adm.json()["targets"] if t["target_id"] == target_id)
        assert adm_tgt["workspace_rel_path"] == f"{PARENT_PROGRAM}/{CHILD_ALPHA}/document"

        # PATCH update target
        r_patch = client.patch(
            f"/sources/doc-build/targets/{target_id}",
            json={
                "project_id": CHILD_ALPHA,
                "display_name": "Alpha Docs Updated",
                "selected_groups": [],
            },
            headers=ba_hdr,
        )
        assert r_patch.status_code == 200, r_patch.text
        assert r_patch.json()["display_name"] == "Alpha Docs Updated"

        # Dry-run preview returns all 11 canonical taxonomy groups with counts + skipped metrics
        r_dry = client.post(
            "/sources/doc-build/dry-run",
            json={"project_id": CHILD_ALPHA, "target_id": target_id},
            headers=ba_hdr,
        )
        assert r_dry.status_code == 200, r_dry.text
        assert PARENT_PROGRAM not in r_dry.text
        assert str(ws_root) not in r_dry.text
        dry = r_dry.json()
        group_ids = [g["group_id"] for g in dry["groups"]]
        assert group_ids == list(FIXED_ROOT_FOLDER_IDS)
        assert dry["new_count"] >= 2
        assert dry["modified_count"] == 0
        assert dry["unchanged_count"] == 0
        assert dry["skipped_symlinks"] >= 1
        assert dry["skipped_sensitive"] >= 1

        # /preview alias matches /dry-run
        r_prev = client.post(
            "/sources/doc-build/preview",
            json={"project_id": CHILD_ALPHA, "target_id": target_id},
            headers=ba_hdr,
        )
        assert r_prev.status_code == 200, r_prev.text
        assert r_prev.json()["new_count"] == dry["new_count"]

        # DELETE target removes metadata only (files remain on disk!)
        r_del = client.delete(
            f"/sources/doc-build/targets/{target_id}",
            params={"project_id": CHILD_ALPHA},
            headers=ba_hdr,
        )
        assert r_del.status_code == 200, r_del.text
        assert (ws_root / PARENT_PROGRAM / CHILD_ALPHA / "document" / "01-requirements" / "brd_orders.md").is_file()
        assert client.delete(
            f"/sources/doc-build/targets/{target_id}",
            params={"project_id": CHILD_ALPHA},
            headers=ba_hdr,
        ).status_code == 404


# ---------------------------------------------------------------------------
# 3. INV-BLD-03: 5-Phase Live SSE, Replay, ?token= Reject, 409 Lock, Cancel, Recovery & DLP
# ---------------------------------------------------------------------------


def test_inv_bld_03_live_sse_replay_token_reject_and_target_stats(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / "ws_bld_03"
    ws_root.mkdir(parents=True, exist_ok=True)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _src_dir, docs_dir, _ = _setup_bound_alpha(client, admin_hdr, ws_root)

        ba = seed_account("ba_sse_03", password=USER_PW, role_preset="ba", allowed_projects=[CHILD_ALPHA])
        ba_hdr = _bearer(ba["token"])

        r_tgt = client.post(
            "/sources/doc-build/targets",
            json={
                "project_id": CHILD_ALPHA,
                "display_name": "Sync Target",
                "root_id": "project",
                "rel_path": "",
                "branch": "main",
                "folder_mode": "taxonomy",
            },
            headers=ba_hdr,
        )
        assert r_tgt.status_code == 201, r_tgt.text
        target_id = r_tgt.json()["target_id"]

        r_job = client.post(
            "/sources/doc-build/jobs",
            json={"project_id": CHILD_ALPHA, "target_id": target_id, "initial_status": "active"},
            headers=ba_hdr,
        )
        assert r_job.status_code == 202, r_job.text
        job_id = r_job.json()["job_id"]
        assert job_id.startswith("dbj_")

        # ?token= rejected with 400 query_token_forbidden even with valid header
        for qs in ("token=pb_bad", "access_token=pb_bad", "api_key=pb_bad"):
            r_qt = client.get(f"/sources/doc-build/jobs/{job_id}/stream?{qs}", headers=ba_hdr)
            assert r_qt.status_code == 400, r_qt.text
            assert _error_code(r_qt) == "query_token_forbidden"

        # Consume full 5-phase Live SSE stream
        with client.stream("GET", f"/sources/doc-build/jobs/{job_id}/stream", headers=ba_hdr) as r_sse:
            assert r_sse.status_code == 200
            assert r_sse.headers.get("content-type", "").lower().startswith("text/event-stream")
            raw_sse = r_sse.read().decode("utf-8")

        assert str(ws_root) not in raw_sse
        assert str(tmp_path) not in raw_sse
        frames = _parse_sse_frames(raw_sse)
        seq_ids = [f["id"] for f in frames]
        assert seq_ids == sorted(seq_ids) and len(set(seq_ids)) == len(seq_ids)

        phases_seen = [f["data"].get("phase") for f in frames if f["event"] == "phase"]
        for expected_phase in ("scanning", "classifying", "parsing", "indexing", "done"):
            assert expected_phase in phases_seen, f"Missing phase {expected_phase!r} in {phases_seen}"
        assert frames[-1]["event"] == "done"

        # Target last_synced_at & last_file_count updated
        r_tgts = client.get(f"/sources/doc-build/targets?project_id={CHILD_ALPHA}", headers=ba_hdr)
        tgt_after = next(t for t in r_tgts.json()["targets"] if t["target_id"] == target_id)
        assert tgt_after["last_synced_at"] is not None
        assert int(tgt_after["last_file_count"]) >= 2

        # Last-Event-ID replay returns strictly seq > mid_seq
        mid_seq = seq_ids[len(seq_ids) // 2]
        with client.stream(
            "GET",
            f"/sources/doc-build/jobs/{job_id}/stream",
            headers={**ba_hdr, "Last-Event-ID": str(mid_seq)},
        ) as r_rep:
            assert r_rep.status_code == 200
            rep_frames = _parse_sse_frames(r_rep.read().decode("utf-8"))
        assert rep_frames and all(f["id"] > mid_seq for f in rep_frames)
        assert rep_frames[-1]["event"] == "done"

        # Modify one file -> dry-run reports modified=1, unchanged>=1
        _write_text(docs_dir / "01-requirements" / "brd_orders.md", "# Orders BRD v2\nUpdated content.\n")
        r_dry2 = client.post(
            "/sources/doc-build/dry-run",
            json={"project_id": CHILD_ALPHA, "target_id": target_id},
            headers=ba_hdr,
        )
        assert r_dry2.status_code == 200, r_dry2.text
        assert r_dry2.json()["modified_count"] == 1
        assert r_dry2.json()["unchanged_count"] >= 1


def test_inv_bld_03_duplicate_lock_409_cancel_and_dlp_masking(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / "ws_bld_lock"
    ws_root.mkdir(parents=True, exist_ok=True)
    entered = threading.Event()
    release = threading.Event()
    orig_scan = doc_build_runner_mod._scan_dir_candidates

    def _gated_scan(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        entered.set()
        release.wait(timeout=10.0)
        return orig_scan(*args, **kwargs)

    monkeypatch.setattr(doc_build_runner_mod, "_scan_dir_candidates", _gated_scan)

    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_tok = rotate_admin_token(client, "pb_tok_admin")
        admin_hdr = _bearer(admin_tok)
        _setup_bound_alpha(client, admin_hdr, ws_root)

        ba = seed_account("ba_lock_03", password=USER_PW, role_preset="ba", allowed_projects=[CHILD_ALPHA])
        ba_hdr = _bearer(ba["token"])

        try:
            r1 = client.post(
                "/sources/doc-build/jobs",
                json={"project_id": CHILD_ALPHA, "root_id": "project", "rel_path": "", "branch": "main"},
                headers=ba_hdr,
            )
            assert r1.status_code == 202, r1.text
            job1 = r1.json()["job_id"]
            assert entered.wait(timeout=5.0), "Job 1 did not enter scanning phase"

            # Duplicate active (project_id, branch) -> 409 build_lock_conflict
            r_dup = client.post(
                "/sources/doc-build/jobs",
                json={"project_id": CHILD_ALPHA, "root_id": "project", "rel_path": "", "branch": "main"},
                headers=ba_hdr,
            )
            assert r_dup.status_code == 409, r_dup.text
            assert _error_code(r_dup) == "build_lock_conflict"
            assert r_dup.json()["detail"]["active_job_id"] == job1

            # Cooperative cancel
            r_cancel = client.post(
                f"/sources/doc-build/jobs/{job1}/cancel",
                json={"reason": "operator_abort"},
                headers=ba_hdr,
            )
            assert r_cancel.status_code == 200, r_cancel.text
            assert r_cancel.json()["status"] in ("cancelling", "cancelled")
        finally:
            release.set()

        fin = _wait_terminal(client, f"/sources/doc-build/jobs/{job1}", ba_hdr)
        assert fin["status"] == "cancelled"

        # Cancelling again -> 409
        assert client.post(
            f"/sources/doc-build/jobs/{job1}/cancel",
            json={"reason": "again"},
            headers=ba_hdr,
        ).status_code == 409

    # DLP masking test in a clean runner state
    monkeypatch.setattr(doc_build_runner_mod, "_scan_dir_candidates", orig_scan)
    monkeypatch.setattr(doc_build_runner_mod, "_DEFAULT_RUNNER", None)

    sk_secret = "sk-proj-AbCdEf1234567890GhIjKlMnOpQrStUv"
    pb_secret = "pb_tok_DocBuildSecret987654321"

    async def _failing_upload(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"Error reading {ws_root}/secret.md key={sk_secret} token={pb_secret}")

    monkeypatch.setattr(doc_build_runner_mod, "upload_batch_documents", _failing_upload)

    ws_root2 = tmp_path / "ws_bld_dlp"
    ws_root2.mkdir(parents=True, exist_ok=True)
    with make_ges_client(
        monkeypatch,
        tmp_path / "dlp_case",
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root2)},
    ) as (client2, _):
        adm2 = _bearer(rotate_admin_token(client2, "pb_tok_admin"))
        _setup_bound_alpha(client2, adm2, ws_root2)
        ba2 = seed_account("ba_dlp_03", password=USER_PW, role_preset="ba", allowed_projects=[CHILD_ALPHA])
        hdr2 = _bearer(ba2["token"])

        r_dlp = client2.post(
            "/sources/doc-build/jobs",
            json={"project_id": CHILD_ALPHA, "root_id": "project", "rel_path": "", "branch": "main"},
            headers=hdr2,
        )
        assert r_dlp.status_code == 202, r_dlp.text
        dlp_job = r_dlp.json()["job_id"]
        with client2.stream("GET", f"/sources/doc-build/jobs/{dlp_job}/stream", headers=hdr2) as r_sse:
            raw_sse = r_sse.read().decode("utf-8")
        r_meta = client2.get(f"/sources/doc-build/jobs/{dlp_job}", headers=hdr2)
        for txt in (raw_sse, r_meta.text):
            assert sk_secret not in txt
            assert pb_secret not in txt
            assert str(ws_root2) not in txt
        frames = _parse_sse_frames(raw_sse)
        warn_msgs = [f["data"].get("message", "") for f in frames if f["event"] == "log" and f["data"].get("level") == "warning"]
        assert any("REDACTED" in m or "***" in m for m in warn_msgs), f"Expected DLP masking marker in {warn_msgs}"


def test_inv_bld_03_recover_stale_doc_build_jobs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    make_ges_env(monkeypatch, tmp_path)
    now = int(time.time())
    for jid, st in (
        ("dbj_stale_q", "queued"),
        ("dbj_stale_r", "running"),
        ("dbj_stale_c", "cancelling"),
        ("dbj_done_ok", "done"),
    ):
        db.execute(
            """
            INSERT INTO doc_build_jobs (
                job_id, project_id, source_id, branch, root_id, rel_path,
                folder_mode, selected_groups_json, status, phase, progress_pct,
                requested_by, requested_role, requested_persona, created_at, updated_at
            ) VALUES (?, ?, '__default__', 'main', 'primary', 'parent-program/child-alpha/document',
                      'taxonomy', '[]', ?, ?, 0, 'ba_user', 'collaborator', 'ba', ?, ?)
            """,
            (jid, CHILD_ALPHA, st, st, now, now),
        )
    db.commit()

    recovered = doc_build_runner_mod.recover_stale_doc_build_jobs()
    assert recovered == 3

    runner = doc_build_runner_mod.get_doc_build_runner()
    for jid in ("dbj_stale_q", "dbj_stale_r", "dbj_stale_c"):
        row = runner.get_job(jid)
        assert row is not None
        assert row["status"] == "failed"
        assert row["error_code"] == "server_restarted"
        assert row["finished_at"] is not None

    done_row = runner.get_job("dbj_done_ok")
    assert done_row is not None and done_row["status"] == "done"

    # Also verify startup lifespan runs recover_stale_doc_build_jobs automatically
    db.execute(
        """
        INSERT INTO doc_build_jobs (
            job_id, project_id, source_id, branch, root_id, rel_path,
            folder_mode, selected_groups_json, status, phase, progress_pct,
            requested_by, requested_role, requested_persona, created_at, updated_at
        ) VALUES ('dbj_boot_stale', ?, '__default__', 'main', 'primary', 'parent-program/child-alpha/document',
                  'taxonomy', '[]', 'running', 'scanning', 10, 'ba_user', 'collaborator', 'ba', ?, ?)
        """,
        (CHILD_ALPHA, now, now),
    )
    db.commit()
    with TestClient(create_app()) as client:
        assert client.get("/health").status_code == 200
    boot_row = runner.get_job("dbj_boot_stale")
    assert boot_row is not None and boot_row["status"] == "failed"
    assert boot_row["error_code"] == "server_restarted"


def test_bug02_draft_dry_run_and_audit01_initial_status_governance(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from projectbrain.core.tenant_manager import tenant_context

    ws_root = tmp_path / "ws_bld_gov"
    ws_root.mkdir(parents=True, exist_ok=True)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_hdr = _bearer(rotate_admin_token(client, "pb_tok_admin"))
        _src_dir, docs_dir, _ = _setup_bound_alpha(client, admin_hdr, ws_root)

        # Explicitly enable doc approval governance for child-alpha.
        r_pol = client.put(
            f"/sources/governance/policy",
            json={"project_id": CHILD_ALPHA, "require_doc_approval": True},
            headers=admin_hdr,
        )
        assert r_pol.status_code in (200, 404, 405)
        if r_pol.status_code != 200:
            from projectbrain.graphify_engine.doc_governance import upsert_governance_policy

            upsert_governance_policy(
                CHILD_ALPHA,
                require_doc_approval=True,
                actor_username="admin",
                actor_role="admin",
            )

        # qc has docs:import_server + doc:write, but NOT doc:approve.
        qc = seed_account("qc_gov_01", password=USER_PW, role_preset="qc", allowed_projects=[CHILD_ALPHA])
        qc_hdr = _bearer(qc["token"])

        # AUDIT-01: non-approver requesting initial_status='active' MUST get 403 doc_approve_required.
        r_deny = client.post(
            "/sources/doc-build/jobs",
            json={
                "project_id": CHILD_ALPHA,
                "root_id": "project",
                "rel_path": "",
                "branch": "main",
                "initial_status": "active",
            },
            headers=qc_hdr,
        )
        assert r_deny.status_code == 403, r_deny.text
        assert _error_code(r_deny) == "doc_approve_required"

        # Default initial_status=None is allowed and creates status='draft' docs under governance.
        r_draft_job = client.post(
            "/sources/doc-build/jobs",
            json={
                "project_id": CHILD_ALPHA,
                "root_id": "project",
                "rel_path": "",
                "branch": "main",
            },
            headers=qc_hdr,
        )
        assert r_draft_job.status_code == 202, r_draft_job.text
        done1 = _wait_terminal(client, f"/sources/doc-build/jobs/{r_draft_job.json()['job_id']}", qc_hdr)
        assert done1["status"] == "done"

        with tenant_context(CHILD_ALPHA, "main"):
            ver_rows = db.fetchall(
                "SELECT doc_key, version, status FROM document_versions WHERE project_id=? AND branch='main'",
                (CHILD_ALPHA,),
            )
        assert len(ver_rows) >= 2
        assert all(str(r.get("status")) == "draft" for r in ver_rows)

        # BUG-02: dry-run right after draft import reports unchanged (NOT new!).
        r_dry_eq = client.post(
            "/sources/doc-build/dry-run",
            json={"project_id": CHILD_ALPHA, "root_id": "project", "rel_path": "", "branch": "main"},
            headers=qc_hdr,
        )
        assert r_dry_eq.status_code == 200, r_dry_eq.text
        dry_eq = r_dry_eq.json()
        assert dry_eq["new_count"] == 0
        assert dry_eq["modified_count"] == 0
        assert dry_eq["unchanged_count"] >= 2

        # Modify one file -> dry-run reports modified=1, unchanged>=1, new=0.
        _write_text(docs_dir / "01-requirements" / "brd_orders.md", "# Orders BRD v2\nDraft update.\n")
        r_dry_mod = client.post(
            "/sources/doc-build/dry-run",
            json={"project_id": CHILD_ALPHA, "root_id": "project", "rel_path": "", "branch": "main"},
            headers=qc_hdr,
        )
        assert r_dry_mod.status_code == 200, r_dry_mod.text
        dry_mod = r_dry_mod.json()
        assert dry_mod["new_count"] == 0
        assert dry_mod["modified_count"] == 1
        assert dry_mod["unchanged_count"] >= 1

        # Re-run doc-build -> creates v2 draft for the modified file and skips unchanged draft.
        r_draft_job2 = client.post(
            "/sources/doc-build/jobs",
            json={
                "project_id": CHILD_ALPHA,
                "root_id": "project",
                "rel_path": "",
                "branch": "main",
            },
            headers=qc_hdr,
        )
        assert r_draft_job2.status_code == 202, r_draft_job2.text
        done2 = _wait_terminal(client, f"/sources/doc-build/jobs/{r_draft_job2.json()['job_id']}", qc_hdr)
        assert done2["status"] == "done"
        assert done2["imported_count"] == 0
        assert done2["updated_count"] == 1
        assert done2["skipped_unchanged_count"] >= 1

        # BUG-02: latest draft version (v2) beats v1 even within the same second.
        r_dry_eq2 = client.post(
            "/sources/doc-build/dry-run",
            json={"project_id": CHILD_ALPHA, "root_id": "project", "rel_path": "", "branch": "main"},
            headers=qc_hdr,
        )
        assert r_dry_eq2.status_code == 200, r_dry_eq2.text
        dry_eq2 = r_dry_eq2.json()
        assert dry_eq2["new_count"] == 0
        assert dry_eq2["modified_count"] == 0
        assert dry_eq2["unchanged_count"] >= 2


# ---------------------------------------------------------------------------
# 4. Adversarial Security Regression Tests (SEC-04, SEC-07, SEC-08)
# ---------------------------------------------------------------------------


def test_sec04_sources_upload_initial_status_active_requires_doc_approve(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """SEC-04: Non-approver (qc) sending initial_status='active' on
    POST /sources/upload for a governed project receives HTTP 403
    doc_approve_required, while invalid values get 400 and draft succeeds.
    """
    from projectbrain.graphify_engine.doc_governance import upsert_governance_policy

    ws_root = tmp_path / "ws_sec04"
    ws_root.mkdir(parents=True, exist_ok=True)
    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_PROJECT_WORKSPACE_ROOT": str(ws_root)},
    ) as (client, _):
        admin_hdr = _bearer(rotate_admin_token(client, "pb_tok_admin"))
        _setup_bound_alpha(client, admin_hdr, ws_root)

        upsert_governance_policy(
            CHILD_ALPHA,
            require_doc_approval=True,
            actor_username="admin",
            actor_role="admin",
        )

        # qc has doc:write without doc:approve
        qc = seed_account("qc_sec04", password=USER_PW, role_preset="qc", allowed_projects=[CHILD_ALPHA])
        qc_hdr = _bearer(qc["token"])

        # Non-approver requesting initial_status='active' -> 403 doc_approve_required
        r_deny = client.post(
            "/sources/upload",
            files={"file": ("sec04_spec.md", b"# SEC-04 Spec\nDraft governance check.\n", "text/markdown")},
            data={
                "project_id": CHILD_ALPHA,
                "branch": "main",
                "folder_path": "/01-requirements",
                "doc_role": "prd",
                "initial_status": "active",
            },
            headers=qc_hdr,
        )
        assert r_deny.status_code == 403, f"SEC-04: qc initial_status='active' MUST be 403, got {r_deny.status_code}: {r_deny.text}"
        assert _error_code(r_deny) == "doc_approve_required"

        # Invalid initial_status string -> 400 invalid_initial_status (cannot bypass via non-'draft' string)
        r_bad = client.post(
            "/sources/upload",
            files={"file": ("sec04_bad.md", b"# Bad Status\n", "text/markdown")},
            data={
                "project_id": CHILD_ALPHA,
                "branch": "main",
                "folder_path": "/01-requirements",
                "doc_role": "prd",
                "initial_status": "published",
            },
            headers=qc_hdr,
        )
        assert r_bad.status_code == 400, r_bad.text
        assert _error_code(r_bad) == "invalid_initial_status"

        # Draft upload succeeds for qc under governance
        r_ok_draft = client.post(
            "/sources/upload",
            files={"file": ("sec04_draft.md", b"# SEC-04 Draft\nAllowed draft upload.\n", "text/markdown")},
            data={
                "project_id": CHILD_ALPHA,
                "branch": "main",
                "folder_path": "/01-requirements",
                "doc_role": "prd",
                "initial_status": "draft",
            },
            headers=qc_hdr,
        )
        assert r_ok_draft.status_code == 200, r_ok_draft.text

        # Approver (ba has doc:approve) CAN upload with initial_status='active'
        ba = seed_account("ba_sec04", password=USER_PW, role_preset="ba", allowed_projects=[CHILD_ALPHA])
        ba_hdr = _bearer(ba["token"])
        r_ok_active = client.post(
            "/sources/upload",
            files={"file": ("sec04_active.md", b"# SEC-04 Active\nApproved by BA.\n", "text/markdown")},
            data={
                "project_id": CHILD_ALPHA,
                "branch": "main",
                "folder_path": "/01-requirements",
                "doc_role": "prd",
                "initial_status": "active",
            },
            headers=ba_hdr,
        )
        assert r_ok_active.status_code == 200, r_ok_active.text


def test_sec07_mask_str_fails_closed_on_mask_text_exception_and_sec08_env_clamps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SEC-07: _mask_str fails closed with '[DLP_REDACTION_ERROR]' if mask_text
    raises an exception (never leaks raw unmasked secret).
    SEC-08: Upload/import MB env caps enforce finite upper bounds.
    """
    def _boom(_text: str):
        raise RuntimeError("simulated DLP engine failure")

    monkeypatch.setattr(doc_build_runner_mod, "mask_text", _boom)

    secret_val = "sk-proj-FailClosedSecret999888777666"
    result = doc_build_runner_mod._mask_str(
        f"Leak attempt token={secret_val} at /srv/workspace/parent-program/child-alpha/secret.md",
        redact_paths=("/srv/workspace/parent-program/child-alpha",),
    )
    assert result == "[DLP_REDACTION_ERROR]"
    assert secret_val not in result
    assert "parent-program" not in result

    # SEC-08 upper-bound env clamp verification
    monkeypatch.setenv("PB_MAX_UPLOAD_MB", "999999")
    monkeypatch.setenv("PB_MAX_IMPORT_TOTAL_MB", "999999")
    max_file_bytes, _max_import_files, max_total_bytes, max_total_mb = (
        doc_build_runner_mod._get_import_limits()
    )
    assert max_file_bytes <= int(500.0 * 1024 * 1024)
    assert max_total_bytes <= int(10000.0 * 1024 * 1024)
    assert max_total_mb <= 10000.0

    # Explicit 10000 MiB setting is preserved up to the new ceiling
    monkeypatch.setenv("PB_MAX_IMPORT_TOTAL_MB", "10000")
    _, _, max_total_bytes_10g, max_total_mb_10g = doc_build_runner_mod._get_import_limits()
    assert max_total_mb_10g == 10000.0
    assert max_total_bytes_10g == int(10000.0 * 1024 * 1024)

    # Dynamic PB_MAX_IMPORT_TOTAL_MB_CAP override raises/lowers the ceiling cleanly
    monkeypatch.setenv("PB_MAX_IMPORT_TOTAL_MB_CAP", "25000")
    monkeypatch.setenv("PB_MAX_IMPORT_TOTAL_MB", "20000")
    _, _, max_total_bytes_20g, max_total_mb_20g = doc_build_runner_mod._get_import_limits()
    assert max_total_mb_20g == 20000.0
    assert max_total_bytes_20g == int(20000.0 * 1024 * 1024)

    monkeypatch.setenv("PB_MAX_IMPORT_TOTAL_MB_CAP", "500")
    monkeypatch.setenv("PB_MAX_IMPORT_TOTAL_MB", "20000")
    _, _, _, max_total_mb_clamped = doc_build_runner_mod._get_import_limits()
    assert max_total_mb_clamped == 500.0


def test_kb_scan_and_api_file_limits_raised_to_10000(monkeypatch: pytest.MonkeyPatch) -> None:
    """Preview/build/scan caps and defaults support up to 10,000 files and obey runtime env vars."""
    from pydantic import ValidationError
    from projectbrain.server.routes.doc_build import DocBuildDryRunRequest
    from projectbrain.server.routes import sources as sources_mod

    monkeypatch.delenv("PB_MAX_SCAN_DOCS_CAP", raising=False)
    monkeypatch.delenv("PB_DEFAULT_PREVIEW_MAX_FILES", raising=False)
    monkeypatch.delenv("PB_MAX_PDF_PAGES", raising=False)

    assert doc_build_runner_mod._MAX_SCAN_DOCS_CAP == 10000
    assert sources_mod._MAX_SCAN_DOCS_CAP == 10000
    assert doc_build_runner_mod.get_max_scan_docs_cap() == 10000
    assert doc_build_runner_mod.get_default_preview_max_files() == 10000
    assert sources_mod._get_max_scan_docs_cap() == 10000
    assert sources_mod._get_default_preview_max_files() == 10000

    req_default = DocBuildDryRunRequest(project_id="proj-a")
    assert req_default.max_files is None  # resolved dynamically via PB_DEFAULT_PREVIEW_MAX_FILES

    req_10k = DocBuildDryRunRequest(project_id="proj-a", max_files=10000)
    assert req_10k.max_files == 10000

    with pytest.raises(ValidationError):
        DocBuildDryRunRequest(project_id="proj-a", max_files=100001)

    assert sources_mod.WorkspaceScanDocsRequest().max_files is None
    assert sources_mod.FolderScanRequest(folder_path=".").max_files is None
    with pytest.raises(ValidationError):
        sources_mod.WorkspaceScanDocsRequest(max_files=0)
    with pytest.raises(ValidationError):
        sources_mod.FolderScanRequest(folder_path=".", max_files=-1)
    assert sources_mod._max_pdf_pages() == 1000

    # sources._parse_import_limits clamps PB_MAX_IMPORT_TOTAL_MB consistently with PB_MAX_IMPORT_TOTAL_MB_CAP
    monkeypatch.setenv("PB_MAX_IMPORT_TOTAL_MB_CAP", "750")
    monkeypatch.setenv("PB_MAX_IMPORT_TOTAL_MB", "999999")
    _, _, src_total_bytes, src_total_mb = sources_mod._parse_import_limits()
    assert src_total_mb == 750.0
    assert src_total_bytes == int(750.0 * 1024 * 1024)

    # Dynamic env overrides via monkeypatch.setenv take effect immediately
    monkeypatch.setenv("PB_MAX_SCAN_DOCS_CAP", "25000")
    monkeypatch.setenv("PB_DEFAULT_PREVIEW_MAX_FILES", "15000")
    monkeypatch.setenv("PB_MAX_PDF_PAGES", "2500")
    assert doc_build_runner_mod.get_max_scan_docs_cap() == 25000
    assert doc_build_runner_mod.get_default_preview_max_files() == 15000
    assert sources_mod._get_max_scan_docs_cap() == 25000
    assert sources_mod._get_default_preview_max_files() == 15000
    assert sources_mod._max_pdf_pages() == 2500

    # Clamping bounds: PB_MAX_SCAN_DOCS_CAP clamped 100..100000, default <= cap
    monkeypatch.setenv("PB_MAX_SCAN_DOCS_CAP", "50")
    assert doc_build_runner_mod.get_max_scan_docs_cap() == 100
    assert doc_build_runner_mod.get_default_preview_max_files() == 100
    monkeypatch.setenv("PB_MAX_SCAN_DOCS_CAP", "999999")
    assert doc_build_runner_mod.get_max_scan_docs_cap() == 100000
    assert sources_mod._get_max_scan_docs_cap() == 100000


def test_doc_build_allows_zwsp_u200b_in_physical_paths_but_blocks_bidi(tmp_path: Path) -> None:
    """U+200B is allowed in physical doc paths & stripped in preserve virtual folders; BiDi stays blocked."""
    from projectbrain.graphify_engine.workspace_guard import WorkspacePathError

    # Physical directory and filename containing U+200B (zero-width space)
    zwsp_dir = tmp_path / "01-requirements" / "tài\u200bliệu"
    zwsp_dir.mkdir(parents=True, exist_ok=True)
    zwsp_file = zwsp_dir / "spec\u200bv1.md"
    zwsp_file.write_text("# Spec\nHello\n", encoding="utf-8")

    # 1. _validate_doc_rel_segments allows U+200B
    doc_build_runner_mod._validate_doc_rel_segments("01-requirements/tài\u200bliệu")

    # 2. _resolve_selected_doc_file resolves U+200B physical file inside jail
    resolved = doc_build_runner_mod._resolve_selected_doc_file(
        tmp_path,
        "01-requirements/tài\u200bliệu/spec\u200bv1.md",
        jail_root_path=tmp_path,
    )
    assert resolved == zwsp_file.resolve()

    # 3. preserve mode strips U+200B before normalize_virtual_folder_path(strict=True)
    eff_group, _role, eff_folder, _conf, _rule = doc_build_runner_mod._resolve_target_route(
        rel_posix="01-requirements/tài\u200bliệu/spec\u200bv1.md",
        filename="spec\u200bv1.md",
        sub_folder="01-requirements/tài\u200bliệu",
        folder_mode="preserve",
        target_folder_path="/",
        default_doc_role="general",
        override=None,
        strict_fixed_folders=True,
    )
    assert "\u200b" not in eff_folder
    assert eff_folder == "/01-requirements/tàiliệu"
    assert eff_group == "01-requirements"

    # 3b. workspace_guard allows U+200B ONLY when allow_zwsp=True (scope_kind="docs")
    from projectbrain.graphify_engine import workspace_guard as wg

    resolved_dir, _ = wg._resolve_within_dir(
        tmp_path,
        "01-requirements/tài\u200bliệu",
        allow_zwsp=True,
    )
    assert resolved_dir == zwsp_dir.resolve()
    with pytest.raises(WorkspacePathError):
        wg._resolve_within_dir(tmp_path, "01-requirements/tài\u200bliệu", allow_zwsp=False)
    with pytest.raises(WorkspacePathError):
        wg._resolve_within_dir(tmp_path, "01-requirements/evil\u202edir", allow_zwsp=True)

    # 3c. Admin resolve_safe_dir mirrors allow_zwsp=(scope == "docs") symmetry
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PB_PROJECT_WORKSPACE_ROOT", str(tmp_path))
        _, admin_doc_dir = wg.resolve_safe_dir("primary", "01-requirements/tài\u200bliệu", allow_zwsp=True)
        assert admin_doc_dir == zwsp_dir.resolve()
        with pytest.raises(WorkspacePathError):
            wg.resolve_safe_dir("primary", "01-requirements/tài\u200bliệu", allow_zwsp=False)
        with pytest.raises(WorkspacePathError):
            wg.resolve_safe_dir("primary", "01-requirements/evil\u202edir", allow_zwsp=True)

    # 4. BiDi overrides, ZWNJ/ZWJ, BOM, and control chars MUST remain strictly blocked
    for forbidden in (
        "01-requirements/evil\u202emd",
        "01-requirements/evil\u200cname.md",
        "01-requirements/evil\u200dname.md",
        "01-requirements/\ufeffname.md",
        "01-requirements/bad\x00name.md",
    ):
        with pytest.raises(WorkspacePathError):
            doc_build_runner_mod._validate_doc_rel_segments(forbidden)
        with pytest.raises(WorkspacePathError):
            doc_build_runner_mod._resolve_selected_doc_file(
                tmp_path,
                forbidden,
                jail_root_path=tmp_path,
            )


