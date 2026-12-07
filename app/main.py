# -*- coding: utf-8 -*-
"""FastAPI 入口：只装配（创建 app、注入依赖、挂路由、初始化业务表）。

依赖方向：api → services → dao / graph；graph → models / RagService 接口；
dao → db。图不 import DAO/db，DAO 不调图，FastAPI 不直接调 DAO。
checkpointer 由 LangGraph 自管（SqliteSaver），thread_id = case_id。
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
from app.check.build import build_check_graph, make_checkpointer
from app.check.service import CheckService
from app.check.session import SqliteSessionStore
from app.config import get_section, resolve_path
from app.db.check_store import init_check_db
from app.db.checkpoint import checkpointer
from app.db.session import init_db
from app.errors import AppError
from app.graph.build import build_graph
from app.llm.llm_client import LLMClient, close_shared_clients
from app.rag.rag_service import RagService
from app.services.case_service import CaseService
from app.services.decision_service import DecisionService

rag_service = RagService()
llm_client = LLMClient()          # 真模型，无 key 时明确报错，不降级成 mock
graph = build_graph(rag_service, llm_client, checkpointer)
case_service = CaseService(graph)
decision_service = DecisionService(graph)

# 只读核对客服：独立库、独立 checkpointer、独立图。主链路不引用它。
check_graph = build_check_graph(
    llm_client,
    rag_service,
    make_checkpointer(resolve_path(get_section("check")["checkpoint_db"])),
)
check_service = CheckService(graph=check_graph, store=SqliteSessionStore())


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    init_check_db()
    yield
    # 进程退出时收掉共享连接池，避免连接悬挂
    close_shared_clients()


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
