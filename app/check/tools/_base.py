# -*- coding: utf-8 -*-
"""工具返回结构：只带结构化摘要 + evidence_id，不带完整 JSON。

`facts` 是代码渲染答案用的确定事实，`items` 是明细（时间线/未决事项/核查发现）。
两者都可以进 State（体积受预算约束），完整 payload 只留在 evidence 表。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.models.scope import Viewer


@dataclass
class ToolContext:
    viewer: Viewer
    run_id: str
    rag: Any = None          # RagService；只有 search_policy 用


@dataclass
class ToolResult:
    ok: bool
    summary: str
    facts: dict = field(default_factory=dict)
    items: list = field(default_factory=list)
    evidence_id: str = ""
    error_class: str = ""    # TRANSIENT / BAD_REQUEST / UNAVAILABLE / PARTIAL / CONFLICT / PARSE

    def as_state(self) -> dict:
        return {
            "ok": self.ok,
            "summary": self.summary,
            "facts": self.facts,
            "items": self.items,
            "evidence_id": self.evidence_id,
            "error_class": self.error_class,
        }


def unavailable(case_no: str) -> ToolResult:
    """不存在与无权访问共用这一个返回值，上层只能给出同一句话。"""
    return ToolResult(
        ok=False,
        summary="查不到这张单",
        facts={"case_no": case_no},
        error_class="UNAVAILABLE",
    )


def fmt_cents(cents: int | None) -> str:
    if cents is None:
        return "未生成"
    return f"¥{cents / 100:,.2f}"
