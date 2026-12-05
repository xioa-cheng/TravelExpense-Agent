# -*- coding: utf-8 -*-
"""StubModel：写死决策、不联网、不需要 API key。

它是 harness 化的第一条验收：关掉模型还能跑通全链路。
也解决了自测的硬问题——LLMClient 没有 key 时构造就抛错，
想验证"循环对不对"不该被迫先买一个 key。
"""

from __future__ import annotations

import re
from typing import Any

_USER_BLOCK = re.compile(r"\[用户这句话\]\s*\n(.+?)(?:\n\n|$)", re.S)
# 通用标识符：字母开头、含数字。刻意不写死单号格式——那是业务知识，
# harness 不该认识它。库里的单号既有 BX 开头也有 N5GAP002 这种。
_ID_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]{2,15}")


def first_id(text: str) -> str:
    for t in _ID_TOKEN.findall(text or ""):
        if any(c.isdigit() for c in t):
            return t.upper()
    return ""


def extract_user_text(messages: list[dict]) -> str:
    """从装配好的窗口里取用户这句话。取不到就用最后一条 user 消息。"""
    for m in reversed(messages):
        if m.get("role") != "user":
            continue
        hit = _USER_BLOCK.search(m.get("content") or "")
        if hit:
            return hit.group(1).strip()
        return (m.get("content") or "").strip()
    return ""


class StubModel:
    """按工具集猜域，返回该域的第一步决策；第二轮直接给答案。

    刻意做得"笨"：它只证明链路能通、闸门能拦、trace 完整，
    不证明答案质量。答案质量由评测集负责，两件事不要混。
    """

    def __init__(self, answer: str = "", fail_on_call: int = 0,
                 echo_evidence: bool = False) -> None:
        self.n = 0
        self.answer = answer
        self.fail_on_call = fail_on_call      # 第几次调用抛错，用于测降级
        self.echo_evidence = echo_evidence    # 第二轮直接复述证据，答案来自真实工具结果

    def chat(self, messages: list[dict], *, temperature: float = 0.0) -> str:
        return self.answer or "（stub 兜底回答）"

    def chat_json(self, messages: list[dict], *, temperature: float = 0.0) -> dict:
        return {"intent": "policy", "confidence": 0.9}

    def chat_with_tools(self, messages: list[dict], tools: list[dict], *,
                        temperature: float = 0.0) -> dict:
        self.n += 1
        if self.fail_on_call and self.n == self.fail_on_call:
            raise RuntimeError("stub 故意失败")

        names = {t.get("function", {}).get("name") for t in tools}
        user_text = extract_user_text(messages)
        case_no = first_id(user_text)

        # 判"第几轮"不能靠内部计数器：同一个 stub 实例会被多个会话复用，
        # 计数器一累积，第二个会话就永远进不了第一轮（自测时真踩过）。
        # 改为看窗口里有没有证据段——这是无状态的，也是回放模型该有的性质。
        has_evidence = any("[已查到的事实]" in (m.get("content") or "") for m in messages)

        if not has_evidence:
            # 第一轮：调本域最能拿到证据的那个工具
            # service 域优先建单：这个域的全部意义就是建单，先查状态没有意义
            if "create_ticket" in names:
                return self._calls([{
                    "name": "create_ticket",
                    "arguments": {"category": "APPROVAL_STUCK", "title": "审批卡住",
                                  "detail": user_text[:120], "case_no": case_no},
                }])
            if "get_case_status" in names and case_no:
                return self._calls([{"name": "get_case_status", "arguments": {"case_no": case_no}}])
            if "get_policy_clause" in names:
                return self._calls([{"name": "get_policy_clause", "arguments": {"question": user_text}}])
            if "diagnose_case_blocker" in names and case_no:
                return self._calls([{"name": "diagnose_case_blocker", "arguments": {"case_no": case_no}}])
            return {"content": "", "tool_calls": []}

        # 第二轮：收口（有答案就给答案，没答案就复述证据；两者都没有就返回空，
        # 让降级路径接管 —— 宁可明说"没查到"，也不要编一句看起来像答案的话）
        if self.echo_evidence and not self.answer:
            for m in messages:
                c = m.get("content") or ""
                if "[已查到的事实]" not in c:
                    continue
                seg = c.split("[已查到的事实]", 1)[1]
                bullets = [ln.strip()[2:] for ln in seg.splitlines()
                           if ln.strip().startswith("- ")]
                if bullets:
                    return {"content": "根据系统记录：" + "；".join(bullets[:3]), "tool_calls": []}
        if self.answer:
            return {"content": self.answer, "tool_calls": []}
        return {"content": "", "tool_calls": []}

    @staticmethod
    def _calls(items: list[dict]) -> dict[str, Any]:
        return {
            "content": "",
            "tool_calls": [
                {"id": f"stub_call_{i}", "name": it["name"], "arguments": it.get("arguments") or {}}
                for i, it in enumerate(items)
            ],
        }
