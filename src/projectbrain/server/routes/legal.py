# Copyright (c) 2025-2026 LE QUYET CHIEN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
"""Read-only public legal ownership and Vietnam compliance endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from ...core.legal_metadata import (
    get_legal_document,
    get_legal_info,
    get_legal_seal_report,
)

router = APIRouter(prefix="/legal", tags=["legal"])

_NO_STORE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


@router.get("/info")
def legal_info() -> JSONResponse:
    """Return copyright ownership, license summary, frameworks, and document index."""
    return JSONResponse(content=get_legal_info(), headers=_NO_STORE_HEADERS)


@router.get("/seal")
def legal_seal() -> JSONResponse:
    """Return the safe public Ed25519 source ownership seal verification report."""
    return JSONResponse(content=get_legal_seal_report(), headers=_NO_STORE_HEADERS)


@router.get("/document/{doc_key}")
def legal_document(doc_key: str) -> JSONResponse:
    """Return a single allowlisted legal or compliance document."""
    payload = get_legal_document(doc_key)
    if payload is None:
        raise HTTPException(status_code=404, detail="Legal document not found")
    return JSONResponse(content=payload, headers=_NO_STORE_HEADERS)
