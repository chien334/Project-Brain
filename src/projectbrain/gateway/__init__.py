# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""GES ODC Local AI Gateway & Hierarchical IAM package.

Submodules and symbols are exported lazily so partial imports during staged
builds or isolated unit tests never pull in unrelated sibling modules.
"""

from __future__ import annotations

import importlib
from typing import Any, Dict, FrozenSet, Tuple

_LAZY_SUBMODULES: FrozenSet[str] = frozenset(
    {
        "config",
        "db_tx",
        "dlp",
        "oauth_service",
        "offboarding",
        "onboarding",
        "presets",
        "proxy",
        "quota",
        "schema",
        "upstream_pool",
        "validators",
    }
)

_LAZY_ATTRS: Dict[str, Tuple[str, str]] = {
    "GATEWAY_MASTER_TABLES": ("schema", "GATEWAY_MASTER_TABLES"),
    "GW_SETTING_KEYS": ("config", "GW_SETTING_KEYS"),
    "GatewaySettings": ("config", "GatewaySettings"),
    "GatewaySettingsError": ("config", "GatewaySettingsError"),
    "MCP_ACCOUNT_GES_COLUMNS": ("schema", "MCP_ACCOUNT_GES_COLUMNS"),
    "apply_odc_auth_locks": ("config", "apply_odc_auth_locks"),
    "atomic_txn": ("db_tx", "atomic_txn"),
    "ensure_gateway_schema": ("schema", "ensure_gateway_schema"),
    "execute_rowcount": ("db_tx", "execute_rowcount"),
    "fetchall": ("db_tx", "fetchall"),
    "fetchone": ("db_tx", "fetchone"),
    "gateway_tables_present": ("schema", "gateway_tables_present"),
    "get_gateway_settings": ("config", "get_gateway_settings"),
    "is_odc_local_only": ("config", "is_odc_local_only"),
    "select_for_update": ("db_tx", "select_for_update"),
    "update_gateway_settings": ("config", "update_gateway_settings"),
}

__all__ = sorted(_LAZY_ATTRS.keys())


def __getattr__(name: str) -> Any:
    if name in _LAZY_ATTRS:
        submod_name, attr_name = _LAZY_ATTRS[name]
        mod = importlib.import_module(f".{submod_name}", __name__)
        return getattr(mod, attr_name)
    if name in _LAZY_SUBMODULES:
        return importlib.import_module(f".{name}", __name__)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals().keys()) | set(_LAZY_ATTRS.keys()) | set(_LAZY_SUBMODULES))
