# -*- coding: utf-8 -*-
"""Validator：纯代码，五道校验，最后一道是"这单你看不看得到"。

顺序是刻意的：白名单 → 参数 → 单号可见 → 预算 → 去重。
可见性放在执行之前，并且**不存在与无权限同一个结果**，
所以猜单号在答案层面得不到任何信息增益。

反转后的定位：模型自选工具之后，这一层是"模型说了不算"的部分——
白名单挡模型选错的工具、权限挡越权单号、预算挡过度调用。
Planner 的闸门已经把编造单号换成"不可查"，这里再查一次库确认存在+可见，
两道闸门的职责不同：前者挡"原话里没有的"，后者挡"库里不存在/无权看的"。

判为不可执行的任务不会消失，而是变成一条 `UNAVAILABLE` 结果落进 State：
员工应该看到"查不到这张单"，而不是看到一个安静地少了半条结论的答案。
"""

from __future__ import annotations

from typing import Callable

from app.check import gateway
from app.check.nodes._util import note
from app.check.tools import TOOL_SPECS


def make_validator() -> Callable[[dict], dict]:
    async def validator(state: dict) -> dict:
        plan = list(state.get("plan") or [])
        budget = state.get("budget", {})
        viewer = gateway.viewer_of(state.get("viewer") or {})
        results = dict(state.get("results") or {})
        cases_left = int(budget.get("cases_left", 0))
        tool_calls_left = int(budget.get("tool_calls_left", 0))

        valid: list[dict] = []
        # 继承上游 gaps 而不是清空：planner 因预算/单量上限裁掉的单号只存在于 gaps 里
        # —— 那些任务根本没进 plan，这一层从 plan 里看不到它们，清空等于把缺口抹掉。
        gaps: list[str] = list(state.get("gaps") or [])
        replan_reason = ""
        seen_cases: list[str] = []

        for task in plan:
            name = task.get("tool", "")
            spec = TOOL_SPECS.get(name)
            if spec is None:
                replan_reason = f"工具 {name} 不在白名单"
                gaps.append(replan_reason)
                continue

            missing = [key for key in spec.required if not task.get("args", {}).get(key)]
            if missing:
                replan_reason = f"{name} 缺参数 {missing}"
                gaps.append(replan_reason)
                continue

            if spec.needs_case:
                case_no = str(task["args"].get("case_no") or "")
                if not await gateway.resolve_case_no(viewer, case_no):
                    results[task["task_id"]] = {
                        "ok": False,
                        "summary": "查不到这张单",
                        "facts": {"case_no": case_no},
                        "items": [],
                        "evidence_id": "",
                        "error_class": "UNAVAILABLE",
                    }
                    gaps.append(f"单号 {case_no} 不可查")
                    continue
                if case_no not in seen_cases:
                    if len(seen_cases) >= cases_left:
                        gaps.append(f"本轮最多核对 {cases_left} 张单，{case_no} 未查")
                        continue
                    seen_cases.append(case_no)

            if len(valid) >= tool_calls_left:
                gaps.append(f"工具调用预算 {tool_calls_left} 已用尽，剩余任务未执行")
                break

            valid.append(task)

        if replan_reason:
            # 计划本身有问题才扣重规划预算；"单号不可查"是终态事实，不扣
            budget["replan_left"] = max(0, int(budget.get("replan_left", 0)) - 1)

        return {
            "plan": valid,
            "results": results,
            "gaps": gaps,
            "replan_reason": replan_reason,
            "budget": budget,
            "trace": [note("validator", "checked", f"valid={len(valid)} dropped={len(plan) - len(valid)}")],
        }

    return validator


def route_after_validator(state: dict) -> str:
    """计划本身有问题才回退；单号不可查是终态事实，不回退。"""
    if state.get("replan_reason") and int(state.get("budget", {}).get("replan_left", 0)) > 0:
        return "planner"
    return "act"


__all__ = ["make_validator", "route_after_validator"]
