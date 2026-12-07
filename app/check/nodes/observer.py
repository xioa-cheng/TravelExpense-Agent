# -*- coding: utf-8 -*-
"""Observer：判定"证据够不够"，四个 verdict 由代码算，不由模型"觉得"。

可复算是这一层的全部意义：给定 plan + results + budget，任何人重跑
`decide()` 都得到同一个结论。模型说"我觉得够了"在这里没有入口。
"""

from __future__ import annotations

from typing import Callable

from app.check.nodes._util import note


def decide(*, intent: str, plan: list[dict], results: dict[str, dict], budget: dict) -> tuple[str, list[str], dict]:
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

    # 执行过但失败的任务，重规划也修不好；能修的只有"根本没执行"的任务
    if failed:
        return "terminal_failed", ["部分核查项执行失败，以下结论基于已有结果"], budget

    if replan_left > 0:
        return "need_replan", [f"未执行的任务：{', '.join(t['tool'] for t in missing[:4])}"], {**budget, "replan_left": replan_left - 1}

    return "terminal_failed", ["重规划预算已用尽，以下结论基于已有结果"], budget


def make_observer() -> Callable[[dict], dict]:
    async def observer(state: dict) -> dict:
        verdict, gaps, budget = decide(
            intent=state.get("intent", ""),
            plan=list(state.get("plan") or []),
            results=dict(state.get("results") or {}),
            budget=dict(state.get("budget") or {}),
        )
        # 保留 Validator 记下的"少查了"（预算/单量上限），Answer 要把它说出来
        kept = [g for g in (state.get("gaps") or []) if "本轮最多核对" in g or "预算" in g]
        return {
            "verdict": verdict,
            "gaps": list(dict.fromkeys(kept + gaps)),
            "budget": budget,
            "trace": [note("observer", "verdict", f"{verdict} gaps={len(gaps)}")],
        }

    return observer


def route_after_observer(state: dict) -> str:
    return "planner" if state.get("verdict") == "need_replan" else "answer"
