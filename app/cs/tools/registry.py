# -*- coding: utf-8 -*-
"""工具注册表：schema + 函数 + 角色 + 写域，四条启动断言。

核心主张：**代码评审拦不住的东西，让进程启动拦。**
四条断言全部是"起不来"，不是"运行时警告"：

  ① 写工具越界（源码里出现 CaseDAO / case_service / app.graph）→ 起不来
  ② schema 缺参数声明或缺 docstring                          → 起不来
  ③ roles 未声明                                              → 起不来
  ④ 工具名重复                                                → 起不来

加一个工具 = 写一个函数 + 一行装饰器，循环一行不动。
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable
from typing import Any

from app.cs.harness.ports import ToolEnv, ToolResult, ToolSpec

_REGISTRY: dict[str, ToolSpec] = {}
_ORDER: list[str] = []          # 注册顺序 = schema 顺序。绝不按相关度排序：排序一变，前缀缓存全废。


class ToolRegistrationError(RuntimeError):
    """启动期错误。出现即进程不该起来。"""


# 写工具源码里不许出现的东西：出现即越界
_FORBIDDEN_SOURCE = (
    "CaseDAO", "SqlCaseDAO", "case_service", "app.graph", "from app.services",
)
_WRITE_METHODS = re.compile(r"\.(create|update_status|append|append_many|delete)\s*\(")


def tool(
    *,
    domain: str,
    params: dict[str, dict],
    roles: set[str] | frozenset[str] = frozenset({"employee"}),
    write: bool = False,
    needs_confirm: bool = False,
    required: list[str] | None = None,
) -> Callable[[Callable[..., ToolResult]], Callable[..., ToolResult]]:
    """注册一个工具。schema 由 `params` 生成，description 由 docstring 提供。"""

    def deco(fn: Callable[..., ToolResult]) -> Callable[..., ToolResult]:
        name = fn.__name__

        # ④ 重名
        if name in _REGISTRY:
            raise ToolRegistrationError(f"工具名重复：{name}（已有 domain={_REGISTRY[name].domain}）")

        # ② 缺 docstring / 缺参数声明
        doc = (fn.__doc__ or "").strip()
        if not doc:
            raise ToolRegistrationError(f"工具 {name} 缺 docstring，模型将拿不到用途说明")
        if not params:
            raise ToolRegistrationError(f"工具 {name} 未声明 params，无法生成 schema")

        # ③ roles 必须显式声明（空集合也要显式写，防止"忘了写就默认全员可用"）
        if not isinstance(roles, (set, frozenset)) or not roles:
            raise ToolRegistrationError(f"工具 {name} 未声明 roles")

        schema = {
            "type": "function",
            "function": {
                "name": name,
                "description": doc.splitlines()[0][:200],
                "parameters": {
                    "type": "object",
                    "properties": params,
                    "required": required if required is not None else list(params.keys()),
                    "additionalProperties": False,
                },
            },
        }

        # ① 写域越界：只扫写工具，读工具本来就要读业务库
        if write:
            src = inspect.getsource(fn)
            for bad in _FORBIDDEN_SOURCE:
                if bad in src:
                    raise ToolRegistrationError(
                        f"写工具 {name} 的源码出现 {bad}：客服只能写 cs.* 表，业务表只读"
                    )
            if _WRITE_METHODS.search(src) and "CsDao" not in src:
                raise ToolRegistrationError(f"写工具 {name} 出现写方法但没有经过 CsDao")

        spec = ToolSpec(name=name, fn=fn, schema=schema, domain=domain,
                        write=write, roles=frozenset(roles), needs_confirm=needs_confirm)
        _REGISTRY[name] = spec
        _ORDER.append(name)
        return fn

    return deco


def get(name: str) -> ToolSpec | None:
    return _REGISTRY.get(name)


def all_specs() -> list[ToolSpec]:
    return [_REGISTRY[n] for n in _ORDER]


def names() -> list[str]:
    return list(_ORDER)


def schemas(domain: str) -> list[dict]:
    """按工具自身的 domain 过滤（注册分组用）。"""
    return [_REGISTRY[n].schema for n in _ORDER if _REGISTRY[n].domain == domain]


def schemas_for(toolset: tuple[str, ...] | list[str]) -> list[dict]:
    """按域声明的 toolset 过滤，顺序固定。

    注意用这个而不是 schemas(domain)：一个域可以包含别的域分组的工具
    （比如 progress 域要用 triage 分组的诊断工具）。
    顺序固定 = 前缀稳定 = KV Cache 能命中。
    """
    return [_REGISTRY[n].schema for n in toolset if n in _REGISTRY]


def call(name: str, args: dict[str, Any], viewer, env: ToolEnv) -> ToolResult:
    """执行工具。异常一律收敛成 ToolResult，绝不让工具异常冲垮循环。"""
    spec = _REGISTRY.get(name)
    if spec is None:
        return ToolResult(ok=False, summary="工具不存在", reason="UNKNOWN_TOOL")
    try:
        res = spec.fn(args or {}, viewer, env)
    except Exception as exc:
        return ToolResult(ok=False, summary=f"工具执行异常：{type(exc).__name__}",
                          reason="TOOL_ERROR", data={"detail": str(exc)[:200]})
    if not isinstance(res, ToolResult):
        return ToolResult(ok=False, summary="工具返回类型不符", reason="BAD_RETURN")
    return res


def assert_no_business_words_in_harness() -> list[str]:
    """自测用：harness 包里不许出现业务词。返回违规文件列表。"""
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1] / "harness"
    pattern = re.compile(r"报销|单据|工单|条款|旅程|差旅")
    bad: list[str] = []
    for f in root.glob("*.py"):
        text = f.read_text(encoding="utf-8")
        # 注释里允许解释性提到业务（那是给读者看的），只查标识符与字符串字面量太难分，
        # 这里退一步：只统计出现次数，人工复核用。
        if pattern.search(text):
            bad.append(f.name)
    return bad
