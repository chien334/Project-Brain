# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""GES ODC Onboarding Kit & Role-Tailored Handover Pack Service.

Implements spec §3.5, INV-12, and Plan §2.12:
- ``LOCKDOWN_MCP_NOTE``: bilingual EN/VI explanation of CodeVista
  ``lockProviders: true`` vs. MCP connectivity.
- ``build_codevista_json()``: managed ``codevista.json`` config matching
  ``code-ges-gen`` ``ConfigGateway.Info`` + ``network.allowedHosts``.
- ``build_mcp_json()``: ``.mcp.json`` pointing to Project-Brain via local stdio
  ``mcp_proxy.py`` and remote Streamable HTTP ``/mcp-http``.
- ``build_onboarding_bundle()``: combined kit without leaking tokens by default.
- ``build_handover_pack()``: role-tailored Onboarding & Handover Pack aggregating
  CodeGraph God Nodes/Communities, Approved Docs (respecting M9 ACL and
  approved-only for ``trainee``), Active Learned Rules (M8), Blind-Spots
  checklist (PM/Tech Lead/BA), Day-1 checklist, and Markdown export.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from urllib.parse import urlparse

from ..core.db import db

logger = logging.getLogger("gateway.onboarding")

DEFAULT_MCP_TOKEN_PLACEHOLDER = "${PB_MCP_TOKEN}"
VALID_CLIENT_TYPES: Tuple[str, ...] = ("cli", "vscode", "desktop")
VALID_HANDOVER_ROLES: Tuple[str, ...] = (
    "developer",
    "ba",
    "pm",
    "qc",
    "tech_lead",
    "trainee",
)
BLIND_SPOT_ROLES: frozenset[str] = frozenset({"pm", "tech_lead", "ba"})

_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

LOCKDOWN_MCP_NOTE = (
    "[EN] CodeVista Lockdown & MCP Compatibility Note: "
    "Setting `gateway.lockProviders: true` in `codevista.json` activates "
    "`lockdownStatements()` (`packages/core/src/gateway.ts:314-324`), which denies "
    "`provider.use`, `integration.connect`, and `integration.use` for every integration "
    "except `codevista-gateway#*`. As a result, direct remote HTTP MCP (`/mcp-http`) "
    "inside CodeVista's built-in MCP client is blocked unless enterprise policy explicitly "
    "allows the `project-brain` integration. Recommended options: "
    "(1) run the local stdio proxy `mcp_proxy.py` (download from `/client-kit/mcp-proxy.py`) "
    "via the `project-brain-proxy` entry in `.mcp.json`, using env var `PB_TOKEN` "
    "(never pass real tokens on CLI args), or "
    "(2) configure `.mcp.json` in your IDE's MCP client alongside `codevista.json`, or "
    "(3) add an explicit enterprise allow rule for `project-brain` in `code-ges-gen`. "
    "By default this kit embeds the placeholder `${PB_MCP_TOKEN}` — never commit real `pb_pat_*` tokens to Git.\n\n"
    "[VI] Lưu ý tương thích CodeVista Lockdown & MCP: "
    "Khi bật `gateway.lockProviders: true` trong `codevista.json`, hàm `lockdownStatements()` "
    "(`packages/core/src/gateway.ts:314-324`) sẽ chặn `provider.use`, `integration.connect`, "
    "và `integration.use` đối với mọi tích hợp ngoại trừ `codevista-gateway#*`. "
    "Do đó kết nối MCP HTTP từ xa (`/mcp-http`) trực tiếp trong CodeVista sẽ bị chặn trừ khi "
    "chính sách doanh nghiệp mở quyền riêng cho `project-brain`. Cách khuyến nghị: "
    "(1) chạy proxy stdio cục bộ `mcp_proxy.py` (tải tại `/client-kit/mcp-proxy.py`) qua cấu hình "
    "`project-brain-proxy` trong `.mcp.json` và truyền token qua biến môi trường `PB_TOKEN`, "
    "(2) gắn `.mcp.json` vào MCP client của IDE bên cạnh `codevista.json`, hoặc "
    "(3) thêm quy tắc cho phép (allow) tường minh cho `project-brain` trong cấu hình doanh nghiệp. "
    "Mặc định gói này dùng biến giữ chỗ `${PB_MCP_TOKEN}` — tuyệt đối không commit token `pb_pat_*` thật vào Git."
)

_ROLE_LABELS: Dict[str, str] = {
    "developer": "Developer",
    "ba": "Business Analyst (BA)",
    "pm": "Project Manager (PM)",
    "qc": "QC / QA Engineer",
    "tech_lead": "Tech Lead / Architect",
    "trainee": "Trainee / Intern",
}

_ROLE_SUMMARIES: Dict[str, str] = {
    "developer": "CodeGraph navigation, local AI coding gateway via CodeVista, draft docs, and MCP workflow.",
    "ba": "Approved specs, Requirements/RTM alignment, documentation blind-spots, and domain rules.",
    "pm": "Project health, documentation coverage blind-spots, governance rules, and team delegation.",
    "qc": "Approved test baselines, domain gotchas (M8), UAT/RCA workflows, and defect traceability.",
    "tech_lead": "Architecture God Nodes, community boundaries, ADRs/contracts, blind-spots, and rule approvals.",
    "trainee": "Approved-only knowledge baseline, read-only Copilot Q&A, and guided Day-1 ramp-up.",
}

_ROLE_CHECKLISTS: Dict[str, List[Dict[str, Any]]] = {
    "developer": [
        {
            "id": "dev-login",
            "title": "Sign in to CodeVista via OAuth/Device Flow",
            "description": "Authenticate against the local Project-Brain OAuth broker (never connect directly to LM Studio).",
            "command_or_route": "codevista login --device",
            "done_default": False,
        },
        {
            "id": "dev-verify",
            "title": "Verify assigned Gateway model aliases",
            "description": "Confirm active identity, project binding, and permitted model aliases.",
            "command_or_route": "codevista whoami && codevista auth status --verify",
            "done_default": False,
        },
        {
            "id": "dev-mcp",
            "title": "Attach Project-Brain MCP (.mcp.json + mcp_proxy.py)",
            "description": "Download mcp_proxy.py, export PB_MCP_TOKEN in your shell, and connect via stdio proxy.",
            "command_or_route": "/client-kit/mcp-proxy.py",
            "done_default": False,
        },
        {
            "id": "dev-god-nodes",
            "title": "Review top Architecture God Nodes & communities",
            "description": "Read the high-degree AST symbols below before modifying core flows.",
            "command_or_route": "/app/kb",
            "done_default": False,
        },
        {
            "id": "dev-rules",
            "title": "Read Active Learned Rules (M8 domain gotchas)",
            "description": "Avoid repeating previously corrected mistakes captured by the team.",
            "command_or_route": "/app/learning",
            "done_default": False,
        },
    ],
    "ba": [
        {
            "id": "ba-docs",
            "title": "Audit Approved Docs baseline",
            "description": "Verify current approved specs, PRDs, and requirement baselines.",
            "command_or_route": "/app/docs",
            "done_default": False,
        },
        {
            "id": "ba-workspace",
            "title": "Open BA Workspace & RTM matrix",
            "description": "Confirm requirement-to-test traceability coverage on the active branch.",
            "command_or_route": "/app/ba/requirements",
            "done_default": False,
        },
        {
            "id": "ba-blind-spots",
            "title": "Review Documentation Blind-Spots checklist",
            "description": "Prioritize undocumented code modules with high AST symbol counts.",
            "command_or_route": "/app/kb",
            "done_default": False,
        },
        {
            "id": "ba-rules",
            "title": "Verify Active Learned Rules & terminology",
            "description": "Align requirement wording with approved domain corrections.",
            "command_or_route": "/app/learning",
            "done_default": False,
        },
        {
            "id": "ba-copilot",
            "title": "Test Copilot Q&A grounded in approved docs",
            "description": "Confirm citations map back to active project documents.",
            "command_or_route": "/app/copilot",
            "done_default": False,
        },
    ],
    "pm": [
        {
            "id": "pm-gate",
            "title": "Review Release Readiness Gate & waivers",
            "description": "Check open blockers, P0 coverage, and pending sign-offs.",
            "command_or_route": "/app/pm/release-gate",
            "done_default": False,
        },
        {
            "id": "pm-team",
            "title": "Verify Team Delegation & project quota ceilings",
            "description": "Confirm member presets, key expiry caps, and model allowlists in PM Team Workbench.",
            "command_or_route": "/app/pm/team",
            "done_default": False,
        },
        {
            "id": "pm-blind-spots",
            "title": "Assign Documentation Blind-Spots owners",
            "description": "Schedule spec synthesis for undocumented high-impact modules.",
            "command_or_route": "/app/kb",
            "done_default": False,
        },
        {
            "id": "pm-rules",
            "title": "Review pending AI feedback & Active Learned Rules",
            "description": "Keep team AI guidance accurate and approve validated rules.",
            "command_or_route": "/app/learning",
            "done_default": False,
        },
        {
            "id": "pm-offboard",
            "title": "Confirm offboarding runbook",
            "description": "Ensure you know how to trigger 1-Click Offboarding from PM Team Workbench when members rotate off.",
            "command_or_route": "/app/pm/team",
            "done_default": False,
        },
    ],
    "qc": [
        {
            "id": "qc-workbench",
            "title": "Open QC Workbench & review active test suites",
            "description": "Verify test baselines and automation targets for the branch.",
            "command_or_route": "/app/qa/workbench",
            "done_default": False,
        },
        {
            "id": "qc-docs",
            "title": "Inspect Approved Docs & acceptance criteria",
            "description": "Cross-check test cases against approved specification versions only.",
            "command_or_route": "/app/docs",
            "done_default": False,
        },
        {
            "id": "qc-rules",
            "title": "Study Active Learned Rules & past defect gotchas",
            "description": "Incorporate known edge cases and domain rules into regression tests.",
            "command_or_route": "/app/learning",
            "done_default": False,
        },
        {
            "id": "qc-god-nodes",
            "title": "Identify high-coupling God Nodes for regression focus",
            "description": "Prioritize integration/regression testing around central AST hubs.",
            "command_or_route": "/app/kb",
            "done_default": False,
        },
        {
            "id": "qc-uat",
            "title": "Confirm UAT & RCA escalation workflow",
            "description": "Validate defect tracking links and sign-off permissions.",
            "command_or_route": "/app/qa/uat",
            "done_default": False,
        },
    ],
    "tech_lead": [
        {
            "id": "tl-god-nodes",
            "title": "Audit top Architecture God Nodes & module boundaries",
            "description": "Review high-degree classes/services and cross-community coupling.",
            "command_or_route": "/app/kb",
            "done_default": False,
        },
        {
            "id": "tl-approvals",
            "title": "Check pending ADR, Contract & Document approvals",
            "description": "Clear review queues and establish authoritative baselines.",
            "command_or_route": "/app/docs?view=approvals",
            "done_default": False,
        },
        {
            "id": "tl-blind-spots",
            "title": "Review Blind-Spots & static stack risks",
            "description": "Flag legacy runtime/tooling risks and guide module doc synthesis.",
            "command_or_route": "/app/kb",
            "done_default": False,
        },
        {
            "id": "tl-rules",
            "title": "Govern Active Learned Rules (M8)",
            "description": "Review technical accuracy and flag stale rules for revalidation.",
            "command_or_route": "/app/learning",
            "done_default": False,
        },
        {
            "id": "tl-gateway",
            "title": "Verify local CodeVista + MCP proxy setup",
            "description": "Confirm `lockProviders: true` behavior and coding model aliases with developers.",
            "command_or_route": "codevista auth status --verify",
            "done_default": False,
        },
    ],
    "trainee": [
        {
            "id": "tr-docs",
            "title": "Read the Approved Docs baseline",
            "description": "Trainee access is scoped strictly to approved project documents (no drafts or bulk exports).",
            "command_or_route": "/app/docs",
            "done_default": False,
        },
        {
            "id": "tr-login",
            "title": "Ask PM for your scoped key or sign in via CodeVista Device Flow",
            "description": "Trainees receive template config only; do not request raw PAT tokens directly in the kit.",
            "command_or_route": "codevista login --device",
            "done_default": False,
        },
        {
            "id": "tr-god-nodes",
            "title": "Explore the high-level Architecture God Nodes",
            "description": "Get oriented with the main entry points and module communities before pairing.",
            "command_or_route": "/app/kb",
            "done_default": False,
        },
        {
            "id": "tr-rules",
            "title": "Review Active Learned Rules & team conventions",
            "description": "Learn project-specific rules and common pitfalls early.",
            "command_or_route": "/app/learning",
            "done_default": False,
        },
        {
            "id": "tr-copilot",
            "title": "Try read-only Copilot Q&A",
            "description": "Use Project-Brain Copilot to ask architecture questions grounded in approved docs.",
            "command_or_route": "/app/copilot",
            "done_default": False,
        },
    ],
}


def normalize_project_id(project_id: str) -> str:
    """Validate project identifier against traversal and control characters."""
    cleaned = str(project_id or "").strip()
    if (
        not cleaned
        or ".." in cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or _CONTROL_CHAR_RE.search(cleaned)
        or not _PROJECT_ID_RE.fullmatch(cleaned)
    ):
        raise ValueError("Invalid project_id.")
    return cleaned


def normalize_branch(branch: Optional[str]) -> str:
    """Validate branch name conservatively."""
    cleaned = str(branch or "main").strip() or "main"
    if (
        len(cleaned) > 128
        or ".." in cleaned
        or "\\" in cleaned
        or _CONTROL_CHAR_RE.search(cleaned)
    ):
        raise ValueError("Invalid branch.")
    return cleaned


def normalize_source_id(source_id: Optional[str]) -> Optional[str]:
    """Validate optional source_id (None when empty)."""
    if source_id is None:
        return None
    cleaned = str(source_id).strip()
    if not cleaned:
        return None
    if (
        len(cleaned) > 128
        or ".." in cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or _CONTROL_CHAR_RE.search(cleaned)
    ):
        raise ValueError("Invalid source_id.")
    return cleaned


def normalize_client_type(client_type: Optional[str]) -> str:
    """Validate onboarding client type against ``cli | vscode | desktop``."""
    cleaned = str(client_type or "cli").strip().lower() or "cli"
    if cleaned not in VALID_CLIENT_TYPES:
        raise ValueError(
            f"Invalid client_type '{client_type}'. Expected one of: {', '.join(VALID_CLIENT_TYPES)}."
        )
    return cleaned


def normalize_handover_role(role: Optional[str]) -> str:
    """Validate handover pack role against supported ODC onboarding roles."""
    cleaned = str(role or "developer").strip().lower() or "developer"
    if cleaned not in VALID_HANDOVER_ROLES:
        raise ValueError(
            f"Invalid role '{role}'. Expected one of: {', '.join(VALID_HANDOVER_ROLES)}."
        )
    return cleaned


def _normalize_origin_url(raw_url: str, fallback: str = "http://localhost:8080") -> str:
    candidate = str(raw_url or "").strip().rstrip("/") or fallback.rstrip("/")
    if _CONTROL_CHAR_RE.search(candidate) or any(ch.isspace() for ch in candidate):
        raise ValueError("URL must not contain control characters or whitespace.")
    parsed = urlparse(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("URL must use http:// or https:// with a valid host.")
    if parsed.username or parsed.password or parsed.fragment:
        raise ValueError("URL must not contain embedded credentials or fragments.")
    return candidate


def _extract_allowed_hosts(server_url: str, gateway_url: str) -> List[str]:
    hosts: List[str] = []
    seen: Set[str] = set()
    for url in (server_url, gateway_url):
        parsed = urlparse(url)
        for item in (parsed.netloc, parsed.hostname):
            val = (item or "").strip().lower()
            if val and val not in seen:
                seen.add(val)
                hosts.append(val)
    return hosts


def _clean_md_cell(value: Any, max_len: int = 240) -> str:
    """Sanitize a value for safe single-line Markdown table/list rendering."""
    text = str(value if value is not None else "")
    text = _CONTROL_CHAR_RE.sub(" ", text)
    text = text.replace("\r", " ").replace("\n", " ").replace("|", "\\|")
    text = " ".join(text.split())
    if len(text) > max_len:
        text = text[: max_len - 3].rstrip() + "..."
    return text


def build_codevista_json(
    server_url: str,
    gateway_url: str,
    *,
    allow_device_flow: bool = True,
    client_type: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a valid managed ``codevista.json`` matching ``ConfigGateway.Info``."""
    norm_server = _normalize_origin_url(server_url, "http://localhost:8080")
    norm_gateway = _normalize_origin_url(gateway_url, f"{norm_server}/v1")

    gateway_cfg: Dict[str, Any] = {
        "url": norm_gateway,
        "brokerUrl": norm_server,
        "requireAuth": True,
        "lockProviders": True,
        "allowDeviceFlow": bool(allow_device_flow),
        "modelRefreshSeconds": 60,
    }
    if client_type is not None:
        gateway_cfg["clientName"] = normalize_client_type(client_type)

    return {
        "gateway": gateway_cfg,
        "network": {
            "allowedHosts": _extract_allowed_hosts(norm_server, norm_gateway),
        },
        "workflows": {
            "profile": "off",
        },
        "skills": [
            f"{norm_server}/client-kit/skills/",
        ],
    }


def build_mcp_json(
    server_url: str,
    project_id: str,
    *,
    token: str = DEFAULT_MCP_TOKEN_PLACEHOLDER,
    source_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Build ``.mcp.json`` pointing to Project-Brain via ``mcp_proxy.py`` and ``/mcp-http``."""
    norm_server = _normalize_origin_url(server_url, "http://localhost:8080")
    clean_project = normalize_project_id(project_id)
    clean_source = normalize_source_id(source_id)
    eff_token = str(token or "").strip() or DEFAULT_MCP_TOKEN_PLACEHOLDER
    mcp_http_url = f"{norm_server}/mcp-http"

    proxy_args: List[str] = [
        "mcp_proxy.py",
        "--url",
        mcp_http_url,
        "--transport",
        "streamable-http",
        "--project-id",
        clean_project,
    ]
    proxy_env: Dict[str, str] = {
        "PB_TOKEN": eff_token,
        "PB_MCP_URL": mcp_http_url,
        "PB_PROJECT_ID": clean_project,
    }
    http_headers: Dict[str, str] = {
        "Authorization": f"Bearer {eff_token}",
        "X-PB-Project-Id": clean_project,
    }

    if clean_source:
        proxy_args.extend(["--source-id", clean_source])
        proxy_env["PB_SOURCE_ID"] = clean_source
        http_headers["X-PB-Source-Id"] = clean_source

    return {
        "mcpServers": {
            "project-brain-proxy": {
                "command": "python3",
                "args": proxy_args,
                "env": proxy_env,
            },
            "project-brain": {
                "type": "http",
                "url": mcp_http_url,
                "headers": http_headers,
            },
        }
    }


def build_onboarding_bundle(
    *,
    server_url: str,
    gateway_url: str,
    project_id: str,
    client_type: str,
    token: Optional[str],
    source_id: Optional[str] = None,
    allow_device_flow: bool = True,
) -> Dict[str, Any]:
    """Build the complete CodeVista + Project-Brain MCP onboarding kit."""
    norm_server = _normalize_origin_url(server_url, "http://localhost:8080")
    norm_gateway = _normalize_origin_url(gateway_url, f"{norm_server}/v1")
    clean_project = normalize_project_id(project_id)
    clean_source = normalize_source_id(source_id)
    norm_client = normalize_client_type(client_type)

    raw_tok = token.strip() if isinstance(token, str) else ""
    effective_token = raw_tok if raw_tok else DEFAULT_MCP_TOKEN_PLACEHOLDER
    token_embedded = effective_token != DEFAULT_MCP_TOKEN_PLACEHOLDER

    codevista_json = build_codevista_json(
        norm_server,
        norm_gateway,
        allow_device_flow=allow_device_flow,
        client_type=norm_client,
    )
    mcp_json = build_mcp_json(
        norm_server,
        clean_project,
        token=effective_token,
        source_id=clean_source,
    )

    http_headers: Dict[str, str] = {
        "Authorization": f"Bearer {effective_token}",
        "X-PB-Project-Id": clean_project,
    }
    if clean_source:
        http_headers["X-PB-Source-Id"] = clean_source

    codevista_mcp_snippet: Dict[str, Any] = {
        "mcp": {
            "servers": {
                "project-brain": {
                    "type": "remote",
                    "url": f"{norm_server}/mcp-http",
                    "headers": http_headers,
                    "oauth": False,
                    "protocol": "auto",
                }
            }
        }
    }

    cli_commands: List[str] = [
        f"codevista login --gateway-url {norm_server}",
        f"codevista login --device --gateway-url {norm_server}",
        "codevista whoami",
        "codevista auth status --verify",
    ]

    target_paths: Dict[str, str] = {
        "cli": "~/.config/codevista/codevista.json (or project root codevista.json)",
        "vscode": "Workspace root codevista.json + VS Code CodeVista extension settings",
        "desktop": "CodeVista Desktop managed config directory codevista.json",
    }
    env_instructions: List[str] = [
        f"1. Save `codevista.json` to {target_paths[norm_client]}.",
        f"2. Download the local stdio MCP proxy from `{norm_server}/client-kit/mcp-proxy.py` (keeps MCP reliable under `lockProviders: true`).",
        "3. Save `.mcp.json` into your project root or IDE MCP config directory.",
    ]
    if token_embedded:
        env_instructions.append(
            "4. A scoped expiring `pb_pat_*` token is embedded ONCE in this response. Store it securely and never commit `.mcp.json` to Git."
        )
    else:
        env_instructions.append(
            "4. Export your Project-Brain PAT as `export PB_MCP_TOKEN=\"<your_pb_pat_token>\"` before launching your IDE or CLI (never commit real tokens)."
        )
    env_instructions.append(
        "5. Run `codevista login` (or `codevista login --device` on headless/SSH hosts) and verify with `codevista whoami`."
    )

    return {
        "project_id": clean_project,
        "source_id": clean_source,
        "client_type": norm_client,
        "server_url": norm_server,
        "gateway_url": norm_gateway,
        "codevista_json": codevista_json,
        "mcp_json": mcp_json,
        "codevista_mcp_snippet": codevista_mcp_snippet,
        "cli_commands": cli_commands,
        "env_instructions": env_instructions,
        "lockdown_mcp_note": LOCKDOWN_MCP_NOTE,
        "token_embedded": token_embedded,
    }


def _load_project_overview(project_id: str, branch: str) -> Dict[str, Any]:
    overview: Dict[str, Any] = {
        "project_id": project_id,
        "name": project_id,
        "description": "",
        "branch": branch,
        "root_branch": "main",
        "status": "active",
    }
    try:
        db.connect()
        row = db.fetchone(
            "SELECT project_id, name, description, root_branch, status "
            "FROM master_projects WHERE project_id = ?",
            (project_id,),
        )
        if row:
            overview["name"] = str(row.get("name") or project_id)
            overview["description"] = str(row.get("description") or "")
            overview["root_branch"] = str(row.get("root_branch") or "main")
            overview["status"] = str(row.get("status") or "active")
    except Exception as exc:
        logger.debug("Handover overview skipped master_projects lookup for %s: %s", project_id, exc)

    try:
        db.connect()
        pol = db.fetchone(
            "SELECT display_name FROM project_policies WHERE project_id = ?",
            (project_id,),
        )
        if pol and pol.get("display_name") and overview["name"] == project_id:
            overview["name"] = str(pol["display_name"])
    except Exception as exc:
        logger.debug("Handover overview skipped project_policies lookup for %s: %s", project_id, exc)

    return overview


def _resolve_acl_allowed_doc_keys(
    project_id: str,
    branch: str,
    actor: Optional[Dict[str, Any]],
) -> Optional[Set[str]]:
    """Resolve M9 authorized doc keys for ``actor``; fail CLOSED (``set()``) on error."""
    if not actor:
        return None
    if str(actor.get("role") or "").strip().lower() == "admin":
        return None
    try:
        from ..graphify_engine import doc_scope_engine

        res = doc_scope_engine.resolve_authorized_doc_keys(
            project_id,
            branch=branch,
            username=actor.get("username"),
            persona=actor.get("active_persona") or actor.get("primary_persona"),
            role=actor.get("role"),
        )
        if isinstance(res, dict):
            if res.get("restricted") is False:
                return None
            if "authorized_doc_keys" in res:
                keys = res.get("authorized_doc_keys")
                if keys is not None:
                    return {str(k).strip() for k in keys if str(k).strip()}
            logger.warning(
                "Handover M9 ACL returned restricted/malformed payload for %s; failing closed.",
                project_id,
            )
            return set()
        if isinstance(res, (list, set, tuple)):
            return {str(k).strip() for k in res if str(k).strip()}
        logger.warning(
            "Handover M9 ACL returned unexpected type %s for %s; failing closed.",
            type(res).__name__,
            project_id,
        )
        return set()
    except Exception as exc:
        logger.warning(
            "Handover M9 ACL resolution failed for %s; failing closed: %s",
            project_id,
            exc,
        )
        return set()


def _load_approved_docs(
    project_id: str,
    branch: str,
    *,
    actor: Optional[Dict[str, Any]] = None,
    limit: int = 50,
) -> Tuple[List[Dict[str, Any]], int, Optional[Set[str]]]:
    """Load approved-only active docs filtered by optional M9 ACL."""
    acl_allowed = _resolve_acl_allowed_doc_keys(project_id, branch, actor)
    try:
        from ..graphify_engine import doc_versioning

        raw_docs = doc_versioning.list_documents(
            project_id,
            branch=branch,
            status="active",
            include_shared=True,
            approved_only=True,
        )
    except Exception as exc:
        logger.debug("Handover approved docs unavailable for %s: %s", project_id, exc)
        return [], 0, acl_allowed

    docs_out: List[Dict[str, Any]] = []
    for row in raw_docs or []:
        if not isinstance(row, dict):
            continue
        status = str(row.get("status") or "").strip().lower()
        approval = str(row.get("approval_status") or "").strip().lower()
        if status != "active" or approval not in ("approved", "auto_approved"):
            continue
        doc_key = str(row.get("doc_key") or "").strip()
        if not doc_key:
            continue
        if acl_allowed is not None and doc_key not in acl_allowed:
            continue
        docs_out.append(
            {
                "doc_key": doc_key,
                "title": str(row.get("title") or doc_key),
                "version": str(row.get("version") or "v1"),
                "doc_role": str(row.get("doc_role") or "general"),
                "approval_status": approval,
                "folder_path": str(row.get("folder_path") or "/"),
                "language": str(row.get("language") or "en"),
                "change_summary": str(row.get("change_summary") or "")[:240],
                "updated_at": row.get("updated_at") or row.get("created_at"),
            }
        )

    total = len(docs_out)
    return docs_out[: max(1, limit)], total, acl_allowed


def _load_graph_summary(
    project_id: str,
    branch: str,
    *,
    allowed_doc_keys: Optional[Sequence[str]] = None,
    include_blind_spots: bool = True,
    include_risks: bool = True,
    top_god_nodes: int = 12,
    top_communities: int = 10,
) -> Dict[str, Any]:
    """Pull CodeGraph God Nodes, Communities, Blind-Spots, and Stack Risks safely."""
    result: Dict[str, Any] = {
        "total_code_nodes": 0,
        "total_code_edges": 0,
        "total_doc_versions": 0,
        "coverage_ratio": None,
        "god_nodes": [],
        "communities": [],
        "blind_spots": [],
        "stack_risks": [],
    }
    try:
        from ..graphify_engine import blind_spot_analyzer

        report = blind_spot_analyzer.analyze_blind_spots(
            project_id,
            branch=branch,
            top_god_nodes=top_god_nodes,
            allowed_doc_keys=allowed_doc_keys,
        )
        if isinstance(report, dict):
            result["total_code_nodes"] = int(report.get("total_code_nodes") or 0)
            result["total_code_edges"] = int(report.get("total_code_edges") or 0)
            result["total_doc_versions"] = int(report.get("total_doc_versions") or 0)
            if include_blind_spots or include_risks:
                result["coverage_ratio"] = float(report.get("coverage_ratio") or 0.0)
            result["god_nodes"] = [
                {
                    "id": str(g.get("id") or ""),
                    "label": str(g.get("label") or g.get("id") or ""),
                    "module_name": str(g.get("module_name") or ""),
                    "source_file": str(g.get("source_file") or ""),
                    "in_degree": int(g.get("in_degree") or 0),
                    "out_degree": int(g.get("out_degree") or 0),
                    "degree": int(g.get("degree") or 0),
                }
                for g in (report.get("god_nodes") or [])[:top_god_nodes]
                if isinstance(g, dict)
            ]
            if include_blind_spots:
                result["blind_spots"] = [
                    {
                        "module_name": str(m.get("module_name") or ""),
                        "files_count": int(m.get("files_count") or 0),
                        "ast_symbols": int(m.get("ast_symbols") or 0),
                        "doc_mentions": int(m.get("doc_mentions") or 0),
                        "sample_files": [str(f) for f in (m.get("sample_files") or [])[:3]],
                    }
                    for m in (report.get("blind_spot_modules") or [])[:25]
                    if isinstance(m, dict)
                ]
            if include_risks:
                result["stack_risks"] = [
                    {
                        "category": str(r.get("category") or ""),
                        "severity": str(r.get("severity") or "medium"),
                        "signal": str(r.get("signal") or ""),
                        "source": str(r.get("source") or ""),
                        "recommendation": str(r.get("recommendation") or ""),
                    }
                    for r in (report.get("stack_risks") or [])[:15]
                    if isinstance(r, dict)
                ]
    except Exception as exc:
        logger.debug("Handover CodeGraph blind-spot summary unavailable for %s: %s", project_id, exc)
        return result

    if result["total_code_nodes"] > 0:
        try:
            from ..graphify_engine import blind_spot_analyzer

            store, owned = blind_spot_analyzer._unwrap_store(
                None, project_id, None, create_if_missing=False
            )
            try:
                if store is not None:
                    subgraph = store.get_resolved_subgraph(project_id, branch, limit=5000) or {}
                    comm_counts: Counter[Any] = Counter()
                    comm_samples: Dict[Any, List[str]] = {}
                    for node in subgraph.get("nodes") or []:
                        if not isinstance(node, dict):
                            continue
                        if str(node.get("file_type") or "code").strip().lower() != "code":
                            continue
                        comm = node.get("community")
                        if comm is None or comm == "":
                            continue
                        comm_counts[comm] += 1
                        samples = comm_samples.setdefault(comm, [])
                        lbl = str(node.get("label") or "").strip()
                        if lbl and lbl not in samples and len(samples) < 4:
                            samples.append(lbl)
                    result["communities"] = [
                        {
                            "community_id": cid,
                            "node_count": int(cnt),
                            "sample_symbols": comm_samples.get(cid, []),
                        }
                        for cid, cnt in comm_counts.most_common(top_communities)
                    ]
            finally:
                if owned and store is not None and hasattr(store, "close"):
                    try:
                        store.close()
                    except Exception:
                        pass
        except Exception as exc:
            logger.debug("Handover communities unavailable for %s: %s", project_id, exc)

    return result


def _load_learned_rules(
    project_id: str,
    *,
    limit: int = 25,
    actor: Optional[Dict[str, Any]] = None,
    is_trainee: bool = False,
    acl_allowed: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """Pull active M8 Learned Rules filtered by visibility and M9 authorized doc keys."""
    try:
        from ..graphify_engine import learning_engine

        rows = learning_engine.list_learned_rules(
            project_id,
            status="active",
            limit=min(500, max(limit * 4, 100)),
        )
    except Exception as exc:
        logger.debug("Handover learned rules unavailable for %s: %s", project_id, exc)
        return []

    actor_role = str((actor or {}).get("role") or "").strip().lower()
    actor_persona = str(
        (actor or {}).get("active_persona") or (actor or {}).get("primary_persona") or ""
    ).strip().lower()
    actor_caps = set((actor or {}).get("capabilities") or ())
    is_admin = actor_role == "admin"
    is_client = (actor_persona == "client") or ("portal:only" in actor_caps)

    rules_out: List[Dict[str, Any]] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        if str(r.get("status") or "").strip().lower() != "active":
            continue
        vis = str(r.get("visibility") or "internal").strip().lower()
        if not is_admin:
            if vis not in ("internal", "client_visible"):
                continue
            if (is_client or is_trainee) and vis != "client_visible":
                continue
        target_doc_key = str(r.get("target_doc_key") or "").strip()
        if acl_allowed is not None and target_doc_key and target_doc_key not in acl_allowed:
            continue
        rules_out.append(
            {
                "rule_code": str(r.get("rule_code") or ""),
                "trigger_pattern": str(r.get("trigger_pattern") or "")[:240],
                "verified_correction": str(r.get("verified_correction") or "")[:400],
                "target_doc_key": target_doc_key,
                "contributed_by": str(r.get("contributed_by_username") or ""),
                "visibility": vis,
                "times_applied": int(r.get("times_applied") or 0),
            }
        )
    return rules_out[:limit]


def _render_handover_markdown(pack: Dict[str, Any]) -> str:
    overview = pack["overview"]
    role = pack["role"]
    role_label = pack["role_label"]
    docs = pack["approved_docs"]
    god_nodes = pack["god_nodes"]
    communities = pack["communities"]
    rules = pack["learned_rules"]
    blind_spots = pack["blind_spots"]
    stack_risks = pack["stack_risks"]
    checklist = pack["checklist"]

    lines: List[str] = [
        f"# Onboarding & Handover Pack — {_clean_md_cell(overview.get('name') or overview['project_id'])}",
        "",
        f"- **Project ID**: `{_clean_md_cell(overview['project_id'])}`",
        f"- **Branch**: `{_clean_md_cell(overview['branch'])}`",
        f"- **Role**: **{role_label}** (`{role}`)",
        f"- **Focus**: {pack['role_summary']}",
    ]
    if overview.get("description"):
        lines.append(f"- **Description**: {_clean_md_cell(overview['description'], 400)}")
    if pack.get("approved_only"):
        lines.append("- **Document Scope**: Approved documents only")
    if pack.get("coverage_ratio") is not None:
        pct = round(float(pack["coverage_ratio"]) * 100, 1)
        lines.append(f"- **Doc Coverage Ratio**: {pct}%")

    lines.extend(["", "## 1. Day-1 Onboarding Checklist", ""])
    for idx, item in enumerate(checklist, start=1):
        cmd = item.get("command_or_route") or ""
        suffix = f" (`{_clean_md_cell(cmd, 120)}`)" if cmd else ""
        lines.append(
            f"- [ ] **{idx}. {_clean_md_cell(item['title'], 160)}** — "
            f"{_clean_md_cell(item['description'], 280)}{suffix}"
        )

    lines.extend(["", "## 2. Approved Documents Catalog", ""])
    if docs:
        lines.append("| Doc Key | Title | Version | Role | Approval |")
        lines.append("| :--- | :--- | :--- | :--- | :--- |")
        for d in docs:
            lines.append(
                f"| `{_clean_md_cell(d['doc_key'], 80)}` | {_clean_md_cell(d['title'], 120)} "
                f"| `{_clean_md_cell(d['version'], 24)}` | {_clean_md_cell(d['doc_role'], 40)} "
                f"| {_clean_md_cell(d['approval_status'], 24)} |"
            )
    else:
        lines.append("_No approved documents indexed for this project/branch yet._")

    lines.extend(["", "## 3. Architecture God Nodes & Communities", ""])
    if god_nodes:
        lines.append("### Top God Nodes")
        lines.append("")
        lines.append("| Symbol | Module | File | Degree (In/Out) |")
        lines.append("| :--- | :--- | :--- | :--- |")
        for g in god_nodes:
            lines.append(
                f"| `{_clean_md_cell(g['label'], 80)}` | {_clean_md_cell(g['module_name'], 60)} "
                f"| `{_clean_md_cell(g['source_file'], 100)}` | {g['degree']} ({g['in_degree']}/{g['out_degree']}) |"
            )
    else:
        lines.append("_CodeGraph is not yet indexed for this project/branch._")

    if communities:
        lines.extend(["", "### Top Code Communities", ""])
        for c in communities:
            samples = ", ".join(f"`{_clean_md_cell(s, 48)}`" for s in (c.get("sample_symbols") or []))
            sample_part = f" — {samples}" if samples else ""
            lines.append(
                f"- **Community `{_clean_md_cell(c['community_id'], 40)}`** ({c['node_count']} nodes){sample_part}"
            )

    lines.extend(["", "## 4. Active Learned Rules & Domain Gotchas (M8)", ""])
    if rules:
        for r in rules:
            code = _clean_md_cell(r.get("rule_code") or "LR", 32)
            trigger = _clean_md_cell(r.get("trigger_pattern") or "", 160)
            correction = _clean_md_cell(r.get("verified_correction") or "", 300)
            author = _clean_md_cell(r.get("contributed_by") or "team", 64)
            lines.append(f"- **`{code}`** (by `@{author}`): When *{trigger}* → {correction}")
    else:
        lines.append("_No active learned rules recorded yet._")

    if role in BLIND_SPOT_ROLES and not pack.get("approved_only_enforced_for_trainee"):
        lines.extend(["", "## 5. Documentation Blind-Spots Checklist", ""])
        if blind_spots:
            for mod in blind_spots:
                lines.append(
                    f"- [ ] **{_clean_md_cell(mod['module_name'], 80)}** — "
                    f"{mod['files_count']} files, {mod['ast_symbols']} AST symbols, "
                    f"{mod['doc_mentions']} doc mentions"
                )
        else:
            lines.append("_No undocumented module blind-spots detected (or CodeGraph not yet indexed)._")

        if stack_risks:
            lines.extend(["", "### Static Stack & Hygiene Signals", ""])
            for risk in stack_risks:
                lines.append(
                    f"- **[{_clean_md_cell(risk['severity'], 16).upper()}] "
                    f"{_clean_md_cell(risk['signal'], 64)}** — {_clean_md_cell(risk['recommendation'], 240)}"
                )

    lines.append("")
    return "\n".join(lines)


def build_handover_pack(
    project_id: str,
    role: str,
    *,
    branch: str = "main",
    actor: Optional[Dict[str, Any]] = None,
    enforce_trainee_scope: bool = False,
) -> Dict[str, Any]:
    """Generate a role-tailored Onboarding & Handover Pack gracefully on any project."""
    clean_project = normalize_project_id(project_id)
    clean_branch = normalize_branch(branch)
    norm_role = normalize_handover_role(role)

    is_trainee = bool(enforce_trainee_scope or norm_role == "trainee")
    effective_role = "trainee" if enforce_trainee_scope else norm_role
    include_blind_spots = (effective_role in BLIND_SPOT_ROLES) and (not is_trainee)
    include_risks = (effective_role in BLIND_SPOT_ROLES or effective_role == "tech_lead") and (not is_trainee)

    overview = _load_project_overview(clean_project, clean_branch)
    approved_docs, total_approved_docs, acl_allowed = _load_approved_docs(
        clean_project, clean_branch, actor=actor
    )

    # For trainee callers, strictly restrict blind_spot_analyzer's doc scan to
    # approved & ACL-allowed doc keys so draft doc metadata can never leak.
    if is_trainee:
        graph_allowed_keys: Optional[List[str]] = [d["doc_key"] for d in approved_docs]
    elif acl_allowed is not None:
        graph_allowed_keys = sorted(acl_allowed)
    else:
        graph_allowed_keys = None

    graph_summary = _load_graph_summary(
        clean_project,
        clean_branch,
        allowed_doc_keys=graph_allowed_keys,
        include_blind_spots=include_blind_spots,
        include_risks=include_risks,
    )
    learned_rules = _load_learned_rules(
        clean_project,
        actor=actor,
        is_trainee=is_trainee,
        acl_allowed=acl_allowed,
    )
    checklist = [dict(item) for item in _ROLE_CHECKLISTS[effective_role]]

    pack: Dict[str, Any] = {
        "project_id": clean_project,
        "branch": clean_branch,
        "role": effective_role,
        "role_label": _ROLE_LABELS[effective_role],
        "role_summary": _ROLE_SUMMARIES[effective_role],
        "approved_only": is_trainee,
        "approved_only_enforced_for_trainee": bool(enforce_trainee_scope),
        "overview": {
            **overview,
            "total_approved_docs": total_approved_docs,
            "total_code_nodes": graph_summary["total_code_nodes"],
            "total_code_edges": graph_summary["total_code_edges"],
            "active_learned_rules": len(learned_rules),
        },
        "coverage_ratio": graph_summary["coverage_ratio"] if not is_trainee else None,
        "approved_docs": approved_docs,
        "god_nodes": graph_summary["god_nodes"],
        "communities": graph_summary["communities"],
        "learned_rules": learned_rules,
        "blind_spots": graph_summary["blind_spots"] if include_blind_spots else [],
        "stack_risks": graph_summary["stack_risks"] if include_risks else [],
        "checklist": checklist,
    }
    pack["markdown"] = _render_handover_markdown(pack)
    return pack
