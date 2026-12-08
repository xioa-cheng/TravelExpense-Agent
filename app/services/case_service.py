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

import asyncio
import time

from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.exc import IntegrityError

from app.dao.case_dao import SqlCaseDAO
from app.dao.event_dao import SqlEventDAO
from app.dao.interfaces import CaseDAO, EventDAO, RagTraceDAO, ToolTraceDAO
from app.dao.rag_trace_dao import SqlRagTraceDAO
from app.dao.tool_trace_dao import SqlToolTraceDAO
from app.db.session import db_call, session_scope
from app.errors import DuplicateCase, IdAllocationFailed
from app.graph.state import NODE_STATUS
from app.models.case import (
    CaseListItem,
    CaseListResponse,
    CaseRecord,
    CaseResponse,
    EventItem,
    EventRecord,
    PendingView,
    RagHitItem,
    RagTraceItem,
    SubmitRequest,
    TodoItem,
    TodoResponse,
    ToolTraceItem,
    TracesResponse,
)
from app.models.scope import CaseScope, Viewer, scope_for
from app.observability import MAIN, agent_context, graph_config
from app.timeutil import iso_local


class CaseService:
    def __init__(
        self,
        graph: CompiledStateGraph,
        case_dao: type[CaseDAO] = SqlCaseDAO,
        event_dao: type[EventDAO] = SqlEventDAO,
        tool_trace_dao: type[ToolTraceDAO] = SqlToolTraceDAO,
        rag_trace_dao: type[RagTraceDAO] = SqlRagTraceDAO,
    ):
        self.graph = graph
        self.CaseDAO = case_dao
        self.EventDAO = event_dao
        self.ToolTraceDAO = tool_trace_dao
        self.RagTraceDAO = rag_trace_dao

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
                # 详情页事实条要的五个字段：列表项有、详情没有的话，
                # 从列表点进来就会缺「事由 / 行程 / 估算金额」，超标角标也算不出来
                trip_task=case.trip_task,
                trip_location=case.trip_location,
                trip_time=case.trip_time,
                estimated_cost_cents=case.estimated_cost_cents,
                updated_at=iso_local(case.updated_at),
            )

    # ------------------------------------------------------------------
    # 读侧：列表 / 待办 / 时间线 / 判定证据（给前端用，不改变单据状态）
    # ------------------------------------------------------------------
    async def list_cases(
        self, actor: Viewer, *, status: str | None = None, limit: int = 50
    ) -> CaseListResponse:
        """按身份数据范围列单。范围为空时返回空列表，不报错也不放开。"""
        scope = scope_for(actor)
        rows = await db_call(self._list_records, scope, status, limit)
        items = [self._to_item(r) for r in rows]
        return CaseListResponse(items=items, total_returned=len(items))

    async def todos(self, actor: Viewer, *, limit: int = 20) -> TodoResponse:
        """当前身份的待办：先按角色列粗筛，再取图里的真实 pending 二次确认。

        为什么不能只靠 `current_pending_role`：那一列在 interrupt 卡点时会写，
        但图跑完时不一定被清干净（节点 return 已经执行、status 已改，角色列可能
        还留着上一手的值）。只看列会把"早就审完的单"塞进待办箱，点进去却无题可答。
        所以这里必须回图里确认 interrupt 真的还在。

        另外，多个角色可能同时挂着（并行分支），只按 `pending.role` 与本人角色
        完全相等来筛——宁可漏，不可错：把别人的单摆到我的待办里，会诱导越权作答。
        """
        scope = scope_for(actor)
        # 多取一些：角色列是粗筛，之后还要按"图里真有 interrupt"再过滤
        rows = await db_call(self._list_records, scope, None, max(limit * 4, 80))
        mine = [r for r in rows if r.current_pending_role == actor.role][:limit]
        # 并发取 state：一次待办页最多 20 张，串行读 sqlite 会明显拖慢首屏
        pendings = await asyncio.gather(*(self.pending_of(r.case_id) for r in mine))
        items = [
            TodoItem(
                **self._to_item(rec).model_dump(),
                pending=pending,
                waiting_since=iso_local(rec.updated_at),
            )
            for rec, pending in zip(mine, pendings)
            if pending is not None
        ]
        return TodoResponse(role=actor.role, items=items, total_returned=len(items))

    async def pending_of(self, case_id: str) -> PendingView | None:
        """从 checkpoint 读当前待答问题。

        在此之前 `GET /cases/{id}` 恒返回 `pending=None`：pending 只存在于图的
        interrupt 载荷里，不落业务表，读单接口拿不到。结果是审批人必须先猜
        `node` 才能作答，而 `decide()` 会严格校验 node——前端根本没法起步。

        注意走 `graph.aget_state`，不能塞进 `db_call`：那是同步线程池，在里面
        await 图状态会把线程占住等自己，直接死锁。
        """
        try:
            snapshot = await self.graph.aget_state(self.config(case_id))
        except Exception:                       # noqa: BLE001
            # 读不到待答问题不该让查单失败：前端按"暂无可作答项"处理即可
            return None
        return self.pending_from_state(snapshot)

    @staticmethod
    def pending_from_state(snapshot) -> PendingView | None:
        """与 `pending_from_result` 同构，区别是数据源：这个是 aget_state 的快照。"""
        for task in getattr(snapshot, "tasks", None) or ():
            for intr in getattr(task, "interrupts", None) or ():
                value = getattr(intr, "value", None)
                if isinstance(value, dict) and value.get("node"):
                    return PendingView(
                        node=str(value["node"]),
                        role=str(value.get("role", "")),
                        question=str(value.get("question", "")),
                        payload=dict(value.get("payload") or {}),
                    )
        return None

    async def events(self, case_id: str) -> list[EventItem]:
        """审批时间线。事件表是 append-only 的，按写入顺序即为发生顺序。"""
        rows = await db_call(self._events, case_id)
        return [
            EventItem(
                event_type=r.event_type,
                actor_role=r.actor_role,
                actor_id=r.actor_id,
                payload=dict(r.payload or {}),
                created_at=iso_local(r.created_at),
            )
            for r in rows
        ]

    async def traces(self, case_id: str) -> TracesResponse:
        """N3/N5 的工具轨迹与 RAG 证据——前端"AI 凭什么这么判"的全部素材。"""
        tools, rags = await db_call(self._traces, case_id)
        return TracesResponse(
            tool_traces=[
                ToolTraceItem(
                    round=t.round,
                    tool_name=t.tool_name,
                    args=dict(t.args or {}),
                    result_summary=dict(t.result_summary or {}),
                    created_at=iso_local(t.created_at),
                )
                for t in tools
            ],
            rag_traces=[
                RagTraceItem(
                    node=r.node,
                    location=r.location,
                    query=r.query,
                    doc_types=list(r.doc_types or []),
                    hits=[self._hit(h) for h in (r.hits or [])],
                    basis=r.basis,
                    created_at=iso_local(r.created_at),
                )
                for r in rags
            ],
        )

    @staticmethod
    def _hit(raw: dict) -> RagHitItem:
        """命中条款只回前 160 字预览。

        落库的 `hits` 每项是条款全文。整段回给前端，一页单据可能带几千字制度原文，
        而界面上要的只是"命中哪条、多可信、长什么样"。全文仍在库里。
        """
        return RagHitItem(
            chunk_id=str(raw.get("chunk_id", "")),
            clause_no=str(raw.get("clause_no", "")),
            doc_title=str(raw.get("doc_title", "")),
            doc_type=str(raw.get("doc_type", "")),
            score=float(raw.get("score") or 0.0),
            preview=str(raw.get("content", ""))[:160],
        )

    def _list_records(
        self, scope: CaseScope, status: str | None, limit: int
    ) -> list[CaseRecord]:
        with session_scope() as session:
            return self.CaseDAO(session).list(scope, status=status, limit=limit)

    def _events(self, case_id: str) -> list[EventRecord]:
        with session_scope() as session:
            return self.EventDAO(session).list_by_case(case_id)

    def _traces(self, case_id: str):
        with session_scope() as session:
            return (
                self.ToolTraceDAO(session).list_by_case(case_id),
                self.RagTraceDAO(session).list_by_case(case_id),
            )

    @staticmethod
    def _to_item(rec: CaseRecord) -> CaseListItem:
        return CaseListItem(
            case_id=rec.case_id,
            status=rec.status,
            trip_task=rec.trip_task,
            trip_location=rec.trip_location,
            trip_time=rec.trip_time,
            employee_id=rec.employee_id,
            tentative_project=rec.tentative_project or "",
            estimated_cost_cents=rec.estimated_cost_cents,
            calculated_cents=rec.calculated_cents,
            approved_amount_cents=rec.approved_amount_cents,
            current_pending_role=rec.current_pending_role,
            updated_at=iso_local(rec.updated_at),
        )

    # ------------------------------------------------------------------
    # 内部（同步事务片段，统一由 db_call 放进线程执行）
    # ------------------------------------------------------------------
    def _exists(self, case_id: str) -> bool:
        with session_scope() as session:
            return self.CaseDAO(session).get(case_id) is not None

    def _create_case(self, req: SubmitRequest, actor: Viewer) -> str:
        """建单落库；自动取号撞主键时换号重试，客户端指定单号撞了就是 409。

        重试必须**退避**：取号是「当前最大号 + 1」，并发建单时几个线程会读到
        同一个 max、一起撞主键；不退避的话下一次重读拿到的还是同一个 max，
        于是 3 次重试全撞在同一个号上，直接抛「连续冲突」。
        让先到的那个提交完再重读，重试才有意义。
        """
        for attempt in range(6):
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
                # 递增退避：等抢到这个号的线程先提交，下次 max 才会变
                time.sleep(0.02 * (attempt + 1))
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
