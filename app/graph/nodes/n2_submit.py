# -*- coding: utf-8 -*-
"""N2 员工提交（工具节点）：费用类型→附件映射表；员工决定提交哪些材料。"""

from __future__ import annotations

from langgraph.types import interrupt

from app.graph.state import ReimbursementState, ask


async def n2(state: ReimbursementState) -> dict:
    d = interrupt(ask(
        "N2", "submit", "员工", "提交哪些材料？临时项目不能当最终归属",
        {"费用类型→附件映射": {"交通": "票据", "住宿": "住宿明细", "伙食": "供餐声明"},
         "固定文案": "临时填写项目不能当最终归属", "节点类型": "工具节点，不调LLM"},
    ))
    fields = d.get("fields") or {}
    update: dict = {"trace": ["N2 员工提交(工具节点)"]}
    if fields.get("materials") is not None:
        update["submitted_materials"] = tuple(fields["materials"])
    if fields.get("tentative_project") is not None:
        update["tentative_project"] = fields["tentative_project"]
    return update
