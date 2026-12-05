# -*- coding: utf-8 -*-
"""客服独立库：与业务库完全分离，`rm cs.db` 即可让客服消失、业务照常跑。

三条硬约束（改这里之前先读）：
1. 独立 metadata —— 绝不能混进 `app.db.session.Base`，否则 `init_db()` 会把客服表
   建进业务库，回滚能力当场失效。
2. 独立引擎 —— 客服是写密集（工单、轨迹、记忆），业务库只以 mode=ro 打开，
   两者不共享连接池，也不参与写锁竞争。
3. 切 PostgreSQL 只改 `CS_DATABASE_URL` + 表加 `schema="cs"`，SQL 与 DAO 一行不动。
"""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

CS_DATABASE_URL = os.getenv("CS_DATABASE_URL", "sqlite:///./cs.db")
CS_IS_SQLITE = CS_DATABASE_URL.startswith("sqlite")

cs_engine = create_engine(
    CS_DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 5} if CS_IS_SQLITE else {},
    pool_pre_ping=not CS_IS_SQLITE,
)

if CS_IS_SQLITE:
    @event.listens_for(cs_engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):
        """WAL 让读写不互斥；busy_timeout 让并发等锁而不是立刻报错。

        业务库用 mode=ro 打开，不参与写锁竞争，所以一期不需要换 PostgreSQL。
        换成 PG 的触发条件（写进运维手册，不靠感觉）：
        database is locked 一周出现 > 3 次 / 工单写 P95 > 100ms / 并发坐席 > 15。
        """
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()


class CSBase(DeclarativeBase):
    """客服库的声明式基类。与业务库的 Base 没有任何关系。"""


_session_factory = sessionmaker(bind=cs_engine, autoflush=False, autocommit=False)


@contextmanager
def cs_session_scope() -> Generator[Session, None, None]:
    """客服库的工作单元：正常提交、异常回滚。"""
    session = _session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


# create_all 只建缺失的表，不给已存在的表补索引；这里 DDL 兜底，
# 与 app/db/session.py 的 init_db 同一个坑、同一种解法。
_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS ix_cs_msg_session ON cs_chat_message(session_id, id)",
    "CREATE INDEX IF NOT EXISTS ix_cs_trace_session ON cs_chat_tool_trace(session_id, id)",
    "CREATE INDEX IF NOT EXISTS ix_cs_ticket_user ON cs_service_ticket(user_id, status)",
    "CREATE INDEX IF NOT EXISTS ix_cs_ticket_event ON cs_ticket_event(ticket_no, id)",
    "CREATE INDEX IF NOT EXISTS ix_cs_gap_status ON cs_kb_gap(status, domain)",
    "CREATE INDEX IF NOT EXISTS ix_cs_memory_user ON cs_memory_entry(user_id, kind)",
    "CREATE INDEX IF NOT EXISTS ix_cs_boost_query ON cs_memory_boost(query_norm)",
)


def _ensure_columns() -> None:
    """给已存在的表补新增列（SQLite 的简易迁移）。

    `create_all` 只建缺失的**表**，已有表上的新列它一个字都不动——所以往
    `ChatSessionRow` 加字段后，老 `cs.db` 会静默缺列，一查就 OperationalError。
    客服库理论上可以随时删，但删库不该是"升级代码"的前置条件。
    """
    want = {"cs_chat_session": {"employee_id": "VARCHAR DEFAULT ''"}}
    with cs_engine.begin() as conn:
        for table, cols in want.items():
            got = {r[1] for r in conn.execute(text(f"PRAGMA table_info({table})"))}
            if not got:                       # 表还没建，create_all 已经处理
                continue
            for name, ddl in cols.items():
                if name not in got:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def init_cs_db() -> None:
    """建表 + 补索引 + 补列。幂等，可重复调用。"""
    from app.cs.store import tables  # noqa: F401  注册元数据

    CSBase.metadata.create_all(bind=cs_engine)
    if CS_IS_SQLITE:
        with cs_engine.begin() as conn:
            for ddl in _INDEX_DDL:
                conn.execute(text(ddl))
        _ensure_columns()


def reset_cs_db() -> None:
    """仅测试用：删表重建。生产禁止调用。"""
    from app.cs.store import tables  # noqa: F401

    CSBase.metadata.drop_all(bind=cs_engine)
    CSBase.metadata.create_all(bind=cs_engine)
