# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Canonical ODC role presets, delegation checks, and quota ceiling validators.

Implements INV-01 through INV-04 and plan §2.6 verbatim. Legacy ``client``
remains intact inside ``server.routes.auth`` for backward compatibility with
Q4 Locked Option A.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple


PM_ASSIGNABLE_PRESETS: Tuple[str, ...] = ("tech_lead", "ba", "developer", "qc", "trainee")
ADMIN_ONLY_PRESETS: Tuple[str, ...] = ("admin", "pm", "auditor", "client")

TRAINEE_ALLOWED_CAPABILITIES: frozenset[str] = frozenset(
    {"doc:read_approved", "onboarding:read", "copilot:ask"}
)
AUDITOR_ALLOWED_CAPABILITIES: frozenset[str] = frozenset(
    {
        "audit:read",
        "audit:read_global",
        "audit:read_project",
        "dlp:read",
        "dlp:read_project",
        "usage:read",
        "usage:read_project",
        "iam:read",
    }
)
COLLABORATOR_FORBIDDEN_CAPABILITIES: frozenset[str] = frozenset(
    {"iam:admin", "gateway:admin", "audit:read_global", "portal:only"}
)

_MISSING = object()


@dataclass(frozen=True)
class ODCRolePreset:
    """Canonical definition of an ODC hierarchical role preset."""

    role_preset: str
    base_role: str  # "reader" | "collaborator" | "admin"
    capabilities: Tuple[str, ...]
    default_route: str
    allowed_tools: str  # "*" | "__none__" | comma list
    llm_enabled: bool
    creatable_by: Tuple[str, ...]
    min_tier_rank: int


ODC_ROLE_PRESETS: Dict[str, ODCRolePreset] = {
    "admin": ODCRolePreset(
        role_preset="admin",
        base_role="admin",
        capabilities=(
            "doc:write",
            "doc:approve",
            "doc:baseline",
            "doc:comment",
            "req:write",
            "rtm:export",
            "copilot:publish",
            "code:sync",
            "kb:build",
            "graph:build",
            "qa:run",
            "qa:etl",
            "qa:oracle",
            "qa:rca",
            "uat:write",
            "uat:signoff",
            "release:gate",
            "release:waive",
            "adr:approve",
            "contract:approve",
            "learning:approve",
            "learning:submit_feedback",
            "tracker:sync",
            "tracker:push",
            "export:download",
            "iam:admin",
            "iam:manage_team",
            "gateway:admin",
            "audit:read_global",
            "audit:read",
            "dlp:read",
            "usage:read",
            "iam:read",
            "onboarding:read",
            "copilot:ask",
            "workflow:design",
            "workflow:run",
            "workflow:manage_clients",
            "workflow:approve_high_risk",
            "docs:import_server",
            "docs:manage_folders",
        ),
        default_route="/app/overview",
        allowed_tools="*",
        llm_enabled=True,
        creatable_by=("admin",),
        min_tier_rank=5,
    ),
    "pm": ODCRolePreset(
        role_preset="pm",
        base_role="collaborator",
        capabilities=(
            "doc:write",
            "doc:approve",
            "doc:baseline",
            "doc:comment",
            "release:gate",
            "release:waive",
            "learning:approve",
            "learning:submit_feedback",
            "uat:signoff",
            "tracker:sync",
            "graph:build",
            "export:download",
            "iam:manage_team",
            "audit:read_project",
            "dlp:read_project",
            "usage:read_project",
            "onboarding:read",
            "copilot:ask",
            "workflow:design",
            "workflow:run",
            "workflow:manage_clients",
            "workflow:approve_high_risk",
            "docs:import_server",
            "docs:manage_folders",
        ),
        default_route="/app/pm/release-gate",
        allowed_tools="*",
        llm_enabled=True,
        creatable_by=("admin",),
        min_tier_rank=4,
    ),
    "tech_lead": ODCRolePreset(
        role_preset="tech_lead",
        base_role="collaborator",
        capabilities=(
            "doc:write",
            "doc:approve",
            "doc:baseline",
            "doc:comment",
            "adr:approve",
            "contract:approve",
            "release:waive",
            "learning:approve",
            "learning:submit_feedback",
            "code:sync",
            "graph:build",
            "export:download",
            "onboarding:read",
            "copilot:ask",
            "workflow:design",
            "workflow:run",
            "docs:import_server",
            "docs:manage_folders",
        ),
        default_route="/app/docs?view=approvals",
        allowed_tools="*",
        llm_enabled=True,
        creatable_by=("admin", "pm"),
        min_tier_rank=3,
    ),
    "ba": ODCRolePreset(
        role_preset="ba",
        base_role="collaborator",
        capabilities=(
            "doc:write",
            "doc:approve",
            "doc:baseline",
            "doc:comment",
            "req:write",
            "rtm:export",
            "copilot:publish",
            "learning:approve",
            "learning:submit_feedback",
            "export:download",
            "onboarding:read",
            "copilot:ask",
            "workflow:design",
            "workflow:run",
            "docs:import_server",
            "docs:manage_folders",
        ),
        default_route="/app/ba/requirements",
        allowed_tools="*",
        llm_enabled=True,
        creatable_by=("admin", "pm"),
        min_tier_rank=2,
    ),
    "developer": ODCRolePreset(
        role_preset="developer",
        base_role="collaborator",
        capabilities=(
            "doc:write",
            "doc:comment",
            "code:sync",
            "kb:build",
            "qa:run",
            "export:download",
            "learning:submit_feedback",
            "onboarding:read",
            "copilot:ask",
        ),
        default_route="/app/overview",
        allowed_tools="*",
        llm_enabled=True,
        creatable_by=("admin", "pm"),
        min_tier_rank=2,
    ),
    "qc": ODCRolePreset(
        role_preset="qc",
        base_role="collaborator",
        capabilities=(
            "doc:write",
            "doc:comment",
            "qa:etl",
            "qa:oracle",
            "qa:rca",
            "qa:run",
            "uat:write",
            "uat:signoff",
            "tracker:push",
            "export:download",
            "learning:submit_feedback",
            "onboarding:read",
            "copilot:ask",
            "workflow:design",
            "workflow:run",
            "docs:import_server",
            "docs:manage_folders",
        ),
        default_route="/app/qa/workbench",
        allowed_tools="*",
        llm_enabled=True,
        creatable_by=("admin", "pm"),
        min_tier_rank=2,
    ),
    "trainee": ODCRolePreset(
        role_preset="trainee",
        base_role="reader",
        capabilities=(
            "doc:read_approved",
            "onboarding:read",
            "copilot:ask",
        ),
        default_route="/app/onboarding",
        allowed_tools="memory_search,codegraph_query,graphify_query,doc_list_accessible,doc_read_approved",
        llm_enabled=True,
        creatable_by=("admin", "pm"),
        min_tier_rank=1,
    ),
    "auditor": ODCRolePreset(
        role_preset="auditor",
        base_role="reader",
        capabilities=(
            "audit:read",
            "audit:read_global",
            "dlp:read",
            "usage:read",
            "iam:read",
        ),
        default_route="/app/admin/audit",
        allowed_tools="__none__",
        llm_enabled=False,
        creatable_by=("admin",),
        min_tier_rank=0,
    ),
}

_PRESET_ALIASES: Dict[str, str] = {
    "odc_admin": "admin",
    "tester": "qc",
}

_QUOTA_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("rpm_limit", "max_rpm_limit"),
    ("tpm_limit", "max_tpm_limit"),
    ("daily_token_limit", "max_daily_token_limit"),
)


class PolicyViolation(Exception):
    """Raised when an IAM, project scope, role, or quota delegation rule fails."""

    def __init__(self, status_code: int, code: str, detail: str) -> None:
        self.status_code = int(status_code)
        self.code = code
        self.detail = detail
        super().__init__(detail)


def get_preset(role_preset: str) -> ODCRolePreset:
    """Return the canonical ``ODCRolePreset`` for ``role_preset`` (case-insensitive)."""
    key = (role_preset or "").strip().lower()
    canonical = _PRESET_ALIASES.get(key, key)
    preset = ODC_ROLE_PRESETS.get(canonical)
    if preset is None:
        raise PolicyViolation(
            400, "unknown_role_preset", f"Unknown ODC role preset: {role_preset}"
        )
    return preset


def validate_pm_role_assignment(
    actor_role: str, actor_persona: str, requested_preset: str
) -> None:
    """Enforce hierarchical delegation rules for role preset assignment (INV-01, INV-02)."""
    role = (actor_role or "").strip().lower()
    persona = (actor_persona or "").strip().lower()
    req = (requested_preset or "").strip().lower()

    if role == "admin":
        canonical = _PRESET_ALIASES.get(req, req)
        if canonical not in ODC_ROLE_PRESETS and canonical != "client":
            raise PolicyViolation(
                400, "unknown_role_preset", f"Unknown role preset: {requested_preset}"
            )
        return

    if persona == "pm":
        if req not in PM_ASSIGNABLE_PRESETS:
            raise PolicyViolation(
                403,
                "role_escalation_denied",
                f"PM cannot assign role preset '{requested_preset}'. "
                f"Assignable presets: {', '.join(PM_ASSIGNABLE_PRESETS)}.",
            )
        return

    raise PolicyViolation(
        403,
        "role_escalation_denied",
        "Caller is not permitted to assign role presets.",
    )


def _normalize_project_set(projects: Set[str]) -> Set[str]:
    return {p.strip() for p in projects if isinstance(p, str) and p.strip()}


def validate_pm_target_scope(
    actor_projects: Set[str], target_projects: Set[str], *, strict_subset: bool
) -> None:
    """Validate that a PM operates strictly within their explicit project scope (INV-01).

    ``strict_subset=True`` for mutations (``target ⊆ actor``);
    ``strict_subset=False`` for reads (non-empty intersection allowed).
    """
    actor_norm = _normalize_project_set(actor_projects)
    if not actor_norm or "*" in actor_norm or "__none__" in actor_norm:
        raise PolicyViolation(
            403,
            "pm_cross_project_denied",
            "PM must hold an explicit non-empty project scope without '*' or '__none__'.",
        )

    target_norm = _normalize_project_set(target_projects)
    if not target_norm or "*" in target_norm or "__none__" in target_norm:
        raise PolicyViolation(
            403,
            "pm_cross_project_denied",
            "Target project scope must be an explicit non-empty set without '*' or '__none__'.",
        )

    if strict_subset:
        if not target_norm.issubset(actor_norm):
            raise PolicyViolation(
                403,
                "pm_cross_project_denied",
                "Target projects must be a subset of actor's allowed projects.",
            )
    else:
        if not target_norm.intersection(actor_norm):
            raise PolicyViolation(
                403,
                "pm_cross_project_denied",
                "Target shares no projects with actor's allowed projects.",
            )


def _extract_models(policy: Dict[str, Any]) -> Any:
    """Extract model list from ``allowed_models`` or ``allowed_models_json``.

    Returns ``_MISSING`` if neither key is present, ``None`` if explicitly null,
    or a list of stripped non-empty strings.
    """
    if "allowed_models" in policy:
        raw = policy["allowed_models"]
    elif "allowed_models_json" in policy:
        raw_json = policy["allowed_models_json"]
        if raw_json is None:
            return None
        if isinstance(raw_json, str):
            stripped = raw_json.strip()
            if not stripped:
                return []
            try:
                raw = json.loads(stripped)
            except ValueError as exc:
                raise PolicyViolation(
                    400, "quota_bypass_attempt", "Invalid allowed_models_json."
                ) from exc
        else:
            raw = raw_json
    else:
        return _MISSING

    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)):
        raise PolicyViolation(
            400, "quota_bypass_attempt", "allowed_models must be a list of model aliases."
        )
    models: List[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise PolicyViolation(
                400, "quota_bypass_attempt", "allowed_models entries must be non-empty strings."
            )
        models.append(item.strip())
    return models


def validate_quota_ceiling(
    user_policy: Dict[str, Any], project_policy: Dict[str, Any]
) -> None:
    """Validate that a user's LLM policy stays within the project ceiling (INV-04)."""
    for u_key, p_key in _QUOTA_PAIRS:
        if u_key not in user_policy:
            continue
        p_cap = project_policy.get(p_key)
        u_val = user_policy[u_key]

        if u_val is None:
            if p_cap is not None:
                raise PolicyViolation(
                    400,
                    "quota_bypass_attempt",
                    f"'{u_key}' cannot be null when project enforces '{p_key}'.",
                )
            continue

        if isinstance(u_val, bool) or not isinstance(u_val, int):
            raise PolicyViolation(
                400,
                "quota_bypass_attempt",
                f"'{u_key}' must be a non-negative integer.",
            )
        if u_val < 0:
            raise PolicyViolation(
                400,
                "quota_bypass_attempt",
                f"'{u_key}' must not be negative.",
            )
        if p_cap is not None and not isinstance(p_cap, bool) and u_val > int(p_cap):
            raise PolicyViolation(
                403,
                "quota_exceeds_project_ceiling",
                f"'{u_key}' ({u_val}) exceeds project ceiling '{p_key}' ({p_cap}).",
            )

    if "max_concurrent_requests" in user_policy:
        u_conc = user_policy["max_concurrent_requests"]
        conc_caps: List[Tuple[str, Any]] = []
        if project_policy.get("max_concurrent_per_user") is not None:
            conc_caps.append(
                ("max_concurrent_per_user", project_policy["max_concurrent_per_user"])
            )
        if project_policy.get("max_concurrent_requests") is not None:
            conc_caps.append(
                ("max_concurrent_requests", project_policy["max_concurrent_requests"])
            )
        if u_conc is None:
            if conc_caps:
                cap_key = conc_caps[0][0]
                raise PolicyViolation(
                    400,
                    "quota_bypass_attempt",
                    f"'max_concurrent_requests' cannot be null when project enforces '{cap_key}'.",
                )
        elif isinstance(u_conc, bool) or not isinstance(u_conc, int) or u_conc <= 0:
            raise PolicyViolation(
                400,
                "quota_bypass_attempt",
                "'max_concurrent_requests' must be a positive integer.",
            )
        else:
            for p_key, p_cap in conc_caps:
                if not isinstance(p_cap, bool) and u_conc > int(p_cap):
                    raise PolicyViolation(
                        403,
                        "quota_exceeds_project_ceiling",
                        f"'max_concurrent_requests' ({u_conc}) exceeds project ceiling '{p_key}' ({p_cap}).",
                    )

    if "max_queued_requests" in user_policy:
        u_queued = user_policy["max_queued_requests"]
        p_queued = project_policy.get("max_queued_per_user")
        if u_queued is None:
            if p_queued is not None:
                raise PolicyViolation(
                    400,
                    "quota_bypass_attempt",
                    "'max_queued_requests' cannot be null when project enforces 'max_queued_per_user'.",
                )
        elif isinstance(u_queued, bool) or not isinstance(u_queued, int) or u_queued < 0:
            raise PolicyViolation(
                400,
                "quota_bypass_attempt",
                "'max_queued_requests' must be a non-negative integer.",
            )
        elif p_queued is not None and not isinstance(p_queued, bool) and u_queued > int(p_queued):
            raise PolicyViolation(
                403,
                "quota_exceeds_project_ceiling",
                f"'max_queued_requests' ({u_queued}) exceeds project ceiling 'max_queued_per_user' ({p_queued}).",
            )

    if "min_request_interval_ms" in user_policy:
        u_interval = user_policy["min_request_interval_ms"]
        p_floor = project_policy.get("min_request_interval_ms")
        if u_interval is None:
            if p_floor is not None:
                raise PolicyViolation(
                    400,
                    "quota_bypass_attempt",
                    "'min_request_interval_ms' cannot be null when project enforces 'min_request_interval_ms'.",
                )
        elif isinstance(u_interval, bool) or not isinstance(u_interval, int) or u_interval < 0:
            raise PolicyViolation(
                400,
                "quota_bypass_attempt",
                "'min_request_interval_ms' must be a non-negative integer.",
            )
        elif p_floor is not None and not isinstance(p_floor, bool) and u_interval < int(p_floor):
            raise PolicyViolation(
                403,
                "quota_exceeds_project_ceiling",
                f"'min_request_interval_ms' ({u_interval}) is below project minimum floor 'min_request_interval_ms' ({p_floor}).",
            )

    u_models = _extract_models(user_policy)
    if u_models is not _MISSING and u_models is not None:
        allow_all = bool(project_policy.get("allow_all_models"))
        if "*" in u_models and not allow_all:
            raise PolicyViolation(
                403,
                "model_exceeds_project_ceiling",
                "Wildcard '*' model access exceeds project model ceiling.",
            )
        if not allow_all:
            p_models = _extract_models(project_policy)
            proj_set: Set[str] = (
                set() if (p_models is _MISSING or p_models is None) else set(p_models)
            )
            for model_alias in u_models:
                if model_alias not in proj_set:
                    raise PolicyViolation(
                        403,
                        "model_exceeds_project_ceiling",
                        f"Model '{model_alias}' exceeds project allowed models ceiling.",
                    )


def effective_model_set(
    project_policy: Dict[str, Any],
    user_policy: Dict[str, Any],
    enabled_aliases: Sequence[str],
) -> List[str]:
    """Compute ``M_enabled_global ∩ M_project ∩ M_user`` preserving global order (INV-04)."""
    if "llm_enabled" in user_policy and not bool(user_policy["llm_enabled"]):
        return []

    enabled_list = list(dict.fromkeys(enabled_aliases))
    if not enabled_list:
        return []

    allow_all = bool(project_policy.get("allow_all_models"))
    if allow_all:
        proj_set: Set[str] = set(enabled_list)
    else:
        p_models = _extract_models(project_policy)
        if p_models is _MISSING or p_models is None or not p_models:
            return []
        proj_set = set(p_models)

    u_models = _extract_models(user_policy)
    if u_models is _MISSING or u_models is None:
        user_set: Optional[Set[str]] = None
    else:
        user_set = set(u_models)

    return [
        alias
        for alias in enabled_list
        if alias in proj_set and (user_set is None or alias in user_set)
    ]


def preset_to_persona_entry(preset: ODCRolePreset) -> Tuple[Tuple[str, ...], str]:
    """Return ``(capabilities, default_route)`` for synchronizing into ``auth.py``."""
    return (preset.capabilities, preset.default_route)
