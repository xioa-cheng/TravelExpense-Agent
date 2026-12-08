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


class CaseListItem(BaseModel):
    """列表项：只放列表页要显示的字段。

    刻意不回 `result` 全量图状态——列表页 20 条单据各带一份图状态，
    响应会大一两个数量级，而页面一个字都不会用到。
    """

    case_id: str
    status: str
    trip_task: str = ""
    trip_location: str = ""
    trip_time: str = ""
    employee_id: str = ""
    # 承担项目：列表页要按它显示「这张单归哪个项目」，详情页早就有这一列。
    # 列表不返回的话，P2/P3 的项目列只能是横杠——那是唯一一列「看得见是空的」。
    tentative_project: str = ""
    estimated_cost_cents: int = 0
    calculated_cents: int | None = None
    approved_amount_cents: int | None = None
    current_pending_role: str = ""
    updated_at: str = ""


class CaseListResponse(BaseModel):
    items: list[CaseListItem] = Field(default_factory=list)
    total_returned: int = 0


class TodoItem(CaseListItem):
    """待办项：`pending` 是必填，前端要靠它渲染作答按钮。

    这是它与 CaseListItem 的唯一实质差别——也是「待办」接口必须存在的理由：
    `current_pending_role` 只说"该谁审"，说不出"审什么"。
    """

    pending: PendingView
    waiting_since: str = ""


class TodoResponse(BaseModel):
    role: str = ""
    items: list[TodoItem] = Field(default_factory=list)
    total_returned: int = 0


class EventItem(BaseModel):
    event_type: str
    actor_role: str = ""
    actor_id: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""


class ToolTraceItem(BaseModel):
    round: int = 0
    tool_name: str = ""
    args: dict[str, Any] = Field(default_factory=dict)
    result_summary: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""


class RagHitItem(BaseModel):
    """命中条款：指针 + 分数 + 一段预览。

    `score` 是 rerank 之后的融合分，界面拿它表达"这条有多贴题"。
    2026-12 之前这四条 metadata 落库时丢了 chunk_id 与 score，只剩条款号和正文；
    补回来是为了让界面能展示"命中哪条、多可信"，而不是又要多查一次索引。
    """

    chunk_id: str = ""
    clause_no: str = ""
    doc_title: str = ""
    doc_type: str = ""
    score: float = 0.0
    preview: str = ""


class RagTraceItem(BaseModel):
    node: str = ""
    location: str = ""
    query: str = ""
    doc_types: list[str] = Field(default_factory=list)
    hits: list[RagHitItem] = Field(default_factory=list)
    basis: str = ""
    created_at: str = ""


class TracesResponse(BaseModel):
    tool_traces: list[ToolTraceItem] = Field(default_factory=list)
    rag_traces: list[RagTraceItem] = Field(default_factory=list)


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
    # 详情页事实条要显示的内容。列表项早就带着它们，详情反而没有——
    # 于是从列表点进详情时，界面会因为"拿不到事由和估算金额"而退化，
    # 超标角标也算不出来（它要拿估算金额和住宿标准比）。
    trip_task: str = ""
    trip_location: str = ""
    trip_time: str = ""
    estimated_cost_cents: int = 0
    updated_at: str = ""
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
