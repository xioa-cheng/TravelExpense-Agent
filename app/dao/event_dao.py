# -*- coding: utf-8 -*-
"""EventDAO 实现：case_event 留痕事件表。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dao._mappers import event_to_domain
from app.dao.interfaces import EventDAO as EventDAOInterface
from app.db.session import EventRow
from app.models.case import EventRecord


class SqlEventDAO(EventDAOInterface):
    def __init__(self, session: Session):
        self.session = session

    def append(self, event: EventRecord) -> None:
        self.session.add(EventRow(
            case_id=event.case_id, event_type=event.event_type, actor_role=event.actor_role,
            actor_id=event.actor_id, payload=event.payload,
        ))
        self.session.flush()

    def list_by_case(self, case_id: str) -> list[EventRecord]:
        rows = self.session.execute(
            select(EventRow).where(EventRow.case_id == case_id).order_by(EventRow.event_id)
        ).scalars().all()
        return [event_to_domain(r) for r in rows]
