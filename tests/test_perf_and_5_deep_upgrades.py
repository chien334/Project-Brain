"""Comprehensive verification suite for the 5 Deep Performance & Accuracy Upgrades.

Covers happy paths, exception boundaries, concurrency/cancellation, RBAC/IDOR,
M9 document ACLs, macro rejection before enqueueing, SSRF hardening, and data
leakage checks across:
  1. Upgrade 1 — Background Jobs + Cancel + Perf (BA Extract, PM Generate Doc,
     Translate File, Translate DMS Doc)
  2. Upgrade 2 — QA Gateway Fix (`_resolve_qa_llm_caller`) & SSE Streaming
     (`POST /qa/generate-testcases/stream`)
  3. Upgrade 3 — Auto-Link QC/UAT -> BA RTM (`req_code` vs `req_*`, `build_rtm`,
     `/ba/rtm/auto-link`, `/qa/uat/cycles/{cycle_id}/sync-rtm-links`)
  4. Upgrade 4 — Smart Delta Re-Translation for Linked DMS Docs
     (`/translate/stale-docs`, `/translate/dms-doc/delta-retranslate`, M9 ACL)
  5. Upgrade 5 — Unified Glossary Injection + Gateway Auto-Failover + Health
     (`/health/gateway`, `/admin/gateway/health`)

Strictly isolated to temporary SQLite databases under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import socket
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest
from fastapi.testclient import TestClient

from projectbrain.ai import runtime_settings
from projectbrain.gateway import oauth_service, proxy as gateway_proxy
from projectbrain.gateway.upstream_pool import registry as upstream_registry
from projectbrain.gateway.validators import UpstreamURLValidationError
from projectbrain.graphify_engine import (
    ba_rtm,
    doc_governance,
    doc_scope_engine,
    doc_versioning,
    qc_uat,
    translator,
)
from projectbrain.server.routes import (
    ba as ba_routes,
    pm as pm_routes,
    qa_uat as qa_routes,
    translate as translate_routes,
)
from tests.ges_helpers import (
    login_session,
    make_ges_client,
    make_pkce_pair,
    seed_account,
)
from tests.ges_mock_upstream import MockLMStudioServer


# ---------------------------------------------------------------------------
# Local Helpers
# ---------------------------------------------------------------------------


def _hdr(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _reset_in_memory_job_registries() -> None:
    with ba_routes._BA_EXTRACT_JOBS_LOCK:
        ba_routes._BA_EXTRACT_JOBS.clear()
    with pm_routes._SPEC_JOBS_LOCK:
        pm_routes._SPEC_JOBS.clear()
    with translate_routes._TR_ACTIVE_JOBS_LOCK:
        translate_routes._TR_ACTIVE_JOBS.clear()
    qa_routes._qa_llm_rate_limiter.reset()
    qa_routes._compare_llm_rate_limiter.reset()
    translate_routes.translate_rate_limiter.reset()
    upstream_registry.reset_circuit_breakers()


def _poll_job_until_terminal(
    client: TestClient,
    url: str,
    *,
    headers: Dict[str, str],
    params: Dict[str, Any],
    timeout: float = 10.0,
) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    last_body: Dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(url, headers=headers, params=params)
        assert resp.status_code == 200, f"Poll {url} failed: {resp.status_code} {resp.text}"
        last_body = resp.json()
        if last_body.get("status") in ("completed", "failed", "cancelled"):
            return last_body
        time.sleep(0.03)
    pytest.fail(f"Job at {url} did not reach terminal status within {timeout}s; last={last_body}")


def _parse_sse_events(raw_text: str) -> List[Tuple[str, Dict[str, Any]]]:
    events: List[Tuple[str, Dict[str, Any]]] = []
    cur_event = "message"
    data_lines: List[str] = []
    for line in raw_text.splitlines():
        if line == "":
            if data_lines:
                joined = "\n".join(data_lines)
                try:
                    payload = json.loads(joined)
                except json.JSONDecodeError:
                    payload = {"raw": joined}
                events.append((cur_event, payload))
            cur_event = "message"
            data_lines = []
        elif line.startswith("event:"):
            cur_event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
    if data_lines:
        joined = "\n".join(data_lines)
        try:
            payload = json.loads(joined)
        except json.JSONDecodeError:
            payload = {"raw": joined}
        events.append((cur_event, payload))
    return events


def _ingest_active_doc(
    project_id: str,
    doc_key: str,
    markdown_content: str,
    *,
    doc_version: str = "1.0.0",
    branch: str = "main",
    source_id: str = "__default__",
    doc_role: str = "srs",
    title: Optional[str] = None,
    language: str = "en",
    actor_username: str = "admin",
) -> Dict[str, Any]:
    res = asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename=f"{doc_key}.md",
            markdown_content=markdown_content,
            project_id=project_id,
            branch=branch,
            source_id=source_id,
            doc_key=doc_key,
            doc_version=doc_version,
            doc_role=doc_role,
            scope="source",
            title=title or doc_key,
            language=language,
            initial_status="active",
            author=actor_username,
            created_by_username=actor_username,
            change_summary=f"Seed {doc_key} {doc_version}",
        )
    )
    asyncio.run(
        doc_versioning.activate_document_version(
            project_id=project_id,
            doc_key=doc_key,
            version=str(res.get("doc_version") or doc_version),
            branch=branch,
            source_id=source_id,
            actor_username=actor_username,
            actor_role="admin",
            actor_persona="admin",
            auth_method="internal",
            approval_status="approved",
            approved_by=actor_username,
            reason=f"Activate {doc_key} {doc_version}",
        )
    )
    return res


def _make_docm_macro_bytes() -> bytes:
    """Build a minimal OOXML ZIP archive containing a VBA macro payload (`vbaProject.bin`)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
        zf.writestr("word/document.xml", "<w:document><w:body><w:p/></w:body></w:document>")
        zf.writestr("word/vbaProject.bin", b"FAKE-VBA-MACRO-PAYLOAD")
    return buf.getvalue()


def _issue_gateway_token(
    username: str,
    *,
    project_id: Optional[str] = "proj_gw",
) -> str:
    verifier, challenge = make_pkce_pair()
    params = {
        "client_id": "codevista",
        "response_type": "code",
        "redirect_uri": "http://127.0.0.1:49152/callback",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "state-upgrade5-1234",
    }
    code = oauth_service.create_authorization_code(username, params, project_id)
    bundle = oauth_service.exchange_authorization_code(
        code, verifier, params["redirect_uri"], "codevista"
    )
    return bundle["access_token"]


def _register_upstream_and_model(
    client: TestClient,
    admin_tok: str,
    *,
    upstream_id: str,
    display_name: str,
    base_url: str,
    api_key: str = "upstream-local-secret-value",
    priority: int = 10,
    alias_id: Optional[str] = None,
    upstream_model_name: str = "qwen3-coder-30b-a3b-mlx",
) -> None:
    hdrs = _hdr(admin_tok)
    r_up = client.post(
        "/admin/gateway/upstreams",
        headers=hdrs,
        json={
            "upstream_id": upstream_id,
            "display_name": display_name,
            "base_url": base_url,
            "api_key": api_key,
            "provider_type": "lmstudio",
            "priority": priority,
            "max_concurrent_requests": 4,
            "is_enabled": True,
        },
    )
    assert r_up.status_code == 201, f"create upstream failed: {r_up.status_code} {r_up.text}"
    if alias_id:
        r_mod = client.post(
            "/admin/gateway/models",
            headers=hdrs,
            json={
                "alias_id": alias_id,
                "display_name": f"Alias {alias_id}",
                "upstream_id": upstream_id,
                "upstream_model_name": upstream_model_name,
                "model_type": "chat",
                "min_role_tier": "trainee",
                "is_enabled": True,
            },
        )
        assert r_mod.status_code == 201, f"create model failed: {r_mod.status_code} {r_mod.text}"


def _allocate_dead_localhost_port() -> int:
    """Bind an ephemeral loopback port and close it immediately so TCP connect fails."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# ===========================================================================
# Upgrade 1 — Background Jobs + Cancel + Perf
# ===========================================================================


def test_upgrade1_ba_extract_background_cancel_idor_and_readonly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_in_memory_job_registries()
    proj_a = "proj_u1_ba_a"
    proj_b = "proj_u1_ba_b"

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        seed_account("ba_user", role_preset="ba")
        tok = login_session(client, "ba_user")
        hdr = _hdr(tok)

        _ingest_active_doc(
            proj_a,
            "srs-checkout",
            (
                "# Checkout SRS\n\n"
                "## Payment Validation\n"
                "- REQ-CHK-001: System must validate card CVV and expiry before authorization.\n"
                "- REQ-CHK-002: System must enforce idempotency key on payment retry requests.\n"
            ),
            doc_version="v1",
            actor_username="ba_user",
        )

        # 1. Happy path: background=true -> 202 baej_* -> completed -> GET returns requirements
        r_enq = client.post(
            "/ba/requirements/extract-from-doc",
            headers=hdr,
            json={
                "project_id": proj_a,
                "doc_key": "srs-checkout",
                "version": "v1",
                "extraction_mode": "deterministic",
                "background": True,
            },
        )
        assert r_enq.status_code == 202, r_enq.text
        enq_body = r_enq.json()
        job_id = enq_body["job_id"]
        assert job_id.startswith("baej_"), enq_body
        assert enq_body["status"] == "queued"

        final_job = _poll_job_until_terminal(
            client,
            f"/ba/extract/jobs/{job_id}",
            headers=hdr,
            params={"project_id": proj_a},
        )
        assert final_job["status"] == "completed", final_job
        assert final_job["progress"] == 100
        result = final_job.get("result") or {}
        reqs = result.get("requirements") or []
        req_codes = {r.get("req_code") for r in reqs}
        assert "REQ-CHK-001" in req_codes, reqs
        assert "REQ-CHK-002" in req_codes, reqs

        r_list = client.get("/ba/extract/jobs", headers=hdr, params={"project_id": proj_a})
        assert r_list.status_code == 200, r_list.text
        assert any(j["job_id"] == job_id for j in r_list.json()["jobs"])

        # 2. Foreign project IDOR -> 404
        r_idor_get = client.get(
            f"/ba/extract/jobs/{job_id}",
            headers=hdr,
            params={"project_id": proj_b},
        )
        assert r_idor_get.status_code == 404, r_idor_get.text

        r_idor_cancel = client.post(
            f"/ba/extract/jobs/{job_id}/cancel",
            headers=hdr,
            params={"project_id": proj_b},
        )
        assert r_idor_cancel.status_code == 404, r_idor_cancel.text

        # 3. Cancel in-flight -> deterministic barrier -> transitions to "cancelled"
        entered = threading.Event()
        orig_extract = ba_rtm.extract_requirements_from_doc

        def _paused_extract(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            cancel_ev = kwargs.get("cancel_event")
            entered.set()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if cancel_ev is not None and cancel_ev.is_set():
                    raise ba_rtm.BAExtractionCancelledError("cancelled by test")
                time.sleep(0.02)
            return orig_extract(*args, **kwargs)

        monkeypatch.setattr(ba_rtm, "extract_requirements_from_doc", _paused_extract)
        r_c_enq = client.post(
            "/ba/requirements/extract-from-doc",
            headers=hdr,
            json={
                "project_id": proj_a,
                "doc_key": "srs-checkout",
                "version": "v1",
                "extraction_mode": "deterministic",
                "background": True,
            },
        )
        assert r_c_enq.status_code == 202, r_c_enq.text
        cancel_job_id = r_c_enq.json()["job_id"]
        assert entered.wait(timeout=3.0), "Background BA extraction worker did not start"

        r_cancel = client.post(
            f"/ba/extract/jobs/{cancel_job_id}/cancel",
            headers=hdr,
            params={"project_id": proj_a},
        )
        assert r_cancel.status_code == 200, r_cancel.text
        assert r_cancel.json()["status"] in ("cancelling", "cancelled")

        cancelled_job = _poll_job_until_terminal(
            client,
            f"/ba/extract/jobs/{cancel_job_id}",
            headers=hdr,
            params={"project_id": proj_a},
        )
        assert cancelled_job["status"] == "cancelled", cancelled_job

        # 4. PB_READ_ONLY=true -> 403
        monkeypatch.setenv("PB_READ_ONLY", "true")
        r_ro = client.post(
            "/ba/requirements/extract-from-doc",
            headers=hdr,
            json={
                "project_id": proj_a,
                "doc_key": "srs-checkout",
                "version": "v1",
                "background": True,
            },
        )
        assert r_ro.status_code == 403, r_ro.text

        r_ro_cancel = client.post(
            f"/ba/extract/jobs/{job_id}/cancel",
            headers=hdr,
            params={"project_id": proj_a},
        )
        assert r_ro_cancel.status_code == 403, r_ro_cancel.text


def test_upgrade1_pm_generate_doc_background_cancel_skips_save_and_idor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_in_memory_job_registries()
    proj_a = "proj_u1_pm_a"
    proj_b = "proj_u1_pm_b"

    with make_ges_client(
        monkeypatch,
        tmp_path,
        extra_env={"PB_AI_PROVIDER": "local_rag"},
    ) as (client, _env):
        seed_account("pm_user", role_preset="pm")
        tok = login_session(client, "pm_user")
        hdr = _hdr(tok)

        _ingest_active_doc(
            proj_a,
            "pm-brief",
            "# Release Brief\n\n## Milestones\n- Phase 1: Payment gateway integration complete.\n",
            doc_version="1.0.0",
            doc_role="prd",
            actor_username="pm_user",
        )

        # Ensure deterministic local_rag provider
        runtime_settings.update_ai_settings({"provider": "local_rag"})

        base_payload = {
            "project_id": proj_a,
            "prompt": "Summarize current Phase 1 milestones and risks",
            "doc_type": "status_report",
            "save_as_doc": False,
            "include_source_code": False,
        }

        # 1. Sync baseline
        r_sync = client.post("/pm/generate-doc", headers=hdr, json=base_payload)
        assert r_sync.status_code == 200, r_sync.text
        sync_body = r_sync.json()
        assert sync_body.get("document")

        # 2. Background mode -> 202 specj_* -> completed matching sync payload
        r_bg = client.post(
            "/pm/generate-doc",
            headers=hdr,
            json={**base_payload, "background": True},
        )
        assert r_bg.status_code == 202, r_bg.text
        bg_init = r_bg.json()
        job_id = bg_init["job_id"]
        assert job_id.startswith("specj_"), bg_init

        final_job = _poll_job_until_terminal(
            client,
            f"/pm/generate-doc/jobs/{job_id}",
            headers=hdr,
            params={"project_id": proj_a},
        )
        assert final_job["status"] == "completed", final_job
        bg_result = final_job.get("result") or {}
        assert bg_result.get("document") == sync_body.get("document")
        assert bg_result.get("doc_type") == sync_body.get("doc_type")
        assert bg_result.get("provider_used") == sync_body.get("provider_used")
        assert bg_result.get("saved_doc") is None

        r_list = client.get("/pm/generate-doc/jobs", headers=hdr, params={"project_id": proj_a})
        assert r_list.status_code == 200, r_list.text
        assert any(j["job_id"] == job_id for j in r_list.json()["jobs"])

        # 3. Foreign project IDOR -> 404
        r_idor = client.get(
            f"/pm/generate-doc/jobs/{job_id}",
            headers=hdr,
            params={"project_id": proj_b},
        )
        assert r_idor.status_code == 404, r_idor.text

        r_idor_cancel = client.post(
            f"/pm/generate-doc/jobs/{job_id}/cancel",
            headers=hdr,
            params={"project_id": proj_b},
        )
        assert r_idor_cancel.status_code == 404, r_idor_cancel.text

        # 4. Cancel in-flight skips saving doc
        entered = threading.Event()
        orig_gen = pm_routes.run_pm_doc_generation

        async def _paused_gen(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            cancel_ev = kwargs.get("cancel_event")
            entered.set()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if cancel_ev is not None and cancel_ev.is_set():
                    raise asyncio.CancelledError("cancelled by test")
                await asyncio.sleep(0.02)
            return await orig_gen(*args, **kwargs)

        monkeypatch.setattr(pm_routes, "run_pm_doc_generation", _paused_gen)

        r_cancel_enq = client.post(
            "/pm/generate-doc",
            headers=hdr,
            json={
                **base_payload,
                "save_as_doc": True,
                "doc_key": "never-saved-cancelled-spec",
                "title": "Should Not Be Saved",
                "background": True,
            },
        )
        assert r_cancel_enq.status_code == 202, r_cancel_enq.text
        cancel_job_id = r_cancel_enq.json()["job_id"]
        assert entered.wait(timeout=3.0), "Background PM doc job did not start"

        r_cancel = client.post(
            f"/pm/generate-doc/jobs/{cancel_job_id}/cancel",
            headers=hdr,
            params={"project_id": proj_a},
        )
        assert r_cancel.status_code == 200, r_cancel.text
        assert r_cancel.json()["status"] in ("cancelling", "cancelled")

        cancelled_job = _poll_job_until_terminal(
            client,
            f"/pm/generate-doc/jobs/{cancel_job_id}",
            headers=hdr,
            params={"project_id": proj_a},
        )
        assert cancelled_job["status"] == "cancelled", cancelled_job

        saved_versions = doc_versioning.list_document_versions(
            proj_a, "never-saved-cancelled-spec", branch="main"
        )
        assert saved_versions == [], f"Cancelled job must NOT save DMS doc, got {saved_versions}"


def test_upgrade1_translate_file_and_dms_background_cancel_idor_and_macro_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_in_memory_job_registries()
    proj_a = "proj_u1_tr_a"
    proj_b = "proj_u1_tr_b"

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        seed_account("tr_user", role_preset="ba")
        tok = login_session(client, "tr_user")
        hdr = _hdr(tok)

        _ingest_active_doc(
            proj_a,
            "dms-source-bg",
            "# API Overview\n\nAuthenticate every request with a signed token.\n",
            doc_version="1.0.0",
            actor_username="tr_user",
        )

        # Deterministic offline mock LLM for translation routes
        def _fake_sync_llm(user_prompt: str, *, system_prompt: str = "") -> Tuple[str, str, str, str]:
            return "[VI] Nội dung đã dịch thành công.", "stop", "mock_llm", "mock-v1"

        async def _fake_resolve_caller(*args: Any, **kwargs: Any):
            return _fake_sync_llm, None, "mock_llm", "mock-v1"

        monkeypatch.setattr(
            translate_routes, "_resolve_translation_llm_caller", _fake_resolve_caller
        )

        # 1. POST /translate/file background=true -> 202 trbg_* -> completed
        r_file = client.post(
            "/translate/file",
            headers=hdr,
            data={
                "project_id": proj_a,
                "source_lang": "en",
                "target_lang": "vi",
                "background": "true",
            },
            files={"file": ("notes.md", b"# Hello\n\nTranslate this line.\n", "text/markdown")},
        )
        assert r_file.status_code == 202, r_file.text
        file_bg_id = r_file.json()["job_id"]
        assert file_bg_id.startswith("trbg_"), r_file.json()

        file_final = _poll_job_until_terminal(
            client,
            f"/translate/active-jobs/{file_bg_id}",
            headers=hdr,
            params={"project_id": proj_a},
        )
        assert file_final["status"] == "completed", file_final
        assert file_final.get("result") is not None
        assert file_final.get("result_job_id")

        # 2. POST /translate/dms-doc background=true -> 202 trbg_* -> completed
        r_dms = client.post(
            "/translate/dms-doc",
            headers=hdr,
            json={
                "project_id": proj_a,
                "doc_key": "dms-source-bg",
                "version": "1.0.0",
                "target_lang": "vi",
                "save_as_doc": True,
                "target_doc_key": "dms-source-bg-vi",
                "background": True,
            },
        )
        assert r_dms.status_code == 202, r_dms.text
        dms_bg_id = r_dms.json()["job_id"]
        assert dms_bg_id.startswith("trbg_"), r_dms.json()

        dms_final = _poll_job_until_terminal(
            client,
            f"/translate/active-jobs/{dms_bg_id}",
            headers=hdr,
            params={"project_id": proj_a},
        )
        assert dms_final["status"] == "completed", dms_final
        assert dms_final["result"]["saved_doc_key"] == "dms-source-bg-vi"

        # 3. Foreign project IDOR -> 404
        r_idor = client.get(
            f"/translate/active-jobs/{file_bg_id}",
            headers=hdr,
            params={"project_id": proj_b},
        )
        assert r_idor.status_code == 404, r_idor.text

        r_idor_cancel = client.post(
            f"/translate/active-jobs/{dms_bg_id}/cancel",
            headers=hdr,
            params={"project_id": proj_b},
        )
        assert r_idor_cancel.status_code == 404, r_idor_cancel.text

        # 4. Macro-enabled .docm rejected 400 synchronously BEFORE enqueueing
        with translate_routes._TR_ACTIVE_JOBS_LOCK:
            jobs_before_macro = set(translate_routes._TR_ACTIVE_JOBS.keys())

        r_macro = client.post(
            "/translate/file",
            headers=hdr,
            data={
                "project_id": proj_a,
                "source_lang": "en",
                "target_lang": "vi",
                "background": "true",
            },
            files={
                "file": (
                    "evil_macros.docm",
                    _make_docm_macro_bytes(),
                    "application/vnd.ms-word.document.macroEnabled.12",
                )
            },
        )
        assert r_macro.status_code == 400, r_macro.text
        with translate_routes._TR_ACTIVE_JOBS_LOCK:
            jobs_after_macro = set(translate_routes._TR_ACTIVE_JOBS.keys())
        assert jobs_after_macro == jobs_before_macro, (
            f"Macro file must be rejected BEFORE enqueueing; leaked jobs: {jobs_after_macro - jobs_before_macro}"
        )

        # 5. Cancel in-flight /translate/file -> "cancelled"
        file_entered = threading.Event()
        orig_translate_file = translator.translate_file_bytes

        def _paused_file(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            cancel_ev = kwargs.get("cancel_event")
            file_entered.set()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if cancel_ev is not None and cancel_ev.is_set():
                    raise translator.TranslationCancelledError("cancelled file test")
                time.sleep(0.02)
            return orig_translate_file(*args, **kwargs)

        monkeypatch.setattr(translator, "translate_file_bytes", _paused_file)
        r_cf = client.post(
            "/translate/file",
            headers=hdr,
            data={
                "project_id": proj_a,
                "source_lang": "en",
                "target_lang": "vi",
                "background": "true",
            },
            files={"file": ("slow.md", b"# Slow doc\n\nContent.\n", "text/markdown")},
        )
        assert r_cf.status_code == 202, r_cf.text
        cf_id = r_cf.json()["job_id"]
        assert file_entered.wait(timeout=3.0), "Background file translation did not start"

        r_cf_cancel = client.post(
            f"/translate/active-jobs/{cf_id}/cancel",
            headers=hdr,
            params={"project_id": proj_a},
        )
        assert r_cf_cancel.status_code == 200, r_cf_cancel.text
        cf_final = _poll_job_until_terminal(
            client,
            f"/translate/active-jobs/{cf_id}",
            headers=hdr,
            params={"project_id": proj_a},
        )
        assert cf_final["status"] == "cancelled", cf_final

        # 6. Cancel in-flight /translate/dms-doc -> "cancelled"
        dms_entered = threading.Event()
        orig_translate_text = translator.translate_text

        def _paused_text(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            cancel_ev = kwargs.get("cancel_event")
            dms_entered.set()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if cancel_ev is not None and cancel_ev.is_set():
                    raise translator.TranslationCancelledError("cancelled dms test")
                time.sleep(0.02)
            return orig_translate_text(*args, **kwargs)

        monkeypatch.setattr(translator, "translate_text", _paused_text)
        r_cd = client.post(
            "/translate/dms-doc",
            headers=hdr,
            json={
                "project_id": proj_a,
                "doc_key": "dms-source-bg",
                "version": "1.0.0",
                "target_lang": "vi",
                "save_as_doc": False,
                "background": True,
            },
        )
        assert r_cd.status_code == 202, r_cd.text
        cd_id = r_cd.json()["job_id"]
        assert dms_entered.wait(timeout=3.0), "Background DMS translation did not start"

        r_cd_cancel = client.post(
            f"/translate/active-jobs/{cd_id}/cancel",
            headers=hdr,
            params={"project_id": proj_a},
        )
        assert r_cd_cancel.status_code == 200, r_cd_cancel.text
        cd_final = _poll_job_until_terminal(
            client,
            f"/translate/active-jobs/{cd_id}",
            headers=hdr,
            params={"project_id": proj_a},
        )
        assert cd_final["status"] == "cancelled", cd_final


# ===========================================================================
# Upgrade 2 — QA Gateway Fix & SSE Streaming
# ===========================================================================


def test_upgrade2_resolve_qa_llm_caller_supports_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_in_memory_job_registries()
    proj = "proj_u2_gw"

    mock_json_reply = json.dumps(
        {
            "testcases": [
                {
                    "intent_id": "TC-GW-001",
                    "title": "Verify gateway token validation",
                    "priority": "P0",
                    "category": "security",
                    "linked_requirements": ["REQ-GW-001"],
                    "preconditions": ["Gateway active"],
                    "steps": ["Send signed request", "Verify 200 OK"],
                    "expected_result": "Request succeeds.",
                }
            ]
        }
    )

    with MockLMStudioServer(stream_chunks=(mock_json_reply,)) as mock_srv:
        with make_ges_client(monkeypatch, tmp_path) as (client, _env):
            seed_account("admin", role_preset="admin", rotate_seed=True)
            admin_tok = login_session(client, "admin")
            seed_account("qc_user", role_preset="qc")

            _register_upstream_and_model(
                client,
                admin_tok,
                upstream_id="up-qa-gw",
                display_name="QA Local Gateway",
                base_url=mock_srv.base_url,
                alias_id="qa-coder",
                upstream_model_name="qwen3-coder-30b-a3b-mlx",
            )
            upstream_registry.reload_from_db()

            # 1. Explicit provider="gateway" resolves cleanly (NOT None / heuristic_local)
            runtime_settings.update_ai_settings(
                {"provider": "gateway", "gateway_model": "qa-coder"}
            )
            caller, label = asyncio.run(
                qa_routes._resolve_qa_llm_caller(username="qc_user", project_id=proj)
            )
            assert caller is not None, "Expected gateway caller, got None (degraded to heuristic_local)"
            assert label == "gateway:qa-coder", f"Unexpected provider label: {label}"

            reply = asyncio.run(caller("Generate compact JSON testcases for login"))
            assert "TC-GW-001" in reply, reply
            assert len(mock_srv.recorded_requests) >= 1

            # 2. provider="gateway" with empty gateway_model auto-resolves the enabled chat alias from DB
            runtime_settings.update_ai_settings({"provider": "gateway", "gateway_model": ""})
            auto_alias_caller, auto_alias_label = asyncio.run(
                qa_routes._resolve_qa_llm_caller(username="qc_user", project_id=proj)
            )
            assert auto_alias_caller is not None, "Expected gateway mode to auto-resolve enabled chat alias"
            assert auto_alias_label == "gateway:qa-coder", f"Unexpected label: {auto_alias_label}"

            # 3. End-to-end POST /qa/generate-testcases/stream with provider="gateway" & use_llm=True
            qc_tok = login_session(client, "qc_user")
            _ingest_active_doc(
                proj,
                "srs-gw-qa",
                "# Auth Gateway SRS\n\n- REQ-GW-001: Validate gateway bearer token signature.\n",
                doc_version="v1",
                actor_username="qc_user",
            )
            r_gw_stream = client.post(
                "/qa/generate-testcases/stream",
                headers=_hdr(qc_tok),
                json={
                    "project_id": proj,
                    "doc_key": "srs-gw-qa",
                    "prompt": "Generate gateway token validation testcases",
                    "use_llm": True,
                    "include_boundary_rules": True,
                },
            )
            assert r_gw_stream.status_code == 200, r_gw_stream.text
            gw_events = _parse_sse_events(r_gw_stream.text)
            assert gw_events[0][0] == "meta"
            assert gw_events[0][1]["provider"] == "gateway", gw_events[0][1]
            assert gw_events[-1][0] == "done"
            assert gw_events[-1][1]["provider_used"] == "gateway:qa-coder", gw_events[-1][1]
            assert any(
                tc.get("intent_id") == "TC-GW-001"
                for tc in (gw_events[-1][1].get("testcases") or [])
            ), gw_events[-1][1]


def test_upgrade2_qa_generate_testcases_stream_sse_rbac_and_readonly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_in_memory_job_registries()
    proj = "proj_u2_stream"

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        seed_account("qc_user", role_preset="qc")
        seed_account("dev_user", role_preset="developer")
        qc_tok = login_session(client, "qc_user")
        dev_tok = login_session(client, "dev_user")
        qc_hdr = _hdr(qc_tok)
        dev_hdr = _hdr(dev_tok)

        _ingest_active_doc(
            proj,
            "srs-orders",
            (
                "# Orders SRS\n\n"
                "## Order Creation\n"
                "- REQ-ORD-001: Quantity must be an integer between 1 and 999.\n"
                "- REQ-ORD-002: Negative totals or expired coupons must return HTTP 400.\n"
            ),
            doc_version="1.0.0",
            actor_username="qc_user",
        )

        r_cyc = client.post(
            "/qa/uat/cycles",
            headers=qc_hdr,
            json={"project_id": proj, "name": "Order Sprint Cycle"},
        )
        assert r_cyc.status_code == 200, r_cyc.text
        cycle_id = r_cyc.json()["id"]

        # 1. Happy path SSE stream (meta -> delta -> done with testcases, validation, boundary_rules_applied)
        r_stream = client.post(
            "/qa/generate-testcases/stream",
            headers=qc_hdr,
            json={
                "project_id": proj,
                "doc_key": "srs-orders",
                "prompt": "Generate boundary and negative cases for order quantity",
                "use_llm": False,
                "include_boundary_rules": True,
                "max_cases": 10,
            },
        )
        assert r_stream.status_code == 200, r_stream.text
        assert "text/event-stream" in r_stream.headers.get("content-type", "")

        events = _parse_sse_events(r_stream.text)
        event_names = [name for name, _ in events]
        assert event_names[0] == "meta", f"First SSE event must be meta, got {event_names}"
        assert "delta" in event_names, f"Expected delta progress events, got {event_names}"
        assert event_names[-1] == "done", f"Last SSE event must be done, got {event_names}"

        meta_payload = events[0][1]
        assert meta_payload["project_id"] == proj
        assert meta_payload["boundary_rules_count"] >= 1

        done_payload = events[-1][1]
        assert isinstance(done_payload.get("testcases"), list) and len(done_payload["testcases"]) >= 1
        validation = done_payload.get("validation")
        assert isinstance(validation, dict), done_payload
        assert "valid" in validation and "warning_count" in validation and "warnings" in validation
        br_meta = done_payload.get("boundary_rules_applied")
        assert isinstance(br_meta, dict) and br_meta.get("enabled") is True

        # 2. RBAC: developer (lacks uat:write) gets 403 when auto_add_to_cycle=True
        r_dev_403 = client.post(
            "/qa/generate-testcases/stream",
            headers=dev_hdr,
            json={
                "project_id": proj,
                "doc_key": "srs-orders",
                "use_llm": False,
                "auto_add_to_cycle": True,
                "target_cycle_id": cycle_id,
            },
        )
        assert r_dev_403.status_code == 403, f"Expected 403 for developer auto_add_to_cycle, got {r_dev_403.status_code} {r_dev_403.text}"

        # 3. PB_READ_ONLY=true -> 403 when auto_add_to_cycle=True
        monkeypatch.setenv("PB_READ_ONLY", "true")
        r_ro_403 = client.post(
            "/qa/generate-testcases/stream",
            headers=qc_hdr,
            json={
                "project_id": proj,
                "doc_key": "srs-orders",
                "use_llm": False,
                "auto_add_to_cycle": True,
                "target_cycle_id": cycle_id,
            },
        )
        assert r_ro_403.status_code == 403, f"Expected 403 under PB_READ_ONLY=true, got {r_ro_403.status_code} {r_ro_403.text}"


# ===========================================================================
# Upgrade 3 — Auto-Link QC/UAT -> BA RTM
# ===========================================================================


def test_upgrade3_auto_link_qc_uat_to_ba_rtm_and_rbac(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_in_memory_job_registries()
    proj = "proj_u3_rtm"

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        seed_account("ba_user", role_preset="ba")
        seed_account("qc_user", role_preset="qc")
        seed_account("client_u", role_preset="client")
        seed_account("trainee_u", role_preset="trainee")
        seed_account("auditor_u", role_preset="auditor")

        ba_hdr = _hdr(login_session(client, "ba_user"))
        qc_hdr = _hdr(login_session(client, "qc_user"))
        client_hdr = _hdr(login_session(client, "client_u"))
        trainee_hdr = _hdr(login_session(client, "trainee_u"))
        auditor_hdr = _hdr(login_session(client, "auditor_u"))

        # 1. Create BA Requirement REQ-PAY-001 (internal id req_*) + link code symbol so only test coverage is missing
        r_req = client.post(
            "/ba/requirements",
            headers=ba_hdr,
            json={
                "project_id": proj,
                "req_code": "REQ-PAY-001",
                "title": "Charge credit card with idempotency protection",
                "description": "PaymentService.charge must prevent double charges.",
                "priority": "P0",
                "status": "approved",
            },
        )
        assert r_req.status_code == 200, r_req.text
        req_id = r_req.json()["id"]
        assert req_id.startswith("req_"), r_req.json()

        r_code_link = client.post(
            f"/ba/requirements/{req_id}/links",
            headers=ba_hdr,
            json={
                "project_id": proj,
                "target_type": "code_symbol",
                "target_ref": "PaymentService.charge",
                "target_label": "PaymentService.charge",
            },
        )
        assert r_code_link.status_code == 200, r_code_link.text

        # Baseline RTM before QC/UAT must be Untested
        rtm_before = ba_rtm.build_rtm(proj, branch="main")
        row_before = next(r for r in rtm_before["rows"] if r["req_code"] == "REQ-PAY-001")
        assert row_before["classification"] == "Untested", row_before

        # 2. Compare two QC sets referencing REQ-PAY-001 (by req_code, NOT req_* id) -> merge Golden Suite into UAT cycle
        two_sources = [
            {
                "author_member": "qc_alice",
                "title": "Alice Payment Suite",
                "testcases": [
                    {
                        "case_id": "TC-PAY-01",
                        "title": "Verify idempotent charge for REQ-PAY-001",
                        "requirement_id": "REQ-PAY-001",
                        "linked_requirements": ["REQ-PAY-001"],
                        "priority": "P0",
                        "severity": "critical",
                        "steps": ["Submit charge with key K1", "Replay charge with key K1"],
                        "expected_result": "Only a single charge is recorded.",
                    }
                ],
            },
            {
                "author_member": "qc_bob",
                "title": "Bob Payment Suite",
                "testcases": [
                    {
                        "case_id": "TC-PAY-01",
                        "title": "Verify idempotent charge for REQ-PAY-001",
                        "requirement_id": "REQ-PAY-001",
                        "linked_requirements": ["REQ-PAY-001"],
                        "priority": "P0",
                        "severity": "critical",
                        "steps": ["Submit charge with key K1", "Replay charge with key K1"],
                        "expected_result": "Only a single charge is recorded.",
                    }
                ],
            },
        ]
        r_cmp = client.post(
            "/qa/compare",
            headers=qc_hdr,
            json={
                "project_id": proj,
                "title": "Payment Compare",
                "inline_sources": two_sources,
                "use_llm_tiebreak": False,
                "background": False,
            },
        )
        assert r_cmp.status_code in (200, 201), r_cmp.text
        comp_id = r_cmp.json()["id"]

        r_cyc = client.post(
            "/qa/uat/cycles",
            headers=qc_hdr,
            json={"project_id": proj, "name": "Payment UAT Cycle"},
        )
        assert r_cyc.status_code == 200, r_cyc.text
        cycle_id = r_cyc.json()["id"]

        r_merge = client.post(
            f"/qa/comparisons/{comp_id}/merge",
            headers=qc_hdr,
            json={"project_id": proj, "push_to_cycle_id": cycle_id},
        )
        assert r_merge.status_code == 200, r_merge.text

        r_execs = client.get(
            f"/qa/uat/cycles/{cycle_id}/executions",
            headers=qc_hdr,
            params={"project_id": proj},
        )
        assert r_execs.status_code == 200, r_execs.text
        executions = r_execs.json()["executions"]
        assert len(executions) >= 1, executions
        exec_id = executions[0]["id"]

        # 3. Mark UAT execution pass -> build_rtm immediately shows REQ-PAY-001 as Covered / passed!
        r_pass = client.patch(
            f"/qa/uat/executions/{exec_id}",
            headers=qc_hdr,
            json={"project_id": proj, "status": "pass", "notes": "Verified on staging"},
        )
        assert r_pass.status_code == 200, r_pass.text

        rtm_after = ba_rtm.build_rtm(proj, branch="main")
        row_after = next(r for r in rtm_after["rows"] if r["req_code"] == "REQ-PAY-001")
        assert row_after["classification"] == "Covered", row_after
        assert row_after["flags"]["covered"] is True
        assert row_after["flags"]["untested"] is False
        assert row_after["uat_status"] == "pass", row_after
        assert int((row_after.get("uat_summary") or {}).get("pass_count") or 0) >= 1
        uat_links = [
            lk for lk in row_after["test_links"] if lk.get("target_type") == "uat_execution"
        ]
        assert any(lk.get("verification_status") == "passed" for lk in uat_links), uat_links

        # 4. POST /ba/rtm/auto-link -> 200 OK & idempotent on repeat
        r_auto1 = client.post(
            "/ba/rtm/auto-link",
            headers=ba_hdr,
            json={"project_id": proj, "branch": "main"},
        )
        assert r_auto1.status_code == 200, r_auto1.text
        assert r_auto1.json()["status"] == "ok"
        assert r_auto1.json()["requirements_covered_after"] >= 1

        r_auto2 = client.post(
            "/ba/rtm/auto-link",
            headers=ba_hdr,
            json={"project_id": proj, "branch": "main"},
        )
        assert r_auto2.status_code == 200, r_auto2.text
        assert r_auto2.json()["total_links_synced"] == 0, r_auto2.json()

        # 5. POST /qa/uat/cycles/{cycle_id}/sync-rtm-links -> 200 OK & idempotent on repeat
        r_sync1 = client.post(
            f"/qa/uat/cycles/{cycle_id}/sync-rtm-links",
            headers=qc_hdr,
            json={"project_id": proj},
        )
        assert r_sync1.status_code == 200, r_sync1.text
        assert r_sync1.json()["status"] == "ok"
        assert r_sync1.json()["cycle_id"] == cycle_id

        r_sync2 = client.post(
            f"/qa/uat/cycles/{cycle_id}/sync-rtm-links",
            headers=qc_hdr,
            json={"project_id": proj},
        )
        assert r_sync2.status_code == 200, r_sync2.text
        assert r_sync2.json()["total_links_synced"] == 0, r_sync2.json()

        # 6. Security RBAC: client / trainee / auditor -> 403 on BOTH endpoints
        for role_name, restricted_hdr in (
            ("client", client_hdr),
            ("trainee", trainee_hdr),
            ("auditor", auditor_hdr),
        ):
            r_ba_403 = client.post(
                "/ba/rtm/auto-link",
                headers=restricted_hdr,
                json={"project_id": proj},
            )
            assert r_ba_403.status_code == 403, f"{role_name} should get 403 on /ba/rtm/auto-link, got {r_ba_403.status_code}"

            r_qa_403 = client.post(
                f"/qa/uat/cycles/{cycle_id}/sync-rtm-links",
                headers=restricted_hdr,
                json={"project_id": proj},
            )
            assert r_qa_403.status_code == 403, f"{role_name} should get 403 on sync-rtm-links, got {r_qa_403.status_code}"


# ===========================================================================
# Upgrade 4 — Smart Delta Re-Translation for Linked DMS Docs
# ===========================================================================


def test_upgrade4_smart_delta_retranslation_savings_and_m9_acl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_in_memory_job_registries()
    proj = "proj_u4_delta"

    unit1_en = "## 1. Architecture Overview\n\nAll services communicate via internal mTLS mesh."
    unit2_v1_en = "## 2. Payment Flow\n\nOrders are authorized synchronously via Stripe API."
    unit2_v2_en = "## 2. Payment Flow\n\nOrders are authorized asynchronously with 3DS2 challenge verification."
    unit2_v3_en = "## 2. Payment Flow\n\nOrders use multi-currency settlement with 3DS2 challenge verification."
    unit3_en = "## 3. Audit Logging\n\nEvery mutation emits an immutable hash-chained audit record."

    v1_md = f"{unit1_en}\n\n{unit2_v1_en}\n\n{unit3_en}\n"
    v2_md = f"{unit1_en}\n\n{unit2_v2_en}\n\n{unit3_en}\n"
    v3_md = f"{unit1_en}\n\n{unit2_v3_en}\n\n{unit3_en}\n"

    with make_ges_client(monkeypatch, tmp_path) as (client, _env):
        seed_account("admin_tr", role_preset="admin", rotate_seed=True)
        seed_account("dev_user", role_preset="developer")
        admin_hdr = _hdr(login_session(client, "admin_tr"))
        dev_hdr = _hdr(login_session(client, "dev_user"))

        # 1. Ingest src_doc v1 (3 units, doc_role='general' so saved translations activate immediately)
        _ingest_active_doc(
            proj,
            "src_doc",
            v1_md,
            doc_version="v1",
            source_id="__default__",
            doc_role="general",
            actor_username="admin_tr",
        )
        v1_content = doc_versioning.get_document_content(
            proj, "src_doc", "v1", branch="main", source_id="__default__", format="units"
        )
        assert len(v1_content["units"]) == 3, f"Expected 3 units, got {len(v1_content['units'])}"

        # 2. Translate src_doc v1 -> src_doc_vi preserving 3 headings/units
        def _initial_translate_llm(user_prompt: str, *, system_prompt: str = ""):
            translated_v1 = (
                "## 1. Tổng quan Kiến trúc\n\nMọi dịch vụ giao tiếp qua lưới mTLS nội bộ.\n\n"
                "## 2. Luồng Thanh toán\n\nĐơn hàng được xác thực đồng bộ qua Stripe API.\n\n"
                "## 3. Nhật ký Kiểm toán\n\nMọi thay đổi phát sinh bản ghi kiểm toán bất biến."
            )
            return translated_v1, "stop", "mock_llm", "mock-tr-v1"

        async def _resolve_initial(*args: Any, **kwargs: Any):
            return _initial_translate_llm, None, "mock_llm", "mock-tr-v1"

        monkeypatch.setattr(translate_routes, "_resolve_translation_llm_caller", _resolve_initial)

        r_tr = client.post(
            "/translate/dms-doc",
            headers=admin_hdr,
            json={
                "project_id": proj,
                "doc_key": "src_doc",
                "version": "v1",
                "source_id": "__default__",
                "target_lang": "vi",
                "save_as_doc": True,
                "target_doc_key": "src_doc_vi",
            },
        )
        assert r_tr.status_code == 200, r_tr.text
        assert r_tr.json()["translation_source_ref"] == "src_doc@__default__:v1"
        assert r_tr.json()["saved_doc_key"] == "src_doc_vi"

        # 3. Update src_doc to v2 changing ONLY unit 2
        _ingest_active_doc(
            proj,
            "src_doc",
            v2_md,
            doc_version="v2",
            source_id="__default__",
            doc_role="general",
            actor_username="admin_tr",
        )

        # 4. GET /translate/stale-docs reports src_doc_vi as stale
        r_stale = client.get(
            "/translate/stale-docs",
            headers=admin_hdr,
            params={"project_id": proj, "branch": "main"},
        )
        assert r_stale.status_code == 200, r_stale.text
        stale_body = r_stale.json()
        assert stale_body["count"] == 1, stale_body
        assert stale_body["stale_docs"][0]["doc_key"] == "src_doc_vi"
        assert stale_body["stale_docs"][0]["source_doc_key"] == "src_doc"
        assert stale_body["stale_docs"][0]["source_old_version"] == "v1"
        assert stale_body["stale_docs"][0]["source_latest_version"] == "v2"

        # 5. POST /translate/dms-doc/delta-retranslate with counting mock LLM
        llm_prompts_seen: List[str] = []

        def _counting_delta_llm(user_prompt: str, *, system_prompt: str = ""):
            llm_prompts_seen.append(user_prompt)
            return (
                "## 2. Luồng Thanh toán\n\nĐơn hàng được xác thực bất đồng bộ với thử thách 3DS2.",
                "stop",
                "mock_llm",
                "mock-tr-v1",
            )

        async def _resolve_counting(*args: Any, **kwargs: Any):
            return _counting_delta_llm, None, "mock_llm", "mock-tr-v1"

        monkeypatch.setattr(translate_routes, "_resolve_translation_llm_caller", _resolve_counting)

        r_delta = client.post(
            "/translate/dms-doc/delta-retranslate",
            headers=admin_hdr,
            json={
                "project_id": proj,
                "translated_doc_key": "src_doc_vi",
                "branch": "main",
            },
        )
        assert r_delta.status_code == 200, r_delta.text
        delta_body = r_delta.json()

        # Assert ZERO LLM calls for unchanged units 1 & 3
        assert len(llm_prompts_seen) == 1, f"Expected exactly 1 LLM call (unit 2 only), got {len(llm_prompts_seen)}"
        assert "3DS2 challenge verification" in llm_prompts_seen[0]
        assert "internal mTLS mesh" not in llm_prompts_seen[0]
        assert "immutable hash-chained audit record" not in llm_prompts_seen[0]

        assert delta_body["reused_units"] >= 2, delta_body
        assert delta_body["retranslated_units"] == 1, delta_body
        assert delta_body["llm_savings_pct"] > 50, delta_body
        assert delta_body["translation_source_ref"] == "src_doc@__default__:v2"
        assert delta_body["saved_doc_version"]
        assert "Tổng quan Kiến trúc" in delta_body["translated_markdown"]
        assert "3DS2" in delta_body["translated_markdown"]
        assert "Nhật ký Kiểm toán" in delta_body["translated_markdown"]

        # Stale docs count drops to 0!
        r_stale_after = client.get(
            "/translate/stale-docs",
            headers=admin_hdr,
            params={"project_id": proj, "branch": "main"},
        )
        assert r_stale_after.status_code == 200, r_stale_after.text
        assert r_stale_after.json()["count"] == 0, r_stale_after.json()

        # 6. Security: M9 ACL blocks delta-retranslate (403) & hides from stale-docs
        #    when caller is denied access to EITHER src_doc OR src_doc_vi!
        _ingest_active_doc(
            proj,
            "src_doc",
            v3_md,
            doc_version="v3",
            source_id="__default__",
            doc_role="general",
            actor_username="admin_tr",
        )
        doc_governance.upsert_governance_policy(
            proj, enforce_doc_acl=True, actor_username="admin_tr", actor_role="admin"
        )

        # Case A: dev_user allowed src_doc_vi, DENIED src_doc
        doc_scope_engine.grant_document_access(
            proj,
            subject_type="username",
            subject_value="dev_user",
            target_type="doc_key",
            target_value="src_doc_vi",
            effect="allow",
            access_level="read",
            granted_by_username="admin_tr",
        )
        doc_scope_engine.grant_document_access(
            proj,
            subject_type="username",
            subject_value="dev_user",
            target_type="doc_key",
            target_value="src_doc",
            effect="deny",
            access_level="read",
            granted_by_username="admin_tr",
        )

        r_stale_deny_src = client.get(
            "/translate/stale-docs",
            headers=dev_hdr,
            params={"project_id": proj, "branch": "main"},
        )
        assert r_stale_deny_src.status_code == 200, r_stale_deny_src.text
        assert r_stale_deny_src.json()["count"] == 0, (
            f"Denied src_doc must hide src_doc_vi from stale-docs: {r_stale_deny_src.json()}"
        )

        r_delta_deny_src = client.post(
            "/translate/dms-doc/delta-retranslate",
            headers=dev_hdr,
            json={"project_id": proj, "translated_doc_key": "src_doc_vi"},
        )
        assert r_delta_deny_src.status_code == 403, (
            f"Expected 403 when src_doc is ACL-denied, got {r_delta_deny_src.status_code} {r_delta_deny_src.text}"
        )

        # Case B: dev_user allowed src_doc, DENIED src_doc_vi
        doc_scope_engine.grant_document_access(
            proj,
            subject_type="username",
            subject_value="dev_user",
            target_type="doc_key",
            target_value="src_doc",
            effect="allow",
            access_level="read",
            granted_by_username="admin_tr",
        )
        doc_scope_engine.grant_document_access(
            proj,
            subject_type="username",
            subject_value="dev_user",
            target_type="doc_key",
            target_value="src_doc_vi",
            effect="deny",
            access_level="read",
            granted_by_username="admin_tr",
        )

        r_stale_deny_tgt = client.get(
            "/translate/stale-docs",
            headers=dev_hdr,
            params={"project_id": proj, "branch": "main"},
        )
        assert r_stale_deny_tgt.status_code == 200, r_stale_deny_tgt.text
        assert r_stale_deny_tgt.json()["count"] == 0, (
            f"Denied src_doc_vi must be hidden from stale-docs: {r_stale_deny_tgt.json()}"
        )

        r_delta_deny_tgt = client.post(
            "/translate/dms-doc/delta-retranslate",
            headers=dev_hdr,
            json={"project_id": proj, "translated_doc_key": "src_doc_vi"},
        )
        assert r_delta_deny_tgt.status_code == 403, (
            f"Expected 403 when src_doc_vi is ACL-denied, got {r_delta_deny_tgt.status_code} {r_delta_deny_tgt.text}"
        )


# ===========================================================================
# Upgrade 5 — Unified Glossary Injection + Gateway Auto-Failover + Health
# ===========================================================================


def _seed_upgrade5_glossary_terms(proj: str) -> str:
    translator.upsert_glossary_term(
        proj,
        source_term="認証トークン",
        target_term="Token xác thực ODC",
        source_lang="ja",
        target_lang="vi",
        do_not_translate=False,
        context_note="ODC internal auth token",
        actor_username="admin",
    )
    translator.upsert_glossary_term(
        proj,
        source_term="HMAC-SHA256",
        target_term="HMAC-SHA256",
        source_lang="auto",
        target_lang="auto",
        do_not_translate=True,
        context_note="Signature algorithm",
        actor_username="admin",
    )
    return "認証トークン を HMAC-SHA256 で検証する仕様です。"


def _assert_clean_glossary_injected(prompt_str: str, label: str) -> None:
    assert "認証トークン" in prompt_str, f"{label}: missing source term"
    assert "Token xác thực ODC" in prompt_str, f"{label}: missing target term"
    assert "HMAC-SHA256" in prompt_str, f"{label}: missing DNT term"
    assert re.search(r"<pb_glossary_[0-9a-f]+>", prompt_str), (
        f"{label}: missing nonce-fenced <pb_glossary_*> tag"
    )
    assert re.search(r"</pb_glossary_[0-9a-f]+>", prompt_str), (
        f"{label}: missing closing </pb_glossary_*> tag"
    )
    # Must NOT serialize a Python tuple repr `(block, count)` into the LLM prompt!
    assert "('Use the approved project glossary" not in prompt_str, (
        f"{label}: leaked raw Python tuple repr of format_glossary_prompt_block() into prompt:\n{prompt_str}"
    )
    assert '(\"Use the approved project glossary' not in prompt_str, (
        f"{label}: leaked raw Python tuple repr into prompt:\n{prompt_str}"
    )
    assert "\\n<pb_glossary_" not in prompt_str, (
        f"{label}: escaped newline from str((block, count)) leaked into prompt:\n{prompt_str}"
    )


def _assert_no_empty_glossary_leak(prompt_str: str, label: str) -> None:
    assert "('', 0)" not in prompt_str, (
        f"{label}: leaked empty tuple repr \"('', 0)\" into prompt when no terms matched:\n{prompt_str}"
    )
    assert "<pb_glossary_" not in prompt_str, (
        f"{label}: injected empty glossary fence when no terms matched:\n{prompt_str}"
    )


def test_upgrade5_glossary_format_block_direct(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_in_memory_job_registries()
    proj = "proj_u5_gloss_direct"

    with make_ges_client(monkeypatch, tmp_path) as (_client, _env):
        sample_text = _seed_upgrade5_glossary_terms(proj)

        g_block, g_count = translator.format_glossary_prompt_block(proj, sample_text)
        assert g_count == 2, f"Expected 2 matched glossary terms, got {g_count}"
        assert re.search(r"<pb_glossary_[0-9a-f]+>", g_block), g_block
        assert re.search(r"</pb_glossary_[0-9a-f]+>", g_block), g_block
        assert "認証トークン => Token xác thực ODC" in g_block
        assert "HMAC-SHA256 => KEEP VERBATIM (DNT)" in g_block

        empty_block, empty_count = translator.format_glossary_prompt_block(
            proj, "Unrelated weather forecast"
        )
        assert empty_block == "" and empty_count == 0


def test_upgrade5_glossary_injection_rag_and_pm_prompts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_in_memory_job_registries()
    proj = "proj_u5_gloss_rag_pm"

    with make_ges_client(monkeypatch, tmp_path) as (_client, _env):
        sample_text = _seed_upgrade5_glossary_terms(proj)

        rag_prompt = runtime_settings._build_rag_prompt(
            sample_text, [], [], project_id=proj
        )
        _assert_clean_glossary_injected(rag_prompt, "_build_rag_prompt")

        rag_unmatched = runtime_settings._build_rag_prompt(
            "Unrelated topic with zero matching glossary entries", [], [], project_id=proj
        )
        _assert_no_empty_glossary_leak(rag_unmatched, "_build_rag_prompt(unmatched)")

        pm_prompt = runtime_settings._build_pm_doc_prompt(
            sample_text, "prd", [], [], project_id=proj
        )
        _assert_clean_glossary_injected(pm_prompt, "_build_pm_doc_prompt")

        pm_unmatched = runtime_settings._build_pm_doc_prompt(
            "Unrelated release summary", "status_report", [], [], project_id=proj
        )
        _assert_no_empty_glossary_leak(pm_unmatched, "_build_pm_doc_prompt(unmatched)")


def test_upgrade5_glossary_injection_ba_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_in_memory_job_registries()
    proj = "proj_u5_gloss_ba"

    with make_ges_client(monkeypatch, tmp_path) as (_client, _env):
        sample_text = _seed_upgrade5_glossary_terms(proj)

        ba_prompt = ba_rtm._format_ba_llm_batch_prompt(
            "srs-auth",
            "v1",
            [{"unit_index": 0, "unit_title": "Auth", "markdown_text": sample_text}],
            max_context_chars=4000,
            project_id=proj,
        )
        _assert_clean_glossary_injected(ba_prompt, "ba_rtm._format_ba_llm_batch_prompt")

        ba_unmatched = ba_rtm._format_ba_llm_batch_prompt(
            "srs-other",
            "v1",
            [{"unit_index": 0, "unit_title": "Misc", "markdown_text": "Plain unmatched text"}],
            max_context_chars=4000,
            project_id=proj,
        )
        _assert_no_empty_glossary_leak(ba_unmatched, "ba_rtm._format_ba_llm_batch_prompt(unmatched)")


def test_upgrade5_glossary_injection_qc_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_in_memory_job_registries()
    proj = "proj_u5_gloss_qc"

    with make_ges_client(monkeypatch, tmp_path) as (_client, _env):
        sample_text = _seed_upgrade5_glossary_terms(proj)
        captured_qc_prompts: List[str] = []

        async def _capture_qc_llm(prompt: str) -> str:
            captured_qc_prompts.append(prompt)
            return json.dumps(
                {
                    "testcases": [
                        {
                            "intent_id": "TC-GLOSS-1",
                            "title": "Verify Token xác thực ODC with HMAC-SHA256",
                            "priority": "P0",
                            "category": "security",
                            "linked_requirements": ["REQ-AUTH-01"],
                            "preconditions": [],
                            "steps": ["Send signed token"],
                            "expected_result": "Signature verified.",
                        }
                    ]
                }
            )

        asyncio.run(
            qc_uat.suggest_testcases_from_diff(
                project_id=proj,
                doc_key="srs-auth",
                diff_text=sample_text,
                use_llm=True,
                llm_caller=_capture_qc_llm,
                llm_provider_label="mock:test",
            )
        )
        assert len(captured_qc_prompts) == 1
        _assert_clean_glossary_injected(
            captured_qc_prompts[0], "qc_uat.suggest_testcases_from_diff"
        )

        captured_qc_prompts.clear()
        asyncio.run(
            qc_uat.suggest_testcases_from_diff(
                project_id=proj,
                doc_key="srs-other",
                diff_text="Plain unmatched specification change",
                use_llm=True,
                llm_caller=_capture_qc_llm,
                llm_provider_label="mock:test",
            )
        )
        assert len(captured_qc_prompts) == 1
        _assert_no_empty_glossary_leak(
            captured_qc_prompts[0], "qc_uat.suggest_testcases_from_diff(unmatched)"
        )


def test_upgrade5_gateway_auto_failover_503_connect_error_and_ssrf_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_in_memory_job_registries()
    proj = "proj_u5_fo"

    with (
        MockLMStudioServer(error_status=503, error_body={"error": {"message": "Overloaded"}}) as primary_503_srv,
        MockLMStudioServer(stream_chunks=("Healthy backup completion",)) as backup_ok_srv,
    ):
        with make_ges_client(monkeypatch, tmp_path) as (client, _env):
            seed_account("admin", role_preset="admin", rotate_seed=True)
            admin_tok = login_session(client, "admin")
            seed_account("gw_dev", role_preset="developer")
            gw_token = _issue_gateway_token("gw_dev", project_id=proj)

            # 1. HTTP 503 failover: primary -> healthy backup
            _register_upstream_and_model(
                client,
                admin_tok,
                upstream_id="up-primary-503",
                display_name="Primary 503 Node",
                base_url=primary_503_srv.base_url,
                priority=10,
                alias_id="chat-primary",
                upstream_model_name="qwen3-coder-30b-a3b-mlx",
            )
            _register_upstream_and_model(
                client,
                admin_tok,
                upstream_id="up-backup-ok",
                display_name="Backup Healthy Node",
                base_url=backup_ok_srv.base_url,
                priority=20,
                alias_id="chat-backup",
                upstream_model_name="qwen3-coder-30b-a3b-mlx",
            )
            upstream_registry.reload_from_db()

            r_fo_503 = client.post(
                "/v1/chat/completions",
                headers=_hdr(gw_token),
                json={
                    "model": "chat-primary",
                    "messages": [{"role": "user", "content": "Hello failover test"}],
                    "stream": False,
                },
            )
            assert r_fo_503.status_code == 200, r_fo_503.text
            assert r_fo_503.headers.get("x-pb-upstream-failover") == "up-primary-503->up-backup-ok"
            assert len(backup_ok_srv.recorded_requests) == 1
            assert upstream_registry.is_upstream_in_cooldown("up-primary-503") is True
            assert upstream_registry.get_circuit_state("up-primary-503")["state"] == "open"

            # 2. ConnectError failover: dead loopback port -> healthy backup
            upstream_registry.reset_circuit_breakers()
            dead_port = _allocate_dead_localhost_port()
            _register_upstream_and_model(
                client,
                admin_tok,
                upstream_id="up-dead-conn",
                display_name="Dead Port Node",
                base_url=f"http://127.0.0.1:{dead_port}/v1",
                priority=5,
                alias_id="chat-dead",
                upstream_model_name="qwen3-coder-30b-a3b-mlx",
            )
            # Mark up-primary-503 in cooldown so failover skips it and picks up-backup-ok
            upstream_registry.reload_from_db()
            upstream_registry.mark_upstream_unhealthy("up-primary-503", "forced_cooldown")

            r_fo_conn = client.post(
                "/v1/chat/completions",
                headers=_hdr(gw_token),
                json={
                    "model": "chat-dead",
                    "messages": [{"role": "user", "content": "Hello ConnectError failover"}],
                    "stream": False,
                },
            )
            assert r_fo_conn.status_code == 200, r_fo_conn.text
            assert r_fo_conn.headers.get("x-pb-upstream-failover") == "up-dead-conn->up-backup-ok"
            assert upstream_registry.is_upstream_in_cooldown("up-dead-conn") is True

            # 3. SSRF-blocked backup rejected cleanly (skipped & marked upstream_blocked)
            upstream_registry.reset_circuit_breakers()
            _register_upstream_and_model(
                client,
                admin_tok,
                upstream_id="up-ssrf-backup",
                display_name="SSRF Poisoned Backup",
                base_url=backup_ok_srv.base_url,
                priority=15,
                alias_id="chat-ssrf-backup",
                upstream_model_name="qwen3-coder-30b-a3b-mlx",
            )
            upstream_registry.reload_from_db()
            # Keep up-dead-conn out of consideration; only up-ssrf-backup (prio 15) and up-backup-ok (prio 20) remain
            upstream_registry.mark_upstream_unhealthy("up-dead-conn", "forced_cooldown")

            orig_revalidate = gateway_proxy.revalidate_upstream_before_connect
            ssrf_checked: List[str] = []

            def _ssrf_blocking_revalidate(url: str, *args: Any, **kwargs: Any) -> str:
                # Simulate DNS rebinding / metadata IP SSRF specifically on up-ssrf-backup
                return orig_revalidate(url, *args, **kwargs)

            orig_resolve_up = gateway_proxy._resolve_upstream

            def _spy_resolve_upstream(uid: str) -> Tuple[Dict[str, Any], str]:
                if uid == "up-ssrf-backup":
                    ssrf_checked.append(uid)
                    raise gateway_proxy.GatewayError(
                        403,
                        "upstream_blocked",
                        "Upstream host resolves to blocked link-local metadata IP 169.254.169.254.",
                    )
                return orig_resolve_up(uid)

            monkeypatch.setattr(gateway_proxy, "_resolve_upstream", _spy_resolve_upstream)
            monkeypatch.setattr(
                gateway_proxy, "revalidate_upstream_before_connect", _ssrf_blocking_revalidate
            )

            # Primary 503 fails over: tries prio 15 up-ssrf-backup -> blocked -> skips to prio 20 up-backup-ok
            r_ssrf = client.post(
                "/v1/chat/completions",
                headers=_hdr(gw_token),
                json={
                    "model": "chat-primary",
                    "messages": [{"role": "user", "content": "SSRF backup rejection test"}],
                    "stream": False,
                },
            )
            assert r_ssrf.status_code == 200, r_ssrf.text
            assert "up-ssrf-backup" in ssrf_checked
            assert r_ssrf.headers.get("x-pb-upstream-failover") == "up-primary-503->up-backup-ok"
            ssrf_circuit = upstream_registry.get_circuit_state("up-ssrf-backup")
            assert ssrf_circuit["in_cooldown"] is True
            assert ssrf_circuit["last_error"] == "upstream_blocked"

            # Verify revalidate_upstream_before_connect itself blocks cloud metadata SSRF IP
            with pytest.raises(UpstreamURLValidationError):
                orig_revalidate("http://169.254.169.254/latest/meta-data")


def test_upgrade5_gateway_health_public_and_admin_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_in_memory_job_registries()
    secret_key = "sk-top-secret-upstream-key-99999"

    with (
        MockLMStudioServer() as primary_srv,
        MockLMStudioServer() as backup_srv,
    ):
        with make_ges_client(monkeypatch, tmp_path) as (client, _env):
            seed_account("admin", role_preset="admin", rotate_seed=True)
            admin_tok = login_session(client, "admin")
            seed_account("dev_user", role_preset="developer")
            dev_tok = login_session(client, "dev_user")

            monkeypatch.setenv("PB_GATEWAY_INTERNAL_MODEL", "default-chat")
            _register_upstream_and_model(
                client,
                admin_tok,
                upstream_id="up-h-primary",
                display_name="Primary Inference",
                base_url=primary_srv.base_url,
                api_key=secret_key,
                priority=10,
                alias_id="default-chat",
                upstream_model_name="qwen3-coder-30b-a3b-mlx",
            )
            _register_upstream_and_model(
                client,
                admin_tok,
                upstream_id="up-h-backup",
                display_name="Backup Inference",
                base_url=backup_srv.base_url,
                api_key=secret_key,
                priority=20,
                alias_id="backup-chat",
                upstream_model_name="qwen3-coder-30b-a3b-mlx",
            )
            upstream_registry.reload_from_db()

            # 1. GET /health/gateway returns ONLY the 7 safe fields (zero API keys, zero internal URLs)
            r_pub = client.get("/health/gateway")
            assert r_pub.status_code == 200, r_pub.text
            assert "no-store" in r_pub.headers.get("cache-control", "")
            pub_body = r_pub.json()
            expected_fields = {
                "status",
                "active_alias",
                "active_upstream_name",
                "active_model_name",
                "healthy_upstreams",
                "total_upstreams",
                "failover_active",
            }
            assert set(pub_body.keys()) == expected_fields, (
                f"Expected exact 7 safe fields, got {set(pub_body.keys())}"
            )
            assert pub_body["status"] == "online"
            assert pub_body["healthy_upstreams"] == 2
            assert pub_body["total_upstreams"] == 2
            assert pub_body["failover_active"] is False
            assert secret_key not in r_pub.text
            assert "127.0.0.1" not in r_pub.text
            assert "http://" not in r_pub.text

            # Trip primary cooldown -> /health/gateway reflects failover_active=True & degraded status
            upstream_registry.mark_upstream_unhealthy("up-h-primary", "upstream_503")
            r_pub_fo = client.get("/health/gateway")
            assert r_pub_fo.status_code == 200, r_pub_fo.text
            pub_fo = r_pub_fo.json()
            assert set(pub_fo.keys()) == expected_fields
            assert pub_fo["status"] == "degraded"
            assert pub_fo["failover_active"] is True
            assert pub_fo["active_upstream_name"] == "Backup Inference"
            assert secret_key not in r_pub_fo.text
            assert "127.0.0.1" not in r_pub_fo.text

            # 2. GET /admin/gateway/health -> 401 unauthenticated, 403 non-admin, 200 admin with circuit state
            r_adm_401 = client.get("/admin/gateway/health")
            assert r_adm_401.status_code == 401, r_adm_401.text

            r_adm_403 = client.get("/admin/gateway/health", headers=_hdr(dev_tok))
            assert r_adm_403.status_code == 403, r_adm_403.text

            r_adm_200 = client.get("/admin/gateway/health", headers=_hdr(admin_tok))
            assert r_adm_200.status_code == 200, r_adm_200.text
            adm_body = r_adm_200.json()
            assert adm_body["status"] == "degraded"
            assert adm_body["failover_active"] is True
            assert adm_body["primary_upstream_id"] == "up-h-primary"
            assert isinstance(adm_body.get("upstreams"), list) and len(adm_body["upstreams"]) == 2

            by_uid = {u["upstream_id"]: u for u in adm_body["upstreams"]}
            assert by_uid["up-h-primary"]["circuit"]["state"] == "open"
            assert by_uid["up-h-primary"]["circuit"]["in_cooldown"] is True
            assert by_uid["up-h-primary"]["circuit"]["consecutive_failures"] >= 1
            assert by_uid["up-h-backup"]["circuit"]["state"] == "closed"
            assert by_uid["up-h-backup"]["circuit"]["in_cooldown"] is False
            # Never leak decrypted API keys even in admin health!
            assert secret_key not in r_adm_200.text
