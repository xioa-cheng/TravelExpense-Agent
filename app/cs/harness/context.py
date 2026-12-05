# -*- coding: utf-8 -*-
"""上下文装配：模型看什么的唯一决策点。

三条硬规则（违反即评审不通过）：
  规则 1  前缀稳定。system 段只由「域 + 角色」决定，不许出现时间、用户名、单号、
          session_id —— 前缀变一个字节，KV Cache 全失效，成本 ×10。
  规则 2  段顺序固定，不许运行时排序。
  规则 3  历史只追加、裁剪只从尾部丢，永不改写已发出的消息。

四类策略落到四个位置（对应 W5 的 write / select / compress / isolate）：
  write    只写"查过的"事实，每条带来源          → evidence 段
  select   provider 各自设预算，总预算统一校验     → Provider
  compress 双轨：历史可模型摘要，工具结果只规则压缩  → summarize / envelope
  isolate  域隔离 + 信封 + 每轮重建窗口            → build

本文件不含任何业务词：优先保留哪几个字段这种事，属于业务，不该在这里硬编码。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Protocol

from app.cs.harness.ports import DomainSpec, ToolResult

# 总预算与各段预算（token 近似值，中文按 1 字 ≈ 1 token 保守估）
TOTAL_BUDGET = 3200
SECTION_BUDGET = {
    "rules": 600,      # 域规则 + 角色 + 禁语提醒：永不裁
    "tickets": 300,    # 未关闭工单
    "memory": 280,     # 长期记忆（episodic + procedural）
    "summary": 400,    # 滚动摘要
    "turns": 1200,     # 最近 3 轮原文
    "evidence": 600,   # 本轮工具信封
    "reserve": 100,    # 留给模型输出
}

ENVELOPE_DATA_LIMIT = 800
ENVELOPE_SUMMARY_LIMIT = 80


def estimate(text: str) -> int:
    """token 估算：中文按 1 字 1 token 保守估，宁多算不少算。"""
    return len(text or "")


# ---------------------------------------------------------------------------
# Provider：记忆不是图节点，是装配期的一个 provider
# ---------------------------------------------------------------------------
class Provider(Protocol):
    name: str
    priority: int          # 越小越先装配、越晚被裁
    budget: int

    def load(self, spec: DomainSpec, state: Any, evidence: list[dict]) -> str: ...


@dataclass
class RulesProvider:
    """域规则 + 角色 + 禁语提醒。这是稳定前缀的一部分，永不裁。"""

    name: str = "rules"
    priority: int = 0
    budget: int = SECTION_BUDGET["rules"]

    def load(self, spec: DomainSpec, state: Any, evidence: list[dict]) -> str:
        role = "坐席" if getattr(state.viewer, "is_full_access", False) else "员工"
        return (f"{spec.system_prompt}\n\n"
                f"[当前身份] {role}，工号 {getattr(state.viewer, 'employee_id', '') or '未知'}\n"
                f"[纪律] 只用已查到的事实回答；不承诺时间；不替审批人表态；"
                f"查不到就说查不到。")


@dataclass
class TicketHistoryProvider:
    """跨会话仍然成立的事实：你还有哪些事没结。"""

    name: str = "tickets"
    priority: int = 1
    budget: int = SECTION_BUDGET["tickets"]
    open_tickets: list[dict] | None = None

    def load(self, spec: DomainSpec, state: Any, evidence: list[dict]) -> str:
        rows = self.open_tickets or []
        if not rows:
            return ""
        lines = [f"- {r.get('ticket_no')} [{r.get('status')}] {r.get('title', '')[:40]}" for r in rows[:3]]
        return "[你名下未关闭的工单]\n" + "\n".join(lines)


@dataclass
class MemoryProvider:
    """长期记忆。只放两类，第三类（语义）不在这里。

    - episodic   按单号直查：同一张单上次查到什么，直接带出来，不用重查一遍；
    - procedural 条件匹配：某个部门/节点/卡点的通行处理办法。
    语义记忆不在这张表里 —— 它就是 RagService + knowledge/index，再建一套
    向量库等于把同一份制度存两遍，两边还会不一致。

    记忆必须"能被证伪"：每条都带 evidence_ref（哪次工具调用得出的），
    没有证据的结论不许进记忆，否则它会在每一轮被当成事实复述。
    """

    name: str = "memory"
    priority: int = 2
    budget: int = SECTION_BUDGET["memory"]
    entries: list[dict] | None = None

    def load(self, spec: DomainSpec, state: Any, evidence: list[dict]) -> str:
        rows = self.entries or []
        if not rows:
            return ""
        # 本轮提到具体单号时只带该单的记忆：把别的单的旧结论也塞进来，
        # 模型很容易把 A 单的进度安到 B 单头上（答案看着合理，事实全错）。
        nos = [str(n).upper() for n in ((getattr(state, "entities", {}) or {}).get("case_no") or [])]
        picked: list[dict] = []
        for r in rows:
            subj = str(r.get("subject") or "").upper()
            if r.get("kind") == "episodic":
                if nos and subj and subj not in nos:
                    continue
                picked.append(r)
            else:
                picked.append(r)
            if len(picked) >= 4:
                break
        if not picked:
            return ""
        lines = []
        for r in picked:
            mark = "上次查过" if r.get("kind") == "episodic" else "经验"
            lines.append(f"- [{mark}] {r.get('content', '')[:110]}")
        return "[我还记得的事]\n" + "\n".join(lines)


@dataclass
class SummaryProvider:
    """滚动摘要。刻意放在原文之前：先给结论，再给细节。"""

    name: str = "summary"
    priority: int = 3
    budget: int = SECTION_BUDGET["summary"]

    def load(self, spec: DomainSpec, state: Any, evidence: list[dict]) -> str:
        s = (state.summary or "").strip()
        return f"[早前对话摘要]\n{s}" if s else ""


@dataclass
class RecentTurnProvider:
    """最近 3 轮原文。从最旧丢，永不丢当前轮。"""

    name: str = "turns"
    priority: int = 4
    budget: int = SECTION_BUDGET["turns"]
    turns: list[dict] | None = None

    def load(self, spec: DomainSpec, state: Any, evidence: list[dict]) -> str:
        return ""      # 原文以 messages 形式进窗口，不走文本段（见 build）


@dataclass
class EvidenceProvider:
    """本轮工具信封。放最后 = 离模型输出最近，注意力最集中。"""

    name: str = "evidence"
    priority: int = 5
    budget: int = SECTION_BUDGET["evidence"]

    def load(self, spec: DomainSpec, state: Any, evidence: list[dict]) -> str:
        if not evidence:
            return ""
        lines: list[str] = []
        hints: list[str] = []
        for e in evidence:
            # _hint 是给模型的指令（"必须再查一次""可以收口了"），不是事实。
            # 混进列表会被当成一条证据，进而被抄进答案。
            if e.get("tool") == "_hint":
                if e.get("summary"):
                    hints.append(str(e["summary"]))
                continue
            if not e.get("ok") and e.get("reason"):
                lines.append(f"- ({e.get('tool')}) 未成功：{e.get('reason')}")
                continue
            summary = e.get("summary") or ""
            data = e.get("data") or {}
            payload = json.dumps(data, ensure_ascii=False, default=str) if data else ""
            lines.append(f"- ({e.get('tool')}) {summary}" + (f"\n  {payload}" if payload else ""))
        if not lines:                       # 只有指令、没有事实：别伪造一个空标题
            return "\n".join(hints)
        return "\n".join(["[已查到的事实]", *lines, *[f"提示：{h}" for h in hints]])


DEFAULT_PROVIDERS: tuple[Provider, ...] = (
    RulesProvider(), TicketHistoryProvider(), MemoryProvider(), SummaryProvider(),
    RecentTurnProvider(), EvidenceProvider(),
)


# ---------------------------------------------------------------------------
# ContextManager
# ---------------------------------------------------------------------------
class ContextManager:
    def __init__(self, providers: tuple[Provider, ...] | None = None,
                 total_budget: int = TOTAL_BUDGET, model: Any = None) -> None:
        self.providers = providers or DEFAULT_PROVIDERS
        self.total_budget = total_budget
        self.model = model

    # ---------------- 装配 ----------------
    def build(self, spec: DomainSpec, state: Any, evidence: list[dict]) -> list[dict]:
        segments: list[tuple[int, str, str]] = []
        for p in sorted(self.providers, key=lambda x: x.priority):
            text = (p.load(spec, state, evidence) or "").strip()
            if not text:
                continue
            limit = p.budget
            if estimate(text) > limit:
                text = text[:limit] + "…"
            segments.append((p.priority, p.name, text))

        # 裁剪顺序写死：从 priority 最大的开始砍，rules(0) 永远不动
        while segments and sum(estimate(s[2]) for s in segments) > self.total_budget - SECTION_BUDGET["reserve"]:
            idx = max(range(len(segments)), key=lambda i: segments[i][0])
            if segments[idx][0] == 0:      # 只剩 rules，不许再砍
                break
            priority, name, text = segments.pop(idx)
            if len(text) > 80:             # 留一半，别整段抹掉
                segments.insert(idx, (priority, name, text[: len(text) // 2] + "…"))

        system_text = "\n\n".join(s[2] for s in segments if s[1] == "rules")
        context_text = "\n\n".join(s[2] for s in segments if s[1] != "rules")

        messages: list[dict] = [{"role": "system", "content": system_text or spec.system_prompt}]

        # 最近几轮原文：只追加、只从最旧丢
        turns = list(getattr(self, "_turns", []) or [])
        if turns:
            budget = SECTION_BUDGET["turns"]
            picked: list[dict] = []
            for t in reversed(turns):              # 从最新往回挑
                if estimate(t.get("content", "")) > budget:
                    break
                budget -= estimate(t.get("content", ""))
                picked.append(t)
            messages.extend(reversed(picked))

        tail = [context_text, f"[用户这句话]\n{state.query}"]
        pending = getattr(state, "pending_action", None)
        if pending is not None:
            tail.append(f"[还有一件事等你确认]\n{json.dumps(pending.to_dict(), ensure_ascii=False)}")
        messages.append({"role": "user", "content": "\n\n".join(x for x in tail if x)})
        return messages

    def set_turns(self, turns: list[dict]) -> None:
        """由 service 在装配前注入最近几轮原文。"""
        self._turns = turns

    def fork(self) -> "ContextManager":
        """每次请求一个独立实例。

        provider 上挂着 `open_tickets`、`_turns` 这类**请求级**状态。全进程共用
        一个 ContextManager 的后果真踩到了：上一个会话（别的员工）的未关闭工单
        留在 provider 里，下一次装配又被塞进模型窗口，答案里就出现了别人的工单号。
        这类串线不报错、不告警，只有人工读答案才看得出来，必须从结构上堵死。
        """
        provs = tuple(type(p)() for p in self.providers)
        return ContextManager(providers=provs, total_budget=self.total_budget,
                              model=self.model)

    # ---------------- 信封：工具结果进模型前先压缩 ----------------
    def envelope(self, res: ToolResult) -> dict:
        """压缩是规则，不是生成。让模型总结工具返回 = 给它一次改写事实的机会。"""
        summary = (res.summary or "")[:ENVELOPE_SUMMARY_LIMIT]
        data = res.data or {}
        truncated = res.truncated
        raw = json.dumps(data, ensure_ascii=False, default=str)
        if len(raw) > ENVELOPE_DATA_LIMIT:
            data = _rule_compress(data, ENVELOPE_DATA_LIMIT)
            truncated = True
        return {"ok": res.ok, "summary": summary, "data": data,
                "reason": res.reason, "truncated": truncated}

    # ---------------- A 轨：历史摘要（唯一允许用模型的压缩） ----------------
    SUMMARY_PROMPT = (
        "把下面这段客服对话压成不超过 4 句。必须逐字保留：单号、金额、条款号、"
        "用户的明确诉求、已经给出的结论。不要评价用户情绪，不要补充对话里没有的信息。\n"
        "注意：「已经给出的结论」要**原句照抄**（整句搬进摘要即可），"
        "不要换措辞、不要合并改写、不要润色。结论被改写就等于结论被替换，"
        "而这份摘要会被用来回答用户的下一个问题。"
    )

    def summarize(self, history: list[dict], prev_summary: str = "",
                  anchors: list[str] | None = None, conclusion: str = "") -> str:
        """滚动摘要 + 锚点校验 + 结论原句追加。

        A 轨可以用模型（历史是叙述，改写不损失事实性，错了下一轮还能重查）；
        B 轨（工具结果）绝不能用模型 —— 那是事实。
        压缩后锚点缺失就回退未压缩版本：宁可多花 token，不可丢单号。

        `conclusion` 是必须原样活下去的那句结论。**由代码追加，不指望模型抄。**
        实测（evaluation/cs_compress_ab.py）：只写提示词要求"原句照抄"，
        20 个真实会话里只有 40% 真的照抄了，其余被润色成同义句。
        "压成 4 句 + 逐字保留结论" 这两个要求同时交给模型是自相矛盾的，
        它必然在"短"和"准"之间选短。所以：叙述归模型，事实归代码。
        """
        if not history:
            return prev_summary
        raw = "\n".join(f"{m.get('role')}: {m.get('content', '')[:300]}" for m in history[-12:])
        if self.model is None:
            return _with_conclusion(_rule_summary(raw, prev_summary, anchors or []), conclusion)

        try:
            text = self.model.chat(
                [{"role": "system", "content": self.SUMMARY_PROMPT},
                 {"role": "user", "content": (f"[上一版摘要]\n{prev_summary}\n\n" if prev_summary else "") + raw}],
                temperature=0.0,
            ).strip()
        except Exception:
            return _with_conclusion(_rule_summary(raw, prev_summary, anchors or []), conclusion)

        if not text:
            return _with_conclusion(_rule_summary(raw, prev_summary, anchors or []), conclusion)
        missing = [a for a in (anchors or []) if a and a not in text]
        if missing:
            # 锚点丢了：不打补丁、不重试改写，直接回退规则版（确定且不丢事实）
            return _with_conclusion(_rule_summary(raw, prev_summary, anchors or []), conclusion)
        return _with_conclusion(text, conclusion)


def _norm_loose(text: str) -> str:
    """去空白与标点后比对：模型常做"标点归一化"，那不算改写事实。"""
    return re.sub(r"[\s:：,，。;；、\-—()（）\[\]【】]", "", text or "")


def _with_conclusion(text: str, conclusion: str) -> str:
    """结论由代码追加。已经有了就不重复加（避免摘要越滚越长）。"""
    c = (conclusion or "").strip()
    if not c:
        return text
    first = c.split("。")[0][:140].strip()
    if not first or _norm_loose(first) in _norm_loose(text):
        return text
    return f"{text} / 结论：{first}".strip()


def _rule_summary(raw: str, prev: str, anchors: list[str]) -> str:
    """规则摘要：锚点前置 + 首句。不做语义改写，因此不可能编造。"""
    head = "".join(a for a in anchors if a)
    first = ""
    for line in raw.splitlines():
        if line.strip() and ":" in line:
            first = line.split(":", 1)[1].strip()[:80]
            break
    parts = [x for x in (prev.strip(), (head + " " + first).strip()) if x]
    return " / ".join(parts)[:400]


def _shrink(v: Any, room: int) -> Any:
    """把一个值截短到 room 字节内。返回 None = 连个壳都放不下。

    截短而不是丢弃：丢掉的字段在模型看来等于"这个事实不存在"，
    截短至少保留"有这么一条 + 开头几个字"，模型知道它被省略了。
    """
    if room <= 8:
        return None
    if isinstance(v, str):
        return v[: max(room - 1, 1)] + "…"
    if isinstance(v, list):
        if not v:
            return []
        keep, used = [], 2
        for item in v:
            size = len(json.dumps(item, ensure_ascii=False, default=str)) + 4
            if used + size > room - 14:
                break
            keep.append(item)
            used += size
        return keep if keep else f"共 {len(v)} 项"
    if isinstance(v, dict):
        out: dict[str, Any] = {}
        used = 2
        for k2, v2 in v.items():
            size = len(k2) + len(json.dumps(v2, ensure_ascii=False, default=str)) + 6
            if used + size > room:
                break
            out[k2] = v2
            used += size
        return out if out else f"共 {len(v)} 个字段"
    return v


def _rule_compress(data: dict, limit: int) -> dict:
    """通用规则压缩：先短标量、再短文本、最后长结构。不含任何业务字段名。

    为什么这么排：模型最需要的是"状态、数字、结论"这类短事实；
    长文本（制度原文、事件列表）可以截，短事实截了就等于没有。

    放不下的字段**截短**、不整条丢。早期版本是 `continue` 跳过，
    结果是：所有字段都很长时输出空字典 —— 压缩比 100%、事实 0%，
    而且不报错，看起来"压得很干净"。阈值扫描实验就是这么把它抓出来的
    （800B 档字段保留率 0.00%）。
    """
    out: dict[str, Any] = {}
    used = 2
    scalars, short_text, rest = [], [], []
    for k, v in (data or {}).items():
        if isinstance(v, (bool, int, float)) or v is None:
            scalars.append((k, v))
        elif isinstance(v, str) and len(v) <= 40:
            short_text.append((k, v))
        else:
            rest.append((k, v))

    for group in (scalars, short_text, rest):
        for k, v in group:
            size = len(k) + len(json.dumps(v, ensure_ascii=False, default=str)) + 6
            if used + size <= limit:
                out[k] = v
                used += size
                continue
            v2 = _shrink(v, limit - used - len(k) - 6)
            if v2 is None:
                continue
            out[k] = v2
            used += len(k) + len(json.dumps(v2, ensure_ascii=False, default=str)) + 6

    if not out and data:
        # 一个字段都塞不下：至少把键名交出去，让模型知道"有这些字段被省略了"，
        # 而不是让它以为工具什么都没返回。
        out = {"_omitted_fields": ",".join(list(data.keys())[:8])}
    return out


def verify_compression(raw: str, compressed: str, anchors: list[str]) -> dict:
    """锚点保留率校验。缺一个就返回 ok=False，调用方据此回退未压缩版本。"""
    total = [a for a in anchors if a]
    missing = [a for a in total if a not in (compressed or "")]
    return {
        "ok": not missing,
        "total": len(total),
        "kept": len(total) - len(missing),
        "missing": missing,
        "ratio": (len(total) - len(missing)) / len(total) if total else 1.0,
    }
