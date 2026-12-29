# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
import inspect
import json
import os
from fastapi import APIRouter, HTTPException, Body, Request
from typing import List, Dict, Any, Optional
from pydantic import BaseModel
from ...core.tenant_manager import (
    _effective_root_branch,
    is_multi_db_enabled,
    parse_tenant_spec,
    tenant_manager,
)
from ...graphify_engine import doc_governance, doc_scope_engine
from ...main import Memory
from ...memory.hsg import (
    invalidate_query_cache,
    resolve_cross_source_relations_summary,
)
from . import auth

mem = Memory()

router = APIRouter()


def _check_read_only() -> None:
    if os.getenv("PB_READ_ONLY", "false").lower() in ("true", "1", "yes") or os.getenv("OM_READ_ONLY", "false").lower() in ("true", "1", "yes"):
        raise HTTPException(
            status_code=403,
            detail="Operation not permitted: Server is running in Read-Only mode."
        )


class AddMemoryRequest(BaseModel):
    content: str
    user_id: Optional[str] = None
    tags: Optional[List[str]] = []
    metadata: Optional[Dict[str, Any]] = {}
    author: Optional[str] = None
    source_id: Optional[str] = None


class SearchMemoryRequest(BaseModel):
    query: str
    user_id: Optional[str] = None
    limit: Optional[int] = 10
    filters: Optional[Dict[str, Any]] = {}
    author: Optional[str] = None
    source_id: Optional[str] = None
    include_shared_docs: bool = True
    relation_depth: int = 1
    relation_types: Optional[List[str]] = None
    working_set_id: Optional[str] = None
    doc_keys: Optional[List[str]] = None
    denied_doc_keys: Optional[List[str]] = None
    use_active_working_set: bool = False


class DeleteAllRequest(BaseModel):
    user_id: Optional[str] = None


@router.post("/add")
async def add_memory(req: AddMemoryRequest):
    _check_read_only()
    try:
        meta = dict(req.metadata or {})
        if req.tags:
            meta["tags"] = req.tags
        if req.author:
            meta["author"] = req.author
        if req.source_id is not None and str(req.source_id).strip():
            meta["source_id"] = str(req.source_id).strip()

        result = await mem.add(req.content, user_id=req.user_id, meta=meta, tags=req.tags)
        invalidate_query_cache()
        return {"success": True, "data": result}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _has_active_doc_acl(project_id: str) -> bool:
    policy = doc_governance.get_governance_policy(project_id)
    if bool(policy.get("enforce_doc_acl")):
        return True
    eff_root = _effective_root_branch()
    if is_multi_db_enabled() and not tenant_manager.has_branch(project_id, eff_root):
        return False
    return len(doc_scope_engine.list_document_access_rules(project_id, include_expired=False)) > 0


def _filter_supported_kwargs(fn: Any, candidate_kwargs: Dict[str, Any]) -> Dict[str, Any]:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(candidate_kwargs)
    return {k: v for k, v in candidate_kwargs.items() if k in params}


@router.post("/search")
async def search_memory(req: SearchMemoryRequest, request: Request = None):
    try:
        import logging
        logger = logging.getLogger("server")
        account = auth.get_authenticated_account(request) if request is not None else None
        actor_name = (account or {}).get("username") or req.author or "anonymous"
        logger.info(f"User '{actor_name}' searched: '{req.query}' on project '{req.user_id or 'all'}'")

        filters = dict(req.filters or {})
        eff_source_id = (
            req.source_id
            if req.source_id is not None
            else filters.pop("source_id", None)
        )
        eff_include_shared = bool(
            filters.pop("include_shared_docs", req.include_shared_docs)
        )
        eff_rel_depth = int(filters.pop("relation_depth", req.relation_depth))
        eff_rel_types = filters.pop("relation_types", req.relation_types)

        raw_req_doc_keys = (
            req.doc_keys if req.doc_keys is not None else filters.pop("doc_keys", None)
        )
        if isinstance(raw_req_doc_keys, str):
            req_doc_keys: Optional[List[str]] = (
                [raw_req_doc_keys.strip()] if raw_req_doc_keys.strip() else []
            )
        else:
            req_doc_keys = raw_req_doc_keys

        raw_req_denied = (
            req.denied_doc_keys
            if req.denied_doc_keys is not None
            else filters.pop("denied_doc_keys", None)
        )
        if isinstance(raw_req_denied, str):
            req_denied_doc_keys: Optional[List[str]] = (
                [raw_req_denied.strip()] if raw_req_denied.strip() else []
            )
        else:
            req_denied_doc_keys = raw_req_denied

        eff_ws_id = (
            req.working_set_id.strip()
            if req.working_set_id and req.working_set_id.strip()
            else None
        )
        fields_set = (
            req.model_fields_set
            if hasattr(req, "model_fields_set")
            else getattr(req, "__fields_set__", set())
        )
        if "use_active_working_set" in fields_set:
            eff_use_active_ws = bool(req.use_active_working_set)
        else:
            eff_use_active_ws = bool(req.use_active_working_set) or (account is not None)

        raw_uid = (req.user_id or "").strip()
        base_proj: Optional[str] = None
        eff_branch = _effective_root_branch()
        scope_source_id = eff_source_id
        if raw_uid and raw_uid not in ("%", "*", "all"):
            explicit_br = str(filters.get("branch") or "").strip() or None
            base_proj, parsed_src, parsed_br = parse_tenant_spec(
                raw_uid,
                default_branch=explicit_br or eff_branch,
                default_source=eff_source_id,
            )
            eff_branch = explicit_br or parsed_br or eff_branch
            if eff_source_id is None and parsed_src is not None:
                scope_source_id = parsed_src

        active_scope: Optional[Dict[str, Any]] = None
        eff_doc_keys: Optional[List[str]] = req_doc_keys
        eff_denied_doc_keys: Optional[List[str]] = req_denied_doc_keys

        should_scope = bool(base_proj) and (
            eff_ws_id is not None
            or req_doc_keys is not None
            or eff_use_active_ws
            or account is not None
            or _has_active_doc_acl(base_proj)  # type: ignore[arg-type]
        )
        if should_scope and base_proj:
            is_client = bool(
                account
                and str(account.get("role") or "").strip().lower() != "admin"
                and (
                    ("portal:only" in set(account.get("capabilities") or ()))
                    or str(account.get("primary_persona") or "").strip().lower() == "client"
                )
            )
            active_scope = doc_scope_engine.resolve_effective_doc_scope(
                base_proj,
                username=str((account or {}).get("username") or "anonymous").strip() or "anonymous",
                role=str((account or {}).get("role") or "collaborator").strip().lower()
                or "collaborator",
                persona=str((account or {}).get("primary_persona") or "developer").strip().lower()
                or "developer",
                branch=eff_branch,
                source_id=scope_source_id,
                working_set_id=eff_ws_id,
                doc_keys=req_doc_keys,
                use_active_working_set=eff_use_active_ws,
                approved_only=is_client,
            )
            eff_doc_keys = active_scope["allowed_doc_keys"]
            merged_denied = sorted(
                {str(k).strip() for k in (active_scope.get("denied_doc_keys") or []) if str(k).strip()}
                | {str(k).strip() for k in (req_denied_doc_keys or []) if str(k).strip()}
            )
            if eff_doc_keys is not None and merged_denied:
                denied_set = set(merged_denied)
                eff_doc_keys = [k for k in eff_doc_keys if k not in denied_set]
            eff_denied_doc_keys = merged_denied or None

        scope_kwargs = _filter_supported_kwargs(
            mem.search,
            {
                "doc_keys": eff_doc_keys,
                "denied_doc_keys": eff_denied_doc_keys,
            },
        )
        results = await mem.search(
            req.query,
            user_id=req.user_id,
            limit=req.limit,
            source_id=eff_source_id,
            include_shared_docs=eff_include_shared,
            relation_depth=eff_rel_depth,
            relation_types=eff_rel_types,
            **scope_kwargs,
            **filters,
        )
        cross_source_relations = resolve_cross_source_relations_summary(
            req.user_id,
            source_id=eff_source_id,
            relation_depth=eff_rel_depth,
            relation_types=eff_rel_types,
            include_shared_docs=eff_include_shared,
            include_sources=filters.get("include_sources"),
        )
        return {
            "results": results,
            "cross_source_relations": cross_source_relations,
            "active_scope": active_scope,
        }
    except doc_governance.GovernancePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except doc_governance.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except doc_governance.ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/history")
async def get_history(user_id: Optional[str] = None, limit: int = 20, offset: int = 0):
    try:
        import logging
        logger = logging.getLogger("server")
        logger.info(f"[get_history] Raw user_id={repr(user_id)} limit={limit} offset={offset}")
        results = mem.history(user_id, limit, offset)
        logger.info(f"[get_history] Result size={len(results)}")
        return {"history": results}
    except Exception as e:
        import logging
        logging.getLogger("server").error(f"[get_history] Error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/stats")
async def get_stats(user_id: Optional[str] = None):
    try:
        import logging
        logger = logging.getLogger("server")
        logger.info(f"[get_stats] Raw user_id={repr(user_id)}")
        from ...core.db import db
        if user_id:
            if "%" in user_id or "_" in user_id:
                logger.info(f"[get_stats] Using LIKE query for user_id={repr(user_id)}")
                total_res = db.fetchone("SELECT count(*) as c FROM memories WHERE user_id LIKE ?", (user_id,))
                sector_res = db.fetchall("SELECT primary_sector, count(*) as c FROM memories WHERE user_id LIKE ? GROUP BY primary_sector", (user_id,))
                facts_res = db.fetchone("SELECT count(*) as c FROM temporal_facts WHERE user_id LIKE ?", (user_id,))
                tags_res = db.fetchall("SELECT tags FROM memories WHERE user_id LIKE ?", (user_id,))
            else:
                total_res = db.fetchone("SELECT count(*) as c FROM memories WHERE user_id=?", (user_id,))
                sector_res = db.fetchall("SELECT primary_sector, count(*) as c FROM memories WHERE user_id=? GROUP BY primary_sector", (user_id,))
                facts_res = db.fetchone("SELECT count(*) as c FROM temporal_facts WHERE user_id=?", (user_id,))
                tags_res = db.fetchall("SELECT tags FROM memories WHERE user_id=?", (user_id,))
        else:
            total_res = db.fetchone("SELECT count(*) as c FROM memories")
            sector_res = db.fetchall("SELECT primary_sector, count(*) as c FROM memories GROUP BY primary_sector")
            facts_res = db.fetchone("SELECT count(*) as c FROM temporal_facts")
            tags_res = db.fetchall("SELECT tags FROM memories")

        total_mems = total_res["c"] if total_res else 0
        total_facts = facts_res["c"] if facts_res else 0
        sectors = {r["primary_sector"]: r["c"] for r in sector_res}

        all_tags = set()
        for r in tags_res:
            if r.get("tags"):
                try:
                    t_list = json.loads(r["tags"])
                    if isinstance(t_list, list):
                        for t in t_list:
                            all_tags.add(t)
                except Exception:
                    pass

        return {
            "total_memories": total_mems,
            "total_temporal_facts": total_facts,
            "sectors": sectors,
            "tags": list(all_tags),
            "user_id": user_id or "all"
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/delete_all")
async def delete_all_memories(req: Optional[DeleteAllRequest] = None):
    _check_read_only()
    try:
        uid = req.user_id if req else None
        await mem.delete_all(user_id=uid)
        invalidate_query_cache()
        return {"success": True, "message": f"Deleted all memories for user {uid or 'all'}"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/diff")
async def diff_memories(base_project_id: str, target_project_id: str):
    try:
        from ...core.db import db
        db.connect()

        # Fetch base memories
        base_rows = db.fetchall(
            "SELECT id, content, primary_sector, tags, meta, created_at FROM memories WHERE user_id = ?",
            (base_project_id,)
        )
        # Fetch target memories
        target_rows = db.fetchall(
            "SELECT id, content, primary_sector, tags, meta, created_at FROM memories WHERE user_id = ?",
            (target_project_id,)
        )

        # Helper to parse meta
        def parse_meta(row):
            meta_str = row.get("meta") or "{}"
            try:
                if isinstance(meta_str, dict):
                    return meta_str
                return json.loads(meta_str)
            except Exception:
                return {}

        base_map = {}
        for r in base_rows:
            meta = parse_meta(r)
            file_path = meta.get("file_path")
            sec_idx = meta.get("section_index")
            if file_path is not None and sec_idx is not None:
                key = (file_path, sec_idx)
            else:
                key = r["id"]
            base_map[key] = (r, meta)

        target_map = {}
        for r in target_rows:
            meta = parse_meta(r)
            file_path = meta.get("file_path")
            sec_idx = meta.get("section_index")
            if file_path is not None and sec_idx is not None:
                key = (file_path, sec_idx)
            else:
                key = r["id"]
            target_map[key] = (r, meta)

        added = []
        deleted = []
        modified = []

        for key, (r_target, meta_target) in target_map.items():
            if key not in base_map:
                added.append(r_target)
            else:
                r_base, meta_base = base_map[key]
                if r_base["content"].strip() != r_target["content"].strip():
                    modified.append({
                        "base": r_base,
                        "target": r_target,
                        "file_path": meta_target.get("file_path"),
                        "section_index": meta_target.get("section_index")
                    })

        for key, (r_base, meta_base) in base_map.items():
            if key not in target_map:
                deleted.append(r_base)

        return {
            "base_project_id": base_project_id,
            "target_project_id": target_project_id,
            "added": added,
            "deleted": deleted,
            "modified": modified
        }
    except Exception as e:
        import logging
        logging.getLogger("server").error(f"[diff_memories] Error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/{memory_id}")
async def get_single_memory(memory_id: str):
    try:
        m = await mem.get(memory_id)
        if not m:
            raise HTTPException(status_code=404, detail="Memory not found")
        return {"success": True, "data": m}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/{memory_id}")
async def delete_single_memory(memory_id: str):
    _check_read_only()
    try:
        await mem.delete(memory_id)
        invalidate_query_cache()
        return {"success": True, "message": f"Memory {memory_id} deleted"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/{memory_id}/reinforce")
async def reinforce_memory(memory_id: str):
    _check_read_only()
    try:
        m = await mem.get(memory_id)
        if not m:
            raise HTTPException(status_code=404, detail="Memory not found")
        from ...ops.dynamics import applyRetrievalTraceReinforcementToMemory
        import time
        from ...core.db import db
        new_sal = await applyRetrievalTraceReinforcementToMemory(memory_id, m.get("salience", 0) or 0)
        db.execute("UPDATE memories SET salience=?, last_seen_at=? WHERE id=?", (new_sal, int(time.time() * 1000), memory_id))
        db.commit()
        invalidate_query_cache()
        return {"success": True, "new_salience": new_sal}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class ActiveProjectRequest(BaseModel):
    project_id: str


@router.post("/active-project")
def set_active_project(req: ActiveProjectRequest):
    _check_read_only()
    try:
        from ...core.config import env
        env.active_project = req.project_id
        return {"success": True, "active_project": env.active_project}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/active-project")
def get_active_project():
    try:
        from ...core.config import env
        return {"active_project": env.active_project or "default"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
