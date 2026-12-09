# -*- coding: utf-8 -*-
"""七节点单图：三个回退点，一个出口。

    Understand ─(缺单号)─→ 追问（Answer）→ End
        │
        └→ Planner → Validator ─(计划有误)─→ Planner
                        │
                        └→ Act → Observer ─(need_replan)─→ Planner
                                    │
                                    └→ Answer → Audit → End

循环由 State 里的预算封顶，不由模型决定何时停。`need_user_input` 与
`terminal_failed` 都在当轮结束，图里没有 interrupt，也就不需要 resume 语义。

全图 async：节点一律 async def，由 `await graph.ainvoke(...)` 驱动。
同步节点在 ainvoke 下会被丢进线程池，纯代码节点（validator/observer）白付
一次线程切换，所以也写成 async def。

**checkpointer 默认是内存版，这是刻意的**：客服的 thread_id 是 run_id，
一次提问一个，没有任何跨 run 的 resume 需求（上下文靠短期记忆接）。
落盘在这里是纯成本：每问一句留一份除了崩溃现场之外没人会读的 State，
攒久了就是几十 MB 的死数据。真正要留痕的东西已经在 `cs_trace`（节点动作）
与 `cs_evidence`（工具返回快照）里了，且是结构化可查的。
内存版由 `CheckService` 在 run 结束时 `adelete_thread` 释放，不会无限涨。
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, StateGraph

from app.check.gateway import assert_required_columns
from app.check.nodes.act import make_act
from app.check.nodes.answer import make_answer
from app.check.nodes.audit import make_audit
from app.check.nodes.observer import make_observer, route_after_observer
from app.check.nodes.planner import make_planner
from app.check.nodes.understand import make_understand
from app.check.nodes.validator import make_validator, route_after_validator
from app.check.state import CheckState


def build_check_graph(model: Any, rag: Any = None, checkpointer: Any = None):
    # 必需列缺失就起不来，不等到运行时返回 None。启动期同步执行是刻意的：
    # 宁可挡住启动，也不要带着错 schema 对外服务。
    assert_required_columns()

    graph = StateGraph(CheckState)
    graph.add_node("understand", make_understand(model))
    graph.add_node("planner", make_planner(model))
    graph.add_node("validator", make_validator())
    graph.add_node("act", make_act(rag))
    graph.add_node("observer", make_observer(model))
    graph.add_node("answer", make_answer(model))
    graph.add_node("audit", make_audit())

    graph.set_entry_point("understand")
    # 三种直达 Answer 的情况：① 缺单号要追问；② 模型写好一句回应的社交类意图。
    # 后者不再空跑 planner→validator→act→observer 四个节点（原来闲聊也走一整圈，
    # 既烧预算又让答案绕回写死的 HELP）。
    graph.add_conditional_edges(
        "understand",
        lambda s: "answer" if (s.get("unresolved") or s.get("answer_text")) else "planner",
        {"answer": "answer", "planner": "planner"},
    )
    graph.add_edge("planner", "validator")
    graph.add_conditional_edges(
        "validator", route_after_validator, {"planner": "planner", "act": "act"}
    )
    graph.add_edge("act", "observer")
    graph.add_conditional_edges(
        "observer", route_after_observer, {"planner": "planner", "answer": "answer"}
    )
    graph.add_edge("answer", "audit")
    graph.add_edge("audit", END)

    # checkpointer=None 时用内存版：客服的 State 只需活一个 run（见模块 docstring）。
    # 传 None 而不是"让调用方自己造一个"，是为了让默认行为就是对的——
    # 忘了传的后果不该是"悄悄往磁盘上写死数据"。
    return graph.compile(checkpointer=checkpointer or InMemorySaver())
