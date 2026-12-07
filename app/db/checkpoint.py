# -*- coding: utf-8 -*-
"""LangGraph checkpointer：AsyncSqliteSaver 自管 checkpoint 表，不手写表结构。

按 thread_id = case_id 隔离图状态；生产换 PostgresSaver 只改这里。

**为什么必须是异步版**：图的入口是 `ainvoke`，同步 SqliteSaver 在异步执行路径下
会被包成线程调用，每次读写 checkpoint 都多一次线程切换；更重要的是异步图
（节点里有 await）配同步 saver 时，LangGraph 会在事件循环与工作线程之间来回
搬状态，interrupt/resume 的时序变得难以推理。统一成 async saver 后，
「一次请求 = 一个协程」这条线是完整的。

必须在**运行中的事件循环里**创建（aiosqlite 会起后台线程并绑定该循环），
所以这里只提供工厂，不提供模块级单例——由 lifespan 构造、由 lifespan 关闭。
"""

from __future__ import annotations

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver


async def make_checkpointer(path: str) -> AsyncSqliteSaver:
    """打开 checkpoint 库并建表；调用方负责在退出时 `aclose_checkpointer`。"""
    saver = AsyncSqliteSaver(aiosqlite.connect(str(path)))
    await saver.setup()
    return saver


async def aclose_checkpointer(saver: AsyncSqliteSaver | None) -> None:
    """关闭底层 aiosqlite 连接（幂等）。"""
    if saver is None:
        return
    conn = getattr(saver, "conn", None)
    if conn is not None:
        await conn.close()
