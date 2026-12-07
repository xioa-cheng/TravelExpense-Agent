# -*- coding: utf-8 -*-
"""客服独立库（cs.db）：只有三张表，全部属于「查询留痕」，与业务库物理隔离。

    cs_evidence  工具完整返回的原文快照（结论可回溯的那一端）
    cs_trace     每个节点的动作留痕（谁在什么预算下做了什么）
    cs_session   短期记忆：最近几轮原文、已确认实体、上一轮结论

为什么不复用业务库的 tool_trace / rag_trace：那两张表记的是
「报销流程在第几步调了什么」，混入员工提问后审计分不清
哪条是业务执行、哪条是查询。语义不同就必须分库。

建表用裸 sqlite3，不引入 ORM：这里没有领域对象，只有三段 JSON。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.config import resolve_path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cs_evidence (
    evidence_id TEXT PRIMARY KEY,
    run_id      TEXT NOT NULL,
    tool        TEXT NOT NULL,
    case_no     TEXT DEFAULT '',
    kind        TEXT DEFAULT '',
    summary     TEXT DEFAULT '',
    payload     TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS ix_cs_evidence_run ON cs_evidence(run_id);

CREATE TABLE IF NOT EXISTS cs_trace (
    trace_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     TEXT NOT NULL,
    node       TEXT NOT NULL,
    action     TEXT NOT NULL,
    detail     TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS ix_cs_trace_run ON cs_trace(run_id);

CREATE TABLE IF NOT EXISTS cs_session (
    session_id  TEXT PRIMARY KEY,
    user_id     TEXT DEFAULT '',
    role        TEXT DEFAULT '',
    employee_id TEXT DEFAULT '',
    turns       TEXT NOT NULL DEFAULT '[]',
    entities    TEXT NOT NULL DEFAULT '{}',
    last_answer TEXT DEFAULT '',
    prev_clauses      TEXT NOT NULL DEFAULT '[]',
    prev_evidence_ids TEXT NOT NULL DEFAULT '[]',
    expires_at  TEXT DEFAULT '',
    updated_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
"""


def db_path() -> Path:
    from app.config import get_section

    return resolve_path(get_section("check")["db"])


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_check_db() -> None:
    conn = connect()
    try:
        conn.executescript(_SCHEMA)
        conn.commit()
    finally:
        conn.close()
