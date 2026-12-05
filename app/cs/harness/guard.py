# -*- coding: utf-8 -*-
"""Guard：所有横切检查集中在这一个文件，且全部是「事前」拦截。

为什么禁语不写进提示词而写进代码：提示词是建议，代码是约束。
最狠的两句是"三天内到账"和"肯定能报"——这两句出了就是事故，
员工会拿着截图去质问财务。所以它必须由 `assert_forbidden` 兜住，
命中即替换为安全话术并计数，不靠模型自觉。

注意归属：禁语属于横切规则，不属于某个业务域。放在业务层的结果是
将来扩第二个业务（比如 HR）会各写一份，规则立刻不一致。
"""

from __future__ import annotations

import re

from app.cs.harness.ports import DomainSpec, GateDecision, ToolResult, ToolSpec
from app.cs.state import PendingAction, PendingActionKind

# ---------------------------------------------------------------------------
# 角色
# ---------------------------------------------------------------------------
ROLE_EMPLOYEE = "employee"
ROLE_AGENT = "agent"        # 坐席：能看工单、能回填结论


def role_of(viewer) -> str:
    """身份 → 粗粒度角色。财务/内审/出纳给坐席权限（他们要处理别人的单）。"""
    role = getattr(viewer, "role", "") or ""
    if getattr(viewer, "is_full_access", False):
        return ROLE_AGENT
    return ROLE_EMPLOYEE


# ---------------------------------------------------------------------------
# 禁语：F1–F5
# ---------------------------------------------------------------------------
# 中文数字必须支持：员工最常听到的就是"三天内到账"这种说法，
# 只写 \d+ 会把最典型的那一句放过去（自测时真踩过）。
_NUM = r"(?:[0-9]+|[一二两三四五六七八九十]+)"

_FORBIDDEN_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("F1", "承诺到账或办结时间",
     re.compile(rf"({_NUM}\s*(?:天|个?工作日|小时|周)\s*(?:之?内|以后|左右)?\s*(?:会|就能|就)?\s*"
                rf"(?:到账|打款|到卡|办结|发下来))"
                rf"|((?:保证|肯定|一定|绝对).{{0,10}}(?:到账|打款|办结|下来))"
                rf"|((?:下周|本周|明天|月底).{{0,6}}(?:一定|保证|肯定|能)?.{{0,4}}(?:到账|打款|办结))")),
    ("F2", "断言一定通过",
     re.compile(r"(?:肯定|一定|保证|绝对|包).{0,6}(?:能报|可以报|能过|通过|批下来|没问题|能批)")),
    ("F5", "替审批人表态",
     re.compile(r"(?:领导|主管|财务|经理).{0,4}(?:已经|都)(?:同意|批了|签了|通过)")),
)

# 命中后的替换话术：不否认问题，只给可核对的事实。
SAFE_FALLBACK = (
    "这件事的结果以系统里的审批记录为准，我不能替审批人给结论。"
    "你现在可以在系统里看到这张单所处的环节和待办人。"
)


def assert_forbidden(text: str) -> list[dict]:
    """返回命中的禁语规则列表（空列表表示通过）。纯函数，输入输出确定。"""
    hits: list[dict] = []
    if not text:
        return hits
    for code, title, pattern in _FORBIDDEN_RULES:
        m = pattern.search(text)
        if m:
            hits.append({"code": code, "title": title, "matched": m.group(0)})
    return hits


def sanitize(text: str) -> tuple[str, list[dict]]:
    """命中禁语则整段替换为安全话术。返回 (输出文本, 命中详情)。"""
    hits = assert_forbidden(text)
    if not hits:
        return text, hits
    return SAFE_FALLBACK, hits


# ---------------------------------------------------------------------------
# 结构性检查：引用的单号必须在本次证据里
# ---------------------------------------------------------------------------
_CASE_NO_RE = re.compile(r"BX\d{10}")


def assert_case_refs(text: str, allowed_case_nos: set[str]) -> list[str]:
    """回答里提到的单号必须来自本次查过的单据。

    这条挡的是「模型凭上下文猜测单号」——员工最容易被误导的地方。
    返回越界的单号列表，非空即视为不通过。
    """
    cited = set(_CASE_NO_RE.findall(text or ""))
    return sorted(c for c in cited if c not in allowed_case_nos)


# ---------------------------------------------------------------------------
# 工具调用闸门
# ---------------------------------------------------------------------------
def before_tool(
    spec: DomainSpec,
    state,
    call: dict,
    tool: ToolSpec | None,
    *,
    user_confirmed: bool = False,
) -> GateDecision:
    """执行前的唯一道闸。顺序刻意如此：先判能不能调，再判参数，最后判要不要确认。"""
    if tool is None:
        return GateDecision(False, "UNKNOWN_TOOL")

    # ① 域隔离：一次只装本域工具，模型不可能"顺手"调到别的域
    if spec.toolset and tool.name not in spec.toolset:
        return GateDecision(False, "OUT_OF_DOMAIN")

    # ② 角色
    role = role_of(state.viewer) if getattr(state, "viewer", None) else ROLE_EMPLOYEE
    if role not in tool.roles:
        return GateDecision(False, "ROLE_DENIED")

    # ③ 参数：只放行 schema 里声明过的键，缺必填即拒（不猜、不补默认值）
    #    注意 schema 是 OpenAI 工具格式：parameters 在 schema["function"] 下面，
    #    取错层级会让 props 为空 → 所有参数被当未知键清掉 → 工具收到空参数还照跑。
    args = dict(call.get("arguments") or {})
    fn_schema = tool.schema.get("function") or {}
    parameters = fn_schema.get("parameters") or {}
    props = parameters.get("properties") or {}
    unknown = [k for k in args if k not in props]
    for k in unknown:
        args.pop(k, None)
    required = parameters.get("required") or []
    missing = [k for k in required if args.get(k) in (None, "")]
    if missing:
        return GateDecision(False, "MISSING_ARG", args)

    # ④ 确认闸门：建单/升级/关闭是承诺，不是查询，模型不能自己决定
    if tool.needs_confirm and not user_confirmed:
        return GateDecision(False, "NEED_CONFIRM", args)

    return GateDecision(True, "", args)


# ---------------------------------------------------------------------------
# 记忆写入的门控
# ---------------------------------------------------------------------------
def can_write_memory(*, emotion_score: float = 0.0, evidence_ref: str = "",
                     kind: str = "", content: str = "") -> tuple[bool, str]:
    """三条硬拒。让模型决定"要不要记"等于把遗忘权交给模型，而遗忘必须由规则执行。"""
    if emotion_score >= 0.5:
        return False, "EMOTION"
    if not evidence_ref:
        return False, "NO_EVIDENCE"
    if not content.strip():
        return False, "EMPTY"
    if kind in ("small_talk", "chitchat"):
        return False, "SMALL_TALK"
    return True, ""


def needs_confirmation(spec: DomainSpec, tool: ToolSpec) -> bool:
    return tool.needs_confirm or tool.name in spec.needs_confirm_tools


def pending_for_ticket(category: str, case_no: str, title: str) -> PendingAction:
    return PendingAction(
        kind=PendingActionKind.CONFIRM_CREATE_TICKET.value,
        payload={"category": category, "case_no": case_no, "title": title},
    )


def blocked_result(reason: str) -> ToolResult:
    """闸门拦下时回给模型的东西。给它一个可执行的下一步，而不是一句"失败"。"""
    hints = {
        "NEED_CONFIRM": "该操作需要用户明确确认后才能执行。请先向用户复述要做什么，等确认。",
        "OUT_OF_DOMAIN": "该工具不属于当前域。请只用本域工具。",
        "ROLE_DENIED": "当前身份无权调用该工具。",
        "MISSING_ARG": "参数不全，请补齐后再调用。",
        "UNKNOWN_TOOL": "工具不存在，请勿臆造工具名。",
    }
    return ToolResult(ok=False, summary=hints.get(reason, reason), reason=reason,
                      data={"blocked": True, "reason": reason})
