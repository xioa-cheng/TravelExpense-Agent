# -*- coding: utf-8 -*-
"""客服会话状态：一个 dataclass + 一个字段所有权契约。

为什么不用类型化字典：字段所有权需要能在运行时校验。内核最容易出问题的
不是逻辑，而是"谁都能写 state"——写错了没人报错，只在某天变成一句胡说。

`_FIELD_OWNER` 在 CS_STRICT_STATE=1 时生效（只在测试环境开）：写非本人字段直接抛错。
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any

from app.models.scope import Viewer


class Stage(str, Enum):
    """会话阶段的全部取值。别再加状态——加一个就会多一条没人测的分支。"""

    INTAKE = "INTAKE"        # 刚收到消息
    ROUTED = "ROUTED"        # 已分域，准备进域循环
    CLARIFY = "CLARIFY"      # 等用户澄清（pending_action 已写入）
    ANSWERED = "ANSWERED"    # 已给出答案
    ESCALATED = "ESCALATED"  # 已转人工 / 已建单
    DEGRADED = "DEGRADED"    # 降级作答（模型或工具不可用）


class PendingActionKind(str, Enum):
    CLARIFY_CASE = "clarify_case"              # 用户有多张在途单，问是哪一张
    CONFIRM_CREATE_TICKET = "confirm_create_ticket"
    CONFIRM_ESCALATE = "confirm_escalate"


@dataclass
class PendingAction:
    """等用户确认的那一步。这是 LangGraph interrupt 的一行等价物。

    跨请求存活：用户回"确认"，服务端先看这个字段是否被命中；
    命中就续跑，未命中就丢弃重走。一行 JSON 代替一整套图状态机，
    因为客服的卡点永远只有"等一句确认"，没有"等三天回填表单"。
    """

    kind: str
    payload: dict[str, Any] = field(default_factory=dict)
    asked_at: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(raw: dict | None) -> "PendingAction | None":
        if not raw or not isinstance(raw, dict) or not raw.get("kind"):
            return None
        return PendingAction(
            kind=str(raw["kind"]),
            payload=dict(raw.get("payload") or {}),
            asked_at=str(raw.get("asked_at") or ""),
        )


@dataclass
class CSState:
    """一次请求的全部运行态。**不落库**：真相在库里，这个对象随时可重建。"""

    session_id: str
    viewer: Viewer
    query: str = ""
    normalized: str = ""
    entities: dict[str, list[str]] = field(default_factory=dict)
    intent: str = ""
    intent_confidence: float = 0.0
    stage: Stage = Stage.INTAKE

    # 工作记忆：装配后的消息窗口、本轮证据、域循环结果
    messages: list[dict] = field(default_factory=list)
    evidence: list[dict] = field(default_factory=list)
    domain_result: dict | None = None

    # 收口产物
    answer: str = ""
    clauses: list[str] = field(default_factory=list)
    suggestions: list[dict] = field(default_factory=list)
    ticket_no: str = ""
    degrade: str = ""

    # 上下文工程用
    summary: str = ""
    pending_action: PendingAction | None = None
    rounds: int = 0
    trace_id: str = ""

    def to_public(self) -> dict:
        """给前端的视图。刻意不暴露 messages / evidence 原文。"""
        return {
            "session_id": self.session_id,
            "stage": self.stage.value,
            "intent": self.intent,
            "answer": self.answer,
            "clauses": self.clauses,
            "suggestions": self.suggestions,
            "ticket_no": self.ticket_no,
            "degrade": self.degrade,
            "trace_id": self.trace_id,
        }


# ---------------------------------------------------------------------------
# 字段所有权契约
# ---------------------------------------------------------------------------
_FIELD_OWNER: dict[str, str] = {
    "normalized": "intake",
    "entities": "intake",
    "intent": "route_compute",
    "intent_confidence": "route_compute",
    "stage": "route_compute",
    "messages": "context",
    "evidence": "domain_loop",
    "domain_result": "domain_loop",
    "rounds": "domain_loop",
    "ticket_no": "domain_loop",
    "answer": "synthesize",
    "clauses": "synthesize",
    "suggestions": "synthesize",
    "degrade": "loop",
    "pending_action": "route_confirm",
    "summary": "persist",
}

STRICT = os.getenv("CS_STRICT_STATE", "0") == "1"


class StateOwnershipError(RuntimeError):
    """越权写 state 字段。只在 CS_STRICT_STATE=1 时抛出。"""


def set_field(state: CSState, name: str, value: Any, *, by: str) -> None:
    """受控写入。`by` 是写入者名字，必须与 `_FIELD_OWNER` 一致。"""
    owner = _FIELD_OWNER.get(name)
    if owner and owner != by and STRICT:
        raise StateOwnershipError(f"字段 {name} 的写者是 {owner}，{by} 不能写")
    setattr(state, name, value)


def owner_of(name: str) -> str:
    return _FIELD_OWNER.get(name, "")


def now_iso() -> str:
    return datetime.utcnow().isoformat(timespec="seconds")
