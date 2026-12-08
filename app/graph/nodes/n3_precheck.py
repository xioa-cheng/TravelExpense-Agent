# -*- coding: utf-8 -*-
"""N3 财务初检（单 Agent 节点）：手写 ReAct 循环，Function Calling 驱动。

循环结构（手写，不用 create_agent）：
    观察 material + history（含每轮工具结果）
      → LLM 通过 function calling 返回 tool_calls（工具调用意图）
      → 有 tool_calls：按 name 从 TOOL_REGISTRY 查表执行，结果回流下一轮
      → 无 tool_calls：视为 FINISH，汇总跳出
    上限由 config.yaml 的 llm.max_rounds 控制（默认 4），防跑飞。
LLM 只选工具，不替唐映秋做核减/例外/转确认决定。
汇总 ai_precheck_summary 后 interrupt 等唐映秋。

工具调用意图识别 = API 结构化的 tool_calls：
    name:      TOOL_REGISTRY 的键（不认识的键当 FINISH 兜底）
    arguments: 工具参数（当前四个工具都从 state 读，不需要传参）
content 里的文本作为 thought 进轨迹供审计，不参与任何路由。
"""
from __future__ import annotations

import asyncio
import json

from langgraph.types import interrupt

from app.graph.state import ReimbursementState, ask
from app.graph.tools import TOOL_REGISTRY, TOOL_SCHEMAS
from app.graph.tools._common import call_llm, max_rounds
from app.graph.tools._pipeline import process_result
from app.models.schemas import LLMClient, RagService

SYSTEM_PROMPT = (
    "你是境内差旅报销的财务初检助手。你可以调用工具收集证据，但不得替审核员做"
    "核减/例外/转确认的决定。\n"
    "规则：check_missing 必查一次；发现重复票据调 check_duplicate；"
    "超标或涉及例外/核减调 explain_rule；多项目调 check_project。"
    "调用工具后观察返回结果，再决定下一步；证据够了就不再调用任何工具（直接结束）。"
    "最多 4 轮。可在回复里用一句话说明本轮推理。"
)


def build_material_summary(state: ReimbursementState) -> dict:
    return {
        "submitted_materials": state.get("submitted_materials", ()),
        "tentative_project": state.get("tentative_project"),
        "missing_documents": state.get("missing_documents", ()),
        "has_duplicate": state.get("has_duplicate", False),
        "over_standard": state.get("over_standard", False),
        "free_text_note": state.get("free_text_note", ""),
        "projects": state.get("projects", ("P101",)),
    }


def _decide_messages(material: dict, history: list[dict]) -> list[dict]:
    """构造 ReAct 决策 prompt：系统约束 + 单据事实 + 标准 function calling 多轮消息。

    每轮工具调用回流为两条：assistant(带 tool_calls) + tool(message)，
    符合 OpenAI/DeepSeek function calling 约定，模型能正确对齐 tool_call_id。
    """
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"单据事实：{material}\n请决定第一步。"},
    ]
    for h in history:
        if h.get("tool") not in TOOL_REGISTRY:      # FINISH / DECISION_FAILED 等非工具记录
            continue
        call_id = h.get("tool_call_id") or f"call_{h['round']}"
        messages.append({
            "role": "assistant",
            "content": h.get("thought") or "",
            "tool_calls": [{
                "id": call_id,
                "type": "function",
                "function": {
                    "name": h["tool"],
                    "arguments": json.dumps(h.get("args") or {}, ensure_ascii=False),
                },
            }],
        })
        messages.append({
            "role": "tool",
            "tool_call_id": call_id,
            "content": h.get("result_summary", ""),
        })
    return messages


async def llm_decide(ctx: dict, llm: LLMClient, material: dict, history: list[dict]) -> dict:
    """ReAct 决策：function calling 返回 tool_calls；无调用/非法工具名兜底 FINISH。

    模型调用失败返回 action=FAILED 而不是 FINISH：FINISH 表示“Agent 判断证据够了”，
    FAILED 表示“根本没判断”。两者混在一起，模型挂了也会产出一份看起来正常的摘要。
    """
    ctx["llm_calls"].append("N3.decide: function calling 推理选工具")
    pos = len(ctx["llm_calls"]) - 1        # 按位置回写，避免以后并发时标错行
    try:
        resp = await llm.achat_with_tools(_decide_messages(material, history), TOOL_SCHEMAS, temperature=0.0)
    except (ValueError, RuntimeError) as exc:
        ctx["llm_calls"][pos] += f" [FAILED {type(exc).__name__}: {str(exc)[:80]}]"
        return {"action": "FAILED", "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}

    thought = str(resp.get("content") or "")
    raw_calls = resp.get("tool_calls") or []
    if not raw_calls:                              # 模型没调工具 → FINISH
        return {"action": "FINISH", "thought": thought}

    calls: list[dict] = []
    for i, call in enumerate(raw_calls):
        tool = str(call.get("name") or "")
        if tool not in TOOL_REGISTRY:              # 不认识的工具名 → 跳过（全非法则 FINISH）
            continue
        args = dict(call.get("arguments") or {})
        for key in ("state", "ctx", "rag", "llm"):  # 过滤保留参数名，防 TypeError
            args.pop(key, None)
        calls.append({
            "tool": tool, "args": args,
            "tool_call_id": str(call.get("id") or f"call_r{len(history)}_{i}"),
        })
    if not calls:
        return {"action": "FINISH", "thought": thought or "非法工具调用，安全收尾"}
    return {"action": "CALL", "calls": calls, "thought": thought}


async def fallback_checks(
    state: ReimbursementState, ctx: dict, rag: RagService, round_no: int,
    skip: set[str] | None = None,
) -> tuple[list[dict], str | None]:
    """规则兜底：按固定顺序补查模型没做的检查，全程不调模型。

    llm 一律传 None —— 模型决策已经不可用，兜底再等一次超时没有意义：
    explain_rule 退回规则拼接（条款号仍来自真实检索），check_duplicate 只做
    精确比对并在结果里注明语义比对未执行。这样兜底路径是确定性的、毫秒级。

    返回 (轨迹记录, explain_rule 完整解释)。skip 用于模型跑到一半失败的情况：
    已查过的项目不重复查，避免 rag_trace 出现重复检索记录。
    """
    material = build_material_summary(state)
    plan = ["check_missing", "check_duplicate"]
    if material.get("over_standard") or material.get("free_text_note"):
        plan.append("explain_rule")
    if material.get("projects"):
        plan.append("check_project")

    pending = [t for t in plan if t not in (skip or set())]
    records: list[dict] = []
    full_basis: str | None = None
    for i, tool in enumerate(pending):
        try:
            if tool == "explain_rule":
                result = await TOOL_REGISTRY[tool](state, ctx, rag=rag, llm=None)
            elif tool == "check_duplicate":
                result = await TOOL_REGISTRY[tool](state, ctx, llm=None)
            else:
                result = await TOOL_REGISTRY[tool](state, ctx)
        except Exception as exc:                    # 兜底自身失败也不能挂图
            result = f"工具执行失败：{type(exc).__name__}: {str(exc)[:200]}"
        if tool == "explain_rule" and not str(result).startswith("工具执行失败"):
            full_basis = result
        result = process_result(tool, f"N3.{tool}", result, ctx)
        records.append({
            "round": round_no, "tool": tool, "args": {},
            "thought": "规则兜底（未执行 Agent 推理）",
            "result_summary": result,
            "tool_call_id": f"fallback_{round_no}_{i}",
        })
    return records, full_basis


async def format_summary(
    ctx: dict, llm: LLMClient, material: dict, full_basis: str | None = None,
    degraded: str | None = None,
) -> str:
    """生成结构化预检清单（固定字段 + 一句话建议）。

    结构化字段一律从 material / history 取，不靠模型自由发挥，审核员扫一眼
    就知道哪行有问题。LLM 只负责写一句"建议"，且强制标注仅供参考——
    建议和决定在视觉上分开，选哪条路由仍由唐映秋决定。

    degraded 非空表示本次是规则兜底：首行加数据来源声明，且不再调模型生成
    建议——兜底路径必须能在一个模型都不可用的情况下跑完。
    """
    missing = "、".join(material.get("missing_documents") or ()) or "无"
    if material.get("has_duplicate"):
        duplicate = "是（详见工具轨迹）"
    elif degraded:
        duplicate = "无（仅精确比对，语义查重未执行）"
    else:
        duplicate = "无"
    over = "是" if material.get("over_standard") else "否"
    projects = material.get("projects") or ()
    if len(projects) > 1:
        project = f"{'、'.join(projects)}（联合项目，比例待双方确认）"
    elif projects:
        project = f"{projects[0]}（承担待项目负责人确认）"
    else:
        project = "未指定"

    # 审核屏依据用完整解释（full_basis），不受落库压缩影响。
    rule_basis = full_basis or "无"

    if degraded:
        advice = "模型未参与本次预检，请人工按上述事实判断"
    else:
        advice = (await call_llm(
            ctx, llm, "N3.format_summary", "生成一句话预检建议（仅供参考）",
            messages=[
                {"role": "system", "content": (
                    "你是财务初检助手。用一句话给出预检建议，供财务审核员参考，"
                    "不要下核减/例外/转确认的最终结论，结尾不要替审核员拍板。"
                )},
                {"role": "user", "content": (
                    f"缺件={missing}；重复票据={duplicate}；超标={over}；"
                    f"项目归属={project}；制度依据={rule_basis[:300]}"
                )},
            ],
        )).strip()
        advice = f"{advice}（仅供参考，选哪条路由由唐映秋决定）"

    lines: list[str] = []
    if degraded:
        lines.append(f"数据来源：规则兜底 · {degraded}")
    lines += [
        f"缺件：{missing}",
        f"重复票据：{duplicate}",
        f"超标：{over}",
        f"项目归属：{project}",
        f"制度依据：{rule_basis}",
        f"建议：{advice}",
        "边界：金额核对完成 ≠ 整单通过",
    ]
    return "\n".join(lines)


async def _run_tool_calls(
    state: ReimbursementState, ctx: dict, rag: RagService, llm: LLMClient,
    calls: list[dict], seen_tools: set[str],
) -> list[tuple[dict, str]]:
    """一轮里的多个 tool_calls 并发执行，结果按模型给出的顺序返回。

    并发只对"彼此不依赖"的调用成立：同一轮里模型选的两个工具互不知情，
    结果都只回流给下一轮决策。串行执行时，两次等模型（explain_rule 的解释、
    check_duplicate 的语义比对）会叠加成两倍延迟，异步之后叠不起来。

    顺序仍然确定：`asyncio.gather` 的返回顺序与传入顺序一致，
    history 与落库轨迹按模型原始顺序排列，可复算性不受影响。
    """
    async def one(call: dict) -> tuple[dict, str]:
        tool, args = call["tool"], call["args"]
        if tool in seen_tools:                 # 重复调用：省轮数，回告已有结果
            return call, "该工具已调用过，结果见上一轮，请据此继续或结束。"
        seen_tools.add(tool)
        try:
            if tool == "explain_rule":
                result = await TOOL_REGISTRY[tool](state, ctx, rag=rag, llm=llm, **args)
            elif tool == "check_duplicate":
                result = await TOOL_REGISTRY[tool](state, ctx, llm=llm, **args)
            else:
                result = await TOOL_REGISTRY[tool](state, ctx, **args)
        except Exception as exc:               # 工具崩了不挂图，降级成 observation
            return call, f"工具执行失败：{type(exc).__name__}: {str(exc)[:200]}"
        # 上下文策略统一流经点：按工具名登记处理器（当前只有 explain_rule 压缩），
        # 工具本身不知道模型最终看到多长。去重分支不走这里，
        # 否则会把“已调用过”的提示覆盖进 rag_trace.basis。
        return call, process_result(tool, f"N3.{tool}", result, ctx)

    return await asyncio.gather(*(one(c) for c in calls))


async def run_agent(
    state: ReimbursementState, rag: RagService, llm: LLMClient
) -> tuple[str, dict]:
    """手写 ReAct 主循环：决策 → 调工具 → 结果回流，最多 max_rounds() 轮。

    工具执行异常不冲垮整张图：降级成一条“工具执行失败”的 observation 回流，
    让模型换工具或收尾；失败记进轨迹，人工卡点可见。
    """
    material = build_material_summary(state)
    ctx: dict = {"llm_calls": [], "rag_trace": [], "tool_trace": []}
    history: list[dict] = []      # 模型上下文与审计轨迹共用（explain_rule 已压缩）
    full_basis: str | None = None  # 完整制度解释，只给审核屏摘要
    seen_tools: set[str] = set()
    failed_reason: str | None = None
    last_round = 1
    for round_no in range(1, max_rounds() + 1):
        last_round = round_no
        decision = await llm_decide(ctx, llm, material, history)
        if decision["action"] == "FAILED":
            # 记一条非工具轨迹：落库后审计能看到"决策在哪一轮失败、错误是什么"，
            # _decide_messages 会跳过这类记录（不在 TOOL_REGISTRY 里）。
            failed_reason = str(decision.get("reason") or "")
            history.append({
                "round": round_no, "tool": "DECISION_FAILED", "args": {},
                "thought": "决策请求失败，转规则兜底",
                "result_summary": failed_reason,
            })
            break
        if decision["action"] == "FINISH":
            history.append({
                "round": round_no, "tool": "FINISH", "args": {},
                "thought": decision.get("thought", ""),
            })
            break

        pairs = await _run_tool_calls(state, ctx, rag, llm, decision["calls"], seen_tools)
        for call, result in pairs:
            if call["tool"] == "explain_rule" and not result.startswith("工具执行失败"):
                full_basis = result             # 完整版只给审核屏摘要
            history.append({
                "round": round_no, "tool": call["tool"], "args": call["args"],
                "thought": decision.get("thought", ""), "result_summary": result,
                "tool_call_id": call["tool_call_id"],
            })
    # 兜底触发条件：模型决策失败，或整轮下来一个工具都没调。
    # 后者虽然模型"正常返回"了，但摘要里没有任何工具证据支撑，同样属于无声降级。
    degraded: str | None = None
    if failed_reason or not seen_tools:
        extra, fb = await fallback_checks(state, ctx, rag, last_round, skip=seen_tools)
        history.extend(extra)
        full_basis = full_basis or fb
        reason = f"模型决策不可用（{failed_reason}）" if failed_reason else "模型未调用任何工具"
        done = f"已按规则补查 {len(extra)} 项" if extra else "无待补查项"
        degraded = f"{reason}；{done}，AI 建议未生成"
    ctx["tool_trace"] = history
    return await format_summary(ctx, llm, material, full_basis, degraded=degraded), ctx


async def n3_compute(state: ReimbursementState, rag: RagService, llm: LLMClient) -> dict:
    """N3a 计算节点：跑 Agent 收集证据，不 interrupt。

    拆出 interrupt 的目的：LangGraph resume 只重放含 interrupt 的节点。
    本节点无 interrupt，人工确认时不会重跑，避免重复调模型和工具。
    """
    summary, ctx = await run_agent(state, rag, llm)
    return {
        "ai_precheck_summary": summary,
        "tool_trace": history_records(ctx),
        "rag_trace": ctx["rag_trace"],
        "llm_calls": ctx["llm_calls"],
    }


def _parse_adjust(
    fields: dict, state: ReimbursementState, action: str
) -> int | None:
    """校验人工填的核减额（分）：必须是 0 < adjust <= 申报金额 的整数。

    只在 action=adjust 时生效；没填、填错、超出申报金额一律返回 None，
    由 N5 在摘要里显式标注“核减金额未填，按原报核定”——不静默当成 0，
    否则核减又退回成一个没有金额的标签。
    """
    if action != "adjust":
        return None
    try:
        val = int(fields.get("adjust_cents") or 0)
    except (TypeError, ValueError):
        return None
    amount = int(state.get("amount_cents", 0) or 0)
    return val if 0 < val <= amount else None


async def n3_confirm(state: ReimbursementState) -> dict:
    """N3b 人工卡点：只 interrupt，摘要从 state 读（即人看到的那份）。

    resume 重放本节点时，summary 仍取 state 中第一遍写入的值，
    保证“人看到的摘要”与“写入 state 的摘要”是同一份。
    """
    summary = state.get("ai_precheck_summary", "")
    # 审核屏载荷只放审核员要判断的内容：结构化摘要。
    # tool_trace / rag_trace / llm_calls 等技术留痕不进审核屏，
    # 由 decision_service 落库时从 state 补齐，保证审计链完整。
    d = interrupt(ask(
        "N3", "precheck", "财务审核员", "缺件退回 / 超标核减或例外 / 承担不清转确认？",
        # 岗位必须是角色名而不是人名：`current_pending_role` 会被拿去和
        # 请求身份的角色做相等比较，写「唐映秋」时财务审核员的待办箱永远空着。
        # 承办人放 payload，界面照样能显示"这件事归谁办"。
        {"ai_precheck_summary": summary, "承办人": "唐映秋"},
    ))
    action = str(d["action"])
    # 核减额是人工输入，必须在这里取：compute 节点跑的时候人还没表态。
    # 写进 state 后，N5 用它算核定金额，N6 用核定后金额判断审批权限。
    adjust = _parse_adjust(d.get("fields") or {}, state, action)
    return {
        "precheck_decision": action,
        "adjust_cents": adjust,
        "finance_review_passed": action in ("pass", "adjust"),
        "status": "核定",
        "trace": ["N3 财务初检(单Agent节点/手写ReAct)"],
    }


def history_records(ctx: dict) -> list[dict]:
    """从 ctx.tool_trace 取轨迹（工具内部不写，统一由循环追加）。"""
    return list(ctx.get("tool_trace", []))
