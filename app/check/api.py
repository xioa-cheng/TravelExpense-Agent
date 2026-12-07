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
from app.models.scope import Viewer

router = APIRouter(prefix="/check", tags=["check"])


# HTTP 头只能放 ASCII，所以对外用英文角色码，内部仍用中文角色名判断数据范围
ROLE_ALIASES = {
    "employee": "员工",
    "auditor": "财务审核员",
    "finance": "财务审核员",
    "audit": "内审",
    "cashier": "出纳",
    "project_owner": "项目负责人",
    "dept_owner": "部门负责人",
}


class AskRequest(BaseModel):
    question: str = Field(description="员工原话")
    session_id: str | None = Field(default=None, description="同一会话沿用，空则新建")


def viewer_from_headers(
    x_user_id: str = Header(default=""),
    x_role: str = Header(default="employee"),
    x_employee_id: str = Header(default=""),
    x_projects: str = Header(default=""),
) -> Viewer:
    role = ROLE_ALIASES.get((x_role or "").strip().lower(), x_role or "")
    if not role:
        raise HTTPException(status_code=400, detail="X-Role 不能为空")
    projects = tuple(p.strip() for p in x_projects.split(",") if p.strip())
    return Viewer(
        user_id=x_user_id,
        role=role,
        employee_id=x_employee_id,
        projects=projects,
    )


@router.post("/ask")
def ask(req: AskRequest, viewer: Viewer = Depends(viewer_from_headers),
        svc: CheckService = Depends(get_check_service)):
    try:
        return svc.ask(question=req.question, viewer=viewer, session_id=req.session_id)
    except SessionBusy:
        raise HTTPException(status_code=409, detail="同一会话上一轮还在处理，请稍后再问")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/health")
def health():
    return {
        "status": "ok",
        "tools": sorted(TOOL_SPECS),
        "business_db": {"url": DATABASE_URL, "readonly_url": readonly_url()},
        "notes": [
            "业务库以 mode=ro 打开，写操作在驱动层报错",
            "工具层不持有 Session，只有网关持有",
            "未知角色得到空数据范围，不是全库",
        ],
    }
