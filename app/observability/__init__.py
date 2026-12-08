# -*- coding: utf-8 -*-
"""可观测性薄壳：业务代码只认这几个函数，不 import langsmith。

    load_local_env()       启动时把 .env.local 的 key 读进环境（不覆盖已有变量）
    bootstrap_env()        给不经过 agent_context 的入口（评测/脚本）一个默认目标
    warm_up()              启动预热 client（建 Client 会同步探一次服务端能力）
    agent_context(agent, identity=cfg)
                           在图入口圈定上报目标，并建业务根 run（图 run 挂到它下面）
    graph_config(...)      给 graph.ainvoke 的 config 挂上 run 身份
    span(...)              给单个函数套一个 run（RAG 检索用它）
    llm_run(payload)       给一次模型调用套一个 run_type=llm 的子 run
    annotate_current_run() 给当前 run 补运行期元数据（索引版本、命中数）
    aflush_tracing()       关停时把队列推完，否则最后一批 run 丢失
    status()               给 /health 用：每个 agent 报不报、报去哪、为什么

分区靠 `agent_context`：Client 是进程级单例，只配环境变量会让两条业务线
共用同一个 key 与 project，界面上混成一团。
"""
from app.observability.tracing import (
    CHECK,
    MAIN,
    aflush_tracing,
    agent_context,
    annotate_current_run,
    bootstrap_env,
    flush_tracing,
    graph_config,
    llm_run,
    load_local_env,
    span,
    status,
    warm_up,
)

__all__ = [
    "CHECK",
    "MAIN",
    "aflush_tracing",
    "agent_context",
    "annotate_current_run",
    "bootstrap_env",
    "flush_tracing",
    "graph_config",
    "llm_run",
    "load_local_env",
    "span",
    "status",
    "warm_up",
]
