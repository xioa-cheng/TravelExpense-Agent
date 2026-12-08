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


# 一张单在这个意图下要几次工具调用：必须与 plan_required 的分支一一对应。
# 不一致的后果不是报错，而是裁错了单还说不清 —— 所以这两处改动要一起改。
_PER_CASE_CALLS = {"status": 3, "rule_check": 3, "compare": 2, "mixed": 2}


def _affordable_cases(intent: str, case_nos: list[str], budget: dict) -> tuple[list[str], list[str]]:
    """按"单"裁，不按"任务"裁，并把裁掉的单号记成 gap。

    为什么按单裁：预算不够时截任务列表的尾巴，会留下一张"只查了主表、没查未决事项"
    的半张单——比不查更糟，因为答案里那张单看起来查过了。整单不查 + 明说未查，
    才是"漏查"该有的样子。

    为什么记账：以前截断发生在 validator 之前，plan 里根本没有被截的任务，于是
    observer 的 `missing` 算不出缺口、verdict 判 `enough`、答案末尾也不会有提示。
    问 6 张单只答 4 张，用户无从知道少了谁。
    """
    per_case = _PER_CASE_CALLS.get(intent)
    if not case_nos or per_case is None:      # policy_qa / chitchat 不按单生成任务
        return list(case_nos), []

    cases_limit = int(budget.get("cases_left", 0))
    calls = max(0, int(budget.get("tool_calls_left", 0)))
    reserved = 1 if intent == "mixed" else 0   # mixed 还要留一次给 search_policy
    affordable = max(0, (calls - reserved) // per_case)
    keep = min(len(case_nos), cases_limit, affordable)
    kept, dropped = list(case_nos[:keep]), list(case_nos[keep:])
    if not dropped:
        return kept, []

    if cases_limit <= affordable:
        reason = f"本轮最多核对 {cases_limit} 张单"
    else:
        reason = f"工具调用预算 {calls} 次（每张单需 {per_case} 次），最多核对 {affordable} 张单"
    # 措辞要让 Observer / Answer 的过滤认得（它们按"本轮最多核对"与"预算"取词）
    return kept, [f"{reason}，以下未查：{'、'.join(dropped)}"]


def make_planner(model: Any) -> Callable[[dict], dict]:
    async def planner(state: dict) -> dict:
        intent = state.get("intent", "")
        entities = state.get("entities") or {}
        case_nos = list(entities.get("case_nos") or [])
        question = state.get("question", "")
        budget = state.get("budget", {})
        version = int(state.get("plan_version", 0))
        trace = [note("planner", "required", f"{intent} cases={case_nos}")]

        case_nos, gaps = _affordable_cases(intent, case_nos, budget)
        if gaps:
            trace.append(note("planner", "case_capped", gaps[0]))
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

        # 硬预算兜底：偏好的顺序是"必查全排 → 补查按余量排"。补充任务被裁不影响
        # 结论完整性（它们只是模型建议的额外线索），所以只记 trace 不进 gaps；
        # 必查任务被裁才是事故，必须把单号说出来。
        calls_left = max(0, int(budget.get("tool_calls_left", 0)))
        deduped = _dedupe(plan)
        required = [t for t in deduped if t.get("required")]
        optional = [t for t in deduped if not t.get("required")]

        if len(required) <= calls_left:
            room = calls_left - len(required)
            plan = required + optional[:room]
            if len(optional) > room:
                trace.append(note("planner", "optional_dropped",
                                  f"{len(optional) - room} 个补充任务因预算未排"))
        else:
            plan = required[:calls_left]
            dropped = required[calls_left:]
            missed = sorted({str(t.get("args", {}).get("case_no") or "") for t in dropped} - {""})
            gaps.append(
                f"工具调用预算 {calls_left} 次已用尽，以下未查："
                + ("、".join(missed) if missed else f"{len(dropped)} 个任务")
            )

        return {
            "plan": plan,
            "plan_version": version + 1,
            "budget": budget,
            "gaps": gaps,
            "replan_reason": "",
            "trace": trace,
        }

    return planner
