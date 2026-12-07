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
