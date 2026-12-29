# Copyright (c) 2025-2026 LE QUYET CHIEN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
"""Read-only legal ownership, license, and Vietnam compliance metadata engine."""

from __future__ import annotations

import hashlib
import importlib.metadata
import os
import re
import stat
import unicodedata
from pathlib import Path
from typing import Any, Dict, Final, List, Optional

from .config import env
from .ownership_seal import (
    PROVENANCE_ID,
    SEALED_COPYRIGHT_NOTICE,
    SEALED_COPYRIGHT_YEAR,
    SEALED_JURISDICTION,
    SEALED_LICENSE_NAME,
    SEALED_LICENSE_TYPE,
    SEALED_OWNER,
    SEALED_PRODUCT_NAME,
    verify_source_seal,
)

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]
_MAX_DOC_BYTES: Final[int] = 2 * 1024 * 1024  # 2 MiB hard cap for static legal docs
_DOC_KEY_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9_]{1,32}$")
_BIDI_AND_BOM_RE: Final[re.Pattern[str]] = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
)
_ALLOWED_AUDIT_MODES: Final[frozenset[str]] = frozenset(
    {"metadata_only", "masked_preview"}
)

# Strict hardcoded allowlist: user input is never joined onto a filesystem path.
LEGAL_DOCUMENT_SPECS: Final[Dict[str, Dict[str, str]]] = {
    "license": {
        "path": "LICENSE",
        "title": "Giấy phép Bản quyền & Lưu hành (LICENSE)",
        "category": "license",
    },
    "vn_compliance": {
        "path": "docs/legal/VIETNAM_SECURITY_AND_DATA_COMPLIANCE.md",
        "title": "Tuân thủ An toàn Thông tin & Bảo vệ Dữ liệu Cá nhân Việt Nam",
        "category": "compliance",
    },
    "circulation": {
        "path": "docs/legal/LIABILITY_AND_CIRCULATION_TERMS.md",
        "title": "Điều khoản Lưu hành, Trách nhiệm & Đăng ký Bản quyền",
        "category": "circulation",
    },
    "security": {
        "path": "SECURITY.md",
        "title": "Chính sách An toàn Thông tin & Báo cáo Lỗ hổng (SECURITY)",
        "category": "security",
    },
    "notice": {
        "path": "NOTICE",
        "title": "Thông báo Bản quyền & Nguồn mở (NOTICE)",
        "category": "notice",
    },
    "third_party": {
        "path": "THIRD_PARTY_NOTICES.md",
        "title": "Danh mục Giấy phép Thư viện Bên thứ ba",
        "category": "notice",
    },
}

_VIETNAM_FRAMEWORKS: Final[tuple[Dict[str, str], ...]] = (
    {
        "key": "ip_law",
        "name": "Luật Sở hữu trí tuệ",
        "reference": "50/2005/QH11; sửa đổi, bổ sung 07/2022/QH15",
        "summary": (
            "Bảo hộ quyền tác giả đối với chương trình máy tính và cơ sở dữ liệu; "
            "nghiêm cấm sao chép, phân phối hoặc sửa đổi trái phép."
        ),
        "alignment": "proprietary_notice_and_hash_integrity",
    },
    {
        "key": "cyber_info_security",
        "name": "Luật An toàn thông tin mạng",
        "reference": "86/2015/QH13, NĐ 85/2016/NĐ-CP & TT 12/2022/TT-BTTTT",
        "summary": (
            "Bảo đảm an toàn hệ thống thông tin theo cấp độ, kiểm soát truy cập, "
            "chặn rò rỉ bí mật và lưu vết nhật ký kiểm toán."
        ),
        "alignment": "rbac_secret_blocking_and_audit_logging",
    },
    {
        "key": "cybersecurity",
        "name": "Luật An ninh mạng",
        "reference": "24/2018/QH14 & NĐ 53/2022/NĐ-CP",
        "summary": (
            "Yêu cầu bảo vệ an ninh dữ liệu, phòng chống mã độc, kiểm soát lưu trữ "
            "tại chỗ (on-premise) và sẵn sàng phối hợp xử lý sự cố."
        ),
        "alignment": "on_premise_local_only_and_workspace_jail",
    },
    {
        "key": "personal_data_protection",
        "name": "Luật Bảo vệ dữ liệu cá nhân",
        "reference": "91/2025/QH15 (hiệu lực 01/01/2026) & NĐ 13/2023/NĐ-CP",
        "summary": (
            "Bảo đảm quyền được biết của chủ thể dữ liệu trước khi đăng nhập, "
            "nguyên tắc tối thiểu hóa dữ liệu và bảo vệ dữ liệu nhạy cảm."
        ),
        "alignment": "pre_login_disclosure_and_metadata_only_audit",
    },
    {
        "key": "digital_tech_industry",
        "name": "Luật Công nghiệp công nghệ số",
        "reference": "71/2025/QH15 (hiệu lực 01/01/2026)",
        "summary": (
            "Minh bạch về hệ thống trí tuệ nhân tạo, quản trị rủi ro và trách nhiệm "
            "khi triển khai giải pháp công nghệ số."
        ),
        "alignment": "ai_gateway_controls_and_human_oversight",
    },
    {
        "key": "electronic_transactions",
        "name": "Luật Giao dịch điện tử",
        "reference": "20/2023/QH15",
        "summary": (
            "Bảo đảm tính toàn vẹn của thông điệp dữ liệu và tài liệu điện tử "
            "thông qua mã băm kiểm chứng SHA-256."
        ),
        "alignment": "sha256_document_integrity_verification",
    },
)


def _clean_env_text(name: str, default: str, max_len: int = 200) -> str:
    """Read an env var as safe single-line plain text stripped of control characters."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    no_bidi = _BIDI_AND_BOM_RE.sub("", raw)
    stripped = "".join(
        " " if unicodedata.category(ch) == "Cc" else ch for ch in no_bidi
    )
    collapsed = " ".join(stripped.split())
    if not collapsed:
        return default
    clamped = collapsed[: max(1, int(max_len))].strip()
    return clamped if clamped else default


def _parse_live_bool(env_name: str, default: bool) -> bool:
    if env_name not in os.environ:
        return bool(default)
    raw = os.environ.get(env_name, "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return bool(default)


def _parse_live_retention_days(default: int) -> int:
    raw = os.environ.get("PB_AUDIT_RETENTION_DAYS")
    value = default
    if raw is not None and raw.strip():
        try:
            value = int(raw.strip())
        except ValueError:
            value = default
    return max(1, min(3650, int(value)))


def _get_package_version() -> str:
    try:
        pkg_version = importlib.metadata.version("projectbrain")
        cleaned = " ".join(str(pkg_version).split()).strip()
        return cleaned if cleaned else "1.4.0"
    except Exception:
        return "1.4.0"


def _resolve_legal_doc_path(doc_key: str) -> Optional[Path]:
    """Resolve an allowlisted doc key strictly within REPO_ROOT with no symlinks."""
    if not isinstance(doc_key, str) or not _DOC_KEY_RE.fullmatch(doc_key):
        return None
    spec = LEGAL_DOCUMENT_SPECS.get(doc_key)
    if spec is None:
        return None

    rel_path = Path(spec["path"])
    if rel_path.is_absolute() or ".." in rel_path.parts:
        return None

    # Reject any symlink component from REPO_ROOT down to the target file.
    current = REPO_ROOT
    for part in rel_path.parts:
        current = current / part
        try:
            if current.is_symlink():
                return None
        except OSError:
            return None

    try:
        resolved = current.resolve(strict=False)
    except OSError:
        return None

    if not resolved.is_relative_to(REPO_ROOT) or not resolved.is_file():
        return None
    return resolved


def _read_regular_file_bytes(path: Path) -> Optional[bytes]:
    """Read a regular file safely without following symlinks and enforcing a size cap."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError:
        return None

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_DOC_BYTES:
            return None
        chunks: List[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > _MAX_DOC_BYTES:
                return None
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def _get_live_ownership() -> Dict[str, str]:
    """Return immutable source-locked copyright, license, and jurisdiction metadata."""
    return {
        "owner": SEALED_OWNER,
        "copyright_year": SEALED_COPYRIGHT_YEAR,
        "copyright_notice": SEALED_COPYRIGHT_NOTICE,
        "license_type": SEALED_LICENSE_TYPE,
        "license_name": SEALED_LICENSE_NAME,
        "jurisdiction": SEALED_JURISDICTION,
    }


def _build_public_seal_summary(raw_seal: Dict[str, Any]) -> Dict[str, Any]:
    """Build an unauthenticated-safe seal summary without raw file lists or env names."""
    return {
        "verified": bool(raw_seal.get("verified", False)),
        "status": str(raw_seal.get("status", "UNSIGNED")),
        "algorithm": str(raw_seal.get("algorithm", "Ed25519")),
        "owner": SEALED_OWNER,
        "owner_locked_in_source": True,
        "provenance_id": str(raw_seal.get("provenance_id", PROVENANCE_ID)),
        "public_key_fingerprint": str(raw_seal.get("public_key_fingerprint", "")),
        "public_key_fingerprint_short": str(
            raw_seal.get("public_key_fingerprint_short", "")
        ),
        "merkle_root": str(raw_seal.get("merkle_root", "")),
        "signed_at": str(raw_seal.get("signed_at", "")),
        "sealed_file_count": int(raw_seal.get("sealed_file_count", 0)),
        "mismatched_count": int(raw_seal.get("mismatched_count", 0)),
        "missing_count": int(raw_seal.get("missing_count", 0)),
        "env_override_blocked": bool(raw_seal.get("env_override_blocked", False)),
        "reason": str(raw_seal.get("reason", "unknown")),
    }


def get_legal_seal_report() -> Dict[str, Any]:
    """Return the safe public Ed25519 source ownership seal verification report."""
    summary = _build_public_seal_summary(verify_source_seal())
    summary.update(
        {
            "product_name": SEALED_PRODUCT_NAME,
            "copyright_notice": SEALED_COPYRIGHT_NOTICE,
            "license_type": SEALED_LICENSE_TYPE,
            "license_name": SEALED_LICENSE_NAME,
            "jurisdiction": SEALED_JURISDICTION,
        }
    )
    return summary


def _get_technical_controls() -> Dict[str, Any]:
    odc_local_only = _parse_live_bool(
        "PB_ODC_LOCAL_ONLY", bool(getattr(env, "odc_local_only", False))
    )
    gateway_block_secrets = _parse_live_bool(
        "PB_GATEWAY_BLOCK_SECRETS", bool(getattr(env, "gateway_block_secrets", True))
    )

    if "PB_GATEWAY_AUDIT_MODE" in os.environ:
        raw_audit_mode = os.environ.get("PB_GATEWAY_AUDIT_MODE", "").strip().lower()
    else:
        raw_audit_mode = str(getattr(env, "gateway_audit_mode", "metadata_only")).strip().lower()
    audit_mode = (
        raw_audit_mode if raw_audit_mode in _ALLOWED_AUDIT_MODES else "metadata_only"
    )

    audit_retention_days = _parse_live_retention_days(
        int(getattr(env, "gateway_audit_retention_days", 30))
    )

    if "PB_PROJECT_WORKSPACE_ROOT" in os.environ:
        workspace_root_val = os.environ.get("PB_PROJECT_WORKSPACE_ROOT", "")
    else:
        workspace_root_val = str(getattr(env, "project_workspace_root", "") or "")
    workspace_jail_enabled = bool(workspace_root_val.strip())

    return {
        "odc_local_only": odc_local_only,
        "gateway_block_secrets": gateway_block_secrets,
        "audit_mode": audit_mode,
        "audit_retention_days": audit_retention_days,
        "workspace_jail_enabled": workspace_jail_enabled,
        "airgap_zero_cdn": True,
    }


def get_legal_info() -> Dict[str, Any]:
    """Return source-locked ownership, license, seal status, frameworks, controls, and doc index."""
    ownership = _get_live_ownership()
    seal_summary = _build_public_seal_summary(verify_source_seal())

    # Only operational deployment contact info may be configured via environment variables.
    email = _clean_env_text("PB_LEGAL_EMAIL", "", max_len=160)
    phone = _clean_env_text("PB_LEGAL_PHONE", "", max_len=64)
    address = _clean_env_text("PB_LEGAL_ADDRESS", "Việt Nam", max_len=240)

    documents: List[Dict[str, Any]] = []
    for doc_key, spec in LEGAL_DOCUMENT_SPECS.items():
        path = _resolve_legal_doc_path(doc_key)
        raw = _read_regular_file_bytes(path) if path is not None else None
        available = raw is not None
        sha256_short = hashlib.sha256(raw).hexdigest()[:16] if raw is not None else None
        documents.append(
            {
                "key": doc_key,
                "title": spec["title"],
                "category": spec["category"],
                "available": available,
                "sha256_short": sha256_short,
            }
        )

    return {
        "product_name": SEALED_PRODUCT_NAME,
        "version": _get_package_version(),
        "owner": ownership["owner"],
        "owner_locked_in_source": True,
        "provenance_id": PROVENANCE_ID,
        "copyright_year": ownership["copyright_year"],
        "copyright_notice": ownership["copyright_notice"],
        "license_type": ownership["license_type"],
        "license_name": ownership["license_name"],
        "jurisdiction": ownership["jurisdiction"],
        "seal": seal_summary,
        "contact": {
            "email": email,
            "phone": phone,
            "address": address,
            "configured": bool(email or phone),
        },
        "vietnam_frameworks": [dict(item) for item in _VIETNAM_FRAMEWORKS],
        "technical_controls": _get_technical_controls(),
        "documents": documents,
    }


def get_legal_document(doc_key: str) -> Optional[Dict[str, Any]]:
    """Return an allowlisted legal document payload with SHA-256 digest, or None."""
    path = _resolve_legal_doc_path(doc_key)
    if path is None:
        return None
    raw = _read_regular_file_bytes(path)
    if raw is None:
        return None

    spec = LEGAL_DOCUMENT_SPECS[doc_key]
    ownership = _get_live_ownership()
    digest = hashlib.sha256(raw).hexdigest()
    content = raw.decode("utf-8", errors="replace")

    return {
        "key": doc_key,
        "title": spec["title"],
        "category": spec["category"],
        "filename": Path(spec["path"]).name,
        "owner": ownership["owner"],
        "copyright_notice": ownership["copyright_notice"],
        "sha256": digest,
        "content": content,
    }
