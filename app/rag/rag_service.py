# -*- coding: utf-8 -*-
"""RagService：统一检索入口，只提供证据，不写业务表、不参与路由。

    search(query, doc_types) -> list[LangSmithDoc]
      → 两路各自按 doc_type 过滤
      → 向量 top10 + BM25 top10
      → RRF 按 chunk_id 融合去重
      → rerank 取 top5
      → 转 LangSmith Document 格式（observability span, run_type=retriever）

线上只读离线索引（knowledge/index/）；
向量库 model_id 与当前 Embedder 不一致时报错，要求全量重建。

search_stages() 返回各阶段（向量/BM25/融合/rerank）文档，仅供 Eval Harness
记录 transcript，不参与业务路由。
"""

from __future__ import annotations

from pathlib import Path

from app.config import get_section, resolve_path
from app.models.schemas import Chunk, Clause, LangSmithDoc
from app.observability import annotate_current_run, span
from app.rag.embedder.hash_embedder import HashEmbedder
from app.rag.retriever.bm25 import BM25Index
from app.rag.retriever.rrf import fuse
from app.rag.reranker.rule_reranker import RuleReranker
from app.rag.store.vector_store import VectorStore
from app.rag.tokenizer import get_tokenizer

# trace 里留多少字正文：够看出"检索偏没偏"，又不至于把制度库整段复制到第三方。
PREVIEW_CHARS = 160


def _args_of(bound) -> dict:
    """SDK 传给 process_inputs 的是**按参数名打包的 dict**，不是展开的 kwargs。

    取错层不会报错，只会让 trace 上 query 为空——看着像"没上报入参"，
    实际是取错了层。这个坑一旦踩到，只会在"检索好像没记录"时才被发现。
    """
    return bound if isinstance(bound, dict) else {}


def _rag_inputs(bound) -> dict:
    args = _args_of(bound)
    types = args.get("doc_types")
    return {
        "query": str(args.get("query") or ""),
        # None 与「不传」同义；显式限定类型时要能从 trace 上看出来，
        # 否则召回为空时分不清是检索词不行还是过滤太窄
        "doc_types": list(types) if types else None,
    }


def _doc_brief(doc: LangSmithDoc) -> dict:
    """Document → 证据指针 + 一段预览。

    不整段上报 `page_content`：要看的是"命中哪几条、分数多少"，制度原文在本地
    索引里就有，没必要为了让 SaaS 好看而复制一份全文。
    """
    meta = doc.get("metadata") or {}
    return {
        "chunk_id": meta.get("chunk_id", ""),
        "clause_no": meta.get("clause_no", ""),
        "doc_type": meta.get("doc_type", ""),
        "score": meta.get("score"),
        "preview": str(doc.get("page_content") or "")[:PREVIEW_CHARS],
    }


def _output_of(bound):
    """取返回值本体：SDK 有时包成 `{"result": X}`，有时直接给 X。"""
    if isinstance(bound, dict) and "result" in bound:
        return bound["result"]
    return bound


def _rag_outputs(bound) -> dict:
    docs = _output_of(bound)
    if not isinstance(docs, (list, tuple)):
        return {"raw": str(docs)[:200]}
    return {"hits": len(docs), "docs": [_doc_brief(d) for d in docs[:8]]}


def _stages_outputs(bound) -> dict:
    """search_stages 返回「阶段名 → 文档列表」，只报各阶段条数。

    四个阶段分开记，是为了回答"召回为空卡在哪一步"——向量没中、BM25 没中、
    融合丢了还是 rerank 压掉了，三种问题的修法完全不同。
    """
    stages = _output_of(bound)
    if not isinstance(stages, dict):
        return {"raw": str(stages)[:200]}
    return {str(k): len(v or []) for k, v in stages.items()}


class RagService:
    def __init__(self, index_dir: str | Path | None = None):
        rag_cfg = get_section("rag")
        self.top_k = int(rag_cfg["top_k"])
        self.final_k = int(rag_cfg["final_k"])
        self.doc_types = tuple(rag_cfg["doc_types"])
        # 显式参数 > config.yaml（index.index_dir，相对路径按项目根解析）
        index_dir = resolve_path(index_dir) if index_dir is not None else resolve_path(get_section("index")["index_dir"])
        self._tokenizer = get_tokenizer()
        self._embedder = HashEmbedder(self._tokenizer)
        corpus_path = index_dir / "bm25" / "corpus.jsonl"
        bm25_path = index_dir / "bm25" / "bm25.pkl"
        vector_path = index_dir / "vector" / "index.db"

        self._bm25 = BM25Index(corpus_path, bm25_path, self._tokenizer)
        self._store = VectorStore(vector_path)
        stored_model = self._store.get_model_id()
        if stored_model is not None and stored_model != self._embedder.model_id:
            raise RuntimeError(
                f"向量索引由 {stored_model} 构建，当前 Embedder 为 {self._embedder.model_id}；"
                "请运行 python scripts/indexer/build_index.py --rebuild 全量重建"
            )
        # model_id 相同但 dim 被改（hash 分桶模型改维度不会换 model_id）也必须挡住，
        # 否则用新维度查询旧索引会静默返回错结果。
        stored_dim = self._store.get_dim()
        if stored_dim is not None and stored_dim != self._embedder.dim:
            raise RuntimeError(
                f"向量索引维度 {stored_dim} 与当前配置 dim={self._embedder.dim} 不一致；"
                "请运行 python scripts/indexer/build_index.py --rebuild 全量重建"
            )
        self._chunks: dict[str, Chunk] = {c.chunk_id: c for c in self._bm25._chunks}
        # 向量库里的 chunk_id 与 BM25 corpus 一一对应；缺任一路视为索引未就绪
        self._reranker = RuleReranker(self._tokenizer)

    @staticmethod
    def to_doc(clause: Clause) -> LangSmithDoc:
        """Clause → LangSmith Document：chunk_id/clause_no 放进 metadata。"""
        return {
            "page_content": clause.content,
            "type": "Document",
            "metadata": {
                "chunk_id": clause.chunk_id,
                "clause_no": clause.clause_no,
                "doc_title": clause.doc_title,
                "doc_type": clause.doc_type,
                "score": clause.score,
            },
        }

    def _retrieve(
        self, query: str, doc_types: tuple[str, ...] | None = None
    ) -> list[Clause]:
        """原有检索逻辑：过滤 → 两路 top10 → RRF → rerank top5。"""
        if not self._chunks:
            return []
        types = tuple(doc_types) if doc_types else self.doc_types
        vector_hits = self._store.search(self._embedder.embed(query), self.top_k, types)
        bm25_hits = self._bm25.search(query, self.top_k, types)
        fused = fuse(vector_hits, bm25_hits)
        ranked = self._reranker.rank(query, self._chunks, fused, self.final_k)
        return [self._hit_to_clause(chunk_id, score) for chunk_id, score in ranked]

    def _hit_to_clause(self, chunk_id: str, score: float) -> Clause:
        c = self._chunks[chunk_id]
        return Clause(
            chunk_id=chunk_id,
            clause_no=c.clause_no,
            doc_title=c.doc_title,
            doc_type=c.doc_type,
            content=c.content,
            score=score,
        )

    @span("rag.search", run_type="retriever", tags=("rag",),
          process_inputs=_rag_inputs, process_outputs=_rag_outputs)
    def search(
        self, query: str, doc_types: tuple[str, ...] | None = None
    ) -> list[LangSmithDoc]:
        """统一检索入口：LangSmith Retriever 视图，返回 Document 格式。

        裸 `@traceable` 时这个 run 叫 `search`，看不出属于谁、查了什么索引；
        这里显式命名并带上索引版本与命中数——检索质量下滑时，第一个要排除的
        就是"索引没重建"，而这个事实只能在 trace 上看到。
        """
        docs = [self.to_doc(c) for c in self._retrieve(query, doc_types)]
        annotate_current_run(
            rag_index=self._embedder.model_id,
            rag_top_k=self.top_k,
            rag_final_k=self.final_k,
            rag_hits=len(docs),
        )
        return docs

    @span("rag.search_stages", run_type="retriever", tags=("rag", "eval"),
          process_inputs=_rag_inputs, process_outputs=_stages_outputs)
    def search_stages(
        self, query: str, doc_types: tuple[str, ...] | None = None
    ) -> dict[str, list[LangSmithDoc]]:
        """评估专用：返回各阶段命中证据，供 transcript 记录。

        不参与业务路由；文档格式与 search() 一致，方便 grader 统一取 metadata。
        也挂 span，否则"评测里召回掉了"在 LangSmith 上没有迹可循。
        """
        if not self._chunks:
            return {"vector_top10": [], "bm25_top10": [], "fused": [], "reranked": []}
        types = tuple(doc_types) if doc_types else self.doc_types
        vector_hits = self._store.search(self._embedder.embed(query), self.top_k, types)
        bm25_hits = self._bm25.search(query, self.top_k, types)
        fused = fuse(vector_hits, bm25_hits)
        ranked = self._reranker.rank(query, self._chunks, fused, self.final_k)
        to_docs = lambda hits: [self.to_doc(self._hit_to_clause(cid, s)) for cid, s in hits]
        return {
            "vector_top10": to_docs(vector_hits),
            "bm25_top10": to_docs(bm25_hits),
            "fused": to_docs(fused),
            "reranked": to_docs(ranked),
        }
