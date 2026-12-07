# -*- coding: utf-8 -*-
"""短期记忆：会话级，一个会话一份。

V1 用 SQLite（`cs_session`），接口留出，V2 换 Redis 只改装配一行。
存什么：最近几轮原文、已确认实体、上一轮结论。
不存什么：完整 prompt、全量工具返回（那些在 evidence 表里按 id 取）。

会话锁是进程内的（`shortcut: 单进程会话锁, 多副本部署时换 Redis SET NX`）。
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol

from app.db.check_store import connect


class SessionBusy(Exception):
    """同一会话上一轮还没结束。"""


class SessionStore(Protocol):
    def load(self, session_id: str) -> dict: ...
    def save(self, session_id: str, viewer: dict, turns: list[dict], entities: dict, last_answer: str) -> None: ...


class SqliteSessionStore:
    max_turns = 6

    def load(self, session_id: str) -> dict:
        conn = connect()
        try:
            row = conn.execute("select * from cs_session where session_id=?", (session_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            return {"turns": [], "entities": {}, "last_answer": ""}
        return {
            "turns": json.loads(row["turns"] or "[]"),
            "entities": json.loads(row["entities"] or "{}"),
            "last_answer": row["last_answer"] or "",
        }

    def save(self, session_id: str, viewer: dict, turns: list[dict], entities: dict, last_answer: str) -> None:
        turns = turns[-self.max_turns:]
        conn = connect()
        try:
            conn.execute(
                "insert into cs_session(session_id, user_id, role, employee_id, turns, entities, last_answer, updated_at)"
                " values(?,?,?,?,?,?,?, datetime('now','localtime'))"
                " on conflict(session_id) do update set"
                "  user_id=excluded.user_id, role=excluded.role, employee_id=excluded.employee_id,"
                "  turns=excluded.turns, entities=excluded.entities, last_answer=excluded.last_answer,"
                "  updated_at=excluded.updated_at",
                (
                    session_id,
                    viewer.get("user_id", ""),
                    viewer.get("role", ""),
                    viewer.get("employee_id", ""),
                    json.dumps(turns, ensure_ascii=False),
                    json.dumps(entities, ensure_ascii=False),
                    last_answer,
                ),
            )
            conn.commit()
        finally:
            conn.close()


_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


@contextmanager
def session_lock(session_id: str) -> Iterator[None]:
    """同一会话不允许并发两轮。不做等待：抢不到就明确告诉调用方。"""
    with _LOCKS_GUARD:
        lock = _LOCKS.setdefault(session_id, threading.Lock())
    if not lock.acquire(blocking=False):
        raise SessionBusy(session_id)
    try:
        yield
    finally:
        lock.release()


