# -*- coding: utf-8 -*-
"""连接配置：业务库 URL + LangGraph checkpoint 库路径。生产切 PostgreSQL 只改这里。"""

from __future__ import annotations

import os

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./reimbursement.db")
CHECKPOINT_DB = os.getenv("CHECKPOINT_DB", "checkpoint.db")
