# -*- coding: utf-8 -*-
"""harness 的六个接口（Protocol），全部不含业务词。

纪律：这个包里不许出现"报销、单据、工单、条款"任何一个词。
业务词一旦渗进循环，这个循环就再也复用不到第二个场景。
检查方式：`grep -niE "报销|单据|工单|条款" app/cs/harness/`（selftest 里断言）。

六件套：
  ① ModelPort    —— 全项目唯一 import 模型 SDK 的地方
  ② ToolRegistry —— 在 tools/registry.py
  ③ ContextManager —— context.py，模型看什么的唯一决策点
  ④ Guard        —— guard.py，身份/角色/禁语/确认闸门
  ⑤ Loop         —— loop.py，唯一控制流
  ⑥ TraceSink    —— trace.py，可逐字回放的事件流
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from app.models.scope import Viewer


# ---------------------------------------------------------------------------
# ① 模型端口
# ---------------------------------------------------------------------------
@runtime_checkable
class ModelPort(Protocol):
    """与 app.llm.llm_client.LLMClient 结构化兼容：不继承、不改它。"""

    def chat(self, messages: list[dict], *, temperature: float = 0.0) -> str: ...

    def chat_with_tools(
        self, messages: list[dict], tools: list[dict], *, temperature: float = 0.0
    ) -> dict: ...

    def chat_json(self, messages: list[dict], *, temperature: float = 0.0) -> dict: ...


# ---------------------------------------------------------------------------
# 工具结果
# ---------------------------------------------------------------------------
@dataclass
class ToolResult:
    """工具的统一返回。`data` 是结构化事实，`summary` 是一句话结论。

    注意：`summary` 由工具自己按规则拼，不是模型生成的。
    模型只读信封（见 context.envelope），永远读不到原始 data 之外的东西。
    """

    ok: bool = True
    summary: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    reason: str = ""            # 失败原因：NOT_FOUND / FORBIDDEN / TIMEOUT / NEED_CONFIRM ...
    ms: int = 0
    basis: str = ""             # 制度解释类工具才有：可压缩的原文依据
    truncated: bool = False

    def to_dict(self) -> dict:
        return {
            "ok": self.ok, "summary": self.summary, "data": self.data,
            "reason": self.reason, "ms": self.ms, "truncated": self.truncated,
        }


@dataclass
class ToolSpec:
    """工具的元数据。registry 在启动时校验它，运行时不校验。"""

    name: str
    fn: Callable[..., ToolResult]
    schema: dict[str, Any]
    domain: str = ""
    write: bool = False
    roles: frozenset[str] = frozenset({"employee"})
    needs_confirm: bool = False


# ---------------------------------------------------------------------------
# 依赖注入包
# ---------------------------------------------------------------------------
@dataclass
class ToolEnv:
    """工具运行期能拿到的一切外部依赖。显式注入，方便自测时替换。"""

    rag: Any = None                     # RagService 或 None
    ro_scope: Callable[[], Any] | None = None   # ro_session_scope
    dao_factory: Callable[[], Any] | None = None
    clock: Callable[[], Any] | None = None
    session_id: str = ""                # 每次请求一份（用 dataclasses.replace 注入）


# ---------------------------------------------------------------------------
# 域定义
# ---------------------------------------------------------------------------
@dataclass
class DomainSpec:
    """一个域 = 提示词 + 工具子集 + 终止判据 + 兜底计划。

    `enough_evidence` 必须由域提供，不能硬编码在循环里：
    「证据够不够」是域知识 —— 查单据的域必须拿到单据状态才算够，
    问制度的域检索到条款就算够。硬编码进循环，四个域只能共用一个判据，必然错。
    """

    name: str
    system_prompt: str
    toolset: tuple[str, ...] = ()
    max_rounds: int = 3
    must_call: tuple[str, ...] = ()
    needs_confirm_tools: tuple[str, ...] = ()
    enough_evidence: Callable[[Any, list[dict]], bool] = lambda state, ev: bool(ev)
    fallback_plan: tuple[str, ...] = ()
    role_scope: tuple[str, ...] = ("employee", "agent")


@dataclass
class GateDecision:
    allowed: bool = True
    reason: str = ""
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class LoopOutcome:
    """域循环的结果。`status` 区分「判断完了」和「没判断完」。

    FINISHED = 模型主动收口，证据已够；
    FAILED   = 轮数耗尽 / 连续失败 / 无证据 —— 模型根本没判断完。
    两者混在一起，模型挂了也会产出一份看起来正常的摘要。这是最危险的合并。
    """

    status: str = "FINISHED"        # FINISHED / FAILED
    content: str = ""
    evidence: list[dict] = field(default_factory=list)
    rounds: int = 0
    degrade: str = ""
    tool_calls: list[dict] = field(default_factory=list)
