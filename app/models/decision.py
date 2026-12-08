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


# 节点 → 该节点允许的动作集合。契约写在这里，节点里的 `if action == ...` 只是执行语义。
#
# 为什么必须白名单：节点普遍只判"是不是通过"，非通过一律当拒绝。于是把一个拼错的
# 动作（`reject`、`acpprove`）喂给 N3，会得到 `finance_review_passed=False`，
# 而条件边只认"是否等于 return"，于是单据带着"未通过"继续流向 N4 —— 用错动作
# 把单据推进了流程，且没留任何痕迹。入口拒绝掉比在每条边上补 if 更可靠。
NODE_ACTIONS: dict[str, frozenset[str]] = {
    "N1": frozenset({"approved", "rejected"}),                 # 行程及预计支出
    "N2": frozenset({"submitted"}),                            # 提交材料（无否决语义）
    "N3": frozenset({"pass", "return", "adjust"}),             # 通过 / 退回补件 / 核减
    "N4": frozenset({"confirm", "pending", "rejected"}),       # 承担确认 / 暂不确认
    "N5": frozenset({"pass", "ready", "blocked"}),             # 金额核对 / 未决事项阻塞
    "N6": frozenset({"approved", "rejected"}),                 # 正式批准（含 >5000 追加）
    "N8": frozenset({"paid", "rejected"}),                     # 付款归档
}


def allowed_actions(node: str) -> frozenset[str]:
    """未知节点返回空集合：宁可拒绝，也不放行一个没人定义过语义的动作。"""
    return NODE_ACTIONS.get(node, frozenset())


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
