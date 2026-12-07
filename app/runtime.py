# -*- coding: utf-8 -*-
"""运行期装配：一个进程一份，由 lifespan 构造、由 lifespan 关闭。

为什么不在模块顶层直接建（改造前就是那么做的）：
异步 checkpointer（aiosqlite）与异步连接池（httpx.AsyncClient）都要绑定到
**正在运行的事件循环**。在 import 期创建它们，等于在没有循环的时候绑定，
换 worker / 换测试循环就会炸。把装配整体搬进 lifespan 后，"就绪"成了一个
有明确边界的状态：`get_runtime()` 拿不到就返回 503，而不是 AttributeError。

装配顺序是有依赖的：
    RagService（读离线索引，任何一步之前先失败最好）
      → LLMClient（无 key 直接抛，不降级）
      → Redis（连不上只降级，不阻塞启动：客服是旁路功能）
      → 主链路 checkpointer（落盘，resume 依赖）+ 图 + Service
      → 客服图 + Service（**不落盘**：State 只活一个 run，见 check/build.py）
关闭顺序相反：先关图（checkpointer），再关 HTTP 连接池，最后关 Redis。

两个 checkpointer 的取舍不同，值得记一句：
- 主链路 `thread_id=case_id`，一张单可能挂起几天等人批，**必须落盘**，
  否则重启后 pending 全部丢失、单据再也推不动；
- 客服 `thread_id=run_id`，问完就结束，**必须不落盘**，否则只增不减。
  这不是配置差异，是两种不同的数据生命周期，所以两者用的不是同一个类。

Redis 的装配位置刻意在 Service 之前：`CheckService` 的 store 与 lock 是构造参数，
换后端只影响这两行，业务代码（app/check/service.py）一个字不用改。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from langgraph.graph.state import CompiledStateGraph

from app.check.build import build_check_graph
from app.check.redis_store import (
    RedisBreaker,
    RedisSessionLock,
    RedisSessionStore,
    aclose_redis,
    connect_redis,
)
from app.check.service import CheckService
from app.check.session import SqliteSessionStore, session_lock
from app.config import get_section
from app.db.checkpoint import aclose_checkpointer, make_checkpointer
from app.db.config import CHECKPOINT_DB
from app.errors import RuntimeNotReady
from app.graph.build import build_graph
from app.llm.llm_client import LLMClient, aclose_shared_clients
from app.rag.rag_service import RagService
from app.services.case_service import CaseService
from app.services.decision_service import DecisionService

_log = logging.getLogger(__name__)

DEFAULT_SESSION_TTL_MINUTES = 120


@dataclass
class Runtime:
    rag: RagService
    llm: LLMClient
    graph: CompiledStateGraph
    case_service: CaseService
    decision_service: DecisionService
    check_graph: CompiledStateGraph
    check_service: CheckService
    main_checkpointer: Any = None
    check_checkpointer: Any = None
    redis: Any = None
    memory_backend: str = "sqlite"


def _redis_settings() -> dict:
    try:
        return dict(get_section("redis"))
    except KeyError:                       # 老配置没有 redis 段：按"未配"处理
        return {}


def _session_ttl_seconds() -> int:
    try:
        minutes = int(get_section("check").get("session_ttl_minutes", DEFAULT_SESSION_TTL_MINUTES))
    except (KeyError, TypeError, ValueError):
        minutes = DEFAULT_SESSION_TTL_MINUTES
    return max(60, minutes * 60)


def _memory_backends(client, settings: dict) -> tuple[Any, Any, str]:
    """选短期记忆后端。Redis 连不上就整套回落 SQLite，不混搭。

    为什么"整套"而不是"存储用 Redis、锁用本地"：连不上 Redis 时，锁的远程
    那一半本来也没有意义，混搭只会增加一条要解释的路径。
    """
    if client is None:
        return SqliteSessionStore(), session_lock, "sqlite"

    breaker = RedisBreaker(
        threshold=int(settings.get("breaker_threshold", 3)),
        cooldown=float(settings.get("breaker_cooldown", 10)),
    )
    prefix = str(settings.get("key_prefix", "cs:"))
    ttl = _session_ttl_seconds()
    store = RedisSessionStore(
        client, fallback=SqliteSessionStore(), ttl_seconds=ttl, prefix=prefix, breaker=breaker
    )
    lock = RedisSessionLock(
        client,
        ttl_seconds=int(settings.get("lock_ttl_seconds", 120)),
        prefix=prefix,
        breaker=breaker,
    )
    return store, lock, "redis"


async def build_runtime() -> Runtime:
    """在运行中的事件循环里装配全部组件。"""
    rag = RagService()
    llm = LLMClient()                      # 真模型，无 key 时明确报错，不降级成 mock

    settings = _redis_settings()
    redis_client = await connect_redis(
        str(settings.get("url") or ""),
        connect_timeout=float(settings.get("connect_timeout", 0.3)),
        socket_timeout=float(settings.get("socket_timeout", 0.3)),
    )
    if settings.get("url") and redis_client is None:
        # 配了却连不上：不阻塞启动，但必须让人看见，否则会以为记忆在 Redis 里
        _log.error(
            "Redis 配置为 %s 但连接失败，短期记忆与会话互斥降级为进程内 SQLite；"
            "起服务：docker compose up -d redis",
            settings.get("url"),
        )

    store, lock, backend = _memory_backends(redis_client, settings)

    main_checkpointer = await make_checkpointer(CHECKPOINT_DB)
    graph = build_graph(rag, llm, main_checkpointer)

    # 只读核对客服：独立图，checkpointer 由图内部默认给内存版。
    # 这里刻意不传 checkpointer —— 客服不存在"重启后接着跑"的场景，
    # 落盘只会把 run 级别的临时 State 变成永久数据（见 check/build.py）。
    check_graph = build_check_graph(llm, rag)

    return Runtime(
        rag=rag,
        llm=llm,
        graph=graph,
        case_service=CaseService(graph),
        decision_service=DecisionService(graph),
        check_graph=check_graph,
        check_service=CheckService(graph=check_graph, store=store, lock=lock),
        main_checkpointer=main_checkpointer,
        check_checkpointer=check_graph.checkpointer,
        redis=redis_client,
        memory_backend=backend,
    )


async def aclose_runtime(runtime: Runtime | None) -> None:
    """逆序释放：先关 checkpoint 连接，再关 HTTP 连接池与 Redis。

    客服的 InMemorySaver 没有连接可关（数据在进程内存里），因此不在这里处理。
    """
    if runtime is None:
        return
    await aclose_checkpointer(runtime.main_checkpointer)
    await aclose_shared_clients()
    await aclose_redis(runtime.redis)


_runtime: Runtime | None = None


def set_runtime(runtime: Runtime | None) -> None:
    global _runtime
    _runtime = runtime


def get_runtime() -> Runtime:
    if _runtime is None:
        raise RuntimeNotReady("服务尚未就绪（运行期组件还没装配完成），请稍后重试")
    return _runtime
