# -*- coding: utf-8 -*-
"""Act：纯代码执行，模型不介入。

三件事：并发/顺序执行、错误分类、有限重试。

错误分类为什么要分：瞬时错误（超时、锁）重试有意义；参数错误重试毫无意义，
重试只会把预算烧光；单据不可查是终态事实，既不该重试也不该重规划。

**为什么这里要并发**：静默核对一张单要跑 2–4 个只读查询，对比 3 张单就是
9 个左右；计划里的任务互相不依赖（都只读、都只往自己的 task_id 里写结果），
串行跑等于把彼此的等待相加。用一个信号量把并发度压住（默认 4），既能吃到
重叠，又不会把 cs.db 的写（evidence 落盘）挤成锁等待。

并发下的三条确定性约束：
1. 结果按计划顺序合并 —— `gather` 返回顺序 == 传入顺序，落库轨迹可复算；
2. 预算扣减只在合并阶段做（单线程、无 await），不并发扣；
3. 重试预算用「读—改—写中间无 await」的原子领取，不会两个协程领同一份。
"""

from __future__ import annotations

import asyncio
import sqlite3
from typing import Any, Callable

from app.check import gateway
from app.check.nodes._util import note
from app.check.tools import TOOL_REGISTRY, TOOL_SPECS
from app.check.tools._base import ToolContext, ToolResult

_TRANSIENT_HINTS = ("locked", "timeout", "timed out", "unable to open", "connection")
DEFAULT_CONCURRENCY = 4


def classify(exc: BaseException) -> str:
    text = str(exc).lower()
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return "TRANSIENT"
    if isinstance(exc, sqlite3.OperationalError) and any(h in text for h in _TRANSIENT_HINTS):
        return "TRANSIENT"
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return "BAD_REQUEST"
    return "PARSE"


def _concurrency() -> int:
    """config: check.act_concurrency（<=0 或缺失按 1 处理，即退回串行）。"""
    from app.config import get_section

    try:
        value = int(get_section("check").get("act_concurrency", DEFAULT_CONCURRENCY))
    except (AttributeError, KeyError, TypeError, ValueError):
        return DEFAULT_CONCURRENCY
    return max(1, value)


def _claim_retry(budget: dict) -> bool:
    """原子领取一次重试额度：读—改—写之间没有 await，协程不会交错。"""
    left = int(budget.get("retry_left", 0))
    if left <= 0:
        return False
    budget["retry_left"] = left - 1
    return True


async def _run_one(
    ctx: ToolContext, task: dict, budget: dict, sem: asyncio.Semaphore
) -> dict:
    """执行一个计划任务；异常不外抛，一律折算成一条 ToolResult。"""
    name = task["tool"]
    fn = TOOL_REGISTRY.get(name)
    if name not in TOOL_SPECS or fn is None:
        return {
            "task_id": task["task_id"],
            "result": ToolResult(
                ok=False, summary=f"工具 {name} 不在白名单", error_class="BAD_REQUEST"
            ),
            "attempts": 0,
            "notes": [],
        }

    attempts = 0
    retry_notes: list[dict] = []
    while True:
        try:
            async with sem:            # 限流放在真正执行的那一刻，等待不占额度
                result = await fn(ctx, **task.get("args", {}))
            return {"task_id": task["task_id"], "result": result,
                    "attempts": attempts, "notes": retry_notes}
        except Exception as exc:       # 工具抛错不能冲垮整轮
            kind = classify(exc)
            if kind == "TRANSIENT" and _claim_retry(budget):
                attempts += 1
                retry_notes.append(note("act", "retry", f"{name} {type(exc).__name__}"))
                continue
            return {
                "task_id": task["task_id"],
                "result": ToolResult(
                    ok=False,
                    summary=f"{name} 执行失败：{type(exc).__name__}",
                    error_class=kind,
                ),
                "attempts": attempts,
                "notes": retry_notes,
            }


def make_act(rag: Any = None) -> Callable[[dict], Any]:
    async def act(state: dict) -> dict:
        ctx = ToolContext(
            viewer=gateway.viewer_of(state.get("viewer") or {}),
            run_id=state.get("run_id", ""),
            rag=rag,
        )
        results = dict(state.get("results") or {})
        evidence_index = dict(state.get("evidence_index") or {})
        budget = dict(state.get("budget") or {})
        trace: list[dict] = []
        plan = list(state.get("plan") or [])

        sem = asyncio.Semaphore(_concurrency())
        outcomes = await asyncio.gather(*(_run_one(ctx, task, budget, sem) for task in plan))

        # 合并阶段：单线程、按计划顺序，预算在这里扣，结果在这里落
        for task, outcome in zip(plan, outcomes):
            result: ToolResult = outcome["result"]
            trace.extend(outcome["notes"])
            results[outcome["task_id"]] = result.as_state()
            if result.evidence_id:
                evidence_index[result.evidence_id] = {
                    "evidence_id": result.evidence_id,
                    "tool": task["tool"],
                    "case_no": str(task.get("args", {}).get("case_no") or ""),
                    "summary": result.summary,
                }
            budget["tool_calls_left"] = max(0, int(budget.get("tool_calls_left", 0)) - 1)
            trace.append(note(
                "act", "tool",
                f"{task['tool']} ok={result.ok} err={result.error_class or '-'} "
                f"ev={result.evidence_id or '-'}"
                + (f" retry={outcome['attempts']}" if outcome["attempts"] else ""),
            ))

        return {
            "results": results,
            "evidence_index": evidence_index,
            "budget": budget,
            "trace": trace,
        }

    return act
