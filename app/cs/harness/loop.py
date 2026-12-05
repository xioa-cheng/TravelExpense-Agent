# -*- coding: utf-8 -*-
"""唯一的控制流，约 40 行有效逻辑。

三个刻意不做的事：
- 不做 planning：最多 3 步链，域定义本身就是显式计划；
- 不做 reflection：第二轮必然改写已验证结论，是幻觉的最大入口；
- 不做整轮重试：同一问题出两个不同答案，用户对不上。

六个终止条件缺一不可。只写"轮数上限"最常见——模型拿到 3 轮全失败的结果
会继续编，输出比没有更危险：

1. 没有 tool_calls（模型主动收口）→ FINISHED
   ↳ 但若域的 must_call 一项未查，先打回一次（"必须先调用 X"），不放行
2. 到轮数上限 → 先给一次纯文本收口，仍不行才 FAILED
3. 证据已足够（域自己的 enough_evidence）→ 插一条 _stop 提示，逼它收口
4. 整轮原地打转（本轮调用集合与上轮相同且无新结果）→ REPEAT_LOOP
5. 工具连续失败 2 次 → TOOL_FAIL_STREAK，直接兜底
6. 连续 2 次空答复 → EMPTY_ANSWER，直接兜底

注意第 4 条判的是"整轮"，不是"单次"。单次同参数重调是合法行为（复核状态、
再确认条款），工具是纯函数，结果必然相同，所以复用缓存而不是记失败——
按失败处理会连撞两次触发第 5 条，把本来能答的问题判成降级。
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from app.cs.harness.guard import before_tool, blocked_result
from app.cs.harness.ports import DomainSpec, LoopOutcome, ToolEnv
from app.cs.harness.trace import TraceSink


@dataclass
class LoopDeps:
    model: object
    registry: object
    ctx: object
    sink: TraceSink
    env: ToolEnv
    user_confirmed: bool = False


def _fp(name: str, args: dict) -> str:
    """工具名 + 参数指纹。按名字去重会误杀"查两张单"这种合法调用。"""
    return f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)}"


def _required_of(tool) -> list[str]:
    """工具必填参数。schema 是 OpenAI 格式，parameters 在 function 下面。

    早期这里直接读 tool.schema["parameters"]，永远拿到空 list，
    于是"必填没给"的检查静默通过——和 guard 里踩过的是同一个坑。
    """
    fn = (tool.schema or {}).get("function") or {}
    return (fn.get("parameters") or {}).get("required") or []


def _missing_must_call(spec: DomainSpec, evidence: list[dict]) -> list[str]:
    called = {e.get("tool") for e in evidence}
    return [t for t in spec.must_call if t not in called]


def _args_from_state(state) -> dict:
    """兜底调用只支持单号型参数：从已经解析出的实体里取，绝不凭空生成。"""
    nos = (state.entities or {}).get("case_no") or []
    return {"case_no": nos[0]} if nos else {}


def _fallback(spec: DomainSpec, state, deps: LoopDeps, evidence: list[dict],
              reason: str) -> LoopOutcome:
    """规则兜底：按固定顺序把该查的补齐，不让用户看到"服务繁忙"。"""
    for name in spec.fallback_plan:
        if any(e.get("tool") == name for e in evidence):
            continue
        tool = deps.registry.get(name)
        if tool is None:
            continue
        args = _args_from_state(state)
        required = _required_of(tool)
        if any(args.get(k) in (None, "") for k in required):
            continue
        res = deps.registry.call(name, args, state.viewer, deps.env)
        deps.sink.tool(0, name, res.ok, res.ms, res.reason, args)
        evidence.append({"tool": name, "round": 0, "fallback": True,
                         **deps.ctx.envelope(res)})
    deps.sink.degrade(reason)                 # 所有兜底路径统一留下降级事件
    deps.sink.finish("FAILED", reason)
    return LoopOutcome(status="FAILED", content="", evidence=evidence,
                       rounds=0, degrade=reason)


def run_domain_loop(spec: DomainSpec, state, deps: LoopDeps) -> LoopOutcome:
    evidence: list[dict] = []
    calls_log: list[dict] = []
    # 指纹 → 首次成功的信封。命中就复用，不重跑、不算失败。
    seen: dict[str, dict] = {}
    fails = 0
    nudged = False
    rounds = 0
    prev_fps: tuple[str, ...] = ()
    stuck = False
    corrected = False        # "必查项没查就想收口"只打回一次，别变成无限纠正

    for r in range(1, spec.max_rounds + 1):
        rounds = r
        state.rounds = r
        # 每轮重建 messages（不是增量 append）：重建出来的窗口是确定窗口，
        # ReplayModel 才能逐字回放；增量 append 一旦有分支就会分叉。
        messages = deps.ctx.build(spec, state, evidence)
        try:
            resp = deps.model.chat_with_tools(messages, deps.registry.schemas_for(spec.toolset))
        except Exception as exc:                      # 模型挂了：走兜底，不抛 500
            deps.sink.degrade("MODEL_ERROR")
            return _fallback(spec, state, deps, evidence, f"MODEL_ERROR:{type(exc).__name__}")

        calls = resp.get("tool_calls") or []
        content = (resp.get("content") or "").strip()
        deps.sink.model(r, calls, len(content))

        if not calls:
            if content:
                # 必查项一个都没查就想收口 → 打回一次。
                # 这是"凭上下文猜"的唯一入口：模型看到历史里的旧结论，
                # 就顺着编一段像答案的话；此时还没有任何本轮事实，
                # 收下它等于把上一轮的结论当成这一轮的事实。
                missing = _missing_must_call(spec, evidence)
                if missing and not corrected:
                    corrected = True
                    evidence.append({"tool": "_hint", "round": r, "ok": True,
                                     "summary": f"还不能回答：必须先调用 {'、'.join(missing)} 拿到事实，"
                                                f"再基于结果回答。"})
                    continue
                deps.sink.finish("FINISHED", "no_tool_calls")
                return LoopOutcome(status="FINISHED", content=content, evidence=evidence,
                                   rounds=r, tool_calls=calls_log)
            fails += 1                            # 空答复不算完成
            if fails >= 2:
                deps.sink.degrade("EMPTY_ANSWER")
                return _fallback(spec, state, deps, evidence, "EMPTY_ANSWER")
            continue

        streak_broken = False
        round_fps: list[str] = []
        fresh = False                            # 本轮是否真的查到了新东西
        for call in calls[:3]:                    # 单轮最多执行 3 个，防一次喷 10 个调用
            name = str(call.get("name") or "")
            tool = deps.registry.get(name)
            gate = before_tool(spec, state, call, tool, user_confirmed=deps.user_confirmed)

            if not gate.allowed:
                deps.sink.emit("gate", r, tool=name, reason=gate.reason)
                round_fps.append(f"denied:{name}")
                evidence.append({"tool": name, "round": r, "args": gate.args,
                                 **deps.ctx.envelope(blocked_result(gate.reason))})
                calls_log.append({"name": name, "ok": False, "reason": gate.reason})
                continue

            fp = _fp(name, gate.args)
            round_fps.append(fp)

            if fp in seen:
                # 同一工具同一参数再查一次是**合法**的：第 2 轮重新确认单据状态、
                # 收口前复核条款，都是正常行为。工具是确定的纯函数，结果不会变，
                # 所以直接复用首次结果。这里绝不能再记一次失败——之前按失败处理，
                # 连撞两次就把能答的问题判成 TOOL_FAIL_STREAK 降级了。
                cached = seen[fp]
                evidence.append({"tool": name, "round": r, "args": gate.args,
                                 "cached": True, **cached})
                calls_log.append({"name": name, "args": gate.args,
                                  "ok": cached.get("ok"), "reason": "CACHED"})
                deps.sink.emit("cache_hit", r, tool=name)
                continue

            res = deps.registry.call(name, gate.args, state.viewer, deps.env)
            fresh = True
            deps.sink.tool(r, name, res.ok, res.ms, res.reason, gate.args)
            env = deps.ctx.envelope(res)
            if res.ok:
                seen[fp] = env
            evidence.append({"tool": name, "round": r, "args": gate.args, **env})
            calls_log.append({"name": name, "args": gate.args, "ok": res.ok, "reason": res.reason})

            if res.ok:
                fails = 0
                streak_broken = True
            else:
                fails += 1
                if fails >= 2:                    # 工具连续失败 2 次 → 熔断，别再编
                    deps.sink.degrade("TOOL_FAIL_STREAK")
                    return _fallback(spec, state, deps, evidence, "TOOL_FAIL_STREAK")

        # 真正的"原地打转"：本轮调用集合与上轮完全一致，且一个新高价值结果都没有。
        # 只看"曾经调过"会把跨轮次的合法重复也判成打转，所以按整轮比对。
        cur_fps = tuple(round_fps)
        if cur_fps and cur_fps == prev_fps and not fresh:
            # 只置标记，不立刻记 degrade：先给它一次文本收口的机会。
            # 只要能答出来就是 FINISHED；答不出来才在下面记降级原因。
            stuck = True
            break
        prev_fps = cur_fps

        # 证据够 + 必查项齐 → 给模型一轮收口（不直接截断：截断后它会继续查）
        if not nudged and spec.enough_evidence(state, evidence) and not _missing_must_call(spec, evidence):
            nudged = True
            evidence.append({"tool": "_hint", "round": r, "ok": True,
                             "summary": "证据已足够。请基于以上已查到的事实作答，不要再调用工具。"})
            continue

        # 证据不足且已到最后一轮：仍给一次收口机会，避免把可答的问题判成失败
        if r == spec.max_rounds and evidence and not _missing_must_call(spec, evidence):
            evidence.append({"tool": "_hint", "round": r, "ok": True,
                             "summary": "已到轮数上限。请基于已查到的事实作答，并说明还缺什么。"})
            nudged = True

    # 轮数耗尽或判定打转：再给一次纯文本收口，仍失败才判 FAILED
    if evidence:
        try:
            messages = deps.ctx.build(spec, state, evidence)
            text = deps.model.chat(messages)
            if text.strip():
                deps.sink.finish("FINISHED", "MAX_ROUNDS" if not stuck else "REPEAT_LOOP")
                return LoopOutcome(status="FINISHED", content=text.strip(),
                                   evidence=evidence, rounds=rounds, tool_calls=calls_log)
        except Exception:
            pass
    return _fallback(spec, state, deps, evidence, "REPEAT_LOOP" if stuck else "MAX_ROUNDS")