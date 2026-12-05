# -*- coding: utf-8 -*-
"""工单域：唯一会写库的域，且只写 cs.service_ticket。

`needs_confirm=True` 是关键：建单是承诺，不是查询。模型不能自己决定建单，
必须先向用户复述要做什么、拿到明确确认，闸门才放行。

工单号刻意做成确定性（会话+单号+类别的哈希）：
- 同一次会话重复建单得到同一个号 → 天然幂等，不会出现两张一样的单；
- 回放时得到的号也一致 → 答案能逐字复现。
"""

from __future__ import annotations

import hashlib

from app.cs.store.tables import ServiceTicketRow
from app.cs.harness.ports import ToolResult
from app.cs.tools.progress import _load_case
from app.cs.tools.registry import tool

CATEGORIES = ("UPLOAD_FAIL", "APPROVAL_STUCK", "DEDUCTION_DISPUTE",
              "PAYMENT_DELAY", "POLICY_UNCLEAR", "OTHER")


def _ticket_no(session_id: str, case_no: str, category: str) -> str:
    raw = f"{session_id}|{case_no}|{category}".encode("utf-8")
    return "T" + hashlib.md5(raw).hexdigest()[:10].upper()


def _handoff(case, blocker: dict, user_words: str, session_id: str) -> dict:
    """七段交接包。坐席首响能不能压到 30 秒，全看这个包全不全。

    刻意给的不是"用户说传不上去"，而是：这单什么状态、试过什么、
    我的判断是什么、建议坐席做什么。
    """
    return {
        "case_snapshot": {
            "case_no": getattr(case, "case_id", ""),
            "status": getattr(case, "status", ""),
            "pending_role": getattr(case, "current_pending_role", ""),
            "estimated_cents": getattr(case, "estimated_cost_cents", 0),
        } if case is not None else {},
        "attempted": blocker.get("detail", ""),
        "ai_conclusion": blocker.get("blocker", ""),
        "suggested_action": blocker.get("suggested_action", ""),
        "user_words": (user_words or "")[:300],
        "session_ref": session_id,
        "need_from_agent": "确认是否可以人工推进，并告知用户下一步时间点",
    }


@tool(
    domain="service",
    params={
        "category": {"type": "string", "description": f"问题类别，取值之一：{', '.join(CATEGORIES)}"},
        "title": {"type": "string", "description": "一句话标题，不超过 40 字"},
        "detail": {"type": "string", "description": "用户描述的现象"},
        "case_no": {"type": "string", "description": "相关报销单号，没有就传空字符串"},
    },
    roles={"employee", "agent"},
    write=True,
    needs_confirm=True,
    required=["category", "title"],
)
def create_ticket(args: dict, viewer, env) -> ToolResult:
    """为用户创建一张人工工单并带上完整交接信息。仅在用户明确确认之后才能调用。"""
    category = str(args.get("category") or "OTHER").upper()
    if category not in CATEGORIES:
        category = "OTHER"
    title = str(args.get("title") or "").strip()[:40]
    detail = str(args.get("detail") or "").strip()[:500]
    case_no = str(args.get("case_no") or "").strip().upper()

    if not viewer.user_id and not viewer.employee_id:
        return ToolResult(ok=False, summary="没有身份不能建单", reason="NO_IDENTITY")

    # session_id 由执行器注入（不在 schema 里，模型也不会传），用于生成幂等单号
    session_id = getattr(env, "session_id", "") or ""
    ticket_no = _ticket_no(session_id, case_no, category)

    case = None
    if case_no:
        case, _ = _load_case(case_no, viewer, env)
        if case is None:
            return ToolResult(ok=False, summary="这张单不属于你，不能为它建单", reason="NOT_FOUND")

    blocker: dict = {}
    if case_no and case is not None:
        # 带上 AI 的判断，坐席不用重新查一遍
        from app.cs.tools.triage import SLA_HOURS, STATUS_TO_NODE, _blocker_of  # 同层复用
        from app.dao.event_dao import SqlEventDAO
        from app.dao.pending_issue_dao import SqlPendingIssueDAO
        with env.ro_scope() as s:
            issues = SqlPendingIssueDAO(s).list_by_case(case_no)
            events = SqlEventDAO(s).list_by_case(case_no)
        kind, detail_c, action = _blocker_of(case, issues, events)
        node = STATUS_TO_NODE.get(case.status or "", "")
        blocker = {"blocker": kind, "detail": detail_c, "suggested_action": action,
                   "node": node, "sla_hours": SLA_HOURS.get(node)}

    handoff = _handoff(case, blocker, detail, session_id)

    if env.dao_factory is None:
        return ToolResult(ok=False, summary="工单库不可用", reason="NO_DAO")

    with env.dao_factory() as dao:
        existing = dao.get_ticket(ticket_no)
        if existing is not None:
            return ToolResult(ok=True, summary=f"这张单已经有工单了：{ticket_no}",
                              data={"ticket_no": ticket_no, "dedup": True,
                                    "status": existing.status})
        dao.create_ticket(ServiceTicketRow(
            ticket_no=ticket_no, session_id=session_id,
            user_id=viewer.user_id or viewer.employee_id,
            case_no=case_no, category=category, title=title, detail=detail,
            status="open", handoff=handoff,
        ))
        dao.append_ticket_event(ticket_no, "CREATED", viewer.user_id or "", {"category": category})

    return ToolResult(
        ok=True,
        summary=f"已建单 {ticket_no}，类别 {category}，会派给对应坐席",
        data={"ticket_no": ticket_no, "category": category, "case_no": case_no, "dedup": False},
    )
