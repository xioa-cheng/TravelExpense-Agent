# -*- coding: utf-8 -*-
"""工具结果处理器表：把“结果怎么呈现给模型”从工具层收回到上下文层。

分层约定：
- 工具只负责产出证据（检索命中、生成解释），不决定给模型看多长；
- 裁剪是上下文策略，统一在这里按工具名登记，工具本身不知道它存在；
- 新增处理器只改这张表，run_agent 与工具代码都不用动。

当前只有 explain_rule 需要处理：完整 basis 有 600 余字，压成 100 字左右的
结论版（条款号 + 路径名 + 后果首句）。压缩后的同一份文本既进 history，
也回填 rag_trace.basis，保证“模型看到的”和“落库的”同源。

N5 的 retrieve_pending_rule 不是 Agent 工具（节点直接调用，不走 run_agent），
但它产出的是同一种 RAG 解释，所以复用 process_rag_basis 保持策略一致。
"""
from __future__ import annotations

from typing import Any, Callable

from app.graph.tools._common import attach_basis, compress_basis

Processor = Callable[[str, str, dict], Any]


def process_rag_basis(result: Any, location: str, ctx: dict) -> Any:
    """RAG 解释的统一出口：压成结论版，并把同一份回填到 rag_trace.basis。

    非字符串（工具异常降级等）原样透传，不压缩、不回填。
    """
    if not isinstance(result, str) or not result:
        return result
    compressed = compress_basis(result)
    attach_basis(ctx, location, compressed)
    return compressed


# 工具名 → 结果处理器。未登记的工具原样透传。
_TOOL_RESULT_PROCESSORS: dict[str, Processor] = {
    "explain_rule": process_rag_basis,
}


def process_result(tool: str, location: str, result: Any, ctx: dict) -> Any:
    """按工具名查处理器；这是所有工具结果进入上下文的唯一流经点。"""
    fn = _TOOL_RESULT_PROCESSORS.get(tool)
    return fn(result, location, ctx) if fn else result
