# -*- coding: utf-8 -*-
"""只读网关：业务库的唯一出口。

依赖方向：`tools → gateway → (readonly engine + dao 只读方法)`。
工具层拿不到 `Session`，只有这里拿得到 —— 这是"只读"的第一道防线，
也是唯一一道靠代码结构而不是靠自觉的防线。

查询与鉴权在同一次调用里完成：先取行，再 `scope_for(viewer).allows(case)`。
不存在与无权访问返回同一个 `None`，上层只能给出同一句话，
分开返回等于送一个探单接口。

本模块**没有**任何写业务库的语句，也不需要：`mode=ro` 是最后一道保证。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any

from sqlalchemy import text

from app.dao._mappers import case_to_domain
from app.db.readonly import ro_session_scope
from app.db.session import CaseRow
from app.models.case import CaseRecord
from app.models.scope import Viewer, scope_for
from app.timeutil import iso_local

# 启动断言用：主链路改字段名时立刻起不来，而不是静默返回 None
REQUIRED_COLUMNS: dict[str, set[str]] = {
    "reimbursement_case": {
        "case_id", "employee_id", "status", "current_pending_role",
        "estimated_cost_cents", "calculated_cents", "approved_amount_cents",
        "tentative_project", "project_allocation", "payment_receipt", "updated_at",
    },
    "case_event": {"case_id", "event_type", "actor_role", "actor_id", "created_at"},
    "pending_issue": {"case_id", "issue", "owner_role", "gap_basis", "resolved"},
    "human_decision": {"case_id", "node", "ai_summary", "created_at"},
}


class Unavailable(Exception):
    """单据不存在，或存在但不在调用者的数据范围内。两者不区分。"""


def viewer_of(payload: dict) -> Viewer:
    """State 里 Viewer 以普通 dict 存（要能进 checkpoint），这里转回不可变对象。"""
    return Viewer(
        user_id=str(payload.get("user_id") or ""),
        role=str(payload.get("role") or ""),
        employee_id=str(payload.get("employee_id") or ""),
        projects=tuple(payload.get("projects") or ()),
        display_name=str(payload.get("display_name") or ""),
        role_code=str(payload.get("role_code") or ""),
    )


def _loads(value: Any) -> dict:
    """JSON 列在 SQLite 里可能是 dict，也可能是被二次编码的字符串。"""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _require(session, viewer: Viewer, case_no: str) -> CaseRecord:
    row = session.get(CaseRow, case_no)
    case = case_to_domain(row) if row else None
    if case is None or not scope_for(viewer).allows(case):
        raise Unavailable(case_no)
    return case


def _iso(value: Any) -> str:
    """库里的裸 datetime 是 UTC，展示统一转本地（+08:00），不再原样当本地时间用。"""
    if isinstance(value, datetime):
        return iso_local(value)
    return str(value) if value else ""


def _load_case(viewer: Viewer, case_no: str) -> dict:
    """单据核心字段 + 最新事件 + 未决事项 + 最近一次 N3/N5 判定 + 附件数。"""
    with ro_session_scope() as s:
        case = _require(s, viewer, case_no)

        last_event = s.execute(
            text("select event_type, actor_role, actor_id, created_at from case_event"
                 " where case_id=:c order by event_id desc limit 1"),
            {"c": case_no},
        ).mappings().first()

        issues = s.execute(
            text("select issue, owner_role, gap_basis, created_at from pending_issue"
                 " where case_id=:c and resolved=0 order by issue_id"),
            {"c": case_no},
        ).mappings().all()

        decisions = s.execute(
            text("select node, ai_summary, decision, created_at from human_decision"
                 " where case_id=:c order by decision_id desc"),
            {"c": case_no},
        ).mappings().all()

        attachments = s.execute(
            text("select count(*) from case_attachment where case_id=:c"), {"c": case_no}
        ).scalar_one()

    latest: dict[str, dict] = {}
    for d in decisions:                     # 已按倒序，同 node 只留第一行
        if d["node"] not in latest:
            latest[d["node"]] = {
                "ai_summary": _loads(d["ai_summary"]),
                "decision": _loads(d["decision"]),
                "created_at": _iso(d["created_at"]),
            }

    return {
        "case_no": case.case_id,
        "employee_id": case.employee_id,
        "status": case.status,
        "pending_role": case.current_pending_role or "无",
        "trip_task": case.trip_task,
        "trip_location": case.trip_location,
        "trip_time": case.trip_time,
        "tentative_project": case.tentative_project or "",
        "project_allocation": dict(case.project_allocation or {}),
        "amounts": {
            "estimated_cost_cents": case.estimated_cost_cents,
            "calculated_cents": case.calculated_cents,
            "approved_amount_cents": case.approved_amount_cents,
        },
        "finance_review_passed": case.finance_review_passed,
        "department_approved": case.department_approved,
        "payment_initiated": case.payment_initiated,
        "payment_receipt": bool(case.payment_receipt),
        "created_at": _iso(case.created_at),
        "updated_at": _iso(case.updated_at),
        "last_event": {
            "event_type": last_event["event_type"],
            "actor_role": last_event["actor_role"],
            "actor_id": last_event["actor_id"],
            "created_at": _iso(last_event["created_at"]),
        } if last_event else None,
        "unresolved_issues": [
            {
                "issue": i["issue"],
                "owner_role": i["owner_role"],
                "gap_basis": (i["gap_basis"] or "")[:200],
                "created_at": _iso(i["created_at"]),
            }
            for i in issues
        ],
        "last_decisions": latest,
        "attachment_count": int(attachments or 0),
    }


def _load_timeline(viewer: Viewer, case_no: str, limit: int = 10) -> list[dict]:
    """按时间正序返回最近 limit 条事件；`event_type` 前缀匹配交给上层翻译。"""
    limit = max(1, min(int(limit), 30))
    with ro_session_scope() as s:
        _require(s, viewer, case_no)
        rows = s.execute(
            text("select event_id, event_type, actor_role, actor_id, payload, created_at"
                 " from case_event where case_id=:c order by event_id desc limit :n"),
            {"c": case_no, "n": limit},
        ).mappings().all()
    return [
        {
            "event_type": r["event_type"],
            "actor_role": r["actor_role"],
            "actor_id": r["actor_id"],
            "payload": _loads(r["payload"]),
            "created_at": _iso(r["created_at"]),
        }
        for r in reversed(rows)
    ]


def _load_issues(viewer: Viewer, case_no: str) -> list[dict]:
    with ro_session_scope() as s:
        _require(s, viewer, case_no)
        rows = s.execute(
            text("select issue, owner_role, owner_id, gap_basis, resolved, created_at"
                 " from pending_issue where case_id=:c order by issue_id"),
            {"c": case_no},
        ).mappings().all()
    return [
        {
            "issue": r["issue"],
            "owner_role": r["owner_role"],
            "owner_id": r["owner_id"] or "",
            "gap_basis": (r["gap_basis"] or "")[:200],
            "resolved": bool(r["resolved"]),
            "created_at": _iso(r["created_at"]),
        }
        for r in rows
    ]


def _resolve_case_no(viewer: Viewer, case_no: str) -> bool:
    """存在且在范围内才算解析成功；两种失败不区分。"""
    try:
        with ro_session_scope() as s:
            _require(s, viewer, case_no)
        return True
    except Unavailable:
        return False


def assert_required_columns() -> dict[str, int]:
    """启动断言：必需列缺失就起不来，而不是运行时静默返回 None。"""
    seen: dict[str, int] = {}
    with ro_session_scope() as s:
        for table, required in REQUIRED_COLUMNS.items():
            rows = s.execute(text(f"pragma table_info({table})")).mappings().all()
            if not rows:
                raise RuntimeError(f"业务库缺表 {table}：只读核对客服起不来")
            cols = {r["name"] for r in rows}
            missing = required - cols
            if missing:
                raise RuntimeError(f"表 {table} 缺列 {sorted(missing)}：主链路改字段名后必须同步本模块")
            seen[table] = len(cols)
    return seen


# ---------------------------------------------------------------------------
# 异步出口：一次查询 = 一次线程切换
# ---------------------------------------------------------------------------
# 为什么不在事务里 await：SQLAlchemy 的同步 Session 与线程绑定，跨 await 使用
# 会让同一条连接被两个线程碰。这里把「开连接 → 查 → 关连接」整段放进一个
# 线程，事件循环只等结果。读多快？SQLite 单表主键读是微秒级，真正耗时的是
# 上游模型；这层隔离的意义是不让微秒级的等待卡住整个循环。
async def load_case(viewer: Viewer, case_no: str) -> dict:
    """单据核心字段 + 最新事件 + 未决事项 + 最近一次 N3/N5 判定 + 附件数。"""
    return await asyncio.to_thread(_load_case, viewer, case_no)


async def load_timeline(viewer: Viewer, case_no: str, limit: int = 10) -> list[dict]:
    """按时间正序返回最近 limit 条事件；`event_type` 前缀匹配交给上层翻译。"""
    return await asyncio.to_thread(_load_timeline, viewer, case_no, limit)


async def load_issues(viewer: Viewer, case_no: str) -> list[dict]:
    """未决事项全量（含已解决），由工具层筛未解决的给模型看。"""
    return await asyncio.to_thread(_load_issues, viewer, case_no)


async def resolve_case_no(viewer: Viewer, case_no: str) -> bool:
    """存在且在范围内才算解析成功；两种失败不区分。

    Validator 对计划里的每张单都要过一次，是单轮里调用次数最多的只读查询。
    """
    return await asyncio.to_thread(_resolve_case_no, viewer, case_no)
