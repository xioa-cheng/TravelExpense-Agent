# -*- coding: utf-8 -*-
"""图的工作记忆（当前 Run 的 State）与预算初值。

三条与设计文档一致的结构约束：

1. `results` 是 dict（task_id → 结果），不是 list。多单据 fan-out 时用 list
   会把三张单的结果打平，分不清哪条属于哪张单。
2. `answer_facts` 与 `answer_text` 分开：facts 由代码渲染，text 由模型写，
   最后拼接。这样"模型改金额"在结构上不可能发生。
3. `budget` 在 State 里只减不增，归零即收口。放 config 就只能全局调，
   出事时改不动，也没法进 checkpoint 回放。
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

from app.config import get_section


class CheckState(TypedDict, total=False):
    # 接入
    run_id: str
    viewer: dict                 # 身份快照，全程不可变
    session_id: str
    question: str
    session: dict                # 短期记忆快照：turns / entities / last_answer

    # understand
    intent: str                  # status | compare | rule_check | policy_qa | mixed
                                 # | chitchat | out_of_scope | unclear | meta
    intent_how: str              # l0_rule | l1_meta | l2_lite | l3_full | fallback | rules
    intent_reply: str            # 社交类的一句回应；meta 由代码按会话记录生成
    entities: dict               # case_nos / city / grade / days
    unresolved: list[str]

    # planner
    plan: list[dict]
    plan_version: int
    budget: dict
    replan_reason: str           # 非空表示"计划本身有问题"，Validator/Observer 据此回退

    # act（按 task_id 分桶）
    results: dict[str, dict]
    evidence_index: dict[str, dict]

    # observer
    verdict: str                 # enough | need_replan | need_user_input | terminal_failed
    gaps: list[str]

    # answer
    answer_facts: dict
    answer_text: str

    # trace（每个节点只追加自己的条目）
    trace: Annotated[list[dict], operator.add]


def budget_init() -> dict[str, int]:
    """预算从 config 初始化一次，之后只存在于 State 里。"""
    cfg = get_section("check")["budget"]
    return {
        "replan_left": int(cfg["replan"]),
        "tool_calls_left": int(cfg["tool_calls"]),
        "retry_left": int(cfg["retry"]),
        "cases_left": int(cfg["cases"]),
        "llm_left": int(cfg["llm_calls"]),
    }


def new_state(*, run_id: str, viewer: dict, session_id: str, question: str, session: dict) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "viewer": viewer,
        "session_id": session_id,
        "question": question,
        "session": session,
        "intent": "",
        "intent_how": "",
        "intent_reply": "",
        "entities": {},
        "unresolved": [],
        "plan": [],
        "plan_version": 0,
        "budget": budget_init(),
        "results": {},
        "evidence_index": {},
        "verdict": "",
        "gaps": [],
        "answer_facts": {},
        "answer_text": "",
        "trace": [],
    }
