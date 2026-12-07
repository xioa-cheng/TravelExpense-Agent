# -*- coding: utf-8 -*-
"""行对象 ↔ 领域对象映射，DAO 内部使用。"""

from __future__ import annotations

from app.db.session import (
    AttachmentRow,
    CaseRow,
    EventRow,
    HumanDecisionRow,
    PendingIssueRow,
    RagTraceRow,
    ToolTraceRow,
)
from app.models.case import (
    AttachmentRecord,
    CaseRecord,
    EventRecord,
    PendingIssueRecord,
    RagTraceRecord,
    ToolTraceRecord,
)
from app.models.decision import HumanDecisionRecord


def case_to_domain(row: CaseRow) -> CaseRecord:
    return CaseRecord(
        case_id=row.case_id,
        employee_id=row.employee_id,
        trip_task=row.trip_task,
        trip_location=row.trip_location,
        trip_time=row.trip_time,
        estimated_cost_cents=row.estimated_cost_cents,
        tentative_project=row.tentative_project,
        trip_approved=row.trip_approved,
        submitted_materials=list(row.submitted_materials or []),
        precheck_decision=row.precheck_decision,
        project_confirmed=row.project_confirmed,
        project_allocation=dict(row.project_allocation or {}),
        calculated_cents=row.calculated_cents,
        approved_amount_cents=row.approved_amount_cents,
        finance_review_passed=row.finance_review_passed,
        department_approved=row.department_approved,
        current_pending_role=row.current_pending_role,
        approval_timestamp=row.approval_timestamp,
        payment_batch_eligible=row.payment_batch_eligible,
        payment_initiated=row.payment_initiated,
        payment_receipt=row.payment_receipt,
        status=row.status,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


# Service 落库白名单：图输出里允许写回主表的字段
CASE_WRITABLE_FIELDS = {
    "trip_approved", "submitted_materials", "precheck_decision",
    "project_confirmed", "project_allocation", "calculated_cents",
    "approved_amount_cents", "finance_review_passed", "department_approved",
    "current_pending_role", "approval_timestamp", "payment_batch_eligible",
    "payment_initiated", "payment_receipt", "status",
}


def event_to_domain(row: EventRow) -> EventRecord:
    return EventRecord(
        case_id=row.case_id, event_type=row.event_type, actor_role=row.actor_role,
        actor_id=row.actor_id, payload=row.payload or {}, created_at=row.created_at,
    )


def attachment_to_domain(row: AttachmentRow) -> AttachmentRecord:
    return AttachmentRecord(
        attachment_id=row.attachment_id, case_id=row.case_id, expense_type=row.expense_type,
        amount_cents=row.amount_cents, receipt_no=row.receipt_no, description=row.description,
        submitted=row.submitted, file_path=row.file_path,
    )


def pending_issue_to_domain(row: PendingIssueRow) -> PendingIssueRecord:
    return PendingIssueRecord(
        case_id=row.case_id, issue=row.issue, owner_role=row.owner_role, owner_id=row.owner_id,
        gap_basis=row.gap_basis, resolved=row.resolved, created_at=row.created_at,
    )


def human_decision_to_domain(row: HumanDecisionRow) -> HumanDecisionRecord:
    return HumanDecisionRecord(
        case_id=row.case_id, node=row.node, role=row.role, question=row.question,
        decision=row.decision or {}, ai_summary=row.ai_summary or {},
        ask_id=row.ask_id or "", actor_id=row.actor_id or "",
        created_at=row.created_at,
    )


def tool_trace_to_domain(row: ToolTraceRow) -> ToolTraceRecord:
    return ToolTraceRecord(
        case_id=row.case_id, round=row.round, tool_name=row.tool_name,
        args=row.args or {}, result_summary=row.result_summary or {}, created_at=row.created_at,
    )


def rag_trace_to_domain(row: RagTraceRow) -> RagTraceRecord:
    return RagTraceRecord(
        case_id=row.case_id, node=row.node, location=row.location,
        query=row.query or "", doc_types=list(row.doc_types or []),
        hits=list(row.hits or []), basis=row.basis or "", created_at=row.created_at,
    )
