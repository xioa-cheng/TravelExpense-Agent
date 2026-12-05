# -*- coding: utf-8 -*-
"""HumanDecisionDAO 实现：human_decision 人工决定表（含 ai_summary 快照）。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dao._mappers import human_decision_to_domain
from app.dao.interfaces import HumanDecisionDAO as HumanDecisionDAOInterface
from app.db.session import HumanDecisionRow
from app.models.decision import HumanDecisionRecord


class SqlHumanDecisionDAO(HumanDecisionDAOInterface):
    def __init__(self, session: Session):
        self.session = session

    def append(self, record: HumanDecisionRecord) -> None:
        self.session.add(HumanDecisionRow(
            case_id=record.case_id, node=record.node, role=record.role, question=record.question,
            decision=record.decision, ai_summary=record.ai_summary,
        ))
        self.session.flush()

    def list_by_case(self, case_id: str) -> list[HumanDecisionRecord]:
        rows = self.session.execute(
            select(HumanDecisionRow).where(HumanDecisionRow.case_id == case_id)
            .order_by(HumanDecisionRow.decision_id)
        ).scalars().all()
        return [human_decision_to_domain(r) for r in rows]
