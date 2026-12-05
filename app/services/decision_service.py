# -*- coding: utf-8 -*-
"""DecisionService：提交人工决定 → Command(resume=...) resume 图 → 落图输出。

事务顺序：① 先写人工决定（独立事务，图失败也保留）→ ② 再 resume 图（不占
DB 事务）→ ③ 再写图输出。图执行可能 interrupt 暂停很久，不能占着 DB 事务。
thread_id = case_id，图状态由 checkpointer 持久化，服务重启后仍可 resume。
"""

from __future__ import annotations

from datetime import datetime

from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from app.dao.case_dao import SqlCaseDAO
from app.dao.event_dao import SqlEventDAO
from app.dao.human_decision_dao import SqlHumanDecisionDAO
from app.dao.pending_issue_dao import SqlPendingIssueDAO
from app.dao.rag_trace_dao import SqlRagTraceDAO
from app.dao.tool_trace_dao import SqlToolTraceDAO
from app.db.session import session_scope
from app.graph.state import NODE_STATUS
from app.models.case import EventRecord, PendingIssueRecord, RagTraceRecord, ToolTraceRecord
from app.models.decision import DecisionRequest, HumanDecisionRecord
from app.services.case_service import CaseService


class DecisionService:
    def __init__(self, graph: CompiledStateGraph):
        self.graph = graph

    def submit(self, case_id: str, req: DecisionRequest) -> CaseResponse:
        config = CaseService.config(case_id)

        # 从 checkpointer 读当前 interrupt 载荷（图状态权威来源，不靠内存会话）
        snapshot = self.graph.get_state(config)
        if not snapshot.values or not snapshot.tasks:
            raise RuntimeError(f"单据 {case_id} 无活动图会话（已结束或不存在）")
        pending_value = snapshot.tasks[0].interrupts[0].value

        # DTO → 领域对象：HTTP JSON 的 at 是字符串，转成 datetime 再注入图
        fields = dict(req.fields)
        at = fields.get("at")
        if isinstance(at, str):
            fields["at"] = datetime.fromisoformat(at)

        # ① 先写人工决定（含当时审核屏看到的载荷），独立事务，图失败也保留。
        # ai_summary 只放审核屏业务字段：摘要/金额/未决事项——审核员看的就是这份。
        # 技术留痕不再复制进每条决定（那会让 N3 之后每条决定都带同一份 rag_trace）；
        # 它们各自单独落表：tool_trace 表、rag_trace 表，按 case_id 关联即可审计。
        audit_payload = dict(pending_value.get("payload", {}))
        with session_scope() as session:
            SqlHumanDecisionDAO(session).append(HumanDecisionRecord(
                case_id=case_id, node=req.node, role=req.role,
                question=pending_value.get("question", ""),
                decision={"action": req.action, "fields": req.fields, "note": req.note},
                ai_summary=audit_payload,
            ))

        # ② resume 图（不占 DB 事务；图不碰 DB）
        result = self.graph.invoke(
            Command(resume={"action": req.action, "fields": fields, "note": req.note}),
            config,
        )

        # ③ 再写图输出（含留痕事件、N3 工具轨迹、RAG 检索证据、N5 未决事项）
        with session_scope() as session:
            SqlCaseDAO(session).update_status(case_id, **CaseService.case_fields(result))
            if result.get("tool_trace"):
                SqlToolTraceDAO(session).append_many(case_id, [
                    ToolTraceRecord(
                        case_id=case_id, round=t["round"], tool_name=t["tool"],
                        args=t.get("args", {}),
                        result_summary={"text": t.get("result_summary", "")},
                    ) for t in result["tool_trace"]
                ])
            if result.get("rag_trace"):
                SqlRagTraceDAO(session).append_many(case_id, [
                    RagTraceRecord(
                        case_id=case_id,
                        node=str(t.get("location", "")).split(".")[0],
                        location=t.get("location", ""),
                        query=t.get("query", ""),
                        doc_types=list(t.get("doc_types", ())),
                        hits=list(t.get("hits", ())),
                        basis=t.get("basis", ""),
                    ) for t in result["rag_trace"]
                ])
            if result.get("pending_issues"):
                SqlPendingIssueDAO(session).append_many(case_id, [
                    PendingIssueRecord(
                        case_id=case_id, issue=i["gap"], owner_role=i["handler"],
                        gap_basis=i.get("gap_basis"),
                    ) for i in result["pending_issues"]
                ])
            SqlEventDAO(session).append(EventRecord(
                case_id=case_id, event_type=f"{req.node}.{req.action}",
                actor_role=req.role, payload={"note": req.note},
            ))

        return CaseService._response(case_id, result)
