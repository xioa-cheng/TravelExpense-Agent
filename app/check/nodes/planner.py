# -*- coding: utf-8 -*-
"""Planner：模型自选工具，代码只做闸门、预算与降级。

反转后的分工：
- 模型看 intent + 可用单号 + 上轮缺口/结果，用 function calling 自己挑工具；
- 代码不再注入"必查项"。模型漏查由 Observer 判证据不足后回退重选，
  漏选的后果由模型承担——这正是"让模型自己选择调用什么工具"的含义。
- 模型失败/预算耗尽时退回 plan_required 的固定查法：这是故障安全网，
  不是常态。签名 `intent_how` 会记下走的是哪条，便于从 trace 里核对。

`plan_required` / `_affordable_cases` 保留为降级路径，逻辑与原版一致。
"""

from __future__ import annotations

from typing import Any, Callable

from app.check.context import ctx_plan
from app.check.nodes._util import note, take_llm
from app.check.planner_model import cap_by_budget, normalize_calls
from app.check.tools import TOOL_SPECS, function_schemas

DEFAULT_LIMIT = 5
# meta 也在这里：问"我们聊了什么"同样不该查库，正常情况下 Understand 已把它
# 短路到 Answer，这里只是万一没接住时的一道保险，免得空跑一整圈。
SOCIAL_INTENTS = {"chitchat", "out_of_scope", "unclear", "meta"}


# ---------------------------------------------------------------------------
# 降级路径：模型不可用时的固定查法（不调模型）
# ---------------------------------------------------------------------------
def plan_required(intent: str, case_nos: list[str], question: str) -> list[dict]:
    """模型故障兜底：按意图排必查任务。顺序固定：先核心状态，再明细，再规则。"""
    plan: list[dict] = []

    def add(tool: str, case_no: str = "", **args: Any) -> None:
        task_id = f"{tool}:{case_no or '-'}:{len(plan)}"
        plan.append({
            "task_id": task_id,
            "tool": tool,
            "args": {"case_no": case_no, **args} if case_no else dict(args),
            "required": True,
        })

    if intent in ("status", "compare", "rule_check", "mixed"):
        for case_no in case_nos:
            add("get_case", case_no)
            if intent == "rule_check":
                add("check_rules", case_no)
            add("get_case_issues", case_no)
            if intent == "status":
                add("get_case_timeline", case_no, limit=DEFAULT_LIMIT)

    if intent in ("policy_qa", "mixed"):
        add("search_policy", query=question)

    return plan


_PER_CASE_CALLS = {"status": 3, "rule_check": 3, "compare": 2, "mixed": 2}


def _affordable_cases(intent: str, case_nos: list[str], budget: dict) -> tuple[list[str], list[str]]:
    """降级路径专用：按"每单固定调用数"算能核几张单，整单裁并记 gap。"""
    per_case = _PER_CASE_CALLS.get(intent)
    if not case_nos or per_case is None:
        return list(case_nos), []

    cases_limit = int(budget.get("cases_left", 0))
    calls = max(0, int(budget.get("tool_calls_left", 0)))
    reserved = 1 if intent == "mixed" else 0
    affordable = max(0, (calls - reserved) // per_case)
    keep = min(len(case_nos), cases_limit, affordable)
    kept, dropped = list(case_nos[:keep]), list(case_nos[keep:])
    if not dropped:
        return kept, []

    if cases_limit <= affordable:
        reason = f"本轮最多核对 {cases_limit} 张单"
    else:
        reason = f"工具调用预算 {calls} 次（每张单需 {per_case} 次），最多核对 {affordable} 张单"
    return kept, [f"{reason}，以下未查：{'、'.join(dropped)}"]


# ---------------------------------------------------------------------------
# 主路径：模型自选
# ---------------------------------------------------------------------------
def _prior_summary(state: dict) -> list[dict]:
    """给模型看的"上轮查过什么"：只带工具名/单号/一句话摘要，不带明细。"""
    return [
        {
            "tool": e.get("tool", ""),
            "case_no": e.get("case_no", ""),
            "summary": str(e.get("summary") or "")[:80],
        }
        for e in (state.get("evidence_index") or {}).values()
    ]


def make_planner(model: Any) -> Callable[[dict], dict]:
    async def planner(state: dict) -> dict:
        intent = state.get("intent", "")
        entities = state.get("entities") or {}
        case_nos = list(entities.get("case_nos") or [])
        question = state.get("question", "")
        budget = state.get("budget", {})
        version = int(state.get("plan_version", 0))
        gaps: list[str] = list(state.get("gaps") or [])
        trace: list[dict] = [note("planner", "start", f"{intent} cases={case_nos} v={version}")]

        if intent in SOCIAL_INTENTS:
            # 社交类没有 reply 才走到这里（模型失败/预算耗尽），不查任何工具
            return {
                "plan": [], "plan_version": version + 1, "budget": budget,
                "gaps": gaps, "replan_reason": "", "trace": trace,
            }

        selected: list[dict] = []
        used_model = False
        budget, ok = take_llm(budget)
        if ok and model is not None:
            try:
                resp = await model.achat_with_tools(
                    ctx_plan(intent, entities, list(state.get("gaps") or []), question,
                             _prior_summary(state)),
                    function_schemas(),
                )
                used_model = True
                selected = resp.get("tool_calls") or []
                trace.append(note("planner", "llm_selected",
                                  f"{[c.get('name') for c in selected]}"))
            except Exception as exc:                   # 模型抖动 → 走代码兜底
                trace.append(note("planner", "llm_failed", type(exc).__name__))

        if used_model:
            plan, new_gaps, gate_trace = normalize_calls(selected, case_nos, budget)
            trace.extend(gate_trace)
            gaps.extend(new_gaps)
        else:
            # 降级：模型没开工，按旧规则排固定查法，再走同样的预算裁剪
            trace.append(note("planner", "fallback", "模型不可用，改用固定查法"))
            case_nos, capped = _affordable_cases(intent, case_nos, budget)
            gaps.extend(capped)
            plan = plan_required(intent, case_nos, question)

        plan, cap_gaps, cap_trace = cap_by_budget(plan, case_nos, budget)
        trace.extend(cap_trace)
        # 降级路径已经记过整单裁掉的 gap，这里按单号去重，避免同一句话出现两遍
        for g in cap_gaps:
            if not any(g in existing or existing in g for existing in gaps):
                gaps.append(g)

        return {
            "plan": plan,
            "plan_version": version + 1,
            "budget": budget,
            "gaps": list(dict.fromkeys(gaps)),
            "replan_reason": "",
            "trace": trace,
        }

    return planner
