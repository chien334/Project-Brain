"""Wave 3 tests for M6 QC Per-Testcase Symbol Grounding & Logic Sanity Validator (v3.2.0).

Covers:
- AC-QC-V32-01: `bind_symbols_per_testcase` attaches only top `<= 4` domain-matched,
  file-diverse symbols per testcase (eliminating identical 12-symbol boilerplate) and
  attaches `[]` when token overlap is 0.
- AC-QC-V32-02: `validate_generated_testcases` non-destructively flags all 5 warning codes:
  1. `MISSING_EXPECTED_RESULT`
  2. `EMPTY_STEPS`
  3. `NEGATIVE_STEP_CONTRADICTION`
  4. `DUPLICATE_TESTCASE_TITLE`
  5. `CAP_BOUNDARY_CHECK_HINT`
  without crashing or discarding valid testcases.
- End-to-end route test on `POST /qa/generate-testcases` confirming per-case
  `source_symbols` diversity and `"sanity_warnings"` in the JSON response.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from projectbrain.ai.ollama import OllamaAdapter
from projectbrain.core.config import env
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import tenant_manager
from projectbrain.graphify_engine import (
    doc_governance as gov,
    doc_versioning,
    learning_engine as le,
    qc_uat,
)
from projectbrain.graphify_engine.models import GraphDelta, GraphNode
from projectbrain.graphify_engine.qc_uat import (
    bind_symbols_per_testcase,
    validate_generated_testcases,
)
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
from projectbrain.server.routes import auth as auth_routes
from projectbrain.server.routes import qa_uat as qa_uat_routes
from projectbrain.server.security_guards import clear_webhook_nonce_cache


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate master/tenant SQLite DBs, graph DB, blobs, auth, and offline AI providers."""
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
    )
    orig_os = {k: os.environ.get(k) for k in env_keys}
    for k in env_keys:
        monkeypatch.delenv(k, raising=False)

    ws = tmp_path / "qc_sanity_ws"
    ws.mkdir(parents=True, exist_ok=True)
    blobs_dir = tmp_path / "doc_blobs"
    blobs_dir.mkdir(parents=True, exist_ok=True)
    master_db = tmp_path / "qc_sanity_master.sqlite"
    graph_db = tmp_path / "qc_sanity_graph.sqlite"

    monkeypatch.chdir(ws)
    monkeypatch.setenv("PB_DB_PATH", str(master_db))
    monkeypatch.setenv("OM_DB_PATH", str(master_db))
    monkeypatch.setenv("PB_GRAPH_DB_PATH", str(graph_db))
    monkeypatch.setenv("OM_GRAPH_DB_PATH", str(graph_db))
    monkeypatch.setenv("PB_DOC_BLOBS_DIR", str(blobs_dir))
    monkeypatch.setenv("PB_STORE_RAW_DOC_BLOBS", "true")
    monkeypatch.setenv("PB_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("OM_MULTI_DB_ENABLED", "true")
    monkeypatch.setenv("PB_REQUIRE_REST_AUTH", "true")
    monkeypatch.setenv("PB_ALLOW_REGISTRATION", "false")
    monkeypatch.setenv("PB_READ_ONLY", "false")
    monkeypatch.setenv("OM_READ_ONLY", "false")
    monkeypatch.setenv("PB_SECRET_KEY", "test-qc-sanity-secret-key")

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
        yield {"workspace": ws, "graph_db": graph_db}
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


# =====================================================================
# 1. AC-QC-V32-01: Per-Testcase Symbol Binding (<= 4, Domain Diversity)
# =====================================================================


def test_bind_symbols_per_testcase_diversity_and_zero_overlap():
    candidate_symbols = [
        # 5 Patient symbols across multiple files
        "PatientController (Controllers/Patient/PatientController.cs)",
        "RegisterPatient (Controllers/Patient/PatientController.cs)",
        "PatientDemographicsService (Services/Patient/PatientDemographicsService.cs)",
        "PatientRepository (Repositories/Patient/PatientRepository.cs)",
        "PatientDuplicateValidator (Validators/Patient/PatientDuplicateValidator.cs)",
        # 4 Appointment symbols
        "AppointmentController (Controllers/Appointment/AppointmentController.cs)",
        "BookAppointmentSlot (Services/Appointment/AppointmentScheduler.cs)",
        "AppointmentConflictChecker (Validators/Appointment/AppointmentConflictChecker.cs)",
        "AppointmentCalendarRepo (Repositories/Appointment/AppointmentCalendarRepo.cs)",
        # 4 Insurance Billing symbols
        "InsuranceBillingController (Controllers/Billing/InsuranceBillingController.cs)",
        "CalculateInsuranceCopay (Services/Billing/InsuranceCopayService.cs)",
        "InsuranceClaimRepository (Repositories/Billing/InsuranceClaimRepository.cs)",
        "SubmitInsuranceClaim (Handlers/Billing/SubmitInsuranceClaimHandler.cs)",
    ]

    testcases = [
        {
            "intent_id": "TC-PAT-01",
            "title": "Register patient with duplicate demographics validation",
            "steps": [
                "Open Patient Registration screen",
                "Call RegisterPatient with duplicate national ID",
            ],
            "expected_result": "PatientDuplicateValidator rejects duplicate patient demographics.",
        },
        {
            "intent_id": "TC-APT-01",
            "title": "Book appointment slot and detect physician conflict",
            "steps": [
                "Select doctor schedule",
                "Invoke BookAppointmentSlot for overlapping time",
            ],
            "expected_result": "AppointmentConflictChecker returns conflict error.",
        },
        {
            "intent_id": "TC-INS-01",
            "title": "Calculate insurance billing copay and submit claim",
            "steps": [
                "Generate invoice with insurance policy",
                "Trigger CalculateInsuranceCopay and SubmitInsuranceClaim",
            ],
            "expected_result": "Insurance claim is persisted accurately.",
        },
        {
            "intent_id": "TC-ZERO-01",
            "title": "Toggle dark mode theme preference",
            "steps": ["Click dark mode switch in navbar", "Reload browser"],
            "expected_result": "Dark theme remains active.",
        },
    ]

    bound = bind_symbols_per_testcase(testcases, candidate_symbols, max_per_case=4)
    assert len(bound) == 4

    pat_syms = bound[0]["source_symbols"]
    apt_syms = bound[1]["source_symbols"]
    ins_syms = bound[2]["source_symbols"]
    zero_syms = bound[3]["source_symbols"]

    # Bounded to <= 4 per testcase (never 13-symbol boilerplate)
    assert 1 <= len(pat_syms) <= 4
    assert 1 <= len(apt_syms) <= 4
    assert 1 <= len(ins_syms) <= 4

    # Domain-matched & mutually disjoint across unrelated domains
    assert all("patient" in s.lower() for s in pat_syms)
    assert all("appointment" in s.lower() for s in apt_syms)
    assert all(("insurance" in s.lower() or "billing" in s.lower()) for s in ins_syms)
    assert set(pat_syms).isdisjoint(apt_syms)
    assert set(pat_syms).isdisjoint(ins_syms)
    assert set(apt_syms).isdisjoint(ins_syms)

    # Diversity: first pass selects distinct source files when available
    pat_files = [s.split("(")[-1].rstrip(")") for s in pat_syms]
    assert len(set(pat_files)) == len(pat_files), f"Expected diverse source files, got {pat_files}"

    # Zero token overlap -> strictly empty []
    assert zero_syms == []


# =====================================================================
# 2. AC-QC-V32-02: Post-Generation Sanity Validator (All 5 Warning Codes)
# =====================================================================


def test_validate_generated_testcases_all_five_warning_codes_non_destructive():
    testcases = [
        # Valid testcase -> 0 warnings
        {
            "intent_id": "TC-VALID-01",
            "title": "Happy path transfer fee calculation",
            "description": "Verify standard fee calculation.",
            "steps": ["Enter transfer amount 100,000 VND", "Confirm transaction"],
            "expected_result": "HTTP 200 OK; fee charged is 2,000 VND.",
        },
        # 1. MISSING_EXPECTED_RESULT
        {
            "intent_id": "TC-WARN-MISS",
            "title": "Check patient profile update",
            "steps": ["Update phone number", "Click Save"],
            "expected_result": "TBD",
        },
        # 2. EMPTY_STEPS
        {
            "intent_id": "TC-WARN-EMPTY",
            "title": "Verify discharge summary PDF",
            "steps": [],
            "expected_result": "PDF downloads with HTTP 200.",
        },
        # 3. NEGATIVE_STEP_CONTRADICTION
        {
            "intent_id": "TC-WARN-CONTRADICT",
            "title": "Login fails with invalid password",
            "category": "negative",
            "steps": ["Open login form", "Enter the correct password and submit"],
            "expected_result": "HTTP 401 Unauthorized is returned.",
        },
        # 4. DUPLICATE_TESTCASE_TITLE (duplicates TC-VALID-01)
        {
            "intent_id": "TC-WARN-DUP",
            "title": "  Happy   path transfer fee calculation ",
            "steps": ["Enter amount 50,000 VND", "Submit"],
            "expected_result": "HTTP 200 OK; fee is 1,000 VND.",
        },
        # 5. CAP_BOUNDARY_CHECK_HINT
        {
            "intent_id": "TC-WARN-CAP",
            "title": "Compute 2% transfer fee capped at 50,000 VND",
            "preconditions": ["Fee rate is 2% with a maximum of 50,000 VND"],
            "steps": ["Submit transfer of 5,000,000 VND"],
            "expected_result": "Total fee charged is 100,000 VND.",
        },
    ]

    annotated, all_warnings = validate_generated_testcases(testcases)

    # Non-destructive: all 6 testcases preserved
    assert len(annotated) == 6
    by_id = {tc["intent_id"]: tc for tc in annotated}

    assert by_id["TC-VALID-01"]["sanity_warnings"] == []
    assert [w["code"] for w in by_id["TC-WARN-MISS"]["sanity_warnings"]] == ["MISSING_EXPECTED_RESULT"]
    assert [w["code"] for w in by_id["TC-WARN-EMPTY"]["sanity_warnings"]] == ["EMPTY_STEPS"]
    assert [w["code"] for w in by_id["TC-WARN-CONTRADICT"]["sanity_warnings"]] == [
        "NEGATIVE_STEP_CONTRADICTION"
    ]
    assert [w["code"] for w in by_id["TC-WARN-DUP"]["sanity_warnings"]] == ["DUPLICATE_TESTCASE_TITLE"]
    assert [w["code"] for w in by_id["TC-WARN-CAP"]["sanity_warnings"]] == ["CAP_BOUNDARY_CHECK_HINT"]

    expected_codes = {
        "MISSING_EXPECTED_RESULT",
        "EMPTY_STEPS",
        "NEGATIVE_STEP_CONTRADICTION",
        "DUPLICATE_TESTCASE_TITLE",
        "CAP_BOUNDARY_CHECK_HINT",
    }
    assert {w["code"] for w in all_warnings} == expected_codes


# =====================================================================
# 3. End-to-End Route Test: POST /qa/generate-testcases
# =====================================================================


def test_qa_generate_testcases_route_per_case_symbols_and_sanity_warnings(
    isolated_env: Dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
):
    client = TestClient(create_app())

    # Rotate admin and create QC collaborator
    r_rot = client.post(
        "/auth/accounts/admin/rotate-token",
        headers={"Authorization": "Bearer pb_tok_admin"},
    )
    assert r_rot.status_code == 200
    admin_hdr = {"Authorization": f"Bearer {r_rot.json()['token']}"}

    proj = "proj_qc_v32"
    qc_token = "pb_tok_qc_v32_tester"
    r_acc = client.post(
        "/auth/accounts",
        json={
            "username": "qc_v32",
            "token": qc_token,
            "role": "collaborator",
            "allowed_projects": proj,
            "allowed_tools": "*",
            "password": "StrongPassword123!",
        },
        headers=admin_hdr,
    )
    assert r_acc.status_code == 200
    r_per = client.put(
        "/auth/personas/qc_v32",
        json={"primary_persona": "qc", "allowed_personas": ["qc"]},
        headers=admin_hdr,
    )
    assert r_per.status_code == 200
    qc_hdr = {"Authorization": f"Bearer {qc_token}"}

    # Seed doc covering Patient Registration, Appointment, and Insurance Billing
    asyncio.run(
        doc_versioning.ingest_document_versioned(
            filename="emr_clinical_flows.md",
            markdown_content=(
                "# EMR Clinical & Billing Flows\n\n"
                "## Patient Registration\n"
                "- Must validate patient demographics and reject duplicate national IDs.\n\n"
                "## Appointment Scheduling\n"
                "- Must prevent overlapping appointment slots for the same doctor.\n\n"
                "## Insurance Billing\n"
                "- Must calculate 2% service fee capped at 50,000 VND for insurance claims.\n"
            ),
            project_id=proj,
            branch="main",
            author="admin",
            doc_key="emr_clinical_flows",
            doc_version="v1.0.0",
            scope="project_shared",
            doc_role="spec",
            initial_status="active",
            title="EMR Clinical & Billing Flows",
            created_by_username="admin",
        )
    )

    # Seed 9 diverse AST symbols across Patient, Appointment, and Insurance Billing
    nodes = [
        GraphNode(
            id="s_pat_1",
            project_id=proj,
            label="PatientController",
            source_file="Controllers/Patient/PatientController.cs",
            metadata={"kind": "controller"},
        ),
        GraphNode(
            id="s_pat_2",
            project_id=proj,
            label="RegisterPatient",
            source_file="Services/Patient/PatientRegistrationService.cs",
            metadata={"kind": "method"},
        ),
        GraphNode(
            id="s_pat_3",
            project_id=proj,
            label="PatientDemographicsRepo",
            source_file="Repositories/Patient/PatientDemographicsRepo.cs",
            metadata={"kind": "class"},
        ),
        GraphNode(
            id="s_apt_1",
            project_id=proj,
            label="AppointmentController",
            source_file="Controllers/Appointment/AppointmentController.cs",
            metadata={"kind": "controller"},
        ),
        GraphNode(
            id="s_apt_2",
            project_id=proj,
            label="BookAppointmentSlot",
            source_file="Services/Appointment/AppointmentScheduler.cs",
            metadata={"kind": "method"},
        ),
        GraphNode(
            id="s_apt_3",
            project_id=proj,
            label="AppointmentConflictChecker",
            source_file="Validators/Appointment/AppointmentConflictChecker.cs",
            metadata={"kind": "class"},
        ),
        GraphNode(
            id="s_ins_1",
            project_id=proj,
            label="InsuranceBillingController",
            source_file="Controllers/Billing/InsuranceBillingController.cs",
            metadata={"kind": "controller"},
        ),
        GraphNode(
            id="s_ins_2",
            project_id=proj,
            label="CalculateInsuranceCopay",
            source_file="Services/Billing/InsuranceCopayService.cs",
            metadata={"kind": "method"},
        ),
        GraphNode(
            id="s_ins_3",
            project_id=proj,
            label="SubmitInsuranceClaim",
            source_file="Handlers/Billing/SubmitInsuranceClaimHandler.cs",
            metadata={"kind": "method"},
        ),
    ]
    gstore = get_graph_store(project_id=proj)
    try:
        gstore.sync_branch_delta(
            proj,
            "main",
            GraphDelta(
                project_id=proj,
                branch="main",
                nodes=nodes,
                synced_files=[{"file_path": n.source_file} for n in nodes],
            ),
        )
    finally:
        gstore.close()

    # Mock LLM caller returning 6 cases across the 3 domains + intentional sanity flaws
    async def _mock_resolve_qa_llm_caller():
        async def _caller(_prompt: str) -> str:
            return json.dumps(
                [
                    {
                        "title": "Register new patient demographics successfully",
                        "priority": "P1",
                        "severity": "high",
                        "category": "happy_path",
                        "preconditions": ["Staff logged in"],
                        "steps": ["Call RegisterPatient on PatientController", "Save demographics"],
                        "expected_result": "Patient record created with HTTP 201.",
                    },
                    {
                        "title": "Reject invalid patient registration with duplicate ID",
                        "priority": "P0",
                        "severity": "critical",
                        "category": "negative",
                        "preconditions": ["Existing patient in PatientDemographicsRepo"],
                        "steps": ["Enter the correct valid patient data and submit"],
                        "expected_result": "HTTP 409 Conflict returned.",
                    },
                    {
                        "title": "Book outpatient appointment slot with doctor",
                        "priority": "P1",
                        "severity": "high",
                        "category": "happy_path",
                        "preconditions": ["Doctor schedule open"],
                        "steps": ["Call BookAppointmentSlot via AppointmentController"],
                        "expected_result": "Appointment confirmed.",
                    },
                    {
                        "title": "Detect overlapping appointment slot conflict",
                        "priority": "P1",
                        "severity": "high",
                        "category": "negative",
                        "preconditions": ["Slot 09:00 already booked"],
                        "steps": ["Invoke AppointmentConflictChecker with overlapping slot"],
                        "expected_result": "",
                    },
                    {
                        "title": "Calculate insurance billing copay with 2% fee capped at 50,000 VND",
                        "priority": "P0",
                        "severity": "critical",
                        "category": "boundary",
                        "preconditions": ["Fee rate 2% capped at 50,000 VND"],
                        "steps": ["Call CalculateInsuranceCopay on 5,000,000 VND claim"],
                        "expected_result": "Fee is 100,000 VND.",
                    },
                    {
                        "title": "Submit verified insurance billing claim",
                        "priority": "P1",
                        "severity": "medium",
                        "category": "happy_path",
                        "preconditions": ["Invoice finalized"],
                        "steps": ["Call SubmitInsuranceClaim via InsuranceBillingController"],
                        "expected_result": "Claim status set to Submitted.",
                    },
                ]
            )

        return _caller, "ollama:qwen3.5:35b-a3b"

    monkeypatch.setattr(qa_uat_routes, "_resolve_qa_llm_caller", _mock_resolve_qa_llm_caller)

    resp = client.post(
        "/qa/generate-testcases",
        json={
            "project_id": proj,
            "doc_keys": ["emr_clinical_flows"],
            "doc_versions": {"emr_clinical_flows": "v1.0.0"},
            "branch": "main",
            "prompt": "Patient registration Appointment scheduling Insurance billing",
            "include_source_code": True,
            "use_llm": True,
            "max_cases": 10,
        },
        headers=qc_hdr,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()

    assert data["total"] == 6
    assert len(data["testcases"]) == 6
    assert "sanity_warnings" in data
    assert len(data["source_symbols"]) >= 6  # project-level candidate pool

    # Verify per-testcase symbol diversity (<= 4 symbols, domain-specific, NOT identical pool)
    sym_sets = []
    for tc in data["testcases"]:
        syms = tc["source_symbols"]
        assert 1 <= len(syms) <= 4, f"Expected 1..4 symbols for {tc['title']!r}, got {syms}"
        sym_sets.append(tuple(sorted(syms)))

    assert len(set(sym_sets)) >= 3, f"Expected distinct per-domain source_symbols across cases, got {sym_sets}"
    assert all("patient" in s.lower() for s in data["testcases"][0]["source_symbols"])
    assert all("appointment" in s.lower() for s in data["testcases"][2]["source_symbols"])
    assert all(("insurance" in s.lower() or "billing" in s.lower()) for s in data["testcases"][4]["source_symbols"])

    # Verify sanity_warnings surfaced both at top-level and per-testcase without dropping cases
    top_codes = {w["code"] for w in data["sanity_warnings"]}
    assert "NEGATIVE_STEP_CONTRADICTION" in top_codes
    assert "MISSING_EXPECTED_RESULT" in top_codes
    assert "CAP_BOUNDARY_CHECK_HINT" in top_codes
    assert data["testcases"][0]["sanity_warnings"] == []
