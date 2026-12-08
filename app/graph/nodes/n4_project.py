# -*- coding: utf-8 -*-
"""N4 项目确认（工具节点）：规则整理待确认清单；联合项目需双方。

每个项目负责人一次独立 interrupt；同一人两岗位两次留痕在这里与 N6 分开。
"""

from __future__ import annotations

from langgraph.types import interrupt

from app.graph.state import ReimbursementState, ask


async def n4(state: ReimbursementState) -> dict:
    projects = state.get("projects", ("P101",))
    allocation = dict(state.get("project_allocation", {}))
    for project in projects:
        if project in allocation:
            continue
        d = interrupt(ask(
            "N4", "project_confirm", "项目负责人",
            f"哪些费用记入 {project}？金额/比例/意见？",
            # 项目不进岗位字符串：`current_pending_role` 会被拿去和身份角色做相等
            # 比较，「项目负责人(P101)」对不上「项目负责人」，待办箱筛不出来。
            {"规则": "联合项目需双方确认；员工和财务不能自定比例",
             "节点类型": "工具节点，不调LLM", "项目": project},
        ))
        if d["action"] == "confirm":
            allocation[project] = d.get("note") or "确认承担"
    confirmed = all(p in allocation for p in projects)
    return {
        "project_allocation": allocation,
        "project_confirmed": confirmed,
        "status": "待项目",
        "current_pending_role": "" if confirmed else "项目负责人（承担待确认）",
        "trace": ["N4 项目确认(工具节点)"],
    }
