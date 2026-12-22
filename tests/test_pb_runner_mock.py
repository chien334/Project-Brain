"""Comprehensive offline/headless pytest suite for ``pb_runner``.

Covers:
1. ``RunnerConfig`` & ``derive_ws_url``: scheme mapping, path normalization,
   query-token rejection (INV-WF-12), token redaction, atomic ``save_config``
   omitting ``enrollment_token`` with ``0o600`` POSIX permissions.
2. ``url_guard``: LAN prefix allowlisting, IMDS/SSRF blocking, wildcard,
   userinfo, sibling host/path, path traversal, non-http schemes, fail-closed
   empty allowlist, and loopback-only ``validate_cdp_endpoint``.
3. ``WebAEExecutor(mock_mode=True)``: happy-path actions + valid <= 5 MiB PNG
   screenshot, ``url_blocked_by_lease`` on disallowed URL/redirect,
   ``feature_not_enabled`` for ``project_session_config``,
   ``chrome_profile_locked`` on ``SingletonLock``/``lockfile`` (never kills
   Chrome), and ``< 500ms`` ``abort_event`` cancellation.
4. ``PBRunner``, ``RunnerTransport``, & ``RunnerTrayController``: fail-closed
   local lease validation, pause blocking with ``paused`` nack, ``control.kill``
   ``< 500ms`` abort, headless tray degradation & status transitions, and zero
   inbound socket listening.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import hashlib
import hmac
import io
import json
import os
import socket
import stat
import struct
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from pb_runner.config import (
    RunnerConfig,
    derive_http_base_url,
    derive_ws_url,
    load_config,
    redact_token,
    sanitize_log_text,
    save_config,
)
from pb_runner.runner import (
    MOCK_ECHO_CAPABILITY,
    LeaseValidationError,
    PBRunner,
    TaskContext,
    mock_echo_executor,
    parse_and_validate_lease,
)
from pb_runner.transport import RunnerTransport, TransportError, enroll_client
from pb_runner.tray import (
    STATUS_BUSY,
    STATUS_CONNECTED,
    STATUS_DISCONNECTED,
    STATUS_PAUSED,
    RunnerTrayController,
)
from pb_runner.url_guard import (
    UrlBlockedByLeaseError,
    is_same_origin_as_any_prefix,
    is_url_allowed,
    validate_allowed_prefixes,
    validate_cdp_endpoint,
    validate_target_url,
    validate_url_prefix,
)
from pb_runner.web_ae_executor import (
    MAX_SCREENSHOT_BYTES,
    FeatureNotEnabledError,
    WebAEExecutionError,
    WebAEExecutor,
    check_chrome_profile_lock,
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PB_RUNNER_DIR = Path(__file__).resolve().parent.parent / "pb_runner"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _mint_lease(
    *,
    client_id: str = "cli_win_test_01",
    capability_id: str = "mock.echo",
    run_id: str = "wfr_001",
    step_run_id: str = "wfs_001",
    project_id: str = "proj_alpha",
    allowed_url_prefixes: list[str] | None = None,
    ttl_sec: int = 120,
    iat: int | None = None,
    exp: int | None = None,
    version: int = 1,
    overrides: dict[str, Any] | None = None,
    sig_bytes: bytes | None = None,
) -> str:
    """Build a structurally valid ``pblease.v1.<payload>.<sig>`` test token."""
    now_ts = int(time.time())
    eff_iat = now_ts if iat is None else iat
    eff_exp = (eff_iat + ttl_sec) if exp is None else exp
    payload: dict[str, Any] = {
        "v": version,
        "jti": f"lse_{step_run_id}",
        "nonce": "0123456789abcdef0123456789abcdef",
        "run_id": run_id,
        "step_run_id": step_run_id,
        "client_id": client_id,
        "project_id": project_id,
        "capability_id": capability_id,
        "risk_level": "low",
        "allowed_url_prefixes": list(allowed_url_prefixes or []),
        "max_duration_sec": max(1, ttl_sec),
        "iat": eff_iat,
        "exp": eff_exp,
    }
    if overrides:
        for k, v in overrides.items():
            if v is None:
                payload.pop(k, None)
            else:
                payload[k] = v

    p_b64 = (
        base64.urlsafe_b64encode(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        .rstrip(b"=")
        .decode("ascii")
    )
    if sig_bytes is None:
        sig_bytes = hmac.new(
            b"test-signing-key-at-least-32-bytes-long!!",
            f"pblease.v1.{p_b64}".encode("ascii"),
            hashlib.sha256,
        ).digest()
    s_b64 = base64.urlsafe_b64encode(sig_bytes).rstrip(b"=").decode("ascii")
    return f"pblease.v1.{p_b64}.{s_b64}"


def _assert_valid_png(data: bytes) -> None:
    """Verify bytes represent a valid PNG image with IHDR and IEND chunks."""
    assert data.startswith(PNG_MAGIC), "Missing PNG signature"
    assert len(data) <= MAX_SCREENSHOT_BYTES, f"PNG exceeds 5 MiB: {len(data)}"
    # Parse chunks to ensure structural validity
    pos = len(PNG_MAGIC)
    chunk_types: list[bytes] = []
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        pos += 8
        assert pos + length + 4 <= len(data), f"Truncated PNG chunk {ctype!r}"
        chunk_types.append(ctype)
        pos += length + 4
    assert pos == len(data), "Trailing garbage after PNG chunks"
    assert chunk_types[0] == b"IHDR"
    assert b"IDAT" in chunk_types
    assert chunk_types[-1] == b"IEND"


# ===========================================================================
# 1. RunnerConfig & derive_ws_url
# ===========================================================================


class TestRunnerConfigAndWsUrl:
    def test_derive_ws_url_http_to_ws(self) -> None:
        assert (
            derive_ws_url("http://192.168.80.70:8090")
            == "ws://192.168.80.70:8090/ws/clients/connect"
        )
        assert (
            derive_ws_url("http://192.168.80.70:8090/")
            == "ws://192.168.80.70:8090/ws/clients/connect"
        )

    def test_derive_ws_url_https_to_wss_and_subpath(self) -> None:
        assert (
            derive_ws_url("https://brain.internal.lan")
            == "wss://brain.internal.lan/ws/clients/connect"
        )
        assert (
            derive_ws_url("https://brain.internal.lan/pb-api/")
            == "wss://brain.internal.lan/pb-api/ws/clients/connect"
        )
        # Idempotent when /ws/clients/connect is already present
        assert (
            derive_ws_url("https://brain.internal.lan/ws/clients/connect")
            == "wss://brain.internal.lan/ws/clients/connect"
        )

    @pytest.mark.parametrize(
        "bad_url",
        [
            "http://192.168.80.70:8090?token=pb_cli_secret123456",
            "https://brain.lan/ws/clients/connect?token=abc",
            "http://192.168.80.70:8090/?foo=bar",
            "https://brain.lan#frag",
            "http://user:pass@192.168.80.70:8090",
            "ftp://192.168.80.70:8090",
            "javascript:alert(1)",
            "",
        ],
    )
    def test_derive_ws_url_rejects_query_tokens_and_invalid_urls(self, bad_url: str) -> None:
        with pytest.raises(ValueError):
            derive_ws_url(bad_url)
        with pytest.raises(ValueError):
            derive_http_base_url(bad_url)

    def test_derive_ws_url_rejects_query_in_ws_path(self) -> None:
        with pytest.raises(ValueError):
            derive_ws_url("http://192.168.80.70:8090", ws_path="/ws/clients/connect?token=secret")
        with pytest.raises(ValueError):
            derive_ws_url("http://192.168.80.70:8090", ws_path="/ws/clients/connect#hash")

    def test_token_redaction_in_repr_safe_dict_and_logs(self) -> None:
        client_secret = "pb_cli_supersecret_99887766"
        enr_secret = "pb_enr_onetime_55443322"
        lease_secret = _mint_lease()

        cfg = RunnerConfig(
            server_url="https://brain.lan:8443",
            client_id="cli_win_redaction",
            client_token=client_secret,
            enrollment_token=enr_secret,
        )

        assert cfg.ws_url == "wss://brain.lan:8443/ws/clients/connect"
        assert "?" not in cfg.ws_url

        rep = repr(cfg)
        assert client_secret not in rep
        assert enr_secret not in rep
        assert "pb_cli_***" in rep
        assert "pb_enr_***" in rep

        safe = cfg.to_safe_dict()
        assert safe["client_token"] == "pb_cli_***"
        assert safe["enrollment_token"] == "pb_enr_***"

        assert redact_token(lease_secret) == "pblease.v1.***"
        assert redact_token("short") == "***"
        assert redact_token("") == ""

        raw_log = (
            f"auth failed client={client_secret} enroll={enr_secret} "
            f"lease={lease_secret} header=Bearer my_raw_bearer_secret_12345"
        )
        scrubbed = sanitize_log_text(raw_log)
        assert client_secret not in scrubbed
        assert enr_secret not in scrubbed
        assert lease_secret not in scrubbed
        assert "my_raw_bearer_secret_12345" not in scrubbed
        assert scrubbed.count("[REDACTED:pb-token]") == 4

    def test_save_config_omits_enrollment_token_and_sets_0600_posix(
        self, tmp_path: Path
    ) -> None:
        cfg_dir = tmp_path / "runner_cfg"
        cfg_file = cfg_dir / "config.json"
        cfg = RunnerConfig(
            server_url="http://192.168.80.70:8090",
            client_id="cli_lin_save_01",
            display_name="Save Test Runner",
            client_token="pb_cli_persisted_token_abcdef",
            enrollment_token="pb_enr_never_persist_123456",
            project_ids=["proj_1", "proj_2"],
            tags=["windows", "ae"],
            transport_mode="auto",
        )

        saved_path = save_config(cfg, cfg_file)
        assert saved_path == cfg_file
        assert cfg_file.is_file()

        raw_data = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert "enrollment_token" not in raw_data
        assert raw_data["client_token"] == "pb_cli_persisted_token_abcdef"
        assert raw_data["client_id"] == "cli_lin_save_01"

        if os.name != "nt":
            file_mode = stat.S_IMODE(cfg_file.stat().st_mode)
            dir_mode = stat.S_IMODE(cfg_dir.stat().st_mode)
            assert file_mode == 0o600, f"Expected 0o600, got {oct(file_mode)}"
            assert dir_mode == 0o700, f"Expected 0o700, got {oct(dir_mode)}"

        # load_config round-trip + env var override precedence
        reloaded = load_config(
            cfg_file,
            env={
                "PB_RUNNER_TOKEN": "pb_cli_env_override_999999",
                "PB_RUNNER_TRANSPORT_MODE": "poll",
            },
        )
        assert reloaded.client_id == "cli_lin_save_01"
        assert reloaded.client_token == "pb_cli_env_override_999999"
        assert reloaded.enrollment_token is None
        assert reloaded.transport_mode == "poll"

    def test_config_validation_rejects_bad_transport_and_cdp_port(self) -> None:
        with pytest.raises(ValueError, match="transport_mode"):
            RunnerConfig(transport_mode="grpc")
        with pytest.raises(ValueError, match="cdp_port"):
            RunnerConfig(cdp_port=80)
        cfg = RunnerConfig(server_url="http://192.168.80.70:8090?token=leak")
        with pytest.raises(ValueError):
            cfg.validate()


# ===========================================================================
# 2. url_guard (INV-WF-08 anti-SSRF & loopback-only CDP)
# ===========================================================================


class TestUrlGuard:
    LAN_PREFIXES = ["http://192.168.80.10/ae"]

    def test_allows_matching_lan_prefix(self) -> None:
        url = "http://192.168.80.10/ae/dashboard"
        assert validate_target_url(url, self.LAN_PREFIXES) == url
        assert is_url_allowed(url, self.LAN_PREFIXES) is True
        # Exact prefix match and query/fragment on allowed path
        assert (
            validate_target_url("http://192.168.80.10/ae", self.LAN_PREFIXES)
            == "http://192.168.80.10/ae"
        )
        assert (
            validate_target_url(
                "http://192.168.80.10:80/ae/dashboard?tab=jobs#top",
                self.LAN_PREFIXES,
            )
            == "http://192.168.80.10/ae/dashboard?tab=jobs#top"
        )

    @pytest.mark.parametrize(
        "blocked_url",
        [
            # Cloud IMDS / link-local / metadata hostnames
            "http://169.254.169.254/latest/meta-data/",
            "http://[::ffff:169.254.169.254]/latest/meta-data/",
            "http://[fd00:ec2::254]/latest/meta-data/",
            "http://100.100.100.200/latest/meta-data/",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://0.0.0.0/ae/dashboard",
            # Wildcards
            "http://*/ae/dashboard",
            "http://192.168.80.*/ae/dashboard",
            # Userinfo smuggling
            "http://admin:secret@192.168.80.10/ae/dashboard",
            "http://192.168.80.10@evil.example/ae/dashboard",
            # Sibling host
            "http://192.168.80.10.evil.com/ae/dashboard",
            # Sibling path boundary confusion
            "http://192.168.80.10/ae-evil",
            "http://192.168.80.10/ae-evil/dashboard",
            # Path traversal & encoded slashes / backslashes
            "http://192.168.80.10/ae/../admin",
            "http://192.168.80.10/ae/%2e%2e/admin",
            "http://192.168.80.10/ae/%2fadmin",
            "http://192.168.80.10/ae\\..\\admin",
            # Non-http schemes
            "file:///etc/passwd",
            "file:///C:/Windows/win.ini",
            "javascript:alert(1)",
            "data:text/html,<h1>x</h1>",
            "ftp://192.168.80.10/ae/dashboard",
            # Scheme / port mismatch
            "https://192.168.80.10/ae/dashboard",
            "http://192.168.80.10:8080/ae/dashboard",
        ],
    )
    def test_blocks_ssrf_imds_sibling_traversal_and_bad_schemes(
        self, blocked_url: str
    ) -> None:
        with pytest.raises(UrlBlockedByLeaseError) as exc_info:
            validate_target_url(blocked_url, self.LAN_PREFIXES)
        assert exc_info.value.code == "url_blocked_by_lease"
        assert is_url_allowed(blocked_url, self.LAN_PREFIXES) is False

    def test_imds_blocked_even_if_in_allowlist(self) -> None:
        # Even if a malformed/hostile lease lists IMDS or wildcard, url_guard blocks it
        with pytest.raises(UrlBlockedByLeaseError):
            validate_url_prefix("http://169.254.169.254/latest")
        with pytest.raises(UrlBlockedByLeaseError):
            validate_url_prefix("http://192.168.80.10/ae/*")
        with pytest.raises(UrlBlockedByLeaseError):
            validate_target_url(
                "http://169.254.169.254/latest/meta-data",
                ["http://169.254.169.254/latest"],
            )
        assert validate_allowed_prefixes(["http://192.168.80.10/ae", "http://192.168.80.10:80/ae"]) == [
            "http://192.168.80.10/ae"
        ]

    @pytest.mark.parametrize("empty_allowlist", [[], (), None, "http://192.168.80.10/ae"])
    def test_empty_or_invalid_allowlist_fails_closed(self, empty_allowlist: Any) -> None:
        with pytest.raises(UrlBlockedByLeaseError) as exc_info:
            validate_target_url("http://192.168.80.10/ae/dashboard", empty_allowlist)
        assert exc_info.value.code == "url_blocked_by_lease"

    def test_same_origin_helper(self) -> None:
        assert is_same_origin_as_any_prefix(
            "http://192.168.80.10/static/app.js", self.LAN_PREFIXES
        )
        assert not is_same_origin_as_any_prefix(
            "http://192.168.80.10.evil.com/static/app.js", self.LAN_PREFIXES
        )
        assert not is_same_origin_as_any_prefix(
            "http://169.254.169.254/latest/meta-data", self.LAN_PREFIXES
        )

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("http://127.0.0.1:9222", "http://127.0.0.1:9222"),
            ("http://localhost:9222", "http://localhost:9222"),
            ("http://LOCALHOST:9333/", "http://localhost:9333"),
            ("http://[::1]:9222", "http://[::1]:9222"),
        ],
    )
    def test_validate_cdp_endpoint_allows_only_loopback(self, raw: str, expected: str) -> None:
        assert validate_cdp_endpoint(raw) == expected

    @pytest.mark.parametrize(
        "bad_cdp",
        [
            "http://192.168.80.10:9222",
            "http://0.0.0.0:9222",
            "http://169.254.169.254:9222",
            "http://127.0.0.1.evil.com:9222",
            "https://127.0.0.1:9222",
            "ws://127.0.0.1:9222",
            "http://127.0.0.1",
            "http://user:pass@127.0.0.1:9222",
            "http://127.0.0.1:9222/json/version",
            "http://127.0.0.1:9222?token=abc",
            "",
        ],
    )
    def test_validate_cdp_endpoint_rejects_non_loopback_and_malformed(
        self, bad_cdp: str
    ) -> None:
        with pytest.raises(UrlBlockedByLeaseError) as exc_info:
            validate_cdp_endpoint(bad_cdp)
        assert exc_info.value.code == "unsafe_cdp_endpoint"


# ===========================================================================
# 3. WebAEExecutor(mock_mode=True)
# ===========================================================================


class TestWebAEExecutorMock:
    PREFIXES = ["http://192.168.80.10/ae"]

    def test_happy_path_actions_and_valid_png_screenshot(self, tmp_path: Path) -> None:
        executor = WebAEExecutor(profile_dir=tmp_path / "profile", mock_mode=True)
        logs: list[tuple[str, str]] = []
        uploaded: list[tuple[str, bytes, str]] = []

        async def _on_log(level: str, msg: str) -> None:
            logs.append((level, msg))

        async def _on_artifact(name: str, data: bytes, mime: str) -> str:
            uploaded.append((name, data, mime))
            return f"art_{len(uploaded)}"

        task_input = {
            "target_url": "http://192.168.80.10/ae/dashboard",
            "capture_screenshot": True,
            "actions": [
                {"op": "goto", "url": "http://192.168.80.10/ae/orders"},
                {"op": "click", "selector": "#new-order"},
                {"op": "fill", "selector": "input[name='sku']", "value": "WIDGET-42"},
                {"op": "extract_text", "selector": ".order-status", "key": "status_text"},
                {"op": "screenshot"},
            ],
        }

        result = asyncio.run(
            executor.execute(
                task_input,
                allowed_url_prefixes=self.PREFIXES,
                on_log=_on_log,
                on_artifact=_on_artifact,
            )
        )

        assert result["status"] == "succeeded"
        assert result["mock"] is True
        assert result["final_url"] == "http://192.168.80.10/ae/orders"
        assert result["steps_executed"] == 5
        assert result["extracted"]["status_text"] == "mock_text(.order-status)"
        assert result["screenshot_artifact_id"] == "art_2"
        assert len(result["screenshots"]) == 2
        assert len(uploaded) == 2
        for name, data, mime in uploaded:
            assert mime == "image/png"
            assert name.endswith(".png")
            _assert_valid_png(data)
        assert any("extract_text status_text" in msg for _, msg in logs)

    def test_url_blocked_by_lease_on_disallowed_initial_url_and_goto(
        self, tmp_path: Path
    ) -> None:
        executor = WebAEExecutor(profile_dir=tmp_path / "profile", mock_mode=True)

        # Disallowed initial target_url
        with pytest.raises(UrlBlockedByLeaseError) as exc_initial:
            asyncio.run(
                executor.execute(
                    {"target_url": "http://169.254.169.254/latest/meta-data/", "actions": []},
                    allowed_url_prefixes=self.PREFIXES,
                )
            )
        assert exc_initial.value.code == "url_blocked_by_lease"

        # Disallowed goto inside actions
        with pytest.raises(UrlBlockedByLeaseError) as exc_goto:
            asyncio.run(
                executor.execute(
                    {
                        "target_url": "http://192.168.80.10/ae/dashboard",
                        "actions": [{"op": "goto", "url": "http://192.168.80.10/ae-evil"}],
                    },
                    allowed_url_prefixes=self.PREFIXES,
                )
            )
        assert exc_goto.value.code == "url_blocked_by_lease"

    def test_url_blocked_by_lease_on_disallowed_redirect(self, tmp_path: Path) -> None:
        executor = WebAEExecutor(
            profile_dir=tmp_path / "profile",
            mock_mode=True,
            mock_redirect_map={
                "http://192.168.80.10/ae/sso": "http://192.168.80.10.evil.com/steal",
            },
        )
        with pytest.raises(UrlBlockedByLeaseError) as exc_info:
            asyncio.run(
                executor.execute(
                    {"target_url": "http://192.168.80.10/ae/sso", "actions": []},
                    allowed_url_prefixes=self.PREFIXES,
                )
            )
        assert exc_info.value.code == "url_blocked_by_lease"

    def test_feature_not_enabled_for_project_session_config(self, tmp_path: Path) -> None:
        executor = WebAEExecutor(profile_dir=tmp_path / "profile", mock_mode=True)
        with pytest.raises(FeatureNotEnabledError) as exc_info:
            asyncio.run(
                executor.execute(
                    {
                        "target_url": "http://192.168.80.10/ae/dashboard",
                        "auth_mode": "project_session_config",
                        "actions": [],
                    },
                    allowed_url_prefixes=self.PREFIXES,
                )
            )
        assert exc_info.value.error_code == "feature_not_enabled"
        assert exc_info.value.status_code == 400

    @pytest.mark.parametrize("lock_kind", ["SingletonLock", "lockfile", "dangling_symlink"])
    def test_chrome_profile_locked_never_kills_chrome(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        lock_kind: str,
    ) -> None:
        profile_dir = tmp_path / f"chrome_prof_{lock_kind}"
        profile_dir.mkdir(parents=True)
        if lock_kind == "dangling_symlink":
            if os.name == "nt":
                pytest.skip("POSIX dangling symlink test")
            lock_path = profile_dir / "SingletonLock"
            os.symlink("workstation-99999", lock_path)
        else:
            lock_path = profile_dir / lock_kind
            lock_path.write_text("locked", encoding="utf-8")

        kill_called = False

        def _forbid_kill(*_args: Any, **_kwargs: Any) -> None:
            nonlocal kill_called
            kill_called = True
            raise AssertionError("WebAEExecutor must NEVER call os.kill on Chrome!")

        monkeypatch.setattr(os, "kill", _forbid_kill)

        locked, detail = check_chrome_profile_lock(profile_dir)
        assert locked is True
        assert detail

        executor = WebAEExecutor(profile_dir=profile_dir, mock_mode=True)
        result = asyncio.run(
            executor.execute(
                {
                    "target_url": "http://192.168.80.10/ae/dashboard",
                    "profile_strategy": "dedicated_automation_profile",
                    "actions": [{"op": "click", "selector": "#btn"}],
                },
                allowed_url_prefixes=self.PREFIXES,
            )
        )

        assert result["status"] == "failed"
        assert result["error_code"] == "chrome_profile_locked"
        assert kill_called is False
        assert os.path.lexists(lock_path), "Lock file must not be deleted or tampered with"

    def test_cdp_attach_strategy_enforces_loopback(self, tmp_path: Path) -> None:
        executor = WebAEExecutor(profile_dir=tmp_path / "profile", mock_mode=True)
        with pytest.raises(UrlBlockedByLeaseError) as exc_info:
            asyncio.run(
                executor.execute(
                    {
                        "target_url": "http://192.168.80.10/ae/dashboard",
                        "profile_strategy": "cdp_attach_localhost",
                        "cdp_url": "http://192.168.80.99:9222",
                        "actions": [],
                    },
                    allowed_url_prefixes=self.PREFIXES,
                )
            )
        assert exc_info.value.code == "unsafe_cdp_endpoint"

    def test_abort_event_cancels_under_500ms(self, tmp_path: Path) -> None:
        executor = WebAEExecutor(
            profile_dir=tmp_path / "profile",
            mock_mode=True,
            mock_step_delay_sec=2.0,
        )

        async def _scenario() -> tuple[dict[str, Any], float]:
            abort_event = asyncio.Event()
            task = asyncio.create_task(
                executor.execute(
                    {
                        "target_url": "http://192.168.80.10/ae/dashboard",
                        "actions": [
                            {"op": "click", "selector": "#slow-step-1"},
                            {"op": "click", "selector": "#slow-step-2"},
                        ],
                    },
                    allowed_url_prefixes=self.PREFIXES,
                    abort_event=abort_event,
                )
            )
            await asyncio.sleep(0.03)
            t0 = time.monotonic()
            abort_event.set()
            res = await task
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            return res, elapsed_ms

        result, elapsed_ms = asyncio.run(_scenario())
        assert result["status"] == "aborted"
        assert result["error_code"] == "task_aborted"
        assert elapsed_ms < 500.0, f"Abort took {elapsed_ms:.1f}ms (>= 500ms)"

    def test_oversized_screenshot_rejected(self, tmp_path: Path) -> None:
        executor = WebAEExecutor(
            profile_dir=tmp_path / "profile",
            mock_mode=True,
            max_screenshot_bytes=1024,
        )
        with pytest.raises(WebAEExecutionError) as exc_info:
            executor._cap_screenshot_bytes(b"\x00" * 2048)
        assert exc_info.value.error_code == "screenshot_too_large"
        assert exc_info.value.status_code == 413


# ===========================================================================
# 4. PBRunner, RunnerTransport & RunnerTrayController
# ===========================================================================


class TestPBRunnerAndTray:
    def _make_mock_runner(
        self,
        *,
        client_id: str = "cli_win_test_01",
        paused: bool = False,
        ws_connector: Any = None,
    ) -> tuple[PBRunner, list[dict[str, Any]], httpx.AsyncClient]:
        recorded: list[dict[str, Any]] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            body: Any = {}
            if request.content:
                try:
                    body = json.loads(request.content.decode("utf-8"))
                except Exception:
                    body = {"raw_len": len(request.content)}
            recorded.append(
                {
                    "method": request.method,
                    "url": str(request.url),
                    "headers": dict(request.headers),
                    "body": body,
                }
            )
            return httpx.Response(200, json={"status": "ok"})

        cfg = RunnerConfig(
            server_url="http://192.168.80.70:8090",
            client_id=client_id,
            display_name="Mock Test Runner",
            client_token="pb_cli_runner_secret_token_9876",
            transport_mode="poll",
        )
        http_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
        transport = RunnerTransport(cfg, http_client=http_client, ws_connector=ws_connector)
        runner = PBRunner(cfg, transport=transport, paused=paused)
        runner.register_executor(MOCK_ECHO_CAPABILITY, mock_echo_executor)
        return runner, recorded, http_client

    def test_parse_and_validate_lease_rejects_malformed_expired_and_mismatched(self) -> None:
        now_ts = int(time.time())
        good = _mint_lease(
            client_id="cli_win_test_01",
            capability_id="mock.echo",
            run_id="wfr_1",
            step_run_id="wfs_1",
        )
        claims = parse_and_validate_lease(
            good,
            expected_client_id="cli_win_test_01",
            expected_capability_id="mock.echo",
            expected_run_id="wfr_1",
            expected_step_run_id="wfs_1",
        )
        assert claims["jti"] == "lse_wfs_1"

        cases: list[tuple[Any, str]] = [
            (None, "invalid_lease_format"),
            ("", "invalid_lease_format"),
            ("not-a-lease", "invalid_lease_format"),
            ("pblease.v1.onlythree", "invalid_lease_format"),
            ("pblease.v2.abc.def", "invalid_lease_format"),
            (_mint_lease(sig_bytes=b"short-sig"), "invalid_lease_format"),
            (_mint_lease(version=2), "invalid_lease_version"),
            (_mint_lease(overrides={"jti": None}), "lease_missing_claim"),
            (_mint_lease(iat=now_ts - 120, exp=now_ts - 1), "lease_expired"),
            (_mint_lease(iat=now_ts, exp=now_ts), "lease_expired"),
            (_mint_lease(iat=now_ts + 300, exp=now_ts + 420), "lease_not_yet_valid"),
            (_mint_lease(client_id="cli_other_machine"), "lease_client_mismatch"),
            (_mint_lease(capability_id="web_ae.open_and_execute"), "lease_capability_mismatch"),
            (_mint_lease(run_id="wfr_other"), "lease_run_mismatch"),
            (_mint_lease(run_id="wfr_001", step_run_id="wfs_other"), "lease_step_mismatch"),
        ]

        for bad_lease, expected_code in cases:
            with pytest.raises(LeaseValidationError) as exc_info:
                parse_and_validate_lease(
                    bad_lease,
                    expected_client_id="cli_win_test_01",
                    expected_capability_id="mock.echo",
                    expected_run_id="wfr_001",
                    expected_step_run_id="wfs_001",
                    now=now_ts,
                )
            assert exc_info.value.code == expected_code, (
                f"Expected {expected_code}, got {exc_info.value.code}"
            )

    def test_runner_dispatch_rejects_bad_lease_fail_closed(self) -> None:
        async def _scenario() -> None:
            runner, recorded, http_client = self._make_mock_runner()
            executed = False

            async def _spy_exec(ctx: TaskContext, task_input: dict[str, Any]) -> dict[str, Any]:
                nonlocal executed
                executed = True
                return {"ok": True}

            runner.register_executor(MOCK_ECHO_CAPABILITY, _spy_exec)
            try:
                now_ts = int(time.time())
                expired_lease = _mint_lease(
                    client_id=runner.config.client_id,
                    capability_id="mock.echo",
                    iat=now_ts - 200,
                    exp=now_ts - 10,
                )
                wrong_client_lease = _mint_lease(
                    client_id="cli_wrong_client",
                    capability_id="mock.echo",
                )
                wrong_cap_lease = _mint_lease(
                    client_id=runner.config.client_id,
                    capability_id="web_ae.open_and_execute",
                )

                for bad_lease, expected_code in (
                    ("pblease.v1.bad.sig", "invalid_lease_format"),
                    (expired_lease, "lease_expired"),
                    (wrong_client_lease, "lease_client_mismatch"),
                    (wrong_cap_lease, "lease_capability_mismatch"),
                ):
                    res = await runner.handle_task_dispatch(
                        {
                            "type": "task.dispatch",
                            "run_id": "wfr_001",
                            "step_run_id": "wfs_001",
                            "capability_id": "mock.echo",
                            "lease": bad_lease,
                            "input": {"message": "nope"},
                        }
                    )
                    assert res["status"] == "rejected"
                    assert res["error_code"] == expected_code

                assert executed is False
                assert runner.active_task_count == 0
                assert recorded == []
            finally:
                await runner.stop()
                await http_client.aclose()

        asyncio.run(_scenario())

    def test_pause_blocks_dispatch_and_sends_paused_nack(self) -> None:
        async def _scenario() -> None:
            runner, recorded, http_client = self._make_mock_runner(paused=True)
            handler_invoked = False

            async def _never_run(ctx: TaskContext, task_input: dict[str, Any]) -> dict[str, Any]:
                nonlocal handler_invoked
                handler_invoked = True
                return {"ok": True}

            runner.register_executor(MOCK_ECHO_CAPABILITY, _never_run)
            try:
                lease = _mint_lease(
                    client_id=runner.config.client_id,
                    capability_id="mock.echo",
                    run_id="wfr_pause",
                    step_run_id="wfs_pause",
                )
                res = await runner.handle_task_dispatch(
                    {
                        "type": "task.dispatch",
                        "run_id": "wfr_pause",
                        "step_run_id": "wfs_pause",
                        "capability_id": "mock.echo",
                        "lease": lease,
                        "input": {"message": "blocked"},
                    }
                )
                assert res["status"] == "paused"
                assert res["reason"] == "runner_paused"
                assert handler_invoked is False
                assert runner.active_task_count == 0

                # Verify paused nack was sent to /ack with Bearer + X-PB-Task-Lease (no query token)
                assert len(recorded) == 1
                call = recorded[0]
                assert call["url"].endswith("/tasks/wfs_pause/ack")
                assert "?" not in call["url"]
                assert call["body"]["status"] == "paused"
                assert call["body"]["reason"] == "runner_paused"
                assert call["headers"]["authorization"] == f"Bearer {runner.config.client_token}"
                assert call["headers"]["x-pb-task-lease"] == lease
            finally:
                await runner.stop()
                await http_client.aclose()

        asyncio.run(_scenario())

    def test_control_kill_aborts_active_task_under_500ms(self) -> None:
        async def _scenario() -> None:
            runner, recorded, http_client = self._make_mock_runner()
            started_evt = asyncio.Event()
            hook_fired = asyncio.Event()

            async def _slow_handler(ctx: TaskContext, task_input: dict[str, Any]) -> dict[str, Any]:
                ctx.add_abort_hook(lambda: hook_fired.set())
                started_evt.set()
                await asyncio.sleep(10.0)
                return {"done": True}

            runner.register_executor(
                {**MOCK_ECHO_CAPABILITY, "capability_id": "mock.slow"},
                _slow_handler,
            )
            try:
                lease = _mint_lease(
                    client_id=runner.config.client_id,
                    capability_id="mock.slow",
                    run_id="wfr_kill",
                    step_run_id="wfs_kill",
                )
                sched = await runner.handle_task_dispatch(
                    {
                        "type": "task.dispatch",
                        "run_id": "wfr_kill",
                        "step_run_id": "wfs_kill",
                        "capability_id": "mock.slow",
                        "lease": lease,
                        "input": {},
                    }
                )
                assert sched["status"] == "scheduled"
                await asyncio.wait_for(started_evt.wait(), timeout=1.0)
                assert runner.active_task_count == 1

                # Trigger via transport frame dispatch (exact production path)
                t0 = time.monotonic()
                await runner.transport.handle_server_frame(
                    {
                        "type": "control.kill",
                        "step_run_id": "wfs_kill",
                        "reason": "operator_kill_switch",
                    }
                )
                await asyncio.wait_for(hook_fired.wait(), timeout=0.5)
                # Wait for task cleanup
                while runner.active_task_count > 0:
                    await asyncio.sleep(0.005)
                elapsed_ms = (time.monotonic() - t0) * 1000.0

                assert elapsed_ms < 500.0, f"control.kill took {elapsed_ms:.1f}ms (>= 500ms)"
                assert hook_fired.is_set()
                assert runner.active_task_count == 0

                complete_calls = [c for c in recorded if c["url"].endswith("/complete")]
                assert len(complete_calls) == 1
                assert complete_calls[0]["body"]["status"] == "killed"
                assert complete_calls[0]["body"]["error_code"] == "killed_by_control"
            finally:
                await runner.stop()
                await http_client.aclose()

        asyncio.run(_scenario())

    def test_happy_path_dispatch_and_ws_auth_no_query_token(self) -> None:
        sent_ws_frames: list[dict[str, Any]] = []
        ws_connect_urls: list[str] = []

        class _FakeWS:
            def __init__(self) -> None:
                self._inbox: asyncio.Queue[str | None] = asyncio.Queue()

            async def send(self, raw: str) -> None:
                frame = json.loads(raw)
                sent_ws_frames.append(frame)
                if frame.get("type") == "auth":
                    await self._inbox.put(json.dumps({"type": "auth_ok"}))
                    await self._inbox.put(None)

            async def recv(self) -> str | None:
                return await self._inbox.get()

            async def close(self) -> None:
                pass

        @asynccontextmanager
        async def _fake_ws_connector(url: str, headers: dict[str, str], _ssl: Any):
            ws_connect_urls.append(url)
            assert "?" not in url and "token" not in url
            assert headers.get("Authorization") == "Bearer pb_cli_runner_secret_token_9876"
            yield _FakeWS()

        async def _scenario() -> None:
            runner, recorded, http_client = self._make_mock_runner(
                ws_connector=_fake_ws_connector
            )
            try:
                await runner.transport.run_ws_session()
                assert ws_connect_urls == ["ws://192.168.80.70:8090/ws/clients/connect"]
                assert sent_ws_frames[0]["type"] == "auth"
                assert sent_ws_frames[0]["client_id"] == runner.config.client_id

                # Execute mock.echo end-to-end
                lease = _mint_lease(
                    client_id=runner.config.client_id,
                    capability_id="mock.echo",
                    run_id="wfr_ok",
                    step_run_id="wfs_ok",
                )
                sched = await runner.handle_task_dispatch(
                    {
                        "type": "task.dispatch",
                        "run_id": "wfr_ok",
                        "step_run_id": "wfs_ok",
                        "capability_id": "mock.echo",
                        "lease": lease,
                        "input": {"message": "hello-runner"},
                    }
                )
                assert sched["status"] == "scheduled"
                while runner.active_task_count > 0:
                    await asyncio.sleep(0.01)

                complete_calls = [c for c in recorded if c["url"].endswith("/complete")]
                assert len(complete_calls) == 1
                assert complete_calls[0]["body"]["status"] == "done"
                assert complete_calls[0]["body"]["output"]["echo"] == "hello-runner"
            finally:
                await runner.stop()
                await http_client.aclose()

        asyncio.run(_scenario())

    def test_tray_headless_degradation_and_status_transitions(self) -> None:
        pause_events: list[bool] = []
        stop_calls = 0
        quit_calls = 0

        def _on_stop() -> None:
            nonlocal stop_calls
            stop_calls += 1

        def _on_quit() -> None:
            nonlocal quit_calls
            quit_calls += 1

        tray = RunnerTrayController(
            client_name="Win-AE-01",
            on_pause_change=pause_events.append,
            on_stop_current_task=_on_stop,
            on_quit=_on_quit,
            headless=True,
        )

        assert tray.is_gui_mode is False
        assert tray.status == STATUS_DISCONNECTED
        assert tray.paused is False

        tray.start(background=True)
        assert tray.get_state()["running"] is True
        assert tray.get_state()["gui_mode"] is False

        # Connected -> Busy -> Stop Current Task -> Connected
        tray.set_status(STATUS_CONNECTED)
        assert tray.status == STATUS_CONNECTED

        tray.set_status(STATUS_BUSY, task_id="wfs_42")
        assert tray.status == STATUS_BUSY
        assert tray.current_task_id == "wfs_42"

        tray.stop_current_task()
        assert stop_calls == 1
        assert tray.status == STATUS_CONNECTED
        assert tray.current_task_id is None

        # Pause -> Resume -> toggle_pause
        tray.pause()
        assert tray.paused is True
        assert tray.status == STATUS_PAUSED
        assert pause_events == [True]

        tray.resume()
        assert tray.paused is False
        assert tray.status == STATUS_CONNECTED
        assert pause_events == [True, False]

        assert tray.toggle_pause() is True
        assert tray.status == STATUS_PAUSED
        assert tray.toggle_pause() is False
        assert tray.status == STATUS_CONNECTED

        # Invalid status fails closed
        with pytest.raises(ValueError):
            tray.set_status("UnknownStatus")

        # Headless CLI interactive loop
        out = io.StringIO()
        inp = io.StringIO("t\np\ns\nhelp\nq\n")
        tray.run_cli_loop(input_stream=inp, output_stream=out)
        transcript = out.getvalue()
        assert "Win-AE-01 - Connected" in transcript
        assert "Runner is now Paused" in transcript
        assert "Stop signal sent" in transcript
        assert "Commands:" in transcript
        assert "Quitting runner..." in transcript
        assert tray.quit_requested is True
        assert quit_calls == 1
        assert tray.get_state()["running"] is False

    def test_zero_inbound_socket_listening_static_and_runtime(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # 1. Static AST audit across all pb_runner/*.py modules:
        #    forbid server socket / HTTP server creation primitives.
        forbidden_calls = {
            "listen",
            "accept",
            "start_server",
            "create_server",
            "HTTPServer",
            "ThreadingHTTPServer",
            "TCPServer",
        }
        runner_files = [
            PB_RUNNER_DIR / name
            for name in (
                "config.py",
                "transport.py",
                "runner.py",
                "url_guard.py",
                "web_ae_executor.py",
                "tray.py",
            )
        ]
        for path in runner_files:
            assert path.is_file(), f"Missing runner module {path}"
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    func = node.func
                    call_name = (
                        func.attr
                        if isinstance(func, ast.Attribute)
                        else (func.id if isinstance(func, ast.Name) else "")
                    )
                    assert call_name not in forbidden_calls, (
                        f"Inbound server call {call_name!r} forbidden in {path.name}:{node.lineno}"
                    )

        # 2. Runtime trap: ensure bind/listen/start_server are never called during
        #    enrollment, poll, task dispatch, WebAE mock execution, and tray lifecycle.
        def _forbid_inbound(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("pb_runner must NEVER bind or listen on any inbound socket!")

        monkeypatch.setattr(socket.socket, "bind", _forbid_inbound)
        monkeypatch.setattr(socket.socket, "listen", _forbid_inbound)
        monkeypatch.setattr(asyncio, "start_server", _forbid_inbound)

        async def _exercise_all() -> None:
            def _mock_http(request: httpx.Request) -> httpx.Response:
                if request.url.path.endswith("/register"):
                    return httpx.Response(
                        200,
                        json={
                            "client_id": "cli_zero_port",
                            "client_token": "pb_cli_enrolled_zero_port_1234",
                            "status": "approved",
                        },
                    )
                if request.url.path.endswith("/poll"):
                    return httpx.Response(204)
                return httpx.Response(200, json={"status": "ok"})

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(_mock_http)
            ) as http_client:
                enroll_resp = await enroll_client(
                    "http://192.168.80.70:8090",
                    "pb_enr_once_12345678",
                    "cli_zero_port",
                    "Zero Port Runner",
                    [MOCK_ECHO_CAPABILITY],
                    http_client=http_client,
                )
                assert enroll_resp["client_token"].startswith("pb_cli_")

                cfg = RunnerConfig(
                    server_url="http://192.168.80.70:8090",
                    client_id="cli_zero_port",
                    client_token=enroll_resp["client_token"],
                    transport_mode="poll",
                )
                transport = RunnerTransport(cfg, http_client=http_client)
                runner = PBRunner(cfg, transport=transport)
                runner.register_executor(MOCK_ECHO_CAPABILITY, mock_echo_executor)
                assert await transport.poll_once(wait_sec=1) is True

                web_exec = WebAEExecutor(profile_dir=tmp_path / "prof", mock_mode=True)
                res = await web_exec.execute(
                    {"target_url": "http://192.168.80.10/ae/home", "actions": []},
                    allowed_url_prefixes=["http://192.168.80.10/ae"],
                )
                assert res["status"] == "succeeded"

                tray = RunnerTrayController(headless=True)
                tray.start()
                tray.set_status(STATUS_CONNECTED)
                tray.quit()

                await runner.stop()

        asyncio.run(_exercise_all())

    def test_p1_5_register_web_ae_executor_and_cli_flags_match_readme(
        self, tmp_path: Path
    ) -> None:
        from pb_runner.runner import _try_register_default_executors, build_arg_parser
        from pb_runner.web_ae_executor import (
            CAPABILITY_ID as WEB_AE_CAPABILITY_ID,
            register_web_ae_executor,
        )

        # 1. Non-mock auto-discovery registers web_ae.open_and_execute with config profile_dir.
        profile_dir = tmp_path / "pb-chrome-profile"
        cfg = RunnerConfig(
            server_url="http://192.168.80.70:8090",
            client_id="cli_win_reg",
            client_token="pb_cli_win_reg_secret_token_1234",
            chrome_profile_dir=str(profile_dir),
            transport_mode="poll",
        )
        auto_runner = PBRunner(cfg)
        _try_register_default_executors(auto_runner, mock_mode=False)
        caps = [c["capability_id"] for c in auto_runner.get_capabilities()]
        assert WEB_AE_CAPABILITY_ID in caps

        # 2. Explicit register_web_ae_executor(mock_mode=True) wires log, artifact, abort_event.
        async def _exercise_registered_handler() -> None:
            recorded: list[tuple[str, dict[str, Any]]] = []

            def _mock_http(request: httpx.Request) -> httpx.Response:
                if request.url.path.endswith("/artifact"):
                    return httpx.Response(201, json={"artifact_id": "art_reg_1"})
                body = json.loads(request.content.decode("utf-8")) if request.content else {}
                recorded.append((request.url.path, body))
                return httpx.Response(200, json={"status": "ok"})

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(_mock_http)
            ) as http_client:
                transport = RunnerTransport(cfg, http_client=http_client)
                runner = PBRunner(cfg, transport=transport)
                executor = register_web_ae_executor(
                    runner, config=cfg, mock_mode=True
                )
                assert executor.profile_dir == profile_dir
                assert WEB_AE_CAPABILITY_ID in [c["capability_id"] for c in runner.get_capabilities()]

                lease = _mint_lease(
                    client_id=cfg.client_id,
                    capability_id=WEB_AE_CAPABILITY_ID,
                    run_id="wfr_reg",
                    step_run_id="wfs_reg",
                    allowed_url_prefixes=["http://192.168.80.10/ae"],
                )
                sched = await runner.handle_task_dispatch(
                    {
                        "type": "task.dispatch",
                        "run_id": "wfr_reg",
                        "step_run_id": "wfs_reg",
                        "capability_id": WEB_AE_CAPABILITY_ID,
                        "lease": lease,
                        "input": {
                            "target_url": "http://192.168.80.10/ae/home",
                            "capture_screenshot": True,
                            "actions": [],
                        },
                    }
                )
                assert sched["status"] == "scheduled"
                while runner.active_task_count > 0:
                    await asyncio.sleep(0.01)

                complete_calls = [body for path, body in recorded if path.endswith("/complete")]
                assert len(complete_calls) == 1
                assert complete_calls[0]["status"] == "done"
                assert complete_calls[0]["output"]["screenshot_artifact_id"] == "art_reg_1"
                await runner.stop()

        asyncio.run(_exercise_registered_handler())

        # 3. CLI parser accepts exact flags documented in README-windows.md.
        parser = build_arg_parser()
        parsed = parser.parse_args(
            ["--enroll", "--server-url", "https://pb.internal.local", "--display-name", "WIN-QA-01"]
        )
        assert parsed.enroll is True
        assert parsed.server_url == "https://pb.internal.local"
        assert parsed.display_name == "WIN-QA-01"

        readme_text = (PB_RUNNER_DIR / "README-windows.md").read_text(encoding="utf-8")
        assert "pb_runner.runner --enroll" in readme_text
        assert "PB_RUNNER_ENROLLMENT_TOKEN" in readme_text
        assert "/workflows/clients/{client_id}/poll" in readme_text
        assert "pb_runner.runner enroll" not in readme_text
        assert "pb_runner.runner run " not in readme_text
        assert "--enrollment-token" not in readme_text
