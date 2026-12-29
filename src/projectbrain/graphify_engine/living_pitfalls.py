# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
"""Living Project Pitfalls & Patterns Page engine for Project-Brain M8 v2.

Provides strictly acyclic, zero-LLM deterministic management of
`project_living_pages` with:
- Block-level retraction detection (`partition_retracted`)
- Byte-for-byte preserving incremental updates (`apply_delta_ops`)
- Sanitized deterministic Markdown rendering (`render_pitfalls_markdown`)
- Multi-tenant page synchronization (`sync_project_pitfalls_page`)
- Zero-LLM, portal-isolated retrieval (`get_project_pitfalls_page` /
  `get_living_pitfalls_page`)

Import boundary (strictly acyclic):
Only imports stdlib, `core.db`, `core.tenant_manager`, and
`server.security_guards`. Never imports `mistake_consolidator` or
`learning_engine`.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import time
import uuid
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from ..core.db import db
from ..core.tenant_manager import (
    _effective_root_branch,
    parse_tenant_spec,
    tenant_context,
    tenant_manager,
)
from ..server.security_guards import (
    strip_external_markdown_images,
    strip_memory_echo_blocks,
    strip_prompt_injection_delimiters,
)

logger = logging.getLogger(__name__)

DEFAULT_PITFALLS_SLUG: str = "pitfalls"
DEFAULT_PITFALLS_TITLE: str = "Project Pitfalls & Lessons"
VALID_VISIBILITIES: Tuple[str, ...] = ("internal", "client_visible")
VALID_DELTA_OPS: Tuple[str, ...] = (
    "append_block",
    "update_block",
    "remove_block",
    "replace_all",
)
_RETRACTED_NOTE_RE = re.compile(r"^\[Retracted earlier claim:\s*([^\s\]]+)")
_SQL_IN_CHUNK_SIZE: int = 500


def _now_ms() -> int:
    return int(time.time() * 1000)


def _normalize_project_id(project_id: str) -> str:
    raw = str(project_id or "").strip()
    if not raw:
        raise ValueError("project_id is required")
    proj, _, _ = parse_tenant_spec(raw, default_branch=_effective_root_branch())
    return proj


def _resolve_project_root_branch(project_id: str) -> str:
    """Resolve canonical root branch for `project_id` via `tenant_manager` with fallback."""
    proj = str(project_id or "").strip()
    getter = getattr(tenant_manager, "get_project_root_branch", None)
    if callable(getter) and proj:
        try:
            val = getter(proj)
            if val and str(val).strip():
                return str(val).strip()
        except Exception:
            pass
    if proj:
        try:
            cached = getattr(tenant_manager, "_provisioned_projects", {}).get(proj)
            if isinstance(cached, Mapping) and cached.get("root_branch"):
                val = str(cached["root_branch"]).strip()
                if val:
                    return val
            for pid, rbr in tenant_manager.list_all_registered_root_branches():
                if pid == proj and rbr and str(rbr).strip():
                    return str(rbr).strip()
        except Exception:
            pass
    return _effective_root_branch()


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw))
    except Exception:
        return default


def _sanitize_text(text: Any) -> str:
    cleaned = strip_memory_echo_blocks("" if text is None else str(text))
    cleaned = strip_prompt_injection_delimiters(cleaned)
    cleaned = strip_external_markdown_images(cleaned)
    return cleaned.strip()


def _normalize_visibility(raw: Any) -> str:
    val = str(raw or "internal").strip().lower()
    return val if val in VALID_VISIBILITIES else "internal"


def _strictest_visibility(*values: Any) -> str:
    """Two-point visibility lattice: `internal` > `client_visible`."""
    if not values:
        return "client_visible"
    for raw in values:
        if _normalize_visibility(raw) != "client_visible":
            return "internal"
    return "client_visible"


def _filter_client_visible_retracted_notes(
    notes: Sequence[str],
    obs_by_id: Mapping[str, Mapping[str, Any]],
) -> List[str]:
    """Keep retracted-claim notes only when the referenced observation is `client_visible` (`SEC-06`)."""
    filtered: List[str] = []
    for raw_note in notes:
        note = str(raw_note or "").strip()
        if not note:
            continue
        match = _RETRACTED_NOTE_RE.match(note)
        if match:
            rid = match.group(1).strip()
            if (
                _normalize_visibility((obs_by_id.get(rid) or {}).get("visibility"))
                != "client_visible"
            ):
                continue
        filtered.append(note)
    return filtered


def _dedup_ids(ids: Sequence[Any]) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for raw in ids or ():
        item = str(raw or "").strip()
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _block_id_for_observation(observation_id: str) -> str:
    oid = str(observation_id or "").strip()
    return f"blk_{oid}"


def _build_block_from_observation(
    obs: Mapping[str, Any],
    *,
    block_id: Optional[str] = None,
    retracted_notes: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    obs_id = str(obs.get("observation_id") or "").strip()
    subj = _sanitize_text(obs.get("subject") or "general") or "general"
    facet = _sanitize_text(obs.get("facet") or "behavior") or "behavior"
    stmt = _sanitize_text(obs.get("statement") or "")
    proof_count = max(1, int(obs.get("proof_count") or 1))
    severity = str(obs.get("severity") or "medium").strip().lower() or "medium"
    vis = _normalize_visibility(obs.get("visibility"))
    updated_at = int(obs.get("updated_at") or _now_ms())

    stmt_core = stmt.rstrip(".")
    if stmt_core:
        body_md = f"{stmt_core} (proof_count: {proof_count}, severity: {severity})."
    else:
        body_md = f"Observation {obs_id} (proof_count: {proof_count}, severity: {severity})."

    notes = [_sanitize_text(n) for n in (retracted_notes or []) if _sanitize_text(n)]
    return {
        "block_id": block_id or _block_id_for_observation(obs_id),
        "heading": f"{subj} / {facet}",
        "body_md": body_md,
        "based_on_observation_ids": [obs_id] if obs_id else [],
        "retracted_notes": notes,
        "visibility": vis,
        "updated_at": updated_at,
    }


def _build_block_from_multiple_observations(
    block_id: str,
    observations: Sequence[Mapping[str, Any]],
    *,
    retracted_notes: Optional[Sequence[str]] = None,
    existing_heading: Optional[str] = None,
    updated_at: Optional[int] = None,
) -> Dict[str, Any]:
    obs_list = [o for o in observations if isinstance(o, Mapping)]
    obs_ids = _dedup_ids([o.get("observation_id") for o in obs_list])
    if len(obs_list) == 1:
        blk = _build_block_from_observation(
            obs_list[0], block_id=block_id, retracted_notes=retracted_notes
        )
        if updated_at is not None:
            blk["updated_at"] = int(updated_at)
        return blk

    first = obs_list[0]
    subj = _sanitize_text(first.get("subject") or "general") or "general"
    facet = _sanitize_text(first.get("facet") or "behavior") or "behavior"
    heading = _sanitize_text(existing_heading) if existing_heading else f"{subj} / {facet}"
    parts: List[str] = []
    for obs in obs_list:
        stmt = _sanitize_text(obs.get("statement") or "").rstrip(".")
        pc = max(1, int(obs.get("proof_count") or 1))
        sev = str(obs.get("severity") or "medium").strip().lower() or "medium"
        if stmt:
            parts.append(f"- {stmt} (proof_count: {pc}, severity: {sev}).")
    body_md = "\n".join(parts) if parts else ""
    vis = _strictest_visibility(*(o.get("visibility") for o in obs_list))
    notes = [_sanitize_text(n) for n in (retracted_notes or []) if _sanitize_text(n)]
    eff_ts = (
        int(updated_at)
        if updated_at is not None
        else max((int(o.get("updated_at") or 0) for o in obs_list), default=_now_ms())
    )
    return {
        "block_id": block_id,
        "heading": heading or f"{subj} / {facet}",
        "body_md": body_md,
        "based_on_observation_ids": obs_ids,
        "retracted_notes": notes,
        "visibility": vis,
        "updated_at": eff_ts,
    }


def _block_content_signature(block: Mapping[str, Any]) -> Tuple[Any, ...]:
    """Compare semantic block fields excluding `updated_at` to avoid spurious drift."""
    return (
        str(block.get("block_id") or ""),
        str(block.get("heading") or ""),
        str(block.get("body_md") or ""),
        tuple(_dedup_ids(block.get("based_on_observation_ids") or [])),
        tuple(str(n) for n in (block.get("retracted_notes") or [])),
        _normalize_visibility(block.get("visibility")),
    )


def partition_retracted(
    blocks: Sequence[Dict[str, Any]],
    observation_status_map: Mapping[str, str],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], bool]:
    """Return `(valid_blocks, retracted_blocks, grounding_gone)`.

    A block is retracted if any ID in its `based_on_observation_ids` maps to a
    status other than `"active"` (e.g., `"ended"`, `"superseded"`, or missing
    from `observation_status_map`). A block with no observation IDs is treated
    as ungrounded (retracted).

    `grounding_gone` is `True` iff `len(blocks) > 0 and len(valid_blocks) == 0`.
    """
    valid_blocks: List[Dict[str, Any]] = []
    retracted_blocks: List[Dict[str, Any]] = []

    for block in blocks:
        if not isinstance(block, dict):
            continue
        obs_ids = _dedup_ids(block.get("based_on_observation_ids") or [])
        if not obs_ids:
            retracted_blocks.append(block)
            continue

        is_retracted = False
        for oid in obs_ids:
            status = str(observation_status_map.get(oid, "")).strip().lower()
            if status != "active":
                is_retracted = True
                break
        if is_retracted:
            retracted_blocks.append(block)
        else:
            valid_blocks.append(block)

    total = len(valid_blocks) + len(retracted_blocks)
    grounding_gone = bool(total > 0 and len(valid_blocks) == 0)
    return valid_blocks, retracted_blocks, grounding_gone


def apply_delta_ops(
    blocks: Sequence[Dict[str, Any]],
    ops: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Apply block-level delta operations while leaving untouched blocks byte-for-byte identical.

    Supported ops:
    - `{"op": "append_block", "block": {...}}`
    - `{"op": "update_block", "block_id": "...", "block": {...}}`
    - `{"op": "remove_block", "block_id": "..."}`
    - `{"op": "replace_all", "blocks": [...]}`
    """
    current: List[Dict[str, Any]] = [b for b in blocks if isinstance(b, dict)]

    for op_item in ops or ():
        if not isinstance(op_item, Mapping):
            continue
        op_name = str(op_item.get("op") or "").strip().lower()
        if op_name not in VALID_DELTA_OPS:
            raise ValueError(f"Unsupported delta_op '{op_name}'; expected one of {VALID_DELTA_OPS}")

        if op_name == "replace_all":
            new_blocks = op_item.get("blocks") or []
            current = [copy.deepcopy(b) for b in new_blocks if isinstance(b, dict)]
            continue

        if op_name == "append_block":
            blk = op_item.get("block")
            if isinstance(blk, dict):
                current.append(copy.deepcopy(blk))
            continue

        if op_name == "update_block":
            target_id = str(
                op_item.get("block_id")
                or (op_item.get("block") or {}).get("block_id")
                or ""
            ).strip()
            new_blk = op_item.get("block")
            if not target_id or not isinstance(new_blk, dict):
                continue
            replaced = False
            for idx, existing_blk in enumerate(current):
                if str(existing_blk.get("block_id") or "").strip() == target_id:
                    updated_copy = copy.deepcopy(new_blk)
                    if not str(updated_copy.get("block_id") or "").strip():
                        updated_copy["block_id"] = target_id
                    current[idx] = updated_copy
                    replaced = True
                    break
            if not replaced:
                updated_copy = copy.deepcopy(new_blk)
                if not str(updated_copy.get("block_id") or "").strip():
                    updated_copy["block_id"] = target_id
                current.append(updated_copy)
            continue

        if op_name == "remove_block":
            target_id = str(op_item.get("block_id") or "").strip()
            if not target_id:
                continue
            current = [
                b for b in current if str(b.get("block_id") or "").strip() != target_id
            ]

    return current


def render_pitfalls_markdown(
    blocks: Sequence[Dict[str, Any]],
    *,
    title: str = DEFAULT_PITFALLS_TITLE,
    version: int = 1,
) -> str:
    """Pure deterministic Markdown renderer (zero LLM tokens)."""
    clean_title = _sanitize_text(title) or DEFAULT_PITFALLS_TITLE
    lines: List[str] = [f"# {clean_title} (v{int(version)})", ""]

    valid_list = [b for b in (blocks or ()) if isinstance(b, Mapping)]
    if not valid_list:
        lines.append("_No active project pitfalls recorded yet._")
        return "\n".join(lines).strip() + "\n"

    for blk in valid_list:
        heading = _sanitize_text(blk.get("heading") or blk.get("block_id") or "Pitfall")
        body = _sanitize_text(blk.get("body_md") or "")
        obs_ids = _dedup_ids(blk.get("based_on_observation_ids") or [])
        retracted_notes = [
            _sanitize_text(n) for n in (blk.get("retracted_notes") or []) if _sanitize_text(n)
        ]
        vis = _normalize_visibility(blk.get("visibility"))

        lines.append(f"## {heading}")
        if body:
            lines.append(body)
        for note in retracted_notes:
            lines.append(f"- _Note_: {note}")
        if obs_ids:
            obs_refs = ", ".join(f"`{oid}`" for oid in obs_ids)
            lines.append(f"- **Sources**: {obs_refs} | **Visibility**: `{vis}`")
        else:
            lines.append(f"- **Visibility**: `{vis}`")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


def sync_project_pitfalls_page(
    project_id: str,
    *,
    source_id: str = "__shared__",
    branch: Optional[str] = None,
    slug: str = DEFAULT_PITFALLS_SLUG,
    changed_observation_ids: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Synchronize `project_living_pages` from `mistake_observations` via minimal delta_ops.

    - Queries `mistake_observations` inside `tenant_context(proj, _effective_root_branch())`.
    - Runs `partition_retracted` -> computes minimal `delta_ops` -> applies ops.
    - Leaves untouched blocks byte-for-byte identical.
    - Increments `version` ONLY when `blocks_json` or `content_md` actually changed.
    """
    proj = _normalize_project_id(project_id)
    eff_source = str(source_id or "__shared__").strip() or "__shared__"
    eff_slug = str(slug or DEFAULT_PITFALLS_SLUG).strip() or DEFAULT_PITFALLS_SLUG
    now = _now_ms()

    db.connect()
    eff_branch = (
        str(branch).strip()
        if branch is not None and str(branch).strip()
        else _resolve_project_root_branch(proj)
    )
    with tenant_context(proj, _effective_root_branch()):
        obs_rows = db.fetchall(
            "SELECT * FROM mistake_observations "
            "WHERE project_id = ? AND branch = ? "
            "ORDER BY updated_at ASC, observation_id ASC",
            (proj, eff_branch),
        )
        obs_by_id: Dict[str, Dict[str, Any]] = {}
        obs_status_map: Dict[str, str] = {}
        active_obs: List[Dict[str, Any]] = []
        for raw_row in obs_rows:
            row = dict(raw_row)
            oid = str(row.get("observation_id") or "").strip()
            if not oid:
                continue
            status = str(row.get("status") or "active").strip().lower()
            obs_by_id[oid] = row
            obs_status_map[oid] = status
            if status == "active":
                active_obs.append(row)

        existing = db.fetchone(
            "SELECT * FROM project_living_pages "
            "WHERE project_id = ? AND source_id = ? AND branch = ? AND slug = ? "
            "LIMIT 1",
            (proj, eff_source, eff_branch, eff_slug),
        )

        existing_blocks: List[Dict[str, Any]] = []
        if existing is not None:
            parsed_blocks = _safe_json_loads(existing.get("blocks_json"), [])
            if isinstance(parsed_blocks, list):
                existing_blocks = [b for b in parsed_blocks if isinstance(b, dict)]

        valid_blocks, retracted_blocks, grounding_gone = partition_retracted(
            existing_blocks, obs_status_map
        )

        delta_ops: List[Dict[str, Any]] = []
        if existing is None or grounding_gone:
            fresh_blocks = [_build_block_from_observation(o) for o in active_obs]
            delta_ops.append({"op": "replace_all", "blocks": fresh_blocks})
        else:
            changed_filter: Optional[Set[str]] = (
                set(_dedup_ids(changed_observation_ids))
                if changed_observation_ids is not None
                else None
            )
            handled_obs_ids: Set[str] = set()

            # 1. Reconcile retracted blocks first
            for r_blk in retracted_blocks:
                blk_id = str(r_blk.get("block_id") or "").strip()
                orig_ids = _dedup_ids(r_blk.get("based_on_observation_ids") or [])
                remaining_active_ids = [
                    oid
                    for oid in orig_ids
                    if str(obs_status_map.get(oid, "")).strip().lower() == "active"
                    and oid in obs_by_id
                ]
                retracted_ids = [oid for oid in orig_ids if oid not in remaining_active_ids]

                if not remaining_active_ids:
                    if blk_id:
                        delta_ops.append({"op": "remove_block", "block_id": blk_id})
                else:
                    remaining_obs = [obs_by_id[oid] for oid in remaining_active_ids]
                    remaining_vis = _strictest_visibility(
                        *(o.get("visibility") for o in remaining_obs)
                    )
                    existing_notes = [
                        str(n) for n in (r_blk.get("retracted_notes") or []) if str(n).strip()
                    ]
                    if remaining_vis == "client_visible":
                        existing_notes = _filter_client_visible_retracted_notes(
                            existing_notes, obs_by_id
                        )
                    for rid in retracted_ids:
                        if (
                            remaining_vis == "client_visible"
                            and _normalize_visibility((obs_by_id.get(rid) or {}).get("visibility"))
                            != "client_visible"
                        ):
                            continue
                        r_status = str(obs_status_map.get(rid) or "ended").strip().lower()
                        note = f"[Retracted earlier claim: {rid} {r_status}]"
                        if note not in existing_notes:
                            existing_notes.append(note)
                    updated_blk = _build_block_from_multiple_observations(
                        blk_id or _block_id_for_observation(remaining_active_ids[0]),
                        remaining_obs,
                        retracted_notes=existing_notes,
                        existing_heading=str(r_blk.get("heading") or ""),
                        updated_at=now,
                    )
                    delta_ops.append(
                        {"op": "update_block", "block_id": blk_id, "block": updated_blk}
                    )
                    handled_obs_ids.update(remaining_active_ids)

            # 2. Update only changed valid blocks; untouched blocks remain byte-for-byte identical
            for v_blk in valid_blocks:
                blk_id = str(v_blk.get("block_id") or "").strip()
                orig_ids = _dedup_ids(v_blk.get("based_on_observation_ids") or [])
                handled_obs_ids.update(orig_ids)

                expected_vis = _strictest_visibility(
                    *(obs_by_id[oid].get("visibility") for oid in orig_ids if oid in obs_by_id)
                )
                existing_notes = [
                    str(n) for n in (v_blk.get("retracted_notes") or []) if str(n).strip()
                ]
                sanitized_notes = (
                    _filter_client_visible_retracted_notes(existing_notes, obs_by_id)
                    if expected_vis == "client_visible"
                    else existing_notes
                )
                vis_drifted = _normalize_visibility(v_blk.get("visibility")) != expected_vis
                notes_drifted = sanitized_notes != existing_notes
                if (
                    changed_filter is not None
                    and not changed_filter.intersection(orig_ids)
                    and not vis_drifted
                    and not notes_drifted
                ):
                    continue

                active_for_blk = [obs_by_id[oid] for oid in orig_ids if oid in obs_by_id]
                if not active_for_blk:
                    continue

                candidate_blk = _build_block_from_multiple_observations(
                    blk_id or _block_id_for_observation(orig_ids[0]),
                    active_for_blk,
                    retracted_notes=sanitized_notes,
                    existing_heading=str(v_blk.get("heading") or "")
                    if len(active_for_blk) > 1
                    else None,
                )
                if _block_content_signature(candidate_blk) != _block_content_signature(v_blk):
                    delta_ops.append(
                        {"op": "update_block", "block_id": blk_id, "block": candidate_blk}
                    )

            # 3. Append newly active observations not yet represented
            for obs in active_obs:
                oid = str(obs.get("observation_id") or "").strip()
                if oid and oid not in handled_obs_ids:
                    delta_ops.append(
                        {"op": "append_block", "block": _build_block_from_observation(obs)}
                    )
                    handled_obs_ids.add(oid)

        final_blocks = apply_delta_ops(existing_blocks, delta_ops)
        all_based_on = sorted(
            {
                oid
                for blk in final_blocks
                for oid in _dedup_ids(blk.get("based_on_observation_ids") or [])
            }
        )
        page_vis = (
            "internal"
            if any(
                _normalize_visibility(blk.get("visibility")) != "client_visible"
                for blk in final_blocks
            )
            else "client_visible"
        )
        new_blocks_json = json.dumps(final_blocks, ensure_ascii=False)
        based_on_json = json.dumps(all_based_on, ensure_ascii=False)
        title = (
            str(existing.get("title") or DEFAULT_PITFALLS_TITLE)
            if existing is not None
            else DEFAULT_PITFALLS_TITLE
        )

        if existing is None:
            page_id = f"pg_{uuid.uuid4().hex}"
            version = 1
            content_md = render_pitfalls_markdown(final_blocks, title=title, version=version)
            db.execute(
                """
                INSERT INTO project_living_pages (
                    page_id, project_id, source_id, branch, slug, title,
                    content_md, blocks_json, based_on_observation_ids,
                    version, visibility, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT (project_id, source_id, branch, slug) DO UPDATE SET
                    title = excluded.title,
                    content_md = excluded.content_md,
                    blocks_json = excluded.blocks_json,
                    based_on_observation_ids = excluded.based_on_observation_ids,
                    version = project_living_pages.version + 1,
                    visibility = excluded.visibility,
                    updated_at = excluded.updated_at
                """,
                (
                    page_id,
                    proj,
                    eff_source,
                    eff_branch,
                    eff_slug,
                    title,
                    content_md,
                    new_blocks_json,
                    based_on_json,
                    version,
                    page_vis,
                    now,
                ),
            )
            saved = db.fetchone(
                "SELECT page_id, version FROM project_living_pages "
                "WHERE project_id = ? AND source_id = ? AND branch = ? AND slug = ? "
                "LIMIT 1",
                (proj, eff_source, eff_branch, eff_slug),
            )
            if saved is not None:
                page_id = str(saved.get("page_id") or page_id)
                saved_ver = int(saved.get("version") or version)
                if saved_ver != version:
                    version = saved_ver
                    fixed_md = render_pitfalls_markdown(
                        final_blocks, title=title, version=version
                    )
                    db.execute(
                        "UPDATE project_living_pages SET content_md = ? "
                        "WHERE page_id = ? AND project_id = ? AND version = ?",
                        (fixed_md, page_id, proj, version),
                    )
            db.commit()
            changed = True
        else:
            page_id = str(existing["page_id"])
            existing_version = int(existing.get("version") or 1)
            existing_blocks_json = str(existing.get("blocks_json") or "[]")
            existing_content_md = str(existing.get("content_md") or "")
            existing_vis = _normalize_visibility(existing.get("visibility"))
            candidate_md = render_pitfalls_markdown(
                final_blocks, title=title, version=existing_version
            )
            changed = (
                new_blocks_json != existing_blocks_json
                or candidate_md != existing_content_md
                or page_vis != existing_vis
            )
            if changed:
                version = existing_version + 1
                content_md = render_pitfalls_markdown(
                    final_blocks, title=title, version=version
                )
                db.execute(
                    """
                    UPDATE project_living_pages
                    SET title = ?, content_md = ?, blocks_json = ?,
                        based_on_observation_ids = ?, version = ?,
                        visibility = ?, updated_at = ?
                    WHERE page_id = ? AND project_id = ?
                    """,
                    (
                        title,
                        content_md,
                        new_blocks_json,
                        based_on_json,
                        version,
                        page_vis,
                        now,
                        page_id,
                        proj,
                    ),
                )
                db.commit()
            else:
                version = existing_version

    return {
        "page_id": page_id,
        "project_id": proj,
        "source_id": eff_source,
        "branch": eff_branch,
        "slug": eff_slug,
        "title": title,
        "version": version,
        "changed": changed,
        "visibility": page_vis,
        "blocks_count": len(final_blocks),
        "grounding_gone": grounding_gone,
        "based_on_observation_ids": all_based_on,
    }


def get_project_pitfalls_page(
    project_id: str,
    *,
    source_id: str = "__shared__",
    branch: Optional[str] = None,
    slug: str = DEFAULT_PITFALLS_SLUG,
    client_only: bool = False,
) -> Dict[str, Any]:
    """Zero-LLM read of `project_living_pages` with strict portal visibility isolation.

    When `client_only=True`:
    - Filters `blocks` strictly to `visibility == "client_visible"`.
    - Strips internal observation IDs from `based_on_observation_ids`.
    - Re-renders `content_md` strictly from filtered blocks.
    - Sets `visibility = "client_visible"`.

    Returns a clean empty-state page dict if no row exists (never raises 500).
    """
    proj = _normalize_project_id(project_id)
    eff_source = str(source_id or "__shared__").strip() or "__shared__"
    eff_slug = str(slug or DEFAULT_PITFALLS_SLUG).strip() or DEFAULT_PITFALLS_SLUG

    db.connect()
    eff_branch = (
        str(branch).strip()
        if branch is not None and str(branch).strip()
        else _resolve_project_root_branch(proj)
    )
    with tenant_context(proj, _effective_root_branch()):
        row = db.fetchone(
            "SELECT * FROM project_living_pages "
            "WHERE project_id = ? AND source_id = ? AND branch = ? AND slug = ? "
            "LIMIT 1",
            (proj, eff_source, eff_branch, eff_slug),
        )
        if not row and eff_source != "__shared__":
            row = db.fetchone(
                "SELECT * FROM project_living_pages "
                "WHERE project_id = ? AND source_id = ? AND branch = ? AND slug = ? "
                "LIMIT 1",
                (proj, "__shared__", eff_branch, eff_slug),
            )
            if row:
                eff_source = "__shared__"

    if not row:
        return {
            "page_id": None,
            "project_id": proj,
            "source_id": eff_source,
            "branch": eff_branch,
            "slug": eff_slug,
            "title": DEFAULT_PITFALLS_TITLE,
            "content_md": render_pitfalls_markdown(
                [], title=DEFAULT_PITFALLS_TITLE, version=0
            ),
            "blocks": [],
            "based_on_observation_ids": [],
            "based_on_count": 0,
            "version": 0,
            "visibility": "client_visible",
            "updated_at": 0,
            "exists": False,
        }

    title = str(row.get("title") or DEFAULT_PITFALLS_TITLE)
    version = int(row.get("version") or 1)
    updated_at = int(row.get("updated_at") or 0)
    raw_blocks = _safe_json_loads(row.get("blocks_json"), [])
    all_blocks = [b for b in raw_blocks if isinstance(b, dict)] if isinstance(raw_blocks, list) else []

    if client_only:
        visible_blocks = [
            copy.deepcopy(b)
            for b in all_blocks
            if _normalize_visibility(b.get("visibility")) == "client_visible"
        ]
        note_rids: Set[str] = set()
        for b in visible_blocks:
            for raw_note in b.get("retracted_notes") or []:
                match = _RETRACTED_NOTE_RE.match(str(raw_note or "").strip())
                if match:
                    note_rids.add(match.group(1).strip())
        if note_rids:
            note_obs_by_id: Dict[str, Dict[str, Any]] = {}
            rid_list = sorted(note_rids)
            with tenant_context(proj, _effective_root_branch()):
                for idx in range(0, len(rid_list), _SQL_IN_CHUNK_SIZE):
                    chunk = rid_list[idx : idx + _SQL_IN_CHUNK_SIZE]
                    placeholders = ",".join("?" for _ in chunk)
                    for nr in db.fetchall(
                        f"SELECT observation_id, visibility FROM mistake_observations "
                        f"WHERE project_id = ? AND observation_id IN ({placeholders})",
                        tuple([proj] + chunk),
                    ):
                        nd = dict(nr)
                        nid = str(nd.get("observation_id") or "").strip()
                        if nid:
                            note_obs_by_id[nid] = nd
            for b in visible_blocks:
                if b.get("retracted_notes"):
                    b["retracted_notes"] = _filter_client_visible_retracted_notes(
                        b["retracted_notes"], note_obs_by_id
                    )
        obs_ids = sorted(
            {
                oid
                for b in visible_blocks
                for oid in _dedup_ids(b.get("based_on_observation_ids") or [])
            }
        )
        content_md = render_pitfalls_markdown(
            visible_blocks, title=title, version=version
        )
        vis = "client_visible"
    else:
        visible_blocks = [copy.deepcopy(b) for b in all_blocks]
        stored_ids = _safe_json_loads(row.get("based_on_observation_ids"), [])
        if isinstance(stored_ids, list) and stored_ids:
            obs_ids = _dedup_ids(stored_ids)
        else:
            obs_ids = sorted(
                {
                    oid
                    for b in visible_blocks
                    for oid in _dedup_ids(b.get("based_on_observation_ids") or [])
                }
            )
        content_md = str(row.get("content_md") or "") or render_pitfalls_markdown(
            visible_blocks, title=title, version=version
        )
        vis = _normalize_visibility(row.get("visibility"))

    return {
        "page_id": str(row.get("page_id") or ""),
        "project_id": proj,
        "source_id": eff_source,
        "branch": eff_branch,
        "slug": eff_slug,
        "title": title,
        "content_md": content_md,
        "blocks": visible_blocks,
        "based_on_observation_ids": obs_ids,
        "based_on_count": len(obs_ids),
        "version": version,
        "visibility": vis,
        "updated_at": updated_at,
        "exists": True,
    }


# Canonical alias matching both Plan (`get_project_pitfalls_page`) and helper naming.
get_living_pitfalls_page = get_project_pitfalls_page

__all__ = [
    "DEFAULT_PITFALLS_SLUG",
    "DEFAULT_PITFALLS_TITLE",
    "VALID_DELTA_OPS",
    "VALID_VISIBILITIES",
    "apply_delta_ops",
    "get_living_pitfalls_page",
    "get_project_pitfalls_page",
    "partition_retracted",
    "render_pitfalls_markdown",
    "sync_project_pitfalls_page",
]
