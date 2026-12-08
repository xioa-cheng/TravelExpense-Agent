# -*- coding: utf-8 -*-
"""LangGraph 父图构建：10 节点 + 普通边 + 条件边 + interrupt + checkpointer。

N3 拆为 N3a(compute)/N3b(confirm)，N5 拆为 N5a(compute)/N5b(confirm)：
compute 无 interrupt，resume 时不重跑；confirm 只含 interrupt，从 state 读摘要。
对外只暴露 build_graph(rag, llm, checkpointer) -> CompiledStateGraph。

**全图 async**：节点一律 async def，由 `await graph.ainvoke(...)` 驱动。
同步节点在 ainvoke 下会被丢进线程池执行——白付一次线程切换，还让
`interrupt()` 的上下文传递多绕一层。纯规则节点也写成 async def，只为消掉这层开销。
条件边/路由函数仍是同步纯函数（只读 state 做判断），LangGraph 不要求它们异步。
Service 用 ainvoke(input, config) / ainvoke(Command(resume=...), config)
驱动，thread_id = case_id。图不 import DAO、不碰 DB、不直连向量库/具体模型客户端。
"""

from __future__ import annotations

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from app.graph.nodes import (
    n1, n2, n3_compute, n3_confirm, n4,
    n5_compute, n5_confirm, n6, n7, n8,
)
from app.graph.state import ReimbursementState
from app.models.schemas import LLMClient, RagService


# 条件边只读人工决策字段与纯规则字段；ai_* / rag_trace / tool_trace 不参与路由
def route_n1(state: ReimbursementState) -> str:
    return "N2" if state.get("trip_approved") else END


def route_n3(state: ReimbursementState) -> str:
    """N3 三种动作各有去向，别的值一律终止——不猜"大概是继续"。

    白名单在入口（`models/decision.py` 的 NODE_ACTIONS）已经拦过一次，这里是
    第二道：老 checkpoint 里的历史值、内部直接驱动图的脚本都从这里过。判据用
    "是不是通过"，而不是"是不是等于 return"——后者会把任何未知值当成放行。
    """
    decision = state.get("precheck_decision")
    if decision == "return":
        return "N2"
    if decision in ("pass", "adjust"):
        return "N4"
    return END


def route_n4(state: ReimbursementState) -> str:
    if state.get("project_confirmed"):
        return "N5"
    return "N5" if state.get("project_allocation") else END  # partial 先核金额；pending 终止


def route_n5(state: ReimbursementState) -> str:
    return END if state.get("has_blocking_issue") else "N6"


def route_n6(state: ReimbursementState) -> str:
    if not state.get("department_approved"):
        return END
    amount = state.get("calculated_cents", 0) or 0
    if amount > 500_000 and not state.get("additional_approved"):
        return END
    return "N7"


def route_n7(state: ReimbursementState) -> str:
    return "N8" if state.get("payment_batch_eligible") else END  # missed → END（C007）


def build_graph(rag: RagService, llm: LLMClient, checkpointer: BaseCheckpointSaver):
    """构图并编译。rag/llm 由 main 注入；checkpointer 由 main 注入。"""
    graph = StateGraph(ReimbursementState)

    # 需要注入依赖的两个节点用 async 闭包包一层（节点签名只收 state）
    async def n3a(state: ReimbursementState) -> dict:
        return await n3_compute(state, rag, llm)

    async def n5a(state: ReimbursementState) -> dict:
        return await n5_compute(state, rag, llm)

    # 节点：N3a/N5a 需 rag+llm（无 interrupt，resume 不重跑）；N3b/N5b 纯人工卡点
    graph.add_node("N1", n1)                                    # 工具节点
    graph.add_node("N2", n2)                                    # 工具节点
    graph.add_node("N3a", n3a)                                  # 单 Agent：手写 ReAct
    graph.add_node("N3b", n3_confirm)                           # 人工卡点
    graph.add_node("N4", n4)                                    # 工具节点
    graph.add_node("N5a", n5a)                                  # 模型节点：RAG + LLM
    graph.add_node("N5b", n5_confirm)                           # 人工卡点
    graph.add_node("N6", n6)                                    # 工具节点
    graph.add_node("N7", n7)                                    # 工具节点
    graph.add_node("N8", n8)                                    # 工具节点

    # 普通边
    graph.add_edge(START, "N1")
    graph.add_edge("N2", "N3a")
    graph.add_edge("N3a", "N3b")
    graph.add_edge("N4", "N5a")
    graph.add_edge("N5a", "N5b")
    graph.add_edge("N8", END)

    # 条件边（只读人工字段，AI 输出不参与路由）
    graph.add_conditional_edges("N1", route_n1, {"N2": "N2", END: END})
    graph.add_conditional_edges("N3b", route_n3, {"N2": "N2", "N4": "N4", END: END})
    graph.add_conditional_edges("N4", route_n4, {"N5": "N5a", END: END})
    graph.add_conditional_edges("N5b", route_n5, {"N6": "N6", END: END})
    graph.add_conditional_edges("N6", route_n6, {"N7": "N7", END: END})
    graph.add_conditional_edges("N7", route_n7, {"N8": "N8", END: END})

    return graph.compile(checkpointer=checkpointer)
