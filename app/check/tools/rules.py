# -*- coding: utf-8 -*-
"""check_rules：把 N3 财务初检的历史判定，翻译成结构化的核查发现。

数据来源只有一个：`human_decision` 里 N3 的 `ai_summary` 自由文本。
它形如：

    缺件：无
    重复票据：无
    超标：否
    项目归属：P101（承担待项目负责人确认）

这是**当天那次初检的结论**，不是当前库的实时判定。两者必须分清：
`case_attachment` 至今 0 行，票据级核查在现在这一刻根本没有数据源，
所以输出里会带 `unverified`，绝不写"未发现重复票据"。
"""

from __future__ import annotations

from app.check import evidence
from app.check.gateway import Unavailable, load_case
from app.check.tools._base import ToolContext, ToolResult, unavailable

# 只看这几行；其余（制度依据的长文本）不进 facts，避免把 600 字依据塞进答案
_INTERESTING = ("缺件", "重复票据", "超标", "项目归属")

# 编号空间：R1–R5 专属于"规则核查"。已归档的审计旁路用 A1–E1，两套含义完全不同
# （审计 A1 = 同节点重复留痕，这里 R1 = 存在缺件）。混用会让同一份报告被读错，
# 所以 `_finding` 拒绝未登记的编号，`tools/__init__.py` 在启动时再断言一次前缀。
CHECK_IDS: dict[str, str] = {
    "R1": "存在缺件",
    "R2": "疑似重复票据",
    "R3": "存在超标",
    "R4": "项目承担待确认",
    "R5": "金额尚未核定",
}


def _split_kv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip().lstrip("-*• ").strip()
        sep = "：" if "：" in line else (":" if ":" in line else "")
        if not sep:
            continue
        key, value = line.split(sep, 1)
        key, value = key.strip(), value.strip()
        if key and value and len(key) <= 12:
            out[key] = value
    return out


def _summary_text(block: dict) -> str:
    for key in ("ai_precheck_summary", "ai_review_summary", "summary"):
        value = block.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _finding(check_id: str, severity: str, title: str, detail: str) -> dict:
    if check_id not in CHECK_IDS:
        raise ValueError(f"未登记的 check_id：{check_id}，必须先在 CHECK_IDS 里登记含义")
    return {"check_id": check_id, "severity": severity, "title": title, "detail": detail}


async def check_rules(ctx: ToolContext, case_no: str) -> ToolResult:
    try:
        data = await load_case(ctx.viewer, case_no)
    except Unavailable:
        return unavailable(case_no)

    findings: list[dict] = []
    unverified: list[str] = []

    n3 = data["last_decisions"].get("N3")
    if n3 is None:
        unverified.append("该单没有 N3 财务初检记录，缺件 / 超标 / 项目归属三项无法核查")
        parsed: dict[str, str] = {}
    else:
        parsed = _split_kv(_summary_text(n3["ai_summary"]))
        parsed = {k: v for k, v in parsed.items() if k in _INTERESTING}

        missing = parsed.get("缺件", "")
        if missing and missing not in ("无", "否", "没有"):
            findings.append(_finding("R1", "P1", "存在缺件", missing))

        dup = parsed.get("重复票据", "")
        if dup and dup not in ("无", "否", "没有"):
            findings.append(_finding("R2", "P1", "疑似重复票据", dup))

        over = parsed.get("超标", "")
        if over.startswith("是") or over in ("有", "超标"):
            findings.append(_finding("R3", "P1", "存在超标", "N3 初检标记超标，需核减或走例外审批"))

        project = parsed.get("项目归属", "")
        if "待" in project or "确认" in project:
            findings.append(_finding("R4", "P2", "项目承担待确认", project))

    # 当前库能否复核：附件表是空的，这一点必须写进答案
    if data["attachment_count"] == 0:
        unverified.append("票据级核查（重复票据 / 金额自洽）当前无数据源：附件表 0 行，无法复核")
    elif parsed.get("重复票据", "无") in ("无", "否"):
        unverified.append("重复票据仅有 N3 历史结论，未做票据级复核")

    # 金额链路：申报预估 vs 财务核定，只做"是否已核定"的陈述，不做自洽判断
    calc = data["amounts"]["calculated_cents"]
    if calc is None:
        findings.append(_finding("R5", "P2", "金额尚未核定", "calculated_cents 为空，财务核定未完成"))

    if findings:
        summary = "；".join(f"[{f['severity']}] {f['title']}" for f in findings)
    elif parsed:
        summary = "N3 初检摘要未见异常（缺件 / 重复票据 / 超标 / 项目归属均为正常）"
    else:
        summary = "无可用判定记录，规则核查未完成"

    ref = await evidence.record(
        run_id=ctx.run_id, tool="check_rules", case_no=case_no, kind="rules",
        summary=summary,
        payload={"case_no": case_no, "parsed": parsed, "findings": findings,
                 "unverified": unverified, "attachment_count": data["attachment_count"]},
    )
    return ToolResult(
        ok=True,
        summary=summary,
        facts={"case_no": case_no, "findings": findings, "unverified": unverified, "parsed": parsed},
        evidence_id=ref.evidence_id,
    )
