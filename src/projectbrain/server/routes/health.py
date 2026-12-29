# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ...gateway.upstream_pool import registry as upstream_registry

logger = logging.getLogger("projectbrain.health")

router = APIRouter()


@router.get("/health")
async def health_check():
    return {"status": "ok", "service": "projectbrain-py"}


@router.get("/health/gateway")
async def gateway_health_check():
    """Return a non-sensitive AI gateway health summary for the Topbar indicator."""
    try:
        summary = upstream_registry.get_gateway_health_summary(
            include_admin_details=False
        )
        payload = {
            "status": summary.get("status", "offline"),
            "active_alias": summary.get("active_alias"),
            "active_upstream_name": summary.get("active_upstream_name"),
            "active_model_name": summary.get("active_model_name"),
            "healthy_upstreams": int(summary.get("healthy_upstreams") or 0),
            "total_upstreams": int(summary.get("total_upstreams") or 0),
            "failover_active": bool(summary.get("failover_active")),
        }
    except Exception as exc:
        logger.warning("Gateway health summary failed: %s", type(exc).__name__)
        payload = {
            "status": "offline",
            "active_alias": None,
            "active_upstream_name": None,
            "active_model_name": None,
            "healthy_upstreams": 0,
            "total_upstreams": 0,
            "failover_active": False,
        }
    return JSONResponse(
        content=payload,
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )
