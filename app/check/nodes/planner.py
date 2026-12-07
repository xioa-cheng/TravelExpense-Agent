# -*- coding: utf-8 -*-
"""Planner：出"计划草案"，但必查项由代码注入。

模型在这层的权力被限定成一件事：**补这个问法还需要什么**（以及把口语化的
问题改写成检索问句）。必查工具、单号、执行顺序全部由代码定。

为什么不让模型全权计划：它会在"查进度"时只调 get_case 就收口，
漏掉未决事项，答案看起来完整但漏了"等谁处理"。漏查和查错一样是事故，
区别是漏查更难被发现。
"""

from __future__ import annotations

from typing import Any, Callable

from app.check.context import ctx_plan
from app.check.nodes._util import note, take_llm
from app.check.tools import TOOL_SPECS

DEFAULT_LIMIT = 5


def plan_required(intent: str, case_nos: list[str], question: str) -> list[dict]:
    """代码注入的必查任务。顺序固定：先核心状态，再明细，再规则。"""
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


def _dedupe(plan: list[dict]) -> list[dict]:
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for task in plan:
        key = (task["tool"], repr(sorted(task["args"].items())))
        if key in seen:
            continue
        seen.add(key)
        out.append(task)
    return out


def make_planner(model: Any) -> Callable[[dict], dict]:
    async def planner(state: dict) -> dict:
        intent = state.get("intent", "")
        entities = state.get("entities") or {}
        case_nos = list(entities.get("case_nos") or [])
        question = state.get("question", "")
        budget = state.get("budget", {})
        version = int(state.get("plan_version", 0))
        trace = [note("planner", "required", f"{intent} cases={case_nos}")]

        plan = plan_required(intent, case_nos, question)

        # 第二次起不再问模型：上一轮的计划被判有问题，重加同样的 extras 只会再错一次
        if version == 0 and intent != "chitchat":
            budget, ok = take_llm(budget)
            if ok and model is not None:
                try:
                    draft = await model.achat_json(
                        ctx_plan(intent, entities, list(state.get("gaps") or []), question)
                    )
                    query = str(draft.get("search_query") or "").strip()
                    extras = [str(x) for x in (draft.get("extra_tools") or [])]

                    if query:
                        for task in plan:
                            if task["tool"] == "search_policy":
                                task["args"]["query"] = query
                    for name in extras:
                        spec = TOOL_SPECS.get(name)
                        if spec is None or name in ("get_case",):
                            continue
                        if spec.needs_case and not case_nos:
                            continue
                        if name == "search_policy" and any(t["tool"] == "search_policy" for t in plan):
                            continue
                        task_id = f"{name}:{case_nos[0] if spec.needs_case else '-'}:{len(plan)}"
                        args = {"case_no": case_nos[0]} if spec.needs_case else {}
                        if name == "search_policy":
                            args = {"query": query or question}
                        plan.append({"task_id": task_id, "tool": name, "args": args, "required": False})
                    trace.append(note("planner", "llm_draft", f"query={query[:40]!r} extras={extras}"))
                except Exception as exc:
                    trace.append(note("planner", "llm_failed", type(exc).__name__))

        plan = _dedupe(plan)[: max(0, int(budget.get("tool_calls_left", 0)))]
        return {
            "plan": plan,
            "plan_version": version + 1,
            "budget": budget,
            "replan_reason": "",
            "trace": trace,
        }

    return planner
