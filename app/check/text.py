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
                "是否可以", "流程", "怎么走", "时限", "额度", "限额", "办法", "范围", "依据",
                # "能报 / 可报"：口语问制度最常见的说法。缺了它，
                # "住宿超标了能报吗"会被判成 mixed，客服反过来追单号——答非所问。
                "能报", "可报", "可以报", "能报销", "给报")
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


# ---------------------------------------------------------------------------
# 分层判定的前两层：L0 高置信直判、L1 元问题短路
#
# 这两层的共同前提是"代码能自己定，就不必请模型"：它们不调模型、不看历史，
# 只认字面证据。目的不是替模型做判断，而是把**明显不需要判断**的那部分
# 挡在模型调用之前——省的是延迟和预算，不是准确性。
# ---------------------------------------------------------------------------

# 用户问"我们刚才聊了什么 / 你调了什么工具"，而不是问业务
META_WORDS = (
    "上次说", "上次和你", "上次聊", "上次问", "上一轮", "刚才说", "刚才聊",
    "之前说", "之前聊", "上次调", "调用了哪些", "调了哪些", "调过什么",
    "对话记录", "聊天记录", "历史记录", "历史对话", "还记得", "记得我",
    "我说过什么", "我说了什么", "我问过你", "问过你", "聊过什么", "聊了什么",
    "跟你说过", "跟你聊", "记录里",
    # 无时间词的口语问法（"我跟你说什么了""你说啥了"）——
    # 缺了这几条，它们只能靠模型判，判成闲聊就会编一句"看不到历史"。
    "跟我说什么", "跟我说啥", "跟我说说什", "跟你说什么", "跟你说啥",
    "问我什么", "问我啥", "说啥了", "聊的啥", "讲过什么", "讲过啥",
)

# 组合判据：时间词 × 动作词同时出现，也算元问题。
# 单一时间词不够——"上次说的那张单"是业务追问；单一动作词也不够——
# "我问你一个问题，超标了能报吗"是业务提问。两个同时在场，问的才是"对话本身"。
_META_TIME = ("上次", "上回", "上一轮", "上一条", "刚才", "刚刚", "之前",
              "前面", "先前", "历史", "过往", "前面那")
_META_ACT = ("说", "问", "聊", "提", "调", "告诉", "讲过", "对话")


def is_meta_question(question: str, case_nos: list[str]) -> bool:
    """判断这是不是"问对话本身"的元问题（问历史 / 问调过哪些工具）。

    三个条件同时成立才算，缺一不可：
    1. 没有单号——有单号就是在问具体单据，不是问对话；
    2. 命中元问题用语（直接词命 或 时间词×动作词组合命中）；
    3. 没有业务域信号——像"上次说的那张单到哪了"虽然含"上次说"，
       但它是业务追问，必须留给模型，不能被误判成元问题。

    第 3 条是这层的安全阀：宁可漏判（让它走模型），也不能把业务问题
    错拦成"复述历史"——错拦的后果是用户问单据却收到一段对话回忆。
    """
    q = (question or "").strip()
    if case_nos:
        return False
    direct = any(w in q for w in META_WORDS)
    combo = any(t in q for t in _META_TIME) and any(a in q for a in _META_ACT)
    if not (direct or combo):
        return False
    return not (
        _hits(q, POLICY_WORDS)
        or _hits(q, RULE_WORDS)
        or _hits(q, COMPARE_WORDS)
        or _hits(q, STATUS_WORDS)
    )


def high_confidence(question: str, case_nos: list[str]) -> str | None:
    """L0：只在"信号唯一且强"时给出意图，任何冲突都返回 None 交给模型。

    保守是刻意的。这一层省掉一次模型调用，代价是失去"模型对话语的灵活理解"，
    所以只在证据互不矛盾时下结论：
    - 有单号 + 只有规则词 → rule_check；规则词与制度词同时出现 → mixed（两者都要查）；
    - 有单号 + 只有制度词 → mixed（问单的合规性必然要制度）；
    - 有单号 + 只有状态词 → status；
    - 无单号 + 只有制度词 → policy_qa（"住宿超标了还能不能报"属于这类：
      "超标"虽是规则词，但没有单号时它是制度问法的常用词）；
    - 其余一律 None。多信号打架时模型比阈值更会判，别硬抢。
    """
    q = (question or "").strip()
    if not q:
        return None
    n = len(case_nos)
    policy = _hits(q, POLICY_WORDS)
    rule = _hits(q, RULE_WORDS)
    compare = _hits(q, COMPARE_WORDS)
    status = _hits(q, STATUS_WORDS)

    if n == 0:
        # 没有单号时，"规则/状态"词往往是制度问法的修饰语（"超标"、"逾期"），
        # 不能据此判成单据问题；只有制度词在场且无对比/状态意图才敢定 policy_qa。
        # 但若话里有"这单/那张"这类指代，说明用户心里有张具体的单，只是没说号：
        # 这种要上抛模型去要单号，不能定成纯制度问答。
        if policy and not (status or compare) and not refers_back(q):
            return "policy_qa"
        return None

    if n >= 2 and compare and not rule and not policy:
        return "compare"
    if rule and policy:
        return "mixed"
    if rule:
        return "rule_check"
    if policy:
        return "mixed"
    if status:
        return "status"
    return None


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
