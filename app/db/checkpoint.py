# -*- coding: utf-8 -*-
"""LangGraph checkpointer：SqliteSaver 自管 checkpoint 表，不手写表结构。

按 thread_id = case_id 隔离图状态；生产换 PostgresSaver 只改这里。
"""

from __future__ import annotations

import sqlite3

from langgraph.checkpoint.sqlite import SqliteSaver

from app.db.config import CHECKPOINT_DB

_conn = sqlite3.connect(CHECKPOINT_DB, check_same_thread=False)
checkpointer = SqliteSaver(_conn)
