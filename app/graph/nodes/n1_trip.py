# -*- coding: utf-8 -*-
"""N1 出差申请（工具节点）：固定文案 + 字段校验；部门负责人决定行程及预计支出。"""

from __future__ import annotations

from langgraph.types import interrupt

from app.graph.state import ReimbursementState, ask


async def n1(state: ReimbursementState) -> dict:
    d = interrupt(ask(
        "N1", "trip_approval", "部门负责人", "这次行程及预计支出是否获准？",
        {"固定文案": "联合任务可注明承担待确认", "节点类型": "工具节点，不调LLM"},
    ))
    approved = d["action"] == "approved"
    # 写全部在 interrupt 之后：节点重放时不会重复提交
    return {
        "trip_approved": approved,
        "status": "申报" if approved else "暂停",
        "current_pending_role": "" if approved else "部门负责人（行程未获准）",
        "trace": ["N1 出差申请(工具节点)"],
    }
