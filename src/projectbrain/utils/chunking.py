# Copyright (c) 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.
# SPDX-License-Identifier: LicenseRef-ProjectBrain-Proprietary
# Provenance-ID: PB-LQC-1B84CA5BC61D750F
import math
import os
import re
from typing import List, Dict, Optional, Tuple, TypedDict

class Chunk(TypedDict):
    text: str
    start: int
    end: int
    tokens: int

CPT = 4
def est(t: str) -> int:
    return math.ceil(len(t) / CPT)


_SENT_SPLIT_RE = re.compile(r"(?<=[.!?。！？])\s*")


def _hard_window_slices(text: str, base_offset: int, max_len: int, overlap: int) -> List[Tuple[int, int, bool]]:
    """Slice an atomic segment into sliding windows guaranteed to be <= max_len chars."""
    n = len(text)
    if n <= max_len:
        return [(base_offset, base_offset + n, False)] if n > 0 else []
    eff_ovr = max(0, min(overlap, max_len // 2))
    step = max(1, max_len - eff_ovr)
    slices: List[Tuple[int, int, bool]] = []
    idx = 0
    while idx < n:
        end = min(n, idx + max_len)
        slices.append((base_offset + idx, base_offset + end, True))
        if end >= n:
            break
        idx += step
    return slices


def _recursive_split_spans(
    text: str,
    base_offset: int,
    max_len: int,
    overlap: int,
    level: int = 0,
) -> List[Tuple[int, int, bool]]:
    """Recursively split text into (start, end, is_hard_window) spans each <= max_len.

    Cascade order:
      0. Blank-line paragraph boundaries (\\n\\n+)
      1. Single newline boundaries (\\n) for tables, Excel rows, and bullet lists
      2. CJK + ASCII sentence boundaries ((?<=[.!?。！？])\\s*)
      3. Hard sliding-window character split (guaranteed <= max_len)
    """
    if not text:
        return []
    if len(text) <= max_len:
        return [(base_offset, base_offset + len(text), False)]

    if level == 0:
        matches = list(re.finditer(r"\n\n+", text))
    elif level == 1:
        matches = list(re.finditer(r"\n", text))
    elif level == 2:
        matches = [m for m in _SENT_SPLIT_RE.finditer(text) if 0 < m.start() < len(text) or 0 < m.end() < len(text)]
    else:
        return _hard_window_slices(text, base_offset, max_len, overlap)

    # Extract raw non-empty sub-spans between split positions
    raw_spans: List[Tuple[int, int]] = []
    pos = 0
    for m in matches:
        s_end = m.start()
        if s_end > pos:
            raw_spans.append((pos, s_end))
        next_pos = max(m.end(), pos)
        if next_pos == pos:
            # Zero-width lookbehind match: advance only by recording split boundary
            continue
        pos = next_pos
    if pos < len(text):
        raw_spans.append((pos, len(text)))

    # If the level split did not break the segment into multiple smaller parts, descend immediately
    if len(raw_spans) <= 1:
        return _recursive_split_spans(text, base_offset, max_len, overlap, level + 1)

    out: List[Tuple[int, int, bool]] = []
    for sp_start, sp_end in raw_spans:
        seg = text[sp_start:sp_end]
        if not seg.strip():
            continue
        if len(seg) > max_len:
            out.extend(_recursive_split_spans(seg, base_offset + sp_start, max_len, overlap, level + 1))
        else:
            out.append((base_offset + sp_start, base_offset + sp_end, False))
    return out


def _get_default_chunk_target_tokens() -> int:
    raw = os.getenv("PB_CHUNK_TARGET_TOKENS", "768")
    try:
        val = int(str(raw).strip()) if str(raw).strip() else 768
    except (TypeError, ValueError):
        val = 768
    return max(128, min(val, 4096))


def chunk_text(txt: str, tgt: Optional[int] = None, ovr: float = 0.1) -> List[Chunk]:
    eff_tgt = _get_default_chunk_target_tokens() if tgt is None else max(1, int(tgt))
    tot = est(txt)
    if tot <= eff_tgt:
        return [{"text": txt, "start": 0, "end": len(txt), "tokens": tot}]

    tch = max(1, int(eff_tgt * CPT))
    ovr_eff = max(0.0, min(0.5, float(ovr or 0.0)))
    och = math.floor(tch * ovr_eff)
    max_chunk_chars = max(tch, int(tch * 1.15))

    spans = _recursive_split_spans(txt, 0, tch, och, level=0)
    if not spans:
        return [{"text": txt[:tch], "start": 0, "end": min(len(txt), tch), "tokens": est(txt[:tch])}]

    chks: List[Chunk] = []
    cur = ""
    cs = 0
    ce = 0

    for sp_start, sp_end, is_hard_window in spans:
        seg = txt[sp_start:sp_end]
        if not seg:
            continue

        # Hard sliding-window slices already carry their own overlap and fill up to tch
        if is_hard_window:
            if cur:
                chks.append({
                    "text": cur,
                    "start": cs,
                    "end": ce,
                    "tokens": est(cur),
                })
                cur = ""
            clipped = seg[:max_chunk_chars]
            chks.append({
                "text": clipped,
                "start": sp_start,
                "end": sp_start + len(clipped),
                "tokens": est(clipped),
            })
            cs = sp_start
            ce = sp_start + len(clipped)
            continue

        if not cur:
            cur = seg
            cs = sp_start
            ce = sp_end
            continue

        # Preserve original inter-span separator when compact (e.g., '' for CJK, '\n' for tables, '\n\n' for paragraphs)
        raw_sep = txt[ce:sp_start] if sp_start >= ce else ""
        if sp_start == ce:
            sep = ""
        elif raw_sep and len(raw_sep) <= 4:
            sep = raw_sep
        elif "\n" in raw_sep:
            sep = "\n\n" if raw_sep.count("\n") >= 2 else "\n"
        else:
            sep = " "

        pot = cur + sep + seg
        if len(pot) <= tch:
            cur = pot
            ce = sp_end
            continue

        # Flush current chunk
        chks.append({
            "text": cur,
            "start": cs,
            "end": min(len(txt), ce),
            "tokens": est(cur),
        })

        # Add bounded overlap tail only if it stays strictly within tch
        if och > 0:
            ovt = cur[-och:] if och < len(cur) else cur
            ov_sep = "\n" if ("\n" in cur and "\n" not in ovt[-1:]) else sep
            if len(ovt) + len(ov_sep) + len(seg) <= tch:
                cur = ovt + ov_sep + seg
                cs = max(0, ce - len(ovt))
                ce = sp_end
                continue

        cur = seg
        cs = sp_start
        ce = sp_end

    if cur:
        clipped = cur[:max_chunk_chars]
        end_pos = min(len(txt), ce if len(cur) <= max_chunk_chars else cs + len(clipped))
        chks.append({
            "text": clipped,
            "start": cs,
            "end": end_pos,
            "tokens": est(clipped),
        })
    return chks

def agg_vec(vecs: List[List[float]]) -> List[float]:
    n = len(vecs)
    if not n: raise ValueError("no vecs")
    if n == 1: return vecs[0].copy()

    d = len(vecs[0])
    r = [0.0] * d
    for v in vecs:
        for i in range(d):
            r[i] += v[i]

    rc = 1.0 / n
    for i in range(d):
        r[i] *= rc
    return r

def join_chunks(cks: List[Chunk]) -> str:
    return " ".join(c["text"] for c in cks) if cks else ""
