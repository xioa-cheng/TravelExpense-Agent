# -*- coding: utf-8 -*-
"""RagTraceDAO 实现：rag_trace RAG 检索留痕表（一次检索一行，自包含证据）。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dao._mappers import rag_trace_to_domain
from app.dao.interfaces import RagTraceDAO as RagTraceDAOInterface
from app.db.session import RagTraceRow
from app.models.case import RagTraceRecord


class SqlRagTraceDAO(RagTraceDAOInterface):
    def __init__(self, session: Session):
        self.session = session

    def append_many(self, case_id: str, items: list[RagTraceRecord]) -> None:
        # 与 tool_trace 同策略：整单重写，避免每次人工决定 resume 后重复累积。
        self.session.query(RagTraceRow).where(RagTraceRow.case_id == case_id).delete()
        for item in items:
            self.session.add(RagTraceRow(
                case_id=case_id, node=item.node, location=item.location,
                query=item.query, doc_types=list(item.doc_types),
                hits=list(item.hits), basis=item.basis,
            ))
        self.session.flush()

    def list_by_case(self, case_id: str) -> list[RagTraceRecord]:
        rows = self.session.execute(
            select(RagTraceRow).where(RagTraceRow.case_id == case_id)
            .order_by(RagTraceRow.trace_id)
        ).scalars().all()
        return [rag_trace_to_domain(r) for r in rows]
