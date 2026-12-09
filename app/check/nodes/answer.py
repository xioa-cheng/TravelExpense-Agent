# -*- coding: utf-8 -*-
"""Answer：模型写叙述，代码拼事实。

顺序是刻意的：先由 `render()` 算出事实清单（金额、状态、条款号、未核查项），
再让模型写 2-4 句解释，最后把事实清单原样附在后面。

模型看到的只是 facts 摘要 + evidence_id + 条款片段，看不到完整 JSON。
它没有能力改数字 —— 不是靠 prompt 约束，是靠这里拿不到数字的写入权。
"""

from __future__ import annotations

from typing import Any, Callable

from app.check.context import ctx_answer
from app.check.nodes._util import note, take_llm
from app.check.render import brief_facts, render


HELP = (
    "我只做只读核查，不改单、不催办。能帮你四件事：\n"
    "- 查单据状态与卡点（给我单号）\n"
    "- 多张单对比（给两个以上单号）\n"
    "- 规则核查：缺件 / 重复票据 / 超标 / 项目承担（给我单号）\n"
    "- 制度问答：能不能报、标准多少、流程怎么走"
)


def make_answer(model: Any) -> Callable[[dict], dict]:
    async def answer(state: dict) -> dict:
        if state.get("answer_text"):                 # 追问路径：Understand 已经写好话术
            return {"trace": [note("answer", "clarify", "追问并结束本轮")]}

        intent = state.get("intent", "")
        results = dict(state.get("results") or {})

        if intent in ("chitchat", "out_of_scope", "unclear", "meta") and not results:
            # 模型主判时，Understand 已写好一句自然回应并放在 answer_text 里，
            # 上面第一个分支就返回了。能走到这里只有两种情况：模型失败/预算耗尽，
            # 或模型没给 reply——此时退回写死的能力清单，绝不让客服白屏。
            # meta 例外：它的回答由代码按会话记录生成，正常情况下也已在
            # answer_text 里；走到这里说明会话里确实没有可复述的内容。
            return {
                "answer_facts": {"intent": intent, "cases": [], "policy": [], "rules": []},
                "answer_text": HELP,
                "trace": [note("answer", "help", "闲聊/无关/含糊，返回能力清单")],
            }

        facts, facts_md = render(intent, results)

        # 一张都没查到：不让模型"解释"成"没有记录"。这一句话必须由代码说，
        # 而且只有一句——越权与不存在共用它，多说一个字就多一个探单信号。
        if not facts["cases"] and not facts["policy"] and facts.get("unavailable"):
            return {
                "answer_facts": facts,
                "answer_text": "；".join(f"查不到这张单：{c}" for c in facts["unavailable"])
                + "\n\n请确认单号是否正确。我只做只读核查，不会猜单号。",
                "trace": [note("answer", "unavailable", ",".join(facts["unavailable"]))],
            }

        # 预算/上限导致的"少查了"必须说出来，不能被一个看起来完整的答案盖住
        limits = [g for g in (state.get("gaps") or []) if "本轮最多核对" in g or "预算" in g]
        if limits:
            facts_md += "\n\n**提示**\n" + "\n".join(f"- {g}" for g in dict.fromkeys(limits))

        clauses = facts.get("policy") or []
        refs = list((state.get("evidence_index") or {}).values())
        budget = dict(state.get("budget") or {})
        budget, ok = take_llm(budget)

        narrative = ""
        trace = [note("answer", "render", f"cases={len(facts['cases'])} findings={len(facts['rules'])}")]
        if ok and model is not None:
            try:
                narrative = (await model.achat(ctx_answer(brief_facts(facts), refs, clauses))).strip()
                trace.append(note("answer", "llm_narrative", f"{len(narrative)} chars"))
            except Exception as exc:
                trace.append(note("answer", "llm_failed", type(exc).__name__))

        text = f"{narrative}\n\n{facts_md}".strip() if narrative else facts_md
        if not narrative:
            trace.append(note("answer", "template_only", "无模型叙述，仅事实清单"))

        return {
            "answer_facts": facts,
            "answer_text": text,
            "budget": budget,
            "trace": trace,
        }

    return answer
