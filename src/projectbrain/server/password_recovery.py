# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Air-gapped OWASP / CWE-640 password recovery core & CLI helper.

Implements single-use, time-limited, SHA-256-hashed recovery codes for local /
ODC deployments with zero external email dependency.

Security invariants:
- Plaintext recovery codes are NEVER stored in the database or audit logs.
- Codes use 24 cryptographically random characters from an unambiguous 32-char
  alphabet (`PBR-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX`, 120 bits of entropy).
- Constant-time digest verification (`hmac.compare_digest`).
- Uniform anti-enumeration error message on confirm regardless of failure mode.
- Atomic compare-and-swap token consumption (`used_at IS NULL AND revoked_at IS NULL`).
- Failed attempts auto-revoke active tokens at 5 attempts.
- Successful reset clears account lockout and revokes all active sessions.
- All token queries target the Master DB connection directly so they remain
  safe even when `PB_MULTI_DB=true` and a tenant ContextVar is active.
"""

from __future__ import annotations

from datetime import datetime, timezone
import getpass
import hashlib
import hmac
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import time
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from ..core.config import env, pb_getenv
from ..core.db import db

logger = logging.getLogger("auth.password_recovery")

_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_RECOVERY_PREFIX = "PBR"
_RECOVERY_GROUPS = 6
_RECOVERY_GROUP_LEN = 4

_MIN_TTL_MINUTES = 5
_MAX_TTL_MINUTES = 60
_DEFAULT_TTL_MINUTES = 15
_MAX_TOKEN_ATTEMPTS = 5

_GENERIC_RESET_ERROR = "Invalid or expired recovery code."
_DUMMY_CODE_HASH = hashlib.sha256(b"projectbrain-dummy-recovery-code").hexdigest()
_CREDENTIAL_URL_RE = re.compile(r"://[^/@\s]+@")
_NORMALIZE_STRIP_RE = re.compile(r"[\s\-]+")

_CREATE_TABLE_SQL = """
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
)
"""

_CREATE_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_pw_reset_tokens_user_exp
    ON auth_password_reset_tokens(username, expires_at)
"""


class InvalidRecoveryCodeError(ValueError):
    """Raised with a generic anti-enumeration message for any invalid/expired reset attempt."""


def _auth_mod():
    from .routes import auth as auth_mod

    return auth_mod


def _redact_credentials(text: str) -> str:
    return _CREDENTIAL_URL_RE.sub("://[REDACTED]@", text or "")


def _conn_is_postgres(conn: Any) -> bool:
    if isinstance(conn, sqlite3.Connection):
        return False
    mod_name = getattr(conn.__class__, "__module__", "").lower()
    if "psycopg" in mod_name or "asyncpg" in mod_name:
        return True
    if conn is db.conn:
        return bool(db.is_postgres)
    return False


def _resolve_master_conn(db_conn: Any = None) -> tuple[Any, bool]:
    if db_conn is not None:
        return db_conn, _conn_is_postgres(db_conn)
    db.connect()
    return db.conn, bool(db.is_postgres)


def _exec_master(sql: str, params: tuple = (), db_conn: Any = None) -> int:
    conn, is_pg = _resolve_master_conn(db_conn)
    _, rc = db._exec_on_conn(conn, is_pg, sql, params)
    return int(rc or 0)


def _fetchall_master(
    sql: str, params: tuple = (), db_conn: Any = None
) -> List[Dict[str, Any]]:
    conn, is_pg = _resolve_master_conn(db_conn)
    return db._fetchall_on_conn(conn, is_pg, sql, params)


def _fetchone_master(
    sql: str, params: tuple = (), db_conn: Any = None
) -> Optional[Dict[str, Any]]:
    rows = _fetchall_master(sql, params, db_conn=db_conn)
    return rows[0] if rows else None


def _commit_master(db_conn: Any = None) -> None:
    if db_conn is not None:
        try:
            db_conn.commit()
        except Exception:
            pass
    else:
        db.commit()


def _validate_new_password(new_password: str) -> str:
    auth_mod = _auth_mod()
    try:
        return auth_mod._validate_password(new_password)
    except HTTPException as exc:
        raise ValueError(str(exc.detail)) from exc


def ensure_password_reset_table(db_conn: Any = None) -> None:
    """Idempotently ensure `auth_password_reset_tokens` exists on SQLite or PostgreSQL."""
    _exec_master(_CREATE_TABLE_SQL, (), db_conn=db_conn)
    _exec_master(_CREATE_INDEX_SQL, (), db_conn=db_conn)
    _commit_master(db_conn=db_conn)


def normalize_recovery_code(code: str) -> str:
    """Strip whitespace and hyphens and uppercase a recovery code."""
    if not isinstance(code, str):
        return ""
    return _NORMALIZE_STRIP_RE.sub("", code).upper()


def hash_recovery_code(code: str) -> str:
    """Return SHA-256 hex digest of normalized recovery code (never store plaintext)."""
    normalized = normalize_recovery_code(code)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def generate_recovery_code() -> str:
    """Generate a 24-char (120-bit entropy) recovery code: `PBR-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX`."""
    groups = [
        "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(_RECOVERY_GROUP_LEN))
        for _ in range(_RECOVERY_GROUPS)
    ]
    return f"{_RECOVERY_PREFIX}-{'-'.join(groups)}"


def issue_recovery_code(
    username: str,
    *,
    created_by: str,
    ttl_minutes: int = _DEFAULT_TTL_MINUTES,
) -> Dict[str, Any]:
    """Issue a single-use recovery code for an active account, revoking prior active codes."""
    auth_mod = _auth_mod()
    auth_mod.ensure_auth_schema()
    ensure_password_reset_table()

    clean_username = (username or "").strip()
    if not clean_username:
        raise LookupError("Account not found.")

    try:
        ttl_val = int(ttl_minutes)
    except (TypeError, ValueError):
        ttl_val = _DEFAULT_TTL_MINUTES
    ttl_val = max(_MIN_TTL_MINUTES, min(_MAX_TTL_MINUTES, ttl_val))

    account = _fetchone_master(
        "SELECT username, status FROM mcp_accounts WHERE username = ?",
        (clean_username,),
    )
    if not account:
        raise LookupError(f"Account '{clean_username}' not found.")

    status = str(account.get("status") or "active").strip().lower()
    if status != "active":
        raise ValueError(
            f"Cannot issue recovery code for non-active account '{account['username']}' (status: {status})."
        )

    canonical_username = str(account["username"])
    actor = (created_by or "system").strip() or "system"
    now = int(time.time())
    expires_at = now + (ttl_val * 60)
    token_id = f"pwr_{secrets.token_hex(12)}"
    plaintext_code = generate_recovery_code()
    code_hash = hash_recovery_code(plaintext_code)

    # Revoke any previously issued unused, unrevoked tokens for this account.
    _exec_master(
        """
        UPDATE auth_password_reset_tokens
        SET revoked_at = ?
        WHERE username = ? AND used_at IS NULL AND revoked_at IS NULL
        """,
        (now, canonical_username),
    )
    _exec_master(
        """
        INSERT INTO auth_password_reset_tokens (
            id, username, code_hash, created_by, created_at,
            expires_at, used_at, revoked_at, attempts
        ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, 0)
        """,
        (token_id, canonical_username, code_hash, actor, now, expires_at),
    )
    _commit_master()

    return {
        "username": canonical_username,
        "recovery_code": plaintext_code,
        "expires_at": expires_at,
        "ttl_minutes": ttl_val,
        "token_id": token_id,
    }


def _record_failed_attempt(username: str, now: int) -> None:
    _exec_master(
        """
        UPDATE auth_password_reset_tokens
        SET attempts = attempts + 1
        WHERE username = ?
          AND used_at IS NULL
          AND revoked_at IS NULL
          AND expires_at > ?
        """,
        (username, now),
    )
    _exec_master(
        """
        UPDATE auth_password_reset_tokens
        SET revoked_at = ?
        WHERE username = ?
          AND used_at IS NULL
          AND revoked_at IS NULL
          AND attempts >= ?
        """,
        (now, username, _MAX_TOKEN_ATTEMPTS),
    )
    _commit_master()


def confirm_recovery_code_reset(
    identifier: str,
    recovery_code: str,
    new_password: str,
) -> str:
    """Validate recovery code & reset password atomically; revokes all active sessions."""
    # Validate password policy BEFORE account lookup so policy errors never enumerate accounts.
    validated_password = _validate_new_password(new_password)

    auth_mod = _auth_mod()
    auth_mod.ensure_auth_schema()
    ensure_password_reset_table()

    clean_identifier = (identifier or "").strip()
    normalized_code = normalize_recovery_code(recovery_code)
    code_hash = hash_recovery_code(recovery_code)
    now = int(time.time())

    if not clean_identifier:
        hmac.compare_digest(code_hash, _DUMMY_CODE_HASH)
        raise InvalidRecoveryCodeError(_GENERIC_RESET_ERROR)

    account = _fetchone_master(
        """
        SELECT username, status
        FROM mcp_accounts
        WHERE LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)
        """,
        (clean_identifier, clean_identifier),
    )
    if not account:
        hmac.compare_digest(code_hash, _DUMMY_CODE_HASH)
        raise InvalidRecoveryCodeError(_GENERIC_RESET_ERROR)

    canonical_username = str(account["username"])
    status = str(account.get("status") or "active").strip().lower()
    if status != "active":
        hmac.compare_digest(code_hash, _DUMMY_CODE_HASH)
        raise InvalidRecoveryCodeError(_GENERIC_RESET_ERROR)

    active_tokens = _fetchall_master(
        """
        SELECT id, code_hash
        FROM auth_password_reset_tokens
        WHERE username = ?
          AND used_at IS NULL
          AND revoked_at IS NULL
          AND expires_at > ?
          AND attempts < ?
        """,
        (canonical_username, now, _MAX_TOKEN_ATTEMPTS),
    )

    matched_id: Optional[str] = None
    if not active_tokens:
        hmac.compare_digest(code_hash, _DUMMY_CODE_HASH)
    else:
        for row in active_tokens:
            stored_hash = str(row.get("code_hash") or "")
            is_match = hmac.compare_digest(code_hash, stored_hash)
            if is_match and normalized_code and matched_id is None:
                matched_id = str(row["id"])

    if matched_id is None:
        _record_failed_attempt(canonical_username, now)
        raise InvalidRecoveryCodeError(_GENERIC_RESET_ERROR)

    pw_hash = auth_mod._hash_password(validated_password)
    conn, is_pg = _resolve_master_conn()
    started_sqlite_tx = (
        not is_pg
        and isinstance(conn, sqlite3.Connection)
        and conn.isolation_level is None
        and not conn.in_transaction
    )
    try:
        if started_sqlite_tx:
            conn.execute("BEGIN IMMEDIATE")

        # Atomic compare-and-swap ensures single-use semantics under concurrency.
        consumed = _exec_master(
            """
            UPDATE auth_password_reset_tokens
            SET used_at = ?
            WHERE id = ?
              AND used_at IS NULL
              AND revoked_at IS NULL
              AND expires_at > ?
              AND attempts < ?
            """,
            (now, matched_id, now, _MAX_TOKEN_ATTEMPTS),
            db_conn=conn,
        )
        if consumed != 1:
            if started_sqlite_tx:
                conn.execute("ROLLBACK")
            else:
                _commit_master(db_conn=conn)
            raise InvalidRecoveryCodeError(_GENERIC_RESET_ERROR)

        _exec_master(
            """
            UPDATE auth_password_reset_tokens
            SET revoked_at = ?
            WHERE username = ?
              AND id != ?
              AND used_at IS NULL
              AND revoked_at IS NULL
            """,
            (now, canonical_username, matched_id),
            db_conn=conn,
        )
        _exec_master(
            """
            UPDATE mcp_accounts
            SET password_hash = ?, failed_login_count = 0, locked_until = 0, updated_at = ?
            WHERE username = ?
            """,
            (pw_hash, now, canonical_username),
            db_conn=conn,
        )
        _exec_master(
            """
            UPDATE auth_sessions
            SET revoked_at = ?
            WHERE username = ? AND revoked_at IS NULL
            """,
            (now, canonical_username),
            db_conn=conn,
        )

        if started_sqlite_tx:
            conn.execute("COMMIT")
        else:
            _commit_master(db_conn=conn)
    except InvalidRecoveryCodeError:
        raise
    except Exception:
        if started_sqlite_tx:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
        else:
            try:
                if hasattr(conn, "rollback"):
                    conn.rollback()
            except Exception:
                pass
        raise

    return canonical_username


def direct_cli_reset_password(username: str, new_password: str) -> Dict[str, Any]:
    """Reset an account password directly from local CLI, revoking sessions and reset tokens."""
    validated_password = _validate_new_password(new_password)

    auth_mod = _auth_mod()
    auth_mod.ensure_auth_schema()
    ensure_password_reset_table()

    clean_username = (username or "").strip()
    if not clean_username:
        raise LookupError("Account not found.")

    account = _fetchone_master(
        "SELECT username FROM mcp_accounts WHERE username = ?",
        (clean_username,),
    )
    if not account:
        raise LookupError(f"Account '{clean_username}' not found.")

    canonical_username = str(account["username"])
    now = int(time.time())
    pw_hash = auth_mod._hash_password(validated_password)

    _exec_master(
        """
        UPDATE mcp_accounts
        SET password_hash = ?, failed_login_count = 0, locked_until = 0, updated_at = ?
        WHERE username = ?
        """,
        (pw_hash, now, canonical_username),
    )
    revoked_sessions = _exec_master(
        """
        UPDATE auth_sessions
        SET revoked_at = ?
        WHERE username = ? AND revoked_at IS NULL
        """,
        (now, canonical_username),
    )
    revoked_tokens = _exec_master(
        """
        UPDATE auth_password_reset_tokens
        SET revoked_at = ?
        WHERE username = ? AND used_at IS NULL AND revoked_at IS NULL
        """,
        (now, canonical_username),
    )
    _commit_master()

    auth_mod._log_audit(
        "admin_cli_password_reset",
        "success",
        actor_username="cli",
        target_username=canonical_username,
        details={
            "revoked_sessions": revoked_sessions,
            "revoked_tokens": revoked_tokens,
        },
    )
    return {
        "status": "success",
        "username": canonical_username,
        "revoked_sessions": revoked_sessions,
        "revoked_tokens": revoked_tokens,
    }


def _reload_db_env_settings() -> None:
    """Refresh runtime DB configuration on `env` and reset global DB handle after load_dotenv."""
    auth_mod = _auth_mod()
    backend = str(pb_getenv("OM_METADATA_BACKEND", getattr(env, "db_backend", "sqlite")) or "sqlite").strip().lower()
    pg_host = str(pb_getenv("OM_PG_HOST", getattr(env, "pg_host", "localhost")) or "localhost")
    pg_port = str(pb_getenv("OM_PG_PORT", getattr(env, "pg_port", "5432")) or "5432")
    pg_db = str(pb_getenv("OM_PG_DB", getattr(env, "pg_db", "projectbrain")) or "projectbrain")
    pg_user = str(pb_getenv("OM_PG_USER", getattr(env, "pg_user", "postgres")) or "postgres")
    pg_pass = str(pb_getenv("OM_PG_PASSWORD", getattr(env, "pg_pass", "postgres")) or "postgres")

    explicit_url = str(pb_getenv("OM_DB_URL", "") or "").strip()
    if explicit_url:
        new_url = explicit_url
    elif backend == "postgres":
        new_url = f"postgresql://{pg_user}:{pg_pass}@{pg_host}:{pg_port}/{pg_db}"
    else:
        db_file = str(pb_getenv("OM_DB_PATH", "") or "").strip()
        if db_file:
            new_url = f"sqlite:///{db_file}"
        else:
            new_url = getattr(env, "database_url", "") or "sqlite:///projectbrain.db"

    env.db_backend = backend
    env.pg_host = pg_host
    env.pg_port = pg_port
    env.pg_db = pg_db
    env.pg_user = pg_user
    env.pg_pass = pg_pass
    env.database_url = new_url
    if hasattr(env, "_initial_db_url"):
        env._initial_db_url = new_url
    if hasattr(env, "_initial_pb_db_path"):
        env._initial_pb_db_path = os.getenv("PB_DB_PATH")
    if hasattr(env, "_initial_om_db_path"):
        env._initial_om_db_path = os.getenv("OM_DB_PATH")

    if db.conn is not None:
        try:
            db.conn.close()
        except Exception:
            pass
    db.conn = None
    db.is_postgres = False
    auth_mod._ensured_conn = None
    auth_mod._ensured_db_url = None


def _load_env_file_for_cli(raw_env_file: Optional[str]) -> bool:
    """Load `--env-file` (or default `.env` if present) with override=True before DB connect."""
    from dotenv import load_dotenv

    if raw_env_file:
        env_path = Path(raw_env_file).expanduser()
        if not env_path.is_file():
            raise FileNotFoundError(f"Environment file not found: {env_path}")
        load_dotenv(dotenv_path=env_path, override=True)
        _reload_db_env_settings()
        return True

    default_env = Path(".env")
    if default_env.is_file():
        load_dotenv(dotenv_path=default_env, override=True)
        _reload_db_env_settings()
        return True
    return False


def run_reset_password_cli(args: Any) -> int:
    """Entrypoint for `projectbrain reset-password` CLI command."""
    try:
        _load_env_file_for_cli(getattr(args, "env_file", None))

        username = (getattr(args, "username", None) or "admin").strip()
        if not username:
            print("Error: --username cannot be empty.", file=sys.stderr)
            return 1

        if bool(getattr(args, "generate_recovery_code", False)):
            ttl_minutes = getattr(args, "ttl_minutes", _DEFAULT_TTL_MINUTES)
            result = issue_recovery_code(
                username,
                created_by="cli",
                ttl_minutes=ttl_minutes,
            )
            auth_mod = _auth_mod()
            auth_mod._log_audit(
                "cli_recovery_code_issued",
                "success",
                actor_username="cli",
                target_username=result["username"],
                details={
                    "ttl_minutes": result["ttl_minutes"],
                    "token_id": result["token_id"],
                    "expires_at": result["expires_at"],
                },
            )
            expires_utc = datetime.fromtimestamp(
                int(result["expires_at"]), tz=timezone.utc
            ).strftime("%Y-%m-%d %H:%M:%S UTC")
            print(
                f"One-time password recovery code issued for user '{result['username']}':\n"
                f"\n"
                f"  Recovery Code: {result['recovery_code']}\n"
                f"  Expires At:    {expires_utc} ({result['ttl_minutes']} minutes)\n"
                f"\n"
                f"Next steps:\n"
                f"  1. Open the ProjectBrain /login page.\n"
                f"  2. Select \"Forgot password / Use recovery code\".\n"
                f"  3. Enter username '{result['username']}', the recovery code above, and a new password.\n"
                f"\n"
                f"This code is single-use and is invalidated after use, superseding, or expiration."
            )
            return 0

        if bool(getattr(args, "password_stdin", False)):
            new_password = sys.stdin.readline().rstrip("\r\n")
            if not new_password:
                print("Error: Empty password received on stdin.", file=sys.stderr)
                return 1
        else:
            new_password = getpass.getpass(f"New password for '{username}': ")
            confirm_password = getpass.getpass("Confirm new password: ")
            if new_password != confirm_password:
                print("Error: Passwords do not match.", file=sys.stderr)
                return 1

        result = direct_cli_reset_password(username, new_password)
        print(
            f"Password reset successfully for user '{result['username']}'. "
            f"Active sessions and recovery codes have been revoked."
        )
        return 0
    except (FileNotFoundError, LookupError, ValueError) as exc:
        print(f"Error: {_redact_credentials(str(exc))}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(
            f"Error: Password reset command failed ({type(exc).__name__}): {_redact_credentials(str(exc))}",
            file=sys.stderr,
        )
        return 1
