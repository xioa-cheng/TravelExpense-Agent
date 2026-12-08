# -*- coding: utf-8 -*-
"""HTTP 入口：POST /check/ask + GET /check/health。

身份从请求头来（内网演示）：X-User-Id / X-Role / X-Employee-Id / X-Projects。
没有头不是"放开"，而是空范围 —— 空范围查不到任何单，但制度问答仍然可用。
`scope_for()` 里那条"未知角色返回空范围"就是这里的安全底线。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from app.api.deps import get_check_service
from app.check.service import CheckService
from app.check.session import SessionBusy
from app.check.tools import TOOL_SPECS
from app.db.config import DATABASE_URL
from app.db.readonly import readonly_url
from app.models.scope import Viewer, normalize_role

router = APIRouter(prefix="/check", tags=["check"])


class AskRequest(BaseModel):
    question: str = Field(description="员工原话")
    session_id: str | None = Field(default=None, description="同一会话沿用，空则新建")


async def viewer_from_headers(
    x_user_id: str = Header(default=""),
    x_role: str = Header(default="employee"),
    x_employee_id: str = Header(default=""),
    x_projects: str = Header(default=""),
) -> Viewer:
    role = normalize_role(x_role)
    if not role:
        raise HTTPException(status_code=400, detail="X-Role 不能为空")
    projects = tuple(p.strip() for p in x_projects.split(",") if p.strip())
    return Viewer(
        user_id=x_user_id,
        role=role,
        employee_id=x_employee_id,
        projects=projects,
        role_code=(x_role or "").strip(),
    )


@router.post("/ask")
async def ask(req: AskRequest, viewer: Viewer = Depends(viewer_from_headers),
        svc: CheckService = Depends(get_check_service)):
    try:
        return await svc.ask(question=req.question, viewer=viewer, session_id=req.session_id)
    except SessionBusy:
        raise HTTPException(status_code=409, detail="同一会话上一轮还在处理，请稍后再问")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/health")
def health():
    # 记忆后端状态：跑的是 Redis 还是在降级。这里不探测 Redis（health 不该引发
    # 额外往返），只报熔断器已经观测到的结论。
    memory: dict = {"stores": {}, "backend": "unknown"}
    try:
        from app.runtime import get_runtime

        rt = get_runtime()
        memory = {"backend": rt.memory_backend, **rt.check_service.describe_memory()}
    except Exception as exc:                # 未就绪或装配异常：health 仍要能返回
        memory = {"backend": "unavailable", "error": type(exc).__name__}

    return {
        "status": "ok",
        "tools": sorted(TOOL_SPECS),
        "business_db": {"url": DATABASE_URL, "readonly_url": readonly_url()},
        "memory": memory,
        "notes": [
            "业务库以 mode=ro 打开，写操作在驱动层报错",
            "工具层不持有 Session，只有网关持有",
            "未知角色得到空数据范围，不是全库",
            "Redis 不可用时短期记忆回落 cs.db，会话互斥退化为进程内",
        ],
    }
