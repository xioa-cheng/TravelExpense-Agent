# -*- coding: utf-8 -*-
"""轻量文本工具：正则、归一化、实体抽取。

集中在一个小模块里，好处是 harness 不必认识业务正则（那会让循环绑死到报销场景）。
"""

from __future__ import annotations

import re

# 单号形态：BX + 10 位数字（系统自动生成的单号）。
# 注意：库里也存在人工命名的演示单号（如 N5GAP002 / E2E204232），
# 所以"从用户话里认出单号"不靠这个正则猜，而是抽候选 token 再去库里验证（见 router）。
CASE_NO_RE = re.compile(r"BX\d{10}")

# 候选 token：字母开头、长度 ≥3 的字母数字串。含数字或足够长才当候选，
# 避免把 "N5"、"OK" 这种噪音送去查库。
CASE_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{2,15}")

# 条款号形态：第3条 / C005-2 / 环节3（与 audit/checks.py 的 CLAUSE_RE 保持一致）
CLAUSE_RE = re.compile(r"第\s*\d+\s*条|C\d+-\d+|环节\d+")

# 金额：3天、800元、1,200 元
AMOUNT_RE = re.compile(r"\d+(?:[,，]\d{3})*(?:\.\d{1,2})?\s*元")

_CN_MAP = str.maketrans({"（": "(", "）": ")", "，": ",", "。": ".", "？": "?", "！": "!"})

# 只保留中文、字母、数字，用于聚类问法（Curator 用）
_NORM_RE = re.compile(r"[^\u4e00-\u9fa5A-Za-z0-9]+")


def normalize(query: str) -> str:
    """归一化：全角转半角、压缩空白、小写化拉丁字母。"""
    q = (query or "").translate(_CN_MAP)
    q = re.sub(r"\s+", " ", q).strip()
    return q


def norm_for_cluster(query: str) -> str:
    """聚类用的强归一化：去掉所有标点与空白。同义改写会落到同一个簇。"""
    return _NORM_RE.sub("", (query or "").lower())


def extract_entities(query: str) -> dict[str, list[str]]:
    """抽实体。只抽能确定形态的，绝不猜。"""
    q = query or ""
    return {
        "case_no": list(dict.fromkeys(CASE_NO_RE.findall(q))),
        "clause_no": list(dict.fromkeys(CLAUSE_RE.findall(q))),
        "amount": list(dict.fromkeys(AMOUNT_RE.findall(q))),
    }


def extract_anchors(text: str) -> list[str]:
    """压缩后必须保留的锚点：单号 + 条款号 + 金额。

    这三类丢了，回答就不可核对；结论句无法正则抽取，交给 context 做相似度校验。
    """
    t = text or ""
    out = list(dict.fromkeys(CASE_NO_RE.findall(t)))
    out += list(dict.fromkeys(CLAUSE_RE.findall(t)))
    out += list(dict.fromkeys(AMOUNT_RE.findall(t)))
    return out


def case_tokens(query: str) -> list[str]:
    """抽可能的单号候选（未经库验证）。路由器会拿它逐个查库确认。"""
    toks = [t.upper() for t in CASE_TOKEN_RE.findall(query or "")]
    keep = [t for t in toks if any(c.isdigit() for c in t) or len(t) >= 8]
    return list(dict.fromkeys(keep))


# "第2张 / 第二张 / 2 / 第 2 个" —— 澄清多单时的回答形态
_ORD_RE = re.compile(r"第\s*([0-9]+|[一二两三四五六七八九十])\s*(?:张|个|条|单)?")
_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def pick_ordinal(query: str, limit: int) -> int | None:
    """从"第2张""第二张""2"里取序号（1-based），取不到或越界返回 None。

    `limit` 是候选数量：用户说"第5张"但只有 2 张，不能顺手拿第 2 张糊弄，
    那是把"没说清"当成"说清了"。
    """
    q = normalize(query)
    m = _ORD_RE.search(q)
    if m:
        raw = m.group(1)
        n = int(raw) if raw.isdigit() else _CN_NUM.get(raw, 0)
        return n if 1 <= n <= limit else None
    s = q.strip()
    if s.isdigit() and 1 <= int(s) <= limit:
        return int(s)
    return None


CONFIRM_WORDS = ("确认", "确定", "是的", "好的", "可以", "同意", "麻烦", "建单", "帮我建", "开单")
CANCEL_WORDS = ("取消", "不用了", "算了", "先不", "不要", "别建")


def is_confirm(text: str) -> bool:
    t = (text or "").strip()
    if any(w in t for w in CANCEL_WORDS):
        return False
    return any(w in t for w in CONFIRM_WORDS)


def is_cancel(text: str) -> bool:
    t = (text or "").strip()
    return any(w in t for w in CANCEL_WORDS)
