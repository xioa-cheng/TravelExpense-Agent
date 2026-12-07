# -*- coding: utf-8 -*-
"""重复票据：精确比对用规则；语义相似度判断调 LLM（C004）；不调 RAG。"""
from __future__ import annotations

from app.graph.state import ReimbursementState
from app.graph.tools._common import call_llm
from app.models.schemas import LLMClient


async def check_duplicate(
    state: ReimbursementState, ctx: dict, llm: LLMClient | None = None, **kwargs
) -> str:
    """精确比对先行；有疑点且模型可用时才做语义比对（C004）。

    llm=None 是规则兜底路径：模型已不可用，只做精确比对并在结果里注明
    语义比对未执行，不静默冒充“已查重”。
    """
    precise = "精确比对：命中重复票据" if state.get("has_duplicate") else "精确比对：无重复"
    if not (state.get("has_duplicate") or state.get("free_text_note")):
        return precise
    if llm is None:
        return f"{precise}；语义比对：未执行（模型不可用）"
    semantic = await call_llm(
        ctx, llm, "N3.check_duplicate", "语义相似度比对（C004）",
        messages=[
            {"role": "system", "content": "你是票据查重助手。只判断两段描述是否指向同一笔费用，一句话回答，不要下报销结论。"},
            {"role": "user", "content": f"票据标记重复={state.get('has_duplicate')}；备注={state.get('free_text_note', '')}。语义上是否疑似重复？"},
        ],
    )
    return f"{precise}；语义比对：{semantic.strip()}"
