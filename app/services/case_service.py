# -*- coding: utf-8 -*-
"""CaseService：建单 + 启动图（graph.invoke），组装图输入、落图输出。

不写 SQL、不判断流程分支、不写节点逻辑；事务边界在 Service。
thread_id = case_id，checkpointer 由 LangGraph 自管。
"""

from __future__ import annotations

from langgraph.graph.state import CompiledStateGraph

from app.dao.case_dao import SqlCaseDAO
from app.dao.event_dao import SqlEventDAO
from app.dao.interfaces import CaseDAO, EventDAO
from app.db.session import session_scope
from app.models.case import CaseRecord, CaseResponse, EventRecord, PendingView, SubmitRequest
from app.graph.state import NODE_STATUS


class CaseService:
    def __init__(
        self,
        graph: CompiledStateGraph,
        case_dao: type[CaseDAO] = SqlCaseDAO,
        event_dao: type[EventDAO] = SqlEventDAO,
    ):
        self.graph = graph
        self.CaseDAO = case_dao
        self.EventDAO = event_dao

    @staticmethod
    def config(case_id: str) -> dict:
        return {"configurable": {"thread_id": case_id}}

    def submit(self, req: SubmitRequest) -> CaseResponse:
        """建单 → 组装图输入 → invoke → 落库 → 返回 pending/结果。"""
        case_id = req.case_id if hasattr(req, "case_id") and req.case_id else self._next_id()
        case = CaseRecord(
            case_id=case_id,
            employee_id=req.employee_id,
            trip_task=req.trip_task,
            trip_location=req.trip_location,
            trip_time=req.trip_time,
            estimated_cost_cents=req.estimated_cost_cents,
            submitted_materials=req.submitted_materials,
            status="申报",
        )

        # 组装图输入（Service 读 DAO/请求 → 领域对象，不把 ORM 实体传给图）
        initial_state = {
            "case_id": case_id,
            "submitted_materials": tuple(req.submitted_materials),
            "projects": tuple(req.projects),
            "missing_documents": tuple(req.missing_documents),
            "has_duplicate": req.has_duplicate,
            "over_standard": req.over_standard,
            "free_text_note": req.free_text_note,
            "amount_cents": req.amount_cents,
            "trace": ["START"],
        }

        # ① 先建单落库 → ② 再启动图（不碰 DB、不持事务）→ ③ 写图输出
        with session_scope() as session:
            case_dao = self.CaseDAO(session)
            event_dao = self.EventDAO(session)
            case_dao.create(case)
            event_dao.append(EventRecord(
                case_id=case_id, event_type="CASE_CREATED", actor_role="员工",
                payload={"estimated_cost_cents": req.estimated_cost_cents},
            ))

        result = self.graph.invoke(initial_state, self.config(case_id))
        self._persist(case_id, result)
        return self._response(case_id, result)

    def get(self, case_id: str) -> CaseResponse | None:
        with session_scope() as session:
            case = self.CaseDAO(session).get(case_id)
            if case is None:
                return None
            return CaseResponse(
                case_id=case.case_id, status=case.status,
                current_pending_role=case.current_pending_role,
                calculated_cents=case.calculated_cents,
                approved_amount_cents=case.approved_amount_cents,
            )

    def _persist(self, case_id: str, result: dict) -> None:
        """把图输出写回 DAO（Service 落库，图不碰 DB）。"""
        with session_scope() as session:
            self.CaseDAO(session).update_status(case_id, **self.case_fields(result))

    @staticmethod
    def case_fields(result: dict) -> dict:
        """图输出 → 主表可写字段（CaseService 与 DecisionService 共用）。

        interrupt 卡点时，被中断节点的 return 尚未执行，state 里的 status /
        current_pending_role 仍停在上一个节点。这里按 pending 节点映射纠正，
        保证"提交决定返回的状态"与"查单看到的状态"是同一个。
        """
        pending = CaseService.pending_from_result(result)
        fields = {
            "trip_approved": result.get("trip_approved", False),
            "submitted_materials": list(result.get("submitted_materials", ())),
            "precheck_decision": result.get("precheck_decision", ""),
            "project_confirmed": result.get("project_confirmed", False),
            "project_allocation": result.get("project_allocation", {}),
            "calculated_cents": result.get("calculated_cents"),
            "approved_amount_cents": result.get("approved_amount_cents"),
            "finance_review_passed": result.get("finance_review_passed", False),
            "department_approved": result.get("department_approved", False),
            "current_pending_role": result.get("current_pending_role", ""),
            "approval_timestamp": result.get("approval_timestamp"),
            "payment_batch_eligible": result.get("payment_batch_eligible", False),
            "payment_initiated": result.get("payment_initiated", False),
            "payment_receipt": result.get("payment_receipt"),
            "status": result.get("status", "申报"),
        }
        if pending:
            fields["status"] = NODE_STATUS.get(pending.node, fields["status"])
            fields["current_pending_role"] = pending.role
        return fields

    @staticmethod
    def pending_from_result(result: dict) -> PendingView | None:
        """从 __interrupt__ 载荷读出 pending（AI 摘要只在载荷里，不落业务表）。"""
        interrupts = result.get("__interrupt__") or []
        if not interrupts:
            return None
        value = interrupts[0].value
        return PendingView(node=value["node"], role=value["role"], question=value["question"])

    @classmethod
    def _response(cls, case_id: str, result: dict) -> CaseResponse:
        pending = cls.pending_from_result(result)
        status = NODE_STATUS.get(pending.node, result.get("status", "申报")) if pending else result.get("status", "申报")
        current_role = pending.role if pending else result.get("current_pending_role", "")
        return CaseResponse(
            case_id=case_id, status=status, pending=pending,
            current_pending_role=current_role,
            calculated_cents=result.get("calculated_cents"),
            approved_amount_cents=result.get("approved_amount_cents"),
            result={"trace": result.get("trace", []), "status": status}
            if not pending and status in ("已付款", "已批准待付款", "暂停") else None,
        )

    def _next_id(self) -> str:
        with session_scope() as session:
            rows = self.CaseDAO(session).all_ids()
        nums = [int(r[1:]) for r in rows if r.startswith("C") and r[1:].isdigit()]
        return f"C{max(nums) + 1 if nums else 1:03d}"
