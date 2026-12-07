# -*- coding: utf-8 -*-
"""Understand：意图 + 实体，单号只从正则或会话历史来。

这一节点只做两件事：判断"他问的是哪一类事"，以及"他指的是哪张单"。
它不做计划、不调工具、不写结论。

三条硬约束：
1. 单号候选只来自用户原话的正则，或上一次会话里已确认过的单号；
2. 模型返回的任何单号一律丢弃（模型只提供 intent / 城市 / 天数）；
3. 需要单号却没有 → `unresolved` 非空，本轮直接追问并结束，不猜。
"""

from __future__ import annotations

from typing import Any, Callable

from app.check.context import ctx_understand
from app.check.nodes._util import note, take_llm
from app.check.text import classify_rules, extract_case_nos, extract_days, refers_back

VALID_INTENTS = {"status", "compare", "rule_check", "policy_qa", "mixed", "chitchat"}

CLARIFY = {
    "no_case": "请把要查的单号告诉我（例如 SMOKE001）。我只做只读核查，不会替你猜单号。",
    "compare": "要做对比至少需要两个单号，请把它们一起发我。",
}


def _prev_conclusion(text: str) -> str:
    """上一轮若是追问话术，就别当"结论"塞回上下文——它没有可衔接的信息。"""
    text = (text or "").strip()
    if not text:
        return ""
    if any(text.startswith(m[:6]) for m in CLARIFY.values()):
        return ""
    return text


def make_understand(model: Any) -> Callable[[dict], dict]:
    async def understand(state: dict) -> dict:
        question = state.get("question", "")
        session = state.get("session") or {}
        prev = list((session.get("entities") or {}).get("case_nos") or [])
        last_answer = _prev_conclusion(session.get("last_answer") or "")

        case_nos = extract_case_nos(question)
        # 指代消解：没有单号但说"这单/那张"，只回退到上次确认过的单号，不猜新的
        if not case_nos and refers_back(question) and prev:
            case_nos = prev[:1]

        intent, hits = classify_rules(question, case_nos)
        how = "rules"
        budget = state.get("budget", {})
        trace = [note("understand", "classify", f"{intent} hits={hits} cases={case_nos}")]

        if hits == 0:
            budget, ok = take_llm(budget)
            if ok and model is not None:
                try:
                    draft = await model.achat_json(
                        ctx_understand(
                            question,
                            session.get("turns") or [],
                            session.get("entities") or {},
                            last_answer,
                            session.get("prev_clauses") or [],
                        )
                    )
                    guess = str(draft.get("intent") or "")
                    if guess in VALID_INTENTS:
                        intent, how = guess, "llm"
                    trace.append(note("understand", "llm_intent", f"{guess or 'invalid'}"))
                except Exception as exc:                     # 模型抖动不该冲垮入口
                    trace.append(note("understand", "llm_failed", type(exc).__name__))
                    how = "fallback"

        entities: dict[str, Any] = {"case_nos": case_nos}
        days = extract_days(question)
        if days:
            entities["days"] = days

        unresolved: list[str] = []
        if intent in ("status", "compare", "rule_check", "mixed") and not case_nos:
            unresolved = ["case_no"]
        elif intent == "compare" and len(case_nos) < 2:
            unresolved = ["case_no"]

        update: dict[str, Any] = {
            "intent": intent,
            "intent_how": how,
            "entities": entities,
            "unresolved": unresolved,
            "budget": budget,
            "trace": trace,
        }
        if unresolved:
            message = CLARIFY["compare"] if intent == "compare" else CLARIFY["no_case"]
            update["answer_text"] = message
            update["verdict"] = "need_user_input"
        return update

    return understand
