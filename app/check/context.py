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

BUDGETS = {"understand": 1600, "plan": 1600, "answer": 2400}
QUESTION_CHARS = 160          # 问题段长度上限（汉字）。单号由代码正则另抽，不靠这段文本
UNDERSTAND_WINDOW = 4         # 进 prompt 的最近对话轮数。存储上限仍是 6，多存的留给以后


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


def _history_block(turns: list[dict], budget: int) -> str:
    """按"最新优先"装入最近对话，装不下就停。

    不能交给 fit() 收尾：user 消息里对话是老→新排列的，fit() 从末尾截断，
    砍掉的恰恰是最新一轮——结果是"记得住旧话、记不住刚才那句"。这里改成
    从最新往回装，先保证最近一轮在场，超预算时丢的是最老的那一轮。
    """
    lines: list[str] = []
    used = 0
    for turn in reversed(turns or []):
        pair = [
            "问：" + _clip(turn.get("q", ""), 30),
            "答：" + _clip(turn.get("a", ""), 30),
        ]
        cost = sum(len(x.encode("utf-8")) + 1 for x in pair)
        if used + cost > budget:
            break
        used += cost
        lines = pair + lines          # 装的时候倒序，摆的位置保持老→新
    return "\n".join(lines)


UNDERSTAND_SYSTEM = """[TASK:INTENT] 你在做差旅报销只读客服的意图理解。
只输出 JSON，不要解释。字段：
{"intent": "status|compare|rule_check|policy_qa|mixed|chitchat|out_of_scope|unclear|meta",
 "city": "城市或空", "days": 住宿或出差天数或 0,
 "reply": "仅当 intent 是 chitchat/out_of_scope 时写 1 句自然回应，否则空字符串"}
意图判断：
- status 查进度/卡点/谁处理；compare 对比多张单；rule_check 查异常/缺件/超标；
- policy_qa 只问制度标准（无单号）；mixed 既问单又问制度；chitchat 问候/道谢/问能力；
- out_of_scope 与报销核查完全无关；unclear 意思含糊、无法归类；
- meta 是在问"对话本身"：刚才聊了什么、上一轮问了什么、你调过哪些工具、
  为什么看不到历史。meta 不是你回答的业务内容，而是关于这段对话的问题。
判断示例（学判法，不要照抄字面）：
- "SMOKE001 到哪一步了" → status
- "SMOKE001 有没有缺件、超标" → rule_check
- "A12 和 B34 分别到哪了" → compare
- "住宿超标了还能不能报" → policy_qa（无单号，问的是制度）
- "住宿超标了能报吗" → policy_qa（同上，别因为"超标"就判 rule_check 或 mixed）
- "SMOKE001 按制度能报吗" → mixed（既问单又问制度）
- "我上次和你说什么了" → meta
- "你上次调用了哪些工具" → meta
- "为什么看不到之前的对话记录" → meta
- "上次说的那张单到哪了" → status（这是业务追问，不是 meta）
- "你好" → chitchat　"帮我订张机票" → out_of_scope
【关键词提示】是规则给的线索，不是结论——以你对话语的理解为准，可以推翻它。
纪律：
1. 禁止输出任何单据编号：单号只由代码从用户原话正则抽取，你不需要猜。
2. reply 只写 1 句、不超过 40 字；不承诺时限、不给审批结论、不说"没查到记录"。
3. 用户明确给了单号就别判 unclear；含糊到不知道问什么才判 unclear。
4. 判 meta 时 reply 留空——meta 的回答由系统按真实会话记录生成，
   你也没有权限编造"我们聊过什么"，编出来的就是幻觉。
5. **用户没给单号时不要判 mixed**：mixed 的前提是"既提到具体单据、又问制度"。
   没有单号就是在问通用规则，判 policy_qa；除非他用了"这单/那张"这类说法
   指向某张没报号的单，那时才判 mixed 并要求补单号。
   把"问制度"错判成 mixed 的后果是客服反问单号——用户问 A 你答 B。"""


def ctx_understand(
    question: str,
    turns: list[dict],
    entities: dict,
    last_answer: str = "",
    prev_clauses: list[str] | None = None,
    hint: str = "",
    lite: bool = False,
) -> list[dict]:
    """Understand 的上下文：问题 → 实体 → 关键词提示 → 上轮结论 → 条款号 → 最近对话。

    分段限额，不靠外层整体截尾：整体截尾会先截掉排在后面的"本轮问题"，
    而问题恰恰不能丢。对话段先算清剩余字节再装，装入顺序是"最新优先"，
    超预算时丢的是最老那一轮——不能交给 fit() 收尾，它从末尾截，砍掉的是最新一轮。

    `hint` 是规则关键词的判定，作为线索喂给模型而非结论——模型可以推翻它，
    这正是"模型主判、规则兜底"相对"规则主判、模型兜底"的关键差别。

    `lite=True` 是分层后的轻量装配：只留「问题 + 实体 + 提示」三段，
    不带上一轮结论、条款号与最近对话。用于**本轮问题自足**的情况
    （有单号、或首轮无历史）。判断依据在 understand 节点里：
    只要问题依赖历史做指代消解，就必须走全量装配，否则模型看不见"这单"指谁。
    system 模板两者共用——省下的只是 user 侧的字节，不是规则本身。
    """
    known = {k: v for k, v in (entities or {}).items() if v}
    lines = [
        "【本轮问题】" + _clip(question, QUESTION_CHARS),
        "【已确认实体】" + (json.dumps(known, ensure_ascii=False) if known else "无"),
    ]
    if hint:
        lines.append("【关键词提示｜仅供参考，可推翻】" + hint)
    if lite:
        return _messages(UNDERSTAND_SYSTEM, "\n".join(lines), BUDGETS["understand"])
    if last_answer:
        lines.append("【上一轮结论｜只看指代，不得当作本轮事实】" + _clip(last_answer, 50))
    if prev_clauses:
        lines.append("【上轮引用条款】" + "、".join(prev_clauses[:5]))
    # 先把固定段的字节算清，剩下多少才给对话；装不下就不装，绝不事后截尾
    head = "【最近对话】\n"
    room = BUDGETS["understand"] - len("\n".join(lines).encode("utf-8")) - len(head.encode("utf-8")) - 1
    if room > 80:
        block = _history_block((turns or [])[-UNDERSTAND_WINDOW:], room)
        if block:
            lines.append(head + block)
    return _messages(UNDERSTAND_SYSTEM, "\n".join(lines), BUDGETS["understand"])


PLAN_SYSTEM = """[TASK:PLAN] 你在给只读核查客服决定这一步要调用哪些工具。
这是 function calling：用工具调用表达你的决定，不要输出解释性文字。
可用的工具与参数见 tools 定义。纪律：
1. 自己判断"回答这个问题到底需要查什么"，按需调用，不必凑数、也不必每类都查。
2. case_no 只能填【可用单号】里的值——那是代码从用户原话抽取的。禁止编造单号。
   用户没给单号时，不要调用任何需要 case_no 的工具。
3. 同一个单号按需组合工具：查进度用 get_case（可加 get_case_timeline / get_case_issues），
   查异常用 check_rules + get_case（前者给核查发现、后者给状态与金额，两者缺一答案就不完整），
   制度问题用 search_policy（query 用保留关键约束的自然问句）。
   只要问题针对具体单据，get_case 是必选——它是答案里"单据状态"块的唯一来源。
4. 【上轮结果】里已经查到的事实不要重复查；【上轮缺口】指出了上次漏掉的，这次优先补上。
5. 若已能回答，不要调用任何工具（这样会直接结束）。"""


def ctx_plan(
    intent: str,
    entities: dict,
    gaps: list[str],
    question: str,
    prior_results: list[dict] | None = None,
) -> list[dict]:
    """Planner 上下文：让模型在已知实体、上轮缺口与已有结果上自行选工具。

    `prior_results` 只带摘要（工具名 + 单号 + 一句话），不带完整 facts/items：
    模型需要知道"查过什么"，但不需要也不应该拿到金额明细再复述一遍。
    """
    payload = {
        "intent": intent,
        "可用单号": list((entities or {}).get("case_nos") or []),
        "本轮问题": question,
        "上轮缺口": list(gaps or [])[:6],
        "上轮结果": list(prior_results or [])[:8],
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


OBSERVE_SYSTEM = """[TASK:OBSERVE] 你在判断只读核查的结果是否已足够回答用户。只输出 JSON：
{"enough": true/false, "reason": "一句话说明还缺什么"}

判断标准：
1. 单据问题：至少查到一张可查单据的核心状态，才算够；只查到制度不算够。
2. 制度问题：查到条款才算够。
3. 【缺口】是代码记录的未查项（预算/上限所致）。缺口只影响"答案是否完整"，
   不影响"是否够回答"——有缺口也可以 enough=true，答案会照实说明未查。
4. 已查项失败且没有其它可回答的事实 → enough=false。
5. 不要为了多查而说不够：已经能回答就返回 true。
禁止编造任何单号、金额、条款号。"""


def ctx_observe(intent: str, question: str, results: list[dict], gaps: list[str]) -> list[dict]:
    payload = {
        "intent": intent,
        "本轮问题": question,
        "已查结果": list(results or [])[:8],
        "缺口": list(gaps or [])[:6],
    }
    return _messages(OBSERVE_SYSTEM, json.dumps(payload, ensure_ascii=False), BUDGETS["plan"])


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
