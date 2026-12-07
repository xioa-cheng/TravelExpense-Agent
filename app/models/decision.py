# -*- coding: utf-8 -*-
"""人工决定契约：FastAPI DTO + 落库领域对象 + Service 注入图的决定对象。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class DecisionRequest(BaseModel):
    node: str = Field(..., description="N1/N3/N4/N5/N6/N8")
    role: str = Field(..., description="决策人岗位")
    action: str = Field(..., description="approved/pass/return/adjust/confirm/paid ...")
    fields: dict[str, Any] = Field(default_factory=dict, description="at / amount_cents / receipt 等")
    note: str = ""


@dataclass
class HumanDecisionRecord:
    case_id: str
    node: str
    role: str
    question: str
    decision: dict[str, Any] = field(default_factory=dict)
    ai_summary: dict[str, Any] = field(default_factory=dict)
    ask_id: str = ""          # 提问票据：同一次提问的幂等键
    actor_id: str = ""        # 真实操作人工号（来自请求头，不是请求体）
    created_at: datetime | None = None


@dataclass
class HumanDecision:
    """Service 注入图的决定对象：对应 LangGraph Command(resume=...) 的载荷。"""
    action: str
    fields: dict[str, Any] = field(default_factory=dict)
    note: str = ""
