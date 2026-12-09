# -*- coding: utf-8 -*-
"""Observer：模型判"证据够不够"，代码保留预算封顶与可见性硬约束。

反转后的分工：
- 够不够由模型看"已查结果 + 缺口"来判断——它选的工具它最清楚查全没有。
- 但两件事模型说了不算：① compare 至少要两张可查单据（否则答不了对比）；
  ② 重规划预算封顶。模型说不够但预算用完 → terminal_failed，不是无限循环。
- 模型挂了/预算耗尽 → 退回纯代码 decide()，行为不倒退。

缺失项（选了但没执行）原本由代码判，现在交给模型；但"执行失败"仍是
终态事实——重跑一个参数错误的任务修不好，不该浪费 replan 额度。
"""

from __future__ import annotations

from typing import Any, Callable

from app.check.context import ctx_observe
from app.check.nodes._util import note, take_llm


def _result_summary(results: dict[str, dict]) -> list[dict]:
    """给模型看的结果摘要：成功与否 + 一句话，不带完整 facts/items。"""
    return [
        {
            "ok": bool(r.get("ok")),
            "summary": str(r.get("summary") or "")[:100],
            "error": r.get("error_class") or "",
        }
        for r in (results or {}).values()
    ]


def decide(*, intent: str, plan: list[dict], results: dict[str, dict], budget: dict) -> tuple[str, list[str], dict]:
    """纯代码判定：模型不可用时的兜底，也是预算/可见性硬约束的落点。"""
    required = [t for t in plan if t.get("required")]
    missing = [t for t in required if t["task_id"] not in results]
    failed = [r for r in results.values() if not r.get("ok") and r.get("error_class") != "UNAVAILABLE"]
    replan_left = int(budget.get("replan_left", 0))

    if intent == "compare":
        visible = {
            r["facts"]["case_no"]
            for r in results.values()
            if r.get("ok") and (r.get("facts") or {}).get("case_no")
        }
        if len(visible) < 2:
            return "need_user_input", [f"对比需要至少两张可查单据，目前只解析到 {len(visible)} 张"], budget

    if not missing:
        return "enough", [], budget

    if failed:
        return "terminal_failed", ["部分核查项执行失败，以下结论基于已有结果"], budget

    if replan_left > 0:
        return "need_replan", [f"未执行的任务：{', '.join(t['tool'] for t in missing[:4])}"], {**budget, "replan_left": replan_left - 1}

    return "terminal_failed", ["重规划预算已用尽，以下结论基于已有结果"], budget


def make_observer(model: Any) -> Callable[[dict], dict]:
    async def observer(state: dict) -> dict:
        results = dict(state.get("results") or {})
        budget = dict(state.get("budget") or {})
        gaps_in = list(state.get("gaps") or [])
        intent = state.get("intent", "")
        plan = list(state.get("plan") or [])
        trace: list[dict] = []

        # 硬约束先过：compare 两单可见，与模型无关
        if intent == "compare":
            visible = {
                r["facts"]["case_no"]
                for r in results.values()
                if r.get("ok") and (r.get("facts") or {}).get("case_no")
            }
            if len(visible) < 2:
                verdict, gaps, budget = decide(intent=intent, plan=plan, results=results, budget=budget)
                kept = [g for g in gaps_in if "本轮最多核对" in g or "预算" in g]
                return {
                    "verdict": verdict,
                    "gaps": list(dict.fromkeys(kept + gaps)),
                    "budget": budget,
                    "trace": trace + [note("observer", "hard_compare", f"visible={len(visible)}")],
                }

        verdict, gaps, budget = "", [], budget
        budget, ok = take_llm(budget)
        if ok and model is not None:
            try:
                draft = await model.achat_json(
                    ctx_observe(intent, state.get("question", ""),
                                _result_summary(results), gaps_in)
                )
                enough = bool(draft.get("enough", True))
                reason = str(draft.get("reason") or "")[:80]
                # 结构性硬约束：单据类问题必须有一份 get_case 核心状态才能渲染
                # "单据状态"块。模型常只调 check_rules/timeline 就宣称够了，
                # 结果 render() 因缺 status 跳过整块，答案变成"本轮没有可展示的事实"。
                # 这不是"证据够不够"的判断，而是答案结构缺件——代码说了算。
                case_intent = intent in ("status", "compare", "rule_check", "mixed")
                has_core = any(
                    r.get("ok") and "status" in (r.get("facts") or {})
                    for r in results.values()
                )
                has_any = bool(results)
                if enough and case_intent and has_any and not has_core:
                    enough = False
                    reason = "缺单据核心状态（get_case），答案无法展示"
                    trace.append(note("observer", "structural_guard", "缺 get_case 核心状态"))
                if enough:
                    verdict = "enough"
                elif int(budget.get("replan_left", 0)) > 0:
                    verdict = "need_replan"
                    budget = {**budget, "replan_left": int(budget["replan_left"]) - 1}
                    gaps = [f"模型判断证据不足：{reason}"] if reason else ["模型判断证据不足"]
                else:
                    verdict = "terminal_failed"
                    gaps = ["重规划预算已用尽，以下结论基于已有结果"]
                trace.append(note("observer", "llm_verdict", f"{verdict} {reason}"))
            except Exception as exc:                   # 模型挂了 → 纯代码兜底
                trace.append(note("observer", "llm_failed", type(exc).__name__))
                verdict, gaps, budget = decide(intent=intent, plan=plan, results=results, budget=budget)
        else:
            verdict, gaps, budget = decide(intent=intent, plan=plan, results=results, budget=budget)
            trace.append(note("observer", "code_verdict", verdict))

        # 保留 Validator/Planner 记下的"少查了"（预算/单量上限），Answer 要说出来
        kept = [g for g in gaps_in if "本轮最多核对" in g or "预算" in g or "未查" in g]
        return {
            "verdict": verdict,
            "gaps": list(dict.fromkeys(kept + gaps)),
            "budget": budget,
            "trace": trace + [note("observer", "verdict", f"{verdict} gaps={len(gaps)}")],
        }

    return observer


def route_after_observer(state: dict) -> str:
    return "planner" if state.get("verdict") == "need_replan" else "answer"
