# -*- coding: utf-8 -*-
"""客服库的 9 张表。全部旁路：删掉它们，报销主流程一行都不受影响。

分四组，对应设计里的三层记忆 + 工单闭环 + 自进化：
- 会话组：chat_session（1 行/会话，可变状态）、chat_message（只增不改的审计流水）、
  chat_tool_trace（工具轨迹，兼作 ReplayModel 的数据源）
- 互斥组：session_lock（没有 Redis，用唯一主键实现 SETNX 语义）
- 工单组：service_ticket + ticket_event（长期记忆的"情景"层）
- 自进化组：kb_gap（答不上来的问题）→ memory_boost（人工审批后生效的检索加分）
  与 memory_entry（长期记忆的"程序性"层）
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.cs.store.base import CSBase


# ---------------------------------------------------------------------------
# 会话组
# ---------------------------------------------------------------------------
class ChatSessionRow(CSBase):
    """会话状态：每轮 UPDATE 一行。

    与 chat_message 分开是刻意的：状态要覆盖写，审计流水只能追加。
    放一张表里，状态更新会覆盖掉"当时到底说了什么"，员工投诉时查不清。
    """

    __tablename__ = "cs_chat_session"

    session_id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, default="")
    # 存 employee_id 是为了回放：脱离它就拿不到正确的数据范围，
    # 重放别人的单会一律 NOT_FOUND，答案自然对不上（W6 的逐字回放判据就废了）。
    employee_id: Mapped[str] = mapped_column(String, default="")
    role: Mapped[str] = mapped_column(String, default="员工")
    stage: Mapped[str] = mapped_column(String, default="INTAKE")
    # 等用户确认的那一步。替代 LangGraph interrupt —— 客服的卡点永远只有"等一句确认"。
    pending_action: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    summary: Mapped[str] = mapped_column(Text, default="")       # 滚动摘要（A 轨压缩产物）
    turn_count: Mapped[int] = mapped_column(Integer, default=0)
    last_degrade: Mapped[str] = mapped_column(String, default="")  # 上一次降级原因，供 Curator 取材
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ChatMessageRow(CSBase):
    """消息流水：只增不改。90 天后不再进上下文窗口，但表内保留审计。"""

    __tablename__ = "cs_chat_message"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String, index=True)
    role: Mapped[str] = mapped_column(String)                     # user / assistant
    content: Mapped[str] = mapped_column(Text, default="")
    clause_refs: Mapped[list] = mapped_column(JSON, default=list)  # 引用的条款号，便于日后对账
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ChatToolTraceRow(CSBase):
    """工具轨迹：一次工具调用一行。

    `result` 存完整结果，是 ReplayModel 的唯一数据源——
    回放不需要另造 trace 文件，直接从这张表读。
    """

    __tablename__ = "cs_chat_tool_trace"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String, index=True)
    domain: Mapped[str] = mapped_column(String, default="")
    round_no: Mapped[int] = mapped_column(Integer, default=0)
    tool_name: Mapped[str] = mapped_column(String, default="")
    args: Mapped[dict] = mapped_column(JSON, default=dict)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    reason: Mapped[str] = mapped_column(String, default="")
    ms: Mapped[int] = mapped_column(Integer, default=0)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


# ---------------------------------------------------------------------------
# 互斥组：没有 Redis 时的 SETNX
# ---------------------------------------------------------------------------
class SessionLockRow(CSBase):
    """会话锁：`INSERT` 冲突即"抢不到"，等价 SETNX + EXPIRE。

    抢不到返回 429，不排队 —— 客服排队对用户表现为"卡住了"，比报错更糟。
    """

    __tablename__ = "cs_session_lock"

    session_id: Mapped[str] = mapped_column(String, primary_key=True)
    owner: Mapped[str] = mapped_column(String, default="")   # 本次请求的 request_id
    expires_at: Mapped[datetime] = mapped_column(DateTime)


# ---------------------------------------------------------------------------
# 工单组：长期记忆的"情景"层
# ---------------------------------------------------------------------------
TICKET_OPEN_STATUSES = ("open", "in_progress")


class ServiceTicketRow(CSBase):
    """工单：跨会话仍然成立的事实。

    注意 `handoff` 存的是七段交接包，不是"用户说传不上去"。
    坐席首响能不能压到 30 秒，全看这个包全不全。
    """

    __tablename__ = "cs_service_ticket"

    ticket_no: Mapped[str] = mapped_column(String, primary_key=True)
    session_id: Mapped[str] = mapped_column(String, default="")
    user_id: Mapped[str] = mapped_column(String, default="")
    case_no: Mapped[str] = mapped_column(String, default="")
    category: Mapped[str] = mapped_column(String, default="OTHER")
    title: Mapped[str] = mapped_column(String, default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String, default="open")
    assignee: Mapped[str] = mapped_column(String, default="")
    handoff: Mapped[dict] = mapped_column(JSON, default=dict)
    resolution: Mapped[str] = mapped_column(Text, default="")
    root_cause: Mapped[str] = mapped_column(String, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class TicketEventRow(CSBase):
    """工单事件：谁在什么时间做了什么。关闭 180 天后归档明细，只留结论。"""

    __tablename__ = "cs_ticket_event"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_no: Mapped[str] = mapped_column(
        String, ForeignKey("cs_service_ticket.ticket_no", ondelete="CASCADE"), index=True
    )
    event_type: Mapped[str] = mapped_column(String, default="")
    actor: Mapped[str] = mapped_column(String, default="")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


# ---------------------------------------------------------------------------
# 自进化组
# ---------------------------------------------------------------------------
class KbGapRow(CSBase):
    """答不上来的问题。Curator 的原料，不是给用户看的。"""

    __tablename__ = "cs_kb_gap"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String, default="")
    domain: Mapped[str] = mapped_column(String, default="")
    query: Mapped[str] = mapped_column(Text, default="")
    reason: Mapped[str] = mapped_column(String, default="NO_HIT")   # NO_HIT / LOW_SCORE / MODEL_UNSURE
    cluster: Mapped[str] = mapped_column(String, default="")        # 归一化后的问题簇
    status: Mapped[str] = mapped_column(String, default="open")     # open / merged / patched / ignored
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class MemoryEntryRow(CSBase):
    """长期记忆的条目表。只记结构性事实，三条硬拒写在 service 层。

    kind: episodic（按单号直查）/ procedural（按 部门+节点+卡点 条件匹配）
    语义记忆不在这里 —— 它是 RagService + knowledge/index，不另建向量库。
    """

    __tablename__ = "cs_memory_entry"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String, default="")
    kind: Mapped[str] = mapped_column(String, default="episodic")
    subject: Mapped[str] = mapped_column(String, default="")       # 单号 / 部门+节点
    content: Mapped[str] = mapped_column(Text, default="")
    evidence_ref: Mapped[str] = mapped_column(String, default="")  # 证据指针，无证据不许写
    hit_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class MemoryBoostRow(CSBase):
    """检索加分：Curator 审批通过后的产物。

    为什么不直接改制度原文再重建索引：制度是财务的资产（客服越权），
    且 rebuild 一次几分钟、期间检索结果会跳变。这里只在客服侧重排，
    weight ≤ 0.3 只调顺序、不把没命中的条款拉进来，且可按 patch_id 整批回滚。
    """

    __tablename__ = "cs_memory_boost"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    query_norm: Mapped[str] = mapped_column(String, index=True)
    clause_no: Mapped[str] = mapped_column(String, default="")
    weight: Mapped[float] = mapped_column(Float, default=0.1)
    patch_id: Mapped[int] = mapped_column(Integer, default=0)
    hits: Mapped[int] = mapped_column(Integer, default=0)   # 加分后是否真被采纳，闭环验证用
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
