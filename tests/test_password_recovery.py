"""Comprehensive security, E2E, CLI, RBAC, and UI tests for Air-Gapped Password Recovery.

Covers:
1. Recovery code format, 120-bit unambiguous alphabet, normalization, SHA-256 hashing & TTL clamping.
2. Happy Path E2E: admin issuance (``POST /auth/accounts/{u}/recovery-code``) & core ``issue_recovery_code``,
   zero plaintext code in DB & audit logs, public ``POST /auth/reset-password/confirm`` without Bearer token
   under ``PB_REQUIRE_REST_AUTH=true`` using case-insensitive email + spaced/lowercase recovery code,
   old password failure, old session revocation (401), lockout clearance, and clean new-password login.
3. Happy Path CLI: ``python -m projectbrain.main reset-password`` with ``--generate-recovery-code``
   and ``--password-stdin`` against isolated temporary SQLite databases via ``--env-file``.
4. Security & Exception Corner Cases:
   - Single-use replay rejection (uniform 401)
   - Superseded code automatic revocation
   - Expired code rejection (uniform 401)
   - Anti-enumeration uniform 401 across nonexistent user, wrong code, expired code, disabled & suspended accounts
   - Weak password (<8 chars) rejected with 400 BEFORE consuming recovery code or incrementing attempts
   - Per-token brute-force lock: 5 wrong attempts auto-revoke active token so attempt 6 with real code fails
   - Sliding-window IP+identifier rate limit returning 429 with ``Retry-After`` header
   - RBAC (401 unauthenticated, 403 non-admin, 200 admin) & ``PB_READ_ONLY=true`` (403 on both routes)
   - ``GET /login`` UI presence checks (``#loginForgotPasswordBtn``, ``#loginResetPanel``,
     ``#loginResetForm``, ``#loginResetCode``, and ``.dashboard-container`` starting with ``inert``).

Strictly isolated to temporary SQLite databases under ``tmp_path``; never touches live PG or repo ``./data/``.
"""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict

import pytest

from projectbrain.core.db import db
from projectbrain.server.password_recovery import (
    _GENERIC_RESET_ERROR,
    _RECOVERY_ALPHABET,
    confirm_recovery_code_reset,
    ensure_password_reset_table,
    generate_recovery_code,
    hash_recovery_code,
    issue_recovery_code,
    normalize_recovery_code,
)
from projectbrain.server.routes import auth as auth_routes
from tests.ges_helpers import (
    TEST_PB_SECRET_KEY,
    login_session,
    make_ges_client,
    seed_account,
)

REPO_ROOT = Path(__file__).resolve().parent.parent

_RECOVERY_CODE_RE = re.compile(
    r"^PBR-[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{4}"
    r"(?:-[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{4}){5}$"
)
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_CLI_CODE_EXTRACT_RE = re.compile(r"Recovery Code:\s*(PBR-[A-Z2-9-]+)")


@pytest.fixture(autouse=True)
def _reset_recovery_rate_limits_between_tests() -> Any:
    auth_routes.reset_password_recovery_rate_limits()
    yield
    auth_routes.reset_password_recovery_rate_limits()


def _auth_header(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _assert_zero_plaintext_in_db_and_audit(
    conn_or_db: Any,
    plaintext_code: str,
    *,
    raw_sqlite: bool = False,
) -> None:
    """Assert neither raw nor normalized plaintext recovery code appears anywhere in token or audit tables."""
    normalized = normalize_recovery_code(plaintext_code)
    variants = {
        plaintext_code,
        plaintext_code.lower(),
        normalized,
        normalized.lower(),
    }

    if raw_sqlite:
        conn_or_db.row_factory = sqlite3.Row
        token_rows = [
            dict(r)
            for r in conn_or_db.execute("SELECT * FROM auth_password_reset_tokens").fetchall()
        ]
        audit_rows = [
            dict(r)
            for r in conn_or_db.execute("SELECT * FROM auth_audit_logs").fetchall()
        ]
    else:
        token_rows = conn_or_db.fetchall("SELECT * FROM auth_password_reset_tokens")
        audit_rows = conn_or_db.fetchall("SELECT * FROM auth_audit_logs")

    assert token_rows, "Expected at least one row in auth_password_reset_tokens"
    for row in token_rows:
        assert _SHA256_HEX_RE.fullmatch(str(row.get("code_hash") or "")), (
            f"code_hash is not a 64-char SHA-256 hex digest: {row.get('code_hash')!r}"
        )
        serialized = " ".join(str(v) for v in row.values() if v is not None)
        for secret_variant in variants:
            assert secret_variant not in serialized, (
                f"Plaintext recovery code leaked into auth_password_reset_tokens row: {row!r}"
            )

    for row in audit_rows:
        serialized = " ".join(str(v) for v in row.values() if v is not None)
        for secret_variant in variants:
            assert secret_variant not in serialized, (
                f"Plaintext recovery code leaked into auth_audit_logs row: {row!r}"
            )


def _write_isolated_cli_env(tmp_path: Path, db_path: Path) -> Path:
    env_file = tmp_path / ".env.cli"
    env_file.write_text(
        "\n".join(
            [
                "PB_METADATA_BACKEND=sqlite",
                "OM_METADATA_BACKEND=sqlite",
                f"PB_DB_PATH={db_path}",
                f"OM_DB_PATH={db_path}",
                f"PB_DB_URL=sqlite:///{db_path}",
                f"OM_DB_URL=sqlite:///{db_path}",
                f"PB_SECRET_KEY={TEST_PB_SECRET_KEY}",
                "PB_REQUIRE_REST_AUTH=true",
                "PB_ODC_LOCAL_ONLY=true",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return env_file


def _clean_subprocess_env() -> Dict[str, str]:
    sub_env = dict(os.environ)
    for key in (
        "PB_DB_URL",
        "OM_DB_URL",
        "PB_DB_PATH",
        "OM_DB_PATH",
        "PB_METADATA_BACKEND",
        "OM_METADATA_BACKEND",
        "PB_READ_ONLY",
        "OM_READ_ONLY",
    ):
        sub_env.pop(key, None)
    src_path = str(REPO_ROOT / "src")
    existing_pp = sub_env.get("PYTHONPATH", "")
    sub_env["PYTHONPATH"] = f"{src_path}:{existing_pp}" if existing_pp else src_path
    return sub_env


def _seed_isolated_sqlite_admin(
    db_path: Path,
    *,
    username: str = "admin",
    password: str = "OldAdminPass!1234",
    email: str = "admin@odc.local",
) -> None:
    """Create minimal Master DB auth tables and seed an admin user directly in an isolated SQLite file."""
    conn = sqlite3.connect(str(db_path))
    try:
        now = int(time.time())
        pw_hash = auth_routes._hash_password(password)
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS mcp_accounts (
                username TEXT PRIMARY KEY,
                token TEXT NOT NULL UNIQUE,
                role TEXT NOT NULL,
                allowed_tools TEXT,
                created_at INTEGER NOT NULL,
                email TEXT,
                display_name TEXT,
                password_hash TEXT,
                status TEXT DEFAULT 'active',
                allowed_projects TEXT DEFAULT '*',
                failed_login_count INTEGER DEFAULT 0,
                locked_until BIGINT DEFAULT 0,
                last_login_at BIGINT,
                updated_at BIGINT,
                managed_by TEXT,
                role_preset TEXT,
                primary_project_id TEXT,
                disabled_at BIGINT,
                disabled_by TEXT,
                disabled_reason TEXT
            );
            CREATE TABLE IF NOT EXISTS auth_sessions (
                session_id TEXT PRIMARY KEY,
                token_hash TEXT UNIQUE NOT NULL,
                username TEXT NOT NULL,
                ip_address TEXT,
                user_agent TEXT,
                created_at BIGINT NOT NULL,
                expires_at BIGINT NOT NULL,
                last_seen_at BIGINT NOT NULL,
                revoked_at BIGINT
            );
            CREATE TABLE IF NOT EXISTS auth_api_keys (
                key_id TEXT PRIMARY KEY,
                key_prefix TEXT NOT NULL,
                token_hash TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                username TEXT NOT NULL,
                role_scope TEXT NOT NULL,
                allowed_tools TEXT DEFAULT '*',
                allowed_projects TEXT DEFAULT '*',
                expires_at BIGINT,
                last_used_at BIGINT,
                created_at BIGINT NOT NULL,
                revoked_at BIGINT
            );
            CREATE TABLE IF NOT EXISTS auth_audit_logs (
                id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                actor_username TEXT,
                target_username TEXT,
                ip_address TEXT,
                user_agent TEXT,
                status TEXT NOT NULL,
                details TEXT,
                created_at BIGINT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auth_settings (
                setting_key TEXT PRIMARY KEY,
                setting_value TEXT NOT NULL,
                updated_at BIGINT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS account_persona_profiles (
                username TEXT PRIMARY KEY,
                primary_persona TEXT NOT NULL DEFAULT 'developer',
                allowed_personas_json TEXT NOT NULL DEFAULT '["developer"]',
                capabilities_json TEXT NOT NULL DEFAULT '[]',
                default_route TEXT DEFAULT '/app/overview',
                ui_preferences_json TEXT DEFAULT '{}',
                updated_at BIGINT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auth_password_reset_tokens (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                code_hash TEXT NOT NULL UNIQUE,
                created_by TEXT NOT NULL,
                created_at BIGINT NOT NULL,
                expires_at BIGINT NOT NULL,
                used_at BIGINT,
                revoked_at BIGINT,
                attempts INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        conn.execute(
            """
            INSERT INTO mcp_accounts (
                username, token, role, allowed_tools, created_at,
                email, display_name, password_hash, status, allowed_projects,
                failed_login_count, locked_until, updated_at, role_preset
            ) VALUES (?, ?, 'admin', '*', ?, ?, 'Admin User', ?, 'active', '*', 4, ?, ?, 'admin')
            """,
            (username, "pb_tok_cli_admin_rotated", now, email, pw_hash, now + 1800, now),
        )
        conn.execute(
            """
            INSERT INTO auth_sessions (
                session_id, token_hash, username, ip_address, user_agent,
                created_at, expires_at, last_seen_at, revoked_at
            ) VALUES ('sess_cli_active_1', ?, ?, '127.0.0.1', 'pytest', ?, ?, ?, NULL)
            """,
            (auth_routes._hash_token("pb_sess_cli_active_1"), username, now, now + 3600, now),
        )
        conn.execute(
            """
            INSERT INTO auth_password_reset_tokens (
                id, username, code_hash, created_by, created_at,
                expires_at, used_at, revoked_at, attempts
            ) VALUES ('pwr_preexisting_1', ?, ?, 'admin', ?, ?, NULL, NULL, 0)
            """,
            (
                username,
                hash_recovery_code(generate_recovery_code()),
                now,
                now + 900,
            ),
        )
        conn.commit()
    finally:
        conn.close()


# ===========================================================================
# 1. Core Unit & Cryptographic Invariants
# ===========================================================================


class TestRecoveryCodeCoreInvariants:
    """Verify recovery code entropy, format, normalization, hashing, and TTL clamping."""

    def test_recovery_code_format_alphabet_normalization_and_sha256(self) -> None:
        assert len(_RECOVERY_ALPHABET) == 32
        for ambiguous in ("0", "O", "1", "I"):
            assert ambiguous not in _RECOVERY_ALPHABET

        generated = {generate_recovery_code() for _ in range(25)}
        assert len(generated) == 25
        for code in generated:
            assert _RECOVERY_CODE_RE.fullmatch(code), f"Unexpected code format: {code!r}"

        sample = next(iter(generated))
        spaced_lower = f"  {sample.lower().replace('-', '   ')} \t\n "
        no_dashes = sample.replace("-", "").lower()

        expected_norm = sample.replace("-", "").upper()
        assert normalize_recovery_code(sample) == expected_norm
        assert normalize_recovery_code(spaced_lower) == expected_norm
        assert normalize_recovery_code(no_dashes) == expected_norm

        h_canonical = hash_recovery_code(sample)
        assert _SHA256_HEX_RE.fullmatch(h_canonical)
        assert hash_recovery_code(spaced_lower) == h_canonical
        assert hash_recovery_code(no_dashes) == h_canonical

    def test_issue_recovery_code_clamps_ttl_and_stores_hash_only(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True):
            seed_account("ttl_user", password="OldPassword!1234", role_preset="developer")

            low = issue_recovery_code("ttl_user", created_by="admin", ttl_minutes=1)
            assert low["ttl_minutes"] == 5
            assert _RECOVERY_CODE_RE.fullmatch(low["recovery_code"])
            _assert_zero_plaintext_in_db_and_audit(db, low["recovery_code"])

            high = issue_recovery_code("ttl_user", created_by="admin", ttl_minutes=999)
            assert high["ttl_minutes"] == 60
            assert _RECOVERY_CODE_RE.fullmatch(high["recovery_code"])
            _assert_zero_plaintext_in_db_and_audit(db, high["recovery_code"])

            row_high = db.fetchone(
                "SELECT code_hash, expires_at, created_at FROM auth_password_reset_tokens WHERE id = ?",
                (high["token_id"],),
            )
            assert row_high is not None
            assert row_high["code_hash"] == hash_recovery_code(high["recovery_code"])
            assert int(row_high["expires_at"]) - int(row_high["created_at"]) == 60 * 60


# ===========================================================================
# 2. Happy Path — Recovery Code E2E (REST + DB + Audit + Session + Lockout)
# ===========================================================================


class TestPasswordRecoveryHappyPathE2E:
    """Full end-to-end recovery code issuance, confirmation, session revocation & lockout reset."""

    def test_e2e_admin_issue_public_confirm_revokes_session_and_clears_lockout(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            extra_env={"PB_REQUIRE_REST_AUTH": "true"},
        ) as (client, _env):
            seed_account(
                "admin",
                password="AdminPass!1234",
                role_preset="admin",
                rotate_seed=True,
            )
            seed_account(
                "alice",
                password="OldPassword!1234",
                role_preset="developer",
                email="Alice.Dev@ODC.Local",
                allowed_projects="proj_a",
            )

            admin_sess = login_session(client, "admin", "AdminPass!1234")
            alice_old_sess = login_session(client, "alice", "OldPassword!1234")

            # Verify old session works BEFORE password reset.
            r_me_before = client.get("/auth/me", headers=_auth_header(alice_old_sess))
            assert r_me_before.status_code == 200, r_me_before.text
            assert r_me_before.json()["account"]["username"] == "alice"

            # Simulate account lockout prior to recovery.
            lock_until = int(time.time()) + 1800
            db.execute(
                "UPDATE mcp_accounts SET failed_login_count = 5, locked_until = ? WHERE username = ?",
                (lock_until, "alice"),
            )
            db.commit()

            r_locked_login = client.post(
                "/auth/login",
                json={"identifier": "alice", "password": "OldPassword!1234"},
            )
            assert r_locked_login.status_code == 429, r_locked_login.text

            # Admin issues a single-use recovery code via REST endpoint.
            r_issue = client.post(
                "/auth/accounts/alice/recovery-code",
                headers=_auth_header(admin_sess),
                json={"ttl_minutes": 10},
            )
            assert r_issue.status_code == 200, r_issue.text
            issue_body = r_issue.json()
            assert issue_body["status"] == "success"
            assert issue_body["username"] == "alice"
            assert issue_body["ttl_minutes"] == 10
            recovery_code = issue_body["recovery_code"]
            assert _RECOVERY_CODE_RE.fullmatch(recovery_code), f"Bad code: {recovery_code!r}"

            # DB and audit logs must contain ZERO plaintext recovery code (SHA-256 hash only).
            _assert_zero_plaintext_in_db_and_audit(db, recovery_code)
            token_row = db.fetchone(
                "SELECT code_hash, used_at, revoked_at, attempts FROM auth_password_reset_tokens WHERE username = ?",
                ("alice",),
            )
            assert token_row is not None
            assert token_row["code_hash"] == hash_recovery_code(recovery_code)
            assert token_row["used_at"] is None
            assert token_row["revoked_at"] is None
            assert int(token_row["attempts"]) == 0

            issue_audit = db.fetchone(
                "SELECT event_type, actor_username, target_username, status FROM auth_audit_logs "
                "WHERE event_type = 'recovery_code_issued' AND target_username = 'alice'"
            )
            assert issue_audit is not None
            assert issue_audit["actor_username"] == "admin"
            assert issue_audit["status"] == "success"

            # Public confirm WITHOUT Bearer token or session cookie (PB_REQUIRE_REST_AUTH=true)
            # using case-insensitive email + spaced/lowercase recovery code + strong new password.
            client.cookies.clear()
            spaced_lower_code = f"  {recovery_code.lower().replace('-', '   ')}  "
            new_password = "NewStrongPassword!9876"
            r_confirm = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "  ALICE.DEV@odc.local  ",
                    "recovery_code": spaced_lower_code,
                    "new_password": new_password,
                },
            )
            assert r_confirm.status_code == 200, r_confirm.text
            assert r_confirm.json()["status"] == "success"

            # Zero plaintext recovery code (and zero new password) in DB & audit logs after confirm.
            _assert_zero_plaintext_in_db_and_audit(db, recovery_code)
            audit_rows = db.fetchall("SELECT * FROM auth_audit_logs")
            for row in audit_rows:
                assert new_password not in str(row.get("details") or "")

            confirm_audit = db.fetchone(
                "SELECT event_type, actor_username, target_username, status FROM auth_audit_logs "
                "WHERE event_type = 'password_reset_via_recovery_code' AND status = 'success'"
            )
            assert confirm_audit is not None
            assert confirm_audit["target_username"] == "alice"

            # Old password MUST fail login (401).
            r_old_pw = client.post(
                "/auth/login",
                json={"identifier": "alice", "password": "OldPassword!1234"},
            )
            assert r_old_pw.status_code == 401, r_old_pw.text

            # Old session MUST be revoked (401).
            r_me_after = client.get("/auth/me", headers=_auth_header(alice_old_sess))
            assert r_me_after.status_code == 401, r_me_after.text

            sess_row = db.fetchone(
                "SELECT revoked_at FROM auth_sessions WHERE token_hash = ?",
                (auth_routes._hash_token(alice_old_sess),),
            )
            assert sess_row is not None and sess_row["revoked_at"] is not None

            # Lockout (failed_login_count / locked_until) MUST be cleared before the wrong-password probe;
            # confirm directly after a second reset or inspect right away:
            # Note: the old-password probe above incremented failed_login_count from 0 to 1, while locked_until stayed 0.
            acct_after_old_probe = db.fetchone(
                "SELECT failed_login_count, locked_until FROM mcp_accounts WHERE username = 'alice'"
            )
            assert int(acct_after_old_probe["locked_until"]) == 0
            assert int(acct_after_old_probe["failed_login_count"]) == 1

            # New password logs in cleanly and resets failed_login_count to 0.
            new_sess = login_session(client, "alice", new_password)
            r_me_new = client.get("/auth/me", headers=_auth_header(new_sess))
            assert r_me_new.status_code == 200, r_me_new.text
            assert r_me_new.json()["account"]["username"] == "alice"

            acct_final = db.fetchone(
                "SELECT failed_login_count, locked_until FROM mcp_accounts WHERE username = 'alice'"
            )
            assert int(acct_final["failed_login_count"]) == 0
            assert int(acct_final["locked_until"]) == 0

    def test_lockout_columns_cleared_immediately_upon_confirm(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Directly verify failed_login_count == 0 and locked_until == 0 immediately after confirm."""
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("locked_user", password="OldPassword!1234", role_preset="developer")
            issued = issue_recovery_code("locked_user", created_by="admin", ttl_minutes=15)

            db.execute(
                "UPDATE mcp_accounts SET failed_login_count = 7, locked_until = ? WHERE username = 'locked_user'",
                (int(time.time()) + 3600,),
            )
            db.commit()

            r_confirm = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "locked_user",
                    "recovery_code": issued["recovery_code"],
                    "new_password": "UnlockedPassword!2026",
                },
            )
            assert r_confirm.status_code == 200, r_confirm.text

            row = db.fetchone(
                "SELECT failed_login_count, locked_until FROM mcp_accounts WHERE username = 'locked_user'"
            )
            assert int(row["failed_login_count"]) == 0
            assert int(row["locked_until"]) == 0


# ===========================================================================
# 3. Happy Path — CLI `reset-password`
# ===========================================================================


class TestResetPasswordCLI:
    """Test `python -m projectbrain.main reset-password` on isolated temporary SQLite DBs."""

    def test_cli_generate_recovery_code_on_isolated_sqlite_db(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cli_db = tmp_path / "cli_generate.db"
        _seed_isolated_sqlite_admin(cli_db, username="admin", password="InitialAdmin!1234")
        env_file = _write_isolated_cli_env(tmp_path, cli_db)

        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "projectbrain.main",
                "reset-password",
                "--generate-recovery-code",
                "--username",
                "admin",
                "--ttl-minutes",
                "10",
                "--env-file",
                str(env_file),
            ],
            cwd=str(tmp_path),
            env=_clean_subprocess_env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, f"CLI failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        assert "(10 minutes)" in proc.stdout

        match = _CLI_CODE_EXTRACT_RE.search(proc.stdout)
        assert match is not None, f"Recovery code missing from CLI stdout:\n{proc.stdout}"
        cli_code = match.group(1).strip()
        assert _RECOVERY_CODE_RE.fullmatch(cli_code), f"Invalid CLI recovery code format: {cli_code!r}"

        # Inspect isolated SQLite DB directly.
        conn = sqlite3.connect(str(cli_db))
        try:
            conn.row_factory = sqlite3.Row
            _assert_zero_plaintext_in_db_and_audit(conn, cli_code, raw_sqlite=True)

            # Preexisting active token must have been superseded/revoked.
            old_tok = conn.execute(
                "SELECT revoked_at FROM auth_password_reset_tokens WHERE id = 'pwr_preexisting_1'"
            ).fetchone()
            assert old_tok is not None and old_tok["revoked_at"] is not None

            # Newly issued CLI token must match SHA-256 hash & 10-minute TTL.
            new_tok = conn.execute(
                "SELECT code_hash, created_by, created_at, expires_at, used_at, revoked_at "
                "FROM auth_password_reset_tokens WHERE created_by = 'cli' AND revoked_at IS NULL"
            ).fetchone()
            assert new_tok is not None
            assert new_tok["code_hash"] == hash_recovery_code(cli_code)
            assert int(new_tok["expires_at"]) - int(new_tok["created_at"]) == 10 * 60
            assert new_tok["used_at"] is None

            audit_row = conn.execute(
                "SELECT event_type, actor_username, target_username, status "
                "FROM auth_audit_logs WHERE event_type = 'cli_recovery_code_issued'"
            ).fetchone()
            assert audit_row is not None
            assert audit_row["actor_username"] == "cli"
            assert audit_row["target_username"] == "admin"
            assert audit_row["status"] == "success"
        finally:
            conn.close()

        # Verify the CLI-issued code is actually accepted by confirm_recovery_code_reset on that DB.
        with make_ges_client(
            monkeypatch,
            tmp_path / "verify_cli_db",
            local_only=True,
            extra_env={
                "PB_DB_PATH": str(cli_db),
                "OM_DB_PATH": str(cli_db),
                "PB_DB_URL": f"sqlite:///{cli_db}",
                "OM_DB_URL": f"sqlite:///{cli_db}",
            },
        ):
            # Rebind in-process db handle directly to cli_db to exercise confirm endpoint/core.
            from projectbrain.core.config import env as pb_env

            monkeypatch.setattr(pb_env, "db_url", f"sqlite:///{cli_db}")
            monkeypatch.setattr(pb_env, "db_path", str(cli_db))
            if db.conn is not None:
                db.conn.close()
            monkeypatch.setattr(db, "conn", None)
            monkeypatch.setattr(auth_routes, "_ensured_conn", None)
            monkeypatch.setattr(auth_routes, "_ensured_db_url", None)

            canonical = confirm_recovery_code_reset("admin", cli_code, "RedeemedFromCli!2026")
            assert canonical == "admin"

            acct = db.fetchone(
                "SELECT password_hash, failed_login_count, locked_until FROM mcp_accounts WHERE username = 'admin'"
            )
            assert auth_routes._verify_password("RedeemedFromCli!2026", acct["password_hash"])
            assert int(acct["failed_login_count"]) == 0
            assert int(acct["locked_until"]) == 0

    def test_cli_password_stdin_direct_reset_on_isolated_sqlite_db(self, tmp_path: Path) -> None:
        cli_db = tmp_path / "cli_stdin.db"
        _seed_isolated_sqlite_admin(cli_db, username="admin", password="BeforeCliReset!1")
        env_file = _write_isolated_cli_env(tmp_path, cli_db)

        new_pw = "DirectCliResetPass!2026"
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "projectbrain.main",
                "reset-password",
                "--password-stdin",
                "--username",
                "admin",
                "--env-file",
                str(env_file),
            ],
            input=f"{new_pw}\n",
            cwd=str(tmp_path),
            env=_clean_subprocess_env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, f"CLI failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        assert "Password reset successfully for user 'admin'" in proc.stdout

        conn = sqlite3.connect(str(cli_db))
        try:
            conn.row_factory = sqlite3.Row
            acct = conn.execute(
                "SELECT password_hash, failed_login_count, locked_until FROM mcp_accounts WHERE username = 'admin'"
            ).fetchone()
            assert acct is not None
            assert auth_routes._verify_password(new_pw, acct["password_hash"])
            assert not auth_routes._verify_password("BeforeCliReset!1", acct["password_hash"])
            assert int(acct["failed_login_count"]) == 0
            assert int(acct["locked_until"]) == 0

            sess = conn.execute(
                "SELECT revoked_at FROM auth_sessions WHERE session_id = 'sess_cli_active_1'"
            ).fetchone()
            assert sess is not None and sess["revoked_at"] is not None

            tok = conn.execute(
                "SELECT revoked_at FROM auth_password_reset_tokens WHERE id = 'pwr_preexisting_1'"
            ).fetchone()
            assert tok is not None and tok["revoked_at"] is not None

            audit = conn.execute(
                "SELECT event_type, actor_username, target_username, status, details "
                "FROM auth_audit_logs WHERE event_type = 'admin_cli_password_reset'"
            ).fetchone()
            assert audit is not None
            assert audit["actor_username"] == "cli"
            assert audit["target_username"] == "admin"
            assert audit["status"] == "success"
            assert new_pw not in (audit["details"] or "")
        finally:
            conn.close()

    def test_cli_error_paths_return_nonzero_and_keep_db_intact(self, tmp_path: Path) -> None:
        cli_db = tmp_path / "cli_errors.db"
        _seed_isolated_sqlite_admin(cli_db, username="admin", password="OriginalPassword!1")
        env_file = _write_isolated_cli_env(tmp_path, cli_db)

        # 1. Missing --env-file path -> exit code 1.
        r_missing_env = subprocess.run(
            [
                sys.executable,
                "-m",
                "projectbrain.main",
                "reset-password",
                "--generate-recovery-code",
                "--username",
                "admin",
                "--env-file",
                str(tmp_path / "does_not_exist.env"),
            ],
            cwd=str(tmp_path),
            env=_clean_subprocess_env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r_missing_env.returncode == 1
        assert "not found" in r_missing_env.stderr.lower()

        # 2. Weak password on stdin (<8 chars) -> exit code 1.
        r_weak = subprocess.run(
            [
                sys.executable,
                "-m",
                "projectbrain.main",
                "reset-password",
                "--password-stdin",
                "--username",
                "admin",
                "--env-file",
                str(env_file),
            ],
            input="short7!\n",
            cwd=str(tmp_path),
            env=_clean_subprocess_env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r_weak.returncode == 1
        assert "at least 8" in r_weak.stderr.lower()

        # 3. Nonexistent username -> exit code 1.
        r_no_user = subprocess.run(
            [
                sys.executable,
                "-m",
                "projectbrain.main",
                "reset-password",
                "--generate-recovery-code",
                "--username",
                "no_such_user",
                "--env-file",
                str(env_file),
            ],
            cwd=str(tmp_path),
            env=_clean_subprocess_env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r_no_user.returncode == 1
        assert "not found" in r_no_user.stderr.lower()


# ===========================================================================
# 4. Exception & Security Corner Cases
# ===========================================================================


class TestPasswordRecoverySecurityCornerCases:
    """Adversarial & corner-case security tests (CWE-640, replay, brute-force, RBAC, read-only)."""

    def test_single_use_replay_rejected_with_uniform_401(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("replay_u", password="OldPassword!1234", role_preset="developer")
            issued = issue_recovery_code("replay_u", created_by="admin", ttl_minutes=15)

            r1 = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "replay_u",
                    "recovery_code": issued["recovery_code"],
                    "new_password": "FirstResetPass!1234",
                },
            )
            assert r1.status_code == 200, r1.text

            # Replay the exact same recovery code with a different password -> uniform 401.
            r2 = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "replay_u",
                    "recovery_code": issued["recovery_code"],
                    "new_password": "AttackerReplayPass!999",
                },
            )
            assert r2.status_code == 401, r2.text
            assert r2.json()["detail"] == _GENERIC_RESET_ERROR

            # First reset password still works; attacker's replay password does not.
            assert login_session(client, "replay_u", "FirstResetPass!1234").startswith("pb_sess_")
            r_attacker = client.post(
                "/auth/login",
                json={"identifier": "replay_u", "password": "AttackerReplayPass!999"},
            )
            assert r_attacker.status_code == 401

    def test_superseded_code_automatically_revoked(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("sup_user", password="OldPassword!1234", role_preset="developer")
            first = issue_recovery_code("sup_user", created_by="admin", ttl_minutes=15)
            second = issue_recovery_code("sup_user", created_by="admin", ttl_minutes=15)

            first_row = db.fetchone(
                "SELECT revoked_at, used_at FROM auth_password_reset_tokens WHERE id = ?",
                (first["token_id"],),
            )
            second_row = db.fetchone(
                "SELECT revoked_at, used_at FROM auth_password_reset_tokens WHERE id = ?",
                (second["token_id"],),
            )
            assert first_row["revoked_at"] is not None
            assert first_row["used_at"] is None
            assert second_row["revoked_at"] is None

            # First (superseded) code is rejected with uniform 401.
            r_old = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "sup_user",
                    "recovery_code": first["recovery_code"],
                    "new_password": "NewPassword!1111",
                },
            )
            assert r_old.status_code == 401
            assert r_old.json()["detail"] == _GENERIC_RESET_ERROR

            # Second (active) code succeeds.
            r_new = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "sup_user",
                    "recovery_code": second["recovery_code"],
                    "new_password": "NewPassword!2222",
                },
            )
            assert r_new.status_code == 200, r_new.text
            assert login_session(client, "sup_user", "NewPassword!2222").startswith("pb_sess_")

    def test_expired_code_rejected_with_uniform_401(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("exp_user", password="OldPassword!1234", role_preset="developer")
            issued = issue_recovery_code("exp_user", created_by="admin", ttl_minutes=10)

            # Force expires_at into the past.
            db.execute(
                "UPDATE auth_password_reset_tokens SET expires_at = ? WHERE id = ?",
                (int(time.time()) - 5, issued["token_id"]),
            )
            db.commit()

            r_exp = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "exp_user",
                    "recovery_code": issued["recovery_code"],
                    "new_password": "NewPassword!9999",
                },
            )
            assert r_exp.status_code == 401, r_exp.text
            assert r_exp.json()["detail"] == _GENERIC_RESET_ERROR

            # Old password remains valid; token was not marked used.
            tok_row = db.fetchone(
                "SELECT used_at FROM auth_password_reset_tokens WHERE id = ?",
                (issued["token_id"],),
            )
            assert tok_row["used_at"] is None
            assert login_session(client, "exp_user", "OldPassword!1234").startswith("pb_sess_")

    def test_anti_enumeration_identical_401_across_all_invalid_cases(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("active_u", password="OldPassword!1234", role_preset="developer")
            seed_account(
                "disabled_u",
                password="OldPassword!1234",
                role_preset="developer",
                status="disabled",
            )
            seed_account(
                "suspended_u",
                password="OldPassword!1234",
                role_preset="developer",
                status="suspended",
            )

            # Issue an active code for active_u and an expired code for another active user.
            seed_account("expired_u", password="OldPassword!1234", role_preset="developer")
            _active_issued = issue_recovery_code("active_u", created_by="admin", ttl_minutes=15)
            exp_issued = issue_recovery_code("expired_u", created_by="admin", ttl_minutes=15)
            db.execute(
                "UPDATE auth_password_reset_tokens SET expires_at = ? WHERE id = ?",
                (int(time.time()) - 10, exp_issued["token_id"]),
            )
            # Even if a valid token row somehow existed for disabled_u before offboarding, confirm must still 401.
            ensure_password_reset_table()
            disabled_code = generate_recovery_code()
            now = int(time.time())
            db.execute(
                """
                INSERT INTO auth_password_reset_tokens (
                    id, username, code_hash, created_by, created_at,
                    expires_at, used_at, revoked_at, attempts
                ) VALUES ('pwr_disabled_1', 'disabled_u', ?, 'admin', ?, ?, NULL, NULL, 0)
                """,
                (hash_recovery_code(disabled_code), now, now + 900),
            )
            db.commit()

            scenarios = [
                ("nonexistent_ghost_user", generate_recovery_code()),
                ("active_u", generate_recovery_code()),  # wrong code
                ("expired_u", exp_issued["recovery_code"]),  # expired code
                ("disabled_u", disabled_code),  # disabled account even with matching token hash
                ("suspended_u", generate_recovery_code()),  # suspended account
                ("", generate_recovery_code()),  # blank identifier
            ]

            observed_details = []
            for ident, code in scenarios:
                resp = client.post(
                    "/auth/reset-password/confirm",
                    json={
                        "identifier": ident,
                        "recovery_code": code,
                        "new_password": "ValidStrongPass!123",
                    },
                )
                assert resp.status_code == 401, (
                    f"Scenario ({ident!r}) expected 401, got {resp.status_code}: {resp.text}"
                )
                observed_details.append(resp.json()["detail"])

            assert len(set(observed_details)) == 1, (
                f"Anti-enumeration violated! Distinct error messages observed: {observed_details!r}"
            )
            assert observed_details[0] == _GENERIC_RESET_ERROR

    def test_weak_password_returns_400_before_consuming_recovery_code(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("weak_pw_u", password="OldPassword!1234", role_preset="developer")
            issued = issue_recovery_code("weak_pw_u", created_by="admin", ttl_minutes=15)

            # Weak password (<8 chars) with VALID code -> 400.
            r_weak = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "weak_pw_u",
                    "recovery_code": issued["recovery_code"],
                    "new_password": "short7!",
                },
            )
            assert r_weak.status_code == 400, r_weak.text
            assert "at least 8" in r_weak.json()["detail"].lower()

            # Weak password with NONEXISTENT user ALSO returns 400 (policy check runs before lookup).
            r_weak_ghost = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "ghost_no_account",
                    "recovery_code": generate_recovery_code(),
                    "new_password": "abc",
                },
            )
            assert r_weak_ghost.status_code == 400, r_weak_ghost.text

            # Recovery token was NOT consumed and attempts counter was NOT incremented.
            tok_row = db.fetchone(
                "SELECT used_at, revoked_at, attempts FROM auth_password_reset_tokens WHERE id = ?",
                (issued["token_id"],),
            )
            assert tok_row["used_at"] is None
            assert tok_row["revoked_at"] is None
            assert int(tok_row["attempts"]) == 0

            # Same recovery code still works when resubmitted with a strong password!
            r_ok = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "weak_pw_u",
                    "recovery_code": issued["recovery_code"],
                    "new_password": "StrongAfterWeak!2026",
                },
            )
            assert r_ok.status_code == 200, r_ok.text
            assert login_session(client, "weak_pw_u", "StrongAfterWeak!2026").startswith("pb_sess_")

    def test_per_token_brute_force_lock_auto_revokes_after_5_wrong_attempts(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account(
                "brute_u",
                password="OldPassword!1234",
                role_preset="developer",
                email="brute_u@odc.local",
            )
            issued = issue_recovery_code("brute_u", created_by="admin", ttl_minutes=15)

            # First 4 wrong attempts increment attempts without revoking yet.
            for attempt in range(1, 5):
                r_bad = client.post(
                    "/auth/reset-password/confirm",
                    json={
                        "identifier": "brute_u",
                        "recovery_code": generate_recovery_code(),
                        "new_password": "NewPassword!1234",
                    },
                )
                assert r_bad.status_code == 401
                assert r_bad.json()["detail"] == _GENERIC_RESET_ERROR
                row = db.fetchone(
                    "SELECT attempts, revoked_at FROM auth_password_reset_tokens WHERE id = ?",
                    (issued["token_id"],),
                )
                assert int(row["attempts"]) == attempt
                assert row["revoked_at"] is None

            # 5th wrong attempt triggers automatic token revocation.
            r_5th = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "brute_u",
                    "recovery_code": generate_recovery_code(),
                    "new_password": "NewPassword!1234",
                },
            )
            assert r_5th.status_code == 401
            assert r_5th.json()["detail"] == _GENERIC_RESET_ERROR

            row_after_5 = db.fetchone(
                "SELECT attempts, revoked_at, used_at FROM auth_password_reset_tokens WHERE id = ?",
                (issued["token_id"],),
            )
            assert int(row_after_5["attempts"]) == 5
            assert row_after_5["revoked_at"] is not None
            assert row_after_5["used_at"] is None

            # Attempt 6 using the user's email (separate rate-limit bucket) with the REAL code
            # MUST still fail with uniform 401 because the token itself is revoked.
            r_real_6th = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "brute_u@odc.local",
                    "recovery_code": issued["recovery_code"],
                    "new_password": "NewPassword!1234",
                },
            )
            assert r_real_6th.status_code == 401, r_real_6th.text
            assert r_real_6th.json()["detail"] == _GENERIC_RESET_ERROR

            # Original password remains intact.
            assert login_session(client, "brute_u", "OldPassword!1234").startswith("pb_sess_")

    def test_sliding_window_ip_identifier_rate_limit_returns_429_with_retry_after(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            seed_account("rl_bob", password="OldPassword!1234", role_preset="developer")
            seed_account("rl_charlie", password="OldPassword!1234", role_preset="developer")
            issue_recovery_code("rl_bob", created_by="admin", ttl_minutes=15)

            # 5 attempts for rl_bob consume the 5/900s window.
            for _ in range(5):
                resp = client.post(
                    "/auth/reset-password/confirm",
                    json={
                        "identifier": "rl_bob",
                        "recovery_code": generate_recovery_code(),
                        "new_password": "StrongPassword!123",
                    },
                )
                assert resp.status_code == 401

            # 6th attempt (with different casing "RL_BOB" to verify case-insensitive bucket key) -> 429.
            r_limited = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "  RL_BOB  ",
                    "recovery_code": generate_recovery_code(),
                    "new_password": "StrongPassword!123",
                },
            )
            assert r_limited.status_code == 429, r_limited.text
            retry_after = r_limited.headers.get("Retry-After")
            assert retry_after is not None and retry_after.isdigit()
            assert 1 <= int(retry_after) <= 901
            assert "too many" in r_limited.json()["detail"].lower()

            rl_audit = db.fetchone(
                "SELECT status, details FROM auth_audit_logs "
                "WHERE event_type = 'password_reset_via_recovery_code' AND status = 'rate_limited'"
            )
            assert rl_audit is not None

            # A different identifier from the same IP is NOT blocked by rl_bob's bucket.
            r_other = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "rl_charlie",
                    "recovery_code": generate_recovery_code(),
                    "new_password": "StrongPassword!123",
                },
            )
            assert r_other.status_code == 401, r_other.text

    def test_rbac_and_read_only_mode_enforcement(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(
            monkeypatch,
            tmp_path,
            local_only=True,
            extra_env={"PB_REQUIRE_REST_AUTH": "true"},
        ) as (client, _env):
            seed_account("admin", password="AdminPass!1234", role_preset="admin", rotate_seed=True)
            seed_account("dev_u", password="DevPass!1234", role_preset="developer")
            seed_account("pm_u", password="PmPass!1234", role_preset="pm")
            seed_account("reader_u", password="ReaderPass!1234", role_preset="auditor")
            seed_account(
                "offboarded_u",
                password="OffPass!1234",
                role_preset="developer",
                status="disabled",
            )

            admin_sess = login_session(client, "admin", "AdminPass!1234")
            dev_sess = login_session(client, "dev_u", "DevPass!1234")
            pm_sess = login_session(client, "pm_u", "PmPass!1234")
            reader_sess = login_session(client, "reader_u", "ReaderPass!1234")

            # Unauthenticated call to admin issuance endpoint -> 401.
            client.cookies.clear()
            r_unauth = client.post("/auth/accounts/dev_u/recovery-code", json={"ttl_minutes": 10})
            assert r_unauth.status_code == 401, r_unauth.text

            # Non-admin callers (developer, pm, auditor/reader) -> 403.
            for role_name, sess_tok in (
                ("developer", dev_sess),
                ("pm", pm_sess),
                ("auditor", reader_sess),
            ):
                r_non_admin = client.post(
                    "/auth/accounts/dev_u/recovery-code",
                    headers=_auth_header(sess_tok),
                    json={"ttl_minutes": 10},
                )
                assert r_non_admin.status_code == 403, (
                    f"{role_name} expected 403, got {r_non_admin.status_code}: {r_non_admin.text}"
                )

            # Admin calling for nonexistent user -> 404; disabled user -> 400.
            r_missing = client.post(
                "/auth/accounts/ghost_user_404/recovery-code",
                headers=_auth_header(admin_sess),
                json={"ttl_minutes": 10},
            )
            assert r_missing.status_code == 404, r_missing.text

            r_disabled = client.post(
                "/auth/accounts/offboarded_u/recovery-code",
                headers=_auth_header(admin_sess),
                json={"ttl_minutes": 10},
            )
            assert r_disabled.status_code == 400, r_disabled.text

            # Admin succeeds when NOT read-only (pre-issue a valid code before enabling read-only).
            r_ok_issue = client.post(
                "/auth/accounts/dev_u/recovery-code",
                headers=_auth_header(admin_sess),
                json={"ttl_minutes": 15},
            )
            assert r_ok_issue.status_code == 200, r_ok_issue.text
            valid_code = r_ok_issue.json()["recovery_code"]

            # Enable PB_READ_ONLY=true -> BOTH endpoints must return 403.
            monkeypatch.setenv("PB_READ_ONLY", "true")

            r_ro_issue = client.post(
                "/auth/accounts/dev_u/recovery-code",
                headers=_auth_header(admin_sess),
                json={"ttl_minutes": 15},
            )
            assert r_ro_issue.status_code == 403, r_ro_issue.text
            assert "read-only" in r_ro_issue.json()["detail"].lower()

            r_ro_confirm = client.post(
                "/auth/reset-password/confirm",
                json={
                    "identifier": "dev_u",
                    "recovery_code": valid_code,
                    "new_password": "ShouldNotApply!123",
                },
            )
            assert r_ro_confirm.status_code == 403, r_ro_confirm.text
            assert "read-only" in r_ro_confirm.json()["detail"].lower()

            # Verify valid_code was NOT consumed while read-only blocked the request.
            tok_row = db.fetchone(
                "SELECT used_at FROM auth_password_reset_tokens WHERE code_hash = ?",
                (hash_recovery_code(valid_code),),
            )
            assert tok_row is not None and tok_row["used_at"] is None


# ===========================================================================
# 5. UI Presence & Accessibility Guard Check (GET /login)
# ===========================================================================


class TestLoginRecoveryUIPresence:
    """Verify /login HTML exposes the offline recovery panel and inert background guard."""

    def test_login_html_contains_recovery_controls_and_inert_dashboard_container(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        with make_ges_client(monkeypatch, tmp_path, local_only=True) as (client, _env):
            resp = client.get("/login")
            assert resp.status_code == 200
            assert "text/html" in resp.headers.get("content-type", "").lower()

            html = resp.text
            assert 'id="loginForgotPasswordBtn"' in html
            assert 'id="loginResetPanel"' in html
            assert 'id="loginResetForm"' in html
            assert 'id="loginResetCode"' in html
            assert 'id="loginResetIdentifier"' in html
            assert 'id="loginResetNewPassword"' in html
            assert 'id="loginResetConfirmPassword"' in html

            # Recovery panel starts hidden until user clicks "Forgot password".
            assert re.search(
                r'<div[^>]*id="loginResetPanel"[^>]*\bhidden\b',
                html,
            ), "#loginResetPanel should start hidden"

            # Background dashboard container starts with `inert` so keyboard/AT users cannot tab behind /login.
            assert re.search(
                r'<main[^>]*class="[^"]*\bdashboard-container\b[^"]*"[^>]*\binert\b',
                html,
            ), ".dashboard-container must start with the `inert` attribute"
