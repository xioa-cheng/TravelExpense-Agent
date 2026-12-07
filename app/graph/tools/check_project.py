# -*- coding: utf-8 -*-
"""项目归属检查：规则函数；不调 LLM、不调 RAG。"""

from __future__ import annotations

from app.graph.state import ReimbursementState


async def check_project(state: ReimbursementState, ctx: dict, **kwargs) -> str:
    projects = state.get("projects", ("P101",))
    if len(projects) > 1:
        return f"项目归属（规则）：联合项目 {projects} 需双方确认；员工和财务不能自定比例"
    return f"项目归属（规则）：{projects[0]} 承担待项目负责人确认"
