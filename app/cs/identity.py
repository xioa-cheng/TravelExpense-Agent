# -*- coding: utf-8 -*-
"""客服的身份入口：唯一一处把请求头变成 Viewer 的地方。

绝不接受前端传 user_id 当身份 —— 那是越权的开始。
开发期从请求头取（便于 curl 自测），生产换成 SSO token 解析，**函数签名不变**。

一条硬规则（继承 models/scope.py 的约定）：身份不明时不报错、也不放开，
而是构造一个"查不到任何单据"的 Viewer，让工具自然返回空。
往紧的方向失败，比返回 403 更好——员工仍可以问制度问题。
"""

from __future__ import annotations

from fastapi import Header

from app.models.scope import Viewer, scope_for

# HTTP 头只能放 ASCII，而角色名是中文。所以对外接受英文别名，对内统一成中文角色，
# 保证 models/scope.py 的判断逻辑不变。生产接 SSO 时这一层照样有用。
ROLE_ALIAS = {
    "employee": "员工", "staff": "员工",
    "agent": "财务审核员", "finance": "财务审核员",
    "auditor": "内审", "cashier": "出纳",
    "pm": "项目负责人", "manager": "部门负责人",
}


def _canonical_role(raw: str) -> str:
    r = (raw or "").strip()
    if not r:
        return "员工"
    return ROLE_ALIAS.get(r.lower(), r)


def viewer_from_headers(
    user_id: str = "",
    role: str = "员工",
    employee_id: str = "",
    projects: str = "",
    display_name: str = "",
) -> Viewer:
    """纯函数版，便于单测。projects 用逗号分隔。"""
    projs = tuple(p.strip() for p in (projects or "").split(",") if p.strip())
    eid = (employee_id or user_id or "").strip()
    return Viewer(
        user_id=(user_id or "").strip(),
        role=_canonical_role(role),
        employee_id=eid,
        projects=projs,
        display_name=(display_name or "").strip(),
    )


def get_viewer(
    x_user_id: str = Header(default="", alias="X-User-Id"),
    x_role: str = Header(default="员工", alias="X-Role"),
    x_employee_id: str = Header(default="", alias="X-Employee-Id"),
    x_projects: str = Header(default="", alias="X-Projects"),
    x_display_name: str = Header(default="", alias="X-Display-Name"),
) -> Viewer:
    """FastAPI 依赖。生产替换这里，其余代码不动。"""
    return viewer_from_headers(x_user_id, x_role, x_employee_id, x_projects, x_display_name)


def is_anonymous(viewer: Viewer) -> bool:
    return not viewer.user_id and not viewer.employee_id


def scope_of(viewer: Viewer):
    """转发一层，让业务代码不必 import models.scope（读起来更像客服自己的概念）。"""
    return scope_for(viewer)
