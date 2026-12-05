# -*- coding: utf-8 -*-
"""进度域：查这张单到哪了、卡在谁手上、为什么被核减。

三条实现纪律：
1. 只读业务库，走 `ro_session_scope()`（SQLite mode=ro 是物理拦截）；
2. owner 由执行器用登录态强制注入，模型无论怎么填参数都拿不到别人的单；
3. 不存在与无权返回同一个结果（NOT_FOUND），否则等于给了一个探测接口。
"""

from __future__ import annotations

from datetime import datetime

from app.cs.harness.ports import ToolResult
from app.cs.identity import scope_of
from app.cs.tools.registry import tool


def _load_case(case_no: str, viewer, env):
    """统一入口：范围 → 查询 → 内存二次校验。返回 (case, reason)。"""
    scope = scope_of(viewer)
    if scope.is_empty:
        return None, "NO_SCOPE"
    if env.ro_scope is None:
        return None, "NO_READONLY"
    from app.dao.case_dao import SqlCaseDAO

    with env.ro_scope() as s:
        case = SqlCaseDAO(s).get(case_no)
    # DAO 过滤之后的兜底：防 SQL 条件写漏（CaseScope.allows 在 models/scope.py 里）
    if not scope.allows(case):
        return None, "NOT_FOUND"
    return case, ""


def _hours_since(dt: datetime | None) -> int:
    if not dt:
        return 0
    delta = datetime.utcnow() - dt
    return max(0, int(delta.total_seconds() // 3600))


@tool(
    domain="progress",
    params={"case_no": {"type": "string", "description": "报销单号，形如 BX2026120001"}},
    roles={"employee", "agent"},
    required=["case_no"],
)
def get_case_status(args: dict, viewer, env) -> ToolResult:
    """查询一张报销单当前所处环节、已停留几小时、待办人是谁。回答『我这单怎么没动静』必须先调这个。"""
    case_no = str(args.get("case_no") or "").strip().upper()
    case, reason = _load_case(case_no, viewer, env)
    if case is None:
        return ToolResult(ok=False, summary="没有查到这张单，或它不属于你", reason=reason)

    hours = _hours_since(case.updated_at)
    data = {
        "case_no": case.case_id,
        "status": case.status,
        "current_pending_role": case.current_pending_role or "",
        "stuck_hours": hours,
        "trip_location": case.trip_location,
    }
    who = case.current_pending_role or "系统"
    return ToolResult(
        ok=True,
        # 摘要里必须带单号：答案要能被核对是哪一张单，员工才不会拿错单去问
        summary=f"{case.case_id}：{case.status}，待办在{who}，已停留 {hours} 小时",
        data=data,
    )


@tool(
    domain="progress",
    params={"case_no": {"type": "string", "description": "报销单号"}},
    roles={"employee", "agent"},
    required=["case_no"],
)
def get_case_detail(args: dict, viewer, env) -> ToolResult:
    """查询一张报销单的完整明细：材料、项目归属、金额链路、最近事件。解释『为什么被退回』前必须先调这个。"""
    case_no = str(args.get("case_no") or "").strip().upper()
    case, reason = _load_case(case_no, viewer, env)
    if case is None:
        return ToolResult(ok=False, summary="没有查到这张单，或它不属于你", reason=reason)

    from app.dao.event_dao import SqlEventDAO
    from app.dao.pending_issue_dao import SqlPendingIssueDAO

    with env.ro_scope() as s:
        events = SqlEventDAO(s).list_by_case(case_no)[-5:]
        issues = SqlPendingIssueDAO(s).list_by_case(case_no)

    data = {
        "case_no": case.case_id,
        "status": case.status,
        "trip_location": case.trip_location,
        "estimated_cents": case.estimated_cost_cents,
        "calculated_cents": case.calculated_cents,
        "approved_cents": case.approved_amount_cents,
        "materials": list(case.submitted_materials or []),
        "project": case.tentative_project or "",
        "pending_role": case.current_pending_role or "",
        "unresolved_issues": [
            {"issue": i.issue, "owner_role": i.owner_role, "basis": (i.gap_basis or "")[:120]}
            for i in issues if not i.resolved
        ],
        "recent_events": [
            {"type": e.event_type, "role": e.actor_role,
             "at": e.created_at.isoformat()[:16] if e.created_at else ""}
            for e in events
        ],
    }
    return ToolResult(
        ok=True,
        summary=f"{case.case_id}：{case.status}，材料 {len(data['materials'])} 项，"
                f"未解决缺口 {len(data['unresolved_issues'])} 个",
        data=data,
    )


@tool(
    domain="progress",
    params={"case_no": {"type": "string", "description": "报销单号"}},
    roles={"employee", "agent"},
    required=["case_no"],
)
def explain_deduction(args: dict, viewer, env) -> ToolResult:
    """解释一张单据的金额为什么被核减：给出申报、核定、批准三个数及差额。回答『为什么少了钱』必须先调这个。"""
    case_no = str(args.get("case_no") or "").strip().upper()
    case, reason = _load_case(case_no, viewer, env)
    if case is None:
        return ToolResult(ok=False, summary="没有查到这张单，或它不属于你", reason=reason)

    est = case.estimated_cost_cents or 0
    calc = case.calculated_cents
    appr = case.approved_amount_cents

    if calc is None:
        return ToolResult(ok=True, summary="这张单还没走到核定，暂时没有核减数据",
                          data={"case_no": case_no, "estimated_cents": est, "calculated_cents": None})

    diff = est - calc
    data = {
        "case_no": case_no,
        "estimated_cents": est,
        "calculated_cents": calc,
        "approved_cents": appr,
        "reduced_cents": diff,
        "note": "金额单位为分" if max(est, calc) > 100000 else "",
    }
    if diff <= 0:
        summary = f"{case_no}：没有核减，申报 {est} 分，核定 {calc} 分"
    else:
        summary = f"{case_no}：核定比申报少 {diff} 分（申报 {est}，核定 {calc}）"
    return ToolResult(ok=True, summary=summary, data=data)
