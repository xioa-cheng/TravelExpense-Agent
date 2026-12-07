# -*- coding: utf-8 -*-
"""Audit：把这一轮的节点留痕落 cs.db，不阻塞返回。

没有 interrupt，不等人，也不改任何业务表。trace 写失败只影响可追溯性，
不影响已经算出来的答案 —— 但会在这里抛出去，因为"悄悄丢掉留痕"
正是审计最不能接受的状态。

写盘交给线程：sqlite3 的 execute 是同步调用，放在协程里会阻塞事件循环。
这一条是最容易漏掉的（"我只是批量插了几十行，很快的"），所以在节点层
就把边界画清楚，而不是等压测发现问题。
"""

from __future__ import annotations

import asyncio
from typing import Callable

from app.db.check_store import connect


def _write(rows: list[tuple]) -> None:
    conn = connect()
    try:
        conn.executemany(
            "insert into cs_trace(run_id, node, action, detail) values(?,?,?,?)", rows
        )
        conn.commit()
    finally:
        conn.close()


def make_audit() -> Callable[[dict], dict]:
    async def audit(state: dict) -> dict:
        run_id = state.get("run_id", "")
        rows = [
            (run_id, str(t.get("node", "")), str(t.get("action", "")), str(t.get("detail", ""))[:400])
            for t in (state.get("trace") or [])
        ]
        if rows:
            await asyncio.to_thread(_write, rows)
        return {}

    return audit
