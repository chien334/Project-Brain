# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Locked acyclic v3.1.0 inter-module contracts and thread-safe registries.

Defines the three core ABC protocols (`AuditHook`, `LearnedRulesProvider`,
`UATStatusProvider`) and lightweight singleton registries so modules M1..M8
collaborate without circular imports.
"""

from __future__ import annotations

import threading
import uuid
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple


class AuditHook(ABC):
    """M2 (`doc_governance.py`) implements; M1, M4, M5, M6, M7, M8 invoke."""

    @abstractmethod
    def record_audit(
        self,
        *,
        project_id: str,
        entity_type: str,
        entity_key: str,
        action: str,
        actor_username: str = "system",
        actor_role: str = "system",
        actor_persona: str = "developer",
        auth_method: str = "internal",
        source_id: str = "__default__",
        branch: str = "main",
        version: Optional[str] = None,
        status: str = "success",
        summary: str = "",
        before_state: Optional[Dict[str, Any]] = None,
        after_state: Optional[Dict[str, Any]] = None,
        credential_id: Optional[str] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> str:
        """Append hash-chained record into governance_audit_logs and return audit_id."""


class LearnedRulesProvider(ABC):
    """M8 (`learning_engine.py`) implements; runtime_settings, pm, brain.oracle invoke."""

    @abstractmethod
    async def retrieve_matching_rules(
        self,
        *,
        project_id: str,
        query: str,
        source_id: Optional[str] = None,
        doc_key: Optional[str] = None,
        persona: Optional[str] = None,
        visibility_filter: Optional[str] = None,
        top_k: int = 5,
    ) -> List[Dict[str, Any]]:
        """Return matching active learned rules with attribution metadata."""

    @abstractmethod
    def format_nonce_prompt_block(self, rules: List[Dict[str, Any]]) -> Tuple[str, str]:
        """Return `(nonce, '<pb_learned_rules_{nonce}>...</pb_learned_rules_{nonce}>')`."""

    @abstractmethod
    async def handle_document_mutated(
        self,
        *,
        project_id: str,
        doc_key: str,
        source_id: str = "__default__",
        branch: str = "main",
        changed_unit_sha256s: Optional[List[str]] = None,
        reason: str = "doc_version_changed",
    ) -> Dict[str, Any]:
        """Mark anchored rules needs_revalidation and execute 3-step Full HSG Purge."""


class UATStatusProvider(ABC):
    """M5 (`qc_uat.py`) implements; M4 (`ba_rtm.py`) and M6 (`pm_release.py`) consume."""

    @abstractmethod
    def get_requirement_uat_summary(
        self,
        *,
        project_id: str,
        branch: str = "main",
        requirement_ids: Optional[List[str]] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Map requirement_id -> {latest_status, pass_count, fail_count, blocked_count, cycle_code}."""

    @abstractmethod
    def get_release_uat_metrics(
        self,
        *,
        project_id: str,
        release_tag: Optional[str] = None,
        branch: str = "main",
    ) -> Dict[str, Any]:
        """Return P0..P3 pass rates, blocked_pct, QC signoff & Client UAT signoff summary."""


class MistakeSignalObserver(ABC):
    """M8 v2 (`mistake_consolidator.py`) implements; learning_engine, brain.oracle, brain.rca, runtime_settings, routes invoke."""

    @abstractmethod
    def record_mistake_signal(
        self,
        *,
        project_id: str,
        signal_source: str,
        summary: str,
        subject: str = "general",
        facet: str = "behavior",
        claim_type: str = "agent_claim",
        method_and_evidence: str = "",
        rejected_alternative: str = "",
        source_memory_ids: Optional[List[str]] = None,
        episode_id: Optional[str] = None,
        source_surface: str = "mcp_tool",
        source_id: str = "__default__",
        branch: str = "main",
        doc_key: Optional[str] = None,
        severity: str = "medium",
        visibility: str = "internal",
        actor_username: Optional[str] = None,
        occurred_at: Optional[int] = None,
    ) -> Optional[str]:
        """Persist a normalized mistake episode and return `mistake_id` (or `None` if deduplicated/skipped)."""


class NoOpAuditHook(AuditHook):
    """Safe no-op fallback returned when no M2 governance AuditHook is registered."""

    def record_audit(
        self,
        *,
        project_id: str,
        entity_type: str,
        entity_key: str,
        action: str,
        actor_username: str = "system",
        actor_role: str = "system",
        actor_persona: str = "developer",
        auth_method: str = "internal",
        source_id: str = "__default__",
        branch: str = "main",
        version: Optional[str] = None,
        status: str = "success",
        summary: str = "",
        before_state: Optional[Dict[str, Any]] = None,
        after_state: Optional[Dict[str, Any]] = None,
        credential_id: Optional[str] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> str:
        return f"noop_{uuid.uuid4().hex[:16]}"


class NoOpLearnedRulesProvider(LearnedRulesProvider):
    """Optional no-op fallback for isolated module execution."""

    async def retrieve_matching_rules(
        self,
        *,
        project_id: str,
        query: str,
        source_id: Optional[str] = None,
        doc_key: Optional[str] = None,
        persona: Optional[str] = None,
        visibility_filter: Optional[str] = None,
        top_k: int = 5,
    ) -> List[Dict[str, Any]]:
        return []

    def format_nonce_prompt_block(self, rules: List[Dict[str, Any]]) -> Tuple[str, str]:
        nonce = uuid.uuid4().hex[:12]
        return nonce, ""

    async def handle_document_mutated(
        self,
        *,
        project_id: str,
        doc_key: str,
        source_id: str = "__default__",
        branch: str = "main",
        changed_unit_sha256s: Optional[List[str]] = None,
        reason: str = "doc_version_changed",
    ) -> Dict[str, Any]:
        return {"affected_rules": 0, "purged": 0, "noop": True}


class NoOpUATStatusProvider(UATStatusProvider):
    """Optional no-op fallback for isolated module execution."""

    def get_requirement_uat_summary(
        self,
        *,
        project_id: str,
        branch: str = "main",
        requirement_ids: Optional[List[str]] = None,
    ) -> Dict[str, Dict[str, Any]]:
        return {}

    def get_release_uat_metrics(
        self,
        *,
        project_id: str,
        release_tag: Optional[str] = None,
        branch: str = "main",
    ) -> Dict[str, Any]:
        return {
            "p0_pass_rate": None,
            "p1_pass_rate": None,
            "p2_pass_rate": None,
            "p3_pass_rate": None,
            "blocked_pct": 0.0,
            "qc_signoff": None,
            "client_signoff": None,
            "noop": True,
        }


class NoOpMistakeSignalObserver(MistakeSignalObserver):
    """Safe no-op fallback returned when no M8 v2 MistakeSignalObserver is registered."""

    def record_mistake_signal(
        self,
        *,
        project_id: str,
        signal_source: str,
        summary: str,
        subject: str = "general",
        facet: str = "behavior",
        claim_type: str = "agent_claim",
        method_and_evidence: str = "",
        rejected_alternative: str = "",
        source_memory_ids: Optional[List[str]] = None,
        episode_id: Optional[str] = None,
        source_surface: str = "mcp_tool",
        source_id: str = "__default__",
        branch: str = "main",
        doc_key: Optional[str] = None,
        severity: str = "medium",
        visibility: str = "internal",
        actor_username: Optional[str] = None,
        occurred_at: Optional[int] = None,
    ) -> Optional[str]:
        return None


_LOCK = threading.RLock()
_NOOP_AUDIT_HOOK = NoOpAuditHook()
_NOOP_LEARNED_RULES_PROVIDER = NoOpLearnedRulesProvider()
_NOOP_UAT_STATUS_PROVIDER = NoOpUATStatusProvider()
_NOOP_MISTAKE_SIGNAL_OBSERVER = NoOpMistakeSignalObserver()

_audit_hook: Optional[AuditHook] = None
_learned_rules_provider: Optional[LearnedRulesProvider] = None
_uat_status_provider: Optional[UATStatusProvider] = None
_mistake_signal_observer: Optional[MistakeSignalObserver] = None


def register_audit_hook(hook: Optional[AuditHook]) -> Optional[AuditHook]:
    """Register the singleton `AuditHook` implementation (or `None` to clear)."""
    global _audit_hook
    with _LOCK:
        _audit_hook = hook
        return _audit_hook


def get_audit_hook() -> AuditHook:
    """Return the registered `AuditHook`, falling back to `NoOpAuditHook`."""
    with _LOCK:
        return _audit_hook if _audit_hook is not None else _NOOP_AUDIT_HOOK


def register_learned_rules_provider(
    provider: Optional[LearnedRulesProvider],
) -> Optional[LearnedRulesProvider]:
    """Register the singleton `LearnedRulesProvider` implementation (or `None` to clear)."""
    global _learned_rules_provider
    with _LOCK:
        _learned_rules_provider = provider
        return _learned_rules_provider


def get_learned_rules_provider(
    *, fallback_noop: bool = False
) -> Optional[LearnedRulesProvider]:
    """Return the registered `LearnedRulesProvider` (or `NoOpLearnedRulesProvider` if `fallback_noop`)."""
    with _LOCK:
        if _learned_rules_provider is not None:
            return _learned_rules_provider
        return _NOOP_LEARNED_RULES_PROVIDER if fallback_noop else None


def register_uat_status_provider(
    provider: Optional[UATStatusProvider],
) -> Optional[UATStatusProvider]:
    """Register the singleton `UATStatusProvider` implementation (or `None` to clear)."""
    global _uat_status_provider
    with _LOCK:
        _uat_status_provider = provider
        return _uat_status_provider


def get_uat_status_provider(
    *, fallback_noop: bool = False
) -> Optional[UATStatusProvider]:
    """Return the registered `UATStatusProvider` (or `NoOpUATStatusProvider` if `fallback_noop`)."""
    with _LOCK:
        if _uat_status_provider is not None:
            return _uat_status_provider
        return _NOOP_UAT_STATUS_PROVIDER if fallback_noop else None


def register_mistake_signal_observer(
    observer: Optional[MistakeSignalObserver],
) -> Optional[MistakeSignalObserver]:
    """Register the singleton `MistakeSignalObserver` implementation (or `None` to clear)."""
    global _mistake_signal_observer
    with _LOCK:
        _mistake_signal_observer = observer
        return _mistake_signal_observer


def get_mistake_signal_observer() -> MistakeSignalObserver:
    """Return the registered `MistakeSignalObserver`, falling back to `NoOpMistakeSignalObserver`."""
    with _LOCK:
        return (
            _mistake_signal_observer
            if _mistake_signal_observer is not None
            else _NOOP_MISTAKE_SIGNAL_OBSERVER
        )


def reset_v31_contracts() -> None:
    """Reset all registered v3.1.0 contract singletons (intended for test isolation)."""
    global _audit_hook, _learned_rules_provider, _uat_status_provider, _mistake_signal_observer
    with _LOCK:
        _audit_hook = None
        _learned_rules_provider = None
        _uat_status_provider = None
        _mistake_signal_observer = None


__all__ = [
    "AuditHook",
    "LearnedRulesProvider",
    "UATStatusProvider",
    "MistakeSignalObserver",
    "NoOpAuditHook",
    "NoOpLearnedRulesProvider",
    "NoOpUATStatusProvider",
    "NoOpMistakeSignalObserver",
    "register_audit_hook",
    "get_audit_hook",
    "register_learned_rules_provider",
    "get_learned_rules_provider",
    "register_uat_status_provider",
    "get_uat_status_provider",
    "register_mistake_signal_observer",
    "get_mistake_signal_observer",
    "reset_v31_contracts",
]
