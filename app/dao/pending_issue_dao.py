# -*- coding: utf-8 -*-
"""PendingIssueDAO 实现：pending_issue 未决事项表（带 RAG gap_basis）。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dao._mappers import pending_issue_to_domain
from app.dao.interfaces import PendingIssueDAO as PendingIssueDAOInterface
from app.db.session import PendingIssueRow
from app.models.case import PendingIssueRecord


class SqlPendingIssueDAO(PendingIssueDAOInterface):
    def __init__(self, session: Session):
        self.session = session

    def append_many(self, case_id: str, items: list[PendingIssueRecord]) -> None:
        # 该单每次 resume 都重写当前未决事项快照：先清旧的再写新的（避免同一缺口重复累积）
        self.session.query(PendingIssueRow).where(PendingIssueRow.case_id == case_id).delete()
        for item in items:
            self.session.add(PendingIssueRow(
                case_id=case_id, issue=item.issue, owner_role=item.owner_role,
                owner_id=item.owner_id, gap_basis=item.gap_basis, resolved=item.resolved,
            ))
        self.session.flush()

    def list_by_case(self, case_id: str) -> list[PendingIssueRecord]:
        rows = self.session.execute(
            select(PendingIssueRow).where(PendingIssueRow.case_id == case_id)
        ).scalars().all()
        return [pending_issue_to_domain(r) for r in rows]

    def list_unresolved(self) -> list[PendingIssueRecord]:
        """只读"我的待办"用：未解决事项本身就不多，全表扫比按岗位模糊匹配可靠。"""
        rows = self.session.execute(
            select(PendingIssueRow).where(PendingIssueRow.resolved.is_(False))
        ).scalars().all()
        return [pending_issue_to_domain(r) for r in rows]
