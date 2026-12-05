# -*- coding: utf-8 -*-
"""卡点诊断域：把"我这单两天没动静"从一句抱怨变成有归因的结构。

这是所有工具里最值钱的一个，也是必须新写、不能复用 N3 工具的原因：
单看 case.status 只能答"在 N5"，而员工想知道的是"在等谁、等了多久、是不是不正常"。
真相要三张表联合：case_event（发生过什么）+ pending_issue（还缺什么）+ 节点 SLA（该多久）。
"""

from __future__ import annotations

from datetime import datetime

from app.cs.harness.ports import ToolResult
from app.cs.tools.progress import _load_case
from app.cs.tools.registry import tool

# 节点 SLA（小时）。可配置，不写死在判断逻辑里。
SLA_HOURS = {
    "N3": 24,   # 财务预检
    "N4": 48,   # 项目确认
    "N5": 24,   # 财务复核
    "N6": 48,   # 部门批准
    "N7": 36,   # 付款批次
    "N8": 24,   # 付款
}

STATUS_TO_NODE = {
    "申报": "N3",
    "核定": "N5",
    "待项目": "N4",
    "待批准": "N6",
    "已批准待付款": "N7",
    "已付款": "N8",
    "暂停": "N3",
}


def _blocker_of(case, issues: list, events: list) -> tuple[str, str, str]:
    """返回 (blocker 类型, 一句话原因, 建议下一步)。优先级从上到下。"""
    open_issues = [i for i in issues if not getattr(i, "resolved", False)]
    if open_issues:
        issue = (open_issues[0].issue or "").lower()
        if any(k in issue for k in ("material", "document", "missing", "发票", "附件", "材料")):
            return ("MISSING_DOC", f"还缺材料：{open_issues[0].issue}",
                    "补齐材料后在本单详情页重新提交")
        return ("OPEN_ISSUE", f"有一个未解决项：{open_issues[0].issue}",
                f"需要 {open_issues[0].owner_role or '相关同事'} 处理")

    status = case.status or ""
    if status == "待项目":
        return ("WAIT_PROJECT", "在等项目归属确认", "找项目负责人确认承担比例")
    if status == "待批准":
        return ("WAIT_APPROVAL", "在等部门批准", "提醒部门负责人处理，或提交催办")
    if status == "已批准待付款":
        return ("BATCH_HOLD", "已批准，等付款批次", "等下一批付款日，无需操作")
    if status == "暂停":
        return ("SUSPENDED", "单据已暂停", "联系财务了解暂停原因")

    node = STATUS_TO_NODE.get(status, "")
    hours = 0
    if case.updated_at:
        hours = int((datetime.utcnow() - case.updated_at).total_seconds() // 3600)
    sla = SLA_HOURS.get(node)
    if sla and hours > sla:
        return ("STALE", f"在 {node} 已停留 {hours} 小时，超过 {sla} 小时阈值",
                "可以催办，或直接转人工让坐席跟进")
    return ("NONE", "流程正常推进中", "等下一步处理即可")


@tool(
    domain="triage",
    params={"case_no": {"type": "string", "description": "报销单号"}},
    roles={"employee", "agent"},
    required=["case_no"],
)
def diagnose_case_blocker(args: dict, viewer, env) -> ToolResult:
    """诊断一张单据卡在哪一步、卡了多久、是否超过节点时限。回答『为什么没动静』『是不是卡住了』必须调这个。"""
    case_no = str(args.get("case_no") or "").strip().upper()
    case, reason = _load_case(case_no, viewer, env)
    if case is None:
        return ToolResult(ok=False, summary="没有查到这张单，或它不属于你", reason=reason)

    from app.dao.event_dao import SqlEventDAO
    from app.dao.pending_issue_dao import SqlPendingIssueDAO

    with env.ro_scope() as s:
        issues = SqlPendingIssueDAO(s).list_by_case(case_no)
        events = SqlEventDAO(s).list_by_case(case_no)

    kind, detail, action = _blocker_of(case, issues, events)
    hours = int((datetime.utcnow() - case.updated_at).total_seconds() // 3600) if case.updated_at else 0
    node = STATUS_TO_NODE.get(case.status or "", "")

    return ToolResult(
        ok=True,
        summary=f"{case_no}：{kind}，{detail}",
        data={
            "case_no": case_no,
            "blocker": kind,
            "detail": detail,
            "node": node,
            "stuck_hours": hours,
            "sla_hours": SLA_HOURS.get(node),
            "suggested_action": action,
            "pending_role": case.current_pending_role or "",
        },
    )
