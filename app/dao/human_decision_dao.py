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
            case_id=record.case_id, node=record.node, role=record.role,
            question=record.question,
            decision=record.decision, ai_summary=record.ai_summary,
            ask_id=record.ask_id, actor_id=record.actor_id,
        ))
        self.session.flush()

    def get_by_ask(self, case_id: str, ask_id: str) -> HumanDecisionRecord | None:
        """按提问票据取那一条答案；没有返回 None（该提问尚未作答）。"""
        row = self.session.execute(
            select(HumanDecisionRow).where(
                HumanDecisionRow.case_id == case_id,
                HumanDecisionRow.ask_id == ask_id,
            )
        ).scalars().first()
        return human_decision_to_domain(row) if row else None

    def list_by_case(self, case_id: str) -> list[HumanDecisionRecord]:
        rows = self.session.execute(
            select(HumanDecisionRow).where(HumanDecisionRow.case_id == case_id)
            .order_by(HumanDecisionRow.decision_id)
        ).scalars().all()
        return [human_decision_to_domain(r) for r in rows]
