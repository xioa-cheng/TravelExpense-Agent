# -*- coding: utf-8 -*-
"""字典与身份路由：给前端下拉框与身份切换面板供数据。

为什么单开一个模块而不是塞进 routes：这些值**不参与业务判断**，全是展示用常量。
放在路由旁边会让人误以为改这里能改业务规则——真正决定"谁能审什么"的是
`app.models.scope` 的角色表与 `app.models.decision.NODE_ACTIONS` 的动作白名单。

`/meta/options` 里的 `roles` / `statuses` 是从业务代码反向导出的，不是手抄：
手抄的一份迟早和 `ROLE_ALIASES`、`NODE_STATUS` 漂移。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import get_actor
from app.graph.state import ALL_STATUSES
from app.models.decision import NODE_ACTIONS
from app.models.scope import FULL_ACCESS_ROLES, PROJECT_SCOPED_ROLES, ROLE_ALIASES, Viewer, scope_for

router = APIRouter(tags=["meta"])

# 按角色名去重：`ROLE_ALIASES` 里 auditor 与 finance 都映射「财务审核员」，
# 直接铺开会让下拉框出现两个一模一样的选项。保留**后**出现的码（finance），
# 因为演示身份表用的就是它；`/me` 回显的是收到的码，不查这张表，去重不影响识别。
_ROLE_OPTIONS: list[dict[str, str]] = [
    {"code": code, "name": name}
    for name, code in {n: c for c, n in ROLE_ALIASES.items()}.items()
]

# 项目编码：主数据未接入，label 暂用编码本身，不编造项目名。
# 前端下拉框显示 "P101" 虽然朴素，但比显示一个假名字更不容易误导人。
DEMO_PROJECTS: list[dict[str, str]] = [
    {"code": "P101", "label": "P101"},
    {"code": "P102", "label": "P102"},
    {"code": "P103", "label": "P103"},
]

# 城市只是"建议值"：`trip_location` 在库里是自由文本，前端必须允许手输，
# 否则演示时想填个不在表里的城市就废了。
DEMO_CITIES: list[str] = [
    "北京", "上海", "广州", "深圳", "杭州", "成都", "武汉", "西安", "南京", "太原",
]

DEMO_EXPENSE_TYPES: list[str] = ["交通费", "住宿费", "餐费补助", "会议费", "其他"]

# 演示身份：前端切换面板用。工号与角色只影响"能看哪些单"，不影响"能做什么决定"
# （作答对象由图当前提问决定，见 deps.get_actor 的注释）。
#
# 「财务负责人」这一位是必须的：金额 >5000 元时 N6 会追加一次批准，
# 提问岗位就是财务负责人。少了这个身份，演示到追加批准那一步就没人能接着按。
DEMO_IDENTITIES: list[dict] = [
    {"name": "张伟（员工）", "employee_id": "E1001", "role": "employee", "role_name": "员工",
     "projects": []},
    {"name": "李强（项目负责人）", "employee_id": "E2001", "role": "project_owner",
     "role_name": "项目负责人", "projects": ["P101", "P102"]},
    {"name": "王敏（部门负责人）", "employee_id": "E2002", "role": "dept_owner",
     "role_name": "部门负责人", "projects": ["P101"]},
    {"name": "赵敏（财务审核员）", "employee_id": "E3001", "role": "finance",
     "role_name": "财务审核员", "projects": []},
    {"name": "顾明岚（财务负责人）", "employee_id": "E3003", "role": "finance_lead",
     "role_name": "财务负责人", "projects": []},
    {"name": "孙悦（出纳）", "employee_id": "E3002", "role": "cashier", "role_name": "出纳",
     "projects": []},
]


@router.get("/meta/options")
def options():
    """下拉框与切换面板的全部数据源。

    `statuses` 取自 `ALL_STATUSES`（含「暂停」「已付款」这两个非卡点终态），
    不是 `NODE_STATUS`：后者只有 5 个值，缺的两个正好是被否决与已付款的单，
    前端拿它做徽章映射会在这两种单上显示成未知状态。
    """
    return {
        "projects": DEMO_PROJECTS,
        "cities": DEMO_CITIES,
        "expense_types": DEMO_EXPENSE_TYPES,
        "roles": _ROLE_OPTIONS,
        "statuses": list(ALL_STATUSES),
        "actions": {node: sorted(actions) for node, actions in NODE_ACTIONS.items()},
        "identities": DEMO_IDENTITIES,
        "notes": [
            "cities / projects 是演示用建议值，trip_location 在库里是自由文本",
            "actions 是各节点允许的动作白名单，前端按 pending.node 查表渲染按钮",
            "statuses 含暂停/已付款两个终态，不做成只剩卡点状态",
        ],
    }


@router.get("/me")
async def me(actor: Viewer = Depends(get_actor)):
    """回显当前身份与由此推出的数据范围。

    前端切完身份调一次这个接口，就能确认"头真的生效了"，而不是等到列表页空了
    才怀疑是不是头没带上。`scope.is_empty` 为真说明这个角色查不到任何单——
    这不是错误，是设计：未知角色一律空范围。
    """
    scope = scope_for(actor)
    return {
        "user_id": actor.user_id,
        "employee_id": actor.employee_id,
        "role": actor.role,
        # 回显**收到的原始码**，不反查 `ROLE_ALIASES`。
        # 反查是个多对一映射（`auditor` 与 `finance` 都指向「财务审核员」），
        # 只能命中第一个：客户端发 finance 会收到 auditor，看起来像"头没生效"。
        # 回显原始值还顺带保留了大小写（客户端发 FINANCE 就回 FINANCE），
        # 这正是"确认头真的到了"该有的语义。
        "role_code": actor.role_code,
        "projects": list(actor.projects),
        "full_access": actor.role in FULL_ACCESS_ROLES,
        "project_scoped": actor.role in PROJECT_SCOPED_ROLES,
        "scope": {
            "all_access": scope.all_access,
            "employee_id": scope.employee_id,
            "projects": list(scope.projects),
            "is_empty": scope.is_empty,
        },
    }
