# -*- coding: utf-8 -*-
"""AttachmentDAO 实现：case_attachment 票据表。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dao._mappers import attachment_to_domain
from app.dao.interfaces import AttachmentDAO as AttachmentDAOInterface
from app.db.session import AttachmentRow
from app.models.case import AttachmentRecord


class SqlAttachmentDAO(AttachmentDAOInterface):
    def __init__(self, session: Session):
        self.session = session

    def append_many(self, case_id: str, items: list[AttachmentRecord]) -> None:
        for item in items:
            self.session.add(AttachmentRow(
                attachment_id=item.attachment_id, case_id=case_id, expense_type=item.expense_type,
                amount_cents=item.amount_cents, receipt_no=item.receipt_no,
                description=item.description, submitted=item.submitted, file_path=item.file_path,
            ))
        self.session.flush()

    def list_by_case(self, case_id: str) -> list[AttachmentRecord]:
        rows = self.session.execute(
            select(AttachmentRow).where(AttachmentRow.case_id == case_id)
        ).scalars().all()
        return [attachment_to_domain(r) for r in rows]
