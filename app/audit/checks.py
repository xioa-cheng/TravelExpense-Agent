# -*- coding: utf-8 -*-
"""审计规则：8 个纯函数，输入是 loader 的快照，输出是 findings 列表。

设计约束（这是审计报告能"可复算"的全部原因）：
- 每个函数只读 facts，不查库、不调模型、不读写文件；
- 同一份 facts 跑两次，输出逐字相同；
- 每条 finding 必须带可回查的证据指针（event_id / decision_id / 条款号 / case_id）。

新增检查项的姿势：写一个 (facts) -> list[dict]，加进 CHECKS 元组，别改别的。
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Any, Callable

from app.audit.loader import Scope

Facts = dict[str, Any]
Finding = dict[str, Any]

# 标准事件枚举。A2 用它判定"非标准命名"，改这里等于改判定口径。
STANDARD_EVENTS = {
    "CASE_CREATED", "N1.approved", "N2.submitted", "N3.pass", "N3.adjust",
    "N4.confirm", "N4.hold", "N5.pass", "N5.ready", "N6.approved", "N8.paid",
}

# 条款号形态：第3条 / C005-2 / 环节3
CLAUSE_RE = re.compile(r"第\d+条|C\d+-\d+|环节\d+")

# N3 阶段必须出现的工具
REQUIRED_TOOLS = ["check_missing"]

_ACTION_LABEL = {"approve": "批准", "reject": "驳回", "return": "退回",
                 "reduce": "核减", "hold": "暂缓", "pay": "付款"}


def _finding(check_id: str, check_name: str, severity: str, title: str,
             subject: str, message: str, evidence: dict, suggestion: str) -> Finding:
    return {
        "check_id": check_id,
        "check_name": check_name,
        "severity": severity,
        "title": title,
        "subject": subject,
        "message": message,
        "evidence": evidence,
        "suggestion": suggestion,
        "source": "rule",
    }


# ---------------------------------------------------------------------------
# A1 同一单据同一事件类型写入了多次
# ---------------------------------------------------------------------------
def check_a1(facts: Facts) -> list[Finding]:
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for e in facts["events"]:
        et = e.get("event_type") or ""
        if et.startswith("N") and "." in et:
            groups[(e["case_id"], et)].append(e)

    out: list[Finding] = []
    for (case_id, event_type), rows in sorted(groups.items()):
        if len(rows) < 2:
            continue
        payloads = {json.dumps(r.get("payload") or {}, sort_keys=True, ensure_ascii=False) for r in rows}
        times = " | ".join(str(r.get("created_at")) for r in rows)
        same = "payload 完全相同" if len(payloads) == 1 else f"payload 有 {len(payloads)} 种"
        out.append(_finding(
            "A1", "同节点同动作重复留痕", "P1",
            f"{event_type} 重复 {len(rows)} 次", case_id,
            f"同一单据的 {event_type} 写入了 {len(rows)} 条，时间 {times}，{same}",
            {"event_ids": [r.get("event_id") for r in rows],
             "event_type": event_type, "count": len(rows)},
            "检查该节点 event 写入位置是否在 interrupt() 之前，resume 重放会导致重复",
        ))
    return out


# ---------------------------------------------------------------------------
# A2 事件名不在标准枚举内
# ---------------------------------------------------------------------------
def check_a2(facts: Facts) -> list[Finding]:
    groups: dict[str, list[str]] = defaultdict(list)
    for e in facts["events"]:
        groups[e.get("event_type") or ""].append(e["case_id"])

    out: list[Finding] = []
    for event_type, case_ids in sorted(groups.items()):
        if event_type in STANDARD_EVENTS or not event_type:
            continue
        uniq = sorted(set(case_ids))
        suffix = "，建议统一为 N2.submitted" if event_type.startswith("N2.") else ""
        out.append(_finding(
            "A2", "事件命名规范", "P2",
            f"非标准事件名 {event_type}", "全局",
            f"事件类型 {event_type} 不在标准枚举内，共 {len(case_ids)} 条，涉及 {', '.join(uniq)}{suffix}",
            {"event_type": event_type, "count": len(case_ids), "case_ids": uniq},
            "统一事件名并补一份事件类型枚举校验，避免下游按前缀分组时漏算",
        ))
    return out


# ---------------------------------------------------------------------------
# B1 申报 / 核定 / 批准 三个金额的自洽
# ---------------------------------------------------------------------------
def check_b1(facts: Facts) -> list[Finding]:
    out: list[Finding] = []
    for c in facts["cases"]:
        est = c.get("estimated_cost_cents")
        calc = c.get("calculated_cents")
        appr = c.get("approved_amount_cents")
        if calc is None:
            continue
        if appr is not None and calc is not None and appr > calc:
            out.append(_finding(
                "B1", "金额链路自洽", "P0",
                "批准金额超过核定金额", c["case_id"],
                f"申报 {est} / 核定 {calc} / 批准 {appr}，批准超出核定 {appr - calc} 分",
                {"estimated": est, "calculated": calc, "approved": appr},
                "核对批准环节的金额取值来源",
            ))
        if est is not None and calc > est:
            out.append(_finding(
                "B1", "金额链路自洽", "P0",
                "核定金额超过申报金额", c["case_id"],
                f"申报 {est} / 核定 {calc}，核定超出申报 {calc - est} 分",
                {"estimated": est, "calculated": calc},
                "核对核减逻辑，核定不应高于申报",
            ))
    return out


# ---------------------------------------------------------------------------
# B2 付款回执是否带金额与到账时间
# ---------------------------------------------------------------------------
def check_b2(facts: Facts) -> list[Finding]:
    missing: list[str] = []
    for c in facts["cases"]:
        rec = c.get("payment_receipt")
        if not rec:
            continue
        if not isinstance(rec, dict) or "amount_cents" not in rec or "paid_at" not in rec:
            missing.append(c["case_id"])
    if not missing:
        return []
    return [_finding(
        "B2", "付款回执完整性", "P1",
        "付款回执缺少金额与时间", f"{len(missing)} 笔",
        f"回执仅存编号，无 amount_cents / paid_at，无法与批准金额核对：{', '.join(missing)}",
        {"cases": missing},
        "回执结构补齐金额、到账时间、付款账户，否则付款环节无法对账",
    )]


# ---------------------------------------------------------------------------
# C2 解释里引用的条款是否都在检索命中池内
# ---------------------------------------------------------------------------
def check_c2(facts: Facts) -> list[Finding]:
    out: list[Finding] = []
    for t in facts["rag_traces"]:
        pool: set[str] = set()
        for h in t.get("hits") or []:
            if not isinstance(h, dict):
                continue
            if h.get("clause_no"):
                pool.add(str(h["clause_no"]))
            first_line = (str(h.get("content") or "").splitlines() or [""])[0]
            m = CLAUSE_RE.search(first_line)
            if m:
                pool.add(m.group())
        cited = set(CLAUSE_RE.findall(t.get("basis") or ""))
        ghost = sorted(cited - pool)
        if not ghost:
            continue
        out.append(_finding(
            "C2", "条款引用对账", "P0",
            "解释引用了检索池外的条款", t["case_id"],
            f"{t.get('location') or t.get('node') or '检索'} 引用 {ghost}，不在命中条款 {sorted(pool)} 内",
            {"location": t.get("location"), "node": t.get("node"),
             "ghost": ghost, "pool": sorted(pool),
             "trace_id": t.get("trace_id")},
            "解释只能引用 hits 内的条款号，需检查生成逻辑",
        ))
    return out


def c2_summary(facts: Facts) -> dict:
    """报告首页的"通过项"要一个可核对的覆盖数，单独算，不算检查项。"""
    total_cited = 0
    bad = 0
    for t in facts["rag_traces"]:
        pool: set[str] = set()
        for h in t.get("hits") or []:
            if not isinstance(h, dict):
                continue
            if h.get("clause_no"):
                pool.add(str(h["clause_no"]))
            first_line = (str(h.get("content") or "").splitlines() or [""])[0]
            m = CLAUSE_RE.search(first_line)
            if m:
                pool.add(m.group())
        cited = set(CLAUSE_RE.findall(t.get("basis") or ""))
        total_cited += len(cited)
        if cited - pool:
            bad += 1
    return {"traces": len(facts["rag_traces"]), "cited": total_cited, "bad": bad}


# ---------------------------------------------------------------------------
# C3 经过 N3 的单据是否跑了必查工具
# ---------------------------------------------------------------------------
def check_c3(facts: Facts) -> list[Finding]:
    n3_cases = {e["case_id"] for e in facts["events"] if (e.get("event_type") or "").startswith("N3.")}
    tools_by_case: dict[str, set[str]] = defaultdict(set)
    for t in facts["tool_traces"]:
        tools_by_case[t["case_id"]].add(t.get("tool_name") or "")

    out: list[Finding] = []
    for c in facts["cases"]:
        case_id = c["case_id"]
        if case_id not in n3_cases:
            continue
        tools = tools_by_case.get(case_id, set())
        for required in REQUIRED_TOOLS:
            if required in tools:
                continue
            out.append(_finding(
                "C3", "N3 必查工具覆盖", "P1",
                f"N3 未调用必查工具 {required}", case_id,
                f"该单经过 N3 财务初检，但工具轨迹中没有 {required}",
                {"case_id": case_id, "tools": sorted(t for t in tools if t)},
                "必查项应由代码强制，不能只靠模型自行决定",
            ))
        alloc = c.get("project_allocation") or {}
        if c.get("project_confirmed") and alloc and "check_project" not in tools:
            out.append(_finding(
                "C3", "N3 必查工具覆盖", "P1",
                "N3 未核对项目信息", case_id,
                f"该单最终确认了项目承担 {json.dumps(alloc, ensure_ascii=False)}，但 N3 工具轨迹中没有 check_project",
                {"case_id": case_id, "allocation": alloc, "tools": sorted(t for t in tools if t)},
                "有项目归属的单据应在初检阶段核对项目，建议将 check_project 提为有项目时的必查项",
            ))
    return out


# ---------------------------------------------------------------------------
# D1 批准与付款是否为同一角色（不相容职务分离）
# ---------------------------------------------------------------------------
def check_d1(facts: Facts) -> list[Finding]:
    roles: dict[str, dict[str, str]] = defaultdict(dict)
    for d in facts["decisions"]:
        node = d.get("node") or ""
        if node in ("N6", "N8") and node not in roles[d["case_id"]]:
            roles[d["case_id"]][node] = d.get("role") or ""

    out: list[Finding] = []
    for case_id, by_node in sorted(roles.items()):
        n6, n8 = by_node.get("N6"), by_node.get("N8")
        if n6 and n8 and n6 == n8:
            out.append(_finding(
                "D1", "批准与付款分离", "P0",
                "批准人与付款人为同一角色", case_id,
                f"N6 批准与 N8 付款均为 {n6}",
                {"n6": n6, "n8": n8},
                "不相容职务分离失效，需拆分为两个岗位",
            ))
    return out


# ---------------------------------------------------------------------------
# E1 某角色在某节点长期只有一种动作
# ---------------------------------------------------------------------------
def check_e1(facts: Facts) -> list[Finding]:
    groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    for d in facts["decisions"]:
        action = (d.get("decision") or {}).get("action") or ""
        groups[(d.get("role") or "", d.get("node") or "")].append(action)

    out: list[Finding] = []
    for (role, node), actions in sorted(groups.items()):
        if len(actions) < 5:
            continue
        uniq = {a for a in actions if a}
        if len(uniq) != 1:
            continue
        action = uniq.pop()
        label = _ACTION_LABEL.get(action, action)
        out.append(_finding(
            "E1", "审批行为集中度", "P3",
            f"{role} 在 {node} 全部为 {label}", f"{role} / {node}",
            f"{len(actions)} 次处理全部为 {label}，无驳回、无退回、无核减",
            {"role": role, "node": node, "count": len(actions), "action": action},
            "样本量小时可能正常，建议扩大样本后复核是否存在形式审批",
        ))
    return out


# ---------------------------------------------------------------------------
# 注册表
# ---------------------------------------------------------------------------
CHECKS: tuple[tuple[str, str, str, Callable[[Facts], list[Finding]]], ...] = (
    ("A1", "同节点同动作重复留痕", "case_event", check_a1),
    ("A2", "事件命名规范", "case_event", check_a2),
    ("B1", "金额链路自洽", "reimbursement_case", check_b1),
    ("B2", "付款回执完整性", "reimbursement_case", check_b2),
    ("C2", "条款引用对账", "rag_trace", check_c2),
    ("C3", "N3 必查工具覆盖", "tool_trace", check_c3),
    ("D1", "批准与付款分离", "human_decision", check_d1),
    ("E1", "审批行为集中度", "human_decision", check_e1),
)

SEVERITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


def run_checks(facts: Facts) -> list[Finding]:
    findings: list[Finding] = []
    for _, _, _, fn in CHECKS:
        findings.extend(fn(facts))
    findings.sort(key=lambda f: (SEVERITY_ORDER.get(f["severity"], 9),
                                 f["check_id"], str(f["subject"])))
    return findings
