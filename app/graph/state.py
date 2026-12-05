# -*- coding: utf-8 -*-
"""LangGraph 状态契约 ReimbursementState + 人工卡点载荷。

状态字段按语义分开，不设万能 status；ai_* / rag_trace / tool_trace 只读，
不参与任何条件边路由。checkpoint 由 LangGraph checkpointer 自管，以
thread_id = case_id 隔离。
"""

from __future__ import annotations

import operator
from datetime import datetime
from typing import Annotated, Any, TypedDict


def _append(base: list, incoming: list) -> list:
    """列表累加 reducer：节点重放时只在成功提交后写一次。"""
    return (base or []) + (incoming or [])


class ReimbursementState(TypedDict, total=False):
    case_id: str
    # N1
    trip_approved: bool
    # N2
    submitted_materials: tuple[str, ...]
    tentative_project: str | None
    projects: tuple[str, ...]
    # N3 单 Agent
    missing_documents: tuple[str, ...]
    has_duplicate: bool
    over_standard: bool
    free_text_note: str
    ai_precheck_summary: str                                  # 只读
    tool_trace: Annotated[list[dict], _append]                # 只读
    rag_trace: Annotated[list[dict], _append]                 # 只读
    llm_calls: Annotated[list[str], _append]                  # 只读
    precheck_decision: str
    adjust_cents: int | None                                  # N3 人工核减额（分），N5 用它算核定金额
    # N4
    project_confirmed: bool
    project_allocation: dict[str, str]
    # N5
    amount_cents: int
    ai_review_summary: str                                    # 只读
    finance_review_passed: bool
    calculated_cents: int | None
    has_blocking_issue: bool
    pending_issues: list[dict]
    # N6
    approved_amount_cents: int | None
    department_approved: bool
    additional_approved: bool
    approval_timestamp: datetime | None
    # N7
    payment_batch_eligible: bool
    batch_send_time: datetime | None
    # N8
    payment_initiated: bool
    payment_receipt: dict[str, Any] | None
    # 展示用（由节点在可提交点写入）
    status: str
    current_pending_role: str
    trace: Annotated[list[str], _append]


# 人工卡点载荷：interrupt() 的 value，Service 从 __interrupt__/snapshot 读出
NODE_STATUS = {
    "N1": "申报", "N2": "申报", "N3": "核定", "N4": "待项目",
    "N5": "核定", "N6": "待批准", "N8": "已批准待付款",
}


def ask(node: str, kind: str, role: str, question: str, payload: dict | None = None) -> dict:
    """构造一次 interrupt 载荷（供节点调用 langgraph.types.interrupt）。"""
    return {
        "node": node, "kind": kind, "role": role, "question": question,
        "payload": payload or {},
    }
