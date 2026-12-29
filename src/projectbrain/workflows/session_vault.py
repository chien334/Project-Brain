# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Optional encrypted ``project_session_config`` vault for dynamic workflows.

Gated strictly behind ``PB_WF_ENABLE_SESSION_VAULT`` (default disabled,
fail-closed). Secret values are encrypted with ``encrypt_secret()`` using the
``pbenc:v1:`` envelope before touching the database, never returned from write
or list operations, and never recorded in audit logs or error messages.

``decrypt_session_secret_ram_only()`` is an internal RAM-only helper and MUST
NEVER be exposed directly via any REST GET/list endpoint.
"""

from __future__ import annotations

import re
import secrets
import time
from typing import Any

from ..core.config import pb_getenv
from ..gateway.db_tx import atomic_txn, execute_rowcount, fetchall, fetchone
from ..server.security_guards import decrypt_secret, encrypt_secret
from .lease import append_audit_log

ENCRYPTED_SECRET_PREFIX = "pbenc:v1:"
MAX_SECRET_VALUE_BYTES = 32 * 1024  # 32 KiB UTF-8
MAX_LABEL_CHARS = 128
MAX_PROJECT_ID_CHARS = 128
MAX_ACTOR_CHARS = 128
MAX_RUN_ID_CHARS = 128

_ENABLED_VALUES: frozenset[str] = frozenset({"1", "true", "yes"})
_SECRET_KEY_RE = re.compile(r"^[a-zA-Z0-9._-]{2,64}\Z")
_METADATA_COLUMNS = (
    "secret_id, project_id, secret_key, label, "
    "created_by, updated_by, created_at, updated_at"
)

__all__ = [
    "ENCRYPTED_SECRET_PREFIX",
    "MAX_SECRET_VALUE_BYTES",
    "SessionVaultError",
    "delete_session_secret",
    "decrypt_session_secret_ram_only",
    "list_session_secrets",
    "put_session_secret",
]


class SessionVaultError(PermissionError):
    """Raised when the optional session vault rejects a request or fails closed."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "session_vault_error",
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _require_vault_enabled() -> None:
    """Fail closed unless ``PB_WF_ENABLE_SESSION_VAULT`` is explicitly truthy."""
    raw = pb_getenv("PB_WF_ENABLE_SESSION_VAULT")
    if raw is None or str(raw).strip().lower() not in _ENABLED_VALUES:
        raise SessionVaultError(
            "Session vault is disabled (PB_WF_ENABLE_SESSION_VAULT=false)",
            code="feature_not_enabled",
            status_code=400,
        )


def _validate_project_id(project_id: str) -> str:
    if not isinstance(project_id, str):
        raise SessionVaultError(
            "project_id must be a non-empty string.",
            code="invalid_project_id",
            status_code=400,
        )
    cleaned = project_id.strip()
    if not cleaned or len(cleaned) > MAX_PROJECT_ID_CHARS or _has_control_chars(cleaned):
        raise SessionVaultError(
            "project_id is invalid.",
            code="invalid_project_id",
            status_code=400,
        )
    return cleaned


def _validate_secret_key(secret_key: str) -> str:
    if (
        not isinstance(secret_key, str)
        or not _SECRET_KEY_RE.fullmatch(secret_key)
        or secret_key == ".."
    ):
        raise SessionVaultError(
            "Invalid secret_key: must match ^[a-zA-Z0-9._-]{2,64}$.",
            code="invalid_secret_key",
            status_code=400,
        )
    return secret_key


def _validate_secret_value(plaintext_value: str) -> str:
    if not isinstance(plaintext_value, str) or not plaintext_value.strip():
        raise SessionVaultError(
            "Secret value must be a non-empty string.",
            code="invalid_secret_value",
            status_code=400,
        )
    encoded_len = len(plaintext_value.encode("utf-8"))
    if encoded_len > MAX_SECRET_VALUE_BYTES:
        raise SessionVaultError(
            f"Secret value exceeds maximum size ({MAX_SECRET_VALUE_BYTES} bytes).",
            code="secret_value_too_large",
            status_code=400,
        )
    return plaintext_value


def _validate_label(label: str) -> str:
    if not isinstance(label, str):
        raise SessionVaultError(
            "label must be a string.",
            code="invalid_label",
            status_code=400,
        )
    if _has_control_chars(label):
        raise SessionVaultError(
            "label must not contain control characters.",
            code="invalid_label",
            status_code=400,
        )
    cleaned = label.strip()
    if len(cleaned) > MAX_LABEL_CHARS:
        raise SessionVaultError(
            f"label must not exceed {MAX_LABEL_CHARS} characters.",
            code="invalid_label",
            status_code=400,
        )
    return cleaned


def _validate_actor(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise SessionVaultError(
            f"{field_name} must be a non-empty string.",
            code="invalid_actor",
            status_code=400,
        )
    cleaned = value.strip()
    if not cleaned or len(cleaned) > MAX_ACTOR_CHARS or _has_control_chars(cleaned):
        raise SessionVaultError(
            f"{field_name} is invalid.",
            code="invalid_actor",
            status_code=400,
        )
    return cleaned


def _validate_run_id(run_id: str | None) -> str | None:
    if run_id is None:
        return None
    if not isinstance(run_id, str):
        raise SessionVaultError(
            "run_id must be a string or None.",
            code="invalid_run_id",
            status_code=400,
        )
    cleaned = run_id.strip()
    if not cleaned:
        return None
    if len(cleaned) > MAX_RUN_ID_CHARS or _has_control_chars(cleaned):
        raise SessionVaultError(
            "run_id is invalid.",
            code="invalid_run_id",
            status_code=400,
        )
    return cleaned


def _format_metadata_row(row: dict[str, Any]) -> dict[str, Any]:
    """Return metadata-only secret projection (never plaintext or ciphertext)."""
    has_val = bool(row.get("has_value", True))
    return {
        "secret_id": str(row["secret_id"]),
        "project_id": str(row["project_id"]),
        "secret_key": str(row["secret_key"]),
        "label": str(row.get("label") or ""),
        "created_by": str(row["created_by"]),
        "updated_by": row.get("updated_by"),
        "created_at": int(row["created_at"]),
        "updated_at": int(row["updated_at"]),
        "has_value": has_val,
    }


def put_session_secret(
    *,
    project_id: str,
    secret_key: str,
    plaintext_value: str,
    label: str = "",
    actor_username: str,
    actor_role: str,
) -> dict[str, Any]:
    """Encrypt and upsert a project-scoped session secret, returning metadata only."""
    _require_vault_enabled()
    clean_project = _validate_project_id(project_id)
    clean_key = _validate_secret_key(secret_key)
    clean_value = _validate_secret_value(plaintext_value)
    clean_label = _validate_label(label)
    clean_actor = _validate_actor(actor_username, "actor_username")
    clean_role = _validate_actor(actor_role, "actor_role")

    try:
        encrypted_value = encrypt_secret(clean_value)
    except SessionVaultError:
        raise
    except Exception:
        raise SessionVaultError(
            "Failed to encrypt session secret.",
            code="encryption_failed",
            status_code=503,
        ) from None

    # Fail closed if encryption returns plaintext or omits the pbenc:v1: envelope.
    if (
        not isinstance(encrypted_value, str)
        or not encrypted_value.startswith(ENCRYPTED_SECRET_PREFIX)
        or len(encrypted_value) <= len(ENCRYPTED_SECRET_PREFIX)
        or encrypted_value == clean_value
    ):
        raise SessionVaultError(
            "Secret encryption failed closed: expected pbenc:v1: ciphertext.",
            code="encryption_failed",
            status_code=503,
        )

    now = int(time.time())
    new_secret_id = f"sec_{secrets.token_hex(16)}"

    with atomic_txn():
        execute_rowcount(
            "INSERT INTO workflow_session_secrets ("
            "secret_id, project_id, secret_key, label, encrypted_value, "
            "created_by, updated_by, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (project_id, secret_key) DO UPDATE SET "
            "label = EXCLUDED.label, "
            "encrypted_value = EXCLUDED.encrypted_value, "
            "updated_by = EXCLUDED.updated_by, "
            "updated_at = EXCLUDED.updated_at",
            (
                new_secret_id,
                clean_project,
                clean_key,
                clean_label,
                encrypted_value,
                clean_actor,
                clean_actor,
                now,
                now,
            ),
        )
        row = fetchone(
            f"SELECT {_METADATA_COLUMNS}, "
            "CASE WHEN encrypted_value IS NOT NULL AND encrypted_value <> '' "
            "THEN 1 ELSE 0 END AS has_value "
            "FROM workflow_session_secrets "
            "WHERE project_id = ? AND secret_key = ?",
            (clean_project, clean_key),
        )
        if not row:
            raise SessionVaultError(
                "Failed to persist session secret.",
                code="vault_write_failed",
                status_code=503,
            )
        append_audit_log(
            event_type="vault.secret_written",
            outcome="ok",
            project_id=clean_project,
            actor_username=clean_actor,
            actor_role=clean_role,
            details={"secret_key": clean_key, "label": clean_label},
        )

    return _format_metadata_row(row)


def list_session_secrets(project_id: str) -> list[dict[str, Any]]:
    """List metadata only for all session secrets scoped to ``project_id``."""
    _require_vault_enabled()
    clean_project = _validate_project_id(project_id)

    rows = fetchall(
        f"SELECT {_METADATA_COLUMNS}, "
        "CASE WHEN encrypted_value IS NOT NULL AND encrypted_value <> '' "
        "THEN 1 ELSE 0 END AS has_value "
        "FROM workflow_session_secrets "
        "WHERE project_id = ? "
        "ORDER BY secret_key ASC",
        (clean_project,),
    )
    return [_format_metadata_row(row) for row in rows]


def delete_session_secret(
    *,
    project_id: str,
    secret_key: str,
    actor_username: str,
    actor_role: str,
) -> bool:
    """Delete a secret strictly scoped to ``project_id`` and record an audit log."""
    _require_vault_enabled()
    clean_project = _validate_project_id(project_id)
    clean_key = _validate_secret_key(secret_key)
    clean_actor = _validate_actor(actor_username, "actor_username")
    clean_role = _validate_actor(actor_role, "actor_role")

    with atomic_txn():
        rc = execute_rowcount(
            "DELETE FROM workflow_session_secrets "
            "WHERE project_id = ? AND secret_key = ?",
            (clean_project, clean_key),
        )
        deleted = rc > 0
        if deleted:
            append_audit_log(
                event_type="vault.secret_deleted",
                outcome="ok",
                project_id=clean_project,
                actor_username=clean_actor,
                actor_role=clean_role,
                details={"secret_key": clean_key},
            )
    return deleted


def decrypt_session_secret_ram_only(
    *,
    project_id: str,
    secret_key: str,
    actor_username: str,
    actor_role: str,
    run_id: str | None = None,
) -> str:
    """Internal RAM-only decryption helper (NEVER expose via REST GET/list)."""
    _require_vault_enabled()
    clean_project = _validate_project_id(project_id)
    clean_key = _validate_secret_key(secret_key)
    clean_actor = _validate_actor(actor_username, "actor_username")
    clean_role = _validate_actor(actor_role, "actor_role")
    clean_run_id = _validate_run_id(run_id)

    base_details: dict[str, Any] = {"secret_key": clean_key}
    if clean_run_id is not None:
        base_details["run_id"] = clean_run_id

    row = fetchone(
        "SELECT secret_id, encrypted_value "
        "FROM workflow_session_secrets "
        "WHERE project_id = ? AND secret_key = ?",
        (clean_project, clean_key),
    )
    if not row:
        append_audit_log(
            event_type="vault.secret_accessed",
            outcome="denied",
            project_id=clean_project,
            actor_username=clean_actor,
            actor_role=clean_role,
            run_id=clean_run_id,
            details={**base_details, "reason": "not_found"},
        )
        raise SessionVaultError(
            "Session secret not found.",
            code="secret_not_found",
            status_code=404,
        )

    encrypted_value = row.get("encrypted_value")
    if (
        not isinstance(encrypted_value, str)
        or not encrypted_value.startswith(ENCRYPTED_SECRET_PREFIX)
        or len(encrypted_value) <= len(ENCRYPTED_SECRET_PREFIX)
    ):
        append_audit_log(
            event_type="vault.secret_accessed",
            outcome="failed",
            project_id=clean_project,
            actor_username=clean_actor,
            actor_role=clean_role,
            run_id=clean_run_id,
            details={**base_details, "reason": "invalid_ciphertext_envelope"},
        )
        raise SessionVaultError(
            "Stored session secret failed envelope verification.",
            code="decryption_failed",
            status_code=503,
        )

    try:
        plaintext = decrypt_secret(encrypted_value)
    except Exception:
        append_audit_log(
            event_type="vault.secret_accessed",
            outcome="failed",
            project_id=clean_project,
            actor_username=clean_actor,
            actor_role=clean_role,
            run_id=clean_run_id,
            details={**base_details, "reason": "decryption_failed"},
        )
        raise SessionVaultError(
            "Failed to decrypt session secret.",
            code="decryption_failed",
            status_code=503,
        ) from None

    if not isinstance(plaintext, str):
        append_audit_log(
            event_type="vault.secret_accessed",
            outcome="failed",
            project_id=clean_project,
            actor_username=clean_actor,
            actor_role=clean_role,
            run_id=clean_run_id,
            details={**base_details, "reason": "decryption_failed"},
        )
        raise SessionVaultError(
            "Decrypted session secret had invalid type.",
            code="decryption_failed",
            status_code=503,
        )

    append_audit_log(
        event_type="vault.secret_accessed",
        outcome="ok",
        project_id=clean_project,
        actor_username=clean_actor,
        actor_role=clean_role,
        run_id=clean_run_id,
        details=base_details,
    )
    return plaintext
