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

import re
import unicodedata
from typing import Any, Dict, FrozenSet, Optional, Tuple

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
    "02-design": "02-design",
    "design": "02-design",
    "ui-ux": "02-design",
    "uiux": "02-design",
    "figma": "02-design",
    "database": "02-design",
    "db": "02-design",
    "03-architecture": "03-architecture",
    "arch": "03-architecture",
    "architecture": "03-architecture",
    "adr": "03-architecture",
    "api": "03-architecture",
    "openapi": "03-architecture",
    "swagger": "03-architecture",
    "spec": "03-architecture",
    "specs": "03-architecture",
    "04-development": "04-development",
    "dev": "04-development",
    "development": "04-development",
    "engineering": "04-development",
    "coding": "04-development",
    "05-testing-qa": "05-testing-qa",
    "qa": "05-testing-qa",
    "qc": "05-testing-qa",
    "testing": "05-testing-qa",
    "test": "05-testing-qa",
    "tests": "05-testing-qa",
    "uat": "05-testing-qa",
    "06-user-guide": "06-user-guide",
    "user-guide": "06-user-guide",
    "manual": "06-user-guide",
    "guide": "06-user-guide",
    "guides": "06-user-guide",
    "onboarding": "06-user-guide",
    "faq": "06-user-guide",
    "07-operations": "07-operations",
    "ops": "07-operations",
    "operations": "07-operations",
    "runbook": "07-operations",
    "runbooks": "07-operations",
    "deploy": "07-operations",
    "deployment": "07-operations",
    "release": "07-operations",
    "releases": "07-operations",
    "08-security-compliance": "08-security-compliance",
    "security": "08-security-compliance",
    "compliance": "08-security-compliance",
    "audit": "08-security-compliance",
    "09-project-management": "09-project-management",
    "pm": "09-project-management",
    "management": "09-project-management",
    "project": "09-project-management",
    "meeting": "09-project-management",
    "meetings": "09-project-management",
    "handover": "09-project-management",
    "10-client-qa": "10-client-qa",
    "client-qa": "10-client-qa",
    "clarification": "10-client-qa",
    "clarifications": "10-client-qa",
    "qna": "10-client-qa",
    "qa-log": "10-client-qa",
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
    (r"(?<![A-Za-z0-9])srs(?![A-Za-z0-9])", "srs", 0.90),
    # 02-design (specific patterns before generic `spec`)
    (r"ui[\s._-]*ux|wireframe|mockup|figma", "ui_ux_design", 0.88),
    (r"screen[\s._-]*spec|screen[-_]", "screen_spec", 0.88),
    (r"db[\s._-]*design|(?<![A-Za-z0-9])erd(?![A-Za-z0-9])|schema|data[\s._-]*dict", "db_design", 0.90),
    (r"system[\s._-]*design|(?<![A-Za-z0-9])hld(?![A-Za-z0-9])|(?<![A-Za-z0-9])lld(?![A-Za-z0-9])|(?<![A-Za-z0-9])sdd(?![A-Za-z0-9])", "system_design", 0.88),
    # 03-architecture
    (r"(?<![A-Za-z0-9])adr[-_ ]?\d*|decision[\s._-]*record", "adr", 0.90),
    (r"openapi|swagger|api[\s._-]*contract|api[\s._-]*spec|graphql", "api_contract", 0.90),
    (r"tech[\s._-]*spec|(?<![A-Za-z0-9])rfc[-_ ]?\d*|(?<![A-Za-z0-9])spec(?![A-Za-z0-9])", "tech_spec", 0.85),
    (r"(?<![A-Za-z0-9])arch(?![A-Za-z0-9])|architecture|topology", "architecture", 0.85),
    # 04-development
    (r"coding[\s._-]*guide|style[\s._-]*guide|convention", "coding_guideline", 0.88),
    (r"(?<![A-Za-z0-9])setup(?![A-Za-z0-9])|install|getting[\s._-]*started|local[\s._-]*dev", "setup_guide", 0.85),
    (r"(?<![A-Za-z0-9])module(?![A-Za-z0-9])|component|readme", "module_doc", 0.85),
    # 05-testing-qa
    (r"(?<![A-Za-z0-9])uat(?![A-Za-z0-9])", "uat_report", 0.90),
    (r"check[\s._-]*list|checklist", "checklist", 0.90),
    (r"test[\s._-]*case|(?<![A-Za-z0-9])tc[-_]\d+(?![A-Za-z0-9])", "test_case", 0.90),
    (r"test[\s._-]*plan|test[\s._-]*strategy", "test_plan", 0.90),
    # 06-user-guide
    (r"admin[\s._-]*guide|operator[\s._-]*guide", "admin_guide", 0.90),
    (r"onboarding", "onboarding_guide", 0.90),
    (r"(?<![A-Za-z0-9])faq(?![A-Za-z0-9])", "faq", 0.90),
    (r"user[\s._-]*guide|user[\s._-]*manual|handbook", "user_guide", 0.90),
    # 07-operations
    (r"release[\s._-]*note|(?<![A-Za-z0-9])changelog(?![A-Za-z0-9])", "release_notes", 0.90),
    (r"deploy|cicd|helm|docker", "deployment_guide", 0.85),
    (r"runbook|playbook|(?<![A-Za-z0-9])sop(?![A-Za-z0-9])|incident", "runbook", 0.90),
    # 08-security-compliance
    (r"audit[\s._-]*report|pentest|soc\s?2|iso\s?27001|vuln", "audit_report", 0.90),
    (r"security[\s._-]*policy|infosec|(?<![A-Za-z0-9])dlp(?![A-Za-z0-9])|rbac[\s._-]*policy", "security_policy", 0.90),
    # 09-project-management
    (r"meeting|minutes|(?<![A-Za-z0-9])mom(?![A-Za-z0-9])|standup|retro", "meeting_notes", 0.85),
    (r"handover|transition|(?<![A-Za-z0-9])kt[-_ ]", "handover", 0.88),
    (r"project[\s._-]*plan|roadmap|schedule|milestone|(?<![A-Za-z0-9])wbs(?![A-Za-z0-9])", "project_plan", 0.88),
    # 10-client-qa
    (r"client[\s._-]*decision|decision[\s._-]*log", "client_decision", 0.90),
    (r"clarification|(?<![A-Za-z0-9])confirm", "clarification", 0.88),
    (r"q[\s._-]*&[\s._-]*a|qa[\s._-]*log|(?<![A-Za-z0-9])qna(?![A-Za-z0-9])|question", "qa_log", 0.88),
)

_FILENAME_COMPILED: Tuple[Tuple["re.Pattern[str]", str, float], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), role, conf)
    for (pattern, role, conf) in _FILENAME_ROLE_RULES
)

_FALLBACK_CONFIDENCE = 0.25


def _match_folder_group(rel_path: str) -> Optional[Tuple[str, str]]:
    """Deepest parent folder segment match -> (group_id, segment)."""
    segments = [s for s in rel_path.replace("\\", "/").split("/") if s not in ("", ".", "..")]
    for segment in reversed(segments[:-1] if segments else []):
        key = segment.strip().lower().replace("_", "-").replace(" ", "-")
        group = _FOLDER_SEGMENT_GROUP.get(key)
        if group:
            return group, segment
    return None


def _match_filename_role(filename: str) -> Optional[Tuple[str, float, str]]:
    """Filename keyword match -> (doc_role, confidence, matched token)."""
    for pattern, role, conf in _FILENAME_COMPILED:
        m = pattern.search(filename)
        if m:
            return role, conf, m.group(0).strip()
    return None


def classify_document_path(relative_path: str) -> Dict[str, Any]:
    """Deterministic heuristic classifier (spec §2.2/§2.3).

    Inspects parent folder segments first (confidence 0.92), then filename
    tokens (confidence 0.85–0.90, refining ``doc_role``), falling back to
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

    folder_hit = _match_folder_group(rel_path)
    file_hit = _match_filename_role(stem or filename)

    if file_hit:
        role, file_conf, token = file_hit
        role_group = _ROLE_TO_GROUP[role]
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


def auto_classify_document(relative_path: str, filename: Optional[str] = None) -> Dict[str, Any]:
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
        return classify_document_path(combined)
    return classify_document_path(relative_path)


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
