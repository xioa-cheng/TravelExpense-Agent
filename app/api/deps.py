# -*- coding: utf-8 -*-
"""依赖注入：Service 实例 + 请求身份，不写业务。

Service 实例从 `app.runtime` 取（lifespan 装配好后写入）。改造前是
"延迟 import main 里的全局变量"，现在多了一层显式的就绪检查：
运行期没建好就返回 503，而不是让请求撞上一个半初始化的对象。

身份边界放在这里而不是 Service 里：Service 不该知道 HTTP 头长什么样，
它只该知道"谁在操作"。`Viewer` 就是这条边界上的载体——
顺带让主链路与客服共用同一套数据范围判定（`scope_for`）。
"""

from __future__ import annotations

from fastapi import Header

from app.config import get_section
from app.errors import MissingIdentity
from app.models.scope import Viewer, normalize_role
from app.runtime import get_runtime
from app.services.case_service import CaseService
from app.services.decision_service import DecisionService


async def get_case_service() -> CaseService:
    return get_runtime().case_service


async def get_decision_service() -> DecisionService:
    return get_runtime().decision_service


async def get_check_service():
    return get_runtime().check_service


def _require_identity() -> bool:
    """config.yaml 的 api.require_identity；首周可临时关掉观察，而不是改代码。"""
    try:
        return bool(get_section("api").get("require_identity", True))
    except KeyError:
        return True


async def get_actor(
    x_employee_id: str = Header(default=""),
    x_user_id: str = Header(default=""),
    x_role: str = Header(default="employee"),
    x_projects: str = Header(default=""),
) -> Viewer:
    """从请求头解析操作人。

    没有工号不是"放开"，是拒绝：留痕里没有可追溯的人，等于没有留痕。
    `x_role` 只影响能看哪些单，不影响能不能作答——作答对象由图当前提问决定。
    """
    employee_id = (x_employee_id or "").strip()
    if _require_identity() and not employee_id:
        raise MissingIdentity("缺少 X-Employee-Id 请求头")
    projects = tuple(p.strip() for p in (x_projects or "").split(",") if p.strip())
    role_code = (x_role or "").strip()
    return Viewer(
        user_id=(x_user_id or employee_id).strip(),
        role=normalize_role(x_role) or "员工",
        employee_id=employee_id,
        projects=projects,
        role_code=role_code or "employee",
    )
