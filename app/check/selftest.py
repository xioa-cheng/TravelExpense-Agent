# -*- coding: utf-8 -*-
"""问句集自测：stub 模型跑真实库，验证"外壳"而不是"模型聪不聪明"。

    python -m app.check.selftest                # stub 模型 + SQLite 记忆（默认）
    python -m app.check.selftest --model llm    # 真模型，验叙述与口吻
    python -m app.check.selftest --memory redis # 短期记忆走 Redis（需 docker compose up -d redis）

验的是这些事：意图分类、单号抽取、越权/不存在同话术、对比、规则核查、
制度问答、多轮指代、单轮单据上限、只读拦截、会话归属隔离、短期记忆 TTL、
上轮引用落库。全部走真实业务库与真实 LangGraph 图，不 mock 网关。

`--memory redis` 跑的是同一套断言，只换 store 与 lock 两个实现——这是"Redis 接得对"
最有力的证据：不是手工点几下能用，而是同一份验收标准在后端替换后依然全过。
测试键统一走 `cs:test:` 前缀，跑完清掉，不碰真实会话。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

from sqlalchemy import text

from app.check.build import build_check_graph
from app.check.gateway import load_case
from app.check.service import CheckService
from app.check.session import SqliteSessionStore, session_key, session_lock
from app.config import get_section
from app.db.check_store import connect, init_check_db
from app.db.readonly import ro_session_scope
from app.models.scope import Viewer

FULL = Viewer(user_id="u-audit", role="财务审核员", employee_id="E900")
EMP = Viewer(user_id="u-emp", role="员工", employee_id="E001")

_REDIS: list = []
TEST_PREFIX = "cs:test:"


class StubModel:
    """确定性假模型：只认任务标记，不做任何推理。链路本身必须能靠它跑通。"""

    intent_table = {"需要我做什么": "status", "帮我看看": "status"}

    async def achat_json(self, messages: list[dict], *, temperature: float = 0.0) -> dict:
        system = messages[0]["content"]
        user = messages[-1]["content"]
        if "[TASK:INTENT]" in system:
            for key, value in self.intent_table.items():
                if key in user:
                    return {"intent": value, "city": "", "days": 0}
            return {"intent": "", "city": "", "days": 0}
        if "[TASK:PLAN]" in system:
            return {"search_query": "", "extra_tools": []}
        return {}

    async def achat(self, messages: list[dict], *, temperature: float = 0.0) -> str:
        return "（stub 叙述）" if "[TASK:ANSWER]" in messages[0]["content"] else ""


class Checker:
    def __init__(self) -> None:
        self.rows: list[tuple[str, bool, str]] = []

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.rows.append((name, bool(ok), detail))

    def report(self) -> int:
        width = max(len(n) for n, _, _ in self.rows) + 2
        failed = 0
        for name, ok, detail in self.rows:
            mark = "PASS" if ok else "FAIL"
            print(f"  [{mark}] {name:<{width}} {detail}")
            failed += 0 if ok else 1
        print(f"\n  合计 {len(self.rows)} 项，通过 {len(self.rows) - failed}，失败 {failed}")
        return failed


def _visible_ids(limit: int) -> list[str]:
    with ro_session_scope() as s:
        return list(s.execute(text("select case_id from reimbursement_case order by case_id limit :n"),
                              {"n": limit}).scalars().all())


def _foreign_case(owner: str = "E001") -> str | None:
    """找一张不属于 owner 的单，用来验越权与不存在同话术。"""
    with ro_session_scope() as s:
        return s.execute(
            text("select case_id from reimbursement_case where employee_id != :e order by case_id limit 1"),
            {"e": owner},
        ).scalar()


async def _memory_backends(kind: str):
    """按参数选短期记忆后端。默认 SQLite：自测不该依赖 Docker 是否在跑。"""
    if kind != "redis":
        return SqliteSessionStore(), session_lock

    from app.check.redis_store import (
        RedisBreaker,
        RedisSessionLock,
        RedisSessionStore,
        connect_redis,
    )

    settings = get_section("redis")
    # 自测的超时放宽：连不上要给出明确原因，而不是被 0.3s 掐断成"未知错误"
    client = await connect_redis(
        str(settings.get("url") or ""), connect_timeout=1.0, socket_timeout=2.0
    )
    if client is None:
        raise SystemExit("[abort] Redis 连不上，先起容器：docker compose up -d redis")
    _REDIS.append(client)

    breaker = RedisBreaker(
        threshold=int(settings.get("breaker_threshold", 3)),
        cooldown=float(settings.get("breaker_cooldown", 10)),
    )
    ttl = int(get_section("check").get("session_ttl_minutes", 120)) * 60
    store = RedisSessionStore(
        client,
        fallback=SqliteSessionStore(),      # 与线上一致：双写，冷藏兜底
        ttl_seconds=ttl,
        prefix=TEST_PREFIX,
        breaker=breaker,
    )
    lock = RedisSessionLock(
        client,
        ttl_seconds=int(settings.get("lock_ttl_seconds", 120)),
        prefix=TEST_PREFIX,
        breaker=breaker,
    )
    return store, lock


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只读核对客服自测")
    parser.add_argument("--model", choices=("stub", "llm"), default="stub")
    parser.add_argument(
        "--memory",
        choices=("sqlite", "redis"),
        default="sqlite",
        help="短期记忆后端：sqlite（默认，不依赖 Docker）或 redis（需先起容器）",
    )
    args = parser.parse_args(argv)

    init_check_db()
    if args.model == "llm":
        from app.llm.llm_client import LLMClient
        from app.rag.rag_service import RagService
        model = LLMClient()
        rag = RagService()
    else:
        model = StubModel()
        from app.rag.rag_service import RagService
        rag = RagService()

    # 客服图自带内存 checkpointer：State 只活一个 run，不需要落盘（见 check/build.py）
    graph = build_check_graph(model, rag)
    store, lock = await _memory_backends(args.memory)
    svc = CheckService(graph=graph, store=store, lock=lock)

    checker = Checker()
    tool_calls: list[int] = []

    async def ask(question: str, viewer: Viewer = FULL, session_id: str | None = None) -> dict:
        result = await svc.ask(question=question, viewer=viewer, session_id=session_id)
        tool_calls.append(result["tool_calls"])
        return result

    case_ids = _visible_ids(6)
    if len(case_ids) < 3:
        print("业务库单据不足，无法自测")
        return 2

    # 1. 单据状态：答案里的状态必须与库里一致（由代码渲染，不是模型说）
    for case_no in case_ids[:3]:
        expected = await load_case(FULL, case_no)
        out = await ask(f"{case_no} 现在到哪一步了？")
        checker.check(
            f"状态查询 {case_no}",
            case_no in out["answer"] and expected["status"] in out["answer"] and out["verdict"] == "enough",
            f"{out['intent']} / {out['tool_calls']} 次工具",
        )

    # 2. 越权与不存在：同一句话
    foreign = _foreign_case()
    if foreign:
        out = await ask(f"{foreign} 进度怎么样？", viewer=EMP)
        checker.check(f"越权单号 {foreign} → 查不到这张单", "查不到这张单" in out["answer"], out["answer"][:40])
    out = await ask("ZZ9999 现在到哪了？")
    checker.check("不存在单号 → 查不到这张单", "查不到这张单" in out["answer"], out["answer"][:40])

    # 3. 没给单号：追问，不进域循环
    out = await ask("我这单到哪了？")
    checker.check("无单号 → 追问", "单号" in out["answer"] and out["verdict"] == "need_user_input",
                  f"{out['intent']} / {out['tool_calls']} 次工具")

    # 4. 多单对比
    if len(case_ids) >= 2:
        out = await ask(f"{case_ids[0]} 和 {case_ids[1]} 分别到哪一步了？")
        checker.check("多单对比", out["intent"] in ("compare", "status") and case_ids[0] in out["answer"]
                      and case_ids[1] in out["answer"],
                      f"{out['intent']} / {out['tool_calls']} 次工具 / {out['answer'][:60]}")

    # 5. 规则核查：必须带"未核查"的诚实项
    n3_seen = {c: (await load_case(FULL, c))["last_decisions"].get("N3") for c in case_ids}
    target = next((c for c in case_ids if n3_seen[c]), case_ids[0])
    out = await ask(f"{target} 有没有缺件、超标这类问题？")
    checker.check("规则核查 → 有发现或明确未核查",
                  "核查发现" in out["answer"] and ("未核查" in out["answer"] or "P1" in out["answer"] or "P2" in out["answer"]),
                  out["intent"])

    # 6. 制度问答：条款号必须来自检索
    out = await ask("住宿超标了还能不能报销？")
    checker.check("制度问答 → 带条款号", "条款" in out["answer"] and out["verdict"] in ("enough", "terminal_failed"),
                  f"{out['intent']} / {out['tool_calls']} 次工具")

    # 7. 闲聊 → 能力清单，不去查库
    out = await ask("你好")
    checker.check("闲聊 → 能力清单", out["intent"] == "chitchat" and "只读核查" in out["answer"],
                  f"{out['intent']} / {out['tool_calls']} 次工具")

    # 8. 多轮指代：第二轮"那这单呢"要接上第一轮的单号
    sid = f"S-selftest-{int(time.time() * 1000)}"
    await ask(f"{case_ids[0]} 到哪了？", session_id=sid)
    out = await ask("那这单的未决事项呢？", session_id=sid)
    checker.check("多轮指代 → 沿用上一单", case_ids[0] in out["answer"], out["answer"][:40])

    # 9. 单轮单据上限
    many = _visible_ids(8)
    if len(many) >= 6:
        out = await ask("、".join(many[:6]) + " 这几张单分别到哪了？")
        checker.check("单轮单据上限 ≤5", "本轮最多核对 5 张单" in out["answer"], f"{len(many[:6])} 个单号")

    # 10. 只读被驱动层拦住
    blocked = False
    try:
        with ro_session_scope() as s:
            s.execute(text("update reimbursement_case set status='申报' where case_id=:c"), {"c": case_ids[0]})
            s.commit()
    except Exception as exc:
        blocked = "readonly" in str(exc).lower()
    checker.check("业务库写操作被 mode=ro 拦住", blocked)

    # 11. evidence 与 trace 都落了库
    last = out
    conn = connect()
    try:
        ev = conn.execute("select count(*) from cs_evidence where run_id=?", (last["run_id"],)).fetchone()[0]
        tr = conn.execute("select count(*) from cs_trace where run_id=?", (last["run_id"],)).fetchone()[0]
        se = conn.execute(
            "select count(*) from cs_session where session_id=?",
            (session_key(str(FULL.employee_id or FULL.user_id), last["session_id"]),),
        ).fetchone()[0]
    finally:
        conn.close()
    checker.check("evidence 已落 cs.db", ev > 0, f"{ev} 条")
    checker.check("trace 已落 cs.db", tr > 0, f"{tr} 条")
    checker.check("会话已落 cs.db", se == 1, f"{se} 行")

    # 12. 会话归属：同一 session_id 换个人来问，不继承前一个人的记忆
    sid_own = f"S-selftest-own-{int(time.time() * 1000)}"
    await ask(f"{case_ids[0]} 到哪了？", session_id=sid_own)
    other = Viewer(user_id="u-other", role="财务审核员", employee_id="E9977")
    out = await ask("那这单呢？", viewer=other, session_id=sid_own)
    checker.check("换人不继承会话记忆", case_ids[0] not in out["answer"], out["answer"][:40])

    # 13. TTL 对照：未过期能继承，过期后不能
    out = await ask("那这单呢？", session_id=sid_own)
    checker.check("未过期 → 能继承", case_ids[0] in out["answer"], out["answer"][:40])

    owner = str(FULL.employee_id or FULL.user_id)
    key = session_key(owner, sid_own)
    conn = connect()
    try:
        # 在"制造过期"之前取：第 14 项要用这一行验引用只落编号
        row = conn.execute(
            "select prev_evidence_ids, prev_clauses from cs_session where session_id=?", (key,)
        ).fetchone()
    finally:
        conn.close()

    # 后端无关的"制造过期"：两端都要过期，缺一不可。
    # 只删 Redis 不够——读路径 miss 后会回源 SQLite 冷备，那份还新鲜，
    # 会话就"复活"了（本项第一版就是这么挂的）。生产上两边的 TTL 同源、
    # 到期是同时的，测试要模拟的正是这件事，而不是"只删一边"。
    if hasattr(store, "client"):
        ttl_left = await store.client.ttl(store.key(owner, sid_own))
        checker.check(
            "Redis 已给会话设 TTL",
            0 < ttl_left <= getattr(store, "ttl_seconds", 0),
            f"{ttl_left}s / 上限 {getattr(store, 'ttl_seconds', 0)}s",
        )
        await store.client.delete(store.key(owner, sid_own))
    conn = connect()
    try:
        conn.execute(
            "update cs_session set expires_at=? where session_id=?",
            ("2000-01-01 00:00:00", key),
        )
        conn.commit()
    finally:
        conn.close()

    out = await ask("那这单呢？", session_id=sid_own)
    checker.check("过期后 → 不继承", case_ids[0] not in out["answer"], out["answer"][:40])

    # 14. 上轮引用只落编号：evidence_id 有值，条款正文不进会话
    checker.check(
        "上轮 evidence_id 已落会话",
        bool(row and row["prev_evidence_ids"] not in ("", "[]")),
        (row["prev_evidence_ids"] if row else "无行")[:40],
    )

    # 15. 工作记忆用完即焚：内存 saver 不落盘，但仍然会按 thread_id 攒字典，
    #     所以"没写到磁盘"不等于"没泄漏"。这里验的是 run 结束后真的被删掉了。
    #     先数 storage 再 aget_state —— 后者会为不存在的 thread 建一个空槽位，
    #     先数就不会被自己的探测动作污染。
    storage = getattr(svc.graph.checkpointer, "storage", None)
    live = {tid: snap for tid, snap in (storage or {}).items() if snap}
    checker.check(
        "checkpointer 不随提问累积",
        len(live) == 0,
        f"{len(live)} 个有内容的 thread" if storage is not None else "该后端不暴露 storage",
    )

    snap = await svc.graph.aget_state({"configurable": {"thread_id": out["run_id"]}})
    checker.check(
        "run 结束后工作记忆已释放",
        not snap.values,
        f"残留字段 {list(snap.values)}" if snap.values else "已空",
    )

    avg = sum(tool_calls) / max(1, len(tool_calls))
    checker.check("平均工具调用 ≤5", avg <= 5, f"{avg:.1f} 次/轮")

    print(f"\n  模型：{args.model}　记忆：{args.memory}　问句：{len(tool_calls)} 轮")
    return 1 if checker.report() else 0


async def _run(argv: list[str] | None = None) -> int:
    """外壳只做一件事：跑完关掉 Redis 连接，并清掉本次写在 `cs:test:` 下的键
    （不把测试会话留在真实库里）。

    客服 checkpointer 已是纯内存版，没有连接需要关，也就没有"不关会卡住解释器
    关停"的问题——那条 `_CLOSERS` 机制随客服改内存后一并去掉了。

    另外：自测默认不上报。key 配好之后，一次自测会产生几十个假会话的 span，
    混进真实客服流里会让"这周客服答错了哪些"变得无法归因。
    """
    from app.observability.tracing import silence_for_tests

    silence_for_tests()
    try:
        return await main(argv)
    finally:
        for client in _REDIS:
            from app.check.redis_store import aclose_redis

            try:
                keys = [k async for k in client.scan_iter(match=f"{TEST_PREFIX}*", count=200)]
                if keys:
                    await client.delete(*keys)
            except Exception:
                pass                        # 清理失败不影响测试结论
            finally:
                await aclose_redis(client)


if __name__ == "__main__":
    sys.exit(asyncio.run(_run()))
