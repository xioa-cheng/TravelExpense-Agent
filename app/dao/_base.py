# -*- coding: utf-8 -*-
"""DAO 公共基类：只持有 Session，不含任何表语义。

六个 Sql*DAO 的构造函数原本逐字重复，这里收敛成一处；
子类只写查询逻辑，不再各自声明 __init__。
"""

from __future__ import annotations

from sqlalchemy.orm import Session


class SessionDAO:
    def __init__(self, session: Session):
        self.session = session
