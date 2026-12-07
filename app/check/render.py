# -*- coding: utf-8 -*-
"""把工具结果渲染成"事实清单"。

这一层存在的理由：事实归代码，叙述归模型。金额、状态、单号、条款号全部
从这里出，模型只负责把它们说成人话。渲染结果会原样附在模型叙述之后，
所以模型写错了也改不动这些数字。

渲染纪律：查不到 ≠ 没问题。未核查项必须原样列出，不许省略成"无异常"。
"""

from __future__ import annotations


def _case_block(case: dict, timeline: list[dict], issues: list[dict]) -> list[str]:
    lines = [f"**单据 {case['case_no']}**"]
    lines.append(f"- 状态：{case['status']}；当前待办：{case['pending_role']}")
    money = "｜".join(f"{r['label']} {r['text']}" for r in case.get("amounts", []))
    lines.append(f"- 金额：{money}")
    if case.get("trip_task"):
        lines.append(f"- 事由：{case['trip_task']}（{case.get('trip_location', '')} {case.get('trip_time', '')}）")
    if timeline:
        last = timeline[-1]
        actor = f"{last['actor_role']}{' ' + last['actor_id'] if last.get('actor_id') else ''}"
        lines.append(f"- 最近事件：{last['label']}（{actor} {last['at'][:16]}）")
    if issues:
        lines.append("- 未决事项：" + "；".join(f"{i['issue']}（待 {i['owner_role']}）" for i in issues))
    else:
        lines.append("- 未决事项：无")
    if case.get("updated_at"):
        lines.append(f"- 最后更新：{case['updated_at'][:16]}")
    return lines


def _rules_block(facts: dict) -> list[str]:
    lines = ["**核查发现**"]
    findings = facts.get("findings") or []
    if findings:
        for f in findings:
            lines.append(f"- [{f['severity']}] {f['title']}：{f['detail']}")
    elif facts.get("parsed"):
        lines.append("- 规则项未发现异常（依据 N3 财务初检摘要）")
    else:
        lines.append("- 规则核查未完成：该单没有可用的初检记录")
    for note in facts.get("unverified") or []:
        lines.append(f"- 未核查：{note}")
    return lines


def _policy_block(clauses: list[dict]) -> list[str]:
    lines = ["**制度条款**"]
    for c in clauses:
        lines.append(f"- {c['clause_no'] or c['doc_title']}（{c['doc_title']}）：{c['content']}")
    return lines


def render(intent: str, results: dict[str, dict]) -> tuple[dict, str]:
    """返回 (answer_facts, facts_markdown)。"""
    facts: dict = {"intent": intent, "cases": [], "policy": [], "rules": []}
    blocks: list[str] = []
    missing: list[str] = []

    buckets: dict[str, dict] = {}
    for res in results.values():
        if not res.get("ok"):
            if res.get("error_class") == "UNAVAILABLE" and res.get("facts", {}).get("case_no"):
                missing.append(res["facts"]["case_no"])
            continue
        f = res.get("facts") or {}
        case_no = f.get("case_no") or ""
        bucket = buckets.setdefault(case_no, {"case": None, "timeline": [], "issues": [], "rules": None})
        if "status" in f:
            bucket["case"] = f
        elif "findings" in f:
            bucket["rules"] = f
        elif res.get("items"):
            if "issue" in res["items"][0]:
                bucket["issues"] = res["items"]
            elif "event_type" in res["items"][0]:
                bucket["timeline"] = res["items"]

    for case_no, bucket in buckets.items():
        if bucket["case"] is None:
            continue
        facts["cases"].append({
            "case_no": case_no,
            "status": bucket["case"]["status"],
            "pending_role": bucket["case"]["pending_role"],
            "amounts": bucket["case"]["amounts"],
            "unresolved_count": bucket["case"]["unresolved_count"],
        })
        blocks.extend(_case_block(bucket["case"], bucket["timeline"], bucket["issues"]))
        if bucket["rules"]:
            facts["rules"].append({"case_no": case_no, **bucket["rules"]})
            if len(buckets) <= 2:
                blocks.extend(_rules_block(bucket["rules"]))
        blocks.append("")

    for res in results.values():
        clauses = (res.get("facts") or {}).get("clauses")
        if clauses and res.get("ok"):
            facts["policy"] = clauses
            blocks.extend(_policy_block(clauses))
            blocks.append("")

    if missing:
        for case_no in dict.fromkeys(missing):
            blocks.append(f"**查不到这张单：{case_no}**")
        blocks.append("")

    facts["unavailable"] = list(dict.fromkeys(missing))

    if not blocks:
        blocks.append("_本轮没有可展示的事实。_")

    return facts, "\n".join(blocks).strip()


def brief_facts(facts: dict) -> dict:
    """给 ctx_answer 用的小一号事实：去掉明细，只留结论层。"""
    return {
        "intent": facts.get("intent"),
        "cases": [
            {k: c[k] for k in ("case_no", "status", "pending_role", "unresolved_count")}
            for c in facts.get("cases", [])
        ],
        "findings": [
            {"case_no": r["case_no"], "findings": r.get("findings", []), "unverified": r.get("unverified", [])}
            for r in facts.get("rules", [])
        ],
        "policy": [{"clause_no": c["clause_no"], "title": c["doc_title"]} for c in facts.get("policy", [])],
    }


__all__ = ["render", "brief_facts"]
