# -*- coding: utf-8 -*-
"""FastAPI 入口：只装配（创建 app、注入依赖、挂路由、初始化业务表）。

依赖方向：api → services → dao / graph；graph → models / RagService 接口；
dao → db。图不 import DAO/db，DAO 不调图，FastAPI 不直接调 DAO。
checkpointer 由 LangGraph 自管（AsyncSqliteSaver），thread_id = case_id。

**装配在 lifespan 里做**：图、checkpointer、连接池都绑运行中的事件循环，
import 期创建等于在没有循环时绑定（多 worker / 多测试循环会炸）。
lifespan 把 Runtime 写进全局，deps 在请求期取用；没就绪时统一 503。
"""

from __future__ import annotations

import os

# LangSmith：必须在任何 langchain / langgraph / langsmith import 之前设置。
# 不要求手动配置环境变量：代码用 os.environ 自适应——检测到 key 才开启上报，
# 没有 key 就自动关闭 tracing，避免每次调用都打 401 噪音。key 不硬编码、不提交到 Git。
if os.environ.get("LANGSMITH_API_KEY"):
    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ["LANGSMITH_PROJECT"] = "reimbursement-rag"
else:
    os.environ["LANGSMITH_TRACING"] = "false"
# 非 US 区域或自托管时，取消下一行注释并填正确地址：
# os.environ["LANGSMITH_ENDPOINT"] = "https://eu.api.smith.langchain.com"

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.cases import router as cases_router
from app.api.decisions import router as decisions_router
from app.check.api import router as check_router
from app.db.check_store import init_check_db
from app.db.session import init_db
from app.errors import AppError
from app.runtime import aclose_runtime, build_runtime, set_runtime


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 建表是同步 DDL（毫秒级），放启动路径最前面：表不存在时后续装配无意义
    init_db()
    init_check_db()

    runtime = await build_runtime()
    set_runtime(runtime)
    try:
        yield
    finally:
        # 先摘引用再关资源：关的过程中还进来的请求应该看到 503，而不是用半关的池
        set_runtime(None)
        await aclose_runtime(runtime)


app = FastAPI(title="差旅报销编排演示（LangGraph）", lifespan=lifespan)
app.include_router(cases_router)
app.include_router(decisions_router)
app.include_router(check_router)


@app.exception_handler(AppError)
async def handle_app_error(_request: Request, exc: AppError):
    """领域错误 → HTTP：状态码与 code 只在这一处映射，路由层不写业务分支。"""
    return JSONResponse(status_code=exc.status, content=exc.body)


@app.get("/health")
def health():
    return {"status": "ok"}
