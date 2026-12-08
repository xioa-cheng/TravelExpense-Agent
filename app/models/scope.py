# -*- coding: utf-8 -*-
"""对话侧的身份与数据范围。

放到 models 层，因为 DAO 也要用它——DAO 不能 import chat 模块。

一条硬规则：`scope` 没有"默认值即全库"这回事。
查不到范围时返回空结果，而不是放开。全员可用同一套工具之后，
这里是唯一一道门，必须往紧的方向失败。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.models.case import CaseRecord

FULL_ACCESS_ROLES = ("财务审核员", "内审", "出纳", "财务负责人")
PROJECT_SCOPED_ROLES = ("项目负责人", "部门负责人")

# HTTP 头只能放 ASCII，对外用英文角色码，内部仍用中文角色名判断数据范围。
# 主链路与客服共用这一张表，避免两处各写一份、慢慢漂移。
ROLE_ALIASES = {
    "employee": "员工",
    "auditor": "财务审核员",
    "finance": "财务审核员",
    "finance_lead": "财务负责人",
    "audit": "内审",
    "cashier": "出纳",
    "project_owner": "项目负责人",
    "dept_owner": "部门负责人",
}


def normalize_role(raw: str) -> str:
    """请求头里的角色码 → 内部中文角色名；未登记的码原样返回，由 scope_for 兜成空范围。"""
    value = (raw or "").strip()
    return ROLE_ALIASES.get(value.lower(), value)


@dataclass(frozen=True)
class Viewer:
    """服务端从 token 解出来的身份。绝不接受前端传 user_id。"""

    user_id: str
    role: str
    employee_id: str = ""
    projects: tuple[str, ...] = ()
    display_name: str = ""
    # 请求头里收到的**原始角色码**，只用来回显给客户端"你发的头我收到了"。
    # 必须单独留一份：`role` 是归一化后的中文名，而中文名到码位是**多对一**的
    # （`auditor` 与 `finance` 都映射「财务审核员」），反查只能命中第一个——
    # 客户端发 finance 会收到 auditor，看起来像"头没生效"。判定数据范围仍只看 `role`。
    role_code: str = ""

    @property
    def is_full_access(self) -> bool:
        return self.role in FULL_ACCESS_ROLES


@dataclass(frozen=True)
class CaseScope:
    all_access: bool = False
    employee_id: str | None = None
    projects: tuple[str, ...] = ()

    def allows(self, case: CaseRecord | None) -> bool:
        """内存侧的第二道校验：DAO 过滤之后的兜底，防 SQL 条件写漏。"""
        if case is None:
            return False
        if self.all_access:
            return True
        if self.employee_id and case.employee_id == self.employee_id:
            return True
        if self.projects:
            if case.tentative_project in self.projects:
                return True
            allocation = case.project_allocation or {}
            if isinstance(allocation, dict) and set(allocation) & set(self.projects):
                return True
        return False

    @property
    def is_empty(self) -> bool:
        return not self.all_access and not self.employee_id and not self.projects


def scope_for(viewer: Viewer) -> CaseScope:
    """角色 → 数据范围。未知角色一律返回空范围（查不到任何单）。"""
    if viewer.role in FULL_ACCESS_ROLES:
        return CaseScope(all_access=True)
    if viewer.role == "员工":
        return CaseScope(employee_id=viewer.employee_id) if viewer.employee_id else CaseScope()
    if viewer.role in PROJECT_SCOPED_ROLES:
        return CaseScope(projects=viewer.projects) if viewer.projects else CaseScope()
    return CaseScope()
