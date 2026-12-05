# -*- coding: utf-8 -*-
"""CaseDAO 实现：reimbursement_case 表 CRUD。"""

from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.dao._mappers import CASE_WRITABLE_FIELDS, case_to_domain
from app.dao.interfaces import CaseDAO as CaseDAOInterface
from app.db.session import CaseRow
from app.models.case import CaseRecord
from app.models.scope import CaseScope


class SqlCaseDAO(CaseDAOInterface):
    def __init__(self, session: Session):
        self.session = session

    def get(self, case_id: str) -> CaseRecord | None:
        row = self.session.get(CaseRow, case_id)
        return case_to_domain(row) if row else None

    def all_ids(self) -> list[str]:
        return list(self.session.execute(select(CaseRow.case_id)).scalars().all())

    def create(self, case: CaseRecord) -> CaseRecord:
        row = CaseRow(
            case_id=case.case_id,
            employee_id=case.employee_id,
            trip_task=case.trip_task,
            trip_location=case.trip_location,
            trip_time=case.trip_time,
            estimated_cost_cents=case.estimated_cost_cents,
            tentative_project=case.tentative_project,
            submitted_materials=case.submitted_materials,
            status=case.status or "申报",
        )
        self.session.add(row)
        self.session.flush()
        return case_to_domain(row)

    def update_status(self, case_id: str, **fields) -> None:
        row = self.session.get(CaseRow, case_id)
        if row is None:
            return
        for key, value in fields.items():
            if key in CASE_WRITABLE_FIELDS:
                setattr(row, key, value)
        self.session.flush()

    def list(self, scope: CaseScope, status: str | None = None, limit: int = 200) -> list[CaseRecord]:
        """按数据范围列单。

        范围为空时直接返回空列表，而不是退化成全库——这是"全员可用工具"之后
        唯一一道安全门，必须朝查不到的方向失败。
        """
        if scope.is_empty:
            return []

        stmt = select(CaseRow)
        if not scope.all_access:
            ors = []
            if scope.employee_id:
                ors.append(CaseRow.employee_id == scope.employee_id)
            if scope.projects:
                ors.append(CaseRow.tentative_project.in_(scope.projects))
                # project_allocation 是 JSON 文本，用 like 兜住"已确认分配"的单
                for project in scope.projects:
                    ors.append(CaseRow.project_allocation.like(f"%{project}%"))
            stmt = stmt.where(or_(*ors))

        if status:
            stmt = stmt.where(CaseRow.status == status)

        stmt = stmt.order_by(CaseRow.updated_at.desc()).limit(limit)
        return [case_to_domain(row) for row in self.session.execute(stmt).scalars().all()]
