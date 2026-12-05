# -*- coding: utf-8 -*-
"""TraceSink：一条事件流，可离线逐字回放。

为什么自己写而不直接用 LangSmith：回放需要的是**输入与输出的完整对应**
（同一组 messages 与 tools 必然得到同一个 tool_calls），LangSmith 给的是观测，
不是可重放的数据源。两者的用途不同，不冲突。
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class TraceEvent:
    kind: str                      # route / model / tool / gate / finish / degrade
    round_no: int = 0
    payload: dict[str, Any] = field(default_factory=dict)
    ms: int = 0
    ts: str = ""


class TraceSink:
    """收集事件；关键事件同时写入 cs.chat_tool_trace（由 service 层决定落不落库）。

    刻意不做的事：不在这里写数据库。落库依赖 dao，而 harness 不允许知道 dao 的存在。
    """

    def __init__(self) -> None:
        self.events: list[TraceEvent] = []
        self._t0 = time.perf_counter()

    def emit(self, kind: str, round_no: int = 0, **payload: Any) -> TraceEvent:
        ev = TraceEvent(kind=kind, round_no=round_no, payload=payload,
                        ms=int((time.perf_counter() - self._t0) * 1000))
        self.events.append(ev)
        return ev

    def tool(self, round_no: int, name: str, ok: bool, ms: int, reason: str = "", args: dict | None = None):
        return self.emit("tool", round_no, tool=name, ok=ok, tool_ms=ms, reason=reason, args=args or {})

    def model(self, round_no: int, tool_calls: list[dict], content_len: int = 0):
        return self.emit("model", round_no,
                         tools=[c.get("name") for c in tool_calls], content_len=content_len)

    def finish(self, status: str, reason: str = "") -> TraceEvent:
        return self.emit("finish", status=status, reason=reason)

    def degrade(self, reason: str) -> TraceEvent:
        return self.emit("degrade", reason=reason)

    def to_list(self) -> list[dict]:
        return [asdict(e) for e in self.events]

    def summary(self) -> str:
        """一行摘要，便于自测输出与日志。"""
        parts = [f"{e.kind}" for e in self.events]
        return " → ".join(parts)
