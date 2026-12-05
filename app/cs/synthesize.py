# -*- coding: utf-8 -*-
"""收口：四个纯函数，0 次模型调用。

它是唯一能保证"输出只含已验证事实"的环节。一旦允许这里调模型润色，
前面所有断言全部失效——模型会把刚删掉的条款号重新写回来。

四个步骤：
  assemble_evidence  去重、排序（条款 > 单据 > 事件）
  render_answer      有模型答案就用，没有就按证据模板拼
  assert             禁语 F1–F5 + 单号越界（后者继承 audit 的 check_c2 思路）
  compose_suggestions 规则生成可点的下一步
"""

from __future__ import annotations

import json

from app.cs.harness.guard import SAFE_FALLBACK, assert_case_refs, assert_forbidden, sanitize
from app.cs.text import extract_anchors

_ORDER = {"policy": 0, "progress": 1, "triage": 2, "service": 3}


def assemble_evidence(evidence: list[dict]) -> list[dict]:
    """去重 + 排序。同一条事实只出现一次，避免模型把重复当强调。"""
    seen: set[str] = set()
    out: list[dict] = []
    for e in evidence:
        key = json.dumps([e.get("tool"), e.get("summary"), e.get("data")],
                         ensure_ascii=False, sort_keys=True, default=str)
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    out.sort(key=lambda e: _ORDER.get(str(e.get("tool")), 9))
    return out


def render_answer(state, outcome, spec) -> str:
    """有模型文本就用模型文本；没有就按证据拼一个确定答案（降级路径）。

    一条硬规则：**一条成功证据都没有时，忽略模型文本**。
    这时模型说的任何话都是没有事实支撑的推测，而用户会把它当真。
    宁可给一句"没查到"，也不能让它编。
    """
    ok = [e for e in (getattr(outcome, "evidence", None) or [])
          if e.get("ok") and e.get("tool") != "_stop"]
    if not ok:
        return ("这次没有查到能支撑回答的信息。"
                "你可以换个说法再问，或者让我帮你转人工，由同事核对后回复你。")

    text = (getattr(outcome, "content", "") or "").strip()
    if text:
        return text

    lines = ["根据系统记录："]
    for e in ok[:3]:
        if e.get("summary"):
            lines.append(f"- {e['summary']}")
    if getattr(outcome, "status", "") == "FAILED":
        lines.append("（本次回答由规则兜底生成，模型未参与。）")
    return "\n".join(lines)


def finalize_text(text: str, evidence: list[dict], state) -> tuple[str, list[dict]]:
    """禁语与单号双检。命中禁语整段替换，命中越界单号则删掉那句话。"""
    allowed = {str(e.get("data", {}).get("case_no")) for e in evidence
               if isinstance(e.get("data"), dict) and e.get("data", {}).get("case_no")}
    if getattr(state, "entities", None):
        allowed |= set((state.entities or {}).get("case_no") or [])

    ghost = assert_case_refs(text, allowed)
    if ghost:
        kept = [ln for ln in text.splitlines() if not any(g in ln for g in ghost)]
        text = "\n".join(kept).strip() or SAFE_FALLBACK

    clean, hits = sanitize(text)
    return clean, hits


def compose_suggestions(state, evidence: list[dict], answer: str) -> list[dict]:
    """规则生成。客服给的应该是按钮，不是一段话。"""
    out: list[dict] = []
    case_no = ""
    blocker = ""
    for e in evidence:
        data = e.get("data") or {}
        if data.get("case_no"):
            case_no = data["case_no"]
        if data.get("blocker"):
            blocker = data["blocker"]

    if blocker == "MISSING_DOC" and case_no:
        out.append({"label": "去补材料", "url": f"/cases/{case_no}"})
    elif blocker in ("STALE", "WAIT_APPROVAL", "OPEN_ISSUE"):
        out.append({"label": "转人工催办", "action": "escalate", "case_no": case_no})
    elif blocker == "BATCH_HOLD" and case_no:
        out.append({"label": "查看付款批次", "url": f"/cases/{case_no}"})

    if not any(e.get("ok") for e in evidence):
        out.append({"label": "转人工", "action": "escalate", "case_no": case_no})

    if case_no:
        out.append({"label": "看这张单", "url": f"/cases/{case_no}"})
    if not out:
        out.append({"label": "还有别的问题", "action": "ask"})
    return out[:3]


def synthesize(state, outcome, spec) -> dict:
    """返回 {answer, clauses, suggestions, guard_hits}。"""
    evidence = assemble_evidence(getattr(outcome, "evidence", None) or [])
    text = render_answer(state, outcome, spec)
    text, guard_hits = finalize_text(text, evidence, state)

    clauses: list[str] = []
    for e in evidence:
        for c in (e.get("data") or {}).get("clauses") or []:
            no = c.get("clause_no")
            if no and no not in clauses:
                clauses.append(no)

    return {
        "answer": text,
        "clauses": clauses,
        "suggestions": compose_suggestions(state, evidence, text),
        "guard_hits": guard_hits,
        "anchors": extract_anchors(text),
        "forbidden": assert_forbidden(text),
    }
