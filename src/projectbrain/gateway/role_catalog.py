# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""DB-seeded ODC Role Catalog & per-user custom permissions engine.

Provides:
- Canonical ``PERMISSION_GROUPS`` and ``PERMISSION_CATALOG`` across 8 domains.
- Idempotent startup seeding from ``default_roles_seed.json`` into Master DB
  table ``role_definitions`` (strict dual-dialect SQLite + PostgreSQL 16).
- Admin CRUD for custom roles with anti-lockout and system-role protections.
- Per-user custom capability overrides persisted cleanly into
  ``account_persona_profiles`` and ``mcp_accounts`` inside ``atomic_txn()``.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from ..core.db import db
from .db_tx import _txn_state, atomic_txn, execute_rowcount, fetchall, fetchone
from .presets import (
    AUDITOR_ALLOWED_CAPABILITIES,
    COLLABORATOR_FORBIDDEN_CAPABILITIES,
    ODC_ROLE_PRESETS,
    PolicyViolation,
    validate_pm_target_scope,
)
from .schema import ensure_gateway_schema

_SEED_FILE_PATH = Path(__file__).with_name("default_roles_seed.json")
_ROLE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

_VALID_BASE_ROLES: FrozenSet[str] = frozenset({"reader", "collaborator", "admin"})
_RESERVED_ROLE_IDS: FrozenSet[str] = frozenset({"client"})
_PROTECTED_NON_PM_SYSTEM_ROLES: FrozenSet[str] = frozenset({"admin", "pm", "auditor"})
_HARD_DENY_LLM_ROLES: FrozenSet[str] = frozenset({"auditor", "client"})
_KNOWN_AUTH_PERSONAS: FrozenSet[str] = frozenset(
    {"admin", "pm", "tech_lead", "ba", "developer", "qc", "trainee", "auditor", "client"}
)
_ADMIN_LOCKOUT_CAPABILITIES: Tuple[str, ...] = ("iam:admin", "gateway:admin")
_FORBIDDEN_PM_CAPABILITY_NAMES: FrozenSet[str] = frozenset(
    {"gateway:manage", "iam:manage_global"}
)
_MAX_QUOTA_VALUE = 1_000_000_000
_MAX_INTERVAL_MS = 60_000
_MAX_CONCURRENT = 128
_MAX_QUEUED = 1000
_MAX_ALLOWED_TOOLS_LEN = 4096
_LEGACY_TRAINEE_ALLOWED_TOOLS = (
    "memory_search,codegraph_query,graphify_query,doc_list_accessible,doc_read_approved"
)
_LEGACY_SEED_UPGRADE_ROLES: Dict[str, Tuple[str, ...]] = {
    "pm": ("*",),
    "tech_lead": ("*",),
    "ba": ("*",),
    "developer": ("*",),
    "qc": ("*",),
    "trainee": ("*", _LEGACY_TRAINEE_ALLOWED_TOOLS),
}
_GRAPH_BUILD_SEED_ROLES: FrozenSet[str] = frozenset({"admin", "pm", "tech_lead"})
_WORKFLOW_OPERATOR_SEED_ROLES: FrozenSet[str] = frozenset(
    {"admin", "pm", "tech_lead", "ba", "qc"}
)
_WORKFLOW_ADMIN_SEED_ROLES: FrozenSet[str] = frozenset({"admin", "pm"})
_DOC_MGMT_SEED_ROLES: FrozenSet[str] = frozenset(
    {"admin", "pm", "tech_lead", "ba", "qc"}
)
_QC_DOC_WRITE_SEED_ROLES: FrozenSet[str] = frozenset({"qc"})
_SEED_CAPABILITY_UPGRADES: Tuple[Tuple[str, FrozenSet[str]], ...] = (
    ("graph:build", _GRAPH_BUILD_SEED_ROLES),
    ("workflow:design", _WORKFLOW_OPERATOR_SEED_ROLES),
    ("workflow:run", _WORKFLOW_OPERATOR_SEED_ROLES),
    ("workflow:manage_clients", _WORKFLOW_ADMIN_SEED_ROLES),
    ("workflow:approve_high_risk", _WORKFLOW_ADMIN_SEED_ROLES),
    ("docs:import_server", _DOC_MGMT_SEED_ROLES),
    ("docs:manage_folders", _DOC_MGMT_SEED_ROLES),
    ("doc:write", _QC_DOC_WRITE_SEED_ROLES),
)
_WORKFLOW_MCP_TRIGGER_SEED_ROLES: FrozenSet[str] = frozenset(
    {"pm", "tech_lead", "ba", "qc"}
)
_WORKFLOW_MCP_VIEW_SEED_ROLES: FrozenSet[str] = frozenset(
    {"pm", "tech_lead", "ba", "qc", "developer", "dev_fe", "dev_be"}
)
_M8_PITFALLS_VIEW_SEED_ROLES: FrozenSet[str] = frozenset(
    {"pm", "tech_lead", "ba", "developer", "dev_fe", "dev_be", "qc", "trainee"}
)
_M8_PITFALLS_REPORT_SEED_ROLES: FrozenSet[str] = frozenset(
    {"pm", "tech_lead", "developer", "dev_fe", "dev_be", "qc"}
)
_SEED_MCP_TOOL_UPGRADES: Tuple[Tuple[str, FrozenSet[str]], ...] = (
    ("projectbrain_trigger_workflow", _WORKFLOW_MCP_TRIGGER_SEED_ROLES),
    ("projectbrain_get_workflow_run", _WORKFLOW_MCP_VIEW_SEED_ROLES),
    ("projectbrain_get_project_pitfalls", _M8_PITFALLS_VIEW_SEED_ROLES),
    ("projectbrain_report_mistake", _M8_PITFALLS_REPORT_SEED_ROLES),
)

PERMISSION_GROUPS: Tuple[Dict[str, str], ...] = (
    {
        "id": "knowledge_docs",
        "label": "Knowledge & Documents / Tri thức & Tài liệu",
        "description": "Read, author, review, approve, and baseline project knowledge documents.",
    },
    {
        "id": "download_export",
        "label": "Download & Export / Tải xuống & Xuất dữ liệu",
        "description": "Download raw source documents and export RTM or knowledge artifacts.",
    },
    {
        "id": "pm_ba_qc",
        "label": "PM / BA / QC Workflows / Quy trình PM, BA & QC",
        "description": "Requirements, QA/ETL/Oracle/RCA suites, UAT signoff, release gates, and trackers.",
    },
    {
        "id": "code_mcp",
        "label": "Code Sync & MCP / Đồng bộ mã & MCP",
        "description": "Source code synchronization and knowledge graph build operations.",
    },
    {
        "id": "llm_gateway",
        "label": "LLM Gateway & Copilot / Cổng LLM & Copilot",
        "description": "Copilot Q&A access and LLM gateway infrastructure administration.",
    },
    {
        "id": "team_iam",
        "label": "Team & IAM / Quản lý nhóm & Phân quyền",
        "description": "Account provisioning, team delegation, portal isolation, and IAM administration.",
    },
    {
        "id": "audit_security",
        "label": "Audit & Security / Kiểm toán & Bảo mật",
        "description": "Audit logs, DLP alerts, token usage telemetry, and security oversight.",
    },
    {
        "id": "workflow_automation",
        "label": "Tự động hóa Quy trình & Client / Workflow Automation & Clients",
        "description": (
            "Design and run dynamic project workflows, manage approved client runners, "
            "and approve high-risk execution gates."
        ),
    },
)

PERMISSION_CATALOG: Tuple[Dict[str, Any], ...] = (
    # 1. knowledge_docs
    {
        "id": "doc:read",
        "group": "knowledge_docs",
        "label": "Read Documents / Đọc tài liệu",
        "description": "Read accessible project documents including active working drafts.",
        "admin_only": False,
    },
    {
        "id": "doc:read_approved",
        "group": "knowledge_docs",
        "label": "Read Approved Docs / Đọc tài liệu đã duyệt",
        "description": "Read only approved and active documents authorized by project ACL.",
        "admin_only": False,
    },
    {
        "id": "doc:write",
        "group": "knowledge_docs",
        "label": "Write Documents / Soạn thảo tài liệu",
        "description": "Create, upload, and edit project documents and versions.",
        "admin_only": False,
    },
    {
        "id": "doc:comment",
        "group": "knowledge_docs",
        "label": "Comment Documents / Bình luận tài liệu",
        "description": "Post review comments and feedback on accessible documents.",
        "admin_only": False,
    },
    {
        "id": "doc:approve",
        "group": "knowledge_docs",
        "label": "Approve Documents / Phê duyệt tài liệu",
        "description": "Review and approve document revisions for project-wide use.",
        "admin_only": False,
    },
    {
        "id": "doc:baseline",
        "group": "knowledge_docs",
        "label": "Baseline Documents / Chốt baseline tài liệu",
        "description": "Create immutable document baselines for releases and audits.",
        "admin_only": False,
    },
    {
        "id": "onboarding:read",
        "group": "knowledge_docs",
        "label": "Read Onboarding Hub / Xem trung tâm onboarding",
        "description": "View project onboarding packs, starter guides, and approved context.",
        "admin_only": False,
    },
    {
        "id": "docs:import_server",
        "group": "knowledge_docs",
        "label": "Import Server Docs / Nhập tài liệu từ máy chủ",
        "description": (
            "Browse vetted workspace roots, scan docs, run auto-classification, "
            "and import selected files into Document Hub. / "
            "Duyệt thư mục workspace an toàn, quét tài liệu, tự động phân loại "
            "và nhập tệp đã chọn vào Document Hub."
        ),
        "admin_only": False,
    },
    {
        "id": "docs:manage_folders",
        "group": "knowledge_docs",
        "label": "Manage Document Folders / Quản lý cây thư mục tài liệu",
        "description": (
            "Create custom virtual folders, scaffold the 11 standard SDLC/ODC folders "
            "(virtual and optional physical), and remove empty virtual folders. / "
            "Tạo thư mục ảo tùy chỉnh, khởi tạo 11 thư mục SDLC/ODC chuẩn "
            "(ảo và vật lý tùy chọn) và xóa thư mục ảo rỗng."
        ),
        "admin_only": False,
    },
    # 2. download_export
    {
        "id": "export:download",
        "group": "download_export",
        "label": "Download Documents & Exports / Tải xuống & xuất tệp",
        "description": "Download original source documents, KB exports, and attachments.",
        "admin_only": False,
    },
    {
        "id": "rtm:export",
        "group": "download_export",
        "label": "Export RTM / Xuất ma trận RTM",
        "description": "Export Requirements Traceability Matrix reports.",
        "admin_only": False,
    },
    # 3. pm_ba_qc
    {
        "id": "req:write",
        "group": "pm_ba_qc",
        "label": "Write Requirements / Quản lý yêu cầu",
        "description": "Create and update BA requirements and requirement links.",
        "admin_only": False,
    },
    {
        "id": "copilot:publish",
        "group": "pm_ba_qc",
        "label": "Publish Copilot Specs / Xuất bản từ Copilot",
        "description": "Publish synthesized Copilot outputs into formal project artifacts.",
        "admin_only": False,
    },
    {
        "id": "qa:run",
        "group": "pm_ba_qc",
        "label": "Run QA Checks / Chạy kiểm thử QA",
        "description": "Execute general QA verification workflows.",
        "admin_only": False,
    },
    {
        "id": "qa:etl",
        "group": "pm_ba_qc",
        "label": "Run ETL QA / Kiểm thử ETL",
        "description": "Execute ETL validation and data sanity checks.",
        "admin_only": False,
    },
    {
        "id": "qa:oracle",
        "group": "pm_ba_qc",
        "label": "Run Oracle QA / Kiểm thử đối chiếu Oracle",
        "description": "Execute QA oracle and expected-output verification.",
        "admin_only": False,
    },
    {
        "id": "qa:rca",
        "group": "pm_ba_qc",
        "label": "Run RCA Analysis / Phân tích nguyên nhân gốc RCA",
        "description": "Create and manage root-cause analysis incidents.",
        "admin_only": False,
    },
    {
        "id": "uat:write",
        "group": "pm_ba_qc",
        "label": "Write UAT Executions / Quản lý thực thi UAT",
        "description": "Create UAT cycles and record test execution results.",
        "admin_only": False,
    },
    {
        "id": "uat:signoff",
        "group": "pm_ba_qc",
        "label": "UAT Signoff / Ký duyệt UAT",
        "description": "Sign off internal UAT cycles and acceptance gates.",
        "admin_only": False,
    },
    {
        "id": "uat:client_signoff",
        "group": "pm_ba_qc",
        "label": "Client UAT Signoff / Khách hàng ký duyệt UAT",
        "description": "Record client-side UAT acceptance inside the portal.",
        "admin_only": False,
    },
    {
        "id": "release:gate",
        "group": "pm_ba_qc",
        "label": "Release Gate / Cổng kiểm soát phát hành",
        "description": "Evaluate and execute release readiness gates.",
        "admin_only": False,
    },
    {
        "id": "release:waive",
        "group": "pm_ba_qc",
        "label": "Release Waiver / Phê duyệt ngoại lệ phát hành",
        "description": "Grant waivers for non-blocking release gate findings.",
        "admin_only": False,
    },
    {
        "id": "adr:approve",
        "group": "pm_ba_qc",
        "label": "Approve ADR / Phê duyệt kiến trúc ADR",
        "description": "Approve Architecture Decision Records.",
        "admin_only": False,
    },
    {
        "id": "contract:approve",
        "group": "pm_ba_qc",
        "label": "Approve Contracts / Phê duyệt API contract",
        "description": "Approve cross-source interface and API contracts.",
        "admin_only": False,
    },
    {
        "id": "learning:approve",
        "group": "pm_ba_qc",
        "label": "Approve Learned Rules / Phê duyệt quy tắc học máy",
        "description": "Approve candidate learned rules for team reuse.",
        "admin_only": False,
    },
    {
        "id": "learning:submit_feedback",
        "group": "pm_ba_qc",
        "label": "Submit Feedback / Gửi phản hồi chất lượng AI",
        "description": "Submit feedback votes on AI answers and rules.",
        "admin_only": False,
    },
    {
        "id": "tracker:sync",
        "group": "pm_ba_qc",
        "label": "Sync Issue Trackers / Đồng bộ issue tracker",
        "description": "Pull and synchronize external tracker state into the project.",
        "admin_only": False,
    },
    {
        "id": "tracker:push",
        "group": "pm_ba_qc",
        "label": "Push to Trackers / Đẩy issue sang tracker",
        "description": "Push QA defects and updates to configured issue trackers.",
        "admin_only": False,
    },
    # 4. code_mcp
    {
        "id": "code:sync",
        "group": "code_mcp",
        "label": "Code Sync / Đồng bộ mã nguồn",
        "description": "Trigger source code indexing and graph synchronization.",
        "admin_only": False,
    },
    {
        "id": "kb:build",
        "group": "code_mcp",
        "label": "Build Knowledge Base / Xây dựng cơ sở tri thức",
        "description": "Build and rebuild knowledge base indexes and embeddings.",
        "admin_only": False,
    },
    {
        "id": "graph:build",
        "group": "code_mcp",
        "label": "Browse Server & Build CodeGraph / Duyệt thư mục Server & Build CodeGraph",
        "description": (
            "Browse server workspace roots, run dry-run previews, and start/cancel async "
            "CodeGraph build jobs directly in the UI. / "
            "Duyệt thư mục Server & Build CodeGraph trực tiếp trên UI."
        ),
        "admin_only": False,
    },
    # 5. llm_gateway
    {
        "id": "copilot:ask",
        "group": "llm_gateway",
        "label": "Ask Copilot / Hỏi đáp Copilot",
        "description": "Query Project-Brain Copilot and authorized RAG endpoints.",
        "admin_only": False,
    },
    {
        "id": "gateway:admin",
        "group": "llm_gateway",
        "label": "Gateway Admin / Quản trị LLM Gateway",
        "description": "Manage upstreams, model aliases, project policies, DLP, and gateway settings.",
        "admin_only": True,
    },
    # 6. team_iam
    {
        "id": "iam:admin",
        "group": "team_iam",
        "label": "IAM Admin / Quản trị phân quyền toàn cục",
        "description": "Full account, role catalog, and permission override administration.",
        "admin_only": True,
    },
    {
        "id": "iam:manage_team",
        "group": "team_iam",
        "label": "Manage Team / Quản lý thành viên dự án",
        "description": "Provision and manage delegated team members within assigned projects.",
        "admin_only": True,
    },
    {
        "id": "iam:read",
        "group": "team_iam",
        "label": "Read IAM Matrix / Xem ma trận phân quyền",
        "description": "Inspect read-only access matrix and account metadata.",
        "admin_only": True,
    },
    {
        "id": "portal:only",
        "group": "team_iam",
        "label": "Client Portal Isolation / Cô lập cổng khách hàng",
        "description": "Restricts legacy client accounts strictly to /app/portal.",
        "admin_only": True,
    },
    # 7. audit_security
    {
        "id": "audit:read_global",
        "group": "audit_security",
        "label": "Global Audit Logs / Xem kiểm toán toàn hệ thống",
        "description": "Read gateway and IAM audit logs across all projects.",
        "admin_only": True,
    },
    {
        "id": "audit:read",
        "group": "audit_security",
        "label": "Read Audit Logs / Xem nhật ký kiểm toán",
        "description": "Read compliance and gateway audit logs.",
        "admin_only": True,
    },
    {
        "id": "audit:read_project",
        "group": "audit_security",
        "label": "Project Audit Logs / Xem kiểm toán dự án",
        "description": "Read gateway audit logs scoped strictly to assigned projects.",
        "admin_only": True,
    },
    {
        "id": "dlp:read",
        "group": "audit_security",
        "label": "Read DLP Alerts / Xem cảnh báo DLP",
        "description": "Read DLP findings and blocked prompt records.",
        "admin_only": True,
    },
    {
        "id": "dlp:read_project",
        "group": "audit_security",
        "label": "Project DLP Alerts / Xem cảnh báo DLP dự án",
        "description": "Read DLP alerts scoped strictly to assigned projects.",
        "admin_only": True,
    },
    {
        "id": "usage:read",
        "group": "audit_security",
        "label": "Read Usage Metrics / Xem thống kê token",
        "description": "Read token and request usage reports.",
        "admin_only": True,
    },
    {
        "id": "usage:read_project",
        "group": "audit_security",
        "label": "Project Usage Metrics / Xem thống kê token dự án",
        "description": "Read token and request usage scoped strictly to assigned projects.",
        "admin_only": True,
    },
    # 8. workflow_automation
    {
        "id": "workflow:design",
        "group": "workflow_automation",
        "label": "Design Workflows / Thiết kế quy trình tự động",
        "description": (
            "Create, edit, clone, and publish workflow definitions and templates within "
            "assigned projects. / Tạo, sửa, nhân bản và xuất bản quy trình tự động trong "
            "dự án được phân công."
        ),
        "admin_only": False,
    },
    {
        "id": "workflow:run",
        "group": "workflow_automation",
        "label": "Run Workflows / Thực thi quy trình tự động",
        "description": (
            "Trigger workflow runs, inspect live logs/screenshots, and cancel runs within "
            "assigned projects. / Kích hoạt chạy quy trình, xem nhật ký/ảnh chụp và hủy "
            "lượt chạy trong dự án được phân công."
        ),
        "admin_only": False,
    },
    {
        "id": "workflow:manage_clients",
        "group": "workflow_automation",
        "label": "Manage Workflow Clients / Quản lý Client Runner",
        "description": (
            "Approve, revoke, configure allowed projects and URL prefixes, and trigger "
            "Kill Switch on workflow client runners. / Phê duyệt, thu hồi, cấu hình dự án/"
            "URL cho phép và kích hoạt Kill Switch trên Windows Client Runner."
        ),
        "admin_only": True,
    },
    {
        "id": "workflow:approve_high_risk",
        "group": "workflow_automation",
        "label": "Approve High-Risk Steps / Phê duyệt bước rủi ro cao",
        "description": (
            "Approve or reject workflow steps marked with risk_level='high' at approval "
            "gates. / Phê duyệt hoặc từ chối các bước quy trình có mức rủi ro cao tại cổng duyệt."
        ),
        "admin_only": True,
    },
)

ALL_PERMISSION_IDS: FrozenSet[str] = frozenset(item["id"] for item in PERMISSION_CATALOG)
ADMIN_ONLY_PERMISSION_IDS: FrozenSet[str] = frozenset(
    item["id"] for item in PERMISSION_CATALOG if item.get("admin_only")
)
_GROUP_IDS: FrozenSet[str] = frozenset(g["id"] for g in PERMISSION_GROUPS)
_SYSTEM_MIN_TIER_RANK: Dict[str, int] = {
    name: preset.min_tier_rank for name, preset in ODC_ROLE_PRESETS.items()
}

MCP_TOOL_GROUPS: Tuple[Dict[str, str], ...] = (
    {
        "id": "codegraph_read",
        "label": "CodeGraph & Topology Read / Đọc đồ thị mã nguồn & liên nguồn",
        "description": "Read-only CodeGraph, Graphify, hybrid search, diffs, topology, and impact tracing.",
    },
    {
        "id": "codegraph_write",
        "label": "CodeGraph & Hub Write / Đồng bộ đồ thị mã nguồn & Hub",
        "description": "Sync AST/code graphs, register/link sources, promote branches, and bootstrap hubs.",
    },
    {
        "id": "documents_rag",
        "label": "Documents & RAG Hub / Tài liệu phiên bản & RAG",
        "description": "Discover, inspect, diff, upload, ingest, bind, generate, and roll back versioned docs.",
    },
    {
        "id": "memory_learning",
        "label": "Memory & Self-Learning / Bộ nhớ ngữ cảnh & Học máy M8",
        "description": "Query, store, reinforce, delete memories, query learned rules, and attribute feedback.",
    },
    {
        "id": "ba_pm_governance",
        "label": "BA / PM Governance / Quản trị yêu cầu, UAT & Phát hành",
        "description": "Read Requirements Traceability Matrix (RTM), release readiness, and UAT status.",
    },
    {
        "id": "qa_testing",
        "label": "QA & Testing Layer 1 (v3) / Kiểm thử QA, Evidence & RCA",
        "description": "ETL ingest, script cache, artifact indexing, evidence queries, DAG planning, oracle, and RCA.",
    },
    {
        "id": "system_admin",
        "label": "System & MCP Administration / Quản trị hệ thống, Plugin & MCP",
        "description": "Hardware status, plugins, agent setup playbook, connectors, and MCP configuration.",
    },
)

MCP_TOOL_CATALOG: Tuple[Dict[str, Any], ...] = (
    # 1. codegraph_read (11 read tools)
    {
        "id": "projectbrain_query_codegraph",
        "group": "codegraph_read",
        "label": "Query CodeGraph / Truy vấn CodeGraph",
        "description": "Search classes, functions, files, variables, clients, and servers in the code graph.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_query_graphify",
        "group": "codegraph_read",
        "label": "Query Graphify / Truy vấn Graphify",
        "description": "Traverse Graphify hybrid graph: query, trace, impact, callers, callees, and communities.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_hybrid_query",
        "group": "codegraph_read",
        "label": "Hybrid KB Query / Truy vấn tri thức lai",
        "description": "3-tier hybrid query combining Graphify traversal and HSG contextual memories.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_local_graphify_diff",
        "group": "codegraph_read",
        "label": "Local Graphify Diff / So sánh Graphify cục bộ",
        "description": "Compute structural diff between local uncommitted graph and server branch overlay.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_diff_project_versions",
        "group": "codegraph_read",
        "label": "Diff Project Versions / So sánh phiên bản dự án",
        "description": "Compare codebase symbols and context memories between two project versions or branches.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_list_sources",
        "group": "codegraph_read",
        "label": "List Sources / Liệt kê sub-source",
        "description": "List all registered sub-sources for a multi-source project.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_cross_source_impact",
        "group": "codegraph_read",
        "label": "Cross-Source Impact / Phân tích ảnh hưởng liên nguồn",
        "description": "Analyze downstream/upstream blast radius across services, schemas, events, and specs.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_database_topology",
        "group": "codegraph_read",
        "label": "Database Topology / Sơ đồ cơ sở dữ liệu",
        "description": "Inspect read-only Master DB, Project DB, and Branch Schema topology and counts.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_discover_workspace_sources",
        "group": "codegraph_read",
        "label": "Discover Workspace Sources / Quét nguồn workspace",
        "description": "Read-only workspace scan to auto-detect sub-sources and shared documentation.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_trace_code_and_docs",
        "group": "codegraph_read",
        "label": "Trace Code & Docs / Truy vết mã nguồn & tài liệu",
        "description": "Trace AST symbols, linked doc chunks, tests, callers/callees, and drift status.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_kb_coverage_report",
        "group": "codegraph_read",
        "label": "KB Coverage Report / Báo cáo độ phủ tri thức",
        "description": "Repository-wide documented/inferred/undocumented ratios and API/MCP coverage metrics.",
        "access": "read",
        "admin_only": False,
    },
    # 2. codegraph_write (8 write tools)
    {
        "id": "projectbrain_sync_graphify",
        "group": "codegraph_write",
        "label": "Sync Graphify / Đồng bộ Graphify",
        "description": "Extract AST code graph via Graphify and sync to local or remote graph store.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_sync_codegraph",
        "group": "codegraph_write",
        "label": "Sync CodeGraph / Đồng bộ CodeGraph",
        "description": "Synchronize local CodeGraph nodes/edges and codebase files to ProjectBrain.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_register_source",
        "group": "codegraph_write",
        "label": "Register Source / Đăng ký sub-source",
        "description": "Register or update a sub-source under a multi-source project hub.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_link_sources",
        "group": "codegraph_write",
        "label": "Link Sources / Liên kết liên nguồn",
        "description": "Create or update typed cross-source edges (calls_api, shares_schema, depends_on).",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_auto_link_sources",
        "group": "codegraph_write",
        "label": "Auto-Link Sources / Tự động liên kết nguồn",
        "description": "Extract contract surfaces across registered sources and reconcile cross-source edges.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_promote_branch_graph",
        "group": "codegraph_write",
        "label": "Promote Branch Graph / Hợp nhất đồ thị nhánh",
        "description": "Atomically promote branch overlay graph mutations into canonical root schema.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_bootstrap_project_hub",
        "group": "codegraph_write",
        "label": "Bootstrap Project Hub / Khởi tạo Hub dự án",
        "description": "One-shot hub setup: ensure DB, discover/register sources, and sync Graphify.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_build_complete_kb",
        "group": "codegraph_write",
        "label": "Build Complete KB / Xây dựng KB đầy đủ",
        "description": "Synthesize Markdown wiki, Office exports, and HSG chunks into a complete KB.",
        "access": "write",
        "admin_only": False,
    },
    # 3. documents_rag (7 read + 7 write tools)
    {
        "id": "projectbrain_discover_documents",
        "group": "documents_rag",
        "label": "Discover Documents / Tìm kiếm tài liệu",
        "description": "Fast ACL-filtered document metadata and unit triage (EN/VI/JA TF-IDF ranking).",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_get_document_content",
        "group": "documents_rag",
        "label": "Get Document Content / Đọc nội dung tài liệu",
        "description": "Read paginated markdown content and unit breakdown for a versioned document.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_list_document_versions",
        "group": "documents_rag",
        "label": "List Document Versions / Lịch sử phiên bản tài liệu",
        "description": "List version history for a versioned document by doc_key, branch, and source.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_diff_document_versions",
        "group": "documents_rag",
        "label": "Diff Document Versions / So sánh phiên bản tài liệu",
        "description": "Compute unit-level diff across pages, sections, slides, or sheets between versions.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_doc_version_impact",
        "group": "documents_rag",
        "label": "Doc Version Impact / Tác động thay đổi tài liệu",
        "description": "Analyze blast radius of document version changes across OpenAPI and requirements.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_analyze_document_impact",
        "group": "documents_rag",
        "label": "Analyze Document Impact / Phân tích tác động tài liệu",
        "description": "Alias for doc_version_impact across requirements, OpenAPI, code, and tests.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_list_working_sets",
        "group": "documents_rag",
        "label": "List Working Sets / Danh sách Working Set",
        "description": "List accessible document working sets with ACL-filtered effective documents.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_upload_document",
        "group": "documents_rag",
        "label": "Upload Document / Tải lên tài liệu",
        "description": "Process and ingest multimodal documents (.pdf, .docx, .xlsx, .pptx, .md, images).",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_push_processed_document",
        "group": "documents_rag",
        "label": "Push Processed Document / Đẩy tài liệu đã xử lý",
        "description": "Push pre-extracted Markdown and Graphify entities with version tracking.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_ingest_docs_folder",
        "group": "documents_rag",
        "label": "Ingest Docs Folder / Nạp thư mục tài liệu",
        "description": "Ingest a local/workspace documents folder into Document Hub and Background RAG.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_bind_shared_doc",
        "group": "documents_rag",
        "label": "Bind Shared Doc / Gán tài liệu dùng chung",
        "description": "Bind a project-shared document key to '*' or a specific sub-source/version.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_generate_project_docs",
        "group": "documents_rag",
        "label": "Generate Project Docs / Tạo tài liệu dự án",
        "description": "Generate Markdown Knowledge Wiki and Office exports (.docx, .xlsx, .pptx).",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_rollback_document_version",
        "group": "documents_rag",
        "label": "Rollback Document Version / Hoàn tác phiên bản tài liệu",
        "description": "Non-destructive rollback of a document into a new version without re-OCR.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_manage_working_set",
        "group": "documents_rag",
        "label": "Manage Working Set / Quản lý Working Set",
        "description": "Create, update, activate, deactivate, or delete ACL-validated working sets.",
        "access": "write",
        "admin_only": False,
    },
    # 4. memory_learning (7 read + 5 write + 1 admin tools)
    {
        "id": "projectbrain_query",
        "group": "memory_learning",
        "label": "Query Memory / Truy vấn bộ nhớ ngữ cảnh",
        "description": "Query ProjectBrain HSG contextual memories and temporal facts.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_get",
        "group": "memory_learning",
        "label": "Get Memory / Đọc một mục bộ nhớ",
        "description": "Fetch a single contextual memory entry by ID.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_list",
        "group": "memory_learning",
        "label": "List Memories / Liệt kê bộ nhớ gần đây",
        "description": "List recent contextual memories visible to the caller.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_stats",
        "group": "memory_learning",
        "label": "Memory Stats / Thống kê bộ nhớ",
        "description": "Retrieve cognitive memory engine statistics (count, sectors, tags).",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_store",
        "group": "memory_learning",
        "label": "Store Memory / Lưu bộ nhớ ngữ cảnh",
        "description": "Persist new content into HSG contextual memory and/or temporal facts.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_reinforce",
        "group": "memory_learning",
        "label": "Reinforce Memory / Củng cố trọng số bộ nhớ",
        "description": "Reinforce a memory entry's salience and importance by ID.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_query_learned_rules",
        "group": "memory_learning",
        "label": "Query Learned Rules / Tra cứu quy tắc đã học",
        "description": "Query approved M8 learned knowledge rules scoped to a project.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_submit_feedback",
        "group": "memory_learning",
        "label": "Submit Feedback / Gửi phản hồi học máy M8",
        "description": "Submit AI feedback or domain corrections into the M8 review queue.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_trace_feedback_attribution",
        "group": "memory_learning",
        "label": "Trace Feedback Attribution / Truy vết nguồn gốc phản hồi",
        "description": "Trace M8 contributor, approver, owner, and supersede attribution ledger.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_get_project_pitfalls",
        "group": "memory_learning",
        "label": "Get Project Pitfalls / Xem trang lưu ý & lỗi thường gặp",
        "description": "Zero-LLM read of the Living Project Pitfalls & Lessons page (M8 v2) with project scope and portal isolation.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_report_mistake",
        "group": "memory_learning",
        "label": "Report Mistake / Báo cáo lỗi hoặc phát hiện M8 v2",
        "description": "Report a structured mistake, test/review/security finding, or contradiction into the M8 v2 self-learning pipeline.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_delete",
        "group": "memory_learning",
        "label": "Delete Memory / Xóa mục bộ nhớ",
        "description": "Delete a single memory entry by ID.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_delete_all",
        "group": "memory_learning",
        "label": "Delete All Memories / Xóa toàn bộ bộ nhớ",
        "description": "Destructively delete all memories for a user (Admin only).",
        "access": "admin",
        "admin_only": True,
    },
    # 5. ba_pm_governance (4 read + 1 write tools)
    {
        "id": "projectbrain_query_rtm",
        "group": "ba_pm_governance",
        "label": "Query RTM / Truy vấn ma trận RTM",
        "description": "Query Requirements Traceability Matrix with coverage, drift, and UAT status.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_get_release_readiness",
        "group": "ba_pm_governance",
        "label": "Release Readiness / Mức sẵn sàng phát hành",
        "description": "Compute PM Release Readiness Gate score, UAT metrics, waivers, and sign-offs.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_get_uat_status",
        "group": "ba_pm_governance",
        "label": "UAT Status / Trạng thái UAT",
        "description": "Inspect UAT and regression cycle metrics, blocked rates, and sign-offs.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_trigger_workflow",
        "group": "ba_pm_governance",
        "label": "Trigger Workflow / Kích hoạt quy trình tự động",
        "description": "Trigger an active project workflow run under caller RBAC and high-risk approval gates.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_get_workflow_run",
        "group": "ba_pm_governance",
        "label": "Get Workflow Run / Xem tiến độ quy trình",
        "description": "Inspect workflow run progress, step statuses, and DLP-masked outputs within an authorized project.",
        "access": "read",
        "admin_only": False,
    },
    # 6. qa_testing (4 read + 4 write tools)
    {
        "id": "projectbrain_v3_ingest_etl",
        "group": "qa_testing",
        "label": "QA v3 Ingest ETL / Nạp dữ liệu kiểm thử ETL",
        "description": "Ingest testcases, datasheets, OpenAPI specs, or artifacts via v3 ETL plugins.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_v3_script_cache_lookup",
        "group": "qa_testing",
        "label": "QA v3 Script Cache Lookup / Tra cứu cache kịch bản",
        "description": "Look up verified UDCP script cache entries by intent, platform, and build.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_v3_script_cache_store",
        "group": "qa_testing",
        "label": "QA v3 Script Cache Store / Lưu cache kịch bản",
        "description": "Store or update a verified UDCP script cache entry.",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_v3_index_artifact",
        "group": "qa_testing",
        "label": "QA v3 Index Artifact / Đánh chỉ mục bằng chứng QA",
        "description": "Index synchronized telemetry or evidence artifacts (HAR, PCAP, logs, video).",
        "access": "write",
        "admin_only": False,
    },
    {
        "id": "projectbrain_v3_query_evidence_window",
        "group": "qa_testing",
        "label": "QA v3 Query Evidence / Truy vấn cửa sổ bằng chứng",
        "description": "Query multimodal telemetry evidence around an NTP timestamp window.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_v3_plan_test_dag",
        "group": "qa_testing",
        "label": "QA v3 Plan Test DAG / Lập kế hoạch kiểm thử DAG",
        "description": "Plan impact-driven topological test execution DAG with precondition injection.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_v3_oracle_context",
        "group": "qa_testing",
        "label": "QA v3 Oracle Context / Đối chiếu Oracle QA",
        "description": "Evaluate telemetry against SRS acceptance criteria and expected error rules.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_v3_rca_triage",
        "group": "qa_testing",
        "label": "QA v3 RCA Triage / Phân loại nguyên nhân gốc RCA",
        "description": "Normalize stacktraces/logs, deduplicate RCA incidents, and classify fault domain.",
        "access": "write",
        "admin_only": False,
    },
    # 7. system_admin (3 read + 4 admin tools)
    {
        "id": "projectbrain_hardware_status",
        "group": "system_admin",
        "label": "Hardware Status / Trạng thái phần cứng",
        "description": "Inspect CUDA/MPS/CPU, OCR engines, Graphify compute backend, and local runtime.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_list_plugins",
        "group": "system_admin",
        "label": "List Plugins / Liệt kê plugin v3",
        "description": "List registered ProjectBrain v3.0 microkernel plugins and health status.",
        "access": "read",
        "admin_only": False,
    },
    {
        "id": "projectbrain_toggle_plugin",
        "group": "system_admin",
        "label": "Toggle Plugin / Bật tắt plugin v3",
        "description": "Enable, disable, or reconfigure a ProjectBrain v3.0 plugin (Admin only).",
        "access": "admin",
        "admin_only": True,
    },
    {
        "id": "projectbrain_ingest",
        "group": "system_admin",
        "label": "External Connector Ingest / Nạp từ kết nối ngoài",
        "description": "Ingest data from external connectors (GitHub, Notion, Drive, Web) (Admin only).",
        "access": "admin",
        "admin_only": True,
    },
    {
        "id": "projectbrain_register_mcp",
        "group": "system_admin",
        "label": "Register MCP Server / Đăng ký MCP vào Desktop",
        "description": "Register or update the ProjectBrain MCP server in desktop config (Admin only).",
        "access": "admin",
        "admin_only": True,
    },
    {
        "id": "projectbrain_register_external_mcp",
        "group": "system_admin",
        "label": "Register External MCP / Đăng ký MCP ngoài",
        "description": "Register or update an external/backup MCP server in desktop config (Admin only).",
        "access": "admin",
        "admin_only": True,
    },
    {
        "id": "projectbrain_get_agent_setup_playbook",
        "group": "system_admin",
        "label": "Agent Setup Playbook / Hướng dẫn cấu hình Agent",
        "description": "Return a copy-paste MCP sequence and agent rules playbook for IDE clients.",
        "access": "read",
        "admin_only": False,
    },
)

ALL_MCP_TOOL_IDS: FrozenSet[str] = frozenset(item["id"] for item in MCP_TOOL_CATALOG)
ADMIN_ONLY_MCP_TOOL_IDS: FrozenSet[str] = frozenset(
    item["id"] for item in MCP_TOOL_CATALOG if item.get("admin_only")
)
_MCP_TOOL_ORDER: Dict[str, int] = {
    item["id"]: idx for idx, item in enumerate(MCP_TOOL_CATALOG)
}


# ---------------------------------------------------------------------------
# Internal Helpers
# ---------------------------------------------------------------------------


def _ensure_schema_if_outside_txn() -> None:
    if int(getattr(_txn_state, "depth", 0) or 0) <= 0:
        ensure_gateway_schema()


def _safe_json_list(raw: Any) -> List[str]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()]
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except (TypeError, ValueError):
        return []
    return []


def _parse_project_set(raw: Any) -> Set[str]:
    if not raw:
        return set()
    if isinstance(raw, (list, tuple, set)):
        return {str(p).strip() for p in raw if isinstance(p, str) and p.strip()}
    return {item.strip() for item in str(raw).split(",") if item.strip()}


def _load_seed_roles() -> List[Dict[str, Any]]:
    raw_text = _SEED_FILE_PATH.read_text(encoding="utf-8")
    payload = json.loads(raw_text)
    roles = payload.get("roles") if isinstance(payload, dict) else payload
    if not isinstance(roles, list) or not roles:
        raise RuntimeError(f"Invalid default role seed file: {_SEED_FILE_PATH}")
    return roles


def _default_tier_rank(role_id: str, base_role: str) -> int:
    if role_id in _SYSTEM_MIN_TIER_RANK:
        return int(_SYSTEM_MIN_TIER_RANK[role_id])
    if base_role == "admin":
        return 5
    if base_role == "collaborator":
        return 2
    return 1


def _auth_persona_for_role(role_id: str, base_role: str) -> str:
    rid = (role_id or "").strip().lower()
    if rid in _KNOWN_AUTH_PERSONAS:
        return rid
    base = (base_role or "reader").strip().lower()
    if base == "admin":
        return "admin"
    if base == "collaborator":
        return "developer"
    # Avoid falling back to "client" because auth.py forces portal:only on client.
    return "trainee"


def _format_role_row(row: Dict[str, Any]) -> Dict[str, Any]:
    role_id = str(row.get("role_id") or "").strip().lower()
    base_role = str(row.get("base_role") or "collaborator").strip().lower()
    creatable_by_pm = bool(row.get("creatable_by_pm"))
    caps = list(dict.fromkeys(_safe_json_list(row.get("capabilities_json"))))
    allowed_tools_str = str(row.get("allowed_tools") or "*").strip() or "*"
    if role_id == "auditor":
        allowed_tools_str = "__none__"
    return {
        "role_id": role_id,
        "role_preset": role_id,
        "display_name": str(row.get("display_name") or role_id),
        "description": str(row.get("description") or ""),
        "base_role": base_role,
        "is_system": bool(row.get("is_system")),
        "creatable_by_pm": creatable_by_pm,
        "creatable_by": ["admin", "pm"] if creatable_by_pm else ["admin"],
        "capabilities": caps,
        "default_route": str(row.get("default_route") or "/app/overview"),
        "allowed_tools": allowed_tools_str,
        "mcp_tools": parse_mcp_tools(allowed_tools_str),
        "llm_enabled": bool(row.get("llm_enabled")),
        "default_rpm_limit": row.get("default_rpm_limit"),
        "default_tpm_limit": row.get("default_tpm_limit"),
        "default_daily_token_limit": row.get("default_daily_token_limit"),
        "default_max_concurrent": row.get("default_max_concurrent"),
        "default_max_queued": row.get("default_max_queued"),
        "default_min_interval_ms": row.get("default_min_interval_ms"),
        "sort_order": int(row.get("sort_order") if row.get("sort_order") is not None else 100),
        "min_tier_rank": _default_tier_rank(role_id, base_role),
        "updated_by": row.get("updated_by"),
        "updated_at": int(row.get("updated_at") or 0),
    }


def _validate_role_id(role_id: Any, *, allow_existing_system: bool = False) -> str:
    if not isinstance(role_id, str):
        raise PolicyViolation(400, "invalid_role_id", "role_id must be a string.")
    cleaned = role_id.strip().lower()
    if not _ROLE_ID_RE.fullmatch(cleaned):
        raise PolicyViolation(
            400,
            "invalid_role_id",
            "role_id must match ^[a-z][a-z0-9_-]{1,31}$.",
        )
    if not allow_existing_system and cleaned in _RESERVED_ROLE_IDS:
        raise PolicyViolation(
            400,
            "invalid_role_id",
            f"role_id '{cleaned}' is reserved for legacy portal accounts.",
        )
    return cleaned


def _validate_text(
    value: Any, field_name: str, *, min_len: int = 1, max_len: int = 128
) -> str:
    if not isinstance(value, str):
        raise PolicyViolation(400, "invalid_role_field", f"Field '{field_name}' must be a string.")
    cleaned = value.strip()
    if len(cleaned) < min_len or len(cleaned) > max_len or _CONTROL_CHAR_RE.search(cleaned):
        raise PolicyViolation(
            400,
            "invalid_role_field",
            f"Field '{field_name}' must be {min_len}-{max_len} printable characters.",
        )
    return cleaned


def _validate_default_route(route: Any) -> str:
    cleaned = _validate_text(route, "default_route", min_len=1, max_len=256)
    if not cleaned.startswith("/") or cleaned.startswith("//"):
        raise PolicyViolation(
            400,
            "invalid_role_field",
            "Field 'default_route' must be an internal path starting with '/'.",
        )
    return cleaned


def _validate_optional_int(
    value: Any, field_name: str, *, min_val: int = 0, max_val: int = _MAX_QUOTA_VALUE
) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise PolicyViolation(
            400,
            "invalid_role_field",
            f"Field '{field_name}' must be an integer between {min_val} and {max_val}, or null.",
        )
    if value < min_val or value > max_val:
        raise PolicyViolation(
            400,
            "invalid_role_field",
            f"Field '{field_name}' must be between {min_val} and {max_val}.",
        )
    return value


def _validate_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise PolicyViolation(400, "invalid_role_field", f"Field '{field_name}' must be a boolean.")
    return value


def _validate_capabilities_list(
    raw_caps: Any,
    *,
    role_id: str,
    allow_empty: bool = False,
) -> List[str]:
    if not isinstance(raw_caps, (list, tuple)):
        raise PolicyViolation(
            400,
            "invalid_capabilities",
            "capabilities must be a list of permission strings.",
        )
    cleaned: List[str] = []
    seen: Set[str] = set()
    for item in raw_caps:
        if not isinstance(item, str) or not item.strip():
            raise PolicyViolation(
                400,
                "invalid_capabilities",
                "Each capability must be a non-empty string.",
            )
        cap = item.strip()
        if cap not in ALL_PERMISSION_IDS:
            raise PolicyViolation(
                400,
                "unknown_capability",
                f"Unknown capability: '{cap}'.",
            )
        if cap == "portal:only" and role_id != "client":
            raise PolicyViolation(
                400,
                "portal_only_forbidden",
                "Capability 'portal:only' is restricted to legacy 'client' accounts.",
            )
        if cap not in seen:
            seen.add(cap)
            cleaned.append(cap)

    if not allow_empty and not cleaned:
        raise PolicyViolation(
            400,
            "empty_capabilities",
            "At least one capability must be enabled.",
        )
    return cleaned


def _validate_role_invariants(
    *,
    role_id: str,
    base_role: str,
    creatable_by_pm: bool,
    capabilities: Sequence[str],
    llm_enabled: bool,
    is_system: bool,
) -> None:
    if base_role not in _VALID_BASE_ROLES:
        raise PolicyViolation(
            400,
            "invalid_base_role",
            "base_role must be one of: reader, collaborator, admin.",
        )
    if base_role == "admin" and creatable_by_pm:
        raise PolicyViolation(
            400,
            "invalid_role_config",
            "Roles with base_role='admin' cannot be creatable_by_pm.",
        )
    if is_system and role_id in _PROTECTED_NON_PM_SYSTEM_ROLES and creatable_by_pm:
        raise PolicyViolation(
            400,
            "invalid_role_config",
            f"System role '{role_id}' cannot be marked creatable_by_pm.",
        )
    if role_id == "auditor" and llm_enabled:
        raise PolicyViolation(
            400,
            "auditor_llm_forbidden",
            "Auditor role cannot enable LLM access.",
        )

    cap_set = set(capabilities)
    if creatable_by_pm:
        admin_caps = sorted(cap_set.intersection(ADMIN_ONLY_PERMISSION_IDS))
        if admin_caps:
            raise PolicyViolation(
                400,
                "invalid_role_config",
                f"PM-assignable roles cannot contain admin-only capabilities: {', '.join(admin_caps)}.",
            )
    if role_id == "admin" and is_system:
        if base_role != "admin":
            raise PolicyViolation(
                400,
                "admin_lockout_prevented",
                "System 'admin' role must keep base_role='admin'.",
            )
        missing = [c for c in _ADMIN_LOCKOUT_CAPABILITIES if c not in cap_set]
        if missing:
            raise PolicyViolation(
                400,
                "admin_lockout_prevented",
                f"System 'admin' role cannot lose required capabilities: {', '.join(missing)}.",
            )
    if base_role != "admin":
        forbidden_for_base = sorted(
            cap for cap in cap_set if cap in ("iam:admin", "gateway:admin")
        )
        if forbidden_for_base:
            raise PolicyViolation(
                400,
                "base_role_boundary_violation",
                f"Capabilities {', '.join(forbidden_for_base)} require base_role='admin'.",
            )
        if role_id != "auditor" and "audit:read_global" in cap_set:
            raise PolicyViolation(
                400,
                "base_role_boundary_violation",
                "Capability 'audit:read_global' requires base_role='admin' or the 'auditor' role.",
            )


def _is_role_pm_assignable_dict(role: Optional[Dict[str, Any]]) -> bool:
    if role is None:
        return False
    role_id = str(role.get("role_id") or "").strip().lower()
    if role_id in _PROTECTED_NON_PM_SYSTEM_ROLES or role_id in _RESERVED_ROLE_IDS:
        return False
    if not bool(role.get("creatable_by_pm")):
        return False
    if str(role.get("base_role") or "").strip().lower() == "admin":
        return False
    caps = set(role.get("capabilities") or ())
    if caps.intersection(ADMIN_ONLY_PERMISSION_IDS):
        return False
    return True


def _count_other_active_admins(exclude_username: str) -> int:
    row = fetchone(
        """
        SELECT COUNT(*) AS cnt
        FROM mcp_accounts
        WHERE role = 'admin'
          AND COALESCE(NULLIF(status, ''), 'active') = 'active'
          AND username != ?
        """,
        (exclude_username,),
    )
    return int((row or {}).get("cnt") or 0)


def _resolve_account_role_preset(
    acct: Dict[str, Any], profile: Optional[Dict[str, Any]]
) -> str:
    raw = (acct.get("role_preset") or "").strip().lower()
    if raw:
        return raw
    if profile and profile.get("primary_persona"):
        cand = str(profile["primary_persona"]).strip().lower()
        if cand:
            return cand
    base_role = (acct.get("role") or "reader").strip().lower()
    if base_role == "admin":
        return "admin"
    if base_role == "reader":
        return "client"
    return "developer"


def _format_llm_policy(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    raw_models = row.get("allowed_models_json")
    return {
        "llm_enabled": bool(row.get("llm_enabled")),
        "allowed_models": None if raw_models is None else _safe_json_list(raw_models),
        "rpm_limit": row.get("rpm_limit"),
        "tpm_limit": row.get("tpm_limit"),
        "daily_token_limit": row.get("daily_token_limit"),
        "max_concurrent_requests": row.get("max_concurrent_requests"),
        "max_queued_requests": row.get("max_queued_requests"),
        "min_request_interval_ms": row.get("min_request_interval_ms"),
        "notes": row.get("notes"),
        "updated_by": row.get("updated_by"),
        "updated_at": row.get("updated_at"),
    }


def _client_role_spec() -> Dict[str, Any]:
    from ..server.routes.auth import PERSONA_CAPABILITIES, PERSONA_DEFAULT_ROUTES

    return {
        "role_id": "client",
        "role_preset": "client",
        "display_name": "Portal Client / Khách hàng cổng thông tin",
        "description": "Legacy isolated client account restricted to /app/portal.",
        "base_role": "reader",
        "is_system": True,
        "creatable_by_pm": False,
        "creatable_by": ["admin"],
        "capabilities": list(PERSONA_CAPABILITIES.get("client", ("portal:only",))),
        "default_route": PERSONA_DEFAULT_ROUTES.get("client", "/app/portal"),
        "allowed_tools": "__none__",
        "mcp_tools": [],
        "llm_enabled": False,
        "min_tier_rank": 0,
    }


# ---------------------------------------------------------------------------
# MCP Tool Catalog & Validation Helpers
# ---------------------------------------------------------------------------


def parse_mcp_tools(raw: Any) -> List[str]:
    """Normalize an ``allowed_tools`` string or tool list into a deduplicated list.

    Returns ``["*"]`` for wildcard access, ``[]`` for ``__none__`` / empty,
    or an ordered list of distinct tool IDs.
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        if not text or text == "__none__":
            return []
        if text == "*":
            return ["*"]
        items = [part.strip() for part in text.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = [str(part).strip() for part in raw if isinstance(part, str) and part.strip()]
    else:
        return []

    if "*" in items:
        return ["*"]
    out: List[str] = []
    seen: Set[str] = set()
    for item in items:
        if item == "__none__":
            continue
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def format_mcp_tools(tools: Any) -> str:
    """Serialize a tool list or raw string into canonical ``allowed_tools`` CSV."""
    parsed = parse_mcp_tools(tools)
    if not parsed:
        return "__none__"
    if parsed == ["*"]:
        return "*"
    return ",".join(parsed)


def validate_mcp_tools(
    tools: Any,
    *,
    actor_is_admin: bool = True,
    allow_wildcard: bool = True,
    role_id: Optional[str] = None,
) -> List[str]:
    """Validate MCP tool IDs against ``MCP_TOOL_CATALOG`` and caller privileges.

    - Unknown tool names raise ``PolicyViolation(400, "unknown_mcp_tool", ...)``.
    - Wildcard ``"*"`` or ``admin_only`` tools from non-admin callers raise
      ``PolicyViolation(403, "role_escalation_denied", ...)``.
    - ``role_id == "auditor"`` is always locked to ``[]`` (``"__none__"``).
    """
    if role_id and role_id.strip().lower() == "auditor":
        return []

    if tools is None:
        return []
    if isinstance(tools, str):
        if len(tools) > _MAX_ALLOWED_TOOLS_LEN or _CONTROL_CHAR_RE.search(tools):
            raise PolicyViolation(
                400,
                "invalid_mcp_tools",
                f"allowed_tools must be <= {_MAX_ALLOWED_TOOLS_LEN} printable characters.",
            )
        parsed = parse_mcp_tools(tools)
    elif isinstance(tools, (list, tuple)):
        cleaned: List[str] = []
        seen: Set[str] = set()
        for entry in tools:
            if not isinstance(entry, str) or not entry.strip():
                raise PolicyViolation(
                    400,
                    "invalid_mcp_tools",
                    "Each MCP tool entry must be a non-empty string.",
                )
            item = entry.strip()
            if _CONTROL_CHAR_RE.search(item):
                raise PolicyViolation(
                    400,
                    "invalid_mcp_tools",
                    "MCP tool names cannot contain control characters.",
                )
            if item == "__none__":
                continue
            if item not in seen:
                seen.add(item)
                cleaned.append(item)
        parsed = ["*"] if "*" in seen else cleaned
    else:
        raise PolicyViolation(
            400,
            "invalid_mcp_tools",
            "MCP tools must be a list of tool names or a comma-separated string.",
        )

    if parsed == ["*"]:
        if not actor_is_admin or not allow_wildcard:
            raise PolicyViolation(
                403,
                "role_escalation_denied",
                "Non-admin callers cannot assign wildcard '*' MCP tools.",
            )
        return ["*"]

    for tool_id in parsed:
        if tool_id not in ALL_MCP_TOOL_IDS:
            raise PolicyViolation(
                400,
                "unknown_mcp_tool",
                f"Unknown MCP tool: '{tool_id}'.",
            )
        if not actor_is_admin and tool_id in ADMIN_ONLY_MCP_TOOL_IDS:
            raise PolicyViolation(
                403,
                "role_escalation_denied",
                f"Non-admin callers cannot assign admin-only MCP tool: '{tool_id}'.",
            )

    formatted_len = len(",".join(parsed))
    if formatted_len > _MAX_ALLOWED_TOOLS_LEN:
        raise PolicyViolation(
            400,
            "invalid_mcp_tools",
            f"Serialized allowed_tools exceeds {_MAX_ALLOWED_TOOLS_LEN} characters.",
        )
    return parsed


def _resolve_role_allowed_tools_payload(
    payload: Dict[str, Any],
    *,
    role_id: str,
    default_value: str,
) -> str:
    if role_id == "auditor":
        return "__none__"
    if "mcp_tools" in payload and payload["mcp_tools"] is not None:
        validated = validate_mcp_tools(
            payload["mcp_tools"], actor_is_admin=True, role_id=role_id
        )
        return format_mcp_tools(validated)
    if "allowed_tools" in payload and payload["allowed_tools"] is not None:
        raw_str = payload["allowed_tools"]
        if not isinstance(raw_str, str):
            raise PolicyViolation(
                400,
                "invalid_role_field",
                "Field 'allowed_tools' must be a string.",
            )
        validated = validate_mcp_tools(
            raw_str, actor_is_admin=True, role_id=role_id
        )
        return format_mcp_tools(validated)
    return default_value


def _diff_mcp_tools(default_raw: str, effective_raw: str) -> Tuple[List[str], List[str]]:
    """Return ``(added_tools, removed_tools)`` comparing effective vs role default."""
    d_norm = (default_raw or "__none__").strip() or "__none__"
    e_norm = (effective_raw or "__none__").strip() or "__none__"
    if d_norm == e_norm:
        return [], []
    if d_norm == "*":
        eff_set = set(parse_mcp_tools(e_norm))
        removed = [t["id"] for t in MCP_TOOL_CATALOG if t["id"] not in eff_set]
        return [], removed
    if e_norm == "*":
        def_set = set(parse_mcp_tools(d_norm))
        added = [t["id"] for t in MCP_TOOL_CATALOG if t["id"] not in def_set]
        return added, []
    def_list = parse_mcp_tools(d_norm)
    eff_list = parse_mcp_tools(e_norm)
    def_set = set(def_list)
    eff_set = set(eff_list)
    added = [t for t in eff_list if t not in def_set]
    removed = [t for t in def_list if t not in eff_set]
    return added, removed


def get_mcp_tool_catalog(*, exclude_admin_only: bool = False) -> List[Dict[str, Any]]:
    """Return canonical MCP tool catalog (optionally omitting admin-only tools)."""
    return [
        dict(entry)
        for entry in MCP_TOOL_CATALOG
        if not (exclude_admin_only and entry.get("admin_only"))
    ]


def get_mcp_tool_groups(*, exclude_admin_only: bool = False) -> List[Dict[str, Any]]:
    """Return ordered MCP functional groups with nested ``tools`` arrays."""
    tools = get_mcp_tool_catalog(exclude_admin_only=exclude_admin_only)
    grouped: Dict[str, List[Dict[str, Any]]] = {g["id"]: [] for g in MCP_TOOL_GROUPS}
    for tool in tools:
        gid = tool["group"]
        if gid in grouped:
            grouped[gid].append(tool)
    out: List[Dict[str, Any]] = []
    for grp in MCP_TOOL_GROUPS:
        g_tools = grouped[grp["id"]]
        if exclude_admin_only and not g_tools:
            continue
        out.append({**grp, "tools": g_tools})
    return out


# ---------------------------------------------------------------------------
# Public Catalog APIs
# ---------------------------------------------------------------------------


def get_permission_catalog(*, exclude_admin_only: bool = False) -> List[Dict[str, Any]]:
    """Return canonical granular permissions list (optionally omitting admin-only entries)."""
    items = [
        dict(entry)
        for entry in PERMISSION_CATALOG
        if not (exclude_admin_only and entry.get("admin_only"))
    ]
    return items


def get_permission_groups(*, exclude_admin_only: bool = False) -> List[Dict[str, Any]]:
    """Return ordered domain groups with nested permission arrays."""
    perms = get_permission_catalog(exclude_admin_only=exclude_admin_only)
    grouped: Dict[str, List[Dict[str, Any]]] = {g["id"]: [] for g in PERMISSION_GROUPS}
    for perm in perms:
        gid = perm["group"]
        if gid in grouped:
            grouped[gid].append(perm)
    out: List[Dict[str, Any]] = []
    for grp in PERMISSION_GROUPS:
        g_perms = grouped[grp["id"]]
        if exclude_admin_only and not g_perms:
            continue
        out.append({**grp, "permissions": g_perms})
    return out


def _upgrade_untouched_seed_allowed_tools(
    seed_roles: Sequence[Dict[str, Any]], *, now: int
) -> int:
    """One-time upgrade of untouched system seed rows from legacy ``'*'``/old trainee list."""
    upgraded = 0
    for entry in seed_roles:
        role_id = str(entry.get("role_id") or "").strip().lower()
        legacy_values = _LEGACY_SEED_UPGRADE_ROLES.get(role_id)
        if not legacy_values:
            continue
        target_tools = str(entry.get("allowed_tools") or "").strip()
        if not target_tools or target_tools in legacy_values:
            continue
        placeholders = ",".join("?" for _ in legacy_values)
        upgraded += execute_rowcount(
            f"""
            UPDATE role_definitions
            SET allowed_tools = ?, updated_at = ?
            WHERE role_id = ?
              AND is_system = 1
              AND (updated_by IS NULL OR updated_by = 'system_seed')
              AND allowed_tools IN ({placeholders})
            """,
            (target_tools, now, role_id, *legacy_values),
        )
    return int(upgraded)


def _upgrade_untouched_seed_mcp_tools(
    seed_roles: Sequence[Dict[str, Any]], *, now: int
) -> int:
    """Idempotently grant newly seeded MCP tools to untouched system seed rows."""
    upgraded = 0
    for entry in seed_roles:
        role_id = str(entry.get("role_id") or "").strip().lower()
        seed_tools = set(parse_mcp_tools(entry.get("allowed_tools")))
        target_tools = [
            tool_id
            for tool_id, allowed_roles in _SEED_MCP_TOOL_UPGRADES
            if role_id in allowed_roles and tool_id in seed_tools
        ]
        if not target_tools:
            continue
        row = fetchone(
            """
            SELECT allowed_tools
            FROM role_definitions
            WHERE role_id = ?
              AND is_system = 1
              AND (updated_by IS NULL OR updated_by = 'system_seed')
            """,
            (role_id,),
        )
        if row is None:
            continue
        raw_existing = str(row.get("allowed_tools") or "").strip()
        if raw_existing in ("", "*", "__none__"):
            continue
        existing_tools = parse_mcp_tools(raw_existing)
        missing_tools = [t for t in target_tools if t not in existing_tools]
        if not missing_tools:
            continue
        updated_tools = format_mcp_tools([*existing_tools, *missing_tools])
        upgraded += execute_rowcount(
            """
            UPDATE role_definitions
            SET allowed_tools = ?, updated_at = ?
            WHERE role_id = ?
              AND is_system = 1
              AND (updated_by IS NULL OR updated_by = 'system_seed')
            """,
            (updated_tools, now, role_id),
        )
    return int(upgraded)


def _upgrade_untouched_seed_capabilities(
    seed_roles: Sequence[Dict[str, Any]], *, now: int
) -> int:
    """Idempotently grant newly seeded capabilities to untouched system seed rows."""
    upgraded = 0
    for entry in seed_roles:
        role_id = str(entry.get("role_id") or "").strip().lower()
        seed_caps = set(_safe_json_list(entry.get("capabilities")))
        target_caps = [
            cap
            for cap, allowed_roles in _SEED_CAPABILITY_UPGRADES
            if role_id in allowed_roles and cap in seed_caps
        ]
        if not target_caps:
            continue
        row = fetchone(
            """
            SELECT capabilities_json
            FROM role_definitions
            WHERE role_id = ?
              AND is_system = 1
              AND (updated_by IS NULL OR updated_by = 'system_seed')
            """,
            (role_id,),
        )
        if row is None:
            continue
        existing_caps = list(dict.fromkeys(_safe_json_list(row.get("capabilities_json"))))
        missing_caps = [cap for cap in target_caps if cap not in existing_caps]
        if not missing_caps:
            continue
        updated_caps = [*existing_caps, *missing_caps]
        upgraded += execute_rowcount(
            """
            UPDATE role_definitions
            SET capabilities_json = ?, updated_at = ?
            WHERE role_id = ?
              AND is_system = 1
              AND (updated_by IS NULL OR updated_by = 'system_seed')
            """,
            (json.dumps(updated_caps), now, role_id),
        )
    return int(upgraded)


def seed_default_roles(
    force_reset: bool = False,
    *,
    _skip_schema_ensure: bool = False,
    actor_username: Optional[str] = None,
) -> int:
    """Seed the 10 default ODC system roles from ``default_roles_seed.json``.

    When ``force_reset=False`` (startup default), uses ``ON CONFLICT(role_id) DO NOTHING``
    so existing admin customizations are preserved across restarts, while performing a
    safe one-time upgrade of untouched seed rows (``updated_by IS NULL`` or
    ``'system_seed'``) from legacy ``'*'`` / trainee lists to tailored MCP toolsets.
    When ``force_reset=True``, resets all system roles back to seed defaults without
    affecting custom non-system roles.
    """
    if not _skip_schema_ensure:
        _ensure_schema_if_outside_txn()

    seed_roles = _load_seed_roles()
    now = int(time.time())
    updated_by = actor_username or "system_seed"
    affected = 0

    with atomic_txn():
        for entry in seed_roles:
            role_id = str(entry["role_id"]).strip().lower()
            caps = _validate_capabilities_list(entry["capabilities"], role_id=role_id)
            base_role = str(entry["base_role"]).strip().lower()
            creatable_by_pm = bool(entry.get("creatable_by_pm", False))
            llm_enabled = bool(entry.get("llm_enabled", True))
            params = (
                role_id,
                str(entry["display_name"]),
                str(entry.get("description") or ""),
                base_role,
                1 if entry.get("is_system", True) else 0,
                1 if creatable_by_pm else 0,
                json.dumps(caps),
                str(entry["default_route"]),
                str(entry.get("allowed_tools") or "*"),
                1 if llm_enabled else 0,
                entry.get("default_rpm_limit"),
                entry.get("default_tpm_limit"),
                entry.get("default_daily_token_limit"),
                entry.get("default_max_concurrent"),
                entry.get("default_max_queued"),
                entry.get("default_min_interval_ms"),
                int(entry.get("sort_order", 100)),
                updated_by,
                now,
            )
            if force_reset:
                affected += execute_rowcount(
                    """
                    INSERT INTO role_definitions (
                        role_id, display_name, description, base_role, is_system,
                        creatable_by_pm, capabilities_json, default_route, allowed_tools,
                        llm_enabled, default_rpm_limit, default_tpm_limit,
                        default_daily_token_limit, default_max_concurrent,
                        default_max_queued, default_min_interval_ms,
                        sort_order, updated_by, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (role_id) DO UPDATE SET
                        display_name = EXCLUDED.display_name,
                        description = EXCLUDED.description,
                        base_role = EXCLUDED.base_role,
                        is_system = EXCLUDED.is_system,
                        creatable_by_pm = EXCLUDED.creatable_by_pm,
                        capabilities_json = EXCLUDED.capabilities_json,
                        default_route = EXCLUDED.default_route,
                        allowed_tools = EXCLUDED.allowed_tools,
                        llm_enabled = EXCLUDED.llm_enabled,
                        default_rpm_limit = EXCLUDED.default_rpm_limit,
                        default_tpm_limit = EXCLUDED.default_tpm_limit,
                        default_daily_token_limit = EXCLUDED.default_daily_token_limit,
                        default_max_concurrent = EXCLUDED.default_max_concurrent,
                        default_max_queued = EXCLUDED.default_max_queued,
                        default_min_interval_ms = EXCLUDED.default_min_interval_ms,
                        sort_order = EXCLUDED.sort_order,
                        updated_by = EXCLUDED.updated_by,
                        updated_at = EXCLUDED.updated_at
                    """,
                    params,
                )
            else:
                affected += execute_rowcount(
                    """
                    INSERT INTO role_definitions (
                        role_id, display_name, description, base_role, is_system,
                        creatable_by_pm, capabilities_json, default_route, allowed_tools,
                        llm_enabled, default_rpm_limit, default_tpm_limit,
                        default_daily_token_limit, default_max_concurrent,
                        default_max_queued, default_min_interval_ms,
                        sort_order, updated_by, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (role_id) DO NOTHING
                    """,
                    params,
                )
        if not force_reset:
            affected += _upgrade_untouched_seed_allowed_tools(seed_roles, now=now)
            affected += _upgrade_untouched_seed_mcp_tools(seed_roles, now=now)
            affected += _upgrade_untouched_seed_capabilities(seed_roles, now=now)
    return int(affected)


def list_roles(*, pm_assignable_only: bool = False) -> List[Dict[str, Any]]:
    """List role definitions ordered by ``sort_order ASC, role_id ASC``."""
    _ensure_schema_if_outside_txn()
    if pm_assignable_only:
        rows = fetchall(
            "SELECT * FROM role_definitions WHERE creatable_by_pm = 1 "
            "ORDER BY sort_order ASC, role_id ASC"
        )
        formatted = [_format_role_row(r) for r in rows]
        return [r for r in formatted if _is_role_pm_assignable_dict(r)]

    rows = fetchall("SELECT * FROM role_definitions ORDER BY sort_order ASC, role_id ASC")
    return [_format_role_row(r) for r in rows]


def get_role(role_id: str) -> Optional[Dict[str, Any]]:
    """Return a single formatted role definition or ``None`` if absent."""
    _ensure_schema_if_outside_txn()
    key = (role_id or "").strip().lower()
    if not key:
        return None
    row = fetchone("SELECT * FROM role_definitions WHERE role_id = ?", (key,))
    return _format_role_row(row) if row is not None else None


def resolve_role_spec(role_id: str) -> Dict[str, Any]:
    """Resolve live role spec from ``role_definitions`` (plus legacy ``client``)."""
    key = (role_id or "").strip().lower()
    if key == "odc_admin":
        key = "admin"
    if key == "client":
        return _client_role_spec()
    role = get_role(key)
    if role is not None:
        return role
    if key in ODC_ROLE_PRESETS:
        preset = ODC_ROLE_PRESETS[key]
        return {
            "role_id": preset.role_preset,
            "role_preset": preset.role_preset,
            "display_name": preset.role_preset,
            "description": "",
            "base_role": preset.base_role,
            "is_system": True,
            "creatable_by_pm": "pm" in preset.creatable_by,
            "creatable_by": list(preset.creatable_by),
            "capabilities": list(preset.capabilities),
            "default_route": preset.default_route,
            "allowed_tools": preset.allowed_tools,
            "mcp_tools": parse_mcp_tools(preset.allowed_tools),
            "llm_enabled": bool(preset.llm_enabled),
            "min_tier_rank": preset.min_tier_rank,
        }
    raise PolicyViolation(400, "unknown_role_preset", f"Unknown role preset: '{role_id}'.")


def is_pm_assignable_role(role_id: str) -> bool:
    """Return True iff ``role_id`` exists in DB and can be assigned/managed by a PM."""
    return _is_role_pm_assignable_dict(get_role(role_id))


def validate_role_assignment(
    actor_role: str, actor_persona: str, requested_role_id: str
) -> None:
    """Validate role assignment against the live DB role catalog (supports custom roles)."""
    role = (actor_role or "").strip().lower()
    persona = (actor_persona or "").strip().lower()
    req = (requested_role_id or "").strip().lower()
    if req == "odc_admin":
        req = "admin"

    if role == "admin":
        if req == "client" or get_role(req) is not None:
            return
        raise PolicyViolation(
            400, "unknown_role_preset", f"Unknown role preset: '{requested_role_id}'."
        )

    if persona == "pm":
        if req in _RESERVED_ROLE_IDS or req in _PROTECTED_NON_PM_SYSTEM_ROLES:
            raise PolicyViolation(
                403,
                "role_escalation_denied",
                f"PM cannot assign role preset '{requested_role_id}'.",
            )
        target = get_role(req)
        if target is None:
            raise PolicyViolation(
                400, "unknown_role_preset", f"Unknown role preset: '{requested_role_id}'."
            )
        if not _is_role_pm_assignable_dict(target):
            assignable = [r["role_id"] for r in list_roles(pm_assignable_only=True)]
            raise PolicyViolation(
                403,
                "role_escalation_denied",
                f"PM cannot assign role preset '{requested_role_id}'. "
                f"Assignable presets: {', '.join(assignable)}.",
            )
        return

    raise PolicyViolation(
        403,
        "role_escalation_denied",
        "Caller is not permitted to assign role presets.",
    )


def create_role(payload: Dict[str, Any], *, actor_username: str) -> Dict[str, Any]:
    """Create a custom non-system role definition inside ``role_definitions``."""
    _ensure_schema_if_outside_txn()
    if not isinstance(payload, dict):
        raise PolicyViolation(400, "invalid_payload", "Role payload must be a JSON object.")

    role_id = _validate_role_id(payload.get("role_id"), allow_existing_system=False)
    display_name = _validate_text(payload.get("display_name"), "display_name", min_len=1, max_len=128)
    raw_desc = payload.get("description", "")
    description = "" if raw_desc is None else _validate_text(raw_desc, "description", min_len=0, max_len=512)
    base_role = str(payload.get("base_role") or "collaborator").strip().lower()
    creatable_by_pm = _validate_bool(payload.get("creatable_by_pm", False), "creatable_by_pm")
    capabilities = _validate_capabilities_list(payload.get("capabilities"), role_id=role_id)
    default_route = _validate_default_route(payload.get("default_route", "/app/overview"))
    allowed_tools = _resolve_role_allowed_tools_payload(
        payload, role_id=role_id, default_value="*"
    )
    llm_enabled = _validate_bool(payload.get("llm_enabled", True), "llm_enabled")

    default_rpm = _validate_optional_int(payload.get("default_rpm_limit"), "default_rpm_limit")
    default_tpm = _validate_optional_int(payload.get("default_tpm_limit"), "default_tpm_limit")
    default_daily = _validate_optional_int(
        payload.get("default_daily_token_limit"), "default_daily_token_limit"
    )
    default_concurrent = _validate_optional_int(
        payload.get("default_max_concurrent"), "default_max_concurrent", min_val=0, max_val=_MAX_CONCURRENT
    )
    default_queued = _validate_optional_int(
        payload.get("default_max_queued"), "default_max_queued", min_val=0, max_val=_MAX_QUEUED
    )
    default_interval = _validate_optional_int(
        payload.get("default_min_interval_ms"), "default_min_interval_ms", min_val=0, max_val=_MAX_INTERVAL_MS
    )
    sort_order = _validate_optional_int(
        payload.get("sort_order", 100), "sort_order", min_val=0, max_val=10_000
    )
    eff_sort = 100 if sort_order is None else sort_order

    _validate_role_invariants(
        role_id=role_id,
        base_role=base_role,
        creatable_by_pm=creatable_by_pm,
        capabilities=capabilities,
        llm_enabled=llm_enabled,
        is_system=False,
    )

    now = int(time.time())
    with atomic_txn():
        existing = fetchone("SELECT role_id FROM role_definitions WHERE role_id = ?", (role_id,))
        if existing is not None:
            raise PolicyViolation(
                409, "role_already_exists", f"Role '{role_id}' already exists."
            )
        db.execute(
            """
            INSERT INTO role_definitions (
                role_id, display_name, description, base_role, is_system,
                creatable_by_pm, capabilities_json, default_route, allowed_tools,
                llm_enabled, default_rpm_limit, default_tpm_limit,
                default_daily_token_limit, default_max_concurrent,
                default_max_queued, default_min_interval_ms,
                sort_order, updated_by, updated_at
            ) VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                role_id,
                display_name,
                description,
                base_role,
                1 if creatable_by_pm else 0,
                json.dumps(capabilities),
                default_route,
                allowed_tools,
                1 if llm_enabled else 0,
                default_rpm,
                default_tpm,
                default_daily,
                default_concurrent,
                default_queued,
                default_interval,
                eff_sort,
                actor_username,
                now,
            ),
        )
        saved = fetchone("SELECT * FROM role_definitions WHERE role_id = ?", (role_id,))
    assert saved is not None
    return _format_role_row(saved)


def update_role(
    role_id: str, payload: Dict[str, Any], *, actor_username: str
) -> Dict[str, Any]:
    """Customize an existing system or custom role definition with safety invariants."""
    _ensure_schema_if_outside_txn()
    if not isinstance(payload, dict):
        raise PolicyViolation(400, "invalid_payload", "Role update payload must be a JSON object.")

    key = _validate_role_id(role_id, allow_existing_system=True)
    with atomic_txn():
        row = fetchone("SELECT * FROM role_definitions WHERE role_id = ?", (key,))
        if row is None:
            raise PolicyViolation(404, "role_not_found", f"Role '{key}' not found.")

        current = _format_role_row(row)
        is_system = bool(current["is_system"])

        display_name = (
            _validate_text(payload["display_name"], "display_name", min_len=1, max_len=128)
            if "display_name" in payload and payload["display_name"] is not None
            else current["display_name"]
        )
        if "description" in payload:
            raw_desc = payload["description"]
            description = (
                ""
                if raw_desc is None
                else _validate_text(raw_desc, "description", min_len=0, max_len=512)
            )
        else:
            description = current["description"]

        base_role = (
            str(payload["base_role"]).strip().lower()
            if "base_role" in payload and payload["base_role"] is not None
            else current["base_role"]
        )
        creatable_by_pm = (
            _validate_bool(payload["creatable_by_pm"], "creatable_by_pm")
            if "creatable_by_pm" in payload and payload["creatable_by_pm"] is not None
            else bool(current["creatable_by_pm"])
        )
        capabilities = (
            _validate_capabilities_list(payload["capabilities"], role_id=key)
            if "capabilities" in payload and payload["capabilities"] is not None
            else list(current["capabilities"])
        )
        default_route = (
            _validate_default_route(payload["default_route"])
            if "default_route" in payload and payload["default_route"] is not None
            else current["default_route"]
        )
        allowed_tools = _resolve_role_allowed_tools_payload(
            payload, role_id=key, default_value=current["allowed_tools"]
        )
        llm_enabled = (
            _validate_bool(payload["llm_enabled"], "llm_enabled")
            if "llm_enabled" in payload and payload["llm_enabled"] is not None
            else bool(current["llm_enabled"])
        )
        if key == "auditor":
            allowed_tools = "__none__"

        default_rpm = (
            _validate_optional_int(payload["default_rpm_limit"], "default_rpm_limit")
            if "default_rpm_limit" in payload
            else current["default_rpm_limit"]
        )
        default_tpm = (
            _validate_optional_int(payload["default_tpm_limit"], "default_tpm_limit")
            if "default_tpm_limit" in payload
            else current["default_tpm_limit"]
        )
        default_daily = (
            _validate_optional_int(
                payload["default_daily_token_limit"], "default_daily_token_limit"
            )
            if "default_daily_token_limit" in payload
            else current["default_daily_token_limit"]
        )
        default_concurrent = (
            _validate_optional_int(
                payload["default_max_concurrent"],
                "default_max_concurrent",
                min_val=0,
                max_val=_MAX_CONCURRENT,
            )
            if "default_max_concurrent" in payload
            else current["default_max_concurrent"]
        )
        default_queued = (
            _validate_optional_int(
                payload["default_max_queued"],
                "default_max_queued",
                min_val=0,
                max_val=_MAX_QUEUED,
            )
            if "default_max_queued" in payload
            else current["default_max_queued"]
        )
        default_interval = (
            _validate_optional_int(
                payload["default_min_interval_ms"],
                "default_min_interval_ms",
                min_val=0,
                max_val=_MAX_INTERVAL_MS,
            )
            if "default_min_interval_ms" in payload
            else current["default_min_interval_ms"]
        )
        if "sort_order" in payload and payload["sort_order"] is not None:
            parsed_sort = _validate_optional_int(
                payload["sort_order"], "sort_order", min_val=0, max_val=10_000
            )
            sort_order = current["sort_order"] if parsed_sort is None else parsed_sort
        else:
            sort_order = current["sort_order"]

        _validate_role_invariants(
            role_id=key,
            base_role=base_role,
            creatable_by_pm=creatable_by_pm,
            capabilities=capabilities,
            llm_enabled=llm_enabled,
            is_system=is_system,
        )

        now = int(time.time())
        db.execute(
            """
            UPDATE role_definitions
            SET display_name = ?, description = ?, base_role = ?,
                creatable_by_pm = ?, capabilities_json = ?, default_route = ?,
                allowed_tools = ?, llm_enabled = ?,
                default_rpm_limit = ?, default_tpm_limit = ?,
                default_daily_token_limit = ?, default_max_concurrent = ?,
                default_max_queued = ?, default_min_interval_ms = ?,
                sort_order = ?, updated_by = ?, updated_at = ?
            WHERE role_id = ?
            """,
            (
                display_name,
                description,
                base_role,
                1 if creatable_by_pm else 0,
                json.dumps(capabilities),
                default_route,
                allowed_tools,
                1 if llm_enabled else 0,
                default_rpm,
                default_tpm,
                default_daily,
                default_concurrent,
                default_queued,
                default_interval,
                sort_order,
                actor_username,
                now,
                key,
            ),
        )
        saved = fetchone("SELECT * FROM role_definitions WHERE role_id = ?", (key,))
    assert saved is not None
    return _format_role_row(saved)


def delete_role(role_id: str, *, actor_username: str) -> bool:
    """Delete a custom role definition; blocks deleting system roles or roles in use."""
    _ensure_schema_if_outside_txn()
    del actor_username  # reserved for caller audit logging
    key = (role_id or "").strip().lower()
    if not key:
        raise PolicyViolation(404, "role_not_found", "Role not found.")

    with atomic_txn():
        row = fetchone("SELECT role_id, is_system FROM role_definitions WHERE role_id = ?", (key,))
        if row is None:
            raise PolicyViolation(404, "role_not_found", f"Role '{key}' not found.")
        if bool(row.get("is_system")):
            raise PolicyViolation(
                400,
                "system_role_protected",
                f"System default role '{key}' cannot be deleted.",
            )
        in_use_row = fetchone(
            "SELECT COUNT(*) AS cnt FROM mcp_accounts WHERE LOWER(COALESCE(role_preset, '')) = ?",
            (key,),
        )
        in_use_count = int((in_use_row or {}).get("cnt") or 0)
        if in_use_count > 0:
            raise PolicyViolation(
                409,
                "role_in_use",
                f"Role '{key}' is currently assigned to {in_use_count} account(s).",
            )
        deleted = execute_rowcount("DELETE FROM role_definitions WHERE role_id = ?", (key,))
    return deleted > 0


# ---------------------------------------------------------------------------
# Per-User Custom Permissions APIs
# ---------------------------------------------------------------------------


def get_user_permissions(username: str) -> Dict[str, Any]:
    """Return a user's role template defaults, effective custom permissions, and diff."""
    _ensure_schema_if_outside_txn()
    clean_username = (username or "").strip()
    if not clean_username:
        raise PolicyViolation(404, "user_not_found", "User not found.")

    acct = fetchone(
        """
        SELECT username, role, role_preset, allowed_projects, allowed_tools,
               display_name, status, primary_project_id
        FROM mcp_accounts
        WHERE username = ?
        """,
        (clean_username,),
    )
    if acct is None:
        raise PolicyViolation(404, "user_not_found", f"Account '{clean_username}' not found.")

    profile = fetchone(
        """
        SELECT username, primary_persona, allowed_personas_json,
               capabilities_json, default_route, updated_at
        FROM account_persona_profiles
        WHERE username = ?
        """,
        (clean_username,),
    )
    llm_row = fetchone(
        """
        SELECT username, llm_enabled, allowed_models_json, rpm_limit, tpm_limit,
               daily_token_limit, max_concurrent_requests, max_queued_requests,
               min_request_interval_ms, notes, updated_by, updated_at
        FROM user_llm_policies
        WHERE username = ?
        """,
        (clean_username,),
    )

    role_preset = _resolve_account_role_preset(acct, profile)
    base_role = str(acct.get("role") or "reader").strip().lower()
    spec = resolve_role_spec(role_preset)
    default_caps = list(dict.fromkeys(spec.get("capabilities") or []))

    if profile is not None:
        parsed_caps = list(dict.fromkeys(_safe_json_list(profile.get("capabilities_json"))))
        effective_caps = parsed_caps if parsed_caps else list(default_caps)
    else:
        effective_caps = list(default_caps)

    default_set = set(default_caps)
    effective_set = set(effective_caps)
    added_caps = [c for c in effective_caps if c not in default_set]
    removed_caps = [c for c in default_caps if c not in effective_set]

    default_allowed_tools = (
        "__none__" if role_preset == "auditor" else (str(spec.get("allowed_tools") or "*").strip() or "*")
    )
    raw_acct_tools = acct.get("allowed_tools")
    effective_allowed_tools = (
        "__none__"
        if role_preset == "auditor"
        else (str(raw_acct_tools).strip() if (raw_acct_tools is not None and str(raw_acct_tools).strip()) else default_allowed_tools)
    )
    added_mcp_tools, removed_mcp_tools = _diff_mcp_tools(
        default_allowed_tools, effective_allowed_tools
    )
    is_mcp_customized = bool(added_mcp_tools or removed_mcp_tools)
    effective_mcp_tools_list = parse_mcp_tools(effective_allowed_tools)

    raw_projects = str(acct.get("allowed_projects") or "").strip()
    allowed_projects = [p.strip() for p in raw_projects.split(",") if p.strip()]

    return {
        "username": str(acct["username"]),
        "display_name": acct.get("display_name"),
        "status": (acct.get("status") or "active").strip().lower(),
        "role_preset": role_preset,
        "base_role": base_role,
        "primary_persona": (
            str(profile.get("primary_persona") or "").strip().lower()
            if profile and profile.get("primary_persona")
            else _auth_persona_for_role(role_preset, base_role)
        ),
        "default_capabilities": default_caps,
        "effective_capabilities": effective_caps,
        "added_capabilities": added_caps,
        "removed_capabilities": removed_caps,
        "default_allowed_tools": default_allowed_tools,
        "allowed_tools": effective_allowed_tools,
        "default_mcp_tools": parse_mcp_tools(default_allowed_tools),
        "mcp_tools": effective_mcp_tools_list,
        "effective_mcp_tools": list(effective_mcp_tools_list),
        "added_mcp_tools": added_mcp_tools,
        "removed_mcp_tools": removed_mcp_tools,
        "is_mcp_customized": is_mcp_customized,
        "is_customized": bool(added_caps or removed_caps or is_mcp_customized),
        "llm_policy": _format_llm_policy(llm_row),
        "allowed_projects": allowed_projects,
    }


def set_user_custom_permissions(
    username: str,
    *,
    capabilities: Optional[List[str]] = None,
    role_preset: Optional[str] = None,
    reset_to_role_default: bool = False,
    allowed_tools: Optional[str] = None,
    mcp_tools: Optional[List[str]] = None,
    reset_mcp_tools_to_role: bool = False,
    actor_username: str,
    actor_is_admin: bool = False,
    actor_projects: Set[str],
    actor_capabilities: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Customize or reset a user's effective capabilities and MCP tools inside ``atomic_txn()``.

    Enforces strict anti-escalation, PM project subset scoping, last-admin lockout
    prevention, ``base_role`` / ``auditor`` / ``client`` safety boundaries, and
    propagates MCP tool changes to both ``mcp_accounts`` and active ``auth_api_keys``.
    """
    _ensure_schema_if_outside_txn()
    clean_username = (username or "").strip()
    if not clean_username:
        raise PolicyViolation(404, "user_not_found", "User not found.")

    with atomic_txn():
        acct = fetchone(
            """
            SELECT username, role, role_preset, allowed_projects, allowed_tools,
                   status, primary_project_id
            FROM mcp_accounts
            WHERE username = ?
            """,
            (clean_username,),
        )
        if acct is None:
            raise PolicyViolation(404, "user_not_found", f"Account '{clean_username}' not found.")

        profile = fetchone(
            """
            SELECT username, primary_persona, allowed_personas_json,
                   capabilities_json, default_route, ui_preferences_json
            FROM account_persona_profiles
            WHERE username = ?
            """,
            (clean_username,),
        )

        current_preset = _resolve_account_role_preset(acct, profile)
        current_base_role = str(acct.get("role") or "reader").strip().lower()
        current_status = str(acct.get("status") or "active").strip().lower()
        target_projects = _parse_project_set(acct.get("allowed_projects"))

        if not actor_is_admin:
            if clean_username == actor_username:
                raise PolicyViolation(
                    403,
                    "self_modify_denied",
                    "PM cannot customize their own permissions via /pm/team.",
                )
            if (
                current_base_role == "admin"
                or current_preset in _PROTECTED_NON_PM_SYSTEM_ROLES
                or current_preset in _RESERVED_ROLE_IDS
                or not is_pm_assignable_role(current_preset)
            ):
                raise PolicyViolation(
                    403,
                    "role_escalation_denied",
                    f"PM cannot modify permissions for role '{current_preset}'.",
                )
            validate_pm_target_scope(actor_projects, target_projects, strict_subset=True)

        switching_role = role_preset is not None and role_preset.strip() != ""
        if switching_role:
            req_preset = role_preset.strip().lower()
            validate_role_assignment(
                "admin" if actor_is_admin else "collaborator",
                "admin" if actor_is_admin else "pm",
                req_preset,
            )
            eff_preset = "admin" if req_preset == "odc_admin" else req_preset
            spec = resolve_role_spec(eff_preset)
            eff_base_role = str(spec["base_role"]).strip().lower()
        else:
            eff_preset = current_preset
            spec = resolve_role_spec(eff_preset)
            eff_base_role = current_base_role

        if reset_to_role_default:
            new_caps = list(dict.fromkeys(spec["capabilities"]))
        elif capabilities is not None:
            if not actor_is_admin and isinstance(capabilities, (list, tuple)):
                forbidden_requested = sorted(
                    {
                        item.strip()
                        for item in capabilities
                        if isinstance(item, str)
                        and (
                            item.strip() in ADMIN_ONLY_PERMISSION_IDS
                            or item.strip() in _FORBIDDEN_PM_CAPABILITY_NAMES
                            or item.strip().startswith("admin:")
                        )
                    }
                )
                if forbidden_requested:
                    raise PolicyViolation(
                        403,
                        "admin_capability_forbidden",
                        f"PM cannot grant admin-only capabilities: {', '.join(forbidden_requested)}.",
                    )
            new_caps = _validate_capabilities_list(capabilities, role_id=eff_preset)
            if eff_preset == "client" and "portal:only" not in new_caps:
                new_caps.insert(0, "portal:only")
        elif switching_role and eff_preset != current_preset:
            new_caps = list(dict.fromkeys(spec["capabilities"]))
        else:
            existing_caps = (
                list(dict.fromkeys(_safe_json_list(profile.get("capabilities_json"))))
                if profile is not None
                else []
            )
            new_caps = existing_caps if existing_caps else list(dict.fromkeys(spec["capabilities"]))

        tools_updated = False
        if eff_preset == "auditor":
            eff_tools = "__none__"
            tools_updated = str(acct.get("allowed_tools") or "") != "__none__"
        elif reset_mcp_tools_to_role or (
            reset_to_role_default and mcp_tools is None and allowed_tools is None
        ):
            eff_tools = str(spec["allowed_tools"] or "__none__")
            tools_updated = True
        elif mcp_tools is not None:
            validated_tools = validate_mcp_tools(
                mcp_tools, actor_is_admin=actor_is_admin, role_id=eff_preset
            )
            eff_tools = format_mcp_tools(validated_tools)
            tools_updated = True
        elif allowed_tools is not None:
            validated_tools = validate_mcp_tools(
                allowed_tools, actor_is_admin=actor_is_admin, role_id=eff_preset
            )
            eff_tools = format_mcp_tools(validated_tools)
            tools_updated = True
        elif switching_role and eff_preset != current_preset:
            eff_tools = str(spec["allowed_tools"] or "__none__")
            tools_updated = True
        else:
            eff_tools = str(acct.get("allowed_tools") or spec["allowed_tools"] or "__none__")

        cap_set = set(new_caps)
        if not actor_is_admin:
            forbidden_admin_caps = sorted(cap_set.intersection(ADMIN_ONLY_PERMISSION_IDS))
            if forbidden_admin_caps:
                raise PolicyViolation(
                    403,
                    "admin_capability_forbidden",
                    f"PM cannot grant admin-only capabilities: {', '.join(forbidden_admin_caps)}.",
                )
            if actor_capabilities is not None:
                actor_cap_set = {
                    c.strip()
                    for c in actor_capabilities
                    if isinstance(c, str) and c.strip()
                }
                if reset_to_role_default:
                    existing_raw_caps = (
                        _safe_json_list(profile.get("capabilities_json"))
                        if profile is not None
                        else []
                    )
                    if existing_raw_caps:
                        current_user_caps = set(existing_raw_caps)
                    else:
                        current_spec = (
                            resolve_role_spec(current_preset)
                            if switching_role and eff_preset != current_preset
                            else spec
                        )
                        current_user_caps = set(current_spec.get("capabilities") or ())
                    regranted_caps = sorted(cap_set - current_user_caps)
                    unauthorized_caps = [c for c in regranted_caps if c not in actor_cap_set]
                    if unauthorized_caps:
                        raise PolicyViolation(
                            403,
                            "role_escalation_denied",
                            f"PM cannot reset permissions to re-grant capabilities outside their own effective permissions: "
                            f"{', '.join(unauthorized_caps)}.",
                        )
                elif capabilities is not None:
                    default_caps = set(spec.get("capabilities") or ())
                    if switching_role and eff_preset != current_preset:
                        baseline_caps = default_caps
                    else:
                        existing_user_caps = (
                            set(_safe_json_list(profile.get("capabilities_json")))
                            if profile is not None
                            else set(default_caps)
                        )
                        baseline_caps = default_caps | existing_user_caps
                    newly_added = sorted(cap_set - baseline_caps)
                    unauthorized_caps = [c for c in newly_added if c not in actor_cap_set]
                    if unauthorized_caps:
                        raise PolicyViolation(
                            403,
                            "role_escalation_denied",
                            f"PM cannot grant capabilities outside their own effective permissions: "
                            f"{', '.join(unauthorized_caps)}.",
                        )

        # Safety boundaries across base roles (while allowing explicit admin overrides
        # such as granting export:download to a specific trainee or revoking it from a dev).
        if eff_base_role != "admin":
            if eff_base_role == "collaborator":
                blocked_collab = sorted(cap_set.intersection(COLLABORATOR_FORBIDDEN_CAPABILITIES))
                if blocked_collab:
                    raise PolicyViolation(
                        400,
                        "base_role_boundary_violation",
                        f"Capabilities forbidden for collaborator base role: {', '.join(blocked_collab)}.",
                    )
            else:  # reader
                if "iam:admin" in cap_set or "gateway:admin" in cap_set:
                    raise PolicyViolation(
                        400,
                        "base_role_boundary_violation",
                        "Capabilities 'iam:admin' and 'gateway:admin' require base_role='admin'.",
                    )
                if eff_preset == "auditor":
                    disallowed_aud = sorted(
                        cap for cap in cap_set if cap not in AUDITOR_ALLOWED_CAPABILITIES
                    )
                    if disallowed_aud:
                        raise PolicyViolation(
                            400,
                            "base_role_boundary_violation",
                            f"Capabilities forbidden for auditor role: {', '.join(disallowed_aud)}.",
                        )
                elif "audit:read_global" in cap_set:
                    raise PolicyViolation(
                        400,
                        "base_role_boundary_violation",
                        "Capability 'audit:read_global' requires base_role='admin' or the 'auditor' role.",
                    )

        # Prevent removing admin lockout capabilities or demoting the last active admin.
        if current_base_role == "admin" and current_status == "active":
            losing_admin_role = eff_base_role != "admin"
            missing_lockout = [c for c in _ADMIN_LOCKOUT_CAPABILITIES if c not in cap_set]
            if (losing_admin_role or missing_lockout) and _count_other_active_admins(clean_username) == 0:
                raise PolicyViolation(
                    400,
                    "admin_lockout_prevented",
                    "Cannot remove 'iam:admin'/'gateway:admin' or demote the last active admin.",
                )

        primary_persona = _auth_persona_for_role(eff_preset, eff_base_role)
        existing_route = (
            str(profile.get("default_route") or "").strip() if profile is not None else ""
        )
        eff_default_route = (
            str(spec["default_route"])
            if (switching_role and eff_preset != current_preset) or not existing_route
            else existing_route
        )

        now = int(time.time())
        if tools_updated or (switching_role and eff_preset != current_preset):
            db.execute(
                """
                UPDATE mcp_accounts
                SET role = ?, role_preset = ?, allowed_tools = ?, updated_at = ?
                WHERE username = ?
                """,
                (eff_base_role, eff_preset, eff_tools, now, clean_username),
            )
            # Propagate immediately to active PATs so /mcp-http & /mcp/sse reflect changes now.
            db.execute(
                """
                UPDATE auth_api_keys
                SET allowed_tools = ?
                WHERE username = ? AND revoked_at IS NULL
                """,
                (eff_tools, clean_username),
            )
        else:
            db.execute(
                """
                UPDATE mcp_accounts
                SET role = ?, role_preset = ?, updated_at = ?
                WHERE username = ?
                """,
                (eff_base_role, eff_preset, now, clean_username),
            )

        db.execute(
            """
            INSERT INTO account_persona_profiles (
                username, primary_persona, allowed_personas_json,
                capabilities_json, default_route, ui_preferences_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, '{}', ?)
            ON CONFLICT (username) DO UPDATE SET
                primary_persona = EXCLUDED.primary_persona,
                allowed_personas_json = EXCLUDED.allowed_personas_json,
                capabilities_json = EXCLUDED.capabilities_json,
                default_route = EXCLUDED.default_route,
                updated_at = EXCLUDED.updated_at
            """,
            (
                clean_username,
                primary_persona,
                json.dumps([primary_persona]),
                json.dumps(new_caps),
                eff_default_route,
                now,
            ),
        )

        if switching_role and eff_preset in _HARD_DENY_LLM_ROLES:
            db.execute(
                """
                INSERT INTO user_llm_policies (
                    username, llm_enabled, allowed_models_json, rpm_limit, tpm_limit,
                    daily_token_limit, max_concurrent_requests, max_queued_requests,
                    min_request_interval_ms, notes, updated_by, created_at, updated_at
                ) VALUES (?, 0, '[]', NULL, NULL, NULL, NULL, NULL, NULL, NULL, ?, ?, ?)
                ON CONFLICT (username) DO UPDATE SET
                    llm_enabled = 0,
                    allowed_models_json = '[]',
                    rpm_limit = NULL,
                    tpm_limit = NULL,
                    daily_token_limit = NULL,
                    max_concurrent_requests = NULL,
                    max_queued_requests = NULL,
                    min_request_interval_ms = NULL,
                    updated_by = EXCLUDED.updated_by,
                    updated_at = EXCLUDED.updated_at
                """,
                (clean_username, actor_username, now, now),
            )

        result = get_user_permissions(clean_username)

    return result


__all__ = [
    "ADMIN_ONLY_MCP_TOOL_IDS",
    "ADMIN_ONLY_PERMISSION_IDS",
    "ALL_MCP_TOOL_IDS",
    "ALL_PERMISSION_IDS",
    "MCP_TOOL_CATALOG",
    "MCP_TOOL_GROUPS",
    "PERMISSION_CATALOG",
    "PERMISSION_GROUPS",
    "create_role",
    "delete_role",
    "format_mcp_tools",
    "get_mcp_tool_catalog",
    "get_mcp_tool_groups",
    "get_permission_catalog",
    "get_permission_groups",
    "get_role",
    "get_user_permissions",
    "is_pm_assignable_role",
    "list_roles",
    "parse_mcp_tools",
    "resolve_role_spec",
    "seed_default_roles",
    "set_user_custom_permissions",
    "update_role",
    "validate_mcp_tools",
    "validate_role_assignment",
]
