# -*- coding: utf-8 -*-
"""单据类只读工具：get_case / get_case_timeline / get_case_issues。

三条纪律：
1. 不出现 DAO、不出现 Session，只调 `gateway`。
2. 完整 payload 交给 `evidence.record` 落盘，返回摘要 + evidence_id。
3. 查不到与无权限同一个出口（`unavailable`），不区分。
"""

from __future__ import annotations

from app.check import evidence
from app.check.gateway import Unavailable, load_case, load_issues, load_timeline
from app.check.tools._base import ToolContext, ToolResult, fmt_cents, unavailable

# 事件类型 → 人话。未知类型原样返回，不猜语义。
EVENT_LABELS = {
    "CASE_CREATED": "建单",
    "N1.approved": "N1 部门负责人审批通过",
    "N2.submit": "N2 员工提交材料",
    "N2.submitted": "N2 员工提交材料",
    "N3.pass": "N3 财务初检通过",
    "N3.adjust": "N3 财务初检核减",
    "N4.confirm": "N4 员工确认",
    "N4.hold": "N4 员工暂缓",
    "N5.ready": "N5 进入付款准备",
    "N5.pass": "N5 财务审核通过",
    "N6.approved": "N6 批准",
    "N8.paid": "N8 已完成付款",
}

AMOUNT_LABELS = (
    ("estimated_cost_cents", "申报预估"),
    ("calculated_cents", "财务核定"),
    ("approved_amount_cents", "批准金额"),
)


def label_of(event_type: str) -> str:
    return EVENT_LABELS.get(event_type, event_type)


def amount_rows(data: dict) -> list[dict]:
    """三个金额各自带标签。绝不出现一个笼统的"报销金额"——那会让模型自己挑。"""
    rows = []
    for key, label in AMOUNT_LABELS:
        cents = data["amounts"].get(key)
        rows.append({"label": label, "cents": cents, "text": fmt_cents(cents)})
    return rows


async def get_case(ctx: ToolContext, case_no: str) -> ToolResult:
    try:
        data = await load_case(ctx.viewer, case_no)
    except Unavailable:
        return unavailable(case_no)

    amounts = amount_rows(data)
    facts = {
        "case_no": data["case_no"],
        "status": data["status"],
        "pending_role": data["pending_role"],
        "trip_task": data["trip_task"],
        "trip_location": data["trip_location"],
        "trip_time": data["trip_time"],
        "project": data["tentative_project"] or "未填",
        "amounts": amounts,
        "updated_at": data["updated_at"],
        "payment_receipt": data["payment_receipt"],
        "unresolved_count": len(data["unresolved_issues"]),
    }
    money = "，".join(f"{r['label']} {r['text']}" for r in amounts if r["cents"] is not None)
    summary = f"{case_no}：{data['status']}；当前待办 {data['pending_role']}；{money or '金额未生成'}"
    ref = await evidence.record(
        run_id=ctx.run_id, tool="get_case", case_no=case_no, kind="case",
        summary=summary, payload=data,
    )
    return ToolResult(ok=True, summary=summary, facts=facts, evidence_id=ref.evidence_id)


async def get_case_timeline(ctx: ToolContext, case_no: str, limit: int = 10) -> ToolResult:
    try:
        rows = await load_timeline(ctx.viewer, case_no, limit=limit)
    except Unavailable:
        return unavailable(case_no)

    items = [
        {
            "event_type": r["event_type"],
            "label": label_of(r["event_type"]),
            "actor_role": r["actor_role"],
            "actor_id": r["actor_id"] or "",
            "at": r["created_at"],
        }
        for r in rows
    ]
    if items:
        summary = "；".join(f"{i['label']}（{i['actor_role']}{' ' + i['actor_id'] if i['actor_id'] else ''} {i['at'][:16]}）" for i in items[-4:])
    else:
        summary = f"{case_no} 没有任何事件留痕"
    ref = await evidence.record(
        run_id=ctx.run_id, tool="get_case_timeline", case_no=case_no, kind="timeline",
        summary=f"{case_no} 最近 {len(items)} 条事件", payload={"case_no": case_no, "items": rows},
    )
    return ToolResult(ok=True, summary=summary, facts={"case_no": case_no}, items=items, evidence_id=ref.evidence_id)


async def get_case_issues(ctx: ToolContext, case_no: str) -> ToolResult:
    try:
        rows = await load_issues(ctx.viewer, case_no)
    except Unavailable:
        return unavailable(case_no)

    items = [r for r in rows if not r["resolved"]]
    if items:
        summary = "；".join(f"{i['issue']}（待 {i['owner_role']} 处理）" for i in items)
    else:
        summary = f"{case_no} 当前没有未决事项"
    ref = await evidence.record(
        run_id=ctx.run_id, tool="get_case_issues", case_no=case_no, kind="issues",
        summary=summary, payload={"case_no": case_no, "items": rows},
    )
    return ToolResult(ok=True, summary=summary, facts={"case_no": case_no}, items=items, evidence_id=ref.evidence_id)
