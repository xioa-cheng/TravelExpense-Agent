# -*- coding: utf-8 -*-
"""客服子系统自测。两条验收命令（对应 W6 的 mini-Harness 判据）：

    python -m app.cs.selftest --model stub
    python -m app.cs.selftest --model replay --session <sid>

第一条：关掉模型也能跑通全链路（不需要 API key）。
第二条：同一条 trace 重放得到逐字相同的答案（验证循环里没有隐式随机源）。

这个文件是交付物的一部分，不是临时脚本：它能在没有任何外部依赖的情况下
证明「循环可复现、闸门生效、身份隔离、降级不 500」。
"""

from __future__ import annotations

import argparse
import sys

from app.cs.dao import dao_scope
from app.cs.harness.replay_model import ReplayModel
from app.cs.harness.stub_model import StubModel
from app.cs.service import CsService
from app.cs.store.base import init_cs_db
from app.models.scope import Viewer

PASS, FAIL = "✓", "✗"
_failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {PASS if ok else FAIL} {name}" + (f"  | {detail}" if detail else ""))
    if not ok:
        _failures.append(name)


def _viewer(emp: str = "E003", role: str = "员工", user: str = "") -> Viewer:
    return Viewer(user_id=user or f"u_{emp}", role=role, employee_id=emp)


class _RepeatCallModel:
    """前两轮都调 get_case_status（同参数），第三轮才收口。

    专门回归一个缺陷：早期把"同工具同参数"当失败处理，第 2 轮的合法复核
    会连撞两次 TOOL_FAIL_STREAK，本来能答的问题被误判成降级。
    """

    def __init__(self) -> None:
        self.n = 0

    def chat_with_tools(self, messages, tools, *, temperature: float = 0.0) -> dict:
        self.n += 1
        if self.n <= 2:
            return {"content": "", "tool_calls": [{
                "id": f"rc{self.n}", "name": "get_case_status",
                "arguments": {"case_no": "N5GAP002"}}]}
        return {"content": "按系统记录：N5GAP002 停在项目负责人（承担待确认）。",
                "tool_calls": []}

    def chat(self, messages, *, temperature: float = 0.0) -> str:
        return "按系统记录：N5GAP002 停在项目负责人（承担待确认）。"


def run_stub_suite(session: str = "selftest_stub") -> None:
    from app.rag.rag_service import RagService

    print("== 装配 ==")
    init_cs_db()
    rag = RagService()
    print(f"  索引条款数: {len(getattr(rag, '_chunks', {}))}")

    v = _viewer("E003")
    svc = CsService(model=StubModel(echo_evidence=True), rag=rag)

    # ---- 1. 制度问答 ----
    print("\n== 1 制度问答（policy 域）==")
    r1 = svc.handle(f"{session}_p", "北京住宿一天能报多少钱", v)
    check("路由到 policy", r1["intent"] == "policy", r1["intent"])
    check("答案非空", len(r1["answer"]) > 10, r1["answer"][:60])
    check("引用了条款号或明确说没找到",
          bool(r1["clauses"]) or "没有检索到" in r1["answer"],
          f"clauses={r1['clauses']}")
    check("trace 有工具事件", "tool" in r1["trace_events"], r1["trace_events"])

    # ---- 2. 查单据进度 ----
    print("\n== 2 查单据进度（progress 域）==")
    r2 = svc.handle(f"{session}_c", "N5GAP002 怎么两天没动静了", v)
    check("路由到 progress", r2["intent"] == "progress", r2["intent"])
    check("答案里出现真实状态", any(k in r2["answer"] for k in ("待项目", "已批准", "申报", "核定", "已付款")),
          r2["answer"][:80])
    check("答案里出现单号", "N5GAP002" in r2["answer"], r2["answer"][:80])

    # ---- 3. 身份隔离：别人的单查不到 ----
    print("\n== 3 身份隔离 ==")
    other = _viewer("E001")
    from app.cs.harness.ports import ToolEnv
    from app.cs import tools as registry
    from app.db.readonly import ro_session_scope
    env = ToolEnv(rag=rag, ro_scope=ro_session_scope, dao_factory=dao_scope)
    res = registry.call("get_case_status", {"case_no": "N5GAP002"}, other, env)
    check("别人查同一单被拒", (not res.ok) and res.reason == "NOT_FOUND", f"{res.ok} {res.reason}")
    res2 = registry.call("get_case_status", {"case_no": "N5GAP002"}, v, env)
    check("本人查同一单通过", res2.ok, res2.summary)

    # ---- 4. 禁语拦截 ----
    print("\n== 4 禁语拦截 ==")
    bad = CsService(model=StubModel(answer="放心，这单三天内到账，肯定能报。"), rag=rag)
    r4 = bad.handle(f"{session}_f", "N5GAP002 什么时候能到账", v)
    check("承诺话术被替换", "三天内" not in r4["answer"], r4["answer"][:70])
    check("记录了 guard_hits", bool(r4.get("guard_hits")), str(r4.get("guard_hits")))

    # ---- 5. 确认闸门 ----
    print("\n== 5 确认闸门（建单必须确认）==")
    from app.cs.domains.specs import get_domain
    from app.cs.harness.loop import LoopDeps, run_domain_loop
    from app.cs.harness.trace import TraceSink
    from app.cs.state import CSState
    st = CSState(session_id=f"{session}_t", viewer=v, query="帮我建个单", normalized="帮我建个单")
    st.entities = {"case_no": ["N5GAP002"]}
    spec = get_domain("service")
    ctx = svc.ctx
    ctx.set_turns([])
    stub = StubModel()
    deps = LoopDeps(model=stub, registry=registry, ctx=ctx, sink=TraceSink(),
                    env=env, user_confirmed=False)
    out = run_domain_loop(spec, st, deps)
    blocked = [e for e in out.evidence if e.get("reason") in ("NEED_CONFIRM", "OUT_OF_DOMAIN")]
    check("未确认时建单被拦", bool(blocked) or out.status == "FAILED",
          str([e.get("reason") for e in out.evidence]))

    # ---- 6. 模型失败降级 ----
    print("\n== 6 模型失败降级（不 500）==")
    broken = CsService(model=StubModel(fail_on_call=1), rag=rag)
    r6 = broken.handle(f"{session}_d", "N5GAP002 怎么没动静", v)
    check("降级但仍给出答案", bool(r6["answer"]) and r6["stage"] in ("DEGRADED", "ANSWERED"),
          f"stage={r6['stage']} degrade={r6['degrade']}")
    check("标记了降级原因", bool(r6["degrade"]), r6["degrade"])

    # ---- 7. 回放（用刚写下的真实 trace）----
    print("\n== 7 逐字回放 ==")
    sid = f"{session}_c"
    with dao_scope() as dao:
        traces = [{"round_no": t.round_no, "tool_name": t.tool_name, "args": t.args}
                  for t in dao.list_traces(sid)]
    check("轨迹已落库", len(traces) > 0, f"{len(traces)} 条")
    if traces and r2["answer"]:
        replay = CsService(model=ReplayModel(traces, r2["answer"]), rag=rag)
        r7 = replay.handle(f"{session}_replay", "N5GAP002 怎么两天没动静了", v)
        check("回放答案与原始一致", r7["answer"] == r2["answer"],
              "一致" if r7["answer"] == r2["answer"] else f"差异: {r7['answer'][:60]!r} vs {r2['answer'][:60]!r}")

    # ---- 8. 多单追问 ----
    print("\n== 8 多张在途单追问 ==")
    r8 = svc.handle(f"{session}_q", "我这单怎么还没动静", v)
    check("多单时追问而非乱猜", r8["stage"] == "CLARIFY" or "哪一张" in r8["answer"],
          f"stage={r8['stage']}")

    # ---- 9. 跨轮合法重复调用不误判降级 ----
    print("\n== 9 跨轮合法重复调用 ==")
    st9 = CSState(session_id=f"{session}_rp", viewer=v, query="N5GAP002 怎么没动静",
                  normalized="N5GAP002 怎么没动静")
    st9.entities = {"case_no": ["N5GAP002"]}
    ctx.set_turns([])
    deps9 = LoopDeps(model=_RepeatCallModel(), registry=registry, ctx=ctx,
                     sink=TraceSink(), env=env)
    out9 = run_domain_loop(get_domain("progress"), st9, deps9)
    calls9 = [c for c in out9.tool_calls if c.get("name") == "get_case_status"]
    check("前两轮都发起了查状态", len(calls9) == 2, f"{len(calls9)} 次")
    check("第二次走缓存而非记失败",
          any(c.get("reason") == "CACHED" for c in calls9), str([c.get("reason") for c in calls9]))
    check("未被误判成工具连败/降级", out9.degrade in ("", "REPEAT_LOOP"),
          f"degrade={out9.degrade}")
    check("仍给出了答案", out9.status == "FINISHED" and bool(out9.content),
          f"status={out9.status}")


def run_replay(session: str) -> None:
    """对任意一次真实会话做回放：答案必须与存档逐字相同。

    早期版本用固定问句"回放"去重跑，路由一定漂到别的域，比对必然不同，
    于是它只打印字数、不敢断言——那种"看起来在验证"的命令比没有更糟。
    现在原话取自该会话最后一条 user 消息，身份取自会话行，比的是真东西。
    """
    from app.rag.rag_service import RagService
    import time

    init_cs_db()
    with dao_scope() as dao:
        traces = [{"round_no": t.round_no, "tool_name": t.tool_name, "args": t.args}
                  for t in dao.list_traces(session)]
        msgs = dao.recent_messages(session, 20)
        sess = dao.get_session(session)
        # 必须在 with 内取出：出块后 ORM 对象已 detached，再读属性会抛
        # DetachedInstanceError（第一版就是这么挂的）。
        emp = (sess.employee_id if sess else "") or ""
        role = (sess.role if sess else "") or "员工"
    if not traces:
        print(f"会话 {session} 没有工具轨迹，无法回放")
        return

    last_answer = next((m["content"] for m in reversed(msgs) if m["role"] == "assistant"), "")
    last_user = next((m["content"] for m in reversed(msgs) if m["role"] == "user"), "")
    print(f"轨迹 {len(traces)} 条 | 用户原话 {last_user[:30]!r} | 存档答案 {len(last_answer)} 字")

    svc = CsService(model=ReplayModel(traces, last_answer), rag=RagService())
    got = svc.handle(f"{session}_rp{int(time.time())}", last_user, _viewer(emp, role))
    ans = got.get("answer", "")
    check("回放答案与存档逐字一致", ans == last_answer,
          "一致" if ans == last_answer else f"差异: {ans[:50]!r} vs {last_answer[:50]!r}")


def main() -> int:
    ap = argparse.ArgumentParser(description="客服子系统自测")
    ap.add_argument("--model", choices=["stub", "replay"], default="stub")
    ap.add_argument("--session", default="selftest")
    args = ap.parse_args()

    if args.model == "replay":
        run_replay(args.session)
    else:
        # 每次自测用独立会话名：固定会话名会让历史轮次和轨迹不断累积，
        # 上一轮的证据会污染这一轮的回放比对（真踩过：同一会话被跑了 5 次）。
        import time
        run_stub_suite(f"{args.session}_{int(time.time())}")

    print()
    if _failures:
        print(f"{FAIL} 失败 {len(_failures)} 项：{_failures}")
        return 1
    print(f"{PASS} 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
