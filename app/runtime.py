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
      → 主链路 checkpointer + 图 + Service
      → 客服 checkpointer（独立库）+ 图 + Service
关闭顺序相反：先关图（checkpointer），再关连接池。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from langgraph.graph.state import CompiledStateGraph

from app.check.build import build_check_graph
from app.check.service import CheckService
from app.check.session import SqliteSessionStore
from app.config import get_section, resolve_path
from app.db.checkpoint import aclose_checkpointer, make_checkpointer
from app.db.config import CHECKPOINT_DB
from app.errors import RuntimeNotReady
from app.graph.build import build_graph
from app.llm.llm_client import LLMClient, aclose_shared_clients
from app.rag.rag_service import RagService
from app.services.case_service import CaseService
from app.services.decision_service import DecisionService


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


async def build_runtime() -> Runtime:
    """在运行中的事件循环里装配全部组件。"""
    rag = RagService()
    llm = LLMClient()                      # 真模型，无 key 时明确报错，不降级成 mock

    main_checkpointer = await make_checkpointer(CHECKPOINT_DB)
    graph = build_graph(rag, llm, main_checkpointer)

    # 只读核对客服：独立库、独立 checkpointer、独立图。主链路不引用它。
    check_checkpointer = await make_checkpointer(
        str(resolve_path(get_section("check")["checkpoint_db"]))
    )
    check_graph = build_check_graph(llm, rag, check_checkpointer)

    return Runtime(
        rag=rag,
        llm=llm,
        graph=graph,
        case_service=CaseService(graph),
        decision_service=DecisionService(graph),
        check_graph=check_graph,
        check_service=CheckService(graph=check_graph, store=SqliteSessionStore()),
        main_checkpointer=main_checkpointer,
        check_checkpointer=check_checkpointer,
    )


async def aclose_runtime(runtime: Runtime | None) -> None:
    """逆序释放：先关 checkpoint 连接，再关 HTTP 连接池。"""
    if runtime is None:
        return
    await aclose_checkpointer(runtime.main_checkpointer)
    await aclose_checkpointer(runtime.check_checkpointer)
    await aclose_shared_clients()


_runtime: Runtime | None = None


def set_runtime(runtime: Runtime | None) -> None:
    global _runtime
    _runtime = runtime


def get_runtime() -> Runtime:
    if _runtime is None:
        raise RuntimeNotReady("服务尚未就绪（运行期组件还没装配完成），请稍后重试")
    return _runtime
