# -*- coding: utf-8 -*-
"""缺件检查：规则函数（映射表 + diff + 模板）；不调 LLM、不调 RAG。"""

from __future__ import annotations

from app.graph.state import ReimbursementState


async def check_missing(state: ReimbursementState, ctx: dict, **kwargs) -> str:
    items = "、".join(state.get("missing_documents", ())) or "材料齐全"
    return f"缺件检查（规则）：{items}"
