# -*- coding: utf-8 -*-
"""节点公用小函数：预算扣减与 trace 条目。"""

from __future__ import annotations


def take_llm(budget: dict) -> tuple[dict, bool]:
    """每次调用模型前先扣预算；归零后节点必须能走纯代码路径。"""
    left = int(budget.get("llm_left", 0))
    if left <= 0:
        return budget, False
    return {**budget, "llm_left": left - 1}, True


def note(node: str, action: str, detail: str = "") -> dict:
    return {"node": node, "action": action, "detail": detail}
