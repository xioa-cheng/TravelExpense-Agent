# -*- coding: utf-8 -*-
"""工具注册表 + 启动断言。

六条断言在 import 时执行，任何一条不过就直接起不来：

1. `TOOL_SPECS` 与 `TOOL_REGISTRY` 完全一致（改了一处忘另一处）；
2. 每个工具声明 `reads_only=True`（没有写工具，也没有"假装是读的写工具"）；
3. `app/check/tools/` 下没有 DAO 写方法名、没有 Session / sqlalchemy / DAO 导入；
4. `app/check/` 全包不 import `app.graph`（两张图互不依赖）；
5. 规则核查的 check_id 全部落在 `R` 命名空间（与归档审计的 A1–E1 隔开）；
6. 每个工具都是协程函数（异步链路里 await 一个同步函数会静默拿到返回值或
   直接 TypeError，两种都不好查，不如在启动时就断言）。

第 3、4 条用 AST 扫，不用 grep：注释和字符串里出现这些词不该误报，
而 `getattr(x, "update_status")` 这种写法也不该漏。
"""

from __future__ import annotations

import ast
import inspect
from collections.abc import Awaitable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app.check.tools._base import ToolResult
from app.check.tools.cases import get_case, get_case_issues, get_case_timeline
from app.check.tools.policy import search_policy
from app.check.tools.rules import CHECK_IDS, check_rules

PACKAGE_DIR = Path(__file__).resolve().parent
CHECK_DIR = PACKAGE_DIR.parent

# 只列"不可能是容器方法"的写方法名：`list.append` 合法，`dao.append_many` 不合法。
# 工具层根本导不进 DAO / Session（下面第 3.5 条），所以这里只需要拦住直连调用。
FORBIDDEN_CALLS = {
    "update_status", "append_many", "bulk_save", "add_all",
    "flush", "commit", "execute", "create", "delete", "merge",
}
FORBIDDEN_IMPORTS_IN_TOOLS = ("app.dao", "app.db.session", "app.db.readonly", "sqlalchemy", "app.graph")
FORBIDDEN_IMPORTS_IN_CHECK = ("app.graph",)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    fn: Callable[..., Awaitable[ToolResult]]
    description: str
    params: dict[str, dict] = field(default_factory=dict)
    required: tuple[str, ...] = ()
    needs_case: bool = False
    reads_only: bool = True

    def schema(self) -> dict:
        return {
            "type": "object",
            "properties": self.params,
            "required": list(self.required),
            "additionalProperties": False,
        }


TOOL_SPECS: dict[str, ToolSpec] = {
    "get_case": ToolSpec(
        name="get_case",
        fn=get_case,
        description="查单据核心状态：当前状态、卡在哪个角色、三个金额、项目归属。任何涉及具体单据的问题都必须先调它。",
        params={"case_no": {"type": "string", "description": "单据编号"}},
        required=("case_no",),
        needs_case=True,
    ),
    "get_case_timeline": ToolSpec(
        name="get_case_timeline",
        fn=get_case_timeline,
        description="查单据事件流：谁在什么时候做了什么。回答'卡了多久''上次谁办的'时使用。",
        params={
            "case_no": {"type": "string", "description": "单据编号"},
            "limit": {"type": "integer", "description": "返回最近多少条，默认 10"},
        },
        required=("case_no",),
        needs_case=True,
    ),
    "get_case_issues": ToolSpec(
        name="get_case_issues",
        fn=get_case_issues,
        description="查单据未决事项与处理人。回答'还缺什么''等谁处理'时使用。",
        params={"case_no": {"type": "string", "description": "单据编号"}},
        required=("case_no",),
        needs_case=True,
    ),
    "check_rules": ToolSpec(
        name="check_rules",
        fn=check_rules,
        description="按财务初检规则核查一张单：缺件、重复票据、超标、项目承担、金额核定。回答'这单有没有问题'时使用。",
        params={"case_no": {"type": "string", "description": "单据编号"}},
        required=("case_no",),
        needs_case=True,
    ),
    "search_policy": ToolSpec(
        name="search_policy",
        fn=search_policy,
        description="检索差旅报销制度条款（带条款号）。回答'能不能报''标准是多少''流程怎么走'时使用。",
        params={
            "query": {"type": "string", "description": "检索用问句，保留原问题里的关键约束"},
            "doc_types": {"type": "array", "items": {"type": "string"}, "description": "可选：rule/process/case"},
        },
        required=("query",),
    ),
}

TOOL_REGISTRY: dict[str, Callable[..., Awaitable[ToolResult]]] = {
    name: spec.fn for name, spec in TOOL_SPECS.items()
}


def catalog() -> str:
    """给 Planner 的工具目录：只有名字 + 一句话，不带 schema（省预算）。"""
    return "\n".join(f"- {s.name}：{s.description}" for s in TOOL_SPECS.values())


def function_schemas() -> list[dict]:
    """给模型 function calling 的 tools 参数（OpenAI 兼容格式）。

    与 TOOL_SPECS 同源：模型看到的 schema 和 Validator 放行的白名单来自同一张表，
    不会出现"模型能选但校验不认"或反之的错位。additionalProperties=False 让模型
    填不出白名单外的参数。
    """
    return [
        {
            "type": "function",
            "function": {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.schema(),
            },
        }
        for spec in TOOL_SPECS.values()
    ]


def _iter_py(directory: Path):
    return sorted(p for p in directory.rglob("*.py") if "__pycache__" not in p.parts)


def _imports(tree: ast.AST) -> list[str]:
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def _assert_no_forbidden(directory: Path, forbidden_calls: set[str], forbidden_imports: tuple[str, ...], label: str) -> None:
    for path in _iter_py(directory):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(CHECK_DIR.parent)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in forbidden_calls:
                raise RuntimeError(f"{label}：{rel} 出现写方法/直连调用 `.{node.attr}`，只读约束被破坏")
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in forbidden_calls:
                raise RuntimeError(f"{label}：{rel} 引用了 `{node.id}`，只读约束被破坏")
        for module in _imports(tree):
            if any(module == p or module.startswith(p + ".") for p in forbidden_imports):
                raise RuntimeError(f"{label}：{rel} 导入了 `{module}`，越过了只读边界")


def assert_registry() -> None:
    if set(TOOL_SPECS) != set(TOOL_REGISTRY):
        raise RuntimeError(f"工具规格与注册表不一致：{sorted(TOOL_SPECS)} vs {sorted(TOOL_REGISTRY)}")
    for spec in TOOL_SPECS.values():
        if not inspect.iscoroutinefunction(spec.fn):
            raise RuntimeError(f"工具 {spec.name} 不是协程函数：异步链路里只能 await 协程")
        if not spec.reads_only:
            raise RuntimeError(f"工具 {spec.name} 未声明只读：本模块不允许写工具")
        if not set(spec.required) <= set(spec.params):
            raise RuntimeError(f"工具 {spec.name} 的 required 不在 params 里")
        if spec.needs_case and "case_no" not in spec.params:
            raise RuntimeError(f"工具 {spec.name} 需要单号但参数里没有 case_no")
    if not all(k.startswith("R") for k in CHECK_IDS):
        raise RuntimeError(
            f"规则核查的编号必须落在 R 命名空间，当前为 {sorted(CHECK_IDS)}："
            "A1–E1 已被归档的审计旁路占用，语义不同，混用会让同一份报告被读错"
        )
    _assert_no_forbidden(PACKAGE_DIR, FORBIDDEN_CALLS, FORBIDDEN_IMPORTS_IN_TOOLS, "工具层只读断言")
    _assert_no_forbidden(CHECK_DIR, set(), FORBIDDEN_IMPORTS_IN_CHECK, "客服与主链路隔离断言")


assert_registry()
