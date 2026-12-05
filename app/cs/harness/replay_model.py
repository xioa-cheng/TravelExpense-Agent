# -*- coding: utf-8 -*-
"""ReplayModel：按历史 trace 重放模型决策，验证"同一输入必得同一输出"。

这是整套设计的验收开关。回放不出逐字相同的答案，说明循环里藏了隐式随机源
（时间、随机数、未排序集合），线上就不可复现，事故无法复现就等于无法修。

数据源就是 cs.chat_tool_trace —— 不需要另造 trace 文件。
"""

from __future__ import annotations

from collections import defaultdict


class ReplayModel:
    """把一次历史会话的工具调用按轮次重放。

    traces 的每一行至少要有 round_no / tool_name / args。
    `final_answer` 是当时模型给出的最终文本。

    注意它只重放"模型的决定"，工具仍真实执行：
    要验证的是"决策链可复现"，不是"数据库不变"。
    """

    def __init__(self, traces: list[dict], final_answer: str = "") -> None:
        self.by_round: dict[int, list[dict]] = defaultdict(list)
        for t in traces:
            r = int(t.get("round_no") or 0)
            if r <= 0:
                continue
            name = t.get("tool_name") or ""
            if not name or name == "_hint":
                continue
            self.by_round[r].append({"name": name, "arguments": t.get("args") or {}})
        self.rounds = sorted(self.by_round)
        self.final_answer = final_answer
        self.n = 0

    def chat(self, messages: list[dict], *, temperature: float = 0.0) -> str:
        if self.final_answer:
            return self.final_answer
        return "（replay 未提供最终文本）"

    def chat_json(self, messages: list[dict], *, temperature: float = 0.0) -> dict:
        return {"intent": "replay", "confidence": 1.0}

    def chat_with_tools(self, messages: list[dict], tools: list[dict], *,
                        temperature: float = 0.0) -> dict:
        self.n += 1
        idx = self.n - 1
        if idx < len(self.rounds):
            calls = self.by_round[self.rounds[idx]]
            return {
                "content": "",
                "tool_calls": [
                    {"id": f"replay_{idx}_{i}", "name": c["name"], "arguments": c["arguments"]}
                    for i, c in enumerate(calls)
                ],
            }
        return {"content": self.final_answer, "tool_calls": []}
