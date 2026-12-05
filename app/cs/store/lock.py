# -*- coding: utf-8 -*-
"""会话锁：Redis `SET NX EX` 优先，没有 Redis 回落 `cs.session_lock` 表。

为什么必须有锁：员工快速连发两条消息，两个请求会同时读到同一个 `pending_action`，
一个确认建单、一个取消，状态直接错乱。这不是性能问题，是正确性问题。

为什么两种实现都留着：
  Redis 更好（原子、自带 TTL、没有写放大），但它是**外部依赖**。
  "删掉 cs.db，报销照常跑" 是这套子系统的底线；这条底线不该因为
  Redis 没起就变成"客服不可用"。所以表锁是**降级**，不是故障路径。

三个刻意的选择：
- 先删过期再插 —— 否则一次异常退出会让会话永久锁死；
- 抢不到返回 False 而不排队 —— 排队对用户表现为"卡住了"，比明确报错更糟；
- 锁的粒度是会话不是用户 —— 同一个人开两个标签页是两条独立会话。

一个容易写错的点：Redis 说"已有人持锁"时**不能**再回落到表锁。
那时两个后端都没锁住，等于把互斥拆了；只有 Redis **连不上**才回落。
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.cs.store.base import CS_IS_SQLITE, cs_session_scope

DEFAULT_TTL = 120          # 一轮对话的合理上限；超过这么久没结束本身就是故障

# 释放时比对 owner 再删：不比对会把别人刚抢到的锁删掉。
_RELEASE_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('del', KEYS[1])
end
return 0
"""


def redis_url() -> str:
    """Redis 地址。空字符串 = 不用 Redis（回落表锁）。"""
    url = os.getenv("CS_REDIS_URL")
    if url is None:
        from app.config import get_section
        try:
            url = str(get_section("cs").get("redis_url") or "")
        except Exception:
            url = ""
    return (url or "").strip()


def lock_ttl() -> int:
    raw = os.getenv("CS_LOCK_TTL")
    if raw:
        try:
            return max(int(raw), 5)
        except ValueError:
            pass
    return DEFAULT_TTL


def _client():
    """拿到 Redis 客户端；没配置或连不上都返回 None（调用方据此回落）。"""
    url = redis_url()
    if not url:
        return None
    try:
        import redis          # 延迟导入：没装包也不该在 import 期就炸
        return redis.Redis.from_url(url, socket_connect_timeout=0.3,
                                    socket_timeout=0.5, decode_responses=True)
    except Exception:
        return None


def backend() -> str:
    """当前实际生效的锁后端。health 与自测都读这个，别让人靠猜。"""
    r = _client()
    if r is None:
        return "table"
    try:
        r.ping()
        return "redis"
    except Exception:
        return "table"


def try_lock(session_id: str, owner: str, ttl_seconds: int | None = None) -> bool:
    """尝试获取会话锁。拿到返回 True，拿不到返回 False。"""
    ttl = ttl_seconds or lock_ttl()
    r = _client()
    if r is not None:
        try:
            got = bool(r.set(f"cs:lock:{session_id}", owner, nx=True, ex=ttl))
        except Exception:
            got = None                     # 连不上 → 回落表锁
        if got is True:
            return True
        if got is False:
            return False                   # 真有人持锁，不许回落
    return _table_try_lock(session_id, owner, ttl)


def release_lock(session_id: str, owner: str) -> None:
    """释放锁。只释放自己持有的那把（owner 不匹配就不动）。

    两个后端都尝试一次：本次到底是哪个后端加的锁，调用方不记录也能释放干净。
    没配 Redis 时不会产生额外调用。
    """
    r = _client()
    if r is not None:
        try:
            r.eval(_RELEASE_LUA, 1, f"cs:lock:{session_id}", owner)
        except Exception:
            pass
    _table_release_lock(session_id, owner)


# ---------------------------------------------------------------------------
# 表实现（降级路径）
# ---------------------------------------------------------------------------
def _table_try_lock(session_id: str, owner: str, ttl_seconds: int) -> bool:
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


def _table_release_lock(session_id: str, owner: str) -> None:
    with cs_session_scope() as s:
        s.execute(
            text("DELETE FROM cs_session_lock WHERE session_id = :sid AND owner = :owner"),
            {"sid": session_id, "owner": owner},
        )


def lock_stats() -> dict:
    """自测与 /cs/health 用：说明当前用的是哪个后端、表里还剩几把锁。"""
    out = {"backend": "table", "rows": 0, "sqlite": CS_IS_SQLITE}
    try:
        with cs_session_scope() as s:
            out["rows"] = int(s.execute(text("SELECT COUNT(*) FROM cs_session_lock")).scalar_one())
    except Exception:
        pass
    out["backend"] = backend()
    return out
