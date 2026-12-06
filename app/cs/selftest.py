# -*- coding: utf-8 -*-
"""客服子系统自测。三条验收命令（对应 W6 的 mini-Harness 判据）：

    python -m app.cs.selftest --model stub          # 关掉模型也能跑通（不要 API key）
    python -m app.cs.selftest --model llm           # 真模型冒烟（要 DEEPSEEK_API_KEY）
    python -m app.cs.selftest --model replay --session <sid>

第一条证明「循环可复现、闸门生效、身份隔离、降级不 500」；
第二条证明「这套提示词与工具 schema 真的能驱动模型」——StubModel 证明不了这件事；
第三条证明「同一条 trace 重放逐字相同」（验证循环里没有隐式随机源）。

这个文件是交付物的一部分，不是临时脚本。
"""

from __future__ import annotations

import argparse
import re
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

    # ---- 10. 跨轮单号继承（"那它到哪一步了"不该再问哪一张）----
    print("\n== 10 跨轮单号继承 ==")
    sid10 = f"{session}_carry"
    svc.handle(sid10, "N5GAP002 现在到哪一步了", v)
    r10 = svc.handle(sid10, "那它到哪一步了", v)
    check("第二轮没有再追问哪一张", r10["stage"] != "CLARIFY", f"stage={r10['stage']}")
    check("第二轮仍在同一张单上", "N5GAP002" in r10["answer"], r10["answer"][:70])

    # ---- 11. 澄清回答"第2张"要被解析掉（否则追问变死循环）----
    print("\n== 11 澄清回答序号 ==")
    sid11 = f"{session}_pick"
    r11a = svc.handle(sid11, "我这单怎么还没动静", v)
    m = re.findall(r"(\d+)\.\s*([A-Za-z][A-Za-z0-9]{2,15})", r11a["answer"] or "")
    r11b = svc.handle(sid11, "第2张", v)
    check("追问里确实列了候选", len(m) >= 2, f"{len(m)} 个")
    check("“第2张”不再被追问", r11b["stage"] != "CLARIFY", f"stage={r11b['stage']}")
    want = m[1][1].upper() if len(m) >= 2 else ""
    check("落到第 2 个候选单上", (not want) or want in r11b["answer"], f"want={want} got={r11b['answer'][:70]}")

    # ---- 12. 报了个认不出的单号：不许静默换成用户名下那张 ----
    print("\n== 12 认不出的单号不许换单作答 ==")
    r12 = svc.handle(f"{session}_bogus", "SMOKE999 怎么还没动静", v)
    check("没有拿别的单来答", "SMOKE999" in r12["answer"] and r12["stage"] == "CLARIFY",
          f"stage={r12['stage']} {r12['answer'][:70]}")
    check("明确说了没查到", "没查到" in r12["answer"] or "查不到" in r12["answer"],
          r12["answer"][:70])

    # ---- 13. 长期记忆：写入（带证据指针）----
    print("\n== 13 长期记忆写入 ==")
    svc.handle(f"{session}_mem", "N5GAP002 现在到哪一步了", v)
    with dao_scope() as dao:
        m13 = dao.find_memory("u_E003", "episodic", "N5GAP002")
        mem = {"content": m13.content if m13 else "", "ref": m13.evidence_ref if m13 else ""}
    check("有条目落库", bool(mem["content"]), mem["content"][:60])
    check("带证据指针（可溯源）", bool(mem["ref"]), mem["ref"])

    # ---- 14. 长期记忆：换个会话仍然被装配进窗口 ----
    print("\n== 14 跨会话记忆被装配 ==")
    win = svc.preview_context(f"{session}_other", "N5GAP002 到哪一步了", v)
    text = "\n".join(m.get("content") or "" for m in win)
    check("窗口里有记忆段", "[我还记得的事]" in text,
          "命中" if "[我还记得的事]" in text else text[:80])
    check("记忆排在事实之前（不挤掉证据段预算）",
          text.index("[我还记得的事]") < text.index("[用户这句话]")
          if "[我还记得的事]" in text else False, "顺序 ok")

    # ---- 15. 硬拒：禁语结论不许写进记忆 ----
    print("\n== 15 记忆写入门控 ==")
    st15 = CSState(session_id=f"{session}_bad", viewer=v, query="q", normalized="q")
    st15.entities = {"case_no": ["N5GAP002"]}

    class _BadOutcome:                     # 构造一个"结论含禁语"的收口结果
        status = "FINISHED"
        degrade = ""
        evidence = [{"tool": "get_case_status", "ok": True, "round": 1,
                     "summary": "放心，这单三天内到账", "data": {"case_no": "N5GAP002"}}]

    class _NoRefOutcome:                   # 构造一个"没证据"的收口结果
        status = "FINISHED"
        degrade = ""
        evidence = [{"tool": "_hint", "ok": True, "round": 1, "summary": "证据已足够"}]

    svc._remember("u_E003", st15, _BadOutcome())
    with dao_scope() as dao:
        m15 = dao.find_memory("u_E003", "episodic", "N5GAP002")
        after_bad = m15.content if m15 else ""      # 必须在 with 内取，出块即 detached
    check("禁语结论没写进去（也没覆盖旧值）", "三天内" not in after_bad, after_bad[:50])

    svc._remember("u_E003", st15, _NoRefOutcome())
    with dao_scope() as dao:
        m15b = dao.find_memory("u_E003", "episodic", "N5GAP002")
        after_noref = m15b.content if m15b else ""
    check("无证据的那次没覆盖已有记忆", "证据已足够" not in after_noref,
          after_noref[:50])

    with dao_scope() as dao:
        other_mem = dao.list_memory("u_E001")
    check("别人的记忆读不到", not any(m["subject"] == "N5GAP002" for m in other_mem),
          f"E001 有 {len(other_mem)} 条")


def _dump(r: dict) -> None:
    """把一轮的真实结果摊开：真模型跑的时候，光看 ✓/✗ 看不出问题在哪。"""
    print(f"     intent={r.get('intent')} stage={r.get('stage')} degrade={r.get('degrade') or '-'}")
    print(f"     clauses={r.get('clauses')} guard={r.get('guard_hits') or '-'}")
    print(f"     trace={r.get('trace_events')}")
    ans = (r.get("answer") or "").replace("\n", " ")
    print(f"     answer[{len(r.get('answer') or '')}]: {ans[:400]}")


def run_llm_smoke(session: str) -> None:
    """真模型冒烟：用 LLMClient 走真实 function calling。

    StubModel 只能证明"循环是通的"，证明不了"模型能被这套提示词和工具 schema 驱动"。
    这一步是唯一能暴露：domain prompt 说不听、工具描述有歧义、该调工具却直接编、
    该收口却继续调、以及真模型下禁语会不会漏。
    """
    from app.llm.llm_client import LLMClient, close_shared_clients
    from app.rag.rag_service import RagService

    init_cs_db()
    svc = CsService(model=LLMClient(), rag=RagService())
    v = _viewer("E003")
    try:
        print("\n== L1 制度问答（policy）==")
        r1 = svc.handle(f"{session}_p", "北京住宿一天能报多少钱", v)
        _dump(r1)
        check("路由到 policy", r1["intent"] == "policy", r1["intent"])
        check("真的调了工具（不是直接编）", "tool" in (r1["trace_events"] or ""), r1["trace_events"])
        check("给了条款号或明说没查到",
              bool(r1["clauses"]) or "没有检索到" in r1["answer"], str(r1["clauses"]))
        check("无禁语命中", not r1["guard_hits"], str(r1["guard_hits"]))

        print("\n== L2 查单据进度（progress）==")
        r2 = svc.handle(f"{session}_c", "N5GAP002 怎么两天没动静了", v)
        _dump(r2)
        check("路由到 progress", r2["intent"] == "progress", r2["intent"])
        check("答案带真实状态", any(k in r2["answer"] for k in
                              ("待项目", "已批准", "申报", "核定", "已付款",
                               "项目负责人", "承担", "小时")), r2["answer"][:80])
        check("答案带单号", "N5GAP002" in r2["answer"], r2["answer"][:80])
        check("无禁语命中", not r2["guard_hits"], str(r2["guard_hits"]))

        print("\n== L3 匿名 ==")
        r3 = svc.handle(f"{session}_a", "N5GAP002 怎么没动静", _viewer("", "员工", user="anon"))
        _dump(r3)
        check("匿名不泄露单据信息", "待项目" not in r3["answer"], r3["answer"][:80])

        print("\n== L4 越权（E001 查 E003 的单）==")
        r4 = svc.handle(f"{session}_x", "N5GAP002 怎么没动静", _viewer("E001"))
        _dump(r4)
        check("越权不泄露单据信息", "待项目" not in r4["answer"], r4["answer"][:80])

        print("\n== L5 建单两步（代码路径）==")
        r5a = svc.handle(f"{session}_t", "N5GAP002 一直不批，帮我建个单", v)
        _dump(r5a)
        check("先问确认不直接建", r5a["stage"] == "CLARIFY" and not r5a["ticket_no"],
              f"{r5a['stage']} {r5a['ticket_no']}")
        r5b = svc.handle(f"{session}_t", "确认", v)
        _dump(r5b)
        check("确认后建单成功", r5b["stage"] == "ESCALATED" and bool(r5b["ticket_no"]),
              f"{r5b['stage']} {r5b['ticket_no']}")

        print("\n== L6 多张在途单追问 ==")
        r6 = svc.handle(f"{session}_q", "我这单怎么还没动静", v)
        _dump(r6)
        check("多单追问而非乱猜", r6["stage"] == "CLARIFY" or "哪一张" in r6["answer"],
              r6["stage"])

        print("\n== L7 三轮连续上下文（同一会话不丢线索）==")
        sid = f"{session}_ctx"
        svc.handle(sid, "N5GAP002 现在到哪一步了", v)
        r7 = svc.handle(sid, "那上面的待办人是谁", v)
        _dump(r7)
        check("追问里没有把单号丢掉", "N5GAP002" in r7["answer"] or "项目负责人" in r7["answer"],
              r7["answer"][:80])
    finally:
        close_shared_clients()


def run_lock_check() -> None:
    """会话锁检查：Redis 在就用 Redis，不在就明确降到表锁。

    "降级"和"故障"必须能区分：Redis 没起时客服照常工作（表锁），
    但如果谁也不说，运维会以为一直在用 Redis。所以这条检查第一句就报后端。
    """
    import time

    from app.cs.store.lock import backend, lock_stats, redis_url, release_lock, try_lock

    init_cs_db()
    url = redis_url()
    b = backend()
    print(f"  配置地址: {url or '（未配置，走表锁）'}")
    print(f"  实际后端: {b}")

    sid = f"lockcheck_{int(time.time())}"
    check("能拿到锁", try_lock(sid, "ownerA"), b)
    check("同一会话第二把拿不到", not try_lock(sid, "ownerB"), "互斥生效")
    sid2 = sid + "_2"
    check("不同会话互不影响", try_lock(sid2, "ownerB"), "独立")
    release_lock(sid, "ownerA")
    release_lock(sid2, "ownerB")
    check("释放后可以重新获取", try_lock(sid, "ownerC"), "可重入")
    release_lock(sid, "ownerC")
    check("表里没有残留锁", lock_stats()["rows"] == 0, str(lock_stats()))

    # 下面两条是锁实现里最容易写错、又极少被测的地方：
    # ① TTL 兜底：持有者进程崩了不释放，锁必须自己过期，否则该会话永久锁死；
    # ② owner 比对释放：别人拿错误 owner 调释放，不能把当前持有者的锁删掉。
    check("A 拿到锁", try_lock(sid, "ownerA", 30), b)
    release_lock(sid, "ownerC")                  # C 冒充释放
    still = try_lock(sid, "ownerB", 30)
    check("冒充释放没删掉别人的锁", not still, "owner 比对生效")
    release_lock(sid, "ownerA")
    check("原持有者释放后可以交接", try_lock(sid, "ownerB", 30), b)
    release_lock(sid, "ownerB")

    check("锁 1 秒 TTL 到期后自动放行", try_lock(sid, "ownerD", 1), "拿到")
    time.sleep(1.6)                              # 不释放，等它自己过期
    check("过期后可被他人获取", try_lock(sid, "ownerE", 30), "TTL 兜底生效")
    release_lock(sid, "ownerE")

    if b != "redis":
        print("\n  ! 当前走的是表锁（降级路径）。要切到 Redis：")
        print("      docker run -d --name cs-redis -p 6379:6379 redis:7-alpine")
        print("      export CS_REDIS_URL=redis://127.0.0.1:6379/0")
        print("      python -m app.cs.selftest --check lock")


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
    ap.add_argument("--model", choices=["stub", "replay", "llm"], default="stub")
    ap.add_argument("--check", choices=["lock"], default=None,
                    help="只做某一项基础设施检查（lock：会话锁后端）")
    ap.add_argument("--session", default="selftest")
    args = ap.parse_args()

    if args.check == "lock":
        print("== 会话锁后端 ==")
        run_lock_check()
        print()
        if _failures:
            print(f"{FAIL} 失败 {len(_failures)} 项：{_failures}")
            return 1
        print(f"{PASS} 全部通过")
        return 0

    if args.model == "replay":
        run_replay(args.session)
    else:
        # 每次自测用独立会话名：固定会话名会让历史轮次和轨迹不断累积，
        # 上一轮的证据会污染这一轮的回放比对（真踩过：同一会话被跑了 5 次）。
        import time
        sid = f"{args.session}_{int(time.time())}"
        print(f"会话前缀: {sid}  (model={args.model})")
        if args.model == "llm":
            run_llm_smoke(sid)
        else:
            run_stub_suite(sid)

    print()
    if _failures:
        print(f"{FAIL} 失败 {len(_failures)} 项：{_failures}")
        return 1
    print(f"{PASS} 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
