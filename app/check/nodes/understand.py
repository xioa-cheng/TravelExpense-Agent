# -*- coding: utf-8 -*-
"""Understand：分层判定 —— 能定就定，定不了才请模型。

原来是"每轮都无条件发一次全量上下文请模型判意图"，可规则其实已经把结论
算出来了，只是被降级成一行 hint。分层后按成本从低到高逐层下探：

    L0 规则锁定   规则判据唯一且无冲突 → 直接定，0 次模型调用
    L1 元问题     问"我们聊了什么 / 你调了什么工具" → 按真实记录复述，0 次调用
    L2 轻量判定   本轮问题自足（有单号、或首轮无历史）→ 只发问题+实体+提示
    L3 全上下文   无单号但有历史，可能要消解指代 → 带上轮结论、条款号、最近对话
    L4 结构化澄清 判成 unclear → 三个固定选项，不让模型自由发挥

分层的收益不是"更聪明"，而是**明显不需要判断的那些请求不再付延迟和预算**；
模型的判断力留给真正含糊的句子。`intent_how` 记录这一次走了哪一层，
可以据此统计各层的命中率与准确率，而不是凭感觉调阈值。

四条没有妥协的硬约束：
1. 单号只从用户原话正则抽，模型返回的任何单号一律丢弃；
2. L0 只在信号互不矛盾时下结论，冲突一律上抛给模型——宁可多付一次调用；
3. meta 一律由代码按真实会话记录复述，不管是谁判出来的，都不许模型编历史；
4. unclear 不给模型写话术的机会，固定三个选项请用户挑。
"""

from __future__ import annotations

from typing import Any, Callable

from app.check import evidence as evidence_store
from app.check.context import ctx_understand
from app.check.nodes._util import note, take_llm
from app.check.text import (
    GREETING_WORDS,
    classify_rules,
    extract_case_nos,
    extract_days,
    high_confidence,
    is_meta_question,
    refers_back,
)

VALID_INTENTS = {
    "status", "compare", "rule_check", "policy_qa", "mixed",
    "chitchat", "out_of_scope", "unclear", "meta",
}
# 这些意图没有单据事实可查，收尾方式是由一句话（或固定话术）结束本轮
SOCIAL_INTENTS = {"chitchat", "out_of_scope", "unclear", "meta"}

CLARIFY = {
    "no_case": "请把要查的单号告诉我（例如 SMOKE001）。我只做只读核查，不会替你猜单号。",
    "compare": "要做对比至少需要两个单号，请把它们一起发我。",
    # L4：拿不准就问，而且给选项——让用户挑，比让模型猜一句更像人话
    "unclear": (
        "我可以帮你做三件事：\n"
        "- 查单据状态与卡点（把单号发我）\n"
        "- 对比多张单据（给两个以上单号）\n"
        "- 核对制度标准（比如住宿限额、超标怎么报）\n"
        "你想问哪一个？"
    ),
}

# 工具名 → 人话。用户在问"你调了什么工具"时不该听到 get_case 这种内部名
_TOOL_LABEL = {
    "get_case": "查单据状态",
    "get_case_timeline": "查流转时间线",
    "get_case_issues": "查未决事项",
    "check_rules": "按规则核查",
    "search_policy": "检索制度条款",
}

# 问"工具"还是问"聊了什么"，用词不同、答法也不同
_TOOL_WORDS = ("工具", "调用", "调了", "查了", "查询")

# 识别"这一轮是 meta 回答"用的特征词。
# 不绑定某一句话的固定开头——话术随时会被改得更口语，绑开头会让识别跟着碎；
# 主要判据其实是"问题本身是元问题"（见 _is_meta_turn），这里只是兜底。
_META_MARKERS = (
    "这个会话的记录", "还没聊到具体", "还没聊过", "才第一句",
    "最近一次查库", "还没查过库", "最近一次实质提问", "往前最近一次",
    "刚才你问的是",
)


def _is_meta_turn(turn: dict) -> bool:
    """这一轮是不是"问历史"本身。

    用途只有一个：复述时跳过它。否则会形成
    「上一轮你问的是『我上次说什么』，我答的是『上一轮你问的是…』」的套娃，
    复述内容一层层嵌套，越答越长，而且真实信息（查过哪张单）被埋到最里面。
    """
    q = str(turn.get("q") or "")
    a = str(turn.get("a") or "")
    if is_meta_question(q, []):
        return True
    return any(m in a for m in _META_MARKERS)


def _prev_conclusion(text: str) -> str:
    """上一轮若是追问话术，就别当"结论"塞回上下文——它没有可衔接的信息。"""
    text = (text or "").strip()
    if not text:
        return ""
    if any(text.startswith(m[:6]) for m in CLARIFY.values()):
        return ""
    return text


def _oneline(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


async def _meta_reply(question: str, session: dict) -> str:
    """按真实会话记录回答"我们聊过什么 / 你调了什么工具"。

    这里一个字都不许编。用户问的正是"你记不记得"，这时候说一句"我看不到
    之前的对话"，就从"没记住"变成了"撒谎"——比接不上话严重得多。
    所以：查得到就照实说，查不到就照实说没有。

    两个必须做的加工：
    1. **跳过问历史的那几轮**——否则复述的是上一轮的复述，递归套娃；
    2. **寒暄不当作"上次聊的事"**——"你好"复述十遍也不解决问题，
       不如直接说"到目前为止只是打了招呼"，把话拉回正题。
    """
    turns = list(session.get("turns") or [])
    ids = list(session.get("prev_evidence_ids") or [])

    if any(w in question for w in _TOOL_WORDS):
        rows = await evidence_store.tools_of(ids)
        labels: list[str] = []
        for row in rows:
            name = str(row.get("tool") or "")
            label = _TOOL_LABEL.get(name, name)
            case_no = str(row.get("case_no") or "")
            label = f"{label}（{case_no}）" if case_no else label
            if label and label not in labels:
                labels.append(label)
        if not labels:
            return "这个会话里我还没查过库——之前问的都是不用查数据就能答的。"
        return (
            f"最近一次查库用了 {len(rows)} 次：{'、'.join(labels[:5])}。"
            "证据都留了编号，要核对哪条我调出来。"
        )

    # 去掉"问历史"本身那几轮，只留实质对话
    kept = [t for t in turns if not _is_meta_turn(t)]
    # 再从"实质对话"里去掉寒暄与纯标点：用户问"上次说了啥"，
    # 想听的是"哪张单、哪条制度"，不是"往前第 8 轮是『你好』"。
    real = [t for t in kept if not _is_noise_turn(t)]

    if not real:
        if not kept:
            return "这才第一句呢，之前还没聊过。你把单号或者想问的制度发我，我这就去查。"
        said = _oneline(str(kept[-1].get("q") or ""), 20)
        return f"就一句「{said}」呀，还没聊到具体的单子。想看哪张单、哪条制度，直接发我就行。"

    last = real[-1]
    asked = _oneline(str(last.get("q") or ""), 40)
    answered = _oneline(str(last.get("a") or ""), 80)
    if not asked:
        return "记录还在，但上一轮没留下能复述的内容。"
    if answered:
        if last is kept[-1]:
            return f"刚才你问的是「{asked}」，我答的是「{answered}」。"
        return f"往前最近一次实质提问是「{asked}」，我当时答的是「{answered}」。"
    if last is kept[-1]:
        return f"刚才你问的是「{asked}」，那轮我没给出结论。"
    return f"往前最近一次实质提问是「{asked}」，那轮我没给出结论。"


def _is_noise_turn(turn: dict) -> bool:
    """寒暄 / 纯标点 / 极短搭话：有记录，但没有可复述的信息量。"""
    q = str(turn.get("q") or "").strip()
    if not q:
        return True
    has_word = any(ch.isalnum() or "\u4e00" <= ch <= "\u9fff" for ch in q)
    if not has_word:            # "？"、"。。。"
        return True
    if len(q) <= 3:             # "嗯"、"在"、"什么"
        return True
    return len(q) <= 14 and any(w in q for w in GREETING_WORDS)


def make_understand(model: Any) -> Callable[[dict], dict]:
    async def understand(state: dict) -> dict:
        question = state.get("question", "")
        session = state.get("session") or {}
        prev = list((session.get("entities") or {}).get("case_nos") or [])
        last_answer = _prev_conclusion(session.get("last_answer") or "")
        turns = list(session.get("turns") or [])

        case_nos = extract_case_nos(question)
        # 指代消解：没有单号但说"这单/那张"，只回退到上次确认过的单号，不猜新的
        if not case_nos and refers_back(question) and prev:
            case_nos = prev[:1]

        hint_intent, hits = classify_rules(question, case_nos)
        locked = high_confidence(question, case_nos)

        intent, how, reply = hint_intent, "rules", ""
        budget = state.get("budget", {})
        trace = [note("understand", "hint", f"{hint_intent} hits={hits} cases={case_nos}")]

        if is_meta_question(question, case_nos):
            # L1：问的是对话本身，不需要模型判断，也不需要查库
            intent, how = "meta", "l1_meta"
            trace.append(note("understand", "meta_rule", "元问题，不调模型"))
        elif locked:
            # L0：信号唯一，直接定。这里省掉的是整次模型调用
            intent, how = locked, "l0_rule"
            trace.append(note("understand", "locked", f"{locked} hint={hint_intent}"))
        else:
            # L2/L3：无单号但有历史 → 可能要靠对话消解指代，必须带全量上下文
            need_history = bool(not case_nos and turns)
            budget, ok = take_llm(budget)
            if ok and model is not None:
                try:
                    draft = await model.achat_json(
                        ctx_understand(
                            question,
                            turns,
                            session.get("entities") or {},
                            last_answer,
                            session.get("prev_clauses") or [],
                            hint=f"规则线索={hint_intent}(命中{hits})",
                            lite=not need_history,
                        )
                    )
                    guess = str(draft.get("intent") or "")
                    if guess in VALID_INTENTS:
                        intent, how = guess, ("l3_full" if need_history else "l2_lite")
                    # reply 只留给社交类；unclear 走 L4 固定话术，用不上它
                    if intent in ("chitchat", "out_of_scope"):
                        reply = str(draft.get("reply") or "").strip()[:60]
                    trace.append(note(
                        "understand", "llm_intent",
                        f"{guess or 'invalid'} how={how} hint={hint_intent} reply={len(reply)}",
                    ))
                except Exception as exc:                 # 模型抖动不该冲垮入口，退回规则
                    trace.append(note("understand", "llm_failed", type(exc).__name__))
                    how = "fallback"

        # meta 由代码统一成稿：L1 判出来的和模型判出来的走同一条路，
        # 因为"复述历史"这件事只有会话记录能作数，模型的记忆不算依据。
        if intent == "meta":
            reply = await _meta_reply(question, session)
            trace.append(note("understand", "meta_reply", f"{len(reply)} chars"))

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
            "intent_reply": reply,
            "entities": entities,
            "unresolved": unresolved,
            "budget": budget,
            "trace": trace,
        }
        if unresolved:
            message = CLARIFY["compare"] if intent == "compare" else CLARIFY["no_case"]
            update["answer_text"] = message
            update["verdict"] = "need_user_input"
        elif intent == "unclear":
            # L4：拿不准就问。固定选项胜过模型现编的一句"没太明白你的意思"
            update["answer_text"] = CLARIFY["unclear"]
            update["verdict"] = "need_user_input"
        elif intent in SOCIAL_INTENTS and reply:
            update["answer_text"] = reply
            update["verdict"] = "enough"
        return update

    return understand
