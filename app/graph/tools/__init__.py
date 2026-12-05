# -*- coding: utf-8 -*-
"""N3 单 Agent 内部工具（不是图节点）：check_missing / check_duplicate / explain_rule / check_project。"""

from __future__ import annotations

from app.graph.tools._common import call_llm
from app.graph.tools.check_duplicate import check_duplicate
from app.graph.tools.check_missing import check_missing
from app.graph.tools.check_project import check_project
from app.graph.tools.explain_rule import explain_rule

TOOL_REGISTRY = {
    "check_missing": check_missing,
    "check_duplicate": check_duplicate,
    "explain_rule": explain_rule,
    "check_project": check_project,
}


def _empty_params() -> dict:
    """四个工具都从 state 读数据，不需要模型传参。"""
    return {"type": "object", "properties": {}, "required": [], "additionalProperties": False}


# Function calling 的工具定义：description 写清选用规则，模型据此决定调哪个。
TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "check_missing",
        "description": "检查员工提交材料是否齐全，返回缺件清单。每单必查一次；无需参数，从单据状态读取。",
        "parameters": _empty_params(),
    }},
    {"type": "function", "function": {
        "name": "check_duplicate",
        "description": "检查票据是否重复报销：先精确比对，若标记重复或备注可疑再做语义相似度判断。发现重复票据时调用；无需参数。",
        "parameters": _empty_params(),
    }},
    {"type": "function", "function": {
        "name": "explain_rule",
        "description": "检索境内差旅报销制度条款，解释超标/例外/核减的可选路径及后果，带条款号。住宿超标或涉及例外、核减时调用；无需参数。",
        "parameters": _empty_params(),
    }},
    {"type": "function", "function": {
        "name": "check_project",
        "description": "检查费用承担的项目归属：单项目返回待负责人确认，多项目返回联合项目需双方确认。涉及项目承担时调用；无需参数。",
        "parameters": _empty_params(),
    }},
]

# 守卫：schema 名单与注册表必须完全一致，防止改了一处忘了另一处。
_SCHEMA_NAMES = {s["function"]["name"] for s in TOOL_SCHEMAS}
if _SCHEMA_NAMES != set(TOOL_REGISTRY):
    raise RuntimeError(
        f"工具 schema 与注册表不一致：schema={sorted(_SCHEMA_NAMES)} registry={sorted(TOOL_REGISTRY)}"
    )
