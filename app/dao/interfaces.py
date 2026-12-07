# -*- coding: utf-8 -*-
"""DAO 抽象接口：Service 依赖接口，不依赖具体 DAO 实现，便于测试替换。"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.models.case import (
    AttachmentRecord,
    CaseRecord,
    EventRecord,
    PendingIssueRecord,
    RagTraceRecord,
    ToolTraceRecord,
)
from app.models.decision import HumanDecisionRecord
from app.models.scope import CaseScope


class CaseDAO(ABC):
    @abstractmethod
    def get(self, case_id: str) -> CaseRecord | None: ...

    @abstractmethod
    def all_ids(self) -> list[str]: ...

    @abstractmethod
    def create(self, case: CaseRecord) -> CaseRecord: ...

    @abstractmethod
    def update_status(self, case_id: str, **fields) -> None: ...

    @abstractmethod
    def list(
        self, scope: CaseScope, status: str | None = None, limit: int = 200
    ) -> list[CaseRecord]:
        """按数据范围列单。scope 是必填参数：调用方写不出"全库无范围"的查询。"""


class EventDAO(ABC):
    @abstractmethod
    def append(self, event: EventRecord) -> None: ...

    @abstractmethod
    def list_by_case(self, case_id: str) -> list[EventRecord]: ...


class AttachmentDAO(ABC):
    @abstractmethod
    def append_many(self, case_id: str, items: list[AttachmentRecord]) -> None: ...

    @abstractmethod
    def list_by_case(self, case_id: str) -> list[AttachmentRecord]: ...


class PendingIssueDAO(ABC):
    @abstractmethod
    def append_many(self, case_id: str, items: list[PendingIssueRecord]) -> None: ...

    @abstractmethod
    def list_by_case(self, case_id: str) -> list[PendingIssueRecord]: ...

    @abstractmethod
    def list_unresolved(self) -> list[PendingIssueRecord]:
        """全部未解决事项，供"我的待办"跨单合并。数据量小，读全表可接受。"""


class HumanDecisionDAO(ABC):
    @abstractmethod
    def append(self, record: HumanDecisionRecord) -> None: ...

    @abstractmethod
    def get_by_ask(self, case_id: str, ask_id: str) -> HumanDecisionRecord | None:
        """按提问票据查已有答案，用于幂等判定。"""

    @abstractmethod
    def list_by_case(self, case_id: str) -> list[HumanDecisionRecord]: ...


class ToolTraceDAO(ABC):
    @abstractmethod
    def append_many(self, case_id: str, items: list[ToolTraceRecord]) -> None: ...

    @abstractmethod
    def list_by_case(self, case_id: str) -> list[ToolTraceRecord]: ...


class RagTraceDAO(ABC):
    @abstractmethod
    def append_many(self, case_id: str, items: list[RagTraceRecord]) -> None: ...

    @abstractmethod
    def list_by_case(self, case_id: str) -> list[RagTraceRecord]: ...
