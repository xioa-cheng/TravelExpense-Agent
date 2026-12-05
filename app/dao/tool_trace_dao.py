# -*- coding: utf-8 -*-
"""ToolTraceDAO 实现：tool_trace N3 单 Agent 工具轨迹表。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dao._mappers import tool_trace_to_domain
from app.dao.interfaces import ToolTraceDAO as ToolTraceDAOInterface
from app.db.session import ToolTraceRow
from app.models.case import ToolTraceRecord


class SqlToolTraceDAO(ToolTraceDAOInterface):
    def __init__(self, session: Session):
        self.session = session

    def append_many(self, case_id: str, items: list[ToolTraceRecord]) -> None:
        self.session.query(ToolTraceRow).where(ToolTraceRow.case_id == case_id).delete()
        for item in items:
            self.session.add(ToolTraceRow(
                case_id=case_id, round=item.round, tool_name=item.tool_name,
                args=item.args, result_summary=item.result_summary,
            ))
        self.session.flush()

    def list_by_case(self, case_id: str) -> list[ToolTraceRecord]:
        rows = self.session.execute(
            select(ToolTraceRow).where(ToolTraceRow.case_id == case_id)
            .order_by(ToolTraceRow.trace_id)
        ).scalars().all()
        return [tool_trace_to_domain(r) for r in rows]
