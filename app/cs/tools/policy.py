# -*- coding: utf-8 -*-
"""制度问答域：唯一一个不碰单据、只查制度的域。

它必须能在"没有身份"的情况下工作——员工没登录也应该能问制度。
所以这里不做 scope 校验，只做检索。
"""

from __future__ import annotations

from app.cs.harness.ports import ToolResult
from app.cs.tools.registry import tool


@tool(
    domain="policy",
    params={"question": {"type": "string", "description": "员工原话问的制度问题，例如『打车的钱能报吗』"}},
    roles={"employee", "agent"},
    required=["question"],
)
def get_policy_clause(args: dict, viewer, env) -> ToolResult:
    """检索报销制度原文，返回命中条款号与原文片段。凡涉及标准、口径、能不能报，都必须先调这个。"""
    question = str(args.get("question") or "").strip()
    if len(question) < 2:
        return ToolResult(ok=False, summary="问题太短，无法检索", reason="BAD_QUERY")
    if env.rag is None:
        return ToolResult(ok=False, summary="制度库未加载", reason="NO_RAG")

    try:
        # RagService.search 返回的是 LangSmith 文档字典（page_content + metadata），
        # 不是 Clause。用项目自带的 doc_to_clause 转换，不手搓字段名。
        from app.models.schemas import doc_to_clause
        hits = [doc_to_clause(d) for d in env.rag.search(question)]
    except Exception as exc:
        return ToolResult(ok=False, summary=f"检索失败：{type(exc).__name__}", reason="RAG_ERROR")

    if not hits:
        # 查不到就说查不到，不给一个"应该可以" —— 这条比任何话术都重要
        return ToolResult(ok=True, summary="制度库里没有检索到相关条款",
                          data={"clauses": [], "no_hit": True}, reason="NO_HIT")

    clauses = [
        {
            "clause_no": c.clause_no,
            "doc_title": c.doc_title,
            "text": (c.content or "")[:220],
            "score": round(float(c.score), 3),
        }
        for c in hits[:3]
    ]
    nos = "、".join(c["clause_no"] for c in clauses if c["clause_no"])
    return ToolResult(
        ok=True,
        summary=f"命中 {len(clauses)} 条条款：{nos}",
        data={"clauses": clauses},
        basis="\n".join(f"{c['clause_no']} {c['text']}" for c in clauses),
    )
