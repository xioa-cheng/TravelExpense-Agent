# -*- coding: utf-8 -*-
"""报销单领域对象与请求/响应契约（领域对象按表拆，DTO 给 FastAPI）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# 请求 DTO（FastAPI → Service，只传 DTO，不传 ORM 实体）
# ---------------------------------------------------------------------------
class SubmitRequest(BaseModel):
    case_id: str | None = Field(default=None, description="不传则自动生成")
    employee_id: str
    trip_task: str
    trip_location: str
    trip_time: str
    estimated_cost_cents: int
    amount_cents: int
    projects: list[str] = Field(default_factory=lambda: ["P101"])
    submitted_materials: list[str] = Field(default_factory=list)
    missing_documents: list[str] = Field(default_factory=list)
    has_duplicate: bool = False
    over_standard: bool = False
    free_text_note: str = ""


class PendingView(BaseModel):
    """一个待答问题：谁答、答什么、以及作答时要看的东西。

    `payload` 必须带出来。它装着 `ai_precheck_summary`（N3 的 AI 判定摘要）、
    `pending_issues`（未决事项）、`amount_cents` / `adjust_cents`（金额口径）、
    项目、承办人——审核屏要展示的全部依据都在这里。之前只回 node/role/question，
    前端只能显示一句"缺件退回 / 超标核减？"却看不到判定的依据，
    等于把最该讲清楚的那部分藏在了服务端。
    """

    node: str
    role: str
    question: str
    payload: dict[str, Any] = Field(default_factory=dict)


class CaseResponse(BaseModel):
    case_id: str
    status: str                       # 申报/核定/待项目/待批准/已批准待付款/已付款/暂停
    pending: PendingView | None = None
    current_pending_role: str = ""
    calculated_cents: int | None = None
    approved_amount_cents: int | None = None
    approval_timestamp: str = ""      # 本地时区 ISO（+08:00），库内存 UTC
    # 数据范围判定要用的三个字段：没有它们，路由层无法在不重查库的前提下判越权
    employee_id: str = ""
    tentative_project: str = ""
    project_allocation: dict[str, str] = Field(default_factory=dict)
    result: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# 领域对象（DAO → Service）
# ---------------------------------------------------------------------------
@dataclass
class CaseRecord:
    case_id: str
    employee_id: str = ""
    trip_task: str = ""
    trip_location: str = ""
    trip_time: str = ""
    estimated_cost_cents: int = 0
    tentative_project: str | None = None
    trip_approved: bool = False
    submitted_materials: list[str] = field(default_factory=list)
    precheck_decision: str = ""
    project_confirmed: bool = False
    project_allocation: dict[str, str] = field(default_factory=dict)
    calculated_cents: int | None = None
    approved_amount_cents: int | None = None
    finance_review_passed: bool = False
    department_approved: bool = False
    current_pending_role: str = ""
    approval_timestamp: datetime | None = None
    payment_batch_eligible: bool = False
    payment_initiated: bool = False
    payment_receipt: dict[str, Any] | None = None
    status: str = "申报"
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass
class EventRecord:
    case_id: str
    event_type: str
    actor_role: str
    actor_id: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None


@dataclass
class PendingIssueRecord:
    case_id: str
    issue: str
    owner_role: str
    owner_id: str | None = None
    gap_basis: str | None = None
    resolved: bool = False
    created_at: datetime | None = None


@dataclass
class ToolTraceRecord:
    case_id: str
    round: int
    tool_name: str
    args: dict[str, Any] = field(default_factory=dict)
    result_summary: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None


@dataclass
class RagTraceRecord:
    """一次 RAG 检索的自包含留痕：命中条款全文 + 生成的解释。"""
    case_id: str
    node: str = ""
    location: str = ""
    query: str = ""
    doc_types: list[str] = field(default_factory=list)
    hits: list[dict[str, Any]] = field(default_factory=list)
    basis: str = ""
    created_at: datetime | None = None
