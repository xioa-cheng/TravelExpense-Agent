# -*- coding: utf-8 -*-
"""客服库 DAO 层：`dao_scope()` 是工具与 service 拿 DAO 的统一入口。"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from app.cs.dao.cs_dao import CsDao
from app.cs.store.base import cs_session_scope


@contextmanager
def dao_scope() -> Generator[CsDao, None, None]:
    """一次工作单元内使用 CsDao，退出自动提交/回滚。"""
    with cs_session_scope() as s:
        yield CsDao(s)


__all__ = ["CsDao", "dao_scope"]
