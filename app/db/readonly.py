# -*- coding: utf-8 -*-
"""只读连接：对话核对子系统的唯一业务库入口（从 audit-v1 tag 取回）。

为什么不用业务 engine 只做 select：约定靠自觉，代码一改就可能写进去。
SQLite 的 `mode=ro` 是物理拦截，实测 UPDATE/INSERT 会报
`attempt to write a readonly database`。

生产切 PostgreSQL 时，这里换成只读账号的 URL 即可，上层不用改。
"""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.config import DATABASE_URL


def _sqlite_path() -> str:
    if DATABASE_URL.startswith("sqlite:///"):
        return DATABASE_URL[len("sqlite:///"):]
    return DATABASE_URL


def readonly_url() -> str:
    if not DATABASE_URL.startswith("sqlite"):
        return DATABASE_URL
    path = _sqlite_path()
    if path.startswith("file:"):
        return DATABASE_URL
    sep = "&" if "?" in path else "?"
    return f"sqlite:///file:{path}{sep}mode=ro&uri=true"


@lru_cache(maxsize=1)
def readonly_engine() -> Engine:
    if not DATABASE_URL.startswith("sqlite"):
        return create_engine(DATABASE_URL, pool_pre_ping=True)
    raw = _sqlite_path()
    if not os.path.exists(raw):
        raise FileNotFoundError(f"业务库不存在，无法只读打开：{raw}")
    return create_engine(readonly_url(), connect_args={"check_same_thread": False})


@lru_cache(maxsize=1)
def _session_factory() -> sessionmaker:
    return sessionmaker(bind=readonly_engine(), autoflush=False, autocommit=False)


@contextmanager
def ro_session_scope() -> Generator[Session, None, None]:
    """只读工作单元：复用现有 DAO，但写操作会在驱动层报错。"""
    session = _session_factory()()
    try:
        yield session
    finally:
        session.close()
