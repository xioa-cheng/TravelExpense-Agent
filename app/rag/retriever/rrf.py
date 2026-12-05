# -*- coding: utf-8 -*-
"""RRF（Reciprocal Rank Fusion）：按 chunk_id 对齐两路结果并去重。

融合常数 k 从 config.yaml 的 rag.rrf_k 读取（env RRF_K 可覆盖）。
"""

from __future__ import annotations

from app.config import get_section


def fuse(
    vector_hits: list[tuple[str, float]],
    bm25_hits: list[tuple[str, float]],
    k: int | None = None,
) -> list[tuple[str, float]]:
    if k is None:
        k = int(get_section("rag")["rrf_k"])
    scores: dict[str, float] = {}
    for hits in (vector_hits, bm25_hits):
        for rank, (chunk_id, _score) in enumerate(hits, 1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
