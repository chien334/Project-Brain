"""Comprehensive Stage 4 QA tests for GES ODC Air-Gap, DLP, and Audit Hygiene (GES-43).

Covers formal invariants from ``docs/specs/ges-odc-gateway-ecosystem.spec.md``:
- **INV-10**: ODC Local-Only Air-Gap Lock (auth hard-lock, gateway settings lock,
  cloud LLM/embedding rejection, upstream internal URL allowlist / IMDS / obfuscated IP /
  DNS rebinding / redirect suppression, external connectors & public tracker block,
  default admin seed token guard).
- **INV-11**: Gateway DLP Secret Masking & Hard-Block (pre-call hard-block before
  upstream dispatch, audit log hygiene, non-blocking masking, placeholder handling,
  custom project DLP patterns & ReDoS rejection, header/body anti-spoofing).
- **INV-12 & T-15**: Audit Log Hygiene (`metadata_only` vs `masked_preview`),
  retention purge, role/project-scoped `/audit/*` endpoints with zero foreign/secret
  leakage, `PB_PROJECT_DB_PREFIX` physical tenant DB isolation, and Onboarding Kit hygiene.

All tests execute in isolated temporary SQLite environments (never mutating live PG).
"""

from __future__ import annotations

import json
import re
import socket
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from ges_helpers import (
    login_session,
    make_ges_client,
    make_ges_env,
    rotate_admin_token,
    seed_account,
)
from ges_mock_upstream import MockLMStudioServer

from projectbrain.ai.runtime_settings import (
    sync_ai_settings_from_db,
    test_ai_provider as run_test_ai_provider,
    update_ai_settings,
)
from projectbrain.core.db import db
from projectbrain.core.tenant_manager import sanitize_project_db_name
from projectbrain.gateway.config import get_gateway_settings
from projectbrain.gateway.dlp import (
    compile_custom_patterns,
    is_placeholder,
    mask_object,
    mask_text,
    scan_blocking_secrets,
)
from projectbrain.gateway.oauth_service import issue_gateway_key
from projectbrain.gateway.proxy import write_audit
from projectbrain.gateway.quota import record_usage, utc_today
from projectbrain.gateway.validators import (
    UpstreamURLValidationError,
    validate_internal_upstream_url,
)
from projectbrain.plugins import reset_default_registry
from projectbrain.server.routes import auth as auth_routes
from projectbrain.server.routes.plugins_v3 import (
    _enforce_odc_tracker_url,
    _get_registry_and_bind_db,
    _resolve_tracker_plugin,
)


# ---------------------------------------------------------------------------
# Local Test Helpers
# ---------------------------------------------------------------------------


def _bearer(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _seed_rotated_admin(client: TestClient) -> Tuple[str, str]:
    """Ensure admin exists with known password and rotated non-seed token."""
    seed_account("admin", role_preset="admin", rotate_seed=False)
    sess = login_session(client, "admin")
    rotated_tok = rotate_admin_token(client, sess)
    return sess, rotated_tok


def _setup_gateway_for_mock(
    client: TestClient,
    admin_headers: Dict[str, str],
    mock_srv: MockLMStudioServer,
    *,
    project_id: str = "ges-alpha",
    dev_username: str = "dev_alpha",
    block_secrets: bool = True,
    custom_dlp_patterns: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Register mock LM Studio upstream, chat & embed aliases, policy, and dev key."""
    up_resp = client.post(
        "/admin/gateway/upstreams",
        headers=admin_headers,
        json={
            "upstream_id": "mock-lms",
            "display_name": "Mock Mac Mini LM Studio",
            "base_url": mock_srv.base_url,
            "max_concurrent_requests": 2,
            "max_queue_size": 10,
        },
    )
    assert up_resp.status_code == 201, up_resp.text

    chat_alias = client.post(
        "/admin/gateway/models",
        headers=admin_headers,
        json={
            "alias_id": "ges-coder-fast",
            "display_name": "GES Coder Fast",
            "upstream_id": "mock-lms",
            "upstream_model_name": "qwen3-coder-30b-a3b-mlx",
            "model_type": "chat",
            "min_role_tier": "trainee",
            "is_enabled": True,
        },
    )
    assert chat_alias.status_code == 201, chat_alias.text

    embed_alias = client.post(
        "/admin/gateway/models",
        headers=admin_headers,
        json={
            "alias_id": "ges-embed-local",
            "display_name": "GES Embed Local",
            "upstream_id": "mock-lms",
            "upstream_model_name": "nomic-embed-text-v1.5",
            "model_type": "embedding",
            "min_role_tier": "trainee",
            "is_enabled": True,
        },
    )
    assert embed_alias.status_code == 201, embed_alias.text

    policy_body: Dict[str, Any] = {
        "display_name": f"Policy {project_id}",
        "allow_all_models": False,
        "allowed_models": ["ges-coder-fast", "ges-embed-local"],
        "max_rpm_limit": 60,
        "max_tpm_limit": 200000,
        "max_daily_token_limit": 2000000,
        "max_key_ttl_days": 30,
        "block_secrets": block_secrets,
    }
    if custom_dlp_patterns is not None:
        policy_body["custom_dlp_patterns"] = custom_dlp_patterns

    pol_resp = client.put(
        f"/admin/gateway/project-policies/{project_id}",
        headers=admin_headers,
        json=policy_body,
    )
    assert pol_resp.status_code == 200, pol_resp.text

    dev = seed_account(
        dev_username,
        role_preset="developer",
        allowed_projects=[project_id],
        primary_project_id=project_id,
    )
    raw_gw_key, key_meta = issue_gateway_key(
        dev_username,
        project_id=project_id,
        ttl_seconds=3600,
        issued_by="admin",
        client_type="codevista-cli",
    )
    return {
        "dev": dev,
        "gw_key": raw_gw_key,
        "key_meta": key_meta,
        "chat_alias": "ges-coder-fast",
        "embed_alias": "ges-embed-local",
    }


def _fetch_gateway_audit_rows() -> List[Dict[str, Any]]:
    return db.fetchall("SELECT * FROM gateway_audit_logs ORDER BY created_at DESC, id DESC")


def _fetch_auth_audit_events(event_type: str) -> List[Dict[str, Any]]:
    return db.fetchall(
        "SELECT * FROM auth_audit_logs WHERE event_type = ? ORDER BY id DESC",
        (event_type,),
    )


# ===========================================================================
# INV-10: ODC Local-Only Air-Gap Lock
# ===========================================================================


def test_inv10_auth_config_register_and_settings_locked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """PB_ODC_LOCAL_ONLY=true forces allow_registration=False, require_rest_auth=True,
    rejects POST /auth/register (403), and blocks weakening PUT /auth/settings (403)."""
    with make_ges_client(
        monkeypatch,
        tmp_path,
        local_only=True,
        extra_env={
            # Attempt to relax auth via env — ODC lock must win!
            "PB_ALLOW_REGISTRATION": "true",
            "PB_REQUIRE_REST_AUTH": "false",
        },
    ) as (client, _):
        _, admin_tok = _seed_rotated_admin(client)
        admin_h = _bearer(admin_tok)

        # GET /auth/config must report hard-locked values
        cfg_resp = client.get("/auth/config")
        assert cfg_resp.status_code == 200
        cfg = cfg_resp.json()
        assert cfg["allow_registration"] is False
        assert cfg["require_rest_auth"] is True

        # POST /auth/register -> 403
        reg_resp = client.post(
            "/auth/register",
            json={
                "username": "rogue_signup",
                "password": "Password!1234",
                "email": "rogue@example.com",
            },
        )
        assert reg_resp.status_code == 403, reg_resp.text
        assert "local-only" in reg_resp.text.lower() or "disabled" in reg_resp.text.lower()

        # PUT /auth/settings attempting to enable registration -> 403 + audit row
        enable_reg = client.put(
            "/auth/settings",
            headers=admin_h,
            json={"allow_registration": True},
        )
        assert enable_reg.status_code == 403, enable_reg.text

        # PUT /auth/settings attempting to disable REST auth -> 403 + audit row
        disable_auth = client.put(
            "/auth/settings",
            headers=admin_h,
            json={"require_rest_auth": False},
        )
        assert disable_auth.status_code == 403, disable_auth.text

        blocked_events = _fetch_auth_audit_events("auth_settings_blocked")
        assert len(blocked_events) >= 2
        assert all(ev["status"] == "denied" for ev in blocked_events)

        # Positive: updating non-locked auth setting (session_ttl_hours) succeeds
        ok_resp = client.put(
            "/auth/settings",
            headers=admin_h,
            json={"session_ttl_hours": 12},
        )
        assert ok_resp.status_code == 200, ok_resp.text
        assert ok_resp.json()["session_ttl_hours"] == 12
        assert ok_resp.json()["allow_registration"] is False
        assert ok_resp.json()["require_rest_auth"] is True


def test_inv10_admin_gateway_settings_odc_locked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """PUT /admin/gateway/settings rejects disabling local_only with 403 (odc_locked)
    while allowing non-env-pinned mutable gateway settings."""
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        _, admin_tok = _seed_rotated_admin(client)
        admin_h = _bearer(admin_tok)

        # Attempting to set local_only=False (both field alias and canonical key) -> 403 odc_locked
        for payload in ({"local_only": False}, {"odc.local_only": False}):
            resp = client.put(
                "/admin/gateway/settings",
                headers=admin_h,
                json=payload,
            )
            assert resp.status_code == 403, resp.text
            assert resp.headers.get("X-Error-Code") == "odc_locked"
            assert "odc_locked" in resp.json().get("detail", "")

        # Even if PB_ODC_LOCAL_ONLY env var is unset and lock is set in DB, disabling still returns 403
        monkeypatch.delenv("PB_ODC_LOCAL_ONLY", raising=False)
        resp_db_lock = client.put(
            "/admin/gateway/settings",
            headers=admin_h,
            json={"local_only": False},
        )
        assert resp_db_lock.status_code == 403
        assert resp_db_lock.headers.get("X-Error-Code") == "odc_locked"

        # Env-pinned setting (PB_GATEWAY_BLOCK_SECRETS) also rejected with 403 odc_locked
        resp_pinned = client.put(
            "/admin/gateway/settings",
            headers=admin_h,
            json={"block_secrets": False},
        )
        assert resp_pinned.status_code == 403
        assert resp_pinned.headers.get("X-Error-Code") == "odc_locked"

        # Positive: non-env-pinned setting (audit_retention_days) updates cleanly
        ok_resp = client.put(
            "/admin/gateway/settings",
            headers=admin_h,
            json={"audit_retention_days": 45},
        )
        assert ok_resp.status_code == 200, ok_resp.text
        assert ok_resp.json()["settings"]["audit_retention_days"] == 45
        assert get_gateway_settings().audit_retention_days == 45


@pytest.mark.asyncio
async def test_inv10_cloud_ai_providers_and_embeddings_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Cloud LLM providers (openai, gemini, minimax) and cloud embeddings (openai,
    gemini, minimax, aws) are rejected with 403 in update_ai_settings and test_ai_provider
    (both direct calls and HTTP routes), while local providers remain allowed."""
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        _, admin_tok = _seed_rotated_admin(client)
        admin_h = _bearer(admin_tok)

        # Direct update_ai_settings & test_ai_provider for cloud LLM providers
        for cloud_prov in ("openai", "gemini", "minimax"):
            with pytest.raises(HTTPException) as exc_upd:
                update_ai_settings({"provider": cloud_prov})
            assert exc_upd.value.status_code == 403
            assert "odc_local_only_violation" in str(exc_upd.value.detail)

            with pytest.raises(HTTPException) as exc_tst:
                await run_test_ai_provider({"provider": cloud_prov})
            assert exc_tst.value.status_code == 403
            assert "odc_local_only_violation" in str(exc_tst.value.detail)

            # HTTP routes PUT /pm/ai-settings and POST /pm/ai-settings/test -> 403
            r_put = client.put(
                "/pm/ai-settings",
                headers=admin_h,
                json={"provider": cloud_prov},
            )
            assert r_put.status_code == 403, f"PUT {cloud_prov}: {r_put.text}"

            r_test = client.post(
                "/pm/ai-settings/test",
                headers=admin_h,
                json={"provider": cloud_prov},
            )
            assert r_test.status_code == 403, f"POST test {cloud_prov}: {r_test.text}"

        # Cloud embedding providers rejected in update_ai_settings, test_ai_provider, and HTTP
        for cloud_emb in ("openai", "gemini", "minimax", "aws"):
            with pytest.raises(HTTPException) as exc_emb:
                update_ai_settings({"emb_kind": cloud_emb})
            assert exc_emb.value.status_code == 403

            with pytest.raises(HTTPException) as exc_emb_tst:
                await run_test_ai_provider({"emb_kind": cloud_emb})
            assert exc_emb_tst.value.status_code == 403

            r_put_emb = client.put(
                "/pm/ai-settings",
                headers=admin_h,
                json={"emb_kind": cloud_emb},
            )
            assert r_put_emb.status_code == 403, f"PUT emb {cloud_emb}: {r_put_emb.text}"

        # Positive: local providers and local embeddings accepted
        eff, _ = update_ai_settings({"provider": "local_rag", "emb_kind": "synthetic"})
        assert eff["provider"] == "local_rag"
        assert eff["emb_kind"] == "synthetic"

        r_ok_test = client.post(
            "/pm/ai-settings/test",
            headers=admin_h,
            json={"provider": "local_rag"},
        )
        assert r_ok_test.status_code == 200, r_ok_test.text
        assert r_ok_test.json()["ok"] is True
        assert r_ok_test.json()["provider_used"] == "local_rag"

        eff_gw, _ = update_ai_settings({"provider": "gateway", "emb_kind": "lmstudio"})
        assert eff_gw["provider"] == "gateway"
        assert eff_gw["emb_kind"] == "lmstudio"

        # T-14: Persisted cloud provider/key in auth_settings is stripped on sync_ai_settings_from_db()
        now = int(time.time())
        db.execute(
            "INSERT INTO auth_settings (setting_key, setting_value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT (setting_key) DO UPDATE SET setting_value = EXCLUDED.setting_value",
            ("ai.provider", "openai", now),
        )
        db.execute(
            "INSERT INTO auth_settings (setting_key, setting_value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT (setting_key) DO UPDATE SET setting_value = EXCLUDED.setting_value",
            ("ai.openai_key", "sk-live-secret-should-not-leak-0123456789", now),
        )
        db.commit()
        sync_ai_settings_from_db()
        from projectbrain.core.config import env as core_env

        assert core_env.ai_provider != "openai"
        assert core_env.openai_key == ""


@pytest.mark.parametrize(
    "bad_url,expected_code",
    [
        ("https://api.openai.com/v1", "host_not_internal"),
        ("http://169.254.169.254/latest", "ip_not_permitted"),
        ("http://[fd00:ec2::254]/v1", "ip_not_permitted"),
        ("http://user:pass@192.168.80.10:1234/v1", "credentials_in_url"),
        ("http://2130706433:1234/v1", "ip_not_permitted"),
        ("http://0x7f000001:1234/v1", "ip_not_permitted"),
        ("http://0177.0.0.1:1234/v1", "ip_not_permitted"),
        ("http://8.8.8.8:1234/v1", "ip_not_permitted"),
        ("http://[::ffff:8.8.8.8]:1234/v1", "ip_not_permitted"),
        ("ftp://192.168.80.50:1234/v1", "invalid_scheme"),
    ],
)
def test_inv10_upstream_registration_rejects_disallowed_urls(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bad_url: str,
    expected_code: str,
) -> None:
    """POST /admin/gateway/upstreams rejects public cloud URLs, AWS IPv4/IPv6 IMDS,
    credentials-in-URL, obfuscated decimal/hex/octal IPs, and public IPs with HTTP 400."""
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        _, admin_tok = _seed_rotated_admin(client)
        resp = client.post(
            "/admin/gateway/upstreams",
            headers=_bearer(admin_tok),
            json={
                "upstream_id": "bad-upstream",
                "display_name": "Blocked Upstream",
                "base_url": bad_url,
            },
        )
        assert resp.status_code == 400, f"{bad_url} -> {resp.status_code}: {resp.text}"
        assert resp.headers.get("X-Error-Code") == expected_code

        # Verify audit log recorded upstream_url_rejected
        rejected = _fetch_auth_audit_events("upstream_url_rejected")
        assert len(rejected) >= 1
        assert rejected[0]["status"] == "denied"


def test_inv10_upstream_dns_rebinding_blocked_and_internal_lan_accepted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """DNS rebinding to public/IMDS IPs is rejected with 400 (dns_rebind), PB_ALLOWED_UPSTREAM_HOSTS
    cannot bypass local_only for public IPs, and valid LAN IP/hostname is accepted (201)."""
    with make_ges_client(
        monkeypatch,
        tmp_path,
        local_only=True,
        extra_env={"PB_ALLOWED_UPSTREAM_HOSTS": "api.openai.com"},
    ) as (client, _):
        _, admin_tok = _seed_rotated_admin(client)
        admin_h = _bearer(admin_tok)

        # Positive: RFC1918 LAN IP accepted
        ok_ip = client.post(
            "/admin/gateway/upstreams",
            headers=admin_h,
            json={
                "upstream_id": "macmini-lan",
                "display_name": "Mac Mini M5 Pro",
                "base_url": "http://192.168.80.50:1234/v1/",
            },
        )
        assert ok_ip.status_code == 201, ok_ip.text
        assert ok_ip.json()["upstream"]["base_url"] == "http://192.168.80.50:1234/v1"

        # Negative: DNS rebinding — internal hostname resolving to public IP
        def _rebind_public(host: str, port: Any, *args: Any, **kwargs: Any) -> List[Any]:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]

        monkeypatch.setattr(socket, "getaddrinfo", _rebind_public)
        resp_rebind_pub = client.post(
            "/admin/gateway/upstreams",
            headers=admin_h,
            json={
                "upstream_id": "rebind-pub",
                "display_name": "Rebound Public",
                "base_url": "http://lmstudio.lan:1234/v1",
            },
        )
        assert resp_rebind_pub.status_code == 400, resp_rebind_pub.text
        assert resp_rebind_pub.headers.get("X-Error-Code") == "dns_rebind"

        # Negative: PB_ALLOWED_UPSTREAM_HOSTS=api.openai.com still blocked in local_only mode
        resp_allowlist_bypass = client.post(
            "/admin/gateway/upstreams",
            headers=admin_h,
            json={
                "upstream_id": "openai-bypass",
                "display_name": "OpenAI Bypass Attempt",
                "base_url": "https://api.openai.com/v1",
            },
        )
        assert resp_allowlist_bypass.status_code == 400, resp_allowlist_bypass.text
        assert resp_allowlist_bypass.headers.get("X-Error-Code") == "dns_rebind"

        # Negative: DNS rebinding — internal hostname resolving to AWS IMDS
        def _rebind_imds(host: str, port: Any, *args: Any, **kwargs: Any) -> List[Any]:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0))]

        monkeypatch.setattr(socket, "getaddrinfo", _rebind_imds)
        with pytest.raises(UpstreamURLValidationError) as exc_imds:
            validate_internal_upstream_url(
                "http://lmstudio.internal:1234/v1", local_only=True, resolve_dns=True
            )
        assert exc_imds.value.code == "dns_rebind"

        # Positive: internal hostname resolving strictly to RFC1918 LAN IP is accepted
        def _resolve_lan(host: str, port: Any, *args: Any, **kwargs: Any) -> List[Any]:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.80.50", 0))]

        monkeypatch.setattr(socket, "getaddrinfo", _resolve_lan)
        ok_dns = client.post(
            "/admin/gateway/upstreams",
            headers=admin_h,
            json={
                "upstream_id": "macmini-dns",
                "display_name": "Mac Mini DNS",
                "base_url": "http://macmini.lan:1234/v1",
            },
        )
        assert ok_dns.status_code == 201, ok_dns.text


def test_inv10_upstream_http_redirect_not_followed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Upstream 302 redirect to IMDS/public URL is never followed (follow_redirects=False)."""
    with MockLMStudioServer(redirect_url="http://169.254.169.254/latest") as mock_srv:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
            _, admin_tok = _seed_rotated_admin(client)
            admin_h = _bearer(admin_tok)

            reg = client.post(
                "/admin/gateway/upstreams",
                headers=admin_h,
                json={
                    "upstream_id": "redir-lms",
                    "display_name": "Redirecting Upstream",
                    "base_url": mock_srv.base_url,
                },
            )
            assert reg.status_code == 201, reg.text

            probe = client.post(
                "/admin/gateway/upstreams/redir-lms/test",
                headers=admin_h,
            )
            assert probe.status_code == 200, probe.text
            body = probe.json()
            assert body["healthy"] is False
            assert body["health_status"] == "unhealthy"
            assert body["models"] == []


def test_inv10_external_connectors_and_webhooks_blocked_with_audit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """External connectors and GitHub/Notion webhooks return 403 and log
    external_connector_blocked in auth_audit_logs under PB_ODC_LOCAL_ONLY=true."""
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        _, admin_tok = _seed_rotated_admin(client)
        admin_h = _bearer(admin_tok)

        ingest_paths = [
            "/sources/google_drive/ingest",
            "/sources/web_crawler/ingest",
            "/sources/github/ingest",
            "/sources/notion/ingest",
        ]
        for path in ingest_paths:
            r = client.post(
                path,
                headers=admin_h,
                json={"creds": {}, "filters": {}},
            )
            assert r.status_code == 403, f"{path}: {r.status_code} {r.text}"
            assert "PB_ODC_LOCAL_ONLY" in r.text

        for wh_path in ("/sources/webhook/github", "/sources/webhook/notion"):
            r = client.post(
                wh_path,
                headers=admin_h,
                json={"action": "opened"},
            )
            assert r.status_code == 403, f"{wh_path}: {r.status_code} {r.text}"
            assert "PB_ODC_LOCAL_ONLY" in r.text

        audit_rows = _fetch_auth_audit_events("external_connector_blocked")
        assert len(audit_rows) >= len(ingest_paths) + 2
        assert all(row["status"] == "denied" for row in audit_rows)


def test_inv10_public_tracker_webhook_and_push_blocked_internal_allowed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Public SaaS tracker webhook & push are blocked with 403 + audit log under
    PB_ODC_LOCAL_ONLY=true, whereas an internal LAN tracker passes URL enforcement."""
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        reset_default_registry()
        _, admin_tok = _seed_rotated_admin(client)
        admin_h = _bearer(admin_tok)

        # Public tracker webhook -> 403 + external_connector_blocked audit
        wh_resp = client.post(
            "/v3/webhooks/tracker/jira?project_id=ges-alpha",
            headers=admin_h,
            json={
                "project_id": "ges-alpha",
                "base_url": "https://company.atlassian.net",
                "issue": {"key": "GES-1"},
            },
        )
        assert wh_resp.status_code == 403, wh_resp.text
        assert "PB_ODC_LOCAL_ONLY" in wh_resp.text

        # Public tracker outbound push -> 403 + external_connector_blocked audit
        push_resp = client.post(
            "/v3/trackers/jira/push",
            headers=admin_h,
            json={
                "project_id": "ges-alpha",
                "action": "create",
                "payload": {
                    "base_url": "https://company.atlassian.net/rest/api/3",
                    "title": "Test defect",
                },
            },
        )
        assert push_resp.status_code == 403, push_resp.text
        assert "PB_ODC_LOCAL_ONLY" in push_resp.text

        audit_rows = _fetch_auth_audit_events("external_connector_blocked")
        assert len(audit_rows) >= 2
        assert all(row["status"] == "denied" for row in audit_rows)

        # Positive: internal RFC1918 LAN tracker passes _enforce_odc_tracker_url without error
        reg = _get_registry_and_bind_db(project_id="ges-alpha")
        jira_plugin = _resolve_tracker_plugin(reg, "jira", "ges-alpha")
        _enforce_odc_tracker_url(
            jira_plugin,
            {"base_url": "http://192.168.80.60:8080"},
            payload={"title": "LAN ticket"},
            project_id="ges-alpha",
            action="tracker_push",
        )
        reset_default_registry()


def test_inv10_default_admin_seed_token_rejected_until_rotated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Default admin seed token (pb_tok_admin) is rejected with 403 on /admin/gateway/*
    under PB_ODC_LOCAL_ONLY=true until rotated via POST /auth/accounts/admin/rotate-token."""
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        seed_account("admin", role_preset="admin", rotate_seed=False)
        admin_sess = login_session(client, "admin")
        seed_tok = auth_routes._DEFAULT_SEED_TOKEN
        assert seed_tok == "pb_tok_admin"

        # Both raw pb_tok_admin and session of unrotated admin must get 403 on /admin/gateway/*
        for hdr in (_bearer(seed_tok), _bearer(admin_sess)):
            r_list = client.get("/admin/gateway/upstreams", headers=hdr)
            assert r_list.status_code == 403, r_list.text
            assert "seed token" in r_list.text.lower() or "rotate" in r_list.text.lower()

            r_set = client.get("/admin/gateway/settings", headers=hdr)
            assert r_set.status_code == 403, r_set.text

            r_purge = client.post("/admin/gateway/audit-logs/purge", headers=hdr)
            assert r_purge.status_code == 403, r_purge.text

        blocked_rows = _fetch_auth_audit_events("default_seed_token_blocked")
        assert len(blocked_rows) >= 2

        # Rotate seed token -> /admin/gateway/* immediately succeeds (200)
        new_tok = rotate_admin_token(client, admin_sess)
        assert new_tok != seed_tok

        # Old seed token is now invalid (401)
        r_old = client.get("/admin/gateway/upstreams", headers=_bearer(seed_tok))
        assert r_old.status_code == 401

        # New rotated token and active session both succeed (200)
        r_new = client.get("/admin/gateway/upstreams", headers=_bearer(new_tok))
        assert r_new.status_code == 200, r_new.text
        r_sess = client.get("/admin/gateway/settings", headers=_bearer(admin_sess))
        assert r_sess.status_code == 200, r_sess.text


# ===========================================================================
# INV-11: Gateway DLP Secret Masking & Hard-Block
# ===========================================================================


@pytest.mark.parametrize(
    "label,secret_sample,expected_rule",
    [
        (
            "pem_private_key",
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA0Z3VS5JJcds3xfn/ygWyF8PbnGy\n-----END RSA PRIVATE KEY-----",
            "pem-private-key",
        ),
        (
            "aws_access_key",
            "AKIA9876543210ABCDEF",
            "aws-access-key",
        ),
        (
            "github_pat",
            "ghp_1234567890abcdefghijklmnopqrstuvwxyz",
            "github-token",
        ),
        (
            "pb_gw_token",
            "pb_gw_abcdefghijklmnopqrstuvwxyz0123456789",
            "projectbrain-token",
        ),
        (
            "pb_pat_token",
            "pb_pat_zyxwvutsrqponmlkjihgfedcba9876543210",
            "projectbrain-token",
        ),
    ],
)
def test_inv11_precall_hard_block_before_upstream_and_audit_row(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    label: str,
    secret_sample: str,
    expected_rule: str,
) -> None:
    """PB_GATEWAY_BLOCK_SECRETS=true blocks PEM, AWS, GitHub PAT, pb_gw_, and pb_pat_
    secrets with HTTP 400 BEFORE reaching MockLMStudioServer (recorded_requests == 0)
    and writes a blocked gateway_audit_logs row with dlp_findings_count > 0 and zero raw secret."""
    with MockLMStudioServer() as mock_srv:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            block_secrets=True,
            audit_mode="masked_preview",
        ) as (client, _):
            _, admin_tok = _seed_rotated_admin(client)
            setup = _setup_gateway_for_mock(
                client, _bearer(admin_tok), mock_srv, block_secrets=True
            )
            mock_srv.reset()

            resp = client.post(
                "/v1/chat/completions",
                headers=_bearer(setup["gw_key"]),
                json={
                    "model": setup["chat_alias"],
                    "messages": [
                        {
                            "role": "user",
                            "content": f"Please debug config containing {secret_sample}",
                        }
                    ],
                },
            )
            assert resp.status_code == 400, f"{label}: {resp.status_code} {resp.text}"
            err = resp.json()["error"]
            assert err["code"] == "secret_blocked"
            assert expected_rule in (err.get("rules") or [])
            assert secret_sample not in resp.text

            # Critical invariant: upstream MUST NOT be contacted!
            assert len(mock_srv.recorded_requests) == 0

            # Audit row recorded as blocked with dlp_findings_count > 0 and zero raw secret
            rows = _fetch_gateway_audit_rows()
            assert len(rows) == 1
            row = rows[0]
            assert row["status"] == "blocked"
            assert row["http_status"] == 400
            assert row["dlp_findings_count"] > 0
            assert expected_rule in json.loads(row["dlp_rules_json"])
            for col in ("input_json", "output_json", "error_message", "dlp_rules_json"):
                val = row.get(col)
                if val:
                    assert secret_sample not in str(val)
            assert f"[REDACTED:{expected_rule}]" in str(row["input_json"])


def test_inv11_embeddings_precall_hard_block_before_upstream(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """POST /v1/embeddings hard-blocks secrets with 400 before hitting upstream."""
    with MockLMStudioServer() as mock_srv:
        with make_ges_client(
            monkeypatch, tmp_path, local_only=True, block_secrets=True
        ) as (client, _):
            _, admin_tok = _seed_rotated_admin(client)
            setup = _setup_gateway_for_mock(
                client, _bearer(admin_tok), mock_srv, block_secrets=True
            )
            mock_srv.reset()

            secret_val = "ghp_0987654321zyxwvutsrqponmlkjihgfedcba"
            resp = client.post(
                "/v1/embeddings",
                headers=_bearer(setup["gw_key"]),
                json={
                    "model": setup["embed_alias"],
                    "input": f"embed this token {secret_val}",
                },
            )
            assert resp.status_code == 400, resp.text
            assert resp.json()["error"]["code"] == "secret_blocked"
            assert len(mock_srv.recorded_requests) == 0

            rows = _fetch_gateway_audit_rows()
            assert len(rows) == 1
            assert rows[0]["status"] == "blocked"
            assert rows[0]["endpoint"] == "/v1/embeddings"
            assert rows[0]["dlp_findings_count"] > 0


def test_inv11_non_blocking_mode_masks_secrets_and_honors_placeholders(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """In non-blocking mode secrets are allowed through the proxy but masked cleanly in logs;
    is_placeholder('AKIAIOSFODNN7EXAMPLE') is honored and mask_object does not mutate input."""
    # Direct unit assertions on is_placeholder and mask_text / mask_object
    assert is_placeholder("AKIAIOSFODNN7EXAMPLE") is True
    assert is_placeholder("changeme_1234567890abcdef") is True
    assert is_placeholder("<YOUR_SECRET_VALUE>") is True
    assert is_placeholder("${DB_PASSWORD_SECRET}") is True
    assert is_placeholder("test_9a8b7c6d5e4f3a2b1c0d") is True
    assert is_placeholder("aaaaaaaaaaaaaaaaaaaaaaaa") is True
    assert is_placeholder("x9K2mP7qR4vW8nZ3bL6tY1cF5hJ0") is False

    # Placeholder assignment is NOT falsely flagged as high-entropy-secret
    placeholder_line = 'api_key = "placeholder_9a8b7c6d5e4f3a2b1c0d"'
    masked_ph, ph_rules = mask_text(placeholder_line)
    assert masked_ph == placeholder_line
    assert ph_rules == []

    # Real high-entropy secret assignment IS masked
    real_secret = "x9K2mP7qR4vW8nZ3bL6tY1cF5hJ0"
    masked_real, real_rules = mask_text(f'api_key = "{real_secret}"')
    assert real_secret not in masked_real
    assert "[REDACTED:high-entropy-secret]" in masked_real
    assert "high-entropy-secret" in real_rules

    # DB URI password masking preserves scheme and user while redacting password
    db_masked, db_rules = mask_text("postgresql://admin:Sup3rS3cretPass!@192.168.80.70:5432/pb")
    assert "Sup3rS3cretPass!" not in db_masked
    assert "postgresql://admin:[REDACTED:db-password]@192.168.80.70:5432/pb" == db_masked
    assert "db-password" in db_rules

    # mask_object deep-clones without mutating original dict
    orig_payload = {"api_key": real_secret, "nested": ["pb_pat_1234567890abcdef1234"]}
    masked_obj, obj_rules = mask_object(orig_payload)
    assert orig_payload["api_key"] == real_secret
    assert masked_obj["api_key"] == "[REDACTED:high-entropy-secret]"
    assert masked_obj["nested"] == ["[REDACTED:projectbrain-token]"]
    assert "high-entropy-secret" in obj_rules
    assert "projectbrain-token" in obj_rules

    # End-to-end non-blocking gateway proxy call in masked_preview mode
    with MockLMStudioServer() as mock_srv:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            block_secrets=False,
            audit_mode="masked_preview",
        ) as (client, _):
            _, admin_tok = _seed_rotated_admin(client)
            setup = _setup_gateway_for_mock(
                client, _bearer(admin_tok), mock_srv, block_secrets=False
            )
            mock_srv.reset()

            gh_tok = "ghp_1234567890abcdefghijklmnopqrstuvwxyz"
            resp = client.post(
                "/v1/chat/completions",
                headers=_bearer(setup["gw_key"]),
                json={
                    "model": setup["chat_alias"],
                    "messages": [{"role": "user", "content": f"Inspect token {gh_tok}"}],
                },
            )
            assert resp.status_code == 200, resp.text
            assert len(mock_srv.recorded_requests) == 1

            rows = _fetch_gateway_audit_rows()
            assert len(rows) == 1
            row = rows[0]
            assert row["status"] == "ok"
            assert row["dlp_findings_count"] >= 1
            assert "github-token" in json.loads(row["dlp_rules_json"])
            assert gh_tok not in str(row["input_json"])
            assert "[REDACTED:github-token]" in str(row["input_json"])


def test_inv11_custom_project_dlp_patterns_and_redos_rejection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Custom project DLP patterns mask/block cleanly, while ReDoS patterns such as
    '(a+)+$' are rejected with HTTP 400 on PUT /admin/gateway/project-policies/{id}."""
    # Direct compile_custom_patterns ReDoS & bounds checks
    for unsafe_pat in ("(a+)+$", "([a-zA-Z]+)*$", "(a|aa)+$", r"(abc)\1"):
        with pytest.raises(ValueError):
            compile_custom_patterns([{"name": "bad", "pattern": unsafe_pat, "block": True}])

    with MockLMStudioServer() as mock_srv:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            block_secrets=True,
            audit_mode="masked_preview",
        ) as (client, _):
            _, admin_tok = _seed_rotated_admin(client)
            admin_h = _bearer(admin_tok)

            # Negative: ReDoS pattern rejected with HTTP 400 on PUT /admin/gateway/project-policies/{id}
            for unsafe_pat in ("(a+)+$", "([a-z]+)*$", "(a|aa)+$"):
                bad_pol = client.put(
                    "/admin/gateway/project-policies/ges-alpha",
                    headers=admin_h,
                    json={
                        "allowed_models": ["ges-coder-fast"],
                        "custom_dlp_patterns": [
                            {"name": "redos-bad", "pattern": unsafe_pat, "block": True}
                        ],
                    },
                )
                assert bad_pol.status_code == 400, f"{unsafe_pat}: {bad_pol.status_code} {bad_pol.text}"
                assert "redos" in bad_pol.text.lower() or "unsafe regex" in bad_pol.text.lower()

            # Negative: >20 patterns and >256 char pattern rejected with HTTP 400
            too_many = client.put(
                "/admin/gateway/project-policies/ges-alpha",
                headers=admin_h,
                json={
                    "custom_dlp_patterns": [
                        {"name": f"rule-{i}", "pattern": f"TOK{i}-[0-9]{{4}}", "block": False}
                        for i in range(21)
                    ]
                },
            )
            assert too_many.status_code == 400

            too_long = client.put(
                "/admin/gateway/project-policies/ges-alpha",
                headers=admin_h,
                json={
                    "custom_dlp_patterns": [
                        {"name": "too-long", "pattern": "A" * 257, "block": False}
                    ]
                },
            )
            assert too_long.status_code == 400

            # Positive: valid blocking + mask-only custom patterns saved & enforced end-to-end
            setup = _setup_gateway_for_mock(
                client,
                admin_h,
                mock_srv,
                block_secrets=True,
                custom_dlp_patterns=[
                    {"name": "acme-id", "pattern": r"ACME-SEC-[0-9]{6}", "block": True},
                    {"name": "internal-tag", "pattern": r"CONF-[A-Z]{4}", "block": False},
                ],
            )
            mock_srv.reset()

            # Blocking custom pattern -> HTTP 400 before upstream
            r_blk = client.post(
                "/v1/chat/completions",
                headers=_bearer(setup["gw_key"]),
                json={
                    "model": setup["chat_alias"],
                    "messages": [{"role": "user", "content": "Customer key ACME-SEC-123456"}],
                },
            )
            assert r_blk.status_code == 400, r_blk.text
            assert r_blk.json()["error"]["code"] == "secret_blocked"
            assert "custom:acme-id" in r_blk.json()["error"]["rules"]
            assert len(mock_srv.recorded_requests) == 0

            # Mask-only custom pattern -> HTTP 200 and masked in audit preview
            r_mask = client.post(
                "/v1/chat/completions",
                headers=_bearer(setup["gw_key"]),
                json={
                    "model": setup["chat_alias"],
                    "messages": [{"role": "user", "content": "Release tag CONF-WXYZ ready"}],
                },
            )
            assert r_mask.status_code == 200, r_mask.text
            assert len(mock_srv.recorded_requests) == 1

            rows = _fetch_gateway_audit_rows()
            ok_rows = [r for r in rows if r["status"] == "ok"]
            assert len(ok_rows) == 1
            assert "CONF-WXYZ" not in str(ok_rows[0]["input_json"])
            assert "[REDACTED:custom:internal-tag]" in str(ok_rows[0]["input_json"])
            assert "custom:internal-tag" in json.loads(ok_rows[0]["dlp_rules_json"])


def test_inv11_header_and_body_antispoofing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Spoofed identity headers and body 'user' field are stripped/overwritten before
    upstream dispatch; mismatched X-PB-Project-Id on a bound key returns 403."""
    with MockLMStudioServer() as mock_srv:
        with make_ges_client(
            monkeypatch, tmp_path, local_only=True, audit_mode="metadata_only"
        ) as (client, _):
            _, admin_tok = _seed_rotated_admin(client)
            setup = _setup_gateway_for_mock(client, _bearer(admin_tok), mock_srv)
            mock_srv.reset()

            # Mismatched X-PB-Project-Id on a key bound to ges-alpha -> 403 before upstream
            r_mismatch = client.post(
                "/v1/chat/completions",
                headers={
                    **_bearer(setup["gw_key"]),
                    "X-PB-Project-Id": "ges-beta",
                },
                json={
                    "model": setup["chat_alias"],
                    "messages": [{"role": "user", "content": "Hello"}],
                },
            )
            assert r_mismatch.status_code == 403, r_mismatch.text
            assert r_mismatch.json()["error"]["code"] == "project_mismatch"
            assert len(mock_srv.recorded_requests) == 0

            # Spoofed headers + spoofed body 'user' -> stripped, real actor recorded
            r_ok = client.post(
                "/v1/chat/completions",
                headers={
                    **_bearer(setup["gw_key"]),
                    "X-User-Id": "admin",
                    "X-PB-User": "admin",
                    "X-PB-Role": "admin",
                    "X-LiteLLM-User-Id": "admin",
                    "X-Forwarded-User": "admin",
                },
                json={
                    "model": setup["chat_alias"],
                    "user": "admin",
                    "messages": [{"role": "user", "content": "Say hi"}],
                },
            )
            assert r_ok.status_code == 200, r_ok.text
            assert len(mock_srv.recorded_requests) == 1
            rec = mock_srv.recorded_requests[0]
            for forbidden_hdr in (
                "x-user-id",
                "x-pb-user",
                "x-pb-role",
                "x-litellm-user-id",
                "x-forwarded-user",
                "authorization",
            ):
                assert forbidden_hdr not in rec["headers"]
            assert rec["json"]["user"] == setup["key_meta"]["key_alias"]
            assert rec["json"]["user"] != "admin"

            rows = _fetch_gateway_audit_rows()
            assert len(rows) == 1
            assert rows[0]["actor_username"] == "dev_alpha"
            assert rows[0]["project_id"] == "ges-alpha"


# ===========================================================================
# INV-12 & T-15: Audit Log Hygiene, Scoped /audit/* & DB Isolation
# ===========================================================================


def test_inv12_metadata_only_persists_null_input_and_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """In metadata_only mode, gateway_audit_logs persists NULL for input_json and
    output_json for both JSON and SSE streaming completions while keeping metadata."""
    with MockLMStudioServer(stream_chunks=["Hi ", "there!"]) as mock_srv:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            audit_mode="metadata_only",
        ) as (client, _):
            _, admin_tok = _seed_rotated_admin(client)
            setup = _setup_gateway_for_mock(client, _bearer(admin_tok), mock_srv)

            # Non-streaming JSON completion
            r_json = client.post(
                "/v1/chat/completions",
                headers=_bearer(setup["gw_key"]),
                json={
                    "model": setup["chat_alias"],
                    "messages": [{"role": "user", "content": "Confidential prompt text"}],
                },
            )
            assert r_json.status_code == 200, r_json.text

            # Streaming SSE completion
            r_sse = client.post(
                "/v1/chat/completions",
                headers=_bearer(setup["gw_key"]),
                json={
                    "model": setup["chat_alias"],
                    "stream": True,
                    "messages": [{"role": "user", "content": "Confidential stream prompt"}],
                },
            )
            assert r_sse.status_code == 200, r_sse.text
            assert "data: [DONE]" in r_sse.text

            rows = _fetch_gateway_audit_rows()
            assert len(rows) == 2
            for row in rows:
                assert row["status"] == "ok"
                assert row["http_status"] == 200
                assert row["actor_username"] == "dev_alpha"
                assert row["project_id"] == "ges-alpha"
                assert row["model_alias"] == setup["chat_alias"]
                assert row["total_tokens"] > 0
                assert row["input_json"] is None
                assert row["output_json"] is None


def test_inv12_masked_preview_masks_before_truncation_json_and_stream(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """In masked_preview mode, secrets in both input and output are masked BEFORE
    truncating to PB_GATEWAY_AUDIT_PREVIEW_CHARS (both non-streaming and streaming)."""
    upstream_secret = "ghp_secretoutput1234567890abcdefghijklmnop"
    input_secret = "pb_pat_inputsecret1234567890abcdef"
    long_tail = "X" * 400
    preview_cap = 240

    with MockLMStudioServer(
        stream_chunks=[f"Here is {upstream_secret} ", long_tail]
    ) as mock_srv:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            block_secrets=False,
            audit_mode="masked_preview",
            extra_env={"PB_GATEWAY_AUDIT_PREVIEW_CHARS": str(preview_cap)},
        ) as (client, _):
            _, admin_tok = _seed_rotated_admin(client)
            setup = _setup_gateway_for_mock(
                client, _bearer(admin_tok), mock_srv, block_secrets=False
            )

            # Non-streaming JSON call
            r_json = client.post(
                "/v1/chat/completions",
                headers=_bearer(setup["gw_key"]),
                json={
                    "model": setup["chat_alias"],
                    "messages": [
                        {"role": "user", "content": f"Check {input_secret} {long_tail}"}
                    ],
                },
            )
            assert r_json.status_code == 200, r_json.text

            # Streaming SSE call
            r_sse = client.post(
                "/v1/chat/completions",
                headers=_bearer(setup["gw_key"]),
                json={
                    "model": setup["chat_alias"],
                    "stream": True,
                    "messages": [
                        {"role": "user", "content": f"Stream {input_secret} {long_tail}"}
                    ],
                },
            )
            assert r_sse.status_code == 200, r_sse.text
            assert "data: [DONE]" in r_sse.text

            rows = _fetch_gateway_audit_rows()
            assert len(rows) == 2
            for row in rows:
                in_preview = row["input_json"]
                out_preview = row["output_json"]
                assert isinstance(in_preview, str) and 0 < len(in_preview) <= preview_cap
                assert isinstance(out_preview, str) and 0 < len(out_preview) <= preview_cap
                assert input_secret not in in_preview
                assert upstream_secret not in out_preview
                assert "[REDACTED:projectbrain-token]" in in_preview
                assert "[REDACTED:github-token]" in out_preview
                rules = json.loads(row["dlp_rules_json"])
                assert "projectbrain-token" in rules
                assert "github-token" in rules


def test_inv12_audit_logs_purge_deletes_aged_rows_and_guards_access(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """POST /admin/gateway/audit-logs/purge deletes strictly rows older than retention_days,
    preserves recent rows, rejects invalid bounds (400), and blocks non-admins (403)."""
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        _, admin_tok = _seed_rotated_admin(client)
        admin_h = _bearer(admin_tok)

        seed_account("aud_01", role_preset="auditor", allowed_projects="*")
        seed_account("pm_01", role_preset="pm", allowed_projects=["ges-alpha"])
        seed_account("dev_01", role_preset="developer", allowed_projects=["ges-alpha"])

        aud_sess = login_session(client, "aud_01")
        pm_sess = login_session(client, "pm_01")
        dev_sess = login_session(client, "dev_01")

        settings = get_gateway_settings()
        now = int(time.time())
        seeded_rows = [
            ("gwa_old_45d", now - 45 * 86400),
            ("gwa_old_31d", now - 31 * 86400),
            ("gwa_recent_5d", now - 5 * 86400),
            ("gwa_recent_now", now - 60),
        ]
        for row_id, ts in seeded_rows:
            write_audit(
                {
                    "id": row_id,
                    "actor_username": "dev_01",
                    "role_preset": "developer",
                    "project_id": "ges-alpha",
                    "endpoint": "/v1/chat/completions",
                    "model_alias": "ges-coder-fast",
                    "status": "ok",
                    "http_status": 200,
                    "created_at": ts,
                },
                settings=settings,
            )

        # Negative: non-admins cannot purge audit logs (403)
        for non_admin_sess in (aud_sess, pm_sess, dev_sess):
            r_deny = client.post(
                "/admin/gateway/audit-logs/purge",
                headers=_bearer(non_admin_sess),
                json={"retention_days": 30},
            )
            assert r_deny.status_code == 403, r_deny.text

        # Negative: invalid retention_days bounds (0 or 9999) -> 400
        for bad_days in (0, 9999):
            r_bad = client.post(
                "/admin/gateway/audit-logs/purge",
                headers=admin_h,
                json={"retention_days": bad_days},
            )
            assert r_bad.status_code == 400, r_bad.text

        # Positive: purge rows older than 30 days
        r_purge = client.post(
            "/admin/gateway/audit-logs/purge",
            headers=admin_h,
            json={"retention_days": 30},
        )
        assert r_purge.status_code == 200, r_purge.text
        body = r_purge.json()
        assert body["deleted_count"] == 2
        assert body["purged_count"] == 2
        assert body["retention_days"] == 30

        remaining_ids = {r["id"] for r in _fetch_gateway_audit_rows()}
        assert remaining_ids == {"gwa_recent_5d", "gwa_recent_now"}


def test_inv12_scoped_audit_endpoints_rbac_and_zero_leakage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify /audit/gateway-logs, /audit/dlp-alerts, /audit/access-matrix, and /audit/usage:
    - admin & global auditor see all projects;
    - project-scoped auditor & pm see strictly allowed_projects with zero foreign project/hash/token leakage;
    - wildcard PM, developer, trainee, and client are rejected with 403."""
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        _, admin_tok = _seed_rotated_admin(client)
        admin_h = _bearer(admin_tok)

        # Seed accounts across ges-alpha and ges-beta
        seed_account("aud_global", role_preset="auditor", allowed_projects="*")
        seed_account("aud_alpha", role_preset="auditor", allowed_projects=["ges-alpha"])
        seed_account("pm_alpha", role_preset="pm", allowed_projects=["ges-alpha"])
        seed_account("pm_wildcard", role_preset="pm", allowed_projects="*")
        dev_alpha = seed_account(
            "dev_alpha", role_preset="developer", allowed_projects=["ges-alpha"]
        )
        dev_beta = seed_account(
            "dev_beta", role_preset="developer", allowed_projects=["ges-beta"]
        )
        dev_shared = seed_account(
            "dev_shared",
            role_preset="developer",
            allowed_projects=["ges-alpha", "ges-beta"],
            primary_project_id="ges-beta",
        )
        seed_account(
            "trainee_alpha", role_preset="trainee", allowed_projects=["ges-alpha"]
        )
        seed_account("client_alpha", role_preset="client", allowed_projects=["ges-alpha"])

        # Mint active gateway keys so access-matrix counts them without exposing raw tokens/hashes
        gw_alpha, _ = issue_gateway_key(
            "dev_alpha", project_id="ges-alpha", ttl_seconds=3600, issued_by="admin"
        )
        gw_beta, _ = issue_gateway_key(
            "dev_beta", project_id="ges-beta", ttl_seconds=3600, issued_by="admin"
        )

        # Seed gateway_audit_logs (normal + DLP blocked) and gateway_usage_daily in both projects
        settings = get_gateway_settings()
        now = int(time.time())
        today = utc_today()
        audit_seed = [
            ("gwa_a_ok", "dev_alpha", "ges-alpha", "ok", 200, 0, []),
            ("gwa_a_dlp", "dev_alpha", "ges-alpha", "blocked", 400, 1, ["aws-access-key"]),
            ("gwa_b_ok", "dev_beta", "ges-beta", "ok", 200, 0, []),
            ("gwa_b_dlp", "dev_beta", "ges-beta", "blocked", 400, 1, ["github-token"]),
        ]
        for aid, uname, pid, st, code, dlp_cnt, rules in audit_seed:
            write_audit(
                {
                    "id": aid,
                    "actor_username": uname,
                    "role_preset": "developer",
                    "project_id": pid,
                    "endpoint": "/v1/chat/completions",
                    "model_alias": "ges-coder-fast",
                    "prompt_tokens": 100,
                    "completion_tokens": 50,
                    "total_tokens": 150,
                    "status": st,
                    "http_status": code,
                    "dlp_findings_count": dlp_cnt,
                    "dlp_rules": rules,
                    "created_at": now,
                },
                settings=settings,
            )

        record_usage(
            today,
            "dev_alpha",
            "ges-alpha",
            "ges-coder-fast",
            prompt_tokens=100,
            completion_tokens=50,
            total_tokens=150,
            status="ok",
        )
        record_usage(
            today,
            "dev_beta",
            "ges-beta",
            "ges-coder-fast",
            prompt_tokens=200,
            completion_tokens=100,
            total_tokens=300,
            status="ok",
        )

        aud_global_h = _bearer(login_session(client, "aud_global"))
        aud_alpha_h = _bearer(login_session(client, "aud_alpha"))
        pm_alpha_h = _bearer(login_session(client, "pm_alpha"))
        pm_wild_h = _bearer(login_session(client, "pm_wildcard"))
        dev_alpha_h = _bearer(login_session(client, "dev_alpha"))
        trainee_h = _bearer(login_session(client, "trainee_alpha"))
        client_h = _bearer(login_session(client, "client_alpha"))

        audit_endpoints = (
            "/audit/gateway-logs",
            "/audit/dlp-alerts",
            "/audit/access-matrix",
            "/audit/usage",
        )
        sensitive_secrets = (
            gw_alpha,
            gw_beta,
            dev_alpha["token"],
            dev_beta["token"],
            dev_shared["token"],
            "password_hash",
            "pbkdf2_sha256",
            "token_hash",
        )

        # 1. Global readers (admin & global auditor) see both ges-alpha and ges-beta
        for hdr in (admin_h, aud_global_h):
            r_logs = client.get("/audit/gateway-logs", headers=hdr)
            assert r_logs.status_code == 200, r_logs.text
            assert r_logs.json()["scope"] == "global"
            assert {x["project_id"] for x in r_logs.json()["logs"]} == {"ges-alpha", "ges-beta"}

            r_dlp = client.get("/audit/dlp-alerts", headers=hdr)
            assert r_dlp.status_code == 200, r_dlp.text
            assert {x["id"] for x in r_dlp.json()["alerts"]} == {"gwa_a_dlp", "gwa_b_dlp"}

            r_mat = client.get("/audit/access-matrix", headers=hdr)
            assert r_mat.status_code == 200, r_mat.text
            mat_users = {a["username"] for a in r_mat.json()["accounts"]}
            assert {"dev_alpha", "dev_beta", "dev_shared"}.issubset(mat_users)
            for secret_marker in sensitive_secrets:
                assert secret_marker not in r_mat.text

            r_use = client.get("/audit/usage?days=7", headers=hdr)
            assert r_use.status_code == 200, r_use.text
            assert r_use.json()["totals"]["total_tokens"] == 450
            assert {p["project_id"] for p in r_use.json()["by_project"]} == {
                "ges-alpha",
                "ges-beta",
            }

        # 2. Project-scoped readers (pm_alpha & aud_alpha): strictly ges-alpha, ZERO ges-beta leakage
        for hdr in (pm_alpha_h, aud_alpha_h):
            r_logs = client.get("/audit/gateway-logs", headers=hdr)
            assert r_logs.status_code == 200, r_logs.text
            assert r_logs.json()["scope"] == "project"
            assert {x["project_id"] for x in r_logs.json()["logs"]} == {"ges-alpha"}
            assert "ges-beta" not in r_logs.text

            r_dlp = client.get("/audit/dlp-alerts", headers=hdr)
            assert r_dlp.status_code == 200, r_dlp.text
            assert {x["id"] for x in r_dlp.json()["alerts"]} == {"gwa_a_dlp"}
            assert "ges-beta" not in r_dlp.text

            r_mat = client.get("/audit/access-matrix", headers=hdr)
            assert r_mat.status_code == 200, r_mat.text
            assert r_mat.json()["scope"] == "project"
            mat_by_user = {a["username"]: a for a in r_mat.json()["accounts"]}
            assert "dev_alpha" in mat_by_user
            assert "dev_shared" in mat_by_user
            assert "dev_beta" not in mat_by_user
            # Shared developer hides foreign project name while reporting external_project_count
            assert mat_by_user["dev_shared"]["allowed_projects"] == "ges-alpha"
            assert mat_by_user["dev_shared"]["external_project_count"] == 1
            assert mat_by_user["dev_shared"]["primary_project_id"] is None
            assert "ges-beta" not in r_mat.text
            for secret_marker in sensitive_secrets:
                assert secret_marker not in r_mat.text

            r_use = client.get("/audit/usage?days=7", headers=hdr)
            assert r_use.status_code == 200, r_use.text
            assert r_use.json()["totals"]["total_tokens"] == 150
            assert {p["project_id"] for p in r_use.json()["by_project"]} == {"ges-alpha"}
            assert "ges-beta" not in r_use.text

            # Explicit foreign project query -> 403 on all 4 endpoints
            for ep in audit_endpoints:
                r_foreign = client.get(f"{ep}?project_id=ges-beta", headers=hdr)
                assert r_foreign.status_code == 403, f"{ep} foreign: {r_foreign.status_code}"

        # 3. Negative: developer, trainee, client, and wildcard PM -> 403 on all 4 /audit/* endpoints
        for denied_hdr in (dev_alpha_h, trainee_h, client_h, pm_wild_h):
            for ep in audit_endpoints:
                r_denied = client.get(ep, headers=denied_hdr)
                assert r_denied.status_code == 403, f"{ep}: {r_denied.status_code} {r_denied.text}"


def test_inv12_t15_project_db_prefix_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """T-15: PB_PROJECT_DB_PREFIX=pb_ges_proj_ yields pb_ges_proj_* tenant DB names
    (<= 60 bytes), default remains pb_proj_, and invalid prefixes fall back safely."""
    make_ges_env(monkeypatch, tmp_path, local_only=True)

    # Default prefix remains pb_proj_
    monkeypatch.delenv("PB_PROJECT_DB_PREFIX", raising=False)
    default_name = sanitize_project_db_name("ges-alpha")
    assert default_name.startswith("pb_proj_ges_alpha_")
    assert len(default_name.encode("utf-8")) <= 60

    # Option A isolated prefix pb_ges_proj_
    monkeypatch.setenv("PB_PROJECT_DB_PREFIX", "pb_ges_proj_")
    ges_name = sanitize_project_db_name("ges-alpha")
    assert ges_name.startswith("pb_ges_proj_ges_alpha_")
    assert len(ges_name.encode("utf-8")) <= 60
    assert ges_name != default_name

    # Very long project ID stays <= 60 UTF-8 bytes with pb_ges_proj_ prefix
    long_project = "enterprise-odc-super-long-project-name-" + ("x" * 100)
    long_name = sanitize_project_db_name(long_project)
    assert long_name.startswith("pb_ges_proj_")
    assert len(long_name.encode("utf-8")) <= 60

    # Invalid prefixes safely fall back to pb_proj_
    for bad_prefix in ("BAD-PREFIX!", "../evil_", "pb_ges_proj", "a" * 25 + "_"):
        monkeypatch.setenv("PB_PROJECT_DB_PREFIX", bad_prefix)
        fallback_name = sanitize_project_db_name("ges-alpha")
        assert fallback_name.startswith("pb_proj_ges_alpha_"), f"{bad_prefix} -> {fallback_name}"
        assert len(fallback_name.encode("utf-8")) <= 60


def test_inv12_onboarding_kit_hygiene(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Onboarding kit defaults to placeholder token with Cache-Control: no-store and
    lockdown_mcp_note; blocks trainee include_token=true, auditor, and foreign project."""
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        seed_account("dev_alpha", role_preset="developer", allowed_projects=["ges-alpha"])
        seed_account("trainee_alpha", role_preset="trainee", allowed_projects=["ges-alpha"])
        seed_account("aud_01", role_preset="auditor", allowed_projects="*")

        dev_h = _bearer(login_session(client, "dev_alpha"))
        trainee_h = _bearer(login_session(client, "trainee_alpha"))
        aud_h = _bearer(login_session(client, "aud_01"))

        # Positive: default onboarding kit contains placeholder, zero real PAT minted, no-store header
        r_kit = client.get("/pm/projects/ges-alpha/onboarding-kit", headers=dev_h)
        assert r_kit.status_code == 200, r_kit.text
        assert "no-store" in r_kit.headers.get("Cache-Control", "").lower()
        body = r_kit.json()
        mcp_json_str = json.dumps(body["mcp_json"])
        codevista_json_str = json.dumps(body["codevista_json"])
        assert "${PB_MCP_TOKEN}" in mcp_json_str
        assert "pb_pat_" not in mcp_json_str
        assert "pb_pat_" not in codevista_json_str
        assert not re.search(r"pb_pat_[A-Za-z0-9_-]{12,}", r_kit.text)
        assert body.get("lockdown_mcp_note")

        # Negative: trainee cannot request include_token=true (403)
        r_trainee_tok = client.get(
            "/pm/projects/ges-alpha/onboarding-kit?include_token=true",
            headers=trainee_h,
        )
        assert r_trainee_tok.status_code == 403, r_trainee_tok.text

        # Negative: auditor cannot access onboarding kit (403)
        r_aud = client.get("/pm/projects/ges-alpha/onboarding-kit", headers=aud_h)
        assert r_aud.status_code == 403, r_aud.text

        # Negative: developer cannot fetch onboarding kit for foreign project (403)
        r_foreign = client.get("/pm/projects/ges-beta/onboarding-kit", headers=dev_h)
        assert r_foreign.status_code == 403, r_foreign.text


# ===========================================================================
# GES-47 Security Audit Remediation Regressions (SEC-01..06, SEC-10, SEC-11)
# ===========================================================================


def test_sec01_dlp_blocking_scans_past_128kb_and_chunk_boundaries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SEC-01: Pre-call blocking secret scan detects secrets past 128 KB and across 64 KB chunk boundaries."""
    secret = "AKIA9876543210ABCDEF"
    # Past MAX_STRING_BYTES (128 KB)
    big_text = ("A" * 150_000) + f" {secret} " + ("B" * 20_000)
    assert "aws-access-key" in scan_blocking_secrets({"messages": [{"role": "user", "content": big_text}]})

    # Straddling the 64 KB chunk boundary (65,536 chars) with valid word boundaries
    boundary_text = ("x" * 65_525) + f" {secret} " + ("y" * 10_000)
    assert "aws-access-key" in scan_blocking_secrets({"messages": [{"role": "user", "content": boundary_text}]})

    # Custom blocking pattern past 128 KB
    custom_pats = compile_custom_patterns([{"name": "corp-key", "pattern": r"CORPSEC-[0-9]{8}", "block": True}])
    custom_big = ("z" * 145_000) + " CORPSEC-87654321"
    assert "custom:corp-key" in scan_blocking_secrets({"text": custom_big}, custom=custom_pats)

    # End-to-end proxy hard-block before upstream
    with MockLMStudioServer() as mock_srv:
        with make_ges_client(
            monkeypatch, tmp_path, local_only=True, block_secrets=True, audit_mode="masked_preview"
        ) as (client, _):
            _, admin_tok = _seed_rotated_admin(client)
            setup = _setup_gateway_for_mock(client, _bearer(admin_tok), mock_srv, block_secrets=True)
            mock_srv.reset()

            resp = client.post(
                "/v1/chat/completions",
                headers=_bearer(setup["gw_key"]),
                json={
                    "model": setup["chat_alias"],
                    "messages": [{"role": "user", "content": big_text}],
                },
            )
            assert resp.status_code == 400, resp.text
            assert resp.json()["error"]["code"] == "secret_blocked"
            assert "aws-access-key" in (resp.json()["error"].get("rules") or [])
            assert len(mock_srv.recorded_requests) == 0


def test_sec02_outbound_allowlist_and_full_payload_secret_scan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SEC-02: Secrets in non-messages allowlisted fields (metadata, functions, tool_choice,
    response_format) are hard-blocked (400) before upstream; unknown fields are stripped."""
    secret = "ghp_1234567890abcdefghijklmnopqrstuvwxyz"
    with MockLMStudioServer() as mock_srv:
        with make_ges_client(
            monkeypatch, tmp_path, local_only=True, block_secrets=True
        ) as (client, _):
            _, admin_tok = _seed_rotated_admin(client)
            setup = _setup_gateway_for_mock(client, _bearer(admin_tok), mock_srv, block_secrets=True)
            mock_srv.reset()

            for field_name, field_val in (
                ("metadata", {"trace": secret}),
                ("functions", [{"name": "fn", "description": secret}]),
                ("function_call", {"name": secret}),
                ("tool_choice", {"type": "function", "function": {"name": secret}}),
                ("response_format", {"type": "json_schema", "note": secret}),
            ):
                resp = client.post(
                    "/v1/chat/completions",
                    headers=_bearer(setup["gw_key"]),
                    json={
                        "model": setup["chat_alias"],
                        "messages": [{"role": "user", "content": "hello"}],
                        field_name: field_val,
                    },
                )
                assert resp.status_code == 400, f"{field_name}: {resp.status_code} {resp.text}"
                assert resp.json()["error"]["code"] == "secret_blocked"
                assert "github-token" in (resp.json()["error"].get("rules") or [])
            assert len(mock_srv.recorded_requests) == 0

            # Clean payload with unknown extra field: forwarded WITHOUT unknown field
            ok_resp = client.post(
                "/v1/chat/completions",
                headers=_bearer(setup["gw_key"]),
                json={
                    "model": setup["chat_alias"],
                    "messages": [{"role": "user", "content": "hi"}],
                    "temperature": 0.2,
                    "instructions": "should_be_stripped",
                    "unexpected_custom_field": "should_be_stripped",
                },
            )
            assert ok_resp.status_code == 200, ok_resp.text
            assert len(mock_srv.recorded_requests) == 1
            sent = mock_srv.recorded_requests[0]["json"]
            assert "instructions" not in sent
            assert "unexpected_custom_field" not in sent
            assert sent["temperature"] == 0.2


@pytest.mark.asyncio
async def test_sec03_local_ai_and_ollama_urls_enforced_under_local_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SEC-03: PB_ODC_LOCAL_ONLY blocks public/IMDS/credential URLs for local_ai_base_url
    and ollama_url on save, test, and pre-connect, returning HTTP 403."""
    from projectbrain.ai.runtime_settings import _call_explicit_provider, get_effective_ai_settings

    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        _, admin_tok = _seed_rotated_admin(client)
        admin_h = _bearer(admin_tok)

        bad_urls = (
            "https://api.openai.com/v1",
            "http://169.254.169.254/latest",
            "http://user:pass@192.168.80.50:1234/v1",
            "http://8.8.8.8:11434",
        )
        for field_name in ("local_ai_base_url", "ollama_url"):
            for bad_url in bad_urls:
                with pytest.raises(HTTPException) as exc_upd:
                    update_ai_settings({field_name: bad_url})
                assert exc_upd.value.status_code == 403
                assert "odc_local_only_violation" in str(exc_upd.value.detail)

                with pytest.raises(HTTPException) as exc_tst:
                    await run_test_ai_provider({field_name: bad_url})
                assert exc_tst.value.status_code == 403
                assert "odc_local_only_violation" in str(exc_tst.value.detail)

                r_put = client.put("/pm/ai-settings", headers=admin_h, json={field_name: bad_url})
                assert r_put.status_code == 403, f"{field_name}={bad_url}: {r_put.text}"

                r_test = client.post(
                    "/pm/ai-settings/test",
                    headers=admin_h,
                    json={"provider": "local_ai" if field_name == "local_ai_base_url" else "ollama", field_name: bad_url},
                )
                assert r_test.status_code == 403, f"test {field_name}={bad_url}: {r_test.text}"

        # Pre-connect enforcement even if bad URL bypassed DB persistence
        eff_bad = get_effective_ai_settings()
        eff_bad["local_ai_base_url"] = "https://api.openai.com/v1"
        with pytest.raises(HTTPException) as exc_conn_local:
            await _call_explicit_provider("local_ai", [{"role": "user", "content": "hi"}], eff_bad)
        assert exc_conn_local.value.status_code == 403

        eff_bad_ol = get_effective_ai_settings()
        eff_bad_ol["ollama_url"] = "http://169.254.169.254/latest"
        with pytest.raises(HTTPException) as exc_conn_ol:
            await _call_explicit_provider("ollama", [{"role": "user", "content": "hi"}], eff_bad_ol)
        assert exc_conn_ol.value.status_code == 403

        # Positive: RFC1918 LAN URLs remain allowed
        eff_ok, _ = update_ai_settings(
            {
                "local_ai_base_url": "http://192.168.80.50:1234/v1",
                "ollama_url": "http://127.0.0.1:11434",
            }
        )
        assert eff_ok["local_ai_base_url"] == "http://192.168.80.50:1234/v1"
        assert eff_ok["ollama_url"] == "http://127.0.0.1:11434"


def test_sec05_post_queue_dns_revalidation_blocks_rebinding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SEC-05: proxy.py revalidates upstream URL AFTER queue.acquire() before httpx connect."""
    from projectbrain.gateway import proxy as gw_proxy

    with MockLMStudioServer() as mock_srv:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
            _, admin_tok = _seed_rotated_admin(client)
            setup = _setup_gateway_for_mock(client, _bearer(admin_tok), mock_srv)
            mock_srv.reset()

            calls: List[str] = []
            orig_revalidate = gw_proxy.revalidate_upstream_before_connect

            def _rebind_on_second_call(url: str) -> str:
                calls.append(url)
                if len(calls) >= 2:
                    raise UpstreamURLValidationError("dns_rebind", "Rebound to public IP")
                return orig_revalidate(url)

            monkeypatch.setattr(gw_proxy, "revalidate_upstream_before_connect", _rebind_on_second_call)
            resp = client.post(
                "/v1/chat/completions",
                headers=_bearer(setup["gw_key"]),
                json={
                    "model": setup["chat_alias"],
                    "messages": [{"role": "user", "content": "check rebind"}],
                },
            )
            assert resp.status_code == 502, resp.text
            assert resp.json()["error"]["code"] == "upstream_blocked"
            assert len(calls) == 2
            assert len(mock_srv.recorded_requests) == 0


def test_sec06_allowlist_under_local_only_requires_all_internal_ips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SEC-06: Under local_only=True, PB_ALLOWED_UPSTREAM_HOSTS rejects mixed public IPs and resolve_dns=False."""
    def _mixed_dns(host: str, port: Any, *args: Any, **kwargs: Any) -> List[Any]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.80.50", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 0)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", _mixed_dns)
    with pytest.raises(UpstreamURLValidationError) as exc_mix:
        validate_internal_upstream_url(
            "https://split.corp.example/v1",
            local_only=True,
            allowed_hosts=("split.corp.example",),
            resolve_dns=True,
        )
    assert exc_mix.value.code == "dns_rebind"

    with pytest.raises(UpstreamURLValidationError) as exc_nodns:
        validate_internal_upstream_url(
            "https://split.corp.example/v1",
            local_only=True,
            allowed_hosts=("split.corp.example",),
            resolve_dns=False,
        )
    assert exc_nodns.value.code == "host_not_internal"


def test_sec10_auditor_blocked_from_raw_document_content(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SEC-10: auditor cannot read raw source document content via /content or /diff?include_content=true."""
    with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _):
        seed_account("aud_content", role_preset="auditor", allowed_projects=["ges-alpha"])
        aud_h = _bearer(login_session(client, "aud_content"))

        r_content = client.get(
            "/sources/documents/arch_spec/versions/v1/content?project_id=ges-alpha",
            headers=aud_h,
        )
        assert r_content.status_code == 403, r_content.text
        assert "auditor" in r_content.text.lower()
        assert "doc:read" in r_content.text.lower()

        r_diff = client.get(
            "/sources/documents/arch_spec/diff?project_id=ges-alpha&from_version=v1&to_version=v2&include_content=true",
            headers=aud_h,
        )
        assert r_diff.status_code == 403, r_diff.text
        assert "auditor" in r_diff.text.lower()


def test_sec11_custom_dlp_regex_rejects_polynomial_redos() -> None:
    """SEC-11: compile_custom_patterns rejects adjacent overlapping quantifiers and multiple wildcards."""
    for unsafe_pat in (
        ".*.*",
        ".+.+",
        ".*secret.*",
        r"[\s\S]*[\s\S]*",
        r"\w+\w+",
        r"[a-z]+[a-z0-9]+",
        r"[a-z]+\s*[a-z]+",
        r"(a+)(a+)",
        r"a+b*a+",
    ):
        with pytest.raises(ValueError):
            compile_custom_patterns([{"name": "poly-bad", "pattern": unsafe_pat, "block": True}])

    # Legitimate token patterns continue to compile cleanly
    valid = compile_custom_patterns(
        [
            {"name": "acme-id", "pattern": r"ACME-SEC-[0-9]{6}", "block": True},
            {"name": "proj-tok", "pattern": r"PROJ-[A-Z0-9]+", "block": True},
            {"name": "alpha-num", "pattern": r"[A-Z]+[0-9]+", "block": False},
            {"name": "sep-groups", "pattern": r"SECRET-[A-Z]+-[0-9]+", "block": True},
            {"name": "kv-tok", "pattern": r"my_secret\s*[:=]\s*[A-Za-z0-9_-]{12,}", "block": False},
        ]
    )
    assert len(valid) == 5
