# -*- coding: utf-8 -*-
"""依赖注入：Service 实例 + 请求身份，不写业务。

用延迟导入避免 main ↔ deps 循环依赖：路由注册时只拿函数引用，
真正调用时才从 main 读取已装配好的 Service 实例。

身份边界放在这里而不是 Service 里：Service 不该知道 HTTP 头长什么样，
它只该知道"谁在操作"。`Viewer` 就是这条边界上的载体——
顺带让主链路与客服共用同一套数据范围判定（`scope_for`）。
"""

from __future__ import annotations

from fastapi import Header

from app.config import get_section
from app.errors import MissingIdentity
from app.models.scope import Viewer, normalize_role
from app.services.case_service import CaseService
from app.services.decision_service import DecisionService


def get_case_service() -> CaseService:
    from app.main import case_service
    return case_service


def get_decision_service() -> DecisionService:
    from app.main import decision_service
    return decision_service


def get_check_service():
    from app.main import check_service
    return check_service


def _require_identity() -> bool:
    """config.yaml 的 api.require_identity；首周可临时关掉观察，而不是改代码。"""
    try:
        return bool(get_section("api").get("require_identity", True))
    except KeyError:
        return True


def get_actor(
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
    return Viewer(
        user_id=(x_user_id or employee_id).strip(),
        role=normalize_role(x_role) or "员工",
        employee_id=employee_id,
        projects=projects,
    )
