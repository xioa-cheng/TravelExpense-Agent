# -*- coding: utf-8 -*-
"""文本侧的纯规则：单号抽取、意图分类、指代判断。

单号只能从**用户原话的正则**或**上一次会话已确认的实体**里来。
模型永远不参与单号生成 —— 这是"模型编单号"这类事故的唯一根治办法。

指代（"这单""那张"）没有单号时，只允许回退到会话里已确认的单号，
不允许猜；猜不出来就走追问。
"""

from __future__ import annotations

import re

# 单号形状：大写字母开头，4~24 位大写字母/数字/下划线。
# 短于 4 位的直接排除（AI / RAG / SQL / N3 都不是单号）。
_CASE_SHAPE = re.compile(r"(?<![A-Za-z0-9_])([A-Z][A-Z0-9_]{3,23})(?![A-Za-z0-9_])")

# 形状像单号但不是：项目号 / 节点号 / 员工号 / 报告号
_NOT_CASE = (
    re.compile(r"^P\d{3}$"),
    re.compile(r"^N\d+[A-Za-z]?$"),
    re.compile(r"^E\d{3}$"),
    re.compile(r"^AR\d{8}-\d{3}$"),
)

_REFER = ("这单", "该单", "那张", "这张单", "它", "上面那", "刚才那", "还是那", "同一单")

POLICY_WORDS = ("制度", "规定", "标准", "条款", "政策", "能不能报", "可不可以",
                "是否可以", "流程", "怎么走", "时限", "额度", "限额", "办法", "范围", "依据")
RULE_WORDS = ("异常", "问题", "核查", "检查", "合规", "重复", "缺件", "超标", "风险", "对不对", "有没有错")
COMPARE_WORDS = ("对比", "比较", "哪张", "哪几", "分别", "差异", "哪个环节", "都到哪")
STATUS_WORDS = ("到哪", "进度", "状态", "卡在", "卡住", "谁审", "谁处理", "什么时候",
                "怎么样", "待办", "等谁", "多久", "还没", "为什么停")
GREETING_WORDS = ("你好", "您好", "谢谢", "在吗", "hi", "hello", "帮助", "能做什么")

_DAYS = re.compile(r"(\d+)\s*天")


def extract_case_nos(text: str) -> list[str]:
    found: list[str] = []
    for raw in _CASE_SHAPE.findall(text or ""):
        if any(p.match(raw) for p in _NOT_CASE):
            continue
        if raw not in found:
            found.append(raw)
    return found


def refers_back(text: str) -> bool:
    return any(w in (text or "") for w in _REFER)


def extract_days(text: str) -> int:
    m = _DAYS.search(text or "")
    return int(m.group(1)) if m and int(m.group(1)) <= 60 else 0


def _hits(text: str, words: tuple[str, ...]) -> int:
    return sum(1 for w in words if w in (text or ""))


def classify_rules(question: str, case_nos: list[str]) -> tuple[str, int]:
    """返回 (intent, 命中词数)。命中数为 0 时上层再决定要不要问模型。"""
    q = (question or "").strip()
    n_case = len(case_nos)
    policy = _hits(q, POLICY_WORDS)
    rule = _hits(q, RULE_WORDS)
    compare = _hits(q, COMPARE_WORDS)
    status = _hits(q, STATUS_WORDS)

    if n_case == 0 and len(q) <= 12 and _hits(q, GREETING_WORDS):
        return "chitchat", 1
    if n_case >= 2 and compare:
        return "compare", compare
    if n_case and rule:
        return "rule_check", rule
    if n_case and policy:
        return "mixed", policy
    if n_case:
        return "status", status or 1
    if policy:
        return "policy_qa", policy
    if rule or status:
        # 说的是单据的事，但没给单号：仍然走单据域，由 unresolved 触发追问
        return "status", max(rule, status)
    return "chitchat", 0
