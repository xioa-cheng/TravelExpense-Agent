# -*- coding: utf-8 -*-
"""短期记忆：会话级，一个会话一份。

V1 用 SQLite（`cs_session`），接口留出，V2 换 Redis 只改装配一行。
存什么：最近几轮原文、已确认实体、上一轮结论、上轮引用的条款号与 evidence_id。
不存什么：完整 prompt、全量工具返回（那些在 evidence 表里按 id 取）。

两条纪律：

1. 会话按 (owner, session_id) 归属。owner 取 employee_id，缺省退到 user_id。
   换一个人拿同一个 session_id 来问，读不到前一个人的记忆——窗口属于人，不属于编号。
   没有 owner 的请求（既无工号也无账号）不读也不写记忆，宁可不连贯，也不混用。

2. 有 TTL（config: `check.session_ttl_minutes`，缺省 120）。过期的会话视为空。
   短期记忆的价值在"接得上刚才那几句"，不在"永远记得"。

**并发模型（异步改造后的变化）**：
会话锁不再用 `threading.Lock` 的字典——那个写法有两个毛病：条目只增不减
（长跑进程里字典随会话数无限增长），并且锁对象与线程绑定，跨事件循环复用不安全。
异步下同一个会话的互斥只需要"占位集合"：检查与占用之间没有 await，
单线程事件循环里天然原子；跨线程再用一把极短的 `threading.Lock` 守住集合本身。
抢不到立刻返回 SessionBusy（不做等待），语义与改造前一致。
"""

from __future__ import annotations

import asyncio
import json
import threading
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Protocol

from app.db.check_store import connect

DEFAULT_TTL_MINUTES = 120
TIME_FMT = "%Y-%m-%d %H:%M:%S"


class SessionBusy(Exception):
    """同一会话上一轮还没结束。"""


class SessionStore(Protocol):
    async def load(self, session_id: str, owner: str = "") -> dict: ...

    async def save(
        self,
        session_id: str,
        viewer: dict,
        turns: list[dict],
        entities: dict,
        last_answer: str,
        prev_clauses: list[str] | None = None,
        prev_evidence_ids: list[str] | None = None,
    ) -> None: ...


def empty_memory() -> dict:
    return {
        "turns": [],
        "entities": {},
        "last_answer": "",
        "prev_clauses": [],
        "prev_evidence_ids": [],
    }


def session_key(owner: str, session_id: str) -> str:
    """存储键带归属人：同一 session_id 在不同人手里是两个窗口。"""
    return f"{owner}|{session_id}"


def session_owner(viewer) -> str:
    """owner 取工号，没有工号退到账号；两者都没有就是空，代表不落记忆。"""
    return str(viewer.get("employee_id") or viewer.get("user_id") or "")


def _ttl_minutes() -> int:
    try:
        from app.config import get_section

        return int(get_section("check").get("session_ttl_minutes", DEFAULT_TTL_MINUTES))
    except (AttributeError, KeyError, TypeError, ValueError):
        return DEFAULT_TTL_MINUTES


def _expired(row) -> bool:
    if "expires_at" not in row.keys():
        return False
    value = row["expires_at"]
    if not value:
        return False
    try:
        return datetime.strptime(value, TIME_FMT) < datetime.now()
    except ValueError:
        return False


def _load(session_id: str, owner: str = "") -> dict:
    memory = empty_memory()
    if not owner:
        return memory
    conn = connect()
    try:
        row = conn.execute(
            "select * from cs_session where session_id=?", (session_key(owner, session_id),)
        ).fetchone()
    finally:
        conn.close()
    if row is None or _expired(row):
        return memory
    keys = row.keys()
    memory.update({
        "turns": json.loads(row["turns"] or "[]"),
        "entities": json.loads(row["entities"] or "{}"),
        "last_answer": row["last_answer"] or "",
        "prev_clauses": json.loads(row["prev_clauses"] or "[]") if "prev_clauses" in keys else [],
        "prev_evidence_ids": (
            json.loads(row["prev_evidence_ids"] or "[]") if "prev_evidence_ids" in keys else []
        ),
    })
    return memory


def _save(
    session_id: str,
    viewer: dict,
    turns: list[dict],
    entities: dict,
    last_answer: str,
    prev_clauses: list[str] | None = None,
    prev_evidence_ids: list[str] | None = None,
    max_turns: int = 6,
) -> None:
    owner = session_owner(viewer)
    if not owner:                       # 无归属人不落记忆，避免匿名窗口互相串
        return
    turns = turns[-max_turns:]
    expires_at = (datetime.now() + timedelta(minutes=_ttl_minutes())).strftime(TIME_FMT)
    conn = connect()
    try:
        conn.execute(
            "insert into cs_session(session_id, user_id, role, employee_id, turns, entities,"
            " last_answer, prev_clauses, prev_evidence_ids, expires_at, updated_at)"
            " values(?,?,?,?,?,?,?,?,?,?, datetime('now','localtime'))"
            " on conflict(session_id) do update set"
            "  user_id=excluded.user_id, role=excluded.role, employee_id=excluded.employee_id,"
            "  turns=excluded.turns, entities=excluded.entities, last_answer=excluded.last_answer,"
            "  prev_clauses=excluded.prev_clauses, prev_evidence_ids=excluded.prev_evidence_ids,"
            "  expires_at=excluded.expires_at, updated_at=excluded.updated_at",
            (
                session_key(owner, session_id),
                viewer.get("user_id", ""),
                viewer.get("role", ""),
                viewer.get("employee_id", ""),
                json.dumps(turns, ensure_ascii=False),
                json.dumps(entities, ensure_ascii=False),
                last_answer,
                json.dumps(prev_clauses or [], ensure_ascii=False),
                json.dumps(prev_evidence_ids or [], ensure_ascii=False),
                expires_at,
            ),
        )
        conn.commit()
    finally:
        conn.close()


class SqliteSessionStore:
    max_turns = 6

    async def load(self, session_id: str, owner: str = "") -> dict:
        return await asyncio.to_thread(_load, session_id, owner)

    async def save(
        self,
        session_id: str,
        viewer: dict,
        turns: list[dict],
        entities: dict,
        last_answer: str,
        prev_clauses: list[str] | None = None,
        prev_evidence_ids: list[str] | None = None,
    ) -> None:
        await asyncio.to_thread(
            _save, session_id, viewer, turns, entities, last_answer,
            prev_clauses, prev_evidence_ids, self.max_turns,
        )


# 正在处理中的会话（不要锁对象，只要"谁在用"）：抢不到就直接拒绝
_BUSY: set[str] = set()
_BUSY_GUARD = threading.Lock()


def _claim(key: str) -> bool:
    with _BUSY_GUARD:
        if key in _BUSY:
            return False
        _BUSY.add(key)
        return True


@asynccontextmanager
async def session_lock(session_id: str) -> AsyncIterator[None]:
    """同一会话不允许并发两轮。不做等待：抢不到就明确告诉调用方。

    覆盖范围是「读记忆 → 跑图 → 写记忆」整段（都是 await，中间会让出循环），
    所以必须是占位而不是锁超时——否则两轮会交错读写同一份 turns。
    """
    if not _claim(session_id):
        raise SessionBusy(session_id)
    try:
        yield
    finally:
        with _BUSY_GUARD:
            _BUSY.discard(session_id)
