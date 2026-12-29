# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""GES 11-Group SDLC/ODC Document Taxonomy.

Pure, dependency-free catalog module implementing the taxonomy contract from
``docs/specs/ges-doc-taxonomy-and-iam-consolidation.spec.md`` (Track A, §2):

* 11 ordered ``doc_group`` categories (``01-requirements`` .. ``11-general``)
* 36 canonical ``doc_role`` codes plus the legacy ``spec`` alias
  (37 accepted values in total)
* Deterministic auto-classification of document paths
* Strict virtual-folder path normalization

Backwards compatibility: all 11 pre-existing ``doc_role`` values
(``general``, ``prd``, ``srs``, ``brd``, ``adr``, ``architecture``,
``api_contract``, ``spec``, ``test_plan``, ``release_notes``, ``runbook``)
remain valid and are stored in the DB unchanged.
"""

from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple

__all__ = [
    "DOC_GROUPS",
    "DOC_TYPES",
    "LEGACY_ROLE_ALIASES",
    "ALL_DOC_ROLE_IDS",
    "ALL_DOC_GROUP_IDS",
    "FIXED_ROOT_FOLDER_IDS",
    "resolve_doc_group",
    "get_roles_for_group",
    "default_role_for_group",
    "normalize_doc_role",
    "normalize_virtual_folder_path",
    "default_folder_for_role",
    "get_group_folder_path",
    "is_valid_doc_role",
    "is_valid_fixed_folder_path",
    "is_fixed_taxonomy_folder",
    "resolve_group_from_folder_path",
    "resolve_group_from_folder",
    "validate_fixed_folder_path",
    "sync_folder_and_role",
    "validate_fixed_folder_for_upload",
    "classify_document_path",
    "auto_classify_document",
    "normalize_custom_folder_mapping",
    "VALID_KB_LAYERS",
    "KB_PRUNED_DIR_NAMES",
    "normalize_kb_layout_config",
    "auto_discover_kb_layout",
    "classify_kb_rel_path",
    "export_taxonomy_payload",
    "get_taxonomy_payload",
]

# ---------------------------------------------------------------------------
# 1. Canonical 11-Group / 36-Type Catalog (+ `spec` legacy alias)
# ---------------------------------------------------------------------------

DOC_GROUPS: Tuple[Dict[str, Any], ...] = (
    {
        "id": "01-requirements",
        "folder_path": "/01-requirements",
        "label_en": "Requirements",
        "label_vi": "Yêu cầu nghiệp vụ",
        "sort_order": 1,
        "roles": ("brd", "prd", "srs", "user_story", "change_request"),
    },
    {
        "id": "02-design",
        "folder_path": "/02-design",
        "label_en": "Design",
        "label_vi": "Thiết kế",
        "sort_order": 2,
        "roles": ("ui_ux_design", "screen_spec", "system_design", "db_design"),
    },
    {
        "id": "03-architecture",
        "folder_path": "/03-architecture",
        "label_en": "Architecture",
        "label_vi": "Kiến trúc",
        "sort_order": 3,
        "roles": ("architecture", "adr", "api_contract", "tech_spec"),
    },
    {
        "id": "04-development",
        "folder_path": "/04-development",
        "label_en": "Development",
        "label_vi": "Phát triển",
        "sort_order": 4,
        "roles": ("coding_guideline", "setup_guide", "module_doc"),
    },
    {
        "id": "05-testing-qa",
        "folder_path": "/05-testing-qa",
        "label_en": "Testing & QA",
        "label_vi": "Kiểm thử & QA",
        "sort_order": 5,
        "roles": ("test_plan", "test_case", "checklist", "uat_report"),
    },
    {
        "id": "06-user-guide",
        "folder_path": "/06-user-guide",
        "label_en": "User Guide",
        "label_vi": "Hướng dẫn sử dụng",
        "sort_order": 6,
        "roles": ("user_guide", "admin_guide", "onboarding_guide", "faq"),
    },
    {
        "id": "07-operations",
        "folder_path": "/07-operations",
        "label_en": "Operations",
        "label_vi": "Vận hành",
        "sort_order": 7,
        "roles": ("runbook", "deployment_guide", "release_notes"),
    },
    {
        "id": "08-security-compliance",
        "folder_path": "/08-security-compliance",
        "label_en": "Security & Compliance",
        "label_vi": "Bảo mật & Tuân thủ",
        "sort_order": 8,
        "roles": ("security_policy", "audit_report"),
    },
    {
        "id": "09-project-management",
        "folder_path": "/09-project-management",
        "label_en": "Project Management",
        "label_vi": "Quản lý dự án",
        "sort_order": 9,
        "roles": ("project_plan", "meeting_notes", "handover"),
    },
    {
        "id": "10-client-qa",
        "folder_path": "/10-client-qa",
        "label_en": "Client Q&A",
        "label_vi": "Hỏi đáp khách hàng",
        "sort_order": 10,
        "roles": ("qa_log", "clarification", "client_decision"),
    },
    {
        "id": "11-general",
        "folder_path": "/11-general",
        "label_en": "General",
        "label_vi": "Tài liệu chung",
        "sort_order": 11,
        "roles": ("general",),
    },
)

# Ordered 36 canonical doc_type entries. Each: (id, group_id, label_en,
# label_vi, aliases). Built below into DOC_TYPES dicts with default_folder.
_RAW_DOC_TYPES: Tuple[Tuple[str, str, str, str, Tuple[str, ...]], ...] = (
    # 01-requirements
    ("brd", "01-requirements", "Business Requirements Document", "Tài liệu yêu cầu nghiệp vụ", ()),
    ("prd", "01-requirements", "Product Requirements Document", "Tài liệu yêu cầu sản phẩm", ()),
    ("srs", "01-requirements", "Software Requirements Specification", "Đặc tả yêu cầu phần mềm", ()),
    ("user_story", "01-requirements", "User Story", "User story", ()),
    ("change_request", "01-requirements", "Change Request", "Yêu cầu thay đổi", ()),
    # 02-design
    ("ui_ux_design", "02-design", "UI/UX Design", "Thiết kế UI/UX", ()),
    ("screen_spec", "02-design", "Screen Specification", "Đặc tả màn hình", ()),
    ("system_design", "02-design", "System Design", "Thiết kế hệ thống", ()),
    ("db_design", "02-design", "Database Design", "Thiết kế cơ sở dữ liệu", ()),
    # 03-architecture
    ("architecture", "03-architecture", "Architecture", "Kiến trúc", ()),
    ("adr", "03-architecture", "Architecture Decision Record", "Quyết định kiến trúc", ()),
    ("api_contract", "03-architecture", "API Contract", "Hợp đồng API", ()),
    ("tech_spec", "03-architecture", "Technical Specification", "Đặc tả kỹ thuật", ("spec",)),
    # 04-development
    ("coding_guideline", "04-development", "Coding Guideline", "Quy tắc lập trình", ()),
    ("setup_guide", "04-development", "Setup Guide", "Hướng dẫn cài đặt", ()),
    ("module_doc", "04-development", "Module Documentation", "Tài liệu module", ()),
    # 05-testing-qa
    ("test_plan", "05-testing-qa", "Test Plan", "Kế hoạch kiểm thử", ()),
    ("test_case", "05-testing-qa", "Test Case", "Trường hợp kiểm thử", ()),
    ("checklist", "05-testing-qa", "Checklist", "Danh mục kiểm tra", ()),
    ("uat_report", "05-testing-qa", "UAT Report", "Báo cáo UAT", ()),
    # 06-user-guide
    ("user_guide", "06-user-guide", "User Guide", "Hướng dẫn sử dụng", ()),
    ("admin_guide", "06-user-guide", "Admin Guide", "Hướng dẫn quản trị", ()),
    ("onboarding_guide", "06-user-guide", "Onboarding Guide", "Hướng dẫn onboarding", ()),
    ("faq", "06-user-guide", "FAQ", "Câu hỏi thường gặp", ()),
    # 07-operations
    ("runbook", "07-operations", "Runbook", "Runbook vận hành", ()),
    ("deployment_guide", "07-operations", "Deployment Guide", "Hướng dẫn triển khai", ()),
    ("release_notes", "07-operations", "Release Notes", "Ghi chú phát hành", ()),
    # 08-security-compliance
    ("security_policy", "08-security-compliance", "Security Policy", "Chính sách bảo mật", ()),
    ("audit_report", "08-security-compliance", "Audit Report", "Báo cáo kiểm toán", ()),
    # 09-project-management
    ("project_plan", "09-project-management", "Project Plan", "Kế hoạch dự án", ()),
    ("meeting_notes", "09-project-management", "Meeting Notes", "Biên bản họp", ()),
    ("handover", "09-project-management", "Handover", "Bàn giao", ()),
    # 10-client-qa
    ("qa_log", "10-client-qa", "Q&A Log", "Nhật ký hỏi đáp", ()),
    ("clarification", "10-client-qa", "Clarification", "Làm rõ yêu cầu", ()),
    ("client_decision", "10-client-qa", "Client Decision", "Quyết định của khách hàng", ()),
    # 11-general
    ("general", "11-general", "General", "Tài liệu chung", ()),
)

_GROUP_FOLDER = {g["id"]: g["folder_path"] for g in DOC_GROUPS}

DOC_TYPES: Tuple[Dict[str, Any], ...] = tuple(
    {
        "id": tid,
        "group_id": gid,
        "label_en": label_en,
        "label_vi": label_vi,
        "default_folder": _GROUP_FOLDER[gid],
        "aliases": tuple(aliases),
    }
    for (tid, gid, label_en, label_vi, aliases) in _RAW_DOC_TYPES
)

# Legacy role alias: "spec" is accepted everywhere but canonically resolves
# to `tech_spec` inside group `03-architecture`. The DB value "spec" is
# preserved untouched when supplied explicitly.
LEGACY_ROLE_ALIASES: Dict[str, str] = {"spec": "tech_spec"}

ALL_DOC_ROLE_IDS: FrozenSet[str] = frozenset(
    t["id"] for t in DOC_TYPES
) | frozenset(LEGACY_ROLE_ALIASES)  # 36 canonical + "spec" = 37
ALL_DOC_GROUP_IDS: FrozenSet[str] = frozenset(g["id"] for g in DOC_GROUPS)
FIXED_ROOT_FOLDER_IDS: Tuple[str, ...] = tuple(
    g["id"] for g in sorted(DOC_GROUPS, key=lambda g: g["sort_order"])
)

# group id -> primary default canonical role (first role listed in DOC_GROUPS)
_GROUP_DEFAULT_ROLE: Dict[str, str] = {
    g["id"]: g["roles"][0] for g in DOC_GROUPS
}

# role id -> group id (canonical codes + legacy aliases)
_ROLE_TO_GROUP: Dict[str, str] = {}
for _t in DOC_TYPES:
    _ROLE_TO_GROUP[_t["id"]] = _t["group_id"]
for _alias, _canon in LEGACY_ROLE_ALIASES.items():
    _ROLE_TO_GROUP[_alias] = _ROLE_TO_GROUP[_canon]

# group id -> frozenset of canonical roles + legacy aliases resolving to it
_GROUP_ROLES: Dict[str, FrozenSet[str]] = {
    g["id"]: frozenset(g["roles"]) for g in DOC_GROUPS
}
for _alias, _canon in LEGACY_ROLE_ALIASES.items():
    _GROUP_ROLES[_ROLE_TO_GROUP[_canon]] = _GROUP_ROLES[_ROLE_TO_GROUP[_canon]] | {_alias}

GENERAL_GROUP_ID = "11-general"
GENERAL_ROLE_ID = "general"


# ---------------------------------------------------------------------------
# 2. Resolution & Normalization
# ---------------------------------------------------------------------------


def resolve_doc_group(doc_role: Optional[str]) -> str:
    """Map any ``doc_role`` (incl. the legacy ``"spec"`` alias) to one of the
    11 group IDs. Unknown/empty/None falls back to ``"11-general"``."""
    if not doc_role:
        return GENERAL_GROUP_ID
    return _ROLE_TO_GROUP.get(str(doc_role).strip().lower(), GENERAL_GROUP_ID)


def get_roles_for_group(doc_group: str) -> FrozenSet[str]:
    """Canonical roles for ``doc_group`` plus legacy aliases mapping to it
    (e.g. ``03-architecture`` -> {architecture, adr, api_contract,
    tech_spec, spec}). Unknown groups yield the ``11-general`` set."""
    key = str(doc_group or "").strip().lower()
    return _GROUP_ROLES.get(key, _GROUP_ROLES[GENERAL_GROUP_ID])


def is_valid_doc_role(doc_role: Optional[str]) -> bool:
    """True when ``doc_role`` is one of the 37 accepted codes
    (36 canonical + the ``spec`` legacy alias)."""
    if not doc_role:
        return False
    return str(doc_role).strip().lower() in ALL_DOC_ROLE_IDS


def normalize_doc_role(raw: Optional[str], *, strict: bool = False) -> str:
    """Strip/lowercase a raw ``doc_role`` value.

    * ``strict=False`` (default): unknown/empty falls back to ``"general"``.
    * ``strict=True``: raises ``ValueError`` on unknown/empty roles.

    Note: the legacy ``"spec"`` value is returned as-is (DB storage keeps it
    untouched); use :func:`resolve_doc_group` for group resolution.
    """
    value = str(raw or "").strip().lower()
    if value in ALL_DOC_ROLE_IDS:
        return value
    if strict:
        raise ValueError(f"Unknown doc_role: {raw!r}")
    return GENERAL_ROLE_ID


_FORBIDDEN_UNICODE_CHARS: FrozenSet[str] = frozenset(
    {
        "\u200b", "\u200c", "\u200d", "\u200e", "\u200f",
        "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
        "\u2066", "\u2067", "\u2068", "\u2069", "\ufeff",
    }
)


def normalize_virtual_folder_path(raw: Optional[str], *, strict: bool = False) -> str:
    """Normalize a virtual Document Hub folder path.

    * Converts backslashes to POSIX separators.
    * Ensures a leading ``/``; strips trailing ``/`` (root ``"/"`` kept).
    * Collapses duplicate slashes and ``.`` segments; strips whitespace.

    Rejected (``ValueError`` when ``strict=True``, else ``"/"``): NUL bytes,
    control characters (``ord < 32`` or ``127``), Unicode BiDi/zero-width/format
    controls (category ``Cf``), NFKC lookalike dots/separators (e.g., ``\\uff0e\\uff0e``),
    ``..`` segments, and Windows drive prefixes (``C:`` / ``\\\\server\\share``).
    """
    text = "" if raw is None else str(raw)
    text = text.replace("\\", "/").strip()

    def _reject() -> str:
        if strict:
            raise ValueError(f"Invalid virtual folder path: {raw!r}")
        return "/"

    if any(
        ord(ch) < 32
        or ord(ch) == 127
        or ch in _FORBIDDEN_UNICODE_CHARS
        or unicodedata.category(ch) == "Cf"
        for ch in text
    ):
        return _reject()
    nfkc_text = unicodedata.normalize("NFKC", text)
    if "\\" in nfkc_text:
        return _reject()
    if re.match(r"^[A-Za-z]:", text) or re.match(r"^[A-Za-z]:", nfkc_text):
        return _reject()
    if text.startswith("//") or nfkc_text.startswith("//"):
        # A UNC path is an OS path, not a virtual Document Hub path.  Do not
        # turn it into a seemingly safe virtual path by stripping the prefix.
        return _reject()

    segments = []
    for raw_segment in text.split("/"):
        seg = raw_segment.strip()
        if seg in ("", "."):
            continue
        seg_nfkc = unicodedata.normalize("NFKC", seg)
        if seg == ".." or seg_nfkc in (".", "..") or "/" in seg_nfkc or "\\" in seg_nfkc:
            return _reject()
        segments.append(seg)
    normalized = "/" + "/".join(segments) if segments else "/"
    if len(normalized) > 512:
        return _reject()
    return normalized


def default_folder_for_role(doc_role: Optional[str]) -> str:
    """Return the default folder path (``/{group_id}``) for a ``doc_role``."""
    return _GROUP_FOLDER[resolve_doc_group(doc_role)]


def get_group_folder_path(doc_group: str) -> str:
    """Return the default folder path for a group ID; unknown -> ``/11-general``."""
    return _GROUP_FOLDER.get(str(doc_group or "").strip(), _GROUP_FOLDER[GENERAL_GROUP_ID])


def default_role_for_group(group_id: Optional[str]) -> str:
    """Return the primary canonical ``doc_role`` for one of the 11 groups.

    Unknown/empty values fall back to ``"general"``.
    """
    key = str(group_id or "").strip().lower()
    return _GROUP_DEFAULT_ROLE.get(key, GENERAL_ROLE_ID)


# ---------------------------------------------------------------------------
# 2b. Fixed Taxonomy Folder Enforcement & Bidirectional Folder <-> Role Sync
# ---------------------------------------------------------------------------


def _extract_fixed_folder_parts(folder_path: Optional[str]) -> Optional[Tuple[str, str]]:
    """Validate ``folder_path`` against the 11 fixed taxonomy roots.

    Returns ``(normalized_path, group_id)`` ONLY when ``folder_path`` normalizes
    strictly (rejecting traversal, control chars, BiDi/zero-width, NFKC
    lookalikes, Windows drives, UNC paths) to one of the 11 canonical group
    roots (``/01-requirements`` .. ``/11-general``) or a safe nested subfolder
    beneath one of them (excluding hidden dotdirs). Returns ``None`` otherwise.
    """
    if folder_path is None or not isinstance(folder_path, str):
        return None
    if not folder_path.strip():
        return None
    try:
        normalized = normalize_virtual_folder_path(folder_path, strict=True)
    except ValueError:
        return None
    if normalized == "/":
        return None
    parts = [seg for seg in normalized.split("/") if seg]
    if not parts:
        return None
    root_seg = parts[0]
    if root_seg not in ALL_DOC_GROUP_IDS:
        return None
    for sub in parts[1:]:
        sub_nfkc = unicodedata.normalize("NFKC", sub)
        if sub.startswith(".") or sub_nfkc.startswith("."):
            return None
    return normalized, root_seg


def is_valid_fixed_folder_path(folder_path: Optional[str]) -> bool:
    """Return ``True`` ONLY when ``folder_path`` equals one of the 11 canonical
    taxonomy roots (``/01-requirements`` .. ``/11-general``) or a strict safe
    subfolder beneath one of them (e.g. ``/02-design/web-fe``).

    Returns ``False`` for ``"/"``, empty strings, paths outside the 11 roots,
    hidden dotdir segments, traversal, BiDi/zero-width chars, or NFKC lookalikes.
    """
    return _extract_fixed_folder_parts(folder_path) is not None


def is_fixed_taxonomy_folder(folder_path: Optional[str]) -> bool:
    """Alias of :func:`is_valid_fixed_folder_path`."""
    return is_valid_fixed_folder_path(folder_path)


def resolve_group_from_folder_path(folder_path: Optional[str]) -> Optional[str]:
    """Extract the canonical ``doc_group`` ID (``01-requirements`` ..
    ``11-general``) from a valid fixed taxonomy folder path, or return ``None``."""
    extracted = _extract_fixed_folder_parts(folder_path)
    return extracted[1] if extracted is not None else None


def resolve_group_from_folder(folder_path: Optional[str]) -> Optional[str]:
    """Alias of :func:`resolve_group_from_folder_path`."""
    return resolve_group_from_folder_path(folder_path)


def validate_fixed_folder_path(folder_path: Optional[str], *, strict: bool = True) -> str:
    """Validate and normalize ``folder_path`` under the 11 fixed taxonomy roots.

    * Valid fixed folder: returns normalized path (e.g. ``"/03-architecture/api"``).
    * Invalid path with ``strict=True`` (default): raises
      ``ValueError("invalid_fixed_folder: ...")``.
    * Invalid path with ``strict=False``: falls back to ``"/11-general"``.
    """
    extracted = _extract_fixed_folder_parts(folder_path)
    if extracted is not None:
        return extracted[0]
    if strict:
        raise ValueError(
            f"invalid_fixed_folder: {folder_path!r} must be under one of the 11 "
            "canonical taxonomy roots (/01-requirements .. /11-general)"
        )
    return _GROUP_FOLDER[GENERAL_GROUP_ID]


def sync_folder_and_role(
    folder_path: Optional[str],
    doc_role: Optional[str] = None,
    *,
    strict_fixed: bool = False,
) -> Tuple[str, str, str, bool]:
    """Bidirectionally synchronize ``folder_path`` and ``doc_role`` (``INV-UPL-01..02``).

    Returns:
        ``(canon_folder_path, aligned_doc_role, doc_group, role_aligned)``

    Rules when ``strict_fixed=True``:
      1. Syntactically invalid paths (traversal, BiDi, NFKC lookalikes, etc.)
         always raise ``ValueError("invalid_fixed_folder: ...")``.
      2. Empty or ``"/"`` ``folder_path``:
         - If a valid non-``general`` ``doc_role`` is supplied, auto-routes to
           ``/{resolve_doc_group(doc_role)}`` (``role_aligned=False``).
         - Otherwise raises ``ValueError("invalid_fixed_folder: ...")``.
      3. Valid fixed taxonomy folder (``/01-requirements`` .. ``/11-general`` or
         safe nested subfolder):
         - Omitted/unknown/``"general"`` ``doc_role`` receives
           :func:`default_role_for_group` (keeping ``"general"`` for
           ``/11-general``).
         - Matching explicit ``doc_role`` (including legacy ``"spec"`` in
           ``/03-architecture``) is preserved unchanged (``role_aligned=False``).
         - Mismatched explicit ``doc_role`` yields to explicit ``folder_path``:
           storage stays in ``folder_path`` and ``doc_role`` aligns to
           :func:`default_role_for_group` with ``role_aligned=True``.
      4. Non-root paths outside the 11 canonical roots (e.g. ``/docs``,
         ``/specs/auth``, ``/random``, dotdirs) raise
         ``ValueError("invalid_fixed_folder: ...")``.

    When ``strict_fixed=False`` (legacy unregistered projects), non-taxonomy
    paths are preserved normalized without raising.
    """
    raw_role = str(doc_role or "").strip().lower()
    norm_role = normalize_doc_role(raw_role, strict=False)
    has_non_general_role = (raw_role in ALL_DOC_ROLE_IDS) and (raw_role != GENERAL_ROLE_ID)
    had_unknown_role = bool(raw_role and raw_role not in ALL_DOC_ROLE_IDS)

    raw_folder = "" if folder_path is None else str(folder_path).strip()
    if raw_folder:
        try:
            norm_folder = normalize_virtual_folder_path(raw_folder, strict=True)
        except ValueError as exc:
            if strict_fixed:
                raise ValueError(f"invalid_fixed_folder: {exc}") from exc
            norm_folder = "/"
    else:
        norm_folder = "/"

    if norm_folder == "/":
        if strict_fixed:
            if has_non_general_role:
                doc_group = resolve_doc_group(norm_role)
                return _GROUP_FOLDER[doc_group], norm_role, doc_group, False
            raise ValueError(
                f"invalid_fixed_folder: {folder_path!r} must be under one of the 11 "
                "canonical taxonomy roots (/01-requirements .. /11-general)"
            )
        return "/", norm_role, resolve_doc_group(norm_role), False

    extracted = _extract_fixed_folder_parts(norm_folder)
    if extracted is not None:
        canon_folder, folder_group = extracted
        if not has_non_general_role:
            aligned_role = (
                GENERAL_ROLE_ID
                if folder_group == GENERAL_GROUP_ID
                else default_role_for_group(folder_group)
            )
            role_aligned = (aligned_role != norm_role) or had_unknown_role
            return canon_folder, aligned_role, folder_group, role_aligned
        if resolve_doc_group(norm_role) == folder_group:
            return canon_folder, norm_role, folder_group, False
        aligned_role = default_role_for_group(folder_group)
        return canon_folder, aligned_role, folder_group, True

    if strict_fixed:
        raise ValueError(
            f"invalid_fixed_folder: {folder_path!r} must be under one of the 11 "
            "canonical taxonomy roots (/01-requirements .. /11-general)"
        )
    return norm_folder, norm_role, resolve_doc_group(norm_role), False


def validate_fixed_folder_for_upload(
    folder_path: Optional[str],
    doc_role: Optional[str] = None,
    *,
    strict: bool = True,
) -> Tuple[str, str, str]:
    """Validate and normalize ``(folder_path, doc_group, doc_role)`` for upload.

    Delegates to :func:`sync_folder_and_role` with ``strict_fixed=strict`` and
    returns ``(normalized_folder_path, doc_group, aligned_doc_role)``.
    Raises ``ValueError("invalid_fixed_folder: ...")`` when ``strict=True`` and
    the folder cannot be validated or auto-routed per ``INV-UPL-01..02``.
    """
    canon_folder, aligned_role, doc_group, _ = sync_folder_and_role(
        folder_path,
        doc_role,
        strict_fixed=strict,
    )
    return canon_folder, doc_group, aligned_role


# ---------------------------------------------------------------------------
# 3. Deterministic Auto-Classification Heuristic (spec §2.3)
# ---------------------------------------------------------------------------

# Rule 1 — folder segment -> group (exact / numbered / common alias segments).
_FOLDER_SEGMENT_GROUP: Dict[str, str] = {
    "01-requirements": "01-requirements",
    "requirement": "01-requirements",
    "requirements": "01-requirements",
    "brd": "01-requirements",
    "prd": "01-requirements",
    "srs": "01-requirements",
    "要件定義": "01-requirements",
    "要件": "01-requirements",
    "要求仕様": "01-requirements",
    "要求定義": "01-requirements",
    "仕様書": "01-requirements",
    "yeu-cau": "01-requirements",
    "yêu-cầu": "01-requirements",
    "nghiep-vu": "01-requirements",
    "nghiệp-vụ": "01-requirements",
    "02-design": "02-design",
    "design": "02-design",
    "ui-ux": "02-design",
    "uiux": "02-design",
    "figma": "02-design",
    "database": "02-design",
    "db": "02-design",
    "基本設計": "02-design",
    "詳細設計": "02-design",
    "外部設計": "02-design",
    "内部設計": "02-design",
    "画面設計": "02-design",
    "db設計": "02-design",
    "設計": "02-design",
    "設計書": "02-design",
    "テーブル定義": "02-design",
    "thiet-ke": "02-design",
    "thiết-kế": "02-design",
    "man-hinh": "02-design",
    "màn-hình": "02-design",
    "csdl": "02-design",
    "03-architecture": "03-architecture",
    "arch": "03-architecture",
    "architecture": "03-architecture",
    "adr": "03-architecture",
    "api": "03-architecture",
    "openapi": "03-architecture",
    "swagger": "03-architecture",
    "spec": "03-architecture",
    "specs": "03-architecture",
    "アーキテクチャ": "03-architecture",
    "方式設計": "03-architecture",
    "技術仕様": "03-architecture",
    "api設計": "03-architecture",
    "if仕様": "03-architecture",
    "kien-truc": "03-architecture",
    "kiến-trúc": "03-architecture",
    "04-development": "04-development",
    "dev": "04-development",
    "development": "04-development",
    "engineering": "04-development",
    "coding": "04-development",
    "開発": "04-development",
    "実装": "04-development",
    "開発規約": "04-development",
    "環境構築": "04-development",
    "phat-trien": "04-development",
    "phát-triển": "04-development",
    "lap-trinh": "04-development",
    "lập-trình": "04-development",
    "05-testing-qa": "05-testing-qa",
    "qa": "05-testing-qa",
    "qc": "05-testing-qa",
    "testing": "05-testing-qa",
    "test": "05-testing-qa",
    "tests": "05-testing-qa",
    "uat": "05-testing-qa",
    "単体テスト": "05-testing-qa",
    "結合テスト": "05-testing-qa",
    "総合テスト": "05-testing-qa",
    "システムテスト": "05-testing-qa",
    "受入テスト": "05-testing-qa",
    "テスト": "05-testing-qa",
    "試験": "05-testing-qa",
    "品質": "05-testing-qa",
    "ut": "05-testing-qa",
    "it": "05-testing-qa",
    "st": "05-testing-qa",
    "kiem-thu": "05-testing-qa",
    "kiểm-thử": "05-testing-qa",
    "test-case": "05-testing-qa",
    "06-user-guide": "06-user-guide",
    "user-guide": "06-user-guide",
    "manual": "06-user-guide",
    "guide": "06-user-guide",
    "guides": "06-user-guide",
    "onboarding": "06-user-guide",
    "faq": "06-user-guide",
    "マニュアル": "06-user-guide",
    "操作手順": "06-user-guide",
    "利用ガイド": "06-user-guide",
    "導入ガイド": "06-user-guide",
    "huong-dan": "06-user-guide",
    "hướng-dẫn": "06-user-guide",
    "tai-lieu-su-dung": "06-user-guide",
    "tài-liệu-sử-dụng": "06-user-guide",
    "07-operations": "07-operations",
    "ops": "07-operations",
    "operations": "07-operations",
    "runbook": "07-operations",
    "runbooks": "07-operations",
    "deploy": "07-operations",
    "deployment": "07-operations",
    "release": "07-operations",
    "releases": "07-operations",
    "運用": "07-operations",
    "運用手順": "07-operations",
    "リリース": "07-operations",
    "移行": "07-operations",
    "構築手順": "07-operations",
    "van-hanh": "07-operations",
    "vận-hành": "07-operations",
    "trien-khai": "07-operations",
    "triển-khai": "07-operations",
    "08-security-compliance": "08-security-compliance",
    "security": "08-security-compliance",
    "compliance": "08-security-compliance",
    "audit": "08-security-compliance",
    "セキュリティ": "08-security-compliance",
    "監査": "08-security-compliance",
    "脆弱性": "08-security-compliance",
    "bao-mat": "08-security-compliance",
    "bảo-mật": "08-security-compliance",
    "kiem-toan": "08-security-compliance",
    "kiểm-toán": "08-security-compliance",
    "09-project-management": "09-project-management",
    "pm": "09-project-management",
    "management": "09-project-management",
    "project": "09-project-management",
    "meeting": "09-project-management",
    "meetings": "09-project-management",
    "handover": "09-project-management",
    "プロジェクト管理": "09-project-management",
    "進捗": "09-project-management",
    "議事録": "09-project-management",
    "引継ぎ": "09-project-management",
    "引き継ぎ": "09-project-management",
    "課題管理": "09-project-management",
    "スケジュール": "09-project-management",
    "quan-ly": "09-project-management",
    "quản-lý": "09-project-management",
    "bien-ban": "09-project-management",
    "biên-bản": "09-project-management",
    "ban-giao": "09-project-management",
    "bàn-giao": "09-project-management",
    "10-client-qa": "10-client-qa",
    "client-qa": "10-client-qa",
    "clarification": "10-client-qa",
    "clarifications": "10-client-qa",
    "qna": "10-client-qa",
    "qa-log": "10-client-qa",
    "質疑": "10-client-qa",
    "質疑応答": "10-client-qa",
    "質問": "10-client-qa",
    "確認事項": "10-client-qa",
    "お客様確認": "10-client-qa",
    "hoi-dap": "10-client-qa",
    "hỏi-đáp": "10-client-qa",
    "khach-hang": "10-client-qa",
    "khách-hàng": "10-client-qa",
    "11-general": "11-general",
    "general": "11-general",
}

_FOLDER_MATCH_CONFIDENCE = 0.92

# Rule 2 — filename keyword -> (doc_role, confidence). Ordered most-specific
# first so that e.g. `screen_spec` wins over the generic `spec` alias.
# NOTE: `\b` is NOT used below — Python treats `_` as a word character, so
# `\bbrd\b` would fail on `BRD_v1.docx`. Instead, alphanumeric lookarounds
# make `_`, `-`, `.` and spaces all valid token separators.
_FILENAME_ROLE_RULES: Tuple[Tuple[str, str, float], ...] = (
    # 01-requirements
    (r"user[\s._-]*stor(?:y|ies)|(?<![A-Za-z0-9])us[-_]\d+(?![A-Za-z0-9])", "user_story", 0.90),
    (r"change[\s._-]*request|(?<![A-Za-z0-9])cr[-_]\d+(?![A-Za-z0-9])", "change_request", 0.90),
    (r"(?<![A-Za-z0-9])brd(?![A-Za-z0-9])", "brd", 0.90),
    (r"(?<![A-Za-z0-9])prd(?![A-Za-z0-9])", "prd", 0.90),
    (r"(?<![A-Za-z0-9])srs(?![A-Za-z0-9])|要件定義|要求仕様|yeu[\s._-]*cau|yêu[\s._-]*cầu", "srs", 0.90),
    # 02-design (specific patterns before generic `spec`)
    (r"ui[\s._-]*ux|wireframe|mockup|figma", "ui_ux_design", 0.88),
    (r"screen[\s._-]*spec|screen[-_]|画面設計|画面遷移|thiet[\s._-]*ke[\s._-]*man[\s._-]*hinh|thiết[\s._-]*kế[\s._-]*màn[\s._-]*hình", "screen_spec", 0.90),
    (r"db[\s._-]*design|db設計|テーブル定義|(?<![A-Za-z0-9])erd(?![A-Za-z0-9])|schema|data[\s._-]*dict|thiet[\s._-]*ke[\s._-]*csdl|thiết[\s._-]*kế[\s._-]*csdl", "db_design", 0.90),
    (r"system[\s._-]*design|基本設計|外部設計|詳細設計|内部設計|(?<![A-Za-z0-9])hld(?![A-Za-z0-9])|(?<![A-Za-z0-9])lld(?![A-Za-z0-9])|(?<![A-Za-z0-9])sdd(?![A-Za-z0-9])|thiet[\s._-]*ke|thiết[\s._-]*kế", "system_design", 0.88),
    # 03-architecture
    (r"(?<![A-Za-z0-9])adr[-_ ]?\d*|decision[\s._-]*record", "adr", 0.90),
    (r"openapi|swagger|api[\s._-]*contract|api[\s._-]*spec|graphql", "api_contract", 0.90),
    (r"tech[\s._-]*spec|(?<![A-Za-z0-9])rfc[-_ ]?\d*|(?<![A-Za-z0-9])spec(?![A-Za-z0-9])", "tech_spec", 0.85),
    (r"(?<![A-Za-z0-9])arch(?![A-Za-z0-9])|architecture|topology", "architecture", 0.85),
    # 04-development
    (r"coding[\s._-]*guide|style[\s._-]*guide|convention", "coding_guideline", 0.88),
    (r"(?<![A-Za-z0-9])setup(?![A-Za-z0-9])|install|getting[\s._-]*started|local[\s._-]*dev", "setup_guide", 0.85),
    (r"(?<![A-Za-z0-9])module(?![A-Za-z0-9])|component|readme", "module_doc", 0.85),
    # 05-testing-qa (specific JP/EN plan & UAT rules before generic test case rules)
    (r"(?<![A-Za-z0-9])uat(?![A-Za-z0-9])|受入テスト", "uat_report", 0.90),
    (r"check[\s._-]*list|checklist", "checklist", 0.90),
    (r"test[\s._-]*plan|test[\s._-]*strategy|テスト計画|ke[\s._-]*hoach[\s._-]*kiem[\s._-]*thu|kế[\s._-]*hoạch[\s._-]*kiểm[\s._-]*thử", "test_plan", 0.90),
    (r"test[\s._-]*case|(?<![A-Za-z0-9])tc[-_]\d+(?![A-Za-z0-9])|単体テスト|結合テスト|テスト仕様|テストケース|kiem[\s._-]*thu|kiểm[\s._-]*thử", "test_case", 0.90),
    # 06-user-guide
    (r"admin[\s._-]*guide|operator[\s._-]*guide", "admin_guide", 0.90),
    (r"onboarding", "onboarding_guide", 0.90),
    (r"(?<![A-Za-z0-9])faq(?![A-Za-z0-9])", "faq", 0.90),
    (r"user[\s._-]*guide|user[\s._-]*manual|handbook|huong[\s._-]*dan[\s._-]*su[\s._-]*dung|hướng[\s._-]*dẫn[\s._-]*sử[\s._-]*dụng", "user_guide", 0.90),
    # 07-operations
    (r"release[\s._-]*note|(?<![A-Za-z0-9])changelog(?![A-Za-z0-9])", "release_notes", 0.90),
    (r"deploy|cicd|helm|docker", "deployment_guide", 0.85),
    (r"runbook|playbook|(?<![A-Za-z0-9])sop(?![A-Za-z0-9])|incident|運用手順|van[\s._-]*hanh|vận[\s._-]*hành", "runbook", 0.90),
    # 08-security-compliance
    (r"audit[\s._-]*report|pentest|soc\s?2|iso\s?27001|vuln", "audit_report", 0.90),
    (r"security[\s._-]*policy|infosec|(?<![A-Za-z0-9])dlp(?![A-Za-z0-9])|rbac[\s._-]*policy", "security_policy", 0.90),
    # 09-project-management
    (r"meeting|minutes|(?<![A-Za-z0-9])mom(?![A-Za-z0-9])|standup|retro|議事録|bien[\s._-]*ban|biên[\s._-]*bản", "meeting_notes", 0.88),
    (r"handover|transition|(?<![A-Za-z0-9])kt[-_ ]|引き継ぎ|引継|ban[\s._-]*giao|bàn[\s._-]*giao", "handover", 0.88),
    (r"project[\s._-]*plan|roadmap|schedule|milestone|(?<![A-Za-z0-9])wbs(?![A-Za-z0-9])", "project_plan", 0.88),
    # 10-client-qa
    (r"client[\s._-]*decision|decision[\s._-]*log", "client_decision", 0.90),
    (r"clarification|(?<![A-Za-z0-9])confirm", "clarification", 0.88),
    (r"q[\s._-]*&[\s._-]*a|qa[\s._-]*log|(?<![A-Za-z0-9])qna(?![A-Za-z0-9])|question|質疑|質問表|hoi[\s._-]*dap|hỏi[\s._-]*đáp", "qa_log", 0.90),
)

_FILENAME_COMPILED: Tuple[Tuple["re.Pattern[str]", str, float], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), role, conf)
    for (pattern, role, conf) in _FILENAME_ROLE_RULES
)

_CUSTOM_FOLDER_CONFIDENCE = 0.98
_MAX_CUSTOM_FOLDER_MAPPINGS = 100
_MAX_CUSTOM_FOLDER_PATTERN_LEN = 256
_NUMERIC_SEGMENT_PREFIX_RE = re.compile(r"^\d+[-_.\s]+")
_FALLBACK_CONFIDENCE = 0.25


def normalize_custom_folder_mapping(raw: Any) -> Dict[str, str]:
    """Validate and normalize a custom per-project ``{folder_pattern: doc_group_id}`` map.

    * Accepts ``None`` (returns ``{}``), a JSON object string, or a ``dict``.
    * Enforces max 100 entries.
    * Converts backslashes to ``/``, strips surrounding whitespace and leading/trailing ``/``.
    * Rejects empty patterns, ``..`` segments, control/NUL/BiDi/format chars,
      NFKC lookalike dots/separators, Windows drive prefixes, UNC paths, and
      target group IDs outside :data:`ALL_DOC_GROUP_IDS`.
    """
    if raw is None:
        return {}
    data: Any = raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return {}
        import json

        try:
            data = json.loads(stripped)
        except Exception as exc:
            raise ValueError(f"Invalid folder_mapping JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(
            "folder_mapping must be a JSON object mapping folder patterns to doc group IDs"
        )
    if len(data) > _MAX_CUSTOM_FOLDER_MAPPINGS:
        raise ValueError(
            f"folder_mapping exceeds maximum of {_MAX_CUSTOM_FOLDER_MAPPINGS} entries"
        )

    cleaned: Dict[str, str] = {}
    for raw_key, raw_val in data.items():
        if not isinstance(raw_key, str) or not isinstance(raw_val, str):
            raise ValueError("folder_mapping keys and values must be strings")
        key_text = raw_key.replace("\\", "/").strip()
        if any(
            ord(ch) < 32
            or ord(ch) == 127
            or ch in _FORBIDDEN_UNICODE_CHARS
            or unicodedata.category(ch) == "Cf"
            for ch in key_text
        ):
            raise ValueError(f"Invalid folder_mapping pattern: {raw_key!r}")
        key_nfkc = unicodedata.normalize("NFKC", key_text)
        if "\\" in key_nfkc:
            raise ValueError(f"Invalid folder_mapping pattern: {raw_key!r}")
        if (
            re.match(r"^[A-Za-z]:", key_text)
            or re.match(r"^[A-Za-z]:", key_nfkc)
            or key_text.startswith("//")
            or key_nfkc.startswith("//")
        ):
            raise ValueError(f"Invalid folder_mapping pattern: {raw_key!r}")

        parts = []
        for raw_seg in key_text.strip("/").split("/"):
            seg = raw_seg.strip()
            if not seg:
                continue
            seg_nfkc = unicodedata.normalize("NFKC", seg)
            if seg in (".", "..") or seg_nfkc in (".", "..") or "/" in seg_nfkc or "\\" in seg_nfkc:
                raise ValueError(f"Invalid folder_mapping pattern: {raw_key!r}")
            parts.append(unicodedata.normalize("NFC", seg))
        pattern = "/".join(parts)
        if not pattern or len(pattern) > _MAX_CUSTOM_FOLDER_PATTERN_LEN:
            raise ValueError(f"Invalid folder_mapping pattern: {raw_key!r}")

        target_group = unicodedata.normalize("NFC", raw_val.strip()).lower()
        if target_group not in ALL_DOC_GROUP_IDS:
            raise ValueError(
                f"Unknown doc group ID in folder_mapping for {pattern!r}: {raw_val!r}"
            )
        cleaned[pattern] = target_group
    return cleaned


def _match_custom_folder_mapping(
    rel_path: str,
    custom_folder_mappings: Optional[Dict[str, str]],
) -> Optional[Tuple[str, str]]:
    """Match parent directory against custom mappings (longest prefix/segment wins)."""
    if not custom_folder_mappings or not isinstance(custom_folder_mappings, dict):
        return None
    parent_dir = rel_path.rsplit("/", 1)[0].strip("/") if "/" in rel_path else ""
    if not parent_dir:
        return None
    parent_norm = unicodedata.normalize("NFC", parent_dir).lower()
    parent_segs = [s for s in parent_norm.split("/") if s]
    if not parent_segs:
        return None

    best_score: Optional[Tuple[int, int]] = None
    best_match: Optional[Tuple[str, str]] = None

    for raw_pattern, raw_group in custom_folder_mappings.items():
        if not isinstance(raw_pattern, str) or not isinstance(raw_group, str):
            continue
        group_id = raw_group.strip().lower()
        if group_id not in ALL_DOC_GROUP_IDS:
            continue
        clean_pattern = unicodedata.normalize("NFC", raw_pattern.replace("\\", "/").strip().strip("/"))
        if not clean_pattern:
            continue
        pat_norm = clean_pattern.lower()
        pat_segs = [s for s in pat_norm.split("/") if s]
        if not pat_segs:
            continue

        is_prefix = parent_norm == pat_norm or parent_norm.startswith(pat_norm + "/")
        matched = is_prefix
        if not matched:
            seg_len = len(pat_segs)
            if seg_len <= len(parent_segs):
                for idx in range(len(parent_segs) - seg_len + 1):
                    if parent_segs[idx : idx + seg_len] == pat_segs:
                        matched = True
                        break
        if not matched:
            continue

        score = (len(pat_norm), 1 if is_prefix else 0)
        if best_score is None or score > best_score:
            best_score = score
            best_match = (group_id, clean_pattern)

    return best_match


def _match_folder_group(rel_path: str) -> Optional[Tuple[str, str]]:
    """Deepest parent folder segment match -> (group_id, segment)."""
    segments = [s for s in rel_path.replace("\\", "/").split("/") if s not in ("", ".", "..")]
    for segment in reversed(segments[:-1] if segments else []):
        raw = unicodedata.normalize("NFC", segment.strip()).lower()
        key = raw.replace("_", "-").replace(" ", "-")
        group = _FOLDER_SEGMENT_GROUP.get(key)
        if not group:
            stripped = _NUMERIC_SEGMENT_PREFIX_RE.sub("", raw).replace("_", "-").replace(" ", "-").strip("-")
            if stripped:
                group = _FOLDER_SEGMENT_GROUP.get(stripped)
        if group:
            return group, segment
    return None


def _match_filename_role(filename: str) -> Optional[Tuple[str, float, str]]:
    """Filename keyword match -> (doc_role, confidence, matched token)."""
    norm_name = unicodedata.normalize("NFC", filename)
    for pattern, role, conf in _FILENAME_COMPILED:
        m = pattern.search(norm_name)
        if m:
            return role, conf, m.group(0).strip()
    return None


def classify_document_path(
    relative_path: str,
    *,
    custom_folder_mappings: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Deterministic heuristic classifier (spec §2.2/§2.3).

    Checks ``custom_folder_mappings`` first (longest prefix/segment match,
    confidence 0.98), then filename tokens (confidence 0.85–0.90), then
    built-in parent folder segments (confidence 0.92), falling back to
    ``11-general`` / ``general`` (confidence 0.25). Returns::

        {
            "suggested_doc_group": "02-design",
            "suggested_doc_role": "db_design",
            "suggested_folder_path": "/02-design",
            "confidence": 0.9,
            "matched_rule": "filename:erd",
        }
    """
    rel_path = normalize_virtual_folder_path(relative_path, strict=False)
    filename = rel_path.rsplit("/", 1)[-1] if rel_path != "/" else ""
    # Strip common document extensions for keyword matching.
    stem = re.sub(r"\.[A-Za-z0-9]{1,8}$", "", filename)

    file_hit = _match_filename_role(stem or filename)
    custom_hit = _match_custom_folder_mapping(rel_path, custom_folder_mappings)
    if custom_hit:
        custom_group, matched_pattern = custom_hit
        role = (
            file_hit[0]
            if (file_hit and _ROLE_TO_GROUP[file_hit[0]] == custom_group)
            else GENERAL_ROLE_ID
        )
        return {
            "suggested_doc_group": custom_group,
            "suggested_doc_role": role,
            "suggested_folder_path": _GROUP_FOLDER[custom_group],
            "confidence": _CUSTOM_FOLDER_CONFIDENCE,
            "matched_rule": f"custom_folder:{matched_pattern}",
        }

    folder_hit = _match_folder_group(rel_path)

    if file_hit:
        role, file_conf, token = file_hit
        role_group = _ROLE_TO_GROUP[role]
        # Generic low-confidence filenames (e.g. bare spec.md, arch.md,
        # module.md, setup.md, deploy.md) must not override a stronger
        # non-general folder match from a different group.
        if (
            folder_hit
            and role_group != folder_hit[0]
            and file_conf <= 0.85
            and folder_hit[0] != GENERAL_GROUP_ID
        ):
            group, segment = folder_hit
            return {
                "suggested_doc_group": group,
                "suggested_doc_role": GENERAL_ROLE_ID,
                "suggested_folder_path": _GROUP_FOLDER[group],
                "confidence": _FOLDER_MATCH_CONFIDENCE,
                "matched_rule": f"folder:{segment}",
            }
        # A filename match is more specific than a broad folder category and
        # therefore supplies the role, group, and confidence.  This is also
        # what lets a filename refine a folder-derived suggestion.
        return {
            "suggested_doc_group": role_group,
            "suggested_doc_role": role,
            "suggested_folder_path": _GROUP_FOLDER[role_group],
            "confidence": file_conf,
            "matched_rule": f"filename:{token}",
        }

    if folder_hit:
        group, segment = folder_hit
        return {
            "suggested_doc_group": group,
            "suggested_doc_role": GENERAL_ROLE_ID,
            "suggested_folder_path": _GROUP_FOLDER[group],
            "confidence": _FOLDER_MATCH_CONFIDENCE,
            "matched_rule": f"folder:{segment}",
        }

    return {
        "suggested_doc_group": GENERAL_GROUP_ID,
        "suggested_doc_role": GENERAL_ROLE_ID,
        "suggested_folder_path": _GROUP_FOLDER[GENERAL_GROUP_ID],
        "confidence": _FALLBACK_CONFIDENCE,
        "matched_rule": "fallback:general",
    }


def auto_classify_document(
    relative_path: str,
    filename: Optional[str] = None,
    *,
    custom_folder_mappings: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Convenience wrapper around :func:`classify_document_path`.

    ``filename`` may be supplied separately (e.g. from a server scan row);
    it overrides the trailing segment of ``relative_path``.
    """
    if filename:
        rel_path = normalize_virtual_folder_path(relative_path, strict=False)
        name = str(filename).replace("\\", "/").strip("/")
        # Callers use both forms in practice: a complete relative file path
        # plus its basename, or a directory path plus a separate filename.
        # Preserve the directory in either form.
        if rel_path.rsplit("/", 1)[-1].lower() == name.lower():
            combined = rel_path
        else:
            combined = f"{rel_path.rstrip('/')}/{name}" if rel_path != "/" else name
        return classify_document_path(combined, custom_folder_mappings=custom_folder_mappings)
    return classify_document_path(relative_path, custom_folder_mappings=custom_folder_mappings)


# ---------------------------------------------------------------------------
# 3b. Flexible Multi-Layer KB & Document Layout
# ---------------------------------------------------------------------------

VALID_KB_LAYERS: Tuple[str, ...] = ("source", "docs", "tests", "ignore")
_VALID_KB_LAYERS_SET: FrozenSet[str] = frozenset(VALID_KB_LAYERS)

KB_PRUNED_DIR_NAMES: FrozenSet[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        "dist",
        "build",
        "out",
        "out-tsc",
        "target",
        "bin",
        "obj",
        "vendor",
        "coverage",
        ".next",
        ".nuxt",
        ".turbo",
        "worktrees",
        "graphify-out",
        "wwwroot",
        ".idea",
        ".vscode",
        ".codegraph",
    }
)

_KB_IGNORE_DIR_NAMES: FrozenSet[str] = KB_PRUNED_DIR_NAMES | frozenset(
    {
        "test-results",
        "playwright-report",
        "tmp",
        "temp",
        "logs",
        "log",
        "backups",
        "backup",
        "cache",
        ".cache",
        "artifacts",
    }
)

_KB_DOCS_DIR_NAMES: FrozenSet[str] = frozenset(
    {
        "doc",
        "docs",
        "documentation",
        "spec",
        "specs",
        "design-system",
        "design",
        "designs",
        "adr",
        "adrs",
        "rfc",
        "rfcs",
        "wiki",
        "notes",
        "handbook",
        "manual",
        "manuals",
        "guide",
        "guides",
        "requirements",
        "architecture",
        "runbook",
        "runbooks",
        "tasks",
        "plans",
        "reports",
        "reviews",
    }
)

_KB_TESTS_DIR_NAMES: FrozenSet[str] = frozenset(
    {
        "test",
        "tests",
        "__tests__",
        "spec-tests",
        "e2e",
        "integration-tests",
        "unit-tests",
        "qa",
        "qc",
        "uat",
        "cypress",
    }
)

_KB_ROOT_DOC_EXTENSIONS: FrozenSet[str] = frozenset(
    {".md", ".xlsx", ".docx", ".pdf", ".xls", ".doc", ".pptx", ".ppt", ".rst"}
)

_KB_DOC_EXTENSIONS: FrozenSet[str] = _KB_ROOT_DOC_EXTENSIONS | frozenset(
    {".mdx", ".txt", ".csv", ".odt", ".ods", ".odp", ".rtf"}
)

_KB_CODE_EXTENSIONS: FrozenSet[str] = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".cs",
        ".fs",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".kts",
        ".rb",
        ".php",
        ".c",
        ".cpp",
        ".cc",
        ".cxx",
        ".h",
        ".hpp",
        ".swift",
        ".scala",
        ".sql",
        ".sh",
        ".bash",
        ".zsh",
        ".ps1",
        ".vue",
        ".svelte",
        ".dart",
        ".lua",
        ".r",
        ".yaml",
        ".yml",
        ".toml",
        ".json",
        ".xml",
        ".csproj",
        ".sln",
        ".prisma",
        ".graphql",
        ".proto",
        ".css",
        ".scss",
        ".less",
        ".html",
    }
)

_KB_CUSTOM_GROUP_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_KB_MAX_ENTRIES = 100
_KB_MAX_EXCLUDED_DIRS = 100
_KB_MAX_PATH_LEN = 256
_KB_MAX_LABEL_LEN = 80
_KB_DEFAULT_MAX_DOC_FILES = 500
_KB_DEFAULT_MAX_SOURCE_FILES = 2000
_KB_MAX_DOC_FILES_LIMIT = 20000
_KB_MAX_SOURCE_FILES_LIMIT = 50000


def _has_forbidden_control_chars(text: str) -> bool:
    return any(
        ord(ch) < 32
        or ord(ch) == 127
        or ch in _FORBIDDEN_UNICODE_CHARS
        or unicodedata.category(ch) == "Cf"
        for ch in text
    )


def _normalize_kb_rel_path(raw_path: Any, *, allow_root: bool = True) -> str:
    """Validate and normalize a relative KB layout path (rejects traversal & abs paths)."""
    if not isinstance(raw_path, str):
        raise ValueError(f"Invalid kb_layout path: {raw_path!r}")
    text = raw_path.strip()
    if not text:
        raise ValueError(f"Invalid kb_layout path: {raw_path!r}")
    if _has_forbidden_control_chars(text):
        raise ValueError(f"Invalid kb_layout path (control chars): {raw_path!r}")

    text_posix = text.replace("\\", "/")
    text_nfkc = unicodedata.normalize("NFKC", text_posix)
    if "\\" in text_nfkc:
        raise ValueError(f"Invalid kb_layout path: {raw_path!r}")
    if (
        text_posix.startswith("/")
        or text_nfkc.startswith("/")
        or re.match(r"^[A-Za-z]:", text_posix)
        or re.match(r"^[A-Za-z]:", text_nfkc)
    ):
        raise ValueError(f"Absolute paths are not allowed in kb_layout: {raw_path!r}")

    parts: List[str] = []
    for raw_seg in text_posix.split("/"):
        seg = raw_seg.strip()
        if seg in ("", "."):
            continue
        seg_nfkc = unicodedata.normalize("NFKC", seg)
        if seg == ".." or seg_nfkc in (".", "..") or "/" in seg_nfkc or "\\" in seg_nfkc:
            raise ValueError(f"Path traversal is not allowed in kb_layout: {raw_path!r}")
        parts.append(unicodedata.normalize("NFC", seg))

    if not parts:
        if allow_root:
            return "."
        raise ValueError(f"Invalid kb_layout path: {raw_path!r}")
    normalized = "/".join(parts)
    if len(normalized) > _KB_MAX_PATH_LEN:
        raise ValueError(f"kb_layout path exceeds {_KB_MAX_PATH_LEN} chars: {raw_path!r}")
    return normalized


def _normalize_kb_doc_group(raw_group: Any) -> str:
    if raw_group is None:
        return "auto"
    if not isinstance(raw_group, str):
        raise ValueError(f"Invalid kb_layout doc_group: {raw_group!r}")
    if _has_forbidden_control_chars(raw_group):
        raise ValueError(f"Invalid kb_layout doc_group: {raw_group!r}")
    slug = unicodedata.normalize("NFC", raw_group.strip()).lower()
    if not slug or slug == "auto":
        return "auto"
    if slug in ALL_DOC_GROUP_IDS or _KB_CUSTOM_GROUP_SLUG_RE.match(slug):
        return slug
    raise ValueError(
        f"Invalid kb_layout doc_group {raw_group!r}: must be 'auto', a canonical "
        "doc group ID, or a slug matching ^[a-z0-9][a-z0-9_-]{0,47}$"
    )


def _coerce_kb_bool(raw_val: Any, default: bool, field_name: str) -> bool:
    if raw_val is None:
        return default
    if isinstance(raw_val, bool):
        return raw_val
    if isinstance(raw_val, int) and raw_val in (0, 1):
        return bool(raw_val)
    raise ValueError(f"kb_layout field {field_name!r} must be a boolean")


def _coerce_kb_int(raw_val: Any, default: int, min_val: int, max_val: int, field_name: str) -> int:
    if raw_val is None:
        return default
    if isinstance(raw_val, bool) or not isinstance(raw_val, int):
        raise ValueError(f"kb_layout field {field_name!r} must be an integer")
    if raw_val < min_val or raw_val > max_val:
        raise ValueError(
            f"kb_layout field {field_name!r} must be between {min_val} and {max_val}"
        )
    return raw_val


def normalize_kb_layout_config(raw: Any) -> Dict[str, Any]:
    """Validate and normalize a flexible multi-layer KB & document layout config.

    Schema::

        {
            "entries": [
                {
                    "path": str,             # "." or safe relative POSIX path
                    "layer": str,            # "source" | "docs" | "tests" | "ignore"
                    "doc_group": str,        # "auto", canonical group ID, or custom slug
                    "custom_label": str,     # optional display label (<= 80 chars)
                    "preserve_folder": bool,
                    "enabled": bool,
                }
            ],
            "preserve_doc_folders": bool,
            "skip_heavy_ocr": bool,
            "max_doc_files": int,
            "max_source_files": int,
            "excluded_dirs": list[str],
        }

    Raises ``ValueError`` on invalid JSON/types, path traversal (``..``),
    absolute paths, NUL/control/BiDi characters, invalid layers/doc_groups,
    or more than 100 entries.
    """
    default_cfg: Dict[str, Any] = {
        "entries": [],
        "preserve_doc_folders": True,
        "skip_heavy_ocr": True,
        "max_doc_files": _KB_DEFAULT_MAX_DOC_FILES,
        "max_source_files": _KB_DEFAULT_MAX_SOURCE_FILES,
        "excluded_dirs": [],
    }
    if raw is None:
        return default_cfg

    data: Any = raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return default_cfg
        try:
            data = json.loads(stripped)
        except Exception as exc:
            raise ValueError(f"Invalid kb_layout JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError("kb_layout must be a JSON object")

    raw_entries = data.get("entries")
    if raw_entries is None:
        raw_entries = []
    if not isinstance(raw_entries, list):
        raise ValueError("kb_layout.entries must be a list")
    if len(raw_entries) > _KB_MAX_ENTRIES:
        raise ValueError(
            f"kb_layout.entries exceeds maximum of {_KB_MAX_ENTRIES} entries"
        )

    preserve_doc_folders = _coerce_kb_bool(
        data.get("preserve_doc_folders"), True, "preserve_doc_folders"
    )
    skip_heavy_ocr = _coerce_kb_bool(
        data.get("skip_heavy_ocr"), True, "skip_heavy_ocr"
    )
    max_doc_files = _coerce_kb_int(
        data.get("max_doc_files"),
        _KB_DEFAULT_MAX_DOC_FILES,
        1,
        _KB_MAX_DOC_FILES_LIMIT,
        "max_doc_files",
    )
    max_source_files = _coerce_kb_int(
        data.get("max_source_files"),
        _KB_DEFAULT_MAX_SOURCE_FILES,
        1,
        _KB_MAX_SOURCE_FILES_LIMIT,
        "max_source_files",
    )

    entries_by_path: Dict[str, Dict[str, Any]] = {}
    for item in raw_entries:
        if not isinstance(item, dict):
            raise ValueError("Each kb_layout entry must be an object")
        norm_path = _normalize_kb_rel_path(item.get("path"), allow_root=True)
        raw_layer = item.get("layer")
        if not isinstance(raw_layer, str) or _has_forbidden_control_chars(raw_layer):
            raise ValueError(f"Invalid kb_layout layer for {norm_path!r}: {raw_layer!r}")
        layer = raw_layer.strip().lower()
        if layer not in _VALID_KB_LAYERS_SET:
            raise ValueError(
                f"Invalid kb_layout layer for {norm_path!r}: {raw_layer!r} "
                f"(expected one of {VALID_KB_LAYERS})"
            )
        doc_group = _normalize_kb_doc_group(item.get("doc_group"))
        raw_label = item.get("custom_label", "")
        if raw_label is None:
            custom_label = ""
        elif not isinstance(raw_label, str):
            raise ValueError(f"Invalid kb_layout custom_label for {norm_path!r}")
        else:
            if _has_forbidden_control_chars(raw_label):
                raise ValueError(
                    f"Invalid kb_layout custom_label for {norm_path!r}: control chars forbidden"
                )
            custom_label = unicodedata.normalize("NFC", raw_label.strip())
            if len(custom_label) > _KB_MAX_LABEL_LEN:
                raise ValueError(
                    f"kb_layout custom_label for {norm_path!r} exceeds {_KB_MAX_LABEL_LEN} chars"
                )
        preserve_folder = _coerce_kb_bool(
            item.get("preserve_folder"), preserve_doc_folders, "preserve_folder"
        )
        enabled = _coerce_kb_bool(item.get("enabled"), True, "enabled")
        entries_by_path[norm_path] = {
            "path": norm_path,
            "layer": layer,
            "doc_group": doc_group,
            "custom_label": custom_label,
            "preserve_folder": preserve_folder,
            "enabled": enabled,
        }

    raw_excluded = data.get("excluded_dirs")
    if raw_excluded is None:
        excluded_dirs: List[str] = []
    elif not isinstance(raw_excluded, list):
        raise ValueError("kb_layout.excluded_dirs must be a list of strings")
    else:
        if len(raw_excluded) > _KB_MAX_EXCLUDED_DIRS:
            raise ValueError(
                f"kb_layout.excluded_dirs exceeds maximum of {_KB_MAX_EXCLUDED_DIRS} entries"
            )
        seen_excl: Set[str] = set()
        excluded_dirs = []
        for raw_dir in raw_excluded:
            norm_dir = _normalize_kb_rel_path(raw_dir, allow_root=False)
            key = norm_dir.lower()
            if key not in seen_excl:
                seen_excl.add(key)
                excluded_dirs.append(norm_dir)

    return {
        "entries": list(entries_by_path.values()),
        "preserve_doc_folders": preserve_doc_folders,
        "skip_heavy_ocr": skip_heavy_ocr,
        "max_doc_files": max_doc_files,
        "max_source_files": max_source_files,
        "excluded_dirs": excluded_dirs,
    }


def _classify_kb_dir_name(dir_name: str) -> Optional[str]:
    low = dir_name.strip().lower()
    if low in _KB_IGNORE_DIR_NAMES:
        return "ignore"
    if (
        low in _KB_TESTS_DIR_NAMES
        or low.endswith(".tests")
        or low.endswith("-tests")
        or low.endswith("_tests")
    ):
        return "tests"
    if low in _KB_DOCS_DIR_NAMES or low.endswith("-docs") or low.endswith("_docs"):
        return "docs"
    return None


def _count_dir_files_bounded(
    dir_path: Path,
    *,
    max_subdepth: int = 2,
    max_files: int = 300,
) -> Tuple[int, int, int]:
    """Count (file_count, doc_count, code_count) safely without symlinks or pruned dirs."""
    file_count = 0
    doc_count = 0
    code_count = 0
    stack: List[Tuple[str, int]] = [(str(dir_path), 0)]
    while stack and file_count < max_files:
        cur_dir, cur_depth = stack.pop()
        try:
            with os.scandir(cur_dir) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_file(follow_symlinks=False):
                            file_count += 1
                            ext = os.path.splitext(entry.name)[1].lower()
                            if ext in _KB_DOC_EXTENSIONS:
                                doc_count += 1
                            elif ext in _KB_CODE_EXTENSIONS:
                                code_count += 1
                            if file_count >= max_files:
                                break
                        elif (
                            cur_depth < max_subdepth
                            and entry.is_dir(follow_symlinks=False)
                        ):
                            name = entry.name
                            if name.startswith(".") or name.lower() in _KB_IGNORE_DIR_NAMES:
                                continue
                            stack.append((entry.path, cur_depth + 1))
                    except OSError:
                        continue
        except OSError:
            continue
    return file_count, doc_count, code_count


def _suggest_kb_doc_group(rel_path: str, layer: str) -> str:
    if layer == "tests":
        return "05-testing-qa"
    if layer == "docs":
        match = _match_folder_group(f"{rel_path}/placeholder.md")
        if match:
            return match[0]
    return "auto"


def auto_discover_kb_layout(
    root_path: Path,
    *,
    max_depth: int = 2,
    max_entries: int = 40,
) -> Dict[str, Any]:
    """Fast top-down repository layout discovery pruning ``KB_PRUNED_DIR_NAMES`` & symlinks.

    Returns a validated KB layout payload enriched with per-entry counts
    (``file_count``, ``doc_count``, ``code_count``), ``root_path``,
    ``pruned_dirs``, and ``discovery_ms``.
    """
    t0 = time.perf_counter()
    root = Path(root_path).resolve()
    if not root.exists() or not root.is_dir():
        raise ValueError(f"KB discovery root is not an existing directory: {root_path}")

    eff_max_depth = max(0, min(int(max_depth), 4))
    eff_max_entries = max(1, min(int(max_entries), _KB_MAX_ENTRIES))

    root_entry: Optional[Dict[str, Any]] = None
    top_docs: List[Dict[str, Any]] = []
    top_source: List[Dict[str, Any]] = []
    top_tests: List[Dict[str, Any]] = []
    top_ignore: List[Dict[str, Any]] = []
    sub_special_docs: List[Dict[str, Any]] = []
    sub_special_tests: List[Dict[str, Any]] = []
    sub_docs: List[Dict[str, Any]] = []
    pruned_dirs: Set[str] = set()
    top_layer_map: Dict[str, str] = {}

    for dirpath, dirs, filenames in os.walk(str(root), topdown=True, followlinks=False):
        rel_raw = os.path.relpath(dirpath, str(root))
        rel_norm = "." if rel_raw == "." else rel_raw.replace("\\", "/")
        depth = 0 if rel_norm == "." else rel_norm.count("/") + 1

        if depth == 0:
            root_doc_count = 0
            root_code_count = 0
            root_has_qualifying_doc = False
            for fname in filenames:
                fpath = os.path.join(dirpath, fname)
                try:
                    if os.path.islink(fpath):
                        continue
                except OSError:
                    continue
                ext = os.path.splitext(fname)[1].lower()
                if ext in _KB_ROOT_DOC_EXTENSIONS:
                    root_has_qualifying_doc = True
                    root_doc_count += 1
                elif ext in _KB_DOC_EXTENSIONS:
                    root_doc_count += 1
                elif ext in _KB_CODE_EXTENSIONS:
                    root_code_count += 1
            if root_has_qualifying_doc:
                root_entry = {
                    "path": ".",
                    "layer": "docs",
                    "doc_group": "auto",
                    "custom_label": "Root Docs",
                    "preserve_folder": True,
                    "enabled": True,
                    "file_count": root_doc_count,
                    "doc_count": root_doc_count,
                    "code_count": root_code_count,
                }

        next_dirs: List[str] = []
        for dname in sorted(dirs):
            full_dpath = os.path.join(dirpath, dname)
            try:
                if os.path.islink(full_dpath):
                    continue
            except OSError:
                continue
            dlow = dname.lower()
            if dlow in _KB_IGNORE_DIR_NAMES:
                pruned_dirs.add(dname)
                if depth == 0 and not dname.startswith(".") and dlow != "__pycache__":
                    top_ignore.append(
                        {
                            "path": dname,
                            "layer": "ignore",
                            "doc_group": "auto",
                            "custom_label": dname,
                            "preserve_folder": True,
                            "enabled": True,
                            "file_count": 0,
                            "doc_count": 0,
                            "code_count": 0,
                        }
                    )
                continue
            if dname.startswith("."):
                continue
            if depth < eff_max_depth:
                next_dirs.append(dname)
        dirs[:] = next_dirs

        if depth == 0:
            continue

        dname = os.path.basename(rel_norm)
        f_count, d_count, c_count = _count_dir_files_bounded(
            Path(dirpath),
            max_subdepth=2 if depth == 1 else 1,
            max_files=300,
        )
        name_layer = _classify_kb_dir_name(dname)
        if name_layer == "docs" and dname.lower() == "spec" and c_count > 0 and c_count > d_count * 4:
            # Rails/RSpec/Jasmine `spec/` directories overwhelmingly hold test code, not markdown specs.
            name_layer = "tests"
        if name_layer is not None:
            layer = name_layer
        elif c_count > 0 and d_count <= c_count * 2:
            layer = "source"
        elif d_count > 0 and c_count == 0:
            layer = "docs"
        else:
            layer = "source"

        if depth == 1:
            top_layer_map[rel_norm] = layer
            item = {
                "path": rel_norm,
                "layer": layer,
                "doc_group": _suggest_kb_doc_group(rel_norm, layer),
                "custom_label": dname,
                "preserve_folder": True,
                "enabled": True,
                "file_count": f_count,
                "doc_count": d_count,
                "code_count": c_count,
            }
            if layer == "docs":
                top_docs.append(item)
            elif layer == "tests":
                top_tests.append(item)
            elif layer == "ignore":
                top_ignore.append(item)
            else:
                top_source.append(item)
        else:
            top_seg = rel_norm.split("/", 1)[0]
            parent_layer = top_layer_map.get(top_seg, "source")
            if name_layer == "docs" and parent_layer == "source":
                sub_special_docs.append(
                    {
                        "path": rel_norm,
                        "layer": "docs",
                        "doc_group": _suggest_kb_doc_group(rel_norm, "docs"),
                        "custom_label": rel_norm,
                        "preserve_folder": True,
                        "enabled": True,
                        "file_count": f_count,
                        "doc_count": d_count,
                        "code_count": c_count,
                    }
                )
            elif name_layer == "tests" and parent_layer == "source":
                sub_special_tests.append(
                    {
                        "path": rel_norm,
                        "layer": "tests",
                        "doc_group": _suggest_kb_doc_group(rel_norm, "tests"),
                        "custom_label": rel_norm,
                        "preserve_folder": True,
                        "enabled": True,
                        "file_count": f_count,
                        "doc_count": d_count,
                        "code_count": c_count,
                    }
                )
            elif parent_layer == "docs" and (d_count > 0 or name_layer == "docs"):
                sub_docs.append(
                    {
                        "path": rel_norm,
                        "layer": "docs",
                        "doc_group": _suggest_kb_doc_group(rel_norm, "docs"),
                        "custom_label": rel_norm,
                        "preserve_folder": True,
                        "enabled": True,
                        "file_count": f_count,
                        "doc_count": d_count,
                        "code_count": c_count,
                    }
                )

    # Assemble deterministic high-signal list bounded by eff_max_entries without
    # crowding out top-level ignore directories (e.g. worktrees / graphify-out).
    selected: List[Dict[str, Any]] = []
    if root_entry is not None and len(selected) < eff_max_entries:
        selected.append(root_entry)

    reserved_ignore = top_ignore[: min(len(top_ignore), 8)]
    remaining_budget = max(0, eff_max_entries - len(selected) - len(reserved_ignore))

    for bucket in (top_docs, top_tests, top_source, sub_special_docs, sub_special_tests, sub_docs):
        if remaining_budget <= 0:
            break
        take = bucket[:remaining_budget]
        selected.extend(take)
        remaining_budget -= len(take)

    for ign in reserved_ignore:
        if len(selected) >= eff_max_entries:
            break
        selected.append(ign)

    if len(selected) < eff_max_entries:
        for ign in top_ignore[len(reserved_ignore) :]:
            if len(selected) >= eff_max_entries:
                break
            selected.append(ign)

    discovery_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    sorted_pruned = sorted(pruned_dirs)
    return {
        "entries": selected,
        "preserve_doc_folders": True,
        "skip_heavy_ocr": True,
        "max_doc_files": _KB_DEFAULT_MAX_DOC_FILES,
        "max_source_files": _KB_DEFAULT_MAX_SOURCE_FILES,
        "excluded_dirs": sorted_pruned,
        "pruned_dirs": sorted_pruned,
        "root_path": str(root),
        "discovery_ms": discovery_ms,
    }


def classify_kb_rel_path(
    rel_path: str,
    kb_layout: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Classify a relative workspace path using longest-prefix match against ``kb_layout``.

    Enabled ``"ignore"`` entries are respected first. Returns::

        {
            "layer": "source" | "docs" | "tests" | "ignore",
            "doc_group": str,
            "custom_label": str,
            "preserve_folder": bool,
            "matched_path": Optional[str],
        }
    """
    default_preserve = True
    raw_entries: List[Dict[str, Any]] = []
    excluded_dirs: List[str] = []
    if isinstance(kb_layout, dict):
        default_preserve = bool(kb_layout.get("preserve_doc_folders", True))
        if isinstance(kb_layout.get("entries"), list):
            raw_entries = [e for e in kb_layout["entries"] if isinstance(e, dict)]
        if isinstance(kb_layout.get("excluded_dirs"), list):
            excluded_dirs = [
                str(d).replace("\\", "/").strip().strip("/").lower()
                for d in kb_layout["excluded_dirs"]
                if isinstance(d, str) and d.strip()
            ]

    try:
        norm_rel = _normalize_kb_rel_path(rel_path, allow_root=True)
    except ValueError:
        return {
            "layer": "ignore",
            "doc_group": "auto",
            "custom_label": "",
            "preserve_folder": default_preserve,
            "matched_path": None,
        }

    norm_rel_low = norm_rel.lower()
    is_root_item = "/" not in norm_rel_low

    def _entry_matches(entry_path: str) -> bool:
        ep = entry_path.lower()
        if ep == ".":
            return is_root_item
        return norm_rel_low == ep or norm_rel_low.startswith(ep + "/")

    best_ignore: Optional[Tuple[int, Dict[str, Any], str]] = None
    best_other: Optional[Tuple[int, Dict[str, Any], str]] = None

    for entry in raw_entries:
        if not entry.get("enabled", True):
            continue
        raw_ep = entry.get("path")
        try:
            norm_ep = _normalize_kb_rel_path(raw_ep, allow_root=True)
        except ValueError:
            continue
        layer = str(entry.get("layer") or "").strip().lower()
        if layer not in _VALID_KB_LAYERS_SET:
            continue
        if not _entry_matches(norm_ep):
            continue
        score = 0 if norm_ep == "." else len(norm_ep)
        if layer == "ignore":
            if best_ignore is None or score > best_ignore[0]:
                best_ignore = (score, entry, norm_ep)
        else:
            if best_other is None or score > best_other[0]:
                best_other = (score, entry, norm_ep)

    chosen = best_ignore or best_other
    if chosen is not None:
        _, entry, matched_path = chosen
        return {
            "layer": str(entry.get("layer")).strip().lower(),
            "doc_group": str(entry.get("doc_group") or "auto").strip().lower() or "auto",
            "custom_label": str(entry.get("custom_label") or ""),
            "preserve_folder": bool(entry.get("preserve_folder", default_preserve)),
            "matched_path": matched_path,
        }

    rel_segs = [] if norm_rel_low == "." else norm_rel_low.split("/")
    dir_segs = rel_segs[:-1] if len(rel_segs) > 1 else []
    pruned_low = {d.lower() for d in KB_PRUNED_DIR_NAMES}
    if any(seg in pruned_low for seg in dir_segs):
        return {
            "layer": "ignore",
            "doc_group": "auto",
            "custom_label": "",
            "preserve_folder": default_preserve,
            "matched_path": None,
        }
    for excl in excluded_dirs:
        if "/" in excl:
            if norm_rel_low == excl or norm_rel_low.startswith(excl + "/"):
                return {
                    "layer": "ignore",
                    "doc_group": "auto",
                    "custom_label": "",
                    "preserve_folder": default_preserve,
                    "matched_path": excl,
                }
        elif excl in dir_segs or (is_root_item and norm_rel_low == excl):
            return {
                "layer": "ignore",
                "doc_group": "auto",
                "custom_label": "",
                "preserve_folder": default_preserve,
                "matched_path": excl,
            }

    if any(seg in _KB_TESTS_DIR_NAMES for seg in dir_segs):
        return {
            "layer": "tests",
            "doc_group": "05-testing-qa",
            "custom_label": "",
            "preserve_folder": default_preserve,
            "matched_path": None,
        }
    ext = os.path.splitext(norm_rel_low)[1]
    if ext in _KB_DOC_EXTENSIONS or any(seg in _KB_DOCS_DIR_NAMES for seg in dir_segs):
        return {
            "layer": "docs",
            "doc_group": "auto",
            "custom_label": "",
            "preserve_folder": default_preserve,
            "matched_path": None,
        }
    return {
        "layer": "source",
        "doc_group": "auto",
        "custom_label": "",
        "preserve_folder": default_preserve,
        "matched_path": None,
    }


# ---------------------------------------------------------------------------
# 4. JSON Payload Export (GET /sources/taxonomy)
# ---------------------------------------------------------------------------


def export_taxonomy_payload() -> Dict[str, Any]:
    """JSON-serializable payload for ``GET /sources/taxonomy``."""
    groups = [
        {
            "id": g["id"],
            "folder_path": g["folder_path"],
            "label_en": g["label_en"],
            "label_vi": g["label_vi"],
            "sort_order": g["sort_order"],
            "default_role": default_role_for_group(g["id"]),
            "roles": sorted(_GROUP_ROLES[g["id"]]),
        }
        for g in sorted(DOC_GROUPS, key=lambda g: g["sort_order"])
    ]
    types = [
        {
            "id": t["id"],
            "group_id": t["group_id"],
            "label_en": t["label_en"],
            "label_vi": t["label_vi"],
            "default_folder": t["default_folder"],
            "aliases": sorted(t["aliases"]),
        }
        for t in DOC_TYPES
    ]
    return {
        "groups": groups,
        "types": types,
        # Convenience alias so frontends/tests can read `doc_roles` directly.
        "doc_roles": types,
        "aliases": dict(LEGACY_ROLE_ALIASES),
        "total_groups": len(groups),
        "total_types": len(types),
        "total_doc_roles": len(ALL_DOC_ROLE_IDS),
    }


def get_taxonomy_payload() -> Dict[str, Any]:
    """Alias of :func:`export_taxonomy_payload` for callers that prefer the
    ``get_`` naming convention (e.g. ``GET /sources/taxonomy`` route)."""
    return export_taxonomy_payload()
