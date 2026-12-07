# -*- coding: utf-8 -*-
"""数据库会话与建表：SQLAlchemy。仅 dao 层 import 本模块。

本地演示用 SQLite；jsonb → JSON，bigserial → Integer 自增。
生产切 PostgreSQL 只改 config.DATABASE_URL，不改表定义语义。
checkpoint 表由 LangGraph checkpointer 自管，这里不手写。

**异步边界**：SQLAlchemy 的同步 Session 与线程绑定，不能跨 await 使用。
所以"一次事务"整体交给 `db_call()` 在线程里跑完（含 commit/rollback），
Service 侧只 await 结果。这样做的好处是业务代码不用为异步重写，
坏处是不能在事务里穿插 await——这本来就是事务该有的样子。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import datetime
from typing import TypeVar

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text, DateTime, UniqueConstraint, create_engine, event, func, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from app.db.config import DATABASE_URL

T = TypeVar("T")

IS_SQLITE = DATABASE_URL.startswith("sqlite")
# timeout：并发建单时后到的事务先等锁，而不是立刻 "database is locked"。
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 15} if IS_SQLITE else {},
)
# expire_on_commit=False：commit 之后仍可读已在内存里的属性，
# 避免"出了 session 就被判 DetachedInstanceError"这类与业务无关的炸点。
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

if IS_SQLITE:
    @event.listens_for(engine, "connect")
    def _sqlite_enable_foreign_keys(dbapi_conn, _record):
        """SQLite 默认关闭外键约束，不显式打开则 7 张表的 FK 形同虚设。"""
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# 1. reimbursement_case 报销单主表
# ---------------------------------------------------------------------------
class CaseRow(Base):
    __tablename__ = "reimbursement_case"

    case_id: Mapped[str] = mapped_column(String, primary_key=True)
    employee_id: Mapped[str] = mapped_column(String, default="")
    trip_task: Mapped[str] = mapped_column(String, default="")
    trip_location: Mapped[str] = mapped_column(String, default="")
    trip_time: Mapped[str] = mapped_column(String, default="")
    estimated_cost_cents: Mapped[int] = mapped_column(Integer, default=0)
    tentative_project: Mapped[str | None] = mapped_column(String, nullable=True)
    trip_approved: Mapped[bool] = mapped_column(Boolean, default=False)
    submitted_materials: Mapped[list] = mapped_column(JSON, default=list)
    precheck_decision: Mapped[str] = mapped_column(String, default="")
    project_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    project_allocation: Mapped[dict] = mapped_column(JSON, default=dict)
    calculated_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)   # C003 = 433000
    approved_amount_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)  # C003 = null
    finance_review_passed: Mapped[bool] = mapped_column(Boolean, default=False)    # 仅金额核对完成
    department_approved: Mapped[bool] = mapped_column(Boolean, default=False)
    current_pending_role: Mapped[str] = mapped_column(String, default="")
    approval_timestamp: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    payment_batch_eligible: Mapped[bool] = mapped_column(Boolean, default=False)
    payment_initiated: Mapped[bool] = mapped_column(Boolean, default=False)
    payment_receipt: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String, default="申报")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


# ---------------------------------------------------------------------------
# 2. case_event 留痕事件表
# ---------------------------------------------------------------------------
class EventRow(Base):
    __tablename__ = "case_event"

    event_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("reimbursement_case.case_id"), index=True)
    event_type: Mapped[str] = mapped_column(String)       # TRIP_APPROVED / FINANCE_PASSED / ...
    actor_role: Mapped[str] = mapped_column(String)
    actor_id: Mapped[str] = mapped_column(String, default="")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ---------------------------------------------------------------------------
# 3. case_attachment 附件/票据表
# ---------------------------------------------------------------------------
class AttachmentRow(Base):
    __tablename__ = "case_attachment"

    attachment_id: Mapped[str] = mapped_column(String, primary_key=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("reimbursement_case.case_id"), index=True)
    expense_type: Mapped[str] = mapped_column(String, default="")
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    receipt_no: Mapped[str | None] = mapped_column(String, nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    submitted: Mapped[bool] = mapped_column(Boolean, default=False)
    file_path: Mapped[str] = mapped_column(String, default="")


# ---------------------------------------------------------------------------
# 4. pending_issue 未决事项表
# ---------------------------------------------------------------------------
class PendingIssueRow(Base):
    __tablename__ = "pending_issue"

    issue_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("reimbursement_case.case_id"), index=True)
    issue: Mapped[str] = mapped_column(Text)
    owner_role: Mapped[str] = mapped_column(String)
    owner_id: Mapped[str | None] = mapped_column(String, nullable=True)
    gap_basis: Mapped[str | None] = mapped_column(Text, nullable=True)   # RAG 制度依据
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ---------------------------------------------------------------------------
# 5. human_decision 人工决定表
# ---------------------------------------------------------------------------
class HumanDecisionRow(Base):
    __tablename__ = "human_decision"
    # 一次提问只能有一份答案。票据由服务端从 checkpointer 的 step 推导，
    # 所以唯一键落在 (case_id, ask_id) 而不是 (case_id, node)——
    # N4 联合项目会在同一节点上对 P101/P102 各问一次，那是两次不同的提问。
    __table_args__ = (UniqueConstraint("case_id", "ask_id", name="ux_human_decision_ask"),)

    decision_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("reimbursement_case.case_id"), index=True)
    node: Mapped[str] = mapped_column(String)
    role: Mapped[str] = mapped_column(String)
    question: Mapped[str] = mapped_column(Text)
    decision: Mapped[dict] = mapped_column(JSON, default=dict)
    ai_summary: Mapped[dict] = mapped_column(JSON, default=dict)
    ask_id: Mapped[str] = mapped_column(String, default="")
    actor_id: Mapped[str] = mapped_column(String, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ---------------------------------------------------------------------------
# 6. tool_trace N3 单 Agent 工具轨迹表
# ---------------------------------------------------------------------------
class ToolTraceRow(Base):
    __tablename__ = "tool_trace"

    trace_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("reimbursement_case.case_id"), index=True)
    round: Mapped[int] = mapped_column(Integer)
    tool_name: Mapped[str] = mapped_column(String)
    args: Mapped[dict] = mapped_column(JSON, default=dict)
    result_summary: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ---------------------------------------------------------------------------
# 7. rag_trace RAG 检索留痕表：一次检索一行，自包含"命中条款 + 解释"
# ---------------------------------------------------------------------------
class RagTraceRow(Base):
    __tablename__ = "rag_trace"

    trace_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("reimbursement_case.case_id"), index=True)
    node: Mapped[str] = mapped_column(String, default="")            # N3 / N5
    location: Mapped[str] = mapped_column(String, default="")        # 检索落点
    query: Mapped[str] = mapped_column(Text, default="")
    doc_types: Mapped[list] = mapped_column(JSON, default=list)
    hits: Mapped[list] = mapped_column(JSON, default=list)           # [{clause_no,doc_title,content,...}]
    basis: Mapped[str] = mapped_column(Text, default="")             # 生成的解释文本
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# 子表按 case_id 的检索索引：create_all 不会为已存在的表补索引，
# 这里用 DDL 兜底，保证旧库升级后同样生效。
_CASE_ID_INDEXES = (
    "ix_case_event_case_id",
    "ix_case_attachment_case_id",
    "ix_pending_issue_case_id",
    "ix_human_decision_case_id",
    "ix_tool_trace_case_id",
    "ix_rag_trace_case_id",
)


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    if IS_SQLITE:
        with engine.begin() as conn:
            for name in _CASE_ID_INDEXES:
                table = name[len("ix_"):-len("_case_id")]
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {name} ON {table} (case_id)"
                ))
            # 主链路实际用到的查询形态：按状态列单、按员工列单、按节点取最新决定
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_case_status_updated "
                "ON reimbursement_case (status, updated_at)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_case_employee "
                "ON reimbursement_case (employee_id)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_human_decision_node "
                "ON human_decision (case_id, node)"
            ))


@contextmanager
def session_scope() -> Generator:
    """Service 用：一个工作单元一个 session，事务边界在 Service。"""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


async def db_call(fn: Callable[..., T], /, *args, **kwargs) -> T:
    """在独立线程里跑一段同步 DB 工作单元，把结果带回事件循环。

    用法是把「一次事务」写成一个普通函数，整体传进来：

        await db_call(self._persist, case_id, result)

    这样 session 的创建、使用、提交、关闭全在同一线程内，满足 SQLAlchemy
    的线程亲和约束；等待期间事件循环可以继续处理别的请求。
    """
    return await asyncio.to_thread(fn, *args, **kwargs)
