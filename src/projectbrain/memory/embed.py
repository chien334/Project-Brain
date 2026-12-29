# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
import asyncio
import time
import math
import json
import hashlib
from typing import List, Dict, Optional, Any, Tuple
import numpy as np
import httpx

from ..core.config import env
from ..core.models import get_model
from ..core.db import q
from ..core.constants import SECTOR_CONFIGS, SEC_WTS
from ..utils.text import canonical_tokens_from_text, synonyms_for, canonicalize_token
from ..utils.vectors import vec_to_buf, buf_to_vec

from ..ai.openai import OpenAIAdapter
from ..ai.ollama import OllamaAdapter
from ..ai.gemini import GeminiAdapter
from ..ai.aws import AwsAdapter
from ..ai.synthetic import SyntheticAdapter
from ..ai.minimax import MiniMaxAdapter

def _normalize_sectors(secs: Any) -> List[str]:
    """Normalize arbitrary sector input into a flat list of non-empty sector names."""
    if secs is None:
        return []
    if isinstance(secs, str):
        s = secs.strip()
        return [s] if s else []
    if isinstance(secs, (list, tuple, set)) or (
        hasattr(secs, "__iter__") and not isinstance(secs, (bytes, bytearray, dict))
    ):
        return [str(s) for s in secs if s is not None and str(s).strip()]
    return []


def _normalize_texts(texts: Any) -> List[str]:
    """Normalize batch text inputs, safely handling empty strings and non-list values."""
    if texts is None:
        return []
    if isinstance(texts, str):
        return [texts] if texts else []
    if isinstance(texts, (list, tuple, set)) or (
        hasattr(texts, "__iter__") and not isinstance(texts, (bytes, bytearray, dict))
    ):
        return [("" if t is None else (t if isinstance(t, str) else str(t))) for t in texts]
    return []


async def _dispatch_gpu_or_local_embed(provider: str, texts: List[str]) -> List[List[float]]:
    from ..graphify_engine.gpu_accelerator import GraphGPUAccelerator

    texts_list = _normalize_texts(texts)
    if not texts_list:
        return []

    unique_texts = list(dict.fromkeys(texts_list))
    embed_device = getattr(env, "embed_device", "auto") or "auto"
    local_embed_model = getattr(env, "local_embed_model", "BAAI/bge-small-en-v1.5")
    local_ai_model = getattr(env, "local_ai_model", "") or local_embed_model
    local_ai_url = getattr(env, "local_ai_base_url", "") or None

    if provider == "local_gpu":
        engine = "gpu_embed"
        model = local_embed_model
        allow_fallback = True
    elif provider == "sentence_transformers":
        engine = "sentence_transformers"
        model = local_embed_model
        allow_fallback = bool(getattr(env, "graphify_fallback_to_cpu", True))
    else:
        engine = provider
        model = local_ai_model
        allow_fallback = False

    vecs, _meta = await asyncio.to_thread(
        GraphGPUAccelerator.embed_texts,
        unique_texts,
        engine=engine,
        device=embed_device,
        local_ai_url=local_ai_url,
        model=model,
        allow_fallback=allow_fallback,
    )
    vec_by_text = dict(zip(unique_texts, vecs.astype(float).tolist()))
    return [list(vec_by_text[t]) for t in texts_list]


async def emb_dispatch(provider: str, t: str, s: str) -> List[float]:
    if provider == "synthetic":
        return await SyntheticAdapter(env.vec_dim or 768).embed(t, model=s)
    if provider == "openai":
        return await OpenAIAdapter().embed(t, model=env.openai_model)
    if provider == "ollama":
        return await OllamaAdapter().embed(t, model=env.ollama_embedding_model)
    if provider == "gemini":
        return await GeminiAdapter().embed(t, model=env.gemini_embedding_model)
    if provider == "aws":
        return await AwsAdapter().embed(t, model=env.aws_embedding_model)
    if provider == "minimax":
        return await MiniMaxAdapter().embed(t, model=env.minimax_embedding_model)

    prov_norm = (provider or "").strip().lower()
    if prov_norm in ("local_gpu", "sentence_transformers", "vllm", "lmstudio", "llamacpp"):
        return (await _dispatch_gpu_or_local_embed(prov_norm, [t]))[0]

    return await SyntheticAdapter(env.vec_dim or 768).embed(t, model=s)


async def embed_for_sector(t: str, s: str) -> List[float]:
    if s not in SECTOR_CONFIGS:
        raise Exception(f"Unknown sector: {s}")

    return await emb_dispatch(getattr(env, "emb_kind", None) or "synthetic", t, s)


async def embed_batch_for_sector(texts: Any, sector: str = "semantic") -> List[List[float]]:
    """Embed a batch of texts for a sector, calling the provider once per unique text."""
    if sector not in SECTOR_CONFIGS:
        raise Exception(f"Unknown sector: {sector}")
    texts_list = _normalize_texts(texts)
    if not texts_list:
        return []
    unique_texts = list(dict.fromkeys(texts_list))
    unique_vecs = await asyncio.gather(*(embed_for_sector(t, sector) for t in unique_texts))
    vec_by_text = dict(zip(unique_texts, unique_vecs))
    return [list(vec_by_text[t]) for t in texts_list]


async def embed_multi_sector(id: str, txt: str, secs: List[str], chunks: Optional[List[dict]] = None) -> List[Dict[str, Any]]:
    q.ins_log(id=id, model="multi-sector", status="pending", ts=int(time.time()*1000), err=None)

    res = []
    try:
        secs_list = _normalize_sectors(secs)
        for s in secs_list:
            if s not in SECTOR_CONFIGS:
                raise Exception(f"Unknown sector: {s}")

        if not secs_list:
            q.upd_log(id=id, status="completed", err=None)
            return []

        txt_norm = "" if txt is None else (txt if isinstance(txt, str) else str(txt))
        provider = (getattr(env, "emb_kind", None) or "synthetic").strip().lower()
        if provider != "synthetic":
            # Non-synthetic providers (ollama/openai/gemini/local) use the same model across sectors;
            # compute once instead of N redundant identical embedding calls.
            vec = await embed_for_sector(txt_norm, secs_list[0])
            for s in secs_list:
                res.append({"sector": s, "vector": list(vec), "dim": len(vec)})
        else:
            unique_secs = list(dict.fromkeys(secs_list))
            tasks = [embed_for_sector(txt_norm, s) for s in unique_secs]
            vectors = await asyncio.gather(*tasks)
            sec_map = dict(zip(unique_secs, vectors))
            for s in secs_list:
                v = sec_map[s]
                res.append({"sector": s, "vector": list(v), "dim": len(v)})

        q.upd_log(id=id, status="completed", err=None)
        return res
    except Exception as e:
        q.upd_log(id=id, status="failed", err=str(e))
        raise e


def calc_mean_vec(emb_res: List[Dict[str, Any]], all_sectors: List[str]) -> List[float]:
    if not emb_res or not isinstance(emb_res, (list, tuple)):
        return []
    first = emb_res[0]
    d = first.get("dim", 0) if isinstance(first, dict) else 0
    if d <= 0:
        return []
    mean = np.zeros(d, dtype=np.float32)
    for r in emb_res:
        mean += np.array(r["vector"], dtype=np.float32)
    mean /= len(emb_res)
    return mean.tolist()
