# -*- coding: utf-8 -*-
"""三个域的定义：提示词 + 工具子集 + 终止判据 + 兜底计划。

域不是越多越好。三个域对应三类真实问题，每个域的工具集都是封闭的——
policy 域看不到查单据的工具，它不可能"顺手"查到别人的单。

`enough_evidence` 必须由域自己给：
- policy：检索到条款就算够（没有条款就是真的没有，不能反复查）
- progress：必须拿到单据状态才算够（只查到条款就作答等于猜测单据）
"""

from __future__ import annotations

from app.cs.harness.ports import DomainSpec

POLICY = DomainSpec(
    name="policy",
    system_prompt=(
        "你是公司内部的报销制度助手。用户问制度、标准、口径、能不能报。\n"
        "规则：\n"
        "1. 必须先用 get_policy_clause 检索，再回答，并写明条款号；\n"
        "2. 检索不到就直说『制度里没有找到这条规定』，不要推测，不要说『应该可以』；\n"
        "3. 不承诺审批结果、不承诺到账时间；\n"
        "4. 回答控制在 3 句以内，先说结论，再说依据。"
    ),
    toolset=("get_policy_clause",),
    # 3 轮而不是 2：要给"模型第一轮不查就答、被打回一次"留出余量，
    # 否则纠正一次就把轮数用光，反而只剩兜底。
    max_rounds=3,
    must_call=("get_policy_clause",),
    enough_evidence=lambda state, ev: any(e.get("tool") == "get_policy_clause" for e in ev),
)

PROGRESS = DomainSpec(
    name="progress",
    system_prompt=(
        "你是报销单据的进度助手。用户问『我这单怎么没动静』『为什么少了钱』这类问题。\n"
        "规则：\n"
        "1. 必须先调 get_case_status 拿到真实状态，不许凭上下文猜；\n"
        "2. 如果用户问『卡在哪/是不是不正常』，再调 diagnose_case_blocker；\n"
        "3. 如果用户问金额变少，调 explain_deduction，把申报/核定/批准三个数摆出来；\n"
        "4. 只说查到的事实，并给出今天就能做的下一步；\n"
        "5. **回答控制在 200 字以内、4 句以内**：先说结论，再说下一步。"
        "不写标题、不用 markdown 加粗、不罗列大段清单——员工是在手机上看的；\n"
        "6. 不承诺到账时间，不替审批人表态。"
    ),
    toolset=("get_case_status", "get_case_detail", "explain_deduction", "diagnose_case_blocker"),
    max_rounds=3,
    must_call=("get_case_status",),
    enough_evidence=lambda state, ev: any(
        e.get("tool") in ("get_case_status", "get_case_detail") and e.get("ok") for e in ev
    ),
    fallback_plan=("get_case_status",),
)

SERVICE = DomainSpec(
    name="service",
    system_prompt=(
        "你是工单助手。用户已经同意创建工单，或者正在确认要不要建。\n"
        "规则：\n"
        "1. 建单前必须先复述：要建什么类别的单、与哪张单据相关、坐席会看到什么；\n"
        "2. 只有拿到用户明确确认后才能调 create_ticket；\n"
        "3. 建单后把工单号告诉用户，并说明下一步由谁跟进；\n"
        "4. 同一张单同一类问题不重复建单。"
    ),
    toolset=("create_ticket", "get_case_status"),
    max_rounds=2,
    must_call=(),
    needs_confirm_tools=("create_ticket",),
    enough_evidence=lambda state, ev: any(e.get("ok") for e in ev),
)

DOMAINS: dict[str, DomainSpec] = {d.name: d for d in (POLICY, PROGRESS, SERVICE)}


def get_domain(name: str) -> DomainSpec:
    """未知域一律回落到 policy：它最安全（只查制度、不碰单据、不写库）。"""
    return DOMAINS.get(name) or POLICY
