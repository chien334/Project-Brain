# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""M7 Client & Executive Portal REST API routes for Project-Brain v3.1.0.

Exposes strictly client-safe approved project summaries, immutable Client UAT
sign-off, and sandboxed release-pack ZIP downloads:
- `GET /portal/summary?project_id=P&release_tag?`
- `POST /portal/uat/cycles/{cycle_id}/client-signoff`
- `GET /portal/release-pack.zip?project_id=P&release_tag?`
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import re
import time
import zipfile
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from ...core.config import env
from ...core.db import db
from ...core.tenant_manager import (
    _effective_root_branch,
    is_multi_db_enabled,
    parse_tenant_spec,
    tenant_manager,
)
from ...graphify_engine import (
    doc_governance,
    doc_versioning,
    learning_engine,
    pm_release,
    qc_uat,
)
from ...graphify_engine.v31_contracts import get_audit_hook
from ..security_guards import sanitize_download_filename
from . import auth

logger = logging.getLogger("server.routes.portal")

router = APIRouter(prefix="/portal", tags=["portal"])

_MAX_CLIENT_SIGNOFF_NOTES_LEN = 2000
_ALLOWED_SIGNOFF_DECISIONS = frozenset({"approved", "rejected", "conditional"})


class ClientSignoffRequest(BaseModel):
    project_id: str = Field(..., min_length=1)
    decision: Optional[str] = None
    client_signoff_status: Optional[str] = None
    notes: Optional[str] = None
    client_signoff_notes: Optional[str] = None


def _check_read_only() -> None:
    if (
        getattr(env, "read_only", False)
        or os.getenv("PB_READ_ONLY", "false").strip().lower() in ("true", "1", "yes")
        or os.getenv("OM_READ_ONLY", "false").strip().lower() in ("true", "1", "yes")
    ):
        raise HTTPException(
            status_code=403,
            detail="Operation not permitted: Server is running in Read-Only mode.",
        )


def _sanitize_portal_text(value: Any) -> str:
    """Strip stacktraces, prompt delimiters, external image URLs, and host filesystem paths."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    cleaned = re.sub(r"</?pb_learned_rules[^>]*>", "", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"</?pb_doc_nonce[^>]*>", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"!\[[^\]]*\]\(https?://[^)]+\)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"Traceback \(most recent call last\):.*", "", cleaned, flags=re.DOTALL)
    cleaned = re.sub(
        r"(?:[A-Za-z]:\\|/(?:Users|home|var|tmp|private|etc|opt|usr)/)[^\s\"'<>]+",
        "[redacted-path]",
        cleaned,
    )
    return cleaned.strip()


def _resolve_portal_project_branch(
    project_id: str, branch: Optional[str] = None
) -> Tuple[str, str]:
    raw_proj = str(project_id or "").strip()
    if not raw_proj:
        raise HTTPException(status_code=400, detail="project_id is required")
    default_br = str(branch or "").strip() or _effective_root_branch()
    proj, _, parsed_br = parse_tenant_spec(raw_proj, default_branch=default_br)
    eff_branch = (
        str(branch).strip()
        if (branch and str(branch).strip() and (":" not in raw_proj or str(branch).strip() != "main"))
        else parsed_br
    )
    return proj, eff_branch


def _has_project_store(project_id: str, branch: str) -> bool:
    if not is_multi_db_enabled():
        return True
    if tenant_manager.has_branch(project_id, _effective_root_branch(), source_id="__default__"):
        return True
    if tenant_manager.has_branch(project_id, branch, source_id="__default__"):
        return True
    try:
        for src in tenant_manager.list_project_sources(project_id):
            sid = str(src.get("source_id") or "").strip()
            if sid and tenant_manager.has_branch(project_id, branch, source_id=sid):
                return True
    except Exception:
        pass
    return False


def _is_strictly_approved_active_doc(doc: Dict[str, Any]) -> bool:
    return (
        str(doc.get("status") or "").strip().lower() == "active"
        and str(doc.get("approval_status") or "auto_approved").strip().lower()
        in ("approved", "auto_approved")
    )


def _format_client_safe_doc(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": doc.get("id"),
        "doc_key": doc.get("doc_key"),
        "title": _sanitize_portal_text(doc.get("title") or doc.get("filename") or doc.get("doc_key")),
        "version": doc.get("version"),
        "doc_role": doc.get("doc_role") or "general",
        "scope": doc.get("scope") or "source",
        "source_id": doc.get("source_id") or "__default__",
        "branch": doc.get("branch") or "main",
        "status": doc.get("status"),
        "approval_status": doc.get("approval_status") or "auto_approved",
        "approved_by": doc.get("approved_by"),
        "approved_at": doc.get("approved_at"),
        "language": doc.get("language") or "en",
        "total_units": int(doc.get("total_units") or 0),
        "updated_at": doc.get("updated_at") or doc.get("created_at"),
        "created_at": doc.get("created_at"),
    }


def _collect_approved_portal_docs(project_id: str, branch: str) -> List[Dict[str, Any]]:
    """Return ONLY `status='active' AND approval_status IN ('approved','auto_approved')` docs."""
    collected: List[Dict[str, Any]] = []
    for src_arg, inc_shared in ((None, False), ("__shared__", True)):
        try:
            collected.extend(
                doc_versioning.list_documents(
                    project_id,
                    branch=branch,
                    status="active",
                    source_id=src_arg,
                    include_shared=inc_shared,
                    approved_only=True,
                )
            )
        except Exception as exc:
            logger.debug("Portal doc list skipped (%s/%s): %s", project_id, src_arg, exc)

    try:
        sources = tenant_manager.list_project_sources(project_id)
    except Exception:
        sources = []

    for src in sources:
        sid = str(src.get("source_id") or "").strip()
        if not sid or sid in ("__default__", "__shared__"):
            continue
        if is_multi_db_enabled() and not tenant_manager.has_branch(
            project_id, branch, source_id=sid
        ):
            continue
        try:
            collected.extend(
                doc_versioning.list_documents(
                    project_id,
                    branch=branch,
                    status="active",
                    source_id=sid,
                    include_shared=False,
                    approved_only=True,
                )
            )
        except Exception as exc:
            logger.debug("Portal source doc list skipped (%s@%s): %s", project_id, sid, exc)

    deduped: List[Dict[str, Any]] = []
    seen: Set[Tuple[str, str, str, str, str]] = set()
    for row in collected:
        if not _is_strictly_approved_active_doc(row):
            continue
        sig = (
            str(row.get("project_id") or project_id),
            str(row.get("source_id") or "__default__"),
            str(row.get("branch") or branch),
            str(row.get("doc_key") or ""),
            str(row.get("version") or ""),
        )
        if sig in seen:
            continue
        seen.add(sig)
        deduped.append(_format_client_safe_doc(row))

    deduped.sort(key=lambda d: int(d.get("updated_at") or d.get("created_at") or 0), reverse=True)
    return deduped


def _collect_portal_uat_cycles(
    project_id: str,
    branch: str,
    release_tag: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Return ONLY `cycle_type IN ('uat', 'release_gate')` with QC & Client sign-off status."""
    if not _has_project_store(project_id, branch):
        return []
    try:
        cycles = qc_uat.list_uat_cycles(
            project_id,
            release_tag=release_tag,
            branch=branch,
        )
    except Exception as exc:
        logger.debug("Portal UAT cycles lookup skipped for %s: %s", project_id, exc)
        return []

    portal_cycles: List[Dict[str, Any]] = []
    for cyc in cycles:
        ctype = str(cyc.get("cycle_type") or "").strip().lower()
        cstatus = str(cyc.get("status") or "").strip().lower()
        if ctype not in ("uat", "release_gate") or cstatus == "archived":
            continue

        try:
            execs = qc_uat.list_uat_executions(project_id, str(cyc["id"]))
        except Exception:
            execs = []

        total_e = len(execs)
        passed_e = sum(1 for e in execs if str(e.get("status") or "").lower() == "pass")
        failed_e = sum(1 for e in execs if str(e.get("status") or "").lower() == "fail")
        blocked_e = sum(1 for e in execs if str(e.get("status") or "").lower() == "blocked")
        pending_e = sum(1 for e in execs if str(e.get("status") or "").lower() == "pending")
        skipped_e = sum(1 for e in execs if str(e.get("status") or "").lower() == "skipped")
        denom_e = total_e - skipped_e
        pass_rate = round((passed_e / denom_e) * 100.0, 2) if denom_e > 0 else 0.0

        portal_cycles.append(
            {
                "id": cyc.get("id"),
                "cycle_code": cyc.get("cycle_code"),
                "title": _sanitize_portal_text(cyc.get("title") or cyc.get("name") or ""),
                "cycle_type": ctype,
                "release_tag": cyc.get("release_tag"),
                "branch": cyc.get("branch") or branch,
                "status": cstatus,
                "qc_signed_off": cstatus == "signed_off",
                "qc_signoff_status": "signed_off" if cstatus == "signed_off" else cstatus,
                "signoff_by": cyc.get("signoff_by"),
                "signoff_at": cyc.get("signoff_at"),
                "client_signoff_status": cyc.get("client_signoff_status"),
                "client_signoff_by": cyc.get("client_signoff_by"),
                "client_signoff_at": cyc.get("client_signoff_at"),
                "client_signoff_notes": _sanitize_portal_text(
                    cyc.get("client_signoff_notes") or ""
                ),
                "progress": {
                    "total": total_e,
                    "passed": passed_e,
                    "failed": failed_e,
                    "blocked": blocked_e,
                    "pending": pending_e,
                    "skipped": skipped_e,
                    "pass_rate": pass_rate,
                },
            }
        )
    return portal_cycles


def _build_client_safe_release_health(
    project_id: str,
    branch: str,
    release_tag: Optional[str] = None,
) -> Dict[str, Any]:
    """Build client-safe release health summary without internal comments, paths, or stacktraces."""
    readiness = pm_release.compute_release_readiness(
        project_id,
        release_tag=release_tag,
        branch=branch,
    )
    uat_m = readiness.get("uat_metrics") or {}
    qc_so = readiness.get("qc_signoff")
    clean_qc_so = (
        {
            "cycle_id": qc_so.get("cycle_id"),
            "cycle_code": qc_so.get("cycle_code"),
            "status": qc_so.get("status"),
            "signed_off": bool(qc_so.get("signed_off")),
            "signoff_by": qc_so.get("signoff_by"),
            "signoff_at": qc_so.get("signoff_at"),
        }
        if isinstance(qc_so, dict)
        else None
    )
    client_so = readiness.get("client_signoff")
    clean_client_so = (
        {
            "cycle_id": client_so.get("cycle_id"),
            "cycle_code": client_so.get("cycle_code"),
            "status": client_so.get("status"),
            "approved": bool(client_so.get("approved")),
            "client_signoff_by": client_so.get("client_signoff_by"),
            "client_signoff_at": client_so.get("client_signoff_at"),
            "client_signoff_notes": _sanitize_portal_text(
                client_so.get("client_signoff_notes") or ""
            ),
        }
        if isinstance(client_so, dict)
        else None
    )
    by_prio = readiness.get("by_priority") or uat_m.get("by_priority") or {}
    agg_total = 0
    agg_passed = 0
    agg_failed = 0
    agg_blocked = 0
    agg_skipped = 0
    if isinstance(by_prio, dict):
        for bucket in by_prio.values():
            if isinstance(bucket, dict):
                agg_total += int(bucket.get("total") or 0)
                agg_passed += int(bucket.get("passed") or 0)
                agg_failed += int(bucket.get("failed") or 0)
                agg_blocked += int(bucket.get("blocked") or 0)
                agg_skipped += int(bucket.get("skipped") or 0)

    total_exec = int(uat_m.get("total_executions") or agg_total or 0)
    passed_cnt = int(uat_m.get("passed_count") or agg_passed or 0)
    failed_cnt = int(uat_m.get("failed_count") or agg_failed or 0)
    blocked_cnt = int(uat_m.get("blocked_count") or agg_blocked or 0)
    denom_exec = max(0, total_exec - agg_skipped)
    computed_pass_rate = (
        round((passed_cnt / denom_exec) * 100.0, 2) if denom_exec > 0 else 0.0
    )
    overall_pass_rate = float(
        uat_m.get("overall_pass_rate")
        if uat_m.get("overall_pass_rate") is not None
        else computed_pass_rate
    )
    p0_failures = int(
        uat_m.get("p0_failures")
        if uat_m.get("p0_failures") is not None
        else readiness.get("p0_uat_failures") or 0
    )

    return {
        "verdict": str(readiness.get("verdict") or "NO_GO"),
        "verdict_label": str(readiness.get("verdict_label") or "NO_GO"),
        "score": float(readiness.get("score") or 0.0),
        "release_tag": release_tag,
        "blocker_count": int(readiness.get("blocker_count") or 0),
        "waiver_count": int(readiness.get("waiver_count") or 0),
        "uat_summary": {
            "overall_pass_rate": overall_pass_rate,
            "blocked_pct": float(uat_m.get("blocked_pct") or readiness.get("blocked_pct") or 0.0),
            "total_executions": total_exec,
            "passed_count": passed_cnt,
            "failed_count": failed_cnt,
            "blocked_count": blocked_cnt,
            "p0_failures": p0_failures,
            "by_priority": by_prio,
            "qc_signoff": clean_qc_so,
            "client_signoff": clean_client_so,
        },
    }


def _fetch_approved_markdown(
    project_id: str,
    doc: Dict[str, Any],
) -> str:
    """Fetch full approved active markdown for a document across paginated units."""
    doc_key = str(doc.get("doc_key") or "")
    version = str(doc.get("version") or "")
    branch = str(doc.get("branch") or "main")
    source_id = str(doc.get("source_id") or "__default__")
    if not doc_key or not version:
        return ""

    chunks: List[str] = []
    offset = 0
    limit = 200
    while True:
        res = doc_versioning.get_document_content(
            project_id=project_id,
            doc_key=doc_key,
            version=version,
            branch=branch,
            source_id=source_id,
            unit_offset=offset,
            unit_limit=limit,
            format="markdown",
            approved_only=True,
        )
        md = str(res.get("markdown_content") or "").strip()
        if md:
            chunks.append(md)
        total = int(res.get("total_units") or 0)
        fetched = len(res.get("units") or [])
        offset += fetched
        if fetched == 0 or offset >= total:
            break
    return "\n\n".join(chunks).strip()


def _collect_client_release_notes_sync(
    project_id: str,
    branch: str,
    release_tag: Optional[str],
    approved_docs: List[Dict[str, Any]],
    generated_client_summary: str,
) -> Dict[str, Any]:
    """Assemble strictly approved release notes and frozen baseline client summaries."""
    approved_rn_docs: List[Dict[str, Any]] = []
    for doc in approved_docs:
        if str(doc.get("doc_role") or "").strip().lower() != "release_notes":
            continue
        try:
            content = _sanitize_portal_text(_fetch_approved_markdown(project_id, doc))
        except Exception:
            content = ""
        approved_rn_docs.append(
            {
                "doc_key": doc.get("doc_key"),
                "version": doc.get("version"),
                "title": doc.get("title"),
                "source_id": doc.get("source_id"),
                "approved_at": doc.get("approved_at"),
                "markdown_content": content,
            }
        )

    baseline_summaries: List[Dict[str, Any]] = []
    if _has_project_store(project_id, branch):
        try:
            baselines = doc_governance.list_baselines(
                project_id, branch=branch, include_items=False
            )
            for bl in baselines:
                b_status = str(bl.get("status") or "").strip().lower()
                if b_status not in ("frozen", "released"):
                    continue
                if release_tag and str(bl.get("release_tag") or "").strip() != str(release_tag).strip():
                    continue
                c_sum = _sanitize_portal_text(bl.get("client_summary") or "")
                if c_sum:
                    baseline_summaries.append(
                        {
                            "release_tag": bl.get("release_tag"),
                            "title": _sanitize_portal_text(bl.get("title") or bl.get("release_tag")),
                            "status": b_status,
                            "client_summary": c_sum,
                            "frozen_at": bl.get("frozen_at"),
                        }
                    )
        except Exception as exc:
            logger.debug("Portal baseline summary lookup skipped for %s: %s", project_id, exc)

    clean_summary = _sanitize_portal_text(generated_client_summary)
    return {
        "release_tag": release_tag,
        "client_summary": clean_summary,
        "approved_documents": approved_rn_docs,
        "baseline_summaries": baseline_summaries,
    }


def _count_client_visible_rules(project_id: str, branch: str) -> int:
    if not _has_project_store(project_id, branch):
        return 0
    try:
        rules = learning_engine.list_learned_rules(
            project_id,
            client_only=True,
            limit=1000,
        )
        return sum(
            1
            for r in rules
            if str(r.get("status") or "").strip().lower() == "active"
            and str(r.get("visibility") or "").strip().lower() == "client_visible"
        )
    except Exception as exc:
        logger.debug("Portal client_visible rules count skipped for %s: %s", project_id, exc)
        return 0


def _build_portal_summary_sync(
    project_id: str,
    branch: str,
    release_tag: Optional[str],
    generated_client_summary: str,
) -> Dict[str, Any]:
    approved_docs = _collect_approved_portal_docs(project_id, branch)
    release_health = _build_client_safe_release_health(
        project_id, branch, release_tag=release_tag
    )
    uat_cycles = _collect_portal_uat_cycles(project_id, branch, release_tag=release_tag)
    client_release_notes = _collect_client_release_notes_sync(
        project_id,
        branch,
        release_tag,
        approved_docs,
        generated_client_summary,
    )
    client_visible_rules_count = _count_client_visible_rules(project_id, branch)
    return {
        "status": "ok",
        "project_id": project_id,
        "branch": branch,
        "release_tag": release_tag,
        "approved_documents": approved_docs,
        "release_health": release_health,
        "uat_cycles": uat_cycles,
        "client_release_notes": client_release_notes,
        "client_visible_rules_count": client_visible_rules_count,
    }


def _build_release_pack_zip_sync(
    project_id: str,
    branch: str,
    release_tag: Optional[str],
    generated_client_summary: str,
) -> Tuple[bytes, int]:
    """Assemble in-memory ZIP containing ONLY approved/client-visible release artifacts."""
    summary = _build_portal_summary_sync(
        project_id,
        branch,
        release_tag,
        generated_client_summary,
    )
    approved_docs = summary["approved_documents"]
    release_health = summary["release_health"]
    uat_cycles = summary["uat_cycles"]
    client_rn = summary["client_release_notes"]
    uat_sum = release_health["uat_summary"]
    eff_tag = release_tag or "latest"
    now_ms = int(time.time() * 1000)

    # 1. README_EXECUTIVE_SUMMARY.md
    qc_so = uat_sum.get("qc_signoff") or {}
    cl_so = uat_sum.get("client_signoff") or {}
    exec_lines: List[str] = [
        f"# Executive Release Summary: {project_id}",
        "",
        f"- **Release Tag**: `{eff_tag}`",
        f"- **Branch**: `{branch}`",
        f"- **Release Verdict**: **{release_health['verdict']}** (`{release_health['verdict_label']}`)",
        f"- **Readiness Score**: `{release_health['score']}/100`",
        f"- **Active Blockers**: {release_health['blocker_count']}",
        f"- **Waivers Applied**: {release_health['waiver_count']}",
        "",
        "## UAT & Sign-Off Summary",
        f"- **Overall UAT Pass Rate**: `{uat_sum['overall_pass_rate']}%` "
        f"({uat_sum['passed_count']}/{uat_sum['total_executions']} passed, "
        f"{uat_sum['failed_count']} failed, {uat_sum['blocked_count']} blocked)",
        f"- **P0 Failures**: {uat_sum['p0_failures']}",
        f"- **Internal QC Sign-Off**: `{qc_so.get('status') or 'pending'}`"
        + (f" (by `{qc_so.get('signoff_by')}`)" if qc_so.get("signoff_by") else ""),
        f"- **Client UAT Sign-Off**: `{cl_so.get('status') or 'pending'}`"
        + (f" (by `{cl_so.get('client_signoff_by')}`)" if cl_so.get("client_signoff_by") else ""),
        "",
        "## Approved Documents Included",
    ]
    if approved_docs:
        for d in approved_docs:
            exec_lines.append(
                f"- `{d['doc_key']}` `{d['version']}` ({d['doc_role']}) — {d['title']}"
            )
    else:
        exec_lines.append("- No approved active documents available for this release.")
    exec_md = "\n".join(exec_lines).strip() + "\n"

    # 2. RELEASE_NOTES.md (strictly client_summary & client_visible rules)
    rn_parts: List[str] = []
    if client_rn.get("client_summary"):
        rn_parts.append(str(client_rn["client_summary"]).strip())
    for bl_sum in client_rn.get("baseline_summaries") or []:
        rn_parts.append(
            f"## Baseline Summary ({bl_sum['release_tag']})\n\n{bl_sum['client_summary']}"
        )
    for rn_doc in client_rn.get("approved_documents") or []:
        if rn_doc.get("markdown_content"):
            rn_parts.append(
                f"## {rn_doc['title']} ({rn_doc['version']})\n\n{rn_doc['markdown_content']}"
            )
    release_notes_md = (
        "\n\n---\n\n".join(p for p in rn_parts if p).strip() + "\n"
        if rn_parts
        else f"# Release Notes: {eff_tag}\n\nNo release notes published yet.\n"
    )

    # 3. UAT_SIGNOFF_SUMMARY.json (high-level UAT metrics, zero stacktraces)
    uat_signoff_payload = {
        "project_id": project_id,
        "branch": branch,
        "release_tag": release_tag,
        "generated_at": now_ms,
        "release_health": {
            "verdict": release_health["verdict"],
            "verdict_label": release_health["verdict_label"],
            "score": release_health["score"],
            "blocker_count": release_health["blocker_count"],
            "waiver_count": release_health["waiver_count"],
        },
        "uat_summary": uat_sum,
        "uat_cycles": uat_cycles,
    }
    uat_json_str = json.dumps(uat_signoff_payload, indent=2, ensure_ascii=False) + "\n"

    # 4. Build ZIP in memory
    buf = io.BytesIO()
    used_names: Set[str] = set()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("README_EXECUTIVE_SUMMARY.md", exec_md.encode("utf-8"))
        zf.writestr("RELEASE_NOTES.md", release_notes_md.encode("utf-8"))
        zf.writestr("UAT_SIGNOFF_SUMMARY.json", uat_json_str.encode("utf-8"))

        for doc in approved_docs:
            safe_key = sanitize_download_filename(str(doc.get("doc_key") or "doc"))
            safe_ver = sanitize_download_filename(str(doc.get("version") or "v1"))
            arc_name = f"approved_docs/{safe_key}_{safe_ver}.md"
            if arc_name in used_names:
                safe_src = sanitize_download_filename(str(doc.get("source_id") or "src"))
                arc_name = f"approved_docs/{safe_key}_{safe_src}_{safe_ver}.md"
            used_names.add(arc_name)

            try:
                body_md = _fetch_approved_markdown(project_id, doc)
            except Exception:
                body_md = ""
            header = (
                f"<!-- doc_key: {doc.get('doc_key')} | version: {doc.get('version')} "
                f"| approval_status: {doc.get('approval_status')} -->\n\n"
            )
            full_doc_md = header + (body_md or f"# {doc.get('title')}\n") + "\n"
            zf.writestr(arc_name, full_doc_md.encode("utf-8"))

    return buf.getvalue(), len(approved_docs)


@router.get("/summary")
async def get_portal_summary(
    project_id: str = Query(..., description="Project ID"),
    release_tag: Optional[str] = Query(default=None),
    branch: Optional[str] = Query(default=None),
    request: Request = None,
):
    """Return client-safe portal summary (approved docs, release health, UAT cycles, client release notes)."""
    clean_proj = (project_id or "").strip()
    auth._require_capability(request, min_role="reader", project_id=clean_proj)
    proj, eff_branch = _resolve_portal_project_branch(clean_proj, branch)

    try:
        rn_res = await pm_release.generate_release_notes(
            proj,
            from_ref=release_tag or "initial",
            to_ref=release_tag or "current",
            branch=eff_branch,
            release_tag=release_tag,
            save_as_doc=False,
        )
        client_summary = str(rn_res.get("client_summary") or "")
    except Exception as exc:
        logger.debug("Portal release notes generation fallback for %s: %s", proj, exc)
        client_summary = ""

    return await asyncio.to_thread(
        _build_portal_summary_sync,
        proj,
        eff_branch,
        release_tag,
        client_summary,
    )


@router.post("/uat/cycles/{cycle_id}/client-signoff")
async def post_portal_client_signoff(
    cycle_id: str,
    req: ClientSignoffRequest,
    request: Request = None,
):
    """Record immutable Client UAT sign-off (`approved | rejected | conditional`)."""
    _check_read_only()
    clean_proj = (req.project_id or "").strip()
    if not clean_proj:
        raise HTTPException(status_code=400, detail="project_id is required")

    account = auth._require_capability(
        request,
        min_role="reader",
        project_id=clean_proj,
        disallow_seed_token=True,
    )
    if account is not None:
        eff_role = str(account.get("role") or "reader").strip().lower()
        eff_persona = str(account.get("primary_persona") or "").strip().lower()
        eff_caps = set(account.get("capabilities") or ())
        is_allowed_actor = (
            eff_role == "admin"
            or "uat:client_signoff" in eff_caps
            or (eff_persona == "pm" and ("uat:signoff" in eff_caps or "release:gate" in eff_caps))
        )
        if not is_allowed_actor:
            detail = (
                "Permission denied: Client UAT sign-off requires client, pm, or admin role."
            )
            auth._record_capability_denial(
                account,
                request,
                project_id=clean_proj,
                source_id=None,
                reason="missing_client_signoff_permission",
                detail=detail,
            )
            raise HTTPException(status_code=403, detail=detail)

    eff_decision = req.decision if req.decision is not None else req.client_signoff_status
    if eff_decision is None or str(eff_decision).strip().lower() not in _ALLOWED_SIGNOFF_DECISIONS:
        raise HTTPException(
            status_code=400,
            detail="decision is required and must be one of: approved, rejected, conditional",
        )
    eff_notes = req.notes if req.notes is not None else (req.client_signoff_notes or "")
    if len(eff_notes) > _MAX_CLIENT_SIGNOFF_NOTES_LEN:
        raise HTTPException(
            status_code=400,
            detail=f"notes exceed maximum length of {_MAX_CLIENT_SIGNOFF_NOTES_LEN} characters",
        )

    proj, _ = _resolve_portal_project_branch(clean_proj)
    actor_username = str((account or {}).get("username") or "client")
    actor_role = str((account or {}).get("role") or "reader")
    actor_persona = str((account or {}).get("primary_persona") or "client")
    auth_method = str((account or {}).get("auth_method") or "internal")
    has_default_token = bool((account or {}).get("has_default_token", False))

    try:
        updated = qc_uat.client_signoff_uat_cycle(
            proj,
            cycle_id,
            actor_username=actor_username,
            decision=str(eff_decision).strip().lower(),
            notes=eff_notes,
            has_default_token=has_default_token,
            actor_role=actor_role,
            actor_persona=actor_persona,
            auth_method=auth_method,
        )
    except qc_uat.ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except qc_uat.GovernancePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except qc_uat.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except qc_uat.ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return {
        "status": "ok",
        "project_id": proj,
        "cycle_id": cycle_id,
        "client_signoff_status": updated.get("client_signoff_status"),
        "client_signoff_by": updated.get("client_signoff_by"),
        "client_signoff_at": updated.get("client_signoff_at"),
        "client_signoff_notes": _sanitize_portal_text(updated.get("client_signoff_notes") or ""),
        "cycle": updated,
    }


@router.get("/release-pack.zip")
async def get_portal_release_pack_zip(
    project_id: str = Query(..., description="Project ID"),
    release_tag: Optional[str] = Query(default=None),
    branch: Optional[str] = Query(default=None),
    request: Request = None,
):
    """Build and download an approved/client-visible release-pack ZIP bundle."""
    clean_proj = (project_id or "").strip()
    account = auth._require_capability(
        request,
        min_role="reader",
        capability="export:download",
        project_id=clean_proj,
    )
    proj, eff_branch = _resolve_portal_project_branch(clean_proj, branch)

    try:
        rn_res = await pm_release.generate_release_notes(
            proj,
            from_ref=release_tag or "initial",
            to_ref=release_tag or "current",
            branch=eff_branch,
            release_tag=release_tag,
            save_as_doc=False,
        )
        client_summary = str(rn_res.get("client_summary") or "")
    except Exception as exc:
        logger.debug("Portal release-pack release notes fallback for %s: %s", proj, exc)
        client_summary = ""

    zip_bytes, approved_count = await asyncio.to_thread(
        _build_release_pack_zip_sync,
        proj,
        eff_branch,
        release_tag,
        client_summary,
    )

    safe_proj = sanitize_download_filename(re.sub(r"[^A-Za-z0-9_.-]+", "_", proj).strip("_") or "project")
    dl_filename = sanitize_download_filename(f"release_pack_{safe_proj}.zip")
    headers = {
        "Content-Disposition": f'attachment; filename="{dl_filename}"',
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox",
    }

    try:
        if _has_project_store(proj, eff_branch):
            if db.conn is None:
                db.connect()
            get_audit_hook().record_audit(
                project_id=proj,
                entity_type="export",
                entity_key=dl_filename,
                action="download_release_pack",
                actor_username=str((account or {}).get("username") or "system"),
                actor_role=str((account or {}).get("role") or "reader"),
                actor_persona=str((account or {}).get("primary_persona") or "client"),
                auth_method=str((account or {}).get("auth_method") or "internal"),
                branch=eff_branch,
                status="success",
                summary=f"Downloaded client release pack {dl_filename} ({approved_count} approved docs)",
                after_state={
                    "filename": dl_filename,
                    "release_tag": release_tag,
                    "approved_doc_count": approved_count,
                    "bytes": len(zip_bytes),
                },
                credential_id=(account or {}).get("credential_id"),
                ip_address=auth._client_ip(request),
                user_agent=auth._user_agent(request),
            )
    except Exception as exc:
        logger.debug("Audit hook skipped for portal release-pack download (%s): %s", proj, exc)

    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers=headers,
    )
