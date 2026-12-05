# -*- coding: utf-8 -*-
"""差旅报销 LangGraph 编排：8 节点父图 + N3 单 Agent 节点 + 人工 interrupt + LLM 调用点。

严格对应七环节、四个确认、C001 两次留痕、C003 金额边界、C007 批次错位。

父图节点类型：
  N1 出差申请 / N2 员工提交 / N4 项目确认 / N6 正式批准 / N7 批次判断 / N8 付款归档
      —— 工具节点（规则、固定文案、映射表、时间比较、字段比对，不调 LLM）
  N3 财务初检 —— 单 Agent 节点，内部"LLM 决策 + 工具调用"循环（上限 4 轮），
      工具轨迹写入 tool_trace 可审计；汇总 ai_precheck_summary 后 interrupt 等唐映秋。
  N5 财务审核 —— 模型节点，五步固定：取预算→取费用→取项目意见→取未决事项→组织文本，
      第 5 步调一次 LLM；边界句由代码强制拼入。

N3 工具集：check_missing / check_duplicate / explain_rule / check_project / format_summary。
决策 LLM 只选工具、传参、判断 FINISH；不做核减/例外/转确认决定（那是唐映秋 interrupt）。

RAG 落点（只两处，工具不是节点，不参与路由、不替人决定）：
  1. N3 单 Agent 的 explain_rule 工具内部：RAG 检索制度条款 → llm_explain 生成带 basis 的
     解释；检索不到标"规则未覆盖，需唐映秋判断"不编造；解释只进 ai_precheck_summary。
  2. N5 五步第 4 步"取未决事项"后：对每个缺口调 retrieve_pending_rule，条款附在
     pending_issues.gap_basis；只解释依据，不决定缺口是否阻塞。
  其余位置（check_missing / check_duplicate / format_summary / N1/N2/N4/N6/N7/N8）
  用规则、映射表、语义相似度、固定文案、时间比较、字段比对，不加 RAG。

执行模型：父图节点是生成器，yield Interrupt 挂起、send(HumanDecision) 恢复。
LLM 调用用 call_llm 记录到 state.llm_calls，仅标记位置，返回 mock 文本。
RAG 检索用 rag_retrieve 记录到 state.rag_trace（只读审计轨迹，不参与路由）。
本地演示，不写真实系统、不发银行指令、无鉴权。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, time
from types import GeneratorType
from typing import Callable, Generator


# ---------------------------------------------------------------------------
# State 字段（按规格四、五节，逐字段分开，不设万能 status）
# ---------------------------------------------------------------------------
@dataclass
class GraphState:
    # N1
    trip_approved: bool = False
    # N2
    submitted_materials: tuple[str, ...] = ()
    tentative_project: str | None = None
    projects: tuple[str, ...] = ("P101",)
    # N3（单 Agent 节点输入/输出）
    missing_documents: tuple[str, ...] = ()
    has_duplicate: bool = False
    over_standard: bool = False
    free_text_note: str = ""
    ai_precheck_summary: str = ""          # 只读
    tool_trace: list[dict] = field(default_factory=list)  # N3 工具轨迹，只读
    precheck_decision: str = ""            # pass / return / adjust（唐映秋）
    # N4
    project_confirmed: bool = False
    project_allocation: dict[str, str] = field(default_factory=dict)
    # N5
    amount_cents: int = 0
    ai_review_summary: str = ""            # 只读
    finance_review_passed: bool = False    # 仅"金额核对完成"
    calculated_cents: int | None = None    # C003 = 433000
    has_blocking_issue: bool = False
    pending_issues: list[dict] = field(default_factory=list)  # 未决事项 + gap_basis（RAG 条款依据）
    # N6
    approved_amount_cents: int | None = None   # C003 在 N5 后仍为 None
    department_approved: bool = False
    additional_approved: bool = False
    approval_timestamp: datetime | None = None
    # N7
    payment_batch_eligible: bool = False
    batch_send_time: datetime | None = None
    # N8
    payment_initiated: bool = False
    payment_receipt: str = ""
    # 通用
    current_pending_role: str = ""
    llm_calls: list[str] = field(default_factory=list)
    rag_trace: list[dict] = field(default_factory=list)  # RAG 检索轨迹（只读，不参与路由）
    trace: list[str] = field(default_factory=list)
    interrupts: list[dict] = field(default_factory=list)
    decisions: dict[str, str] = field(default_factory=dict)


@dataclass
class Interrupt:
    node: str
    kind: str
    role: str
    question: str
    payload: dict

    def show(self) -> str:
        return f"[{self.node}/{self.kind}] 等 {self.role}：{self.question}"


@dataclass
class HumanDecision:
    action: str
    fields: dict = field(default_factory=dict)
    note: str = ""


NodeFn = Callable[[GraphState], Generator[Interrupt, HumanDecision, str]]


def call_llm(state: GraphState, location: str, purpose: str) -> str:
    """LLM 调用点标记：记录到 state.llm_calls，返回 mock 文本。"""
    state.llm_calls.append(f"{location}: {purpose}")
    return f"[mock-llm@{location}] {purpose}"


# ---------------------------------------------------------------------------
# RAG：制度规则知识库（只放制度规则类文档，不放历史单据/个人信息/银行指令）
#   落地两处：N3.explain_rule 工具内部、N5.retrieve_pending_rule。
#   检索流程是简化 mock（build_query → rag_retrieve → expand ≤2 轮 → llm_explain），
#   具体检索/重排/切分后续再优化。
# ---------------------------------------------------------------------------
RULE_KB: dict[str, str] = {
    # 境内差旅报销管理办法（住宿/交通/伙食标准）
    "住宿标准": "《境内差旅报销管理办法》第X条：住宿按职级限额，超标部分原则上不予报销。",
    "交通标准": "《境内差旅报销管理办法》第Y条：市内交通凭票实报实销。",
    "伙食标准": "《境内差旅报销管理办法》第Z条：伙食补助按出差自然日计发，标准80元/天。",
    # 例外审批条件与权限（C005）
    "例外审批": "《例外审批条件与权限》C005：超标可申请例外，需说明理由并经有权负责人批准；否则按标准核减。",
    # 未决事项处理规则
    "项目承担不清": "《未决事项处理规则》：项目承担不清须由项目负责人确认，员工与财务不得自定比例。",
    "预算不足": "《未决事项处理规则》：预算不足须标处理人与缺口，送批前处理。",
    "材料缺失": "《未决事项处理规则》：材料缺失退回补齐，不进入正式审批。",
    # 付款批次规则（只用于解释"为什么排下一批"，判断仍用规则）
    "付款批次": "《付款批次规则》：每周二/周五15:00发起、13:00截止；错过截单排下一批。",
}


def build_query(situation: str) -> str:
    """把情形映射成检索词；具体 query 构造后续优化。"""
    mapping = {
        "over_standard": ("住宿标准", "例外审批", "伙食标准"),
        "pending_project": ("项目承担不清", "预算不足"),
        "payment_batch": ("付款批次",),
    }
    return "、".join(mapping.get(situation, tuple(RULE_KB))) if situation in mapping else situation


def rag_retrieve(query: str, state: GraphState, location: str) -> list[tuple[str, str]]:
    """RAG 检索：命中制度条款返回 [(条款号, 文本)]；轨迹记入 state.rag_trace（只读）。"""
    hits = [(k, v) for k, v in RULE_KB.items() if k in query or any(k in q for q in query.split("、"))]
    state.rag_trace.append({"location": location, "query": query, "hit_basis": [k for k, _ in hits]})
    return hits


def expand_query(query: str) -> str:
    """未命中时的查询扩展（简化 mock）：补上制度类通用词，后续优化。"""
    return query + "、例外审批、住宿标准、项目承担不清"


def llm_explain(hits: list[tuple[str, str]], situation: str, state: GraphState) -> str:
    """基于检索条款生成解释；检索不到标"规则未覆盖，需唐映秋判断"，不编造。"""
    if not hits:
        return "规则未覆盖，需唐映秋判断"
    call_llm(state, "N3.explain_rule.llm_explain", "基于制度条款生成可选路径及后果")
    basis = "；".join(f"{k}（{v.split('：')[0]}）" for k, v in hits)
    return f"可选路径及后果（依据：{basis}）；选哪条由唐映秋决定"


def retrieve_pending_rule(gap: str, state: GraphState) -> str:
    """N5 用：检索缺口对应的制度条款，附在 pending_issues.gap_basis；只解释依据。"""
    query = build_query(gap)
    hits = rag_retrieve(query, state, "N5.retrieve_pending_rule")
    rounds = 0
    while not hits and rounds < 2:  # 未命中 expand 重试 ≤2 轮
        rounds += 1
        hits = rag_retrieve(expand_query(query), state, f"N5.retrieve_pending_rule.expand{rounds}")
    return "；".join(f"{k}: {v}" for k, v in hits) or "规则未覆盖，需唐映秋判断"


# ---------------------------------------------------------------------------
# N3 单 Agent 节点（不拆子图）
#   输入 material_summary → for round in range(MAX_ROUNDS):
#       决策 LLM 选工具/传参/FINISH → 执行工具 → 写入 history → 更新上下文
#   → format_summary 汇总（边界句代码强制拼入）→ interrupt 等唐映秋
# ---------------------------------------------------------------------------
MAX_ROUNDS = 4  # 规格：3—4 轮上限


def build_material_summary(state: GraphState) -> dict:
    """从父图状态裁剪出 N3 的 Agent 输入。"""
    return {
        "submitted_materials": state.submitted_materials,
        "tentative_project": state.tentative_project,
        "missing_documents": state.missing_documents,
        "has_duplicate": state.has_duplicate,
        "over_standard": state.over_standard,
        "free_text_note": state.free_text_note,
        "projects": state.projects,
    }


def build_plan(material: dict) -> list[str]:
    """mock 规则表：按 material 特征给出应调用的工具序列；真实版由决策 LLM 产出。"""
    plan = ["check_missing"]
    if material["has_duplicate"] or "重复" in material["free_text_note"]:
        plan.append("check_duplicate")
    if material["over_standard"] or "标准" in material["free_text_note"] or "例外" in material["free_text_note"]:
        plan.append("explain_rule")
    if len(material["projects"]) > 1:
        plan.append("check_project")
    return plan


def llm_decide(state: GraphState, material: dict, history: list[dict]) -> dict:
    """决策 LLM：每轮决定调哪个工具、传什么参数、或 FINISH。

    state 仅用于登记 llm_calls；决策依据只有裁剪后的 material 与 history。
    输出里没有 pass/return/adjust —— 核减/例外/转确认由唐映秋 interrupt 决定。
    """
    call_llm(state, "N3.decide", "选工具/传参数/判断FINISH")
    done = {h["tool"] for h in history}
    for tool in build_plan(material):
        if tool not in done:
            return {"action": "CALL", "tool": tool, "args": {}}
    return {"action": "FINISH"}


def tool_check_missing(state: GraphState, **kwargs) -> str:
    """规则函数：映射表 + diff + 模板，返回缺失项；不调 LLM。"""
    items = "、".join(state.missing_documents) or "材料齐全"
    return f"缺件检查（规则）：{items}"


def tool_check_duplicate(state: GraphState, **kwargs) -> str:
    """精确比对用规则；无精确命中或需语义确认时调一次 LLM（C004）。"""
    precise = "精确比对：命中重复票据" if state.has_duplicate else "精确比对：无重复"
    if state.has_duplicate or state.free_text_note:
        semantic = call_llm(state, "N3.check_duplicate", "语义相似度比对（C004）")
        return f"{precise}；{semantic}"
    return precise


def tool_explain_rule(state: GraphState, **kwargs) -> str:
    """explain_rule 工具内部接 RAG：build_query → rag_retrieve → 未命中 expand ≤2 轮
    → llm_explain（带 basis）。检索不到标"规则未覆盖，需唐映秋判断"不编造。"""
    situation = "over_standard" if state.over_standard else state.free_text_note or "over_standard"
    query = build_query(situation)
    hits = rag_retrieve(query, state, "N3.explain_rule.rag_retrieve")
    rounds = 0
    while not hits and rounds < 2:  # 未命中 expand 重试 ≤2 轮
        rounds += 1
        hits = rag_retrieve(expand_query(query), state, f"N3.explain_rule.expand{rounds}")
    return llm_explain(hits, situation, state)


def tool_check_project(state: GraphState, **kwargs) -> str:
    """规则函数：整理项目归属；联合项目提示需双方；不调 LLM。"""
    if len(state.projects) > 1:
        return f"项目归属（规则）：联合项目 {state.projects} 需双方确认；员工和财务不能自定比例"
    return f"项目归属（规则）：{state.projects[0]} 承担待项目负责人确认"


def tool_format_summary(state: GraphState, history: list[dict], material: dict) -> str:
    """汇总历史；边界句由代码强制拼入；可选一次生成 LLM。"""
    text = call_llm(state, "N3.format_summary", "汇总工具轨迹（边界句代码强制拼入）")
    return f"{text}；边界：金额核对完成 ≠ 整单通过；共 {len(history)} 步工具轨迹"


TOOL_REGISTRY: dict[str, Callable[..., str]] = {
    "check_missing": tool_check_missing,
    "check_duplicate": tool_check_duplicate,
    "explain_rule": tool_explain_rule,
    "check_project": tool_check_project,
}


def n3_agent(state: GraphState) -> str:
    """N3 单 Agent 主循环：LLM 决策 + 工具调用，轨迹逐轮写入 state.tool_trace。"""
    material = build_material_summary(state)
    history: list[dict] = []
    state.tool_trace = []
    for round_no in range(1, MAX_ROUNDS + 1):
        decision = llm_decide(state, material, history)
        if decision["action"] == "FINISH":
            state.tool_trace.append({"round": round_no, "tool": "FINISH", "args": {}})
            break
        tool = decision["tool"]
        result = TOOL_REGISTRY[tool](state, **decision["args"])
        record = {
            "round": round_no,
            "tool": tool,
            "args": decision["args"],
            "result_summary": result,
        }
        history.append(record)
        state.tool_trace.append(record)
    return tool_format_summary(state, history, material)


# ---------------------------------------------------------------------------
# 付款批次纯规则
# ---------------------------------------------------------------------------
def batch_eligible(ts: datetime | None) -> bool:
    if ts is None:
        return False
    return ts.weekday() in (1, 4) and ts.time() <= time(13, 0)  # 周二/周五 13:00 截单


def next_batch(ts: datetime | None) -> datetime | None:
    """批准时间赶上的最近一批发起时刻；过了 13:00 截单则排下一批。"""
    if ts is None:
        return None
    from datetime import timedelta
    day = ts.date()
    for offset in range(14):
        candidate = day + timedelta(days=offset)
        if candidate.weekday() in (1, 4) and candidate >= day:
            cutoff = datetime.combine(candidate, time(13, 0))
            if ts <= cutoff:
                return datetime.combine(candidate, time(15, 0))
    return None


# ---------------------------------------------------------------------------
# 父图节点
# ---------------------------------------------------------------------------
def n1(state: GraphState):
    """N1 出差申请：工具节点，固定文案 + 字段校验，部门负责人决定。"""
    state.trace.append("N1 出差申请(工具节点)")
    state.current_pending_role = "部门负责人"
    d = yield Interrupt(
        "N1", "trip_approval", "部门负责人", "这次行程及预计支出是否获准？",
        {"固定文案": "联合任务可注明承担待确认", "节点类型": "工具节点，不调LLM"},
    )
    state.trip_approved = d.action == "approved"
    state.decisions["N1.trip"] = d.note or d.action
    return "approved" if state.trip_approved else "rejected"


def n2(state: GraphState):
    """N2 员工提交：工具节点，费用类型→附件映射表，员工决定提交哪些材料。"""
    state.trace.append("N2 员工提交(工具节点)")
    state.current_pending_role = "员工"
    d = yield Interrupt(
        "N2", "submit", "员工", "提交哪些材料？临时项目不能当最终归属",
        {"费用类型→附件映射": {"交通": "票据", "住宿": "住宿明细", "伙食": "供餐声明"},
         "固定文案": "临时填写项目不能当最终归属", "节点类型": "工具节点，不调LLM"},
    )
    state.submitted_materials = tuple(d.fields.get("materials", ("费用明细", "票据", "住宿明细", "工作确认", "供餐声明")))
    state.tentative_project = d.fields.get("tentative_project")
    state.decisions["N2.submit"] = d.note or d.action
    return "submitted"


def n3(state: GraphState):
    """N3 财务初检：单 Agent 节点，内部 LLM 决策 + 工具循环；唐映秋 interrupt 决定。"""
    state.trace.append("N3 财务初检(单Agent节点)")
    state.ai_precheck_summary = n3_agent(state)
    state.current_pending_role = "唐映秋"
    d = yield Interrupt(
        "N3", "precheck", "唐映秋", "缺件退回 / 超标核减或例外 / 承担不清转确认？",
        {"ai_precheck_summary": state.ai_precheck_summary,
         "tool_trace": state.tool_trace,
         "只读字段": ["ai_precheck_summary", "tool_trace"],
         "节点类型": "单Agent：LLM选工具，不替唐映秋做决定"},
    )
    state.precheck_decision = d.action
    state.finance_review_passed = d.action in ("pass", "adjust")  # 初检层；N5 会覆盖为金额核对口径
    state.decisions["N3.precheck"] = d.note or d.action
    return d.action  # pass / return / adjust


def n4(state: GraphState):
    """N4 项目确认：工具节点，逐个项目负责人 interrupt；联合项目需双方。"""
    state.trace.append("N4 项目确认(工具节点)")
    for project in state.projects:
        if project in state.project_allocation:
            continue
        state.current_pending_role = f"项目负责人({project})"
        d = yield Interrupt(
            "N4", "project_confirm", f"项目负责人({project})",
            f"哪些费用记入 {project}？金额/比例/意见？",
            {"规则": "联合项目需双方确认；员工和财务不能自定比例", "节点类型": "工具节点，不调LLM"},
        )
        if d.action == "confirm":
            state.project_allocation[project] = d.note or "确认承担"
            state.decisions[f"N4.project.{project}"] = d.note or d.action
        else:
            state.decisions[f"N4.project.{project}"] = "pending（决定未形成）"
    state.project_confirmed = all(p in state.project_allocation for p in state.projects)
    if state.project_confirmed:
        return "confirmed"
    if state.project_allocation:
        # 部分项目已确认：财务可先核金额（承担未清仍不能送批），C003 走这条
        return "partial"
    return "pending"


def n4w(state: GraphState):
    """N4W 等待项目负责人确认（决定未形成，非退回）。"""
    state.trace.append("N4W 等待项目负责人")
    state.current_pending_role = "项目负责人（承担待确认）"
    return "wait_end"


def n5(state: GraphState):
    """N5 财务审核：模型节点，五步固定，第 5 步调 LLM；唐映秋 interrupt。

    五步：①取预算 ②取费用 ③取项目意见 ④取未决事项 ⑤组织文本。
    ①②⑤ 是结构化查询/文本组织，③ 是结构化查询 —— 都不用 RAG。
    ④ 之后对每个缺口调 retrieve_pending_rule（RAG 可选增强），条款附在 gap_basis；
    RAG 只解释缺口依据，不决定缺口是否阻塞。
    """
    state.trace.append("N5 财务审核(模型节点)")
    step1 = "取预算（结构化查询）"
    step2 = "取费用（结构化查询）"
    step3 = "取项目意见（结构化查询）"

    # ④ 取未决事项：项目承担未形成是缺口（C003）；对每个缺口附 RAG 制度依据
    gaps = [p for p in state.projects if p not in state.project_allocation]
    state.pending_issues = []
    for gap in gaps:
        gap_rule = retrieve_pending_rule("项目承担不清", state)
        state.pending_issues.append({
            "gap": f"{gap} 承担未确认",
            "handler": f"项目负责人({gap})",
            "gap_basis": gap_rule,   # RAG 只写入依据，不参与阻塞判断
        })
    step4 = f"取未决事项（{len(state.pending_issues)} 项，附制度依据）"

    step5 = call_llm(state, "N5.finance_review", "第5步组织可读文本（边界句代码强制拼入）")
    state.ai_review_summary = (
        f"{step1}→{step2}→{step3}→{step4}→{step5}；"
        "边界：金额核对完成 ≠ 整单通过"
    )
    state.calculated_cents = state.amount_cents          # C003 = 433000
    state.current_pending_role = "唐映秋"
    d = yield Interrupt(
        "N5", "finance_review", "唐映秋",
        "金额核对完成？未决事项处理人和缺口是否明确？",
        {"ai_review_summary": state.ai_review_summary, "只读字段": ["ai_review_summary"],
         "pending_issues": state.pending_issues,
         "calculated_cents": state.calculated_cents, "approved_amount_cents": state.approved_amount_cents},
    )
    state.finance_review_passed = d.action in ("pass", "ready")  # 权威口径：仅金额核对完成
    state.decisions["N5.review"] = d.note or d.action
    # C003：项目承担未形成 → 未决事项未清，不能送正式批准（阻塞用规则，不看 RAG）
    state.has_blocking_issue = (not state.project_confirmed) or d.action == "blocked"
    return "blocked" if state.has_blocking_issue else "ready"


def n5p(state: GraphState):
    """N5P 标未决事项处理人，不能送正式批准。"""
    state.trace.append("N5P 标未决事项处理人")
    state.current_pending_role = "项目负责人（承担待确认）" if not state.project_confirmed else "唐映秋（未决）"
    return "wait_end"


def n6(state: GraphState):
    """N6 正式批准：工具节点，规则判 >5000 追加；部门负责人 interrupt，>5000 顾明岚追加。"""
    state.trace.append("N6 正式批准(工具节点)")
    state.current_pending_role = "部门负责人"
    d = yield Interrupt(
        "N6", "dept_approve", "部门负责人", "当前版本和金额是否获准？",
        {"规则": ">5000 追加；代理须先有效授权", "calculated_cents": state.calculated_cents,
         "节点类型": "工具节点，规则判断追加，不调LLM"},
    )
    if d.action != "approved":
        state.decisions["N6.dept"] = d.note or d.action
        return "rejected"
    state.department_approved = True
    state.approved_amount_cents = state.calculated_cents
    state.approval_timestamp = d.fields.get("at") or state.approval_timestamp
    state.decisions["N6.dept"] = d.note or d.action

    if state.approved_amount_cents and state.approved_amount_cents > 500_000:
        state.current_pending_role = "顾明岚"
        d2 = yield Interrupt(
            "N6", "additional_approve", "财务负责人 顾明岚", "是否追加批准？",
            {"规则": ">5000 由财务负责人追加；批准权来自组织授权"},
        )
        state.decisions["N6.additional"] = d2.note or d2.action
        if d2.action != "approved":
            return "rejected_additional"
        state.additional_approved = True
    return "approved"


def n6w(state: GraphState):
    """N6W 退回补授权或重新确认。"""
    state.trace.append("N6W 退回补授权")
    state.current_pending_role = "部门负责人（补授权）"
    return "wait_end"


def n7(state: GraphState):
    """N7 批次判断：工具节点，纯规则，无人工卡点。"""
    state.trace.append("N7 批次判断(工具节点)")
    state.payment_batch_eligible = batch_eligible(state.approval_timestamp)
    state.batch_send_time = next_batch(state.approval_timestamp) if state.payment_batch_eligible else None
    return "eligible" if state.payment_batch_eligible else "missed"


def n7_missed(state: GraphState):
    """N7 missed：C007 位置，排下一批，不进 N8 的 interrupt。"""
    state.trace.append("N7 missed 排下一批（C007）")
    state.current_pending_role = "无（排下一批）"
    return "end_missed"


def n8(state: GraphState):
    """N8 付款归档：工具节点，字段比对，叶书决定发起与回执。"""
    state.trace.append("N8 付款归档(工具节点)")
    state.current_pending_role = "出纳 叶书"
    d = yield Interrupt(
        "N8", "payment", "出纳 叶书", "是否发起付款、是否取得成功回执？",
        {"核对项": ["有效批准", "收款人", "版本"], "节点类型": "工具节点，字段比对，最小版不调LLM"},
    )
    state.payment_initiated = d.action == "paid"
    state.payment_receipt = d.fields.get("receipt", "")
    state.decisions["N8.payment"] = d.note or d.action
    return "paid" if state.payment_initiated else "paused"


NODES: dict[str, NodeFn] = {
    "N1": n1, "N2": n2, "N3": n3, "N4": n4, "N4W": n4w,
    "N5": n5, "N5P": n5p, "N6": n6, "N6W": n6w,
    "N7": n7, "N7_MISSED": n7_missed, "N8": n8,
}

# 普通边 + 条件边：路由只看人工决策字段与纯规则字段，不看 ai_* 与 tool_trace
ROUTES: dict[tuple[str, str], str] = {
    ("START", "entry"): "N1",
    ("N1", "approved"): "N2",
    ("N1", "rejected"): "END",
    ("N2", "submitted"): "N3",
    ("N3", "pass"): "N4",
    ("N3", "adjust"): "N4",
    ("N3", "return"): "N2",                 # 补件循环
    ("N4", "confirmed"): "N5",
    ("N4", "partial"): "N5",                # 部分确认：先核金额，N5 标未决后停在 N5P
    ("N4", "pending"): "N4W",
    ("N4W", "wait_end"): "END",
    ("N5", "ready"): "N6",
    ("N5", "blocked"): "N5P",
    ("N5P", "wait_end"): "END",
    ("N6", "approved"): "N7",
    ("N6", "rejected"): "N6W",
    ("N6", "rejected_additional"): "END",
    ("N6W", "wait_end"): "END",
    ("N7", "eligible"): "N8",
    ("N7", "missed"): "N7_MISSED",
    ("N7_MISSED", "end_missed"): "END",
    ("N8", "paid"): "END",
    ("N8", "paused"): "END",
}


# ---------------------------------------------------------------------------
# 编排器：驱动节点与路由，遇 interrupt 暂停，注入决定后恢复
# ---------------------------------------------------------------------------
class Orchestrator:
    def __init__(self, state: GraphState):
        self.state = state
        self.current = "START"
        self.gen: Generator | None = None
        self.last_decision: HumanDecision | None = None
        self.finished = False
        state.trace.append("START")

    def _route(self, hint: str) -> None:
        key = (self.current, hint)
        if key not in ROUTES:
            raise RuntimeError(f"未定义的边：{key}")
        nxt = ROUTES[key]
        self.state.trace.append(f"{self.current}[{hint}]→{nxt}")
        self.current = nxt

    def _run_node(self) -> Interrupt | None:
        if self.gen is None:
            result = NODES[self.current](self.state)
            if not isinstance(result, GeneratorType):
                # 无 yield 的节点（等待/纯规则）直接返回转移提示
                self._route(result)
                return None
            self.gen = result
            iterator, first = self.gen, True
        else:
            iterator, first = self.gen, False
        try:
            intr = next(iterator) if first else iterator.send(self.last_decision)
            self.state.interrupts.append({
                "node": intr.node, "kind": intr.kind, "role": intr.role, "question": intr.question,
            })
            self.last_decision = None
            return intr
        except StopIteration as stop:
            self.gen = None
            self._route(stop.value)
            return None

    def advance(self) -> Interrupt | None:
        while True:
            if self.finished or self.current == "END":
                self.finished = True
                return None
            if self.current == "START":
                self._route("entry")
                continue
            intr = self._run_node()
            if intr is not None:
                return intr

    def resume(self, decision: HumanDecision) -> Interrupt | None:
        self.last_decision = decision
        return self.advance()

    def run(self, provider: Callable[[Interrupt], HumanDecision]) -> GraphState:
        intr = self.advance()
        while intr is not None:
            intr = self.resume(provider(intr))
        return self.state


# ---------------------------------------------------------------------------
# 演示
# ---------------------------------------------------------------------------
def T(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 9, day, hour, minute)


class Script:
    def __init__(self, script: dict[tuple[str, str], list[HumanDecision]]):
        self.q = {k: deque(v) for k, v in script.items()}

    def __call__(self, intr: Interrupt) -> HumanDecision:
        key = (intr.node, intr.kind)
        if key not in self.q or not self.q[key]:
            raise RuntimeError(f"缺少人工决定脚本：{key} / {intr.role}")
        return self.q[key].popleft()


def run_case(name: str, amount: int, projects: tuple[str, ...], script: dict,
             **state_kwargs) -> GraphState:
    state = GraphState(projects=projects, amount_cents=amount, **state_kwargs)
    orch = Orchestrator(state)
    orch.run(Script(script))
    at = state.approval_timestamp.strftime("%m-%d %H:%M") if state.approval_timestamp else "无"
    print(f"{name}: {' '.join(state.trace)}")
    print(f"    待谁={state.current_pending_role}  calculated={state.calculated_cents}  "
          f"approved={state.approved_amount_cents}  批准时间={at}  批次={state.payment_batch_eligible}  "
          f"付款={state.payment_initiated}  N3工具轮数={len(state.tool_trace)}")
    return state


BASE = {
    ("N1", "trip_approval"): [HumanDecision("approved", note="行程获准")],
    ("N2", "submit"): [HumanDecision("submitted", note="材料齐")],
    ("N3", "precheck"): [HumanDecision("pass", note="初检通过")],
}


def main() -> None:
    # C001：全链路正常；N4 项目确认与 N6 正式批准是两次独立 interrupt（贺衡同一人）
    s = dict(BASE)
    s[("N4", "project_confirm")] = [HumanDecision("confirm", note="560元记入P101")]
    s[("N5", "finance_review")] = [HumanDecision("pass", note="金额核对完成")]
    s[("N6", "dept_approve")] = [HumanDecision("approved", {"at": T(11, 10)}, "部门批准")]
    s[("N8", "payment")] = [HumanDecision("paid", {"receipt": "R001"}, "支付成功")]
    c001 = run_case("C001", 56000, ("P101",), s)

    # C002：初检 return → N2 补件循环
    s = dict(BASE)
    s[("N2", "submit")] = [HumanDecision("submitted", note="首交"), HumanDecision("submitted", note="补件重交")]
    s[("N3", "precheck")] = [HumanDecision("return", note="缺住宿明细"), HumanDecision("pass", note="复检通过")]
    s[("N4", "project_confirm")] = [HumanDecision("confirm", note="记入P101")]
    s[("N5", "finance_review")] = [HumanDecision("pass", note="金额核对完成")]
    s[("N6", "dept_approve")] = [HumanDecision("approved", {"at": T(11, 10)}, "部门批准")]
    s[("N8", "payment")] = [HumanDecision("paid", {"receipt": "R002"}, "支付成功")]
    c002 = run_case("C002", 190600, ("P101",), s, missing_documents=("住宿明细",))

    # C003：联合项目一方未确认 → N5 金额核对完成但 has_blocking_issue → N5P
    s = dict(BASE)
    s[("N4", "project_confirm")] = [
        HumanDecision("confirm", note="P101承担"),
        HumanDecision("pending", note="傅景未确认P102"),
    ]
    s[("N5", "finance_review")] = [HumanDecision("pass", note="金额核对完成")]
    c003 = run_case("C003", 433000, ("P101", "P102"), s)

    # C004：重复票据 → N3 Agent 内 check_duplicate 调 LLM；return 后补件再走一遍
    s = dict(BASE)
    s[("N2", "submit")] = [HumanDecision("submitted", note="首交"), HumanDecision("submitted", note="换票重交")]
    s[("N3", "precheck")] = [HumanDecision("return", note="重复票据待核实"), HumanDecision("pass", note="核实后通过")]
    s[("N4", "project_confirm")] = [HumanDecision("confirm", note="记入P101")]
    s[("N5", "finance_review")] = [HumanDecision("pass", note="金额核对完成")]
    s[("N6", "dept_approve")] = [HumanDecision("approved", {"at": T(11, 10)}, "部门批准")]
    s[("N8", "payment")] = [HumanDecision("paid", {"receipt": "R004"}, "支付成功")]
    c004 = run_case("C004", 229400, ("P101",), s, has_duplicate=True)

    # C005：超标 → N3 Agent 内 explain_rule 调 LLM；return 后选例外再走一遍
    s = dict(BASE)
    s[("N2", "submit")] = [HumanDecision("submitted", note="首交"), HumanDecision("submitted", note="补例外说明")]
    s[("N3", "precheck")] = [HumanDecision("return", note="标准调整/例外未选"), HumanDecision("adjust", note="按例外核减")]
    s[("N4", "project_confirm")] = [HumanDecision("confirm", note="记入P101")]
    s[("N5", "finance_review")] = [HumanDecision("pass", note="金额核对完成")]
    s[("N6", "dept_approve")] = [HumanDecision("approved", {"at": T(11, 10)}, "部门批准")]
    s[("N8", "payment")] = [HumanDecision("paid", {"receipt": "R005"}, "支付成功")]
    c005 = run_case("C005", 238600, ("P101",), s, over_standard=True)

    # C006：部门负责人无代理 → N6W
    s = dict(BASE)
    s[("N4", "project_confirm")] = [HumanDecision("confirm", note="记入P103")]
    s[("N5", "finance_review")] = [HumanDecision("pass", note="金额核对完成")]
    s[("N6", "dept_approve")] = [HumanDecision("no_proxy", note="负责人外出无代理")]
    c006 = run_case("C006", 326000, ("P103",), s)

    # C007：16:00 批准错过 13:00 截单 → N7 missed，不进 N8
    s = dict(BASE)
    s[("N4", "project_confirm")] = [HumanDecision("confirm", note="记入P103")]
    s[("N5", "finance_review")] = [HumanDecision("pass", note="金额核对完成")]
    s[("N6", "dept_approve")] = [HumanDecision("approved", {"at": T(11, 16)}, "部门批准")]
    c007 = run_case("C007", 98000, ("P103",), s)

    # C010：>5000 追加批准
    s = dict(BASE)
    s[("N4", "project_confirm")] = [HumanDecision("confirm", note="记入P101")]
    s[("N5", "finance_review")] = [HumanDecision("pass", note="金额核对完成")]
    s[("N6", "dept_approve")] = [HumanDecision("approved", {"at": T(11, 10, 10)}, "部门批准")]
    s[("N6", "additional_approve")] = [HumanDecision("approved", note="顾明岚追加")]
    s[("N8", "payment")] = [HumanDecision("paid", {"receipt": "R010"}, "支付成功")]
    c010 = run_case("C010", 845000, ("P101",), s)

    # ---- 边界断言 ----
    # 1. C001 两次留痕：N4.project_confirm 与 N6.dept_approve 是两个独立 interrupt
    kinds = [(i["node"], i["kind"]) for i in c001.interrupts]
    assert ("N4", "project_confirm") in kinds and ("N6", "dept_approve") in kinds
    assert c001.decisions["N4.project.P101"] != c001.decisions["N6.dept"]

    # 2. C003 边界：calculated=433000、approved=None、project_confirmed=False、停 N5P
    assert c003.finance_review_passed and c003.calculated_cents == 433000
    assert c003.approved_amount_cents is None and c003.project_confirmed is False
    assert "N5P" in " ".join(c003.trace) and c003.current_pending_role.startswith("项目负责人")

    # 3. C007 错位：N7 missed → 不进 N8 interrupt
    assert not c007.payment_batch_eligible and c007.current_pending_role == "无（排下一批）"
    assert not any(i["node"] == "N8" for i in c007.interrupts)

    # 4. N3 单 Agent：决策 LLM 每轮调、工具轨迹可审计、轮数不超上限、工具来自注册表
    assert any("N3.decide" in x for x in c001.llm_calls)
    assert any("N3.format_summary" in x for x in c001.llm_calls)
    assert all(r["round"] >= 1 for r in c001.tool_trace)  # 轮次从 1 起
    assert len(c001.tool_trace) <= MAX_ROUNDS
    assert all(r["tool"] == "FINISH" or r["tool"] in TOOL_REGISTRY for r in c001.tool_trace)
    assert all("result_summary" in r for r in c001.tool_trace if r["tool"] != "FINISH")
    assert any(r["tool"] == "FINISH" for r in c001.tool_trace)  # 正常结束有 FINISH

    # 5. LLM 调用点：check_duplicate / explain_rule 有条件调，N5 一处，其余不调
    assert any("N3.check_duplicate" in x for x in c004.llm_calls)
    assert any("N3.explain_rule" in x for x in c005.llm_calls)
    assert not any("N3.check_duplicate" in x for x in c001.llm_calls)
    assert sum("N5.finance_review" in x for x in c001.llm_calls) == 1
    assert all("ai_" not in k[0] and "ai_" not in k[1] for k in ROUTES)  # 路由不看 ai_*

    # 6. LLM 不做人工决定：N3 输出里没有 pass/return/adjust 由 LLM 产生
    assert all(k not in ("pass", "return", "adjust") for k in llm_decide(
        GraphState(), build_material_summary(GraphState()), []))  # 决策只含 action/tool/args

    # 7. RAG 落点：只在 explain_rule（C005）与 N5 未决事项引用两处；其余不检索
    assert any(x["location"].startswith("N3.explain_rule") for x in c005.rag_trace)
    assert any("例外审批" in x["hit_basis"] or "住宿标准" in x["hit_basis"] for x in c005.rag_trace)
    assert c001.rag_trace == []  # 无超标/无缺口 → 不触发 RAG
    assert c004.pending_issues == []  # 重复票据走语义相似度，不查制度库
    # N5 未决事项：C003 的缺口带了 gap_basis（条款依据）
    assert c003.pending_issues and all("gap_basis" in i and i["gap_basis"] for i in c003.pending_issues)
    assert any(x["location"].startswith("N5.retrieve_pending_rule") for x in c003.rag_trace)
    # 路由仍不看 RAG/只读字段
    assert all(not any(t in k[1] for t in ("rag", "ai_", "tool_trace", "gap_basis")) for k in ROUTES)

    print("-" * 72)
    print("8 节点跑通；N3 单 Agent + N5 模型节点 + RAG 两处落点(explain_rule/N5未决) + C001两次留痕 + C003金额边界 + C007批次错位全部通过。")


if __name__ == "__main__":
    main()
