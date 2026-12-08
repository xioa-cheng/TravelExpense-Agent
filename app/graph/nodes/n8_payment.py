# -*- coding: utf-8 -*-
"""N8 付款归档（工具节点）：字段比对批准与收款信息；叶书决定发起与回执。"""

from __future__ import annotations

from langgraph.types import interrupt

from app.graph.state import ReimbursementState, ask


async def n8(state: ReimbursementState) -> dict:
    d = interrupt(ask(
        "N8", "payment", "出纳", "是否发起付款、是否取得成功回执？",
        {"核对项": ["有效批准", "收款人", "版本"],
         "节点类型": "工具节点，字段比对，最小版不调LLM",
         "承办人": "叶书"},
    ))
    paid = d["action"] == "paid"
    receipt = (d.get("fields") or {}).get("receipt")
    return {
        "payment_initiated": paid,
        "payment_receipt": {"receipt": receipt} if receipt else None,
        "status": "已付款" if paid else "暂停",
        "current_pending_role": "出纳（付款未完成）" if not paid else "",
        "trace": ["N8 付款归档(工具节点)"],
    }
