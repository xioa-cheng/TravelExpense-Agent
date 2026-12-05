# -*- coding: utf-8 -*-
"""客服库的读写门面：全项目只有这里 import store。

一条纪律：写业务表的能力不存在于此文件。客服能写的只有 cs.* 九张表。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cs.store.tables import (
    TICKET_OPEN_STATUSES,
    ChatMessageRow,
    ChatSessionRow,
    ChatToolTraceRow,
    KbGapRow,
    MemoryBoostRow,
    MemoryEntryRow,
    ServiceTicketRow,
    TicketEventRow,
)


class CsDao:
    """客服库 DAO。svc 层通过它读写，不直接碰 Row 类。"""

    def __init__(self, session: Session):
        self.s = session

    # ---------------- 会话 ----------------
    def get_session(self, session_id: str) -> ChatSessionRow | None:
        return self.s.get(ChatSessionRow, session_id)

    def ensure_session(self, session_id: str, user_id: str, role: str,
                       employee_id: str = "") -> ChatSessionRow:
        row = self.get_session(session_id)
        if row is None:
            row = ChatSessionRow(session_id=session_id, user_id=user_id,
                                 role=role, employee_id=employee_id)
            self.s.add(row)
            self.s.flush()
            return row
        # 身份可能变（换人用同一个 session_id / 角色被调岗），以当轮为准。
        # 回放要靠这里的 employee_id 还原数据范围，不能只在建行时写一次。
        if (employee_id and row.employee_id != employee_id) or row.role != role:
            row.employee_id = employee_id or row.employee_id
            row.role = role
            self.s.flush()
        return row

    def update_session(self, session_id: str, **fields) -> None:
        row = self.get_session(session_id)
        if row is None:
            return
        for k, v in fields.items():
            setattr(row, k, v)
        row.updated_at = datetime.utcnow()
        self.s.flush()

    # ---------------- 消息 ----------------
    def append_message(
        self, session_id: str, role: str, content: str, clause_refs: list[str] | None = None
    ) -> None:
        self.s.add(ChatMessageRow(
            session_id=session_id, role=role, content=content,
            clause_refs=list(clause_refs or []),
        ))
        self.s.flush()

    def recent_messages(self, session_id: str, limit: int = 6) -> list[dict]:
        """取最近 N 条，返回按时间正序（倒序查再反转，避免 SQL 里写子查询）。"""
        rows = self.s.execute(
            select(ChatMessageRow)
            .where(ChatMessageRow.session_id == session_id)
            .order_by(ChatMessageRow.id.desc())
            .limit(limit)
        ).scalars().all()
        return [{"role": r.role, "content": r.content} for r in reversed(rows)]

    # ---------------- 工具轨迹 ----------------
    def append_trace(
        self, session_id: str, domain: str, round_no: int, tool_name: str,
        args: dict, ok: bool, reason: str, ms: int, result: dict | None,
    ) -> None:
        self.s.add(ChatToolTraceRow(
            session_id=session_id, domain=domain, round_no=round_no, tool_name=tool_name,
            args=args, ok=ok, reason=reason, ms=ms, result=result,
        ))
        self.s.flush()

    def list_traces(self, session_id: str) -> list[ChatToolTraceRow]:
        return list(self.s.execute(
            select(ChatToolTraceRow)
            .where(ChatToolTraceRow.session_id == session_id)
            .order_by(ChatToolTraceRow.id)
        ).scalars().all())

    # ---------------- 工单 ----------------
    def create_ticket(self, row: ServiceTicketRow) -> ServiceTicketRow:
        self.s.add(row)
        self.s.flush()
        return row

    def get_ticket(self, ticket_no: str) -> ServiceTicketRow | None:
        return self.s.get(ServiceTicketRow, ticket_no)

    def list_open_tickets(self, user_id: str, limit: int = 3) -> list[ServiceTicketRow]:
        if not user_id:
            return []
        return list(self.s.execute(
            select(ServiceTicketRow)
            .where(ServiceTicketRow.user_id == user_id,
                   ServiceTicketRow.status.in_(TICKET_OPEN_STATUSES))
            .order_by(ServiceTicketRow.created_at.desc())
            .limit(limit)
        ).scalars().all())

    def append_ticket_event(self, ticket_no: str, event_type: str, actor: str, payload: dict) -> None:
        self.s.add(TicketEventRow(
            ticket_no=ticket_no, event_type=event_type, actor=actor, payload=payload,
        ))
        self.s.flush()

    # ---------------- 长期记忆 ----------------
    def upsert_memory(
        self, user_id: str, kind: str, subject: str, content: str, evidence_ref: str
    ) -> None:
        """同 (user, kind, subject) 已存在则更新，否则新增。判定用规则，不用模型。"""
        row = self.s.execute(
            select(MemoryEntryRow).where(
                MemoryEntryRow.user_id == user_id,
                MemoryEntryRow.kind == kind,
                MemoryEntryRow.subject == subject,
            ).limit(1)
        ).scalars().first()
        if row is None:
            self.s.add(MemoryEntryRow(
                user_id=user_id, kind=kind, subject=subject,
                content=content, evidence_ref=evidence_ref,
            ))
        else:
            row.content = content
            row.evidence_ref = evidence_ref
            row.updated_at = datetime.utcnow()
        self.s.flush()

    def find_memory(self, user_id: str, kind: str, subject: str) -> MemoryEntryRow | None:
        return self.s.execute(
            select(MemoryEntryRow).where(
                MemoryEntryRow.user_id == user_id,
                MemoryEntryRow.kind == kind,
                MemoryEntryRow.subject == subject,
            ).limit(1)
        ).scalars().first()

    def list_memory(self, user_id: str, kinds: tuple[str, ...] = ("episodic", "procedural"),
                    limit: int = 12) -> list[dict]:
        """取该用户的长期记忆，最近更新的在前。

        只按 user_id 过滤：记忆是"这个人自己的事"，跨用户读等于把别人的
        历史当上下文喂给模型，比查单据越权更难发现（答案里根本看不出）。
        """
        if not user_id:
            return []
        rows = self.s.execute(
            select(MemoryEntryRow)
            .where(MemoryEntryRow.user_id == user_id,
                   MemoryEntryRow.kind.in_(kinds))
            .order_by(MemoryEntryRow.updated_at.desc())
            .limit(limit)
        ).scalars().all()
        return [{"kind": r.kind, "subject": r.subject, "content": r.content,
                 "evidence_ref": r.evidence_ref,
                 "updated_at": r.updated_at.isoformat()[:10] if r.updated_at else ""}
                for r in rows]

    # ---------------- 自进化 ----------------
    def append_gap(self, session_id: str, domain: str, query: str, reason: str, cluster: str = "") -> None:
        self.s.add(KbGapRow(
            session_id=session_id, domain=domain, query=query, reason=reason, cluster=cluster,
        ))
        self.s.flush()

    def load_boost(self, query_norm: str) -> dict[str, float]:
        """取该问法的检索加分表：{clause_no: weight}。"""
        rows = self.s.execute(
            select(MemoryBoostRow).where(MemoryBoostRow.query_norm == query_norm)
        ).scalars().all()
        out: dict[str, float] = {}
        for r in rows:
            if r.clause_no:
                out[r.clause_no] = max(out.get(r.clause_no, 0.0), float(r.weight))
        return out
