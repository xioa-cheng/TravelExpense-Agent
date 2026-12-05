# -*- coding: utf-8 -*-
"""会话锁：没有 Redis 时用一张表实现 SETNX + EXPIRE。

为什么必须有锁：员工快速连发两条消息，两个请求会同时读到同一个 `pending_action`，
一个确认建单、一个取消，状态直接错乱。这不是性能问题，是正确性问题。

三个刻意的选择：
- 先删过期再插 —— 否则一次异常退出会让会话永久锁死；
- 抢不到返回 False 而不排队 —— 排队对用户表现为"卡住了"，比明确报错更糟；
- 锁的粒度是会话不是用户 —— 同一个人开两个标签页是两条独立会话。
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.cs.store.base import CS_IS_SQLITE, cs_session_scope


def try_lock(session_id: str, owner: str, ttl_seconds: int = 30) -> bool:
    """尝试获取会话锁。拿到返回 True，拿不到返回 False。"""
    now = datetime.utcnow()
    expires = now + timedelta(seconds=ttl_seconds)
    try:
        with cs_session_scope() as s:
            s.execute(text("DELETE FROM cs_session_lock WHERE expires_at < :now"), {"now": now})
            s.execute(
                text(
                    "INSERT INTO cs_session_lock(session_id, owner, expires_at) "
                    "VALUES (:sid, :owner, :exp)"
                ),
                {"sid": session_id, "owner": owner, "exp": expires},
            )
        return True
    except IntegrityError:
        # 主键冲突 = 已有人持锁
        return False


def release_lock(session_id: str, owner: str) -> None:
    """释放锁。只释放自己持有的那把（owner 不匹配就不动）。"""
    with cs_session_scope() as s:
        s.execute(
            text("DELETE FROM cs_session_lock WHERE session_id = :sid AND owner = :owner"),
            {"sid": session_id, "owner": owner},
        )


def lock_stats() -> dict:
    """自测用：当前未被清理的锁行数。"""
    with cs_session_scope() as s:
        row = s.execute(text("SELECT COUNT(*) FROM cs_session_lock")).scalar_one()
    return {"rows": int(row), "sqlite": CS_IS_SQLITE}
