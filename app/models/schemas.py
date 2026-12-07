# -*- coding: utf-8 -*-
"""共享数据契约：图只认 Protocol，不 import 具体实现、不直连向量库/DB。

Chunk 是离线构建与线上检索共用的块结构；Clause 是检索命中的领域结构。
RagService.search 对外返回 LangSmith Document 格式（LangSmithDoc），
调用方用 doc_to_clause() 转回 Clause，下游业务代码不感知 Trace 格式。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, TypedDict


@dataclass(frozen=True)
class Chunk:
    """检索块；chunk_id 是向量路与 BM25 路对齐键。"""

    chunk_id: str
    clause_no: str
    doc_title: str
    doc_type: str
    content: str
    effective_date: str = ""
    related_cases: tuple[str, ...] = ()
    related_stage: tuple[str, ...] = ()

    def to_record(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "clause_no": self.clause_no,
            "doc_title": self.doc_title,
            "doc_type": self.doc_type,
            "content": self.content,
            "effective_date": self.effective_date,
            "related_cases": list(self.related_cases),
            "related_stage": list(self.related_stage),
        }

    @classmethod
    def from_record(cls, d: dict) -> "Chunk":
        return cls(
            chunk_id=d["chunk_id"], clause_no=d["clause_no"],
            doc_title=d["doc_title"], doc_type=d["doc_type"],
            content=d["content"], effective_date=str(d.get("effective_date", "")),
            related_cases=tuple(d.get("related_cases", ())),
            related_stage=tuple(d.get("related_stage", ())),
        )


@dataclass(frozen=True)
class Clause:
    """检索命中条款：带条款号、文档名与可追溯分数。"""

    chunk_id: str
    clause_no: str
    doc_title: str
    doc_type: str
    content: str
    score: float = 0.0


class LangSmithDoc(TypedDict):
    """LangSmith run_type=retriever 要求的文档格式：
    page_content 文本 + type 固定 'Document' + metadata 字典（带 chunk_id/clause_no）。
    """

    page_content: str
    type: str
    metadata: dict


def doc_to_clause(doc: LangSmithDoc) -> Clause:
    """LangSmith Document → Clause：调用方只在需要 Clause 对象时转换。"""
    m = doc["metadata"]
    return Clause(
        chunk_id=m["chunk_id"],
        clause_no=m["clause_no"],
        doc_title=m["doc_title"],
        doc_type=m["doc_type"],
        content=doc["page_content"],
        score=m.get("score", 0.0),
    )


class LLMClient(Protocol):
    """真模型客户端接口：图只认异步三件套，不 import 具体实现、不碰 key。

    achat 返回纯文本；achat_json 返回 JSON 对象（供意图分类/计划补全）；
    achat_with_tools 返回 tool_calls（供 N3 手写 ReAct 选工具）。
    图里的节点全是 async，所以协议只声明异步方法——同步实现不满足这个协议，
    误把同步客户端注入图里会在类型层就被挡住。
    """

    async def achat(self, messages: list[dict], *, temperature: float = 0.0) -> str:
        ...

    async def achat_json(self, messages: list[dict], *, temperature: float = 0.0) -> dict:
        ...

    async def achat_with_tools(
        self, messages: list[dict], tools: list[dict], *, temperature: float = 0.0
    ) -> dict:
        ...


class RagService(Protocol):
    """RAG 只读接口：explain_rule / N5.retrieve_pending_rule / search_policy 调 search。

    **刻意保持同步**：检索全程在进程内（hash 向量 + sqlite-vec + BM25 + rerank），
    没有网络等待，是 CPU 密集而非 I/O 等待。改成 async 只会多一次线程切换，
    拿不到任何并发收益；真正的异步收益在模型调用那一侧。

    search 返回 LangSmith Document 列表（Trace 里显示 Retriever 视图），
    调用方用 doc_to_clause() 转回 Clause 再读属性。
    doc_types 过滤在检索层内部、融合之前完成（两路各自过滤）。
    检索不到返回空列表，由工具标“规则未覆盖”，不编造。
    """

    def search(
        self, query: str, doc_types: tuple[str, ...] | None = None
    ) -> list[LangSmithDoc]:
        ...

    def search_stages(
        self, query: str, doc_types: tuple[str, ...] | None = None
    ) -> dict:
        """评估用：返回向量top10/BM25top10/RRF融合/rerank各阶段文档，做 transcript。"""
        ...
