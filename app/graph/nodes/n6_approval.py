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
            # 与另外三支暂停的命名体例对齐（未获准 / 未批准 / 未完成 / 未通过）。
            # 原来写「补授权或重新确认」其实是"下一步怎么做"，字面看不出被驳回——
            # 界面上要讲"部门负责人驳回正式批准"时，屏幕上没有"驳回"二字可指。
            # 下一步的建议留在 payload 的规则里，不塞进这一列。
            "current_pending_role": "部门负责人（批准未通过）",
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
        # 岗位只写「财务负责人」，人名放进 payload 供展示。
        # 原来写的是 "财务负责人 顾明岚"：这个字符串既不在 ROLE_ALIASES 里、
        # 也不在 FULL_ACCESS_ROLES 里，`scope_for` 会给它一个空范围——
        # 结果是 >5000 的单在追加批准这一步**谁也查不到**（列表/待办/查单全空），
        # 而 `_role_matches` 又要求作答人恰好叫这个名字，单据就此卡死。
        d2 = interrupt(ask(
            "N6", "additional_approve", "财务负责人", "是否追加批准？",
            {"规则": ">5000 由财务负责人追加；批准权来自组织授权", "承办人": "顾明岚"},
        ))
        if d2["action"] != "approved":
            update.update({"status": "暂停", "current_pending_role": "财务负责人（追加未批准）"})
            return update
        update["additional_approved"] = True
    update.update({"status": "待批准", "current_pending_role": ""})
    return update
