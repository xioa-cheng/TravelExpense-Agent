# -*- coding: utf-8 -*-
"""审计取数：只读连接 + 结构化快照。

边界（三条，缺一条就不成立）：
1. 只用 mode=ro 连接，物理上写不进去，不靠自觉；
2. 不 import 业务 DAO / Service / 图，审计是图之外的一条只读旁路；
3. 只取数、不做判断——所有判定在 checks.py 的纯函数里，保证可复算。

scope 的三种写法：
    "all"                      全库
    "C001,C002,C005"           指定单号
    "2026-11-01..2026-11-30"   按单据创建时间区间
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

from app.db.readonly import readonly_engine

__all__ = ["Scope", "parse_scope", "load_case_ids", "load_facts", "snapshot", "readonly_engine"]


# ---------------------------------------------------------------------------
# scope
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Scope:
    case_ids: tuple[str, ...] = ()
    since: str | None = None
    until: str | None = None
    label: str = "全库"

    @property
    def is_all(self) -> bool:
        return not self.case_ids and not self.since and not self.until


def parse_scope(scope: str | None) -> Scope:
    """把字符串 scope 解成结构化条件。解析不了就当全库，但会带上原始标签供报告封面展示。"""
    raw = (scope or "all").strip()
    if not raw or raw.lower() == "all":
        return Scope()

    if ".." in raw:
        left, _, right = raw.partition("..")
        left, right = left.strip(), right.strip()
        if left and right:
            until = right if len(right) > 10 else f"{right} 23:59:59"
            return Scope(since=left, until=until, label=f"{left} ~ {right}")

    ids = tuple(p.strip().upper() for p in raw.split(",") if p.strip())
    if ids:
        return Scope(case_ids=ids, label=f"{len(ids)} 笔指定单据")
    return Scope()


# ---------------------------------------------------------------------------
# 取数
# ---------------------------------------------------------------------------
def _loads(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return default


def _rows(sql: str, params: dict) -> list[dict]:
    with readonly_engine().connect() as conn:
        return [dict(r._mapping) for r in conn.execute(text(sql), params)]


def load_case_ids(scope: Scope) -> list[str]:
    """先按 scope 定单号集合，子表再用这个集合过滤——保证口径一致：
    扫 11 月的单，指的是 11 月创建的单，而不是 11 月发生的事件。"""
    if scope.case_ids:
        placeholders = ", ".join(f":c{i}" for i in range(len(scope.case_ids)))
        rows = _rows(
            f"select case_id from reimbursement_case where case_id in ({placeholders}) order by case_id",
            {f"c{i}": v for i, v in enumerate(scope.case_ids)},
        )
        return [r["case_id"] for r in rows]

    clauses, params = ["1=1"], {}
    if scope.since:
        clauses.append("created_at >= :since")
        params["since"] = scope.since
    if scope.until:
        clauses.append("created_at <= :until")
        params["until"] = scope.until
    rows = _rows(
        f"select case_id from reimbursement_case where {' and '.join(clauses)} order by case_id",
        params,
    )
    return [r["case_id"] for r in rows]


def load_facts(case_ids: list[str]) -> dict[str, Any]:
    """一次性把审计需要的数据全部取回内存，之后所有判定都在内存里做。

    返回结构就是 checks 的输入契约：{cases, events, decisions, tool_traces, rag_traces, stats}
    """
    if not case_ids:
        return {"cases": [], "events": [], "decisions": [], "tool_traces": [],
                "rag_traces": [], "stats": {"cases": 0, "events": 0, "traces": 0, "decisions": 0}}

    params = {f"c{i}": v for i, v in enumerate(case_ids)}
    placeholders = ", ".join(f":c{i}" for i in range(len(case_ids)))

    cases = _rows(
        f"""select case_id, employee_id, trip_task, trip_location, estimated_cost_cents,
                   tentative_project, project_confirmed, project_allocation,
                   calculated_cents, approved_amount_cents, payment_receipt,
                   status, current_pending_role, created_at
            from reimbursement_case where case_id in ({placeholders}) order by case_id""",
        params,
    )
    events = _rows(
        f"""select event_id, case_id, event_type, actor_role, actor_id, payload, created_at
            from case_event where case_id in ({placeholders})
            order by case_id, created_at, event_id""",
        params,
    )
    decisions = _rows(
        f"""select decision_id, case_id, node, role, question, decision, ai_summary, created_at
            from human_decision where case_id in ({placeholders})
            order by case_id, created_at, decision_id""",
        params,
    )
    tool_traces = _rows(
        f"""select trace_id, case_id, round, tool_name, args, result_summary, created_at
            from tool_trace where case_id in ({placeholders}) order by case_id, round, trace_id""",
        params,
    )
    rag_traces = _rows(
        f"""select trace_id, case_id, node, location, query, doc_types, hits, basis, created_at
            from rag_trace where case_id in ({placeholders}) order by case_id, trace_id""",
        params,
    )

    for row in cases:
        row["project_allocation"] = _loads(row.get("project_allocation"), {})
        row["payment_receipt"] = _loads(row.get("payment_receipt"), None)
    for row in events:
        row["payload"] = _loads(row.get("payload"), {})
    for row in decisions:
        row["decision"] = _loads(row.get("decision"), {})
        row["ai_summary"] = _loads(row.get("ai_summary"), {})
    for row in tool_traces:
        row["args"] = _loads(row.get("args"), {})
        row["result_summary"] = _loads(row.get("result_summary"), {})
    for row in rag_traces:
        row["doc_types"] = _loads(row.get("doc_types"), [])
        row["hits"] = _loads(row.get("hits"), [])

    return {
        "cases": cases,
        "events": events,
        "decisions": decisions,
        "tool_traces": tool_traces,
        "rag_traces": rag_traces,
        "stats": {
            "cases": len(cases),
            "events": len(events),
            "traces": len(tool_traces),
            "decisions": len(decisions),
        },
    }


def snapshot(scope: str | None = "all") -> tuple[Scope, dict[str, Any]]:
    parsed = parse_scope(scope)
    return parsed, load_facts(load_case_ids(parsed))
