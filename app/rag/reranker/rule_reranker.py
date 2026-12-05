# -*- coding: utf-8 -*-
"""规则型 reranker：不调大模型，按词面覆盖 + 文档类型权重重排。

真实版可换 cross-encoder；接口不变：rank(query, candidates, top_k) -> [(chunk_id, score)]
"""

from __future__ import annotations

from app.config import get_section
from app.models.schemas import Chunk
from app.rag.tokenizer import Tokenizer


class RuleReranker:
    """规则型重排：权重从 config.yaml 的 rag.type_weight / unknown_type_weight 读取。"""

    def __init__(self, tokenizer: Tokenizer):
        self.tokenizer = tokenizer
        rag_cfg = get_section("rag")
        self.type_weight = dict(rag_cfg["type_weight"])
        self.unknown_type_weight = float(rag_cfg["unknown_type_weight"])

    def rank(
        self, query: str, candidates: dict[str, Chunk], fused: list[tuple[str, float]], top_k: int
    ) -> list[tuple[str, float]]:
        query_tokens = set(self.tokenizer.cut(query))
        out: list[tuple[str, float]] = []
        for chunk_id, rrf_score in fused:
            chunk = candidates.get(chunk_id)
            if chunk is None:
                continue
            content_tokens = set(self.tokenizer.cut(chunk.content))
            overlap = len(query_tokens & content_tokens) / (len(query_tokens) or 1)
            score = rrf_score * 10 + overlap + self.type_weight.get(chunk.doc_type, self.unknown_type_weight) * 0.1
            out.append((chunk_id, score))
        return sorted(out, key=lambda kv: kv[1], reverse=True)[:top_k]
