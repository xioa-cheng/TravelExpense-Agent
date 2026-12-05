# -*- coding: utf-8 -*-
"""BM25 关键词检索：只读离线构建的 corpus.jsonl + bm25.pkl。

corpus 先按 doc_type 筛候选集，再对候选算 BM25 分；
过滤发生在融合之前，与向量路保持一致。
"""

from __future__ import annotations

import json
import math
import pickle
from collections import Counter
from pathlib import Path

from app.models.schemas import Chunk
from app.rag.tokenizer import Tokenizer

K1, B = 1.5, 0.75


class BM25Index:
    def __init__(self, corpus_path: str | Path, index_path: str | Path, tokenizer: Tokenizer):
        self.corpus_path = Path(corpus_path)
        self.index_path = Path(index_path)
        self.tokenizer = tokenizer
        self._chunks: list[Chunk] = []
        self._lens: list[int] = []
        self._avgdl = 0.0
        self._idf: dict[str, float] = {}
        self._postings: dict[str, list[tuple[int, int]]] = {}
        self._load()

    def _load(self) -> None:
        if not self.corpus_path.exists() or not self.index_path.exists():
            return  # 未构建索引 → 该路无候选，不报错
        with self.corpus_path.open(encoding="utf-8") as f:
            self._chunks = [Chunk.from_record(json.loads(line)) for line in f if line.strip()]
        with self.index_path.open("rb") as f:
            data = pickle.load(f)
        self._lens = data["lens"]
        self._avgdl = data["avgdl"]
        self._idf = data["idf"]
        self._postings = data["postings"]

    def search(self, query: str, top_k: int, doc_types: tuple[str, ...] | None = None) -> list[tuple[str, float]]:
        """返回 (chunk_id, 分数)；先按 doc_type 过滤候选，再打分。"""
        tokens = self.tokenizer.cut(query)
        if not tokens or not self._chunks:
            return []
        scores: dict[int, float] = {}
        for token in tokens:
            if token not in self._idf:
                continue
            for idx, tf in self._postings[token]:
                if doc_types and self._chunks[idx].doc_type not in doc_types:
                    continue  # 过滤在候选层，融合之前
                dl = self._lens[idx]
                denom = tf + K1 * (1 - B + B * dl / (self._avgdl or 1.0))
                scores[idx] = scores.get(idx, 0.0) + self._idf[token] * (tf * (K1 + 1)) / denom
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:top_k]
        return [(self._chunks[idx].chunk_id, score) for idx, score in ranked]

    @staticmethod
    def build(chunks: list[Chunk], tokenizer: Tokenizer, corpus_path: str | Path, index_path: str | Path) -> None:
        """供离线脚本调用；线上只读，不写。"""
        corpus_path, index_path = Path(corpus_path), Path(index_path)
        corpus_path.parent.mkdir(parents=True, exist_ok=True)
        index_path.parent.mkdir(parents=True, exist_ok=True)
        with corpus_path.open("w", encoding="utf-8") as f:
            for chunk in chunks:
                f.write(json.dumps(chunk.to_record(), ensure_ascii=False) + "\n")

        lens: list[int] = []
        postings: dict[str, list[tuple[int, int]]] = {}
        for idx, chunk in enumerate(chunks):
            counts = Counter(tokenizer.cut(chunk.content))
            lens.append(sum(counts.values()))
            for token, tf in counts.items():
                postings.setdefault(token, []).append((idx, tf))
        n = len(chunks)
        idf = {
            token: math.log(1 + (n - len(docs) + 0.5) / (len(docs) + 0.5))
            for token, docs in postings.items()
        }
        avgdl = sum(lens) / n if n else 0.0
        with index_path.open("wb") as f:
            pickle.dump({"lens": lens, "avgdl": avgdl, "idf": idf, "postings": postings}, f)
