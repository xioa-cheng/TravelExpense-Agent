# -*- coding: utf-8 -*-
"""三个 ContextBuilder：各装各的，互不共用。

不是"把全量装进来再按优先级裁"，而是**根本不装不需要的**：

    ctx_understand  原话 + 最近 3 轮原文 + 已确认实体        ≤1200B
    ctx_plan        intent + entities + 工具目录 + 上轮 gaps  ≤1600B
    ctx_answer      facts 摘要 + evidence 摘要 + 条款片段     ≤2400B

三条硬规则：进 prompt 的永远是 summary + evidence_id；超预算先砍最老的对话，
单号 / 条款号 / 异常结论保留；制度原文只出现在 ctx_answer。
"""

from __future__ import annotations

import json

from app.check.tools import catalog

BUDGETS = {"understand": 1200, "plan": 1600, "answer": 2400}
QUESTION_CHARS = 160          # 问题段长度上限（汉字）。单号由代码正则另抽，不靠这段文本


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def fit(text: str, budget: int) -> str:
    """超预算就截短并标明，绝不让它悄悄超。"""
    raw = text.encode("utf-8")
    if len(raw) <= budget:
        return text
    keep = raw[: max(0, budget - 32)].decode("utf-8", errors="ignore")
    return keep + "…（已截短）"


def _messages(system: str, user: str, budget: int) -> list[dict]:
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": fit(user, budget)},
    ]


UNDERSTAND_SYSTEM = """[TASK:INTENT] 你在做差旅报销只读客服的意图理解。
只输出 JSON，不要解释。字段：
{"intent": "status|compare|rule_check|policy_qa|mixed|chitchat",
 "city": "城市或空", "days": 住宿或出差天数或 0}
禁止输出任何单据编号：单号只能由用户原话里的字母数字编码得来，你不需要猜。"""


def ctx_understand(
    question: str,
    turns: list[dict],
    entities: dict,
    last_answer: str = "",
    prev_clauses: list[str] | None = None,
) -> list[dict]:
    """Understand 的上下文：问题 → 实体 → 上轮结论 → 条款号 → 最近对话。

    分段限额，不靠外层整体截尾：整体截尾会先截掉排在后面的"本轮问题"，
    而问题恰恰不能丢。对话放最后，超预算时先丢它（最老的对话先掉）。
    """
    known = {k: v for k, v in (entities or {}).items() if v}
    lines = [
        "【本轮问题】" + _clip(question, QUESTION_CHARS),
        "【已确认实体】" + (json.dumps(known, ensure_ascii=False) if known else "无"),
    ]
    if last_answer:
        lines.append("【上一轮结论｜只看指代，不得当作本轮事实】" + _clip(last_answer, 50))
    if prev_clauses:
        lines.append("【上轮引用条款】" + "、".join(prev_clauses[:5]))
    history = []
    for turn in (turns or [])[-2:]:
        history.append("问：" + _clip(turn.get("q", ""), 30))
        history.append("答：" + _clip(turn.get("a", ""), 30))
    if history:
        lines.append("【最近对话】\n" + "\n".join(history))
    return _messages(UNDERSTAND_SYSTEM, "\n".join(lines), BUDGETS["understand"])


PLAN_SYSTEM = """[TASK:PLAN] 你在给只读核查客服起草检索计划。只输出 JSON：
{"search_query": "用于制度检索的问句，没有制度需求就空字符串",
 "extra_tools": ["需要额外调用的工具名"]}
工具目录（只能从这里选）：
%s
纪律：必查工具由代码注入，你只补"这个问法还需要什么"。没有把握就返回空数组。""" % catalog()


def ctx_plan(intent: str, entities: dict, gaps: list[str], question: str) -> list[dict]:
    payload = {
        "intent": intent,
        "entities": entities,
        "question": question,
        "上轮缺口": gaps[:6],
    }
    return _messages(PLAN_SYSTEM, json.dumps(payload, ensure_ascii=False), BUDGETS["plan"])


ANSWER_SYSTEM = """[TASK:ANSWER] 你在给员工解释他只读核查的结果。
规则（违反任何一条都是事故）：
1. 只使用下面给出的事实，不得新增、修改、推算任何数字或日期。
2. 不得承诺时限（如"三天内到账"），不得给出审批结论（如"肯定能报"）。
3. 事实清单会由系统附在你的话后面，你只写 2-4 句解释：这单现在在哪一步、为什么、
   下一步该谁做什么。
4. 事实里出现"未核查"的项，你必须照实说该项未能核查，不许说"没有问题"。
5. 事实里 cases 为空时，这是通用制度问题或能力介绍：禁止出现"这单/该单/当前状态"
   这类说法，只解释条款怎么说、适用条件是什么。
6. 不得提及事实之外的系统细节（数据库、表名、附件表、内部字段），也不得推断
   "没有记录""没有核查过"这类事实。事实里没写的，就是没有依据。"""


def ctx_answer(facts: dict, evidence: list[dict], clauses: list[dict]) -> list[dict]:
    payload = {
        "事实": facts,
        "证据引用": [{"evidence_id": e.get("evidence_id", ""), "摘要": e.get("summary", "")} for e in evidence[:6]],
        "制度片段": [
            {"条款号": c.get("clause_no", ""), "标题": c.get("doc_title", ""), "内容": c.get("content", "")[:200]}
            for c in clauses[:2]
        ],
    }
    return _messages(ANSWER_SYSTEM, json.dumps(payload, ensure_ascii=False, default=str), BUDGETS["answer"])
