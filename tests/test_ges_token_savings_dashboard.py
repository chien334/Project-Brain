"""Comprehensive QA tests for GES Token Savings, Cache & Quota Cap Dashboard.

Covers:
- ``GET /audit/token-savings`` global admin summary across mixed distilled,
  ``off``, and legacy audit log rows (plus window cutoff, endpoint filtering,
  and cached-token clamping).
- ``by_project`` ordering and ``project_id`` filtering preserving
  ``available_projects``.
- ``by_user`` enrichment (``display_name``, ``role_preset``,
  ``daily_token_cap`` from ``user_llm_policies`` vs ``role_definitions``
  fallback, ``today_tokens``, ``cap_used_pct``, ``rpm_cap``, ``tpm_cap``,
  ``max_concurrent_requests``, ``llm_enabled``).
- Strict RBAC: unauthenticated ``401``, ``developer`` ``403``, ``pm`` scoped
  strictly to own project (``403`` on foreign project, ``'unassigned'``, and
  ``'__none__'``; empty ``scoped_projects`` -> empty ``200`` payload),
  ``auditor`` global read ``200``, and zero raw prompt/response/secret fields.
- Input validation: ``days=1/7/30/90`` OK, ``days=0/91`` -> ``422``,
  ``username`` LIKE wildcard escaping (``%``, ``_``, ``!``), control char
  ``\\x00`` -> ``400``, and invalid ``project_id`` -> ``400``.
- Static UI / air-gap / XSS checks and ``node --check`` on
  ``audit_console.js`` and ``admin_gateway_console.js``.

All tests execute in isolated temporary SQLite databases (never mutating live PG).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict

import pytest

from ges_helpers import login_session, make_ges_client, seed_account

from projectbrain.gateway.config import get_gateway_settings
from projectbrain.gateway.db_tx import atomic_txn, execute_rowcount
from projectbrain.gateway.proxy import write_audit
from projectbrain.gateway.quota import record_usage, utc_today
from projectbrain.server.routes import admin_gateway as admin_gateway_routes

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_ROOT = REPO_ROOT / "src" / "projectbrain" / "server" / "static"

_CDN_RE = re.compile(
    r"https?://(?:cdn\.|unpkg\.|cdnjs\.|fonts\.googleapis|fonts\.gstatic|jsdelivr)",
    re.I,
)
_INLINE_EVENT_ATTR_RE = re.compile(
    r"(?<!\.)\bon(?:click|change|input|submit|load|error|focus|blur|keyup|keydown|"
    r"mousedown|mouseup|mouseover|mouseout|dblclick|contextmenu)\s*=\s*[\"']",
    re.I,
)
_FORBIDDEN_RESPONSE_KEYS = {
    "input_json",
    "output_json",
    "prompt",
    "prompts",
    "response",
    "responses",
    "messages",
    "api_key",
    "secret",
    "password",
    "password_hash",
    "token_hash",
    "access_token",
    "refresh_token",
    "raw_key",
}


def _bearer(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _collect_keys(obj: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(str(k).lower())
            keys.update(_collect_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            keys.update(_collect_keys(item))
    return keys


def _upsert_user_llm_policy(
    username: str,
    *,
    llm_enabled: int = 1,
    daily_token_limit: int | None = None,
    rpm_limit: int | None = None,
    tpm_limit: int | None = None,
    max_concurrent_requests: int | None = None,
) -> None:
    now = int(time.time())
    with atomic_txn():
        execute_rowcount(
            """
            INSERT INTO user_llm_policies (
                username, llm_enabled, rpm_limit, tpm_limit,
                daily_token_limit, max_concurrent_requests,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(username) DO UPDATE SET
                llm_enabled = excluded.llm_enabled,
                rpm_limit = excluded.rpm_limit,
                tpm_limit = excluded.tpm_limit,
                daily_token_limit = excluded.daily_token_limit,
                max_concurrent_requests = excluded.max_concurrent_requests,
                updated_at = excluded.updated_at
            """,
            (
                username,
                llm_enabled,
                rpm_limit,
                tpm_limit,
                daily_token_limit,
                max_concurrent_requests,
                now,
                now,
            ),
        )


def _seed_token_savings_fixture(
    *,
    include_masked_preview_canary: bool = False,
) -> Dict[str, Any]:
    """Seed accounts, policies, mixed audit logs, and today's usage rows."""
    seed_account("admin", role_preset="admin", display_name="Root Admin")
    seed_account(
        "auditor_global",
        role_preset="auditor",
        allowed_projects="*",
        display_name="Global Auditor",
    )
    seed_account(
        "pm_alpha",
        role_preset="pm",
        allowed_projects=["proj-alpha"],
        display_name="Alpha PM",
    )
    seed_account(
        "pm_none",
        role_preset="pm",
        allowed_projects="__none__",
        display_name="Unscoped PM",
    )
    # Dev 1: explicit user_llm_policies override
    seed_account(
        "dev_override",
        role_preset="developer",
        allowed_projects=["proj-alpha", "proj-beta"],
        display_name="Override Developer",
    )
    _upsert_user_llm_policy(
        "dev_override",
        llm_enabled=1,
        daily_token_limit=20000,
        rpm_limit=15,
        tpm_limit=40000,
        max_concurrent_requests=3,
    )
    # Dev 2: no user_llm_policies row -> falls back to role_definitions ('developer')
    seed_account(
        "dev_fallback",
        role_preset="developer",
        allowed_projects=["proj-alpha"],
        display_name="Fallback Developer",
    )
    with atomic_txn():
        execute_rowcount("DELETE FROM user_llm_policies WHERE username = ?", ("dev_fallback",))
        execute_rowcount(
            """
            UPDATE role_definitions
            SET llm_enabled = 1,
                default_daily_token_limit = 50000,
                default_rpm_limit = 30,
                default_tpm_limit = 90000,
                default_max_concurrent = 4
            WHERE role_id = 'developer'
            """
        )

    # Accounts with special LIKE wildcard characters to verify escaping
    seed_account(
        "dev_a_1",
        role_preset="developer",
        allowed_projects=["proj-beta"],
        display_name="Wildcard Underscore",
    )
    seed_account(
        "devXa1",
        role_preset="developer",
        allowed_projects=["proj-beta"],
        display_name="Should Not Match Underscore",
    )
    seed_account(
        "dev%pct",
        role_preset="developer",
        allowed_projects=["proj-beta"],
        display_name="Wildcard Percent",
    )

    now = int(time.time())
    today = utc_today()
    settings = get_gateway_settings()
    canary = "CANARY_RAW_PROMPT_MUST_NOT_LEAK_9f8e7d"

    # 1. proj-alpha / dev_override: distilled request (today)
    write_audit(
        {
            "id": "gwa_ts_1",
            "actor_username": "dev_override",
            "role_preset": "developer",
            "project_id": "proj-alpha",
            "endpoint": "/v1/chat/completions",
            "model_alias": "ges-coder-fast",
            "prompt_tokens": 600,
            "completion_tokens": 200,
            "total_tokens": 800,
            "cached_tokens": 300,
            "context_profile": "balanced",
            "context_tokens_before": 1000,
            "context_tokens_after": 600,
            "context_deduped_tools": 2,
            "context_enriched": 1,
            "input_json": {"messages": [{"role": "user", "content": canary}]}
            if include_masked_preview_canary
            else None,
            "output_json": {"content": f"response {canary}"}
            if include_masked_preview_canary
            else None,
            "created_at": now - 60,
        },
        settings=settings,
    )

    # 2. proj-alpha / dev_fallback: context_profile='off' (today)
    write_audit(
        {
            "id": "gwa_ts_2",
            "actor_username": "dev_fallback",
            "role_preset": "developer",
            "project_id": "proj-alpha",
            "endpoint": "/v1/chat/completions",
            "model_alias": "ges-coder-fast",
            "prompt_tokens": 400,
            "completion_tokens": 100,
            "total_tokens": 500,
            "cached_tokens": 100,
            "context_profile": "off",
            "context_tokens_before": 400,
            "context_tokens_after": 400,
            "context_deduped_tools": 0,
            "context_enriched": 0,
            "created_at": now - 120,
        },
        settings=settings,
    )

    # 3. proj-beta / dev_override: legacy row (NULL context columns, 3 days ago)
    #    Also tests cached_tokens > prompt_tokens clamping (999 clamped to 500)
    write_audit(
        {
            "id": "gwa_ts_3",
            "actor_username": "dev_override",
            "role_preset": "developer",
            "project_id": "proj-beta",
            "endpoint": "/v1/chat/completions",
            "model_alias": "ges-coder-fast",
            "prompt_tokens": 500,
            "completion_tokens": 100,
            "total_tokens": 600,
            "cached_tokens": 999,
            "context_profile": None,
            "context_tokens_before": None,
            "context_tokens_after": None,
            "context_deduped_tools": 0,
            "context_enriched": 0,
            "created_at": now - (3 * 86400),
        },
        settings=settings,
    )

    # 4. proj-gamma / dev_override: distilled request (2 days ago, smaller tokens_before)
    write_audit(
        {
            "id": "gwa_ts_4",
            "actor_username": "dev_override",
            "role_preset": "developer",
            "project_id": "proj-gamma",
            "endpoint": "/v1/chat/completions",
            "model_alias": "ges-coder-fast",
            "prompt_tokens": 200,
            "completion_tokens": 50,
            "total_tokens": 250,
            "cached_tokens": 0,
            "context_profile": "aggressive",
            "context_tokens_before": 300,
            "context_tokens_after": 200,
            "context_deduped_tools": 1,
            "context_enriched": 0,
            "created_at": now - (2 * 86400),
        },
        settings=settings,
    )

    # 5. unassigned / dev_a_1 (blank project_id, today)
    write_audit(
        {
            "id": "gwa_ts_5",
            "actor_username": "dev_a_1",
            "role_preset": "developer",
            "project_id": "",
            "endpoint": "/v1/chat/completions",
            "model_alias": "ges-coder-fast",
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "total_tokens": 150,
            "cached_tokens": 50,
            "context_profile": "balanced",
            "context_tokens_before": 100,
            "context_tokens_after": 100,
            "context_deduped_tools": 1,
            "context_enriched": 0,
            "created_at": now - 180,
        },
        settings=settings,
    )

    # 6. proj-beta / devXa1 (today) - must NOT match username='dev_a_'
    write_audit(
        {
            "id": "gwa_ts_6",
            "actor_username": "devXa1",
            "role_preset": "developer",
            "project_id": "proj-beta",
            "endpoint": "/v1/chat/completions",
            "model_alias": "ges-coder-fast",
            "prompt_tokens": 50,
            "completion_tokens": 20,
            "total_tokens": 70,
            "cached_tokens": 0,
            "created_at": now - 200,
        },
        settings=settings,
    )

    # 7. proj-beta / dev%pct (today) - matches literal '%' search only
    write_audit(
        {
            "id": "gwa_ts_7",
            "actor_username": "dev%pct",
            "role_preset": "developer",
            "project_id": "proj-beta",
            "endpoint": "/v1/chat/completions",
            "model_alias": "ges-coder-fast",
            "prompt_tokens": 50,
            "completion_tokens": 30,
            "total_tokens": 80,
            "cached_tokens": 10,
            "created_at": now - 240,
        },
        settings=settings,
    )

    # Excluded rows:
    # - non-chat endpoint (/v1/embeddings)
    write_audit(
        {
            "id": "gwa_ts_excl_embed",
            "actor_username": "dev_override",
            "role_preset": "developer",
            "project_id": "proj-alpha",
            "endpoint": "/v1/embeddings",
            "model_alias": "ges-embed-local",
            "prompt_tokens": 9000,
            "completion_tokens": 0,
            "total_tokens": 9000,
            "created_at": now - 30,
        },
        settings=settings,
    )
    # - expired outside 7d window (20 days ago, visible when days=30 or days=90)
    write_audit(
        {
            "id": "gwa_ts_old_20d",
            "actor_username": "dev_override",
            "role_preset": "developer",
            "project_id": "proj-alpha",
            "endpoint": "/v1/chat/completions",
            "model_alias": "ges-coder-fast",
            "prompt_tokens": 200,
            "completion_tokens": 50,
            "total_tokens": 250,
            "cached_tokens": 50,
            "context_profile": "balanced",
            "context_tokens_before": 400,
            "context_tokens_after": 200,
            "context_deduped_tools": 3,
            "context_enriched": 0,
            "created_at": now - (20 * 86400),
        },
        settings=settings,
    )

    # Seed today's usage in gateway_usage_daily
    record_usage(
        today,
        "dev_override",
        "proj-alpha",
        "ges-coder-fast",
        prompt_tokens=3000,
        completion_tokens=2000,
        total_tokens=5000,
        status="ok",
    )
    record_usage(
        today,
        "dev_fallback",
        "proj-alpha",
        "ges-coder-fast",
        prompt_tokens=6000,
        completion_tokens=4000,
        total_tokens=10000,
        status="ok",
    )

    return {"canary": canary, "today": today}


def test_admin_global_summary_mixed_rows_and_no_secret_leak(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with make_ges_client(
        monkeypatch, tmp_path, local_only=True, audit_mode="masked_preview"
    ) as (client, _):
        seeded = _seed_token_savings_fixture(include_masked_preview_canary=True)
        headers = _bearer(login_session(client, "admin"))

        resp = client.get("/audit/token-savings?days=7", headers=headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()

        assert data["status"] == "success"
        assert data["scope"] == "global"
        assert data["days"] == 7
        assert data["today_utc"] == seeded["today"]
        assert data["available_projects"] == [
            "proj-alpha",
            "proj-beta",
            "proj-gamma",
            "unassigned",
        ]

        # Expected sums over rows gwa_ts_1..gwa_ts_7:
        # requests = 7
        # distilled = gwa_ts_1 (saved 400), gwa_ts_4 (saved 100), gwa_ts_5 (deduped 1) => 3
        # tokens_before = 1000 + 400 + 500 + 300 + 100 + 50 + 50 = 2400
        # tokens_after  = 600  + 400 + 500 + 200 + 100 + 50 + 50 = 1900
        # tokens_saved  = 400  + 0   + 0   + 100 + 0   + 0  + 0  = 500
        # prompt_tokens = 600  + 400 + 500 + 200 + 100 + 50 + 50 = 1900
        # completion    = 200  + 100 + 100 + 50  + 50  + 20 + 30 = 550
        # total_tokens  = 800  + 500 + 600 + 250 + 150 + 70 + 80 = 2450
        # cached_tokens = 300  + 100 + 500 (clamped) + 0 + 50 + 0 + 10 = 960
        # deduped_tools = 2 + 0 + 0 + 1 + 1 + 0 + 0 = 4
        # enriched      = 1
        # active_users  = {dev_override, dev_fallback, dev_a_1, devXa1, dev%pct} = 5
        summary = data["summary"]
        assert summary["total_requests"] == 7
        assert summary["distilled_requests"] == 3
        assert summary["active_projects"] == 4
        assert summary["active_users"] == 5
        assert summary["tokens_before_total"] == 2400
        assert summary["tokens_after_total"] == 1900
        assert summary["tokens_saved_total"] == 500
        assert summary["saved_pct"] == round(500 * 100.0 / 2400, 1)
        assert summary["prompt_tokens_total"] == 1900
        assert summary["completion_tokens_total"] == 550
        assert summary["total_tokens"] == 2450
        assert summary["cached_tokens_total"] == 960
        assert summary["cache_hit_pct"] == round(960 * 100.0 / 1900, 1)
        assert summary["deduped_tools_total"] == 4
        assert summary["enriched_requests"] == 1

        # Zero raw prompt/response/secret fields or canary text anywhere in JSON
        assert _collect_keys(data).isdisjoint(_FORBIDDEN_RESPONSE_KEYS)
        assert seeded["canary"] not in json.dumps(data)


def test_by_project_ordering_and_filter_preserves_available_projects(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        _seed_token_savings_fixture()
        headers = _bearer(login_session(client, "admin"))

        resp_all = client.get("/audit/token-savings?days=7", headers=headers)
        assert resp_all.status_code == 200
        projects = resp_all.json()["by_project"]
        assert [p["project_id"] for p in projects] == [
            "proj-alpha",  # 1400 before
            "proj-beta",   # 600 before
            "proj-gamma",  # 300 before
            "unassigned",  # 100 before
        ]
        assert projects[0]["tokens_before"] == 1400
        assert projects[0]["tokens_after"] == 1000
        assert projects[0]["tokens_saved"] == 400
        assert projects[0]["active_users"] == 2
        assert projects[1]["cached_tokens"] == 510  # 500 clamped + 10

        # Filtering by project_id narrows summary/by_project/by_user while preserving available_projects
        resp_filtered = client.get(
            "/audit/token-savings?days=7&project_id=proj-alpha", headers=headers
        )
        assert resp_filtered.status_code == 200
        filt = resp_filtered.json()
        assert filt["project_id"] == "proj-alpha"
        assert filt["available_projects"] == [
            "proj-alpha",
            "proj-beta",
            "proj-gamma",
            "unassigned",
        ]
        assert [p["project_id"] for p in filt["by_project"]] == ["proj-alpha"]
        assert filt["summary"]["tokens_before_total"] == 1400
        assert filt["summary"]["tokens_saved_total"] == 400
        assert filt["summary"]["active_projects"] == 1
        assert filt["summary"]["active_users"] == 2

        # Filter specifically for 'unassigned'
        resp_unassigned = client.get(
            "/audit/token-savings?days=7&project_id=unassigned", headers=headers
        )
        assert resp_unassigned.status_code == 200
        unassigned_data = resp_unassigned.json()
        assert [p["project_id"] for p in unassigned_data["by_project"]] == ["unassigned"]
        assert unassigned_data["summary"]["total_requests"] == 1
        assert unassigned_data["available_projects"] == [
            "proj-alpha",
            "proj-beta",
            "proj-gamma",
            "unassigned",
        ]


def test_by_user_enrichment_policy_override_and_role_definition_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        _seed_token_savings_fixture()
        headers = _bearer(login_session(client, "admin"))

        resp = client.get(
            "/audit/token-savings?days=7&project_id=proj-alpha", headers=headers
        )
        assert resp.status_code == 200
        users = {u["username"]: u for u in resp.json()["by_user"]}
        assert set(users.keys()) == {"dev_override", "dev_fallback"}

        # Policy override from user_llm_policies
        override = users["dev_override"]
        assert override["display_name"] == "Override Developer"
        assert override["role_preset"] == "developer"
        assert override["daily_token_cap"] == 20000
        assert override["today_tokens"] == 5000
        assert override["cap_used_pct"] == 25.0
        assert override["rpm_cap"] == 15
        assert override["tpm_cap"] == 40000
        assert override["max_concurrent_requests"] == 3
        assert override["llm_enabled"] is True
        assert override["tokens_before"] == 1000
        assert override["tokens_after"] == 600
        assert override["tokens_saved"] == 400
        assert override["saved_pct"] == 40.0
        assert override["cached_tokens"] == 300
        assert override["cache_hit_pct"] == 50.0
        assert override["deduped_tools"] == 2

        # Fallback from role_definitions when no user_llm_policies row exists
        fallback = users["dev_fallback"]
        assert fallback["display_name"] == "Fallback Developer"
        assert fallback["role_preset"] == "developer"
        assert fallback["daily_token_cap"] == 50000
        assert fallback["today_tokens"] == 10000
        assert fallback["cap_used_pct"] == 20.0
        assert fallback["rpm_cap"] == 30
        assert fallback["tpm_cap"] == 90000
        assert fallback["max_concurrent_requests"] == 4
        assert fallback["llm_enabled"] is True
        assert fallback["tokens_before"] == 400
        assert fallback["tokens_after"] == 400
        assert fallback["tokens_saved"] == 0
        assert fallback["saved_pct"] == 0.0
        assert fallback["cached_tokens"] == 100
        assert fallback["cache_hit_pct"] == 25.0


def test_rbac_matrix_unauth_dev_pm_auditor_and_empty_scope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        _seed_token_savings_fixture()

        # 1. Unauthenticated -> 401
        assert client.get("/audit/token-savings").status_code == 401

        # 2. Developer -> 403
        dev_headers = _bearer(login_session(client, "dev_override"))
        assert client.get("/audit/token-savings", headers=dev_headers).status_code == 403
        client.post("/auth/logout", headers=dev_headers)

        # 3. PM with __none__ -> 403
        pm_none_headers = _bearer(login_session(client, "pm_none"))
        assert client.get("/audit/token-savings", headers=pm_none_headers).status_code == 403
        client.post("/auth/logout", headers=pm_none_headers)

        # 4. PM scoped to proj-alpha -> 200 strictly scoped, 403 on foreign & 'unassigned'
        pm_headers = _bearer(login_session(client, "pm_alpha"))
        pm_resp = client.get("/audit/token-savings?days=7", headers=pm_headers)
        assert pm_resp.status_code == 200
        pm_data = pm_resp.json()
        assert pm_data["scope"] == "project"
        assert pm_data["available_projects"] == ["proj-alpha"]
        assert [p["project_id"] for p in pm_data["by_project"]] == ["proj-alpha"]
        assert all(u["project_id"] == "proj-alpha" for u in pm_data["by_user"])
        assert "proj-beta" not in json.dumps(pm_data)
        assert "proj-gamma" not in json.dumps(pm_data)
        assert "unassigned" not in json.dumps(pm_data)

        assert (
            client.get(
                "/audit/token-savings?project_id=proj-beta", headers=pm_headers
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/audit/token-savings?project_id=unassigned", headers=pm_headers
            ).status_code
            == 403
        )
        # 5. Defensive empty scoped_projects -> empty 200 response
        #    (send valid session header to pass REST auth middleware)
        with monkeypatch.context() as mp:
            mp.setattr(
                admin_gateway_routes,
                "_require_audit_reader",
                lambda _req: {
                    "username": "pm_empty_scope",
                    "role": "pm",
                    "is_global": False,
                    "scoped_projects": set(),
                },
            )
            empty_resp = client.get("/audit/token-savings?days=7", headers=pm_headers)
            assert empty_resp.status_code == 200
            empty_data = empty_resp.json()
            assert empty_data["scope"] == "project"
            assert empty_data["by_project"] == []
            assert empty_data["by_user"] == []
            assert empty_data["available_projects"] == []
            assert empty_data["summary"]["total_requests"] == 0
            assert empty_data["summary"]["active_projects"] == 0
            assert empty_data["summary"]["active_users"] == 0
        client.post("/auth/logout", headers=pm_headers)

        # 6. Global Auditor -> 200 with all projects
        aud_headers = _bearer(login_session(client, "auditor_global"))
        aud_resp = client.get("/audit/token-savings?days=7", headers=aud_headers)
        assert aud_resp.status_code == 200
        aud_data = aud_resp.json()
        assert aud_data["scope"] == "global"
        assert aud_data["summary"]["active_projects"] == 4
        assert _collect_keys(aud_data).isdisjoint(_FORBIDDEN_RESPONSE_KEYS)


def test_input_validation_days_like_escaping_and_control_chars(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        _seed_token_savings_fixture()
        headers = _bearer(login_session(client, "admin"))

        # Valid days windows: 1, 7, 30, 90
        counts: Dict[int, int] = {}
        for d in (1, 7, 30, 90):
            r = client.get(f"/audit/token-savings?days={d}", headers=headers)
            assert r.status_code == 200, f"days={d} failed: {r.text}"
            counts[d] = r.json()["summary"]["total_requests"]
        # days=1 excludes 2d, 3d, and 20d rows -> 5 rows today
        assert counts[1] == 5
        # days=7 includes 2d & 3d rows, excludes 20d row -> 7 rows
        assert counts[7] == 7
        # days=30 and days=90 include 20d row -> 8 rows
        assert counts[30] == 8
        assert counts[90] == 8

        # Out-of-bounds days -> 422
        assert client.get("/audit/token-savings?days=0", headers=headers).status_code == 422
        assert client.get("/audit/token-savings?days=91", headers=headers).status_code == 422

        # LIKE wildcard escaping: '%' must NOT match all users
        r_pct = client.get(
            "/audit/token-savings", params={"days": 7, "username": "%"}, headers=headers
        )
        assert r_pct.status_code == 200
        pct_users = {u["username"] for u in r_pct.json()["by_user"]}
        assert pct_users == {"dev%pct"}

        # LIKE wildcard escaping: '_' must NOT act as single-char wildcard
        r_under = client.get(
            "/audit/token-savings",
            params={"days": 7, "username": "dev_a_"},
            headers=headers,
        )
        assert r_under.status_code == 200
        under_users = {u["username"] for u in r_under.json()["by_user"]}
        assert under_users == {"dev_a_1"}
        assert "devXa1" not in under_users

        # Control char \x00 in username -> 400
        r_nul = client.get(
            "/audit/token-savings",
            params={"days": 7, "username": "dev\x00bad"},
            headers=headers,
        )
        assert r_nul.status_code == 400

        # Invalid project_id format -> 400
        r_bad_proj = client.get(
            "/audit/token-savings",
            params={"days": 7, "project_id": "../etc/passwd"},
            headers=headers,
        )
        assert r_bad_proj.status_code == 400


@pytest.mark.parametrize(
    "rel_path,required_tokens",
    (
        (
            "modules/audit_console.js",
            (
                "ges-aud-savings-summary",
                "ges-aud-savings-projects",
                "ges-aud-savings-users",
                "escapeHTML",
            ),
        ),
        (
            "modules/admin_gateway_console.js",
            (
                "ges-gw-sc-audit-link",
                "/app/admin/audit?tab=usage",
                "escapeHTML",
            ),
        ),
    ),
)
def test_ui_static_airgap_xss_and_syntax_hygiene(
    rel_path: str, required_tokens: tuple[str, ...]
) -> None:
    target = STATIC_ROOT / rel_path
    src = target.read_text(encoding="utf-8")

    for token in required_tokens:
        assert token in src, f"Missing '{token}' in {rel_path}"

    # Zero decorative animations / keyframes
    assert not re.findall(r"@keyframes\s+[A-Za-z0-9_-]+", src), (
        f"Found @keyframes in {rel_path}"
    )
    assert not re.findall(r"animation(?:-name)?\s*:", src), (
        f"Found CSS animation property in {rel_path}"
    )

    # Zero external CDN URLs and zero inline HTML event handlers
    assert not _CDN_RE.findall(src), f"Found CDN URL in {rel_path}"
    assert not _INLINE_EVENT_ATTR_RE.findall(src), (
        f"Found inline event handler in {rel_path}"
    )

    node_bin = shutil.which("node")
    if node_bin:
        proc = subprocess.run(
            [node_bin, "--check", str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"node --check failed for {rel_path}:\n{proc.stderr}"
