# -*- coding: utf-8 -*-
"""N7 批次判断（工具节点）：纯规则时间比较，周二/周五 15:00 发起、13:00 截止。

无人工卡点；C007 的 missed 分支在条件边上直接 END，不进 N8 interrupt。
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

from app.graph.state import ReimbursementState
from app.timeutil import to_local


def batch_eligible(ts: datetime | None) -> bool:
    if ts is None:
        return False
    return ts.weekday() in (1, 4) and ts.time() <= time(13, 0)


def next_batch(ts: datetime | None) -> datetime | None:
    """下一个可发批次时间（同一时区、aware，避免 aware/naive 混比）。"""
    if ts is None:
        return None
    day = ts.date()
    for offset in range(14):
        candidate = day + timedelta(days=offset)
        if candidate.weekday() in (1, 4) and candidate >= day:
            cutoff = datetime.combine(candidate, time(13, 0), tzinfo=ts.tzinfo)
            if ts <= cutoff:
                return datetime.combine(candidate, time(15, 0), tzinfo=ts.tzinfo)
    return None


async def n7(state: ReimbursementState) -> dict:
    # state 里的批准时间是 UTC；13:00 截单是本地墙钟规则，比较前先换成本地时间
    ts = to_local(state.get("approval_timestamp"))
    eligible = batch_eligible(ts)
    return {
        "payment_batch_eligible": eligible,
        "batch_send_time": next_batch(ts) if eligible else None,
        "status": "已批准待付款" if not eligible else "待批准",
        "current_pending_role": "无（排下一批）" if not eligible else "",
        "trace": ["N7 批次判断(工具节点)"] + (["N7 missed 排下一批（C007）"] if not eligible else []),
    }
