#!/usr/bin/env python3
"""Ephemeral QA account provisioning CLI (Project-Brain).

Subcommands:
  provision     Idempotently create/update the 9 qa_*_tmp QA accounts.
  cleanup       Delete every qa_% row from auth/IAM/gateway tables.
  verify-clean  Exit 0 iff no qa_% rows remain in mcp_accounts/role_definitions.

Prints JSON to stdout only. Never prints DB secrets or real admin credentials.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_ROOT / "src"))

import dotenv  # noqa: E402

dotenv.load_dotenv(_ROOT / ".env.ges")

from projectbrain.core.db import db  # noqa: E402
from projectbrain.gateway import role_catalog  # noqa: E402
from projectbrain.gateway.schema import ensure_gateway_schema  # noqa: E402
from projectbrain.server.routes.auth import (  # noqa: E402
    _DEFAULT_SEED_TOKEN,
    _hash_password,
    ensure_auth_schema,
)

DEFAULT_PASSWORD = "QaPass!2026#Test"

QA_PROJECT_ID = os.environ.get("PB_QA_PROJECT_ID", "demo-project")

# username, role preset, base role, allowed_projects, primary_project, token/caps overrides
_USERS: tuple = (
    {"username": "qa_admin_tmp", "preset": "admin", "role": "admin", "projects": "*"},
    {
        "username": "qa_seed_admin_tmp", "preset": "admin", "role": "admin",
        "projects": "*", "seed_token": True,
    },
    {"username": "qa_pm_tmp", "preset": "pm", "role": "collaborator",
     "projects": QA_PROJECT_ID, "primary": QA_PROJECT_ID},
    {"username": "qa_ba_tmp", "preset": "ba", "role": "collaborator",
     "projects": QA_PROJECT_ID, "primary": QA_PROJECT_ID},
    {"username": "qa_qc_tmp", "preset": "qc", "role": "collaborator",
     "projects": QA_PROJECT_ID, "primary": QA_PROJECT_ID},
    {"username": "qa_trainee_tmp", "preset": "trainee", "role": "reader",
     "projects": QA_PROJECT_ID, "primary": QA_PROJECT_ID},
    {"username": "qa_auditor_tmp", "preset": "auditor", "role": "reader", "projects": "*"},
    {
        "username": "qa_client_tmp", "preset": "client", "role": "reader",
        "projects": QA_PROJECT_ID, "primary": QA_PROJECT_ID,
        "caps": ["portal:only"], "tools": "__none__",
    },
    {"username": "qa_other_proj_user_tmp", "preset": "developer", "role": "collaborator",
     "projects": "default", "primary": "default"},
)

_USERNAME_TABLES: tuple = (
    "auth_sessions",
    "auth_api_keys",
    "gateway_keys",
    "user_llm_policies",
    "account_persona_profiles",
    "mcp_accounts",
)


def _ensure_schemas() -> None:
    ensure_auth_schema()
    ensure_gateway_schema()


def _resolve_preset(preset: str) -> Dict[str, Any]:
    """Canonical capabilities/tools for a preset from role_catalog, if available."""
    try:
        return role_catalog.resolve_role_spec(preset) or {}
    except Exception:
        return {}


def _provision() -> int:
    _ensure_schemas()
    password = os.getenv("PB_QA_PASS") or DEFAULT_PASSWORD
    password_hash = _hash_password(password)
    now = int(time.time())
    result: Dict[str, Any] = {}

    for spec in _USERS:
        username = spec["username"]
        preset = spec["preset"]
        role_spec = _resolve_preset(preset)
        caps = spec.get("caps") or list(role_spec.get("capabilities") or [])
        allowed_tools = spec.get("tools") or str(role_spec.get("allowed_tools") or "*")
        route = role_spec.get("default_route") or "/app/overview"

        existing = db.fetchone(
            "SELECT token FROM mcp_accounts WHERE username = ?", (username,)
        )
        if existing and existing.get("token"):
            token = str(existing["token"])  # idempotent: keep the live token
        elif spec.get("seed_token"):
            token = _DEFAULT_SEED_TOKEN  # intentional Day-0 default-token lock test
        else:
            token = f"pb_tok_qa_{secrets.token_hex(16)}"

        db.execute(
            """
            INSERT INTO mcp_accounts (
                username, token, role, allowed_tools, created_at,
                password_hash, status, allowed_projects, role_preset,
                primary_project_id, display_name, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?)
            ON CONFLICT (username) DO UPDATE SET
                role = excluded.role,
                allowed_tools = excluded.allowed_tools,
                password_hash = excluded.password_hash,
                status = 'active',
                allowed_projects = excluded.allowed_projects,
                role_preset = excluded.role_preset,
                primary_project_id = excluded.primary_project_id,
                display_name = excluded.display_name,
                updated_at = excluded.updated_at
            """,
            (
                username, token, spec["role"], allowed_tools, now,
                password_hash, spec["projects"], preset,
                spec.get("primary"), f"QA {preset} ({username})", now,
            ),
        )
        db.execute(
            """
            INSERT INTO account_persona_profiles (
                username, primary_persona, allowed_personas_json,
                capabilities_json, default_route, ui_preferences_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, '{}', ?)
            ON CONFLICT (username) DO UPDATE SET
                primary_persona = excluded.primary_persona,
                allowed_personas_json = excluded.allowed_personas_json,
                capabilities_json = excluded.capabilities_json,
                default_route = excluded.default_route,
                updated_at = excluded.updated_at
            """,
            (
                username, preset, json.dumps([preset]),
                json.dumps(caps), route, now,
            ),
        )
        db.commit()

        result[username] = {
            "username": username,
            "role_preset": preset,
            "role": spec["role"],
            "allowed_projects": spec["projects"],
            "cred": password,
            "api_val": token,
        }

    print(json.dumps(result, indent=2))
    return 0


def _cleanup() -> int:
    _ensure_schemas()
    for table in _USERNAME_TABLES:
        db.execute(f"DELETE FROM {table} WHERE username LIKE 'qa_%'")
    db.execute("DELETE FROM role_definitions WHERE role_id LIKE 'qa_%'")
    db.commit()
    remaining: List[str] = [
        str(row.get("username"))
        for row in db.fetchall("SELECT username FROM mcp_accounts ORDER BY username")
    ]
    print(json.dumps({"deleted_from": list(_USERNAME_TABLES) + ["role_definitions"],
                      "remaining_mcp_accounts": remaining}, indent=2))
    return 0


def _verify_clean() -> int:
    counts: Dict[str, int] = {}
    for table, column in (("mcp_accounts", "username"), ("role_definitions", "role_id")):
        row = db.fetchone(
            f"SELECT COUNT(*) AS cnt FROM {table} WHERE {column} LIKE 'qa_%'"
        )
        counts[table] = int((row or {}).get("cnt") or 0)
    clean = all(value == 0 for value in counts.values())
    print(json.dumps({"clean": clean, "qa_row_counts": counts}, indent=2))
    return 0 if clean else 1


def main() -> int:
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    handlers = {"provision": _provision, "cleanup": _cleanup, "verify-clean": _verify_clean}
    if command not in handlers:
        print(json.dumps({"error": f"unknown subcommand: '{command}'",
                          "usage": "temp_accounts.py {provision|cleanup|verify-clean}"}))
        return 2
    return handlers[command]()


if __name__ == "__main__":
    sys.exit(main())