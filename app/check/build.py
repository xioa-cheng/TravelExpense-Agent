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
"""

from __future__ import annotations

import sqlite3
from typing import Any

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


def make_checkpointer(path: str):
    from langgraph.checkpoint.sqlite import SqliteSaver

    return SqliteSaver(sqlite3.connect(path, check_same_thread=False))


def build_check_graph(model: Any, rag: Any = None, checkpointer: Any = None):
    assert_required_columns()          # 必需列缺失就起不来，不等到运行时返回 None

    graph = StateGraph(CheckState)
    graph.add_node("understand", make_understand(model))
    graph.add_node("planner", make_planner(model))
    graph.add_node("validator", make_validator())
    graph.add_node("act", make_act(rag))
    graph.add_node("observer", make_observer())
    graph.add_node("answer", make_answer(model))
    graph.add_node("audit", make_audit())

    graph.set_entry_point("understand")
    graph.add_conditional_edges(
        "understand",
        lambda s: "answer" if s.get("unresolved") else "planner",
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

    return graph.compile(checkpointer=checkpointer)
