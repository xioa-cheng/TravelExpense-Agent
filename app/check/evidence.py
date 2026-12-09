# -*- coding: utf-8 -*-
"""evidence 读写：工具完整返回外置在 cs.db，State 只留摘要 + evidence_id。

一条硬规则：进 prompt 的永远是 summary + evidence_id，原文只在渲染 facts
时按 id 取。否则一次时间线查询就能把上下文塞满，而且模型会开始"引用"
它没看清的字段。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass, asdict

from app.db.check_store import connect


@dataclass(frozen=True)
class EvidenceRef:
    evidence_id: str
    tool: str
    case_no: str
    kind: str
    summary: str

    def as_dict(self) -> dict:
        return asdict(self)


def _record(*, run_id: str, tool: str, case_no: str, kind: str, summary: str, payload: dict) -> EvidenceRef:
    """写入一条完整快照，返回可被 State 引用的句柄（同步内核）。"""
    ref = EvidenceRef(
        evidence_id=f"EV-{uuid.uuid4().hex[:10]}",
        tool=tool,
        case_no=case_no,
        kind=kind,
        summary=summary,
    )
    conn = connect()
    try:
        conn.execute(
            "insert into cs_evidence(evidence_id, run_id, tool, case_no, kind, summary, payload)"
            " values(?,?,?,?,?,?,?)",
            (ref.evidence_id, run_id, tool, case_no, kind, summary,
             json.dumps(payload, ensure_ascii=False, default=str)),
        )
        conn.commit()
    finally:
        conn.close()
    return ref


async def record(*, run_id: str, tool: str, case_no: str, kind: str, summary: str, payload: dict) -> EvidenceRef:
    """写入一条完整快照；写盘交给线程，工具层只 await 一个句柄。

    并发工具（Act 里的 fan-out）会同时落证据：每条各自开连接、各自提交，
    靠 SQLite 的 WAL + 5s busy timeout 排队，不共享连接也就没有跨线程问题。
    """
    return await asyncio.to_thread(
        _record, run_id=run_id, tool=tool, case_no=case_no,
        kind=kind, summary=summary, payload=payload,
    )


def _get(evidence_id: str) -> dict | None:
    conn = connect()
    try:
        row = conn.execute("select * from cs_evidence where evidence_id=?", (evidence_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {**dict(row), "payload": json.loads(row["payload"] or "{}")}


async def get(evidence_id: str) -> dict | None:
    """按 id 取回完整快照（渲染 facts 时才用，不进 prompt）。"""
    return await asyncio.to_thread(_get, evidence_id)


def _tools_of(ids: list[str]) -> list[dict]:
    """按 evidence_id 批量反查"上一轮调了哪些工具"。

    短期记忆里只存了 evidence_id（`EV-xxx`，不含工具名），工具名在 cs_evidence
    的 tool 列里。之所以不把工具名塞进会话记忆，是因为那会让记忆层多背一份
    可推导的冗余；只有用户真的问"你调了什么工具"时才按 id 反查一次。

    `order by rowid` 保持插入顺序，否则回答里工具顺序每次都不一样。
    """
    ids = [i for i in (ids or []) if i][:8]
    if not ids:
        return []
    placeholders = ",".join("?" * len(ids))
    conn = connect()
    try:
        rows = conn.execute(
            f"select tool, case_no, summary from cs_evidence"
            f" where evidence_id in ({placeholders}) order by rowid",
            tuple(ids),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


async def tools_of(ids: list[str]) -> list[dict]:
    """查上一轮的工具调用记录；读盘交给线程，不阻塞事件循环。"""
    return await asyncio.to_thread(_tools_of, ids)
