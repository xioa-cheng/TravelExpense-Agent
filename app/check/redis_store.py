# -*- coding: utf-8 -*-
"""Redis 版短期记忆 + 跨进程会话互斥。

只做两件事，不做结果缓存、不做分布式限流：

1. `RedisSessionStore` —— `cs_session` 的热存。读一次 GET、写一次 SETEX，
   TTL 交给 Redis 原生（与 `check.session_ttl_minutes` 同值）。
2. `RedisSessionLock` —— `SET NX EX` 抢位，Lua 比对 token 后删，
   持有期间每 1/3 TTL 续租一次。

四条纪律：

① **超时必须短。** redis-py 的 `socket_timeout` 缺省是 None，等于跟着 TCP 层
   慢慢等（分钟级）。这里压到 0.3s：Redis 在同机房也会抖，宁可立刻降级，
   也不要让一次提问被基础组件拖死。

② **熔断不是为了省那 0.3s，是为了不让"降级"变成"每个请求先等 0.3s 再降级"。**
   连续 N 次失败后冷却 C 秒，期间直接走降级路径；冷却结束只放一个探针。

③ **降级要正确，不只是"能跑"。** 存储降级到 SQLite（`save` 一直双写，见下），
   锁降级到进程内占位集合。

④ **锁的顺序不能反：先占本地，再抢 Redis。**
   反过来会留下一个真实的破口：A 持有 Redis 锁 → Redis 宕 → B 走降级路径
   拿到本地锁 → 同一会话两轮并发读写同一份 turns。先占本地则"本进程内不并发"
   永远成立；Redis 挂掉失去的只有跨进程互斥，而单副本部署下那本来就是不存在的
   能力（README"已知边界"里那条写的就是这个）。

**为什么双写而不是纯 Redis**：`cs.db.cs_session` 从"主存"降级为"冷备 + 可查"。
Redis 抖动的窗口里短期记忆不丢；排查时也还能在库里看到上一轮到底记了什么。
读路径 Redis 优先、miss 回源 SQLite——降级期间只写进了 SQLite 的那一轮，
下一轮照样接得上。写顺序是先 SQLite（必成路径）后 Redis（尽力而为），
所以 Redis 故障不会让一次提问失败。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager, suppress
from collections.abc import AsyncIterator

from app.check.session import (
    MAX_TURNS,
    SessionBusy,
    SessionStore,
    SqliteSessionStore,
    claim_local,
    empty_memory,
    release_local,
    session_key,
    session_owner,
)

_log = logging.getLogger(__name__)

# 比对 token 再删：锁可能已因 TTL 过期被别的进程抢走，此时不能删别人的锁。
_RELEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

# 续租同样要验持有者：否则一个已被 TTL 收走的旧持有者会把新持有者的锁续下去。
_RENEW = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('pexpire', KEYS[1], ARGV[2])
end
return 0
"""


class RedisBreaker:
    """一个 Redis 连接一个熔断器，存储与锁共用（健康度本来就是同一个东西）。

    半开：冷却结束只放一个探针；探针成功即完全复位，失败则重新冷却。
    `failures` 在复位时清零，所以"偶发一次抖动"不会累积成熔断。
    """

    def __init__(self, *, threshold: int = 3, cooldown: float = 10.0) -> None:
        self.threshold = max(1, int(threshold))
        self.cooldown = max(0.0, float(cooldown))
        self.failures = 0
        self.opened_at = 0.0

    @property
    def open(self) -> bool:
        return self.failures >= self.threshold

    def allow(self) -> bool:
        if not self.open:
            return True
        return (time.monotonic() - self.opened_at) >= self.cooldown

    def ok(self) -> None:
        self.failures = 0
        self.opened_at = 0.0

    def fail(self) -> None:
        self.failures += 1
        if self.open:
            # 每次半开探针失败都重新计时，避免冷却期内被反复试探打穿
            self.opened_at = time.monotonic()

    def describe(self) -> dict:
        return {
            "state": "open" if self.open else "closed",
            "failures": self.failures,
            "cooldown_left": (
                max(0.0, self.cooldown - (time.monotonic() - self.opened_at)) if self.open else 0.0
            ),
        }


def _decode(raw: str | bytes) -> dict:
    """只取记忆的五个字段；格式坏掉当空会话，不让一条脏数据毒死整轮对话。"""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return empty_memory()
    if not isinstance(data, dict):
        return empty_memory()
    memory = empty_memory()
    if isinstance(data.get("turns"), list):
        memory["turns"] = data["turns"]
    if isinstance(data.get("entities"), dict):
        memory["entities"] = data["entities"]
    if isinstance(data.get("last_answer"), str):
        memory["last_answer"] = data["last_answer"]
    for key in ("prev_clauses", "prev_evidence_ids"):
        if isinstance(data.get(key), list):
            memory[key] = [str(x) for x in data[key]]
    return memory


class RedisSessionStore:
    """短期记忆热存。接口与 `SqliteSessionStore` 完全一致，装配时互换即可。"""

    max_turns = MAX_TURNS

    def __init__(
        self,
        client,
        *,
        fallback: SessionStore | None = None,
        ttl_seconds: int = 7200,
        prefix: str = "cs:",
        breaker: RedisBreaker | None = None,
    ) -> None:
        self.client = client
        self.fallback = fallback or SqliteSessionStore()
        self.ttl_seconds = max(60, int(ttl_seconds))
        self.prefix = prefix
        self.breaker = breaker or RedisBreaker()

    def key(self, owner: str, session_id: str) -> str:
        return f"{self.prefix}sess:{session_key(owner, session_id)}"

    async def load(self, session_id: str, owner: str = "") -> dict:
        if not owner:
            return empty_memory()
        if self.breaker.allow():
            try:
                raw = await self.client.get(self.key(owner, session_id))
                self.breaker.ok()
                if raw:
                    return _decode(raw)
                # raw is None：Redis 里确实没有这一轮。可能是首次，也可能是
                # 上一轮正赶上 Redis 不可用、只写进了 SQLite —— 交给回源判断。
            except Exception as exc:
                self.breaker.fail()
                _log.warning(
                    "Redis 读会话失败，回落 SQLite（%s: %s）", type(exc).__name__, str(exc)[:120]
                )
        return await self.fallback.load(session_id, owner)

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
        owner = session_owner(viewer)
        if not owner:                        # 无归属人不落记忆，避免匿名窗口互相串
            return

        # 再截一次：service 层（CheckService._save）已经截过，这里防的是"将来换个
        # 调用方忘了截"。两个后端必须拿到同一份列表——否则 Redis 会按未截断的
        # 那份一直涨，与冷备的轮数永远差一截（第 7 轮起 Redis=7、SQLite=6）。
        turns = list(turns)[-self.max_turns:]

        # 冷备先写：它是必成路径（磁盘写），失败就是真故障，不吞。
        await self.fallback.save(
            session_id, viewer, turns, entities, last_answer, prev_clauses, prev_evidence_ids
        )

        if not self.breaker.allow():
            return
        payload = {
            "turns": turns,
            "entities": entities,
            "last_answer": last_answer,
            "prev_clauses": prev_clauses or [],
            "prev_evidence_ids": prev_evidence_ids or [],
            "meta": {
                "user_id": viewer.get("user_id", ""),
                "role": viewer.get("role", ""),
                "employee_id": viewer.get("employee_id", ""),
            },
        }
        try:
            await self.client.setex(
                self.key(owner, session_id),
                self.ttl_seconds,
                json.dumps(payload, ensure_ascii=False),
            )
            self.breaker.ok()
        except Exception as exc:
            self.breaker.fail()
            _log.warning(
                "Redis 写会话失败，仅保留 SQLite 冷备（%s: %s）",
                type(exc).__name__,
                str(exc)[:120],
            )

    def describe(self) -> dict:
        return {"backend": "redis", "ttl_seconds": self.ttl_seconds, "redis": self.breaker.describe()}


class RedisSessionLock:
    """跨进程会话互斥。用法与 `session_lock` 一致：`async with locker(key):`。

    抢不到立刻抛 `SessionBusy`（不做等待），语义与改造前一致。
    """

    def __init__(
        self,
        client,
        *,
        ttl_seconds: int = 120,
        prefix: str = "cs:",
        breaker: RedisBreaker | None = None,
        renew: bool = True,
    ) -> None:
        self.client = client
        self.ttl_seconds = max(5, int(ttl_seconds))
        self.prefix = prefix
        self.breaker = breaker or RedisBreaker()
        self.renew = renew

    def __call__(self, key: str):
        return self._hold(key)

    async def _renew_loop(self, remote_key: str, token: str) -> None:
        """每 1/3 TTL 续一次。拿不回锁就安静退出——本地锁仍在守着本进程。"""
        interval = max(1.0, self.ttl_seconds / 3)
        while True:
            await asyncio.sleep(interval)
            try:
                still_mine = await self.client.eval(_RENEW, 1, remote_key, token, self.ttl_seconds * 1000)
            except asyncio.CancelledError:
                raise
            except Exception:
                return
            if not still_mine:
                return
            self.breaker.ok()

    @asynccontextmanager
    async def _hold(self, key: str) -> AsyncIterator[None]:
        # 顺序见模块注释④：本地先占，保证"本进程内不并发"这个不变量永真
        if not claim_local(key):
            raise SessionBusy(key)

        remote_key = f"{self.prefix}lock:{key}"
        token = uuid.uuid4().hex
        attempted = False
        acquired = False
        error: Exception | None = None
        renewer: asyncio.Task | None = None

        try:
            if self.breaker.allow():
                attempted = True
                try:
                    acquired = bool(
                        await self.client.set(remote_key, token, nx=True, ex=self.ttl_seconds)
                    )
                except Exception as exc:
                    error = exc

            if error is not None:
                self.breaker.fail()
                _log.warning(
                    "Redis 抢锁失败，降级为仅进程内互斥（%s: %s）",
                    type(error).__name__,
                    str(error)[:120],
                )
            elif attempted and not acquired:
                raise SessionBusy(key)       # 别的进程正在处理同一会话
            elif acquired:
                self.breaker.ok()
                if self.renew:
                    renewer = asyncio.create_task(self._renew_loop(remote_key, token))

            yield
        finally:
            if renewer is not None:
                renewer.cancel()
                with suppress(asyncio.CancelledError):
                    await renewer
            if acquired:
                try:
                    await self.client.eval(_RELEASE, 1, remote_key, token)
                except Exception as exc:
                    # 删不掉就等 TTL：这轮已经跑完，最坏是那个会话短暂多等一会儿
                    _log.warning("释放 Redis 锁失败，将由 TTL 兜底（%s）", str(exc)[:120])
            release_local(key)

    def describe(self) -> dict:
        return {"backend": "redis", "ttl_seconds": self.ttl_seconds, "redis": self.breaker.describe()}


async def connect_redis(
    url: str,
    *,
    connect_timeout: float = 0.3,
    socket_timeout: float = 0.3,
):
    """连上并 PING 一次；连不上返回 None（由调用方降级），不抛异常。

    启动期连不上不算致命：客服是旁路功能，Redis 没起不该让整个服务起不来。
    但要把话说明白——调用方负责打 ERROR 日志，不要安静降级。
    """
    if not url:
        return None
    try:
        from redis.asyncio import Redis
    except ImportError:                      # 没装 redis：与"没配"等价
        _log.warning("未安装 redis 客户端，短期记忆使用 SQLite")
        return None

    client = Redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=connect_timeout,
        socket_timeout=socket_timeout,
        health_check_interval=30,
    )
    try:
        await client.ping()
    except Exception as exc:
        _log.warning("Redis 连接失败（%s: %s），本次运行降级到 SQLite", type(exc).__name__, str(exc)[:120])
        await aclose_redis(client)
        return None
    return client


async def aclose_redis(client) -> None:
    if client is None:
        return
    closer = getattr(client, "aclose", None) or getattr(client, "close", None)
    if closer is None:
        return
    try:
        await closer()
    except Exception as exc:                 # 关不掉不影响进程退出，记录即可
        _log.debug("关闭 Redis 连接异常：%s", str(exc)[:120])
