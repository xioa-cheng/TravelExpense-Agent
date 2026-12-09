# -*- coding: utf-8 -*-
"""模型自选工具：把 function calling 的 tool_calls 规范化成计划任务。

这一段从 Planner 里拆出来单独放，因为它是"模型主判"的安全关口，
必须能脱离图单独测（见 selftest 的选错工具/编单号用例）。

四道闸门，全在模型输出之后、Validator 之前：
1. 工具名必须在 TOOL_SPECS 白名单里（模型能选的 = 代码能执行的）；
2. 参数只能取 schema 声明的键，多余键丢掉；
3. needs_case 工具的 case_no 必须来自【可用单号】——模型编的单号一律作废；
4. 预算按"单"裁：整单不查并把单号记进 gaps，绝不留下半张查过的假象。

注意 required 的语义变了：反转后没有"代码注入的必查项"，
模型选的每一项都标记 required=True —— Observer 据此判断"选了但没执行"，
触发 replan 让模型补查。这个标记是"承诺"，不是"代码替它决定"。
"""

from __future__ import annotations

from app.check.tools import TOOL_SPECS
from app.check.nodes._util import note


def normalize_calls(
    calls: list[dict], case_nos: list[str], budget: dict,
) -> tuple[list[dict], list[str], list[dict]]:
    """模型 tool_calls → (tasks, gaps, trace)。

    `calls` 每项形如 {"name": str, "arguments": dict, "id": str}。
    不合法项不静默丢弃，而是记进 gaps/trace——让"模型选了但没执行"可追溯。
    """
    allowed_cases = set(case_nos or [])
    tasks: list[dict] = []
    gaps: list[str] = []
    trace: list[dict] = []
    seen: set[tuple[str, str]] = set()

    for call in calls or []:
        name = str(call.get("name") or "")
        spec = TOOL_SPECS.get(name)
        if spec is None:
            reason = f"工具 {name} 不在白名单，已跳过"
            gaps.append(reason)
            trace.append(note("planner", "tool_rejected", reason))
            continue

        raw_args = call.get("arguments") or {}
        if not isinstance(raw_args, dict):
            raw_args = {}
        # 只留 schema 声明的参数：模型多塞的键（state/ctx/rag 之类）一概不传进工具
        args = {k: v for k, v in raw_args.items() if k in spec.params}

        if spec.needs_case:
            case_no = str(args.get("case_no") or "")
            if case_no not in allowed_cases:
                # 这是防"模型编单号"的硬闸门：代码只认原话正则抽出的单号。
                # 越权/不存在的单号同样在这里被挡掉，不给探测接口。
                reason = f"单号 {case_no or '(空)'} 不在本轮可查范围，已跳过"
                gaps.append(reason)
                trace.append(note("planner", "case_rejected", reason))
                continue
            args["case_no"] = case_no
        else:
            # search_policy 不需要单号；模型硬塞的 case_no 不该影响检索
            args.pop("case_no", None)
            if not args.get("query"):
                reason = f"{name} 缺参数 query，已跳过"
                gaps.append(reason)
                trace.append(note("planner", "arg_rejected", reason))
                continue

        key = (name, repr(sorted(args.items())))
        if key in seen:
            trace.append(note("planner", "deduped", f"{name} 重复调用，已合并"))
            continue
        seen.add(key)

        task_no = len(tasks)
        tasks.append({
            "task_id": f"{name}:{args.get('case_no') or '-'}:{task_no}",
            "tool": name,
            "args": args,
            "required": True,
        })

    return tasks, gaps, trace


def cap_by_budget(
    tasks: list[dict], case_nos: list[str], budget: dict,
) -> tuple[list[dict], list[str], list[dict]]:
    """按单裁 + 按调用数裁。整单不查并记 gap，与旧 _affordable_cases 同一纪律。

    反转后不能再按"每单固定几次调用"算额度（那是代码排死时的假设）；
    改为按模型实际选的任务数累计：一张单要几个任务就抽几个，超预算整单让位。
    """
    cases_left = max(0, int(budget.get("cases_left", 0)))
    calls_left = max(0, int(budget.get("tool_calls_left", 0)))
    trace: list[dict] = []
    gaps: list[str] = []

    # 按单分组；不挂单号的（search_policy）单列
    by_case: dict[str, list[dict]] = {}
    no_case: list[dict] = []
    for task in tasks:
        case_no = str(task.get("args", {}).get("case_no") or "")
        if case_no:
            by_case.setdefault(case_no, []).append(task)
        else:
            no_case.append(task)

    kept: list[dict] = []
    used_calls = 0

    # 无单号任务（制度检索）先排：它作用于整轮，不是某张单的明细。
    # 若放到单据后面，mixed 意图下几张单就能把额度吃光，制度问题反而查不到，
    # 而答案看起来像"查过了"——这比明确说没查更糟。
    dedup_no_case: list[dict] = []
    seen_no_case: set[tuple[str, str]] = set()
    for task in no_case:
        key = (task["tool"], repr(sorted(task.get("args", {}).items())))
        if key in seen_no_case:
            continue
        seen_no_case.add(key)
        dedup_no_case.append(task)
    room = min(len(dedup_no_case), calls_left)
    kept.extend(dedup_no_case[:room])
    used_calls += room
    if len(dedup_no_case) > room:
        trace.append(note("planner", "no_case_dropped", f"{len(dedup_no_case) - room} 项制度检索超预算"))

    # 单据任务顺序按用户给单号的先后（case_nos），不按模型选工具的顺序——确定性且可复算
    kept_cases: list[str] = []
    for case_no in case_nos:
        group = by_case.get(case_no) or []
        if not group:
            continue
        if len(kept_cases) >= cases_left:
            gaps.append(f"本轮最多核对 {cases_left} 张单，{case_no} 未查")
            trace.append(note("planner", "case_capped", case_no))
            continue
        if used_calls + len(group) > calls_left:
            gaps.append(f"工具调用预算 {calls_left} 次已用尽，{case_no} 未查")
            trace.append(note("planner", "call_capped", f"{case_no} needs={len(group)}"))
            continue
        kept.extend(group)
        used_calls += len(group)
        kept_cases.append(case_no)

    return kept, gaps, trace
