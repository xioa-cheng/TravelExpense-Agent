# -*- coding: utf-8 -*-
"""N5 财务审核（模型节点）：五步固定，第 5 步调 LLM；唐映秋 interrupt。

①② 预算/费用为演示占位（未接主数据），③ 读 project_allocation 判缺口，
⑤ 用 ①②③④ 的真实结果组织说明。④ 取未决事项后对每个缺口调
retrieve_pending_rule（RAG 落点 2），附 gap_basis；
RAG 只解释依据，不决定缺口是否阻塞。边界句代码强制拼入。

核定金额 = 申报金额 − N3 人工核减额（state["adjust_cents"]）。
N6 的审批权限（>5000 追加）也按核定后金额判断。
"""

from __future__ import annotations

from langgraph.types import interrupt

from app.graph.state import ReimbursementState, ask
from app.graph.tools._common import call_llm
from app.graph.tools._pipeline import process_rag_basis
from app.graph.tools.explain_rule import retrieve_pending_rule
from app.models.schemas import LLMClient, RagService


def _yuan(cents: int) -> str:
    """分 → 元，两位小数。摘要与 prompt 共用，避免两套数字写法。"""
    return f"{cents / 100:.2f}"


async def n5_compute(state: ReimbursementState, rag: RagService, llm: LLMClient) -> dict:
    """N5a 计算节点：五步固定流程（RAG + LLM），不 interrupt。

    拆出 interrupt 的目的同 N3：resume 只重放含 interrupt 的节点，
    本节点无 interrupt，人工确认时不会重跑 RAG 和 LLM。
    """
    ctx: dict = {"llm_calls": [], "rag_trace": []}

    # 金额核定：申报 − 人工核减。adjust_cents 由 N3b 从人的输入写入，
    # 没有核减时是 None；选了 adjust 但没填金额时显式标注，不静默当 0。
    amount = int(state.get("amount_cents", 0) or 0)
    adjust = int(state.get("adjust_cents") or 0)
    calculated = max(amount - adjust, 0)
    adjust_missing = state.get("precheck_decision") == "adjust" and not adjust

    # ③ 取项目意见：已确认的项目在 allocation 里，差集就是承担未确认的缺口。
    projects = state.get("projects", ("P101",))
    allocation = state.get("project_allocation", {})
    gaps = [p for p in projects if p not in allocation]
    issues = []
    for gap in gaps:
        basis = await retrieve_pending_rule(ctx, rag, gap, llm)
        # 轨迹存压缩版（与 N3 同一套策略）；gap_basis 保留完整依据给项目负责人看
        process_rag_basis(basis, "N5.retrieve_pending_rule", ctx)
        issues.append({
            "gap": f"{gap} 承担未确认",
            "handler": f"项目负责人({gap})",
            "gap_basis": basis,   # RAG 只写依据，不参与阻塞判断
        })

    # ⑤ 把真实结果交给模型：金额、超标、缺件、缺口明细都来自 state，
    # 而不是“取预算（结构化查询）”这类流程标题——否则它只能复述标题。
    issue_text = "；".join(f"{i['gap']}→{i['handler']}" for i in issues) or "无"
    facts = (
        f"申报金额 {_yuan(amount)} 元；核定金额 {_yuan(calculated)} 元；"
        f"核减 {_yuan(adjust)} 元" + ("（人工未填核减金额）" if adjust_missing else "") + "；"
        f"财务初检结论 {state.get('precheck_decision') or '未提供'}；"
        f"超标 {'是' if state.get('over_standard') else '否'}；"
        f"缺件 {'、'.join(state.get('missing_documents') or ()) or '无'}；"
        f"未决事项 {len(issues)} 项（{issue_text}）"
    )
    step5 = await call_llm(
        ctx, llm, "N5.finance_review", "第5步组织可读文本（边界句代码强制拼入）",
        messages=[
            {"role": "system", "content": (
                "你是财务审核助手。用一句不超过 40 字的话说明这笔单据的处理状态："
                "金额是否已核对、有几项未决事项（有才写处理人，没有就不要编造处理人）。"
                "不要重复罗列金额数字，不要给出批准/不批准、核减/不核减的结论。"
            )},
            {"role": "user", "content": f"{facts}\n请用一句话说明。"},
        ],
    )
    # 模型常以句号收尾，拼接前去掉，避免出现“。；边界”这种双标点。
    step5 = str(step5).strip().rstrip("。；;.")

    amount_line = (
        f"金额：核定 {_yuan(calculated)} 元（申报 {_yuan(amount)} 元，"
        + ("核减金额未填，按原报核定）" if adjust_missing else f"核减 {_yuan(adjust)} 元）")
    )
    summary = "\n".join([
        amount_line,
        f"未决事项：{len(issues)} 项" + (f"（{issue_text}）" if issues else ""),
        f"说明：{step5}",
        "边界：金额核对完成 ≠ 整单通过",
    ])
    return {
        "ai_review_summary": summary,
        "llm_calls": ctx["llm_calls"],
        "rag_trace": ctx["rag_trace"],
        "pending_issues": issues,
        "calculated_cents": calculated,
    }


async def n5_confirm(state: ReimbursementState) -> dict:
    """N5b 人工卡点：只 interrupt，摘要与未决事项从 state 读（即人看到的那份）。"""
    summary = state.get("ai_review_summary", "")
    issues = state.get("pending_issues", [])
    blocking = not state.get("project_confirmed", False)
    # C003：calculated=433000、approved=null，但 RAG 依据只解释不决定
    # 审核屏只放金额与未决事项；llm_calls / rag_trace 由落库时从 state 补齐
    d = interrupt(ask(
        "N5", "finance_review", "财务审核员",
        "金额核对完成？未决事项处理人和缺口是否明确？",
        {"ai_review_summary": summary,
         "pending_issues": issues,
         "amount_cents": state.get("amount_cents", 0),
         "adjust_cents": state.get("adjust_cents"),
         "calculated_cents": state.get("calculated_cents"),
         "approved_amount_cents": state.get("approved_amount_cents"),
         # 承办人放载荷，岗位字段只留角色名（同 N3，待办箱按角色名筛）
         "承办人": "唐映秋"},
    ))
    passed = d["action"] in ("pass", "ready")
    blocking = blocking or d["action"] == "blocked"
    return {
        "finance_review_passed": passed,
        "has_blocking_issue": blocking,
        "status": "核定" if not blocking else "待项目",
        "current_pending_role": "唐映秋" if not blocking else "项目负责人（承担待确认）",
        "trace": ["N5 财务审核(模型节点)"],
    }
