# -*- coding: utf-8 -*-
"""统一错误出口：Service 只抛领域错误，HTTP 状态码在 main.py 一处映射。

为什么要有这层：路由里散落的 `except RuntimeError -> 400` 把"状态冲突"和
"单据不存在"混成同一个 400，调用方无法自愈——它不知道该刷新、该换单号，
还是该补参数。错误码分开之后，客户端能按 code 决定动作。

约定：
- `code` 给机器看（稳定、小写下划线）
- `detail` 给人看（可以直接展示）
- 额外字段放 `extra`，例如 `expected` 让调用方知道"现在该答哪个节点"
"""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """所有领域错误的基类；子类只声明 status / code。"""

    status = 400
    code = "error"

    def __init__(self, detail: str = "", **extra: Any):
        super().__init__(detail)
        self._detail = detail
        self.extra = extra

    @property
    def body(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "detail": self._detail}
        payload.update(self.extra)
        return payload


class MissingIdentity(AppError):
    """缺身份头。不是"放行"，是拒绝——没有工号就没有可追溯的操作人。"""

    status, code = 401, "missing_identity"


class CaseNotFound(AppError):
    status, code = 404, "case_not_found"


class NoActiveAsk(AppError):
    """单据在图里已没有待答问题（已付款 / 暂停 / 尚未启动）。"""

    status, code = 409, "case_closed"


class StateConflict(AppError):
    """请求说的节点与图当前卡住的节点不一致。带 expected 让调用方自愈。"""

    status, code = 409, "state_conflict"


class RoleMismatch(AppError):
    """提交人声明的岗位不是当前该作答的岗位。"""

    status, code = 403, "role_mismatch"


class DuplicateCase(AppError):
    status, code = 409, "duplicate_case"


class AlreadyAnswered(AppError):
    """同一提问下给了不同答案：拒绝，避免同一问留下两种结论。"""

    status, code = 409, "already_answered"


class CaseBusy(AppError):
    """同一张单正在处理另一个决定：拒绝而不是排队。

    唯一索引只能挡住"同一票据写两行"，挡不住"两次 resume 喂给两个不同节点"——
    后者会把单据推进到错误状态（N1 的答案被 N3 当成"未通过"）。所以互斥要放在
    「读快照 → 记决定 → resume → 写结果」整段外面，抢不到立刻返回，让调用方稍后重试。
    """

    status, code = 409, "case_busy"


class InvalidAction(AppError):
    """动作不在该节点的允许集合内。

    以前这类拼错的值会被节点算成"非通过"，路由却照旧往下走——等于用一个错动作
    把单据推进流程。现在在入口就拒掉，并告知该节点接受哪些动作。
    """

    status, code = 400, "invalid_action"


class IdAllocationFailed(AppError):
    """自动取号连续撞主键，重试耗尽。"""

    status, code = 503, "id_allocation_failed"


class RuntimeNotReady(AppError):
    """运行期还没装配好（lifespan 尚未进入或已退出）。

    异步改造后图、连接池、checkpointer 都在 lifespan 里创建——它们要绑在
    运行中的事件循环上，不能在 import 期建。于是"进程起来了但还没就绪"
    成了一个真实存在的窗口，必须显式返回 503，而不是抛 AttributeError。
    """

    status, code = 503, "runtime_not_ready"
