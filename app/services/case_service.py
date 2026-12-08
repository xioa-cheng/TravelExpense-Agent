# -*- coding: utf-8 -*-
"""CaseService：建单 + 启动图（graph.ainvoke），组装图输入、落图输出。

不写 SQL、不判断流程分支、不写节点逻辑；事务边界在 Service。
thread_id = case_id，checkpointer 由 LangGraph 自管。

异步约定：对外方法 async，图用 `ainvoke`；需要读写的 DB 片段写成同步
`_xxx` 私有方法，整体通过 `db_call` 丢到线程里跑（session 与线程绑定）。
读代码时可以按「await 的部分是等待，下划线部分是事务」这条线来读。

建单幂等三层：
① 先查（客户端指定单号且已存在 → 409，给友好提示）
② 唯一约束（并发下真正兜底的那道门）
③ 撞号重取（自动取号连续冲突时换下一个号，重试 3 次）
"""

from __future__ import annotations

from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.exc import IntegrityError

from app.dao.case_dao import SqlCaseDAO
from app.dao.event_dao import SqlEventDAO
from app.dao.interfaces import CaseDAO, EventDAO
from app.db.session import db_call, session_scope
from app.errors import DuplicateCase, IdAllocationFailed
from app.graph.state import NODE_STATUS
from app.models.case import CaseRecord, CaseResponse, EventRecord, PendingView, SubmitRequest
from app.models.scope import Viewer
from app.observability import MAIN, agent_context, graph_config
from app.timeutil import iso_local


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
    def config(case_id: str, *, actor: Viewer | None = None, action: str = "submit") -> dict:
        """图调用的 config：checkpoint 键 + trace 身份一次给全。

        只给 thread_id 时，LangSmith 里每条 run 都叫「LangGraph」——有追踪但不可用，
        排查只能按时间戳一张张点开。这里把单号做成 run_name 前缀、把员工与动作放进
        metadata，界面上就能按 case_id 搜单、按 employee 聚合、按动作筛选。
        """
        return graph_config(
            case_id,
            run_name=f"case.{action}:{case_id}",
            tags=("mainchain", action),
            metadata={
                "case_id": case_id,
                "action": action,
                "employee_id": getattr(actor, "employee_id", ""),
                "role": getattr(actor, "role", ""),
            },
        )

    async def submit(self, req: SubmitRequest, actor: Viewer) -> CaseResponse:
        """建单 → 组装图输入 → ainvoke → 落库 → 返回 pending/结果。"""
        if req.case_id and await db_call(self._exists, req.case_id):
            raise DuplicateCase(f"单据 {req.case_id} 已存在", case_id=req.case_id)

        case_id = await db_call(self._create_case, req, actor)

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

        # 模型等待期（N3 最多 4 轮 + N5 一次）在这里让出事件循环：
        # 同一个 worker 上可以同时挂多笔建单，不会被一笔的模型调用卡住。
        # agent_context(main)：本 run 树（图 → 节点 → 工具 → RAG → 模型）全报给
        # 主链路的 key 与 project。identity 同时用于建业务根 run——LangGraph 的
        # 图 run 会挂到它下面，否则节点/检索/模型各建一条 trace，界面上是散的。
        config = self.config(case_id, actor=actor)
        with agent_context(MAIN, identity=config):
            result = await self.graph.ainvoke(initial_state, config)
        await db_call(self._persist, case_id, result)
        return self._response(case_id, result)

    async def get(self, case_id: str) -> CaseResponse | None:
        return await db_call(self._get, case_id)

    def _get(self, case_id: str) -> CaseResponse | None:
        with session_scope() as session:
            case = self.CaseDAO(session).get(case_id)
            if case is None:
                return None
            return CaseResponse(
                case_id=case.case_id, status=case.status,
                current_pending_role=case.current_pending_role,
                calculated_cents=case.calculated_cents,
                approved_amount_cents=case.approved_amount_cents,
                approval_timestamp=iso_local(case.approval_timestamp),
                employee_id=case.employee_id,
                tentative_project=case.tentative_project or "",
                project_allocation=dict(case.project_allocation or {}),
            )

    # ------------------------------------------------------------------
    # 内部（同步事务片段，统一由 db_call 放进线程执行）
    # ------------------------------------------------------------------
    def _exists(self, case_id: str) -> bool:
        with session_scope() as session:
            return self.CaseDAO(session).get(case_id) is not None

    def _create_case(self, req: SubmitRequest, actor: Viewer) -> str:
        """建单落库；自动取号撞主键时换号重试，客户端指定单号撞了就是 409。"""
        for _ in range(3):
            case_id = req.case_id or self._next_id()
            case = CaseRecord(
                case_id=case_id,
                employee_id=req.employee_id or actor.employee_id,
                trip_task=req.trip_task,
                trip_location=req.trip_location,
                trip_time=req.trip_time,
                estimated_cost_cents=req.estimated_cost_cents,
                # 员工提单时选的项目就是「暂定项目」的初判，N4 之后会被确认结果覆盖。
                # 不落这一列的话，项目负责人的数据范围（tentative_project in projects）
                # 永远匹配不到刚建的单——他的列表和待办箱会一直是空的，
                # 而他又恰好是 N1 之后第一批要审的人。
                tentative_project=(req.projects[0] if req.projects else None),
                submitted_materials=req.submitted_materials,
                status="申报",
            )
            try:
                with session_scope() as session:
                    self.CaseDAO(session).create(case)
                    self.EventDAO(session).append(EventRecord(
                        case_id=case_id, event_type="CASE_CREATED", actor_role="员工",
                        actor_id=actor.employee_id,
                        payload={"estimated_cost_cents": req.estimated_cost_cents},
                    ))
                return case_id
            except IntegrityError:
                if req.case_id:
                    raise DuplicateCase(f"单据 {req.case_id} 已存在", case_id=req.case_id) from None
        raise IdAllocationFailed("自动取号连续冲突，请稍后重试")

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
        return PendingView(
            node=value["node"], role=value["role"], question=value["question"],
            payload=dict(value.get("payload") or {}),
        )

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
            approval_timestamp=iso_local(result.get("approval_timestamp")),
            result={"trace": result.get("trace", []), "status": status}
            if not pending and status in ("已付款", "已批准待付款", "暂停") else None,
        )

    def _next_id(self) -> str:
        with session_scope() as session:
            rows = self.CaseDAO(session).all_ids()
        nums = [int(r[1:]) for r in rows if r.startswith("C") and r[1:].isdigit()]
        return f"C{max(nums) + 1 if nums else 1:03d}"
