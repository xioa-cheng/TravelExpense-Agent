# -*- coding: utf-8 -*-
"""N6 正式批准（工具节点）：>5000 二次 interrupt 等顾明岚；代理须先有效授权。"""

from __future__ import annotations

from langgraph.types import interrupt

from app.graph.state import ReimbursementState, ask


async def n6(state: ReimbursementState) -> dict:
    d = interrupt(ask(
        "N6", "dept_approve", "部门负责人", "当前版本和金额是否获准？",
        {"规则": ">5000 追加；代理须先有效授权",
         "calculated_cents": state.get("calculated_cents"), "节点类型": "工具节点，规则判断追加，不调LLM"},
    ))
    update: dict = {"trace": ["N6 正式批准(工具节点)"]}
    if d["action"] != "approved":
        update.update({
            "department_approved": False,
            "status": "暂停",
            "current_pending_role": "部门负责人（补授权或重新确认）",
        })
        return update

    amount = state.get("calculated_cents", 0) or 0
    fields = d.get("fields") or {}
    update.update({
        "department_approved": True,
        "approved_amount_cents": amount,
        "approval_timestamp": fields.get("at") or state.get("approval_timestamp"),
    })
    if amount > 500_000:  # >5000 元
        d2 = interrupt(ask(
            "N6", "additional_approve", "财务负责人 顾明岚", "是否追加批准？",
            {"规则": ">5000 由财务负责人追加；批准权来自组织授权"},
        ))
        if d2["action"] != "approved":
            update.update({"status": "暂停", "current_pending_role": "财务负责人（追加未批准）"})
            return update
        update["additional_approved"] = True
    update.update({"status": "待批准", "current_pending_role": ""})
    return update
