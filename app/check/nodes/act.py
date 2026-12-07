# -*- coding: utf-8 -*-
"""Act：纯代码执行，模型不介入。

三件事：并发/顺序执行、错误分类、有限重试。

错误分类为什么要分：瞬时错误（超时、锁）重试有意义；参数错误重试毫无意义，
重试只会把预算烧光；单据不可查是终态事实，既不该重试也不该重规划。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Callable

from app.check import gateway
from app.check.nodes._util import note
from app.check.tools import TOOL_REGISTRY, TOOL_SPECS
from app.check.tools._base import ToolContext, ToolResult

_TRANSIENT_HINTS = ("locked", "timeout", "timed out", "unable to open", "connection")


def classify(exc: BaseException) -> str:
    text = str(exc).lower()
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return "TRANSIENT"
    if isinstance(exc, sqlite3.OperationalError) and any(h in text for h in _TRANSIENT_HINTS):
        return "TRANSIENT"
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return "BAD_REQUEST"
    return "PARSE"


def make_act(rag: Any = None) -> Callable[[dict], dict]:
    def act(state: dict) -> dict:
        ctx = ToolContext(
            viewer=gateway.viewer_of(state.get("viewer") or {}),
            run_id=state.get("run_id", ""),
            rag=rag,
        )
        results = dict(state.get("results") or {})
        evidence_index = dict(state.get("evidence_index") or {})
        budget = dict(state.get("budget") or {})
        trace: list[dict] = []

        for task in state.get("plan") or []:
            name = task["tool"]
            spec = TOOL_SPECS.get(name)
            fn = TOOL_REGISTRY.get(name)
            if spec is None or fn is None:
                results[task["task_id"]] = ToolResult(
                    ok=False, summary=f"工具 {name} 不在白名单", error_class="BAD_REQUEST"
                ).as_state()
                continue

            attempts = 0
            while True:
                try:
                    result = fn(ctx, **task.get("args", {}))
                    break
                except Exception as exc:                     # 工具抛错不能冲垮整轮
                    kind = classify(exc)
                    retry_left = int(budget.get("retry_left", 0))
                    if kind == "TRANSIENT" and retry_left > 0:
                        budget["retry_left"] = retry_left - 1
                        attempts += 1
                        trace.append(note("act", "retry", f"{name} {type(exc).__name__}"))
                        continue
                    result = ToolResult(
                        ok=False,
                        summary=f"{name} 执行失败：{type(exc).__name__}",
                        error_class=kind,
                    )
                    break

            results[task["task_id"]] = result.as_state()
            if result.evidence_id:
                evidence_index[result.evidence_id] = {
                    "evidence_id": result.evidence_id,
                    "tool": name,
                    "case_no": str(task.get("args", {}).get("case_no") or ""),
                    "summary": result.summary,
                }

            budget["tool_calls_left"] = max(0, int(budget.get("tool_calls_left", 0)) - 1)
            trace.append(note(
                "act", "tool",
                f"{name} ok={result.ok} err={result.error_class or '-'} ev={result.evidence_id or '-'}"
                + (f" retry={attempts}" if attempts else ""),
            ))

        return {
            "results": results,
            "evidence_index": evidence_index,
            "budget": budget,
            "trace": trace,
        }

    return act
