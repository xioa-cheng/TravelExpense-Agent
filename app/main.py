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

# LangSmith：必须在任何 langchain / langgraph / langsmith import 之前完成配置。
# 两个 agent 各有自己的 key 与 project（主链路 / 客服），实际的分区在
# app/observability.tracing.agent_context 里做；这里只做两件启动期的事：
#   ① 把 .env.local 的 key 读进环境（该文件 git 忽略，代码里不存明文）
#   ② 给不经过 agent_context 的路径（评测、离线脚本）留一个默认上报目标
from app.observability import aflush_tracing, bootstrap_env, load_local_env, status, warm_up

load_local_env()
bootstrap_env()
# 非 US 区域或自托管时，在 .env.local 里写 LANGSMITH_ENDPOINT，不要改这里

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.cases import router as cases_router
from app.api.decisions import router as decisions_router
from app.api.meta import router as meta_router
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
    # 预热 LangSmith client：建 Client 会同步 GET /info 探一次服务端能力（几百毫秒），
    # 放这里由启动路径付掉，免得第一笔业务请求替它等网络。失败只降级，不阻塞启动。
    warm = await asyncio.to_thread(warm_up)
    app.state.tracing = warm
    try:
        yield
    finally:
        # 先摘引用再关资源：关的过程中还进来的请求应该看到 503，而不是用半关的池
        set_runtime(None)
        # flush 必须早于进程退出：run 走后台批量上报，队列还在内存里就直接退出会丢最后一批
        await aflush_tracing()
        await aclose_runtime(runtime)


app = FastAPI(title="差旅报销编排演示（LangGraph）", lifespan=lifespan)

# 前端直连（不做 Vite 代理）：演示时能让"跨域配置生效"这件事本身可见可验，
# 顺手也证明身份是靠自定义头传的——预检请求里能直接看到 X-Role。
# 只放行本地两个源：演示用的东西不该默认对全网开放。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-Employee-Id", "X-User-Id", "X-Role", "X-Projects"],
)

app.include_router(meta_router)
app.include_router(cases_router)
app.include_router(decisions_router)
app.include_router(check_router)


@app.exception_handler(AppError)
async def handle_app_error(_request: Request, exc: AppError):
    """领域错误 → HTTP：状态码与 code 只在这一处映射，路由层不写业务分支。"""
    return JSONResponse(status_code=exc.status, content=exc.body)


@app.get("/health")
def health():
    """健康检查兼观测自检：每个 agent 报不报、报去哪个 project、为什么不报。

    不在这里真发请求，只看配置——所以即使 LangSmith 挂了，health 仍是 ok
    且能告诉你"是没配 key 还是被关了"，不用翻日志。
    """
    return {"status": "ok", "tracing": status()}
