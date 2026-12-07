# -*- coding: utf-8 -*-
"""search_policy：制度检索。只调 `RagService`，不自己拼查询、不读索引文件。

返回条款号 + 标题 + 片段。片段的用途是"引用"，不是"背景知识"——
所以只有 ctx_answer 能看到它，Understand / Planner 的上下文里没有制度原文。
"""

from __future__ import annotations

from app.check import evidence
from app.check.tools._base import ToolContext, ToolResult

ALLOWED_TYPES = ("rule", "process", "case")
SNIPPET_CHARS = 220


async def search_policy(ctx: ToolContext, query: str, doc_types: list[str] | None = None) -> ToolResult:
    query = (query or "").strip()
    if not query:
        return ToolResult(ok=False, summary="检索词为空", error_class="BAD_REQUEST")
    if ctx.rag is None:
        return ToolResult(ok=False, summary="制度检索未装配", error_class="PARSE")

    types = tuple(t for t in (doc_types or []) if t in ALLOWED_TYPES) or None
    docs = ctx.rag.search(query, doc_types=types)

    from app.config import get_section

    limit = int(get_section("check")["policy_final_k"])
    items = []
    for doc in docs[:limit]:
        meta = doc.get("metadata", {}) or {}
        items.append({
            "clause_no": meta.get("clause_no", ""),
            "doc_title": meta.get("doc_title", ""),
            "doc_type": meta.get("doc_type", ""),
            "content": (doc.get("page_content") or "")[:SNIPPET_CHARS],
        })

    if not items:
        return ToolResult(ok=False, summary="制度库里没有匹配到的条款", error_class="UNAVAILABLE")

    summary = "命中条款：" + "、".join(i["clause_no"] or i["doc_title"] for i in items)
    ref = await evidence.record(
        run_id=ctx.run_id, tool="search_policy", case_no="", kind="policy",
        summary=summary, payload={"query": query, "doc_types": list(types or []), "items": items},
    )
    return ToolResult(ok=True, summary=summary, facts={"clauses": items}, items=items, evidence_id=ref.evidence_id)
