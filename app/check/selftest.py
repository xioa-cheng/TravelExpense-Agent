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
import json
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
    """确定性假模型：按任务标记给出"模型会怎么选"的合理回答，不做真推理。

    反转后它必须支持 function calling，否则自测会全部落到降级路径，
    测不到"模型自选工具"这条主线。这里的选法刻意与旧的 plan_required 不一样
    （例如 status 只调 get_case 不调 timeline），这样一旦主路径没生效、
    走了降级，断言就会失败——用差异反过来证明新路径确实在跑。
    """

    intent_table = {"需要我做什么": "status", "帮我看看": "status", "随便看看": "unclear"}

    async def achat_json(self, messages: list[dict], *, temperature: float = 0.0) -> dict:
        system = messages[0]["content"]
        user = messages[-1]["content"]
        if "[TASK:INTENT]" in system:
            for key, value in self.intent_table.items():
                if key in user:
                    return {"intent": value, "city": "", "days": 0, "reply": ""}
            # 关键词规则给 hint，stub 顺着 hint 判；含糊到没 hint 就判闲聊
            import re as _re
            m = _re.search(r"规则线索=(\w+)", user)
            hint = m.group(1) if m else ""
            if hint in ("status", "compare", "rule_check", "policy_qa", "mixed"):
                return {"intent": hint, "city": "", "days": 0, "reply": ""}
            return {"intent": "chitchat", "city": "", "days": 0,
                    "reply": "我只做只读核查，给我单号就能帮你查。"}
        if "[TASK:OBSERVE]" in system:
            # 模型判"够不够"：stub 一律认为够（验证的是图能跑通，不是判断力）
            return {"enough": True, "reason": "stub 认为已够"}
        return {}

    async def achat_with_tools(
        self, messages: list[dict], tools: list[dict], *, temperature: float = 0.0
    ) -> dict:
        import json as _json
        system = messages[0]["content"]
        user = messages[-1]["content"]
        if "[TASK:PLAN]" not in system:
            return {"content": "", "tool_calls": []}
        try:
            payload = _json.loads(user)
        except (ValueError, TypeError):
            return {"content": "", "tool_calls": []}
        intent = str(payload.get("intent") or "")
        cases = list(payload.get("可用单号") or [])
        calls: list[dict] = []

        def add(name: str, args: dict) -> None:
            calls.append({"id": f"stub_call_{len(calls)}", "name": name, "arguments": args})

        # stub 的"自主选择"：status 只查 get_case（与降级路径的 3 项不同），
        # 专门用来证明走的是模型自选分支。
        if intent in ("status", "compare", "rule_check", "mixed"):
            for case_no in cases:
                add("get_case", {"case_no": case_no})
                if intent in ("rule_check", "mixed"):
                    add("check_rules", {"case_no": case_no})
        if intent in ("policy_qa", "mixed"):
            add("search_policy", {"query": str(payload.get("本轮问题") or "差旅报销")})
        return {"content": "", "tool_calls": calls}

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
        # L0：有单号 + 只有状态词，规则就能定，这一次不该请模型判意图
        checker.check(f"L0 锁定 {case_no}", out["intent_how"] == "l0_rule", out["intent_how"])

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

    # 7. 闲聊 → 一句自然回应，不去查库。
    #    这里刻意不绑定具体措辞：原断言要求出现"只读核查"四个字，等于把模型的
    #    用词当成了契约——它换成"我可以帮你查进度"就误报。要验的是"判对了、
    #    没查库、没白屏、没说'查不到'"，这三件事才是不该退让的。
    out = await ask("你好")
    checker.check(
        "闲聊 → 自然回应且不查库",
        out["intent"] == "chitchat" and out["tool_calls"] == 0
        and len(out["answer"]) >= 8 and "查不到" not in out["answer"],
        f"{out['intent']}/{out['intent_how']} {out['answer'][:40]}",
    )

    # 7b. 元问题（L1）：问"我们聊过什么"必须照实复述，绝不能说"看不到"
    sid_meta = f"S-selftest-meta-{int(time.time() * 1000)}"
    await ask(f"{case_ids[0]} 现在到哪一步了？", session_id=sid_meta)
    out = await ask("我上次和你说什么了？", session_id=sid_meta)
    checker.check(
        "元问题 → 复述上一轮而非否认记忆",
        out["intent"] == "meta" and out["intent_how"] == "l1_meta"
        and case_ids[0] in out["answer"] and "看不到" not in out["answer"],
        f"{out['intent']}/{out['intent_how']} {out['answer'][:50]}",
    )

    # 7c. 元问题（L1）：问"调了哪些工具"按 cs_evidence 反查，说人话不吐内部名
    sid_tool = f"S-selftest-tool-{int(time.time() * 1000)}"
    await ask(f"{case_ids[0]} 现在到哪一步了？", session_id=sid_tool)
    out = await ask("你上次调用了哪些工具？", session_id=sid_tool)
    checker.check(
        "元问题 → 说出上次的工具",
        out["intent"] == "meta" and "查单据状态" in out["answer"] and "get_case" not in out["answer"],
        out["answer"][:60],
    )

    # 7c-2. 连问两次历史不能套娃：第二轮必须跳过上一轮的复述，回到实质内容
    sid_nest = f"S-selftest-nest-{int(time.time() * 1000)}"
    await ask(f"{case_ids[0]} 现在到哪一步了？", session_id=sid_nest)
    await ask("我上次和你说什么了？", session_id=sid_nest)
    out = await ask("之前我问你哪些东西了？", session_id=sid_nest)
    checker.check(
        "连问历史 → 不套娃复述",
        out["intent"] == "meta"
        and out["answer"].count("我答的是") <= 1   # 套娃会让"我答的是"出现两次以上
        and case_ids[0] in out["answer"],
        f"{out['intent']}/{out['intent_how']} {out['answer'][:70]}",
    )

    # 7c-3. 中间夹一轮"问历史"，再问"调了什么工具"，仍要答出查过的工具
    sid_tool2 = f"S-selftest-tool2-{int(time.time() * 1000)}"
    await ask(f"{case_ids[0]} 现在到哪一步了？", session_id=sid_tool2)
    await ask("我刚才说什么了", session_id=sid_tool2)
    out = await ask("你上次调用了哪些工具", session_id=sid_tool2)
    checker.check(
        "夹问历史后问工具 → 仍答出查库工具",
        out["intent"] == "meta" and "查单据状态" in out["answer"],
        f"{out['intent']}/{out['intent_how']} {out['answer'][:60]}",
    )

    # 7c-4. 只有寒暄时问历史：不把"你好"当成上次聊的正事，直接引导
    sid_hello = f"S-selftest-hello-{int(time.time() * 1000)}"
    await ask("你好", session_id=sid_hello)
    out = await ask("历史对话", session_id=sid_hello)
    checker.check(
        "寒暄后问历史 → 说明只有寒暄并引导",
        out["intent"] == "meta" and out["intent_how"] == "l1_meta"
        and "看不到" not in out["answer"]
        and "还没聊到" in out["answer"] and "你问的是「你好」" not in out["answer"],
        f"{out['intent']}/{out['intent_how']} {out['answer'][:60]}",
    )

    # 7e. 无单号问制度：直接答制度，不能反过来追单号（"问 A 答 B"）
    out = await ask("住宿超标了能报吗")
    checker.check(
        "无单号问制度 → 答制度不追问单号",
        out["intent"] == "policy_qa" and "请把要查的单号" not in out["answer"],
        f"{out['intent']}/{out['intent_how']} {out['answer'][:40]}",
    )

    # 7d. 含糊：不管判成 unclear 还是 chitchat，都必须给引导、不查库、不许说"查不到"。
    #     真模型对"随便看看"会摇摆（有的判含糊、有的判闲聊），两者体验都成立，
    #     所以这里验体验、不验标签；L4 的固定话术另用确定性用例单测（见第 16 项）。
    out = await ask("随便看看")
    checker.check(
        "含糊 → 给引导且不查库",
        out["intent"] in ("unclear", "chitchat") and out["tool_calls"] == 0
        and len(out["answer"]) >= 8 and "查不到" not in out["answer"],
        f"{out['intent']}/{out['intent_how']} {out['answer'][:30]}",
    )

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

    # 13.5 轮数封顶：连续 7 轮之后，热存与冷备的轮数必须一致且不超过 6。
    # 这是一条真实的回归：`service._save` 曾经把**未截断**的 turns 交给
    # RedisSessionStore——SQLite 在内部切了、Redis 拿原来那份写，于是第 7 轮起
    # Redis=7、第 8 轮 8……一直涨，与冷备永远对不上。断言放在这里，是因为
    # 它只能通过"连续多轮 + 两个后端都看一眼"才暴露，单轮用例照不出来。
    sid_cap = f"S-selftest-cap-{int(time.time() * 1000)}"
    for _ in range(7):
        await ask(f"{case_ids[0]} 到哪了？", session_id=sid_cap)
    key_cap = session_key(owner, sid_cap)
    conn = connect()
    try:
        cap_row = conn.execute("select turns from cs_session where session_id=?", (key_cap,)).fetchone()
        n_cold = len(json.loads(cap_row["turns"])) if cap_row and cap_row["turns"] else 0
    finally:
        conn.close()
    checker.check("多轮后冷备封顶 ≤6", n_cold <= 6, f"{n_cold} 条")
    if hasattr(store, "client"):
        raw = await store.client.get(store.key(owner, sid_cap))
        n_hot = len(json.loads(raw)["turns"]) if raw else 0
        checker.check("热存与冷备轮数一致", n_hot == n_cold, f"Redis {n_hot} / SQLite {n_cold}")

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

    # 16. 分层判定的边界（纯函数，直接喂句子，不依赖模型）
    from app.check.text import high_confidence, is_meta_question

    layered = [
        ("有单号+状态词 → 直接定", high_confidence("SMOKE001 到哪了", ["SMOKE001"]), "status"),
        ("有单号+规则词 → 直接定", high_confidence("SMOKE001 有没有超标的问题", ["SMOKE001"]), "rule_check"),
        ("规则词+制度词 → mixed", high_confidence("SMOKE001 有没有超标，按制度能报吗", ["SMOKE001"]), "mixed"),
        ("无单号+制度词 → policy_qa", high_confidence("住宿超标了还能不能报销？", []), "policy_qa"),
        ("无单号+口语'能报' → policy_qa", high_confidence("住宿超标了能报吗", []), "policy_qa"),
        ("无单号但有指代 → 上抛要单号", high_confidence("我这单能报吗", []), None),
        ("无单号无信号 → 上抛模型", high_confidence("帮我看看", []), None),
        ("问候 → 上抛模型", high_confidence("你好", []), None),
    ]
    for name, got, want in layered:
        checker.check(name, got == want, f"{got} / 期望 {want}")

    meta_probe = [
        ("问历史 → meta", is_meta_question("我上次和你说什么了", []), True),
        ("问工具 → meta", is_meta_question("你上次调用了哪些工具", []), True),
        ("'历史对话' → meta", is_meta_question("历史对话", []), True),
        ("'我跟你说什么了' → meta", is_meta_question("我跟你说什么了", []), True),
        ("'你说啥了' → meta", is_meta_question("你说啥了", []), True),
        ("'之前我问你哪些东西' → meta", is_meta_question("之前我问你哪些东西了", []), True),
        ("'我问过你什么' → meta", is_meta_question("我问过你什么", []), True),
        ("业务追问含'上次' → 不是 meta", is_meta_question("上次说的那张单到哪了", []), False),
        ("业务提问含'跟我说' → 不是 meta", is_meta_question("跟我说道说道啥叫超标", []), False),
        ("业务提问含'之前' → 不是 meta", is_meta_question("之前问过超标标准，能不能报", []), False),
        ("有单号 → 不是 meta", is_meta_question("还记得 SMOKE001 吗", ["SMOKE001"]), False),
    ]
    for name, got, want in meta_probe:
        checker.check(name, got == want, f"{got} / 期望 {want}")

    # 对话段截断方向：预算不足时必须丢最老的，不能丢最新一轮。
    # 守的是 fit() 从末尾截的陷阱——user 消息里对话按"老→新"排列，
    # 从末尾截会砍掉"刚才说的话"，表现就像突然失忆。
    from app.check.context import BUDGETS, UNDERSTAND_WINDOW, _history_block, ctx_understand

    long_turns = [
        {"q": f"第{i}轮问题：SMOKE00{i} 现在到哪一步了", "a": f"第{i}轮答案：单据处于申报状态"}
        for i in range(1, 5)
    ]
    block = _history_block(long_turns, 200)
    checker.check(
        "对话超预算 → 丢最老留最新",
        "第4轮" in block and "第1轮" not in block and len(block.encode("utf-8")) <= 200,
        f"装入 {block.count('问：')} 轮 / {len(block.encode('utf-8'))} 字节",
    )
    msg = ctx_understand(
        "住宿超标了还能不能按标准报销，" * 8,
        long_turns,
        {"case_nos": ["SMOKE001"]},
        last_answer="结论" * 60,
        prev_clauses=[f"第{i}条" for i in range(1, 8)],
        hint="规则线索=rule_check(命中3)",
    )
    body = msg[1]["content"]
    checker.check(
        "极端输入不超预算、不被整体截断",
        len(body.encode("utf-8")) <= BUDGETS["understand"]
        and "已截短" not in body
        and UNDERSTAND_WINDOW == 4
        and "第4轮" in body,
        f"{len(body.encode('utf-8'))} / {BUDGETS['understand']} 字节",
    )

    # L4 固定话术：直接喂一个"判成 unclear 并自带一句自编话术"的假模型，
    # 验的是"节点会不会丢掉模型那句、换成固定三选项"。用确定性用例而不用真模型，
    # 是因为真模型对"随便看看"时判含糊时判闲聊，靠它验这条测试会飘。
    from app.check.nodes.understand import make_understand

    class _UnclearModel:
        async def achat_json(self, messages, *, temperature: float = 0.0) -> dict:
            return {"intent": "unclear", "city": "", "days": 0, "reply": "我自编的一句"}

    probe = await make_understand(_UnclearModel())(
        {"question": "随便看看", "session": {}, "budget": {"llm_left": 5}}
    )
    checker.check(
        "判成 unclear → 用固定选项而非模型话术",
        probe["intent"] == "unclear"
        and "查单据状态与卡点" in probe["answer_text"]
        and "我自编的一句" not in probe["answer_text"]
        and probe["verdict"] == "need_user_input",
        probe["answer_text"][:24].replace("\n", " "),
    )

    # 17. 模型自选工具的安全闸门（纯函数，直接喂"模型的输出"，不依赖模型）
    from app.check.planner_model import normalize_calls

    budget_probe = {"cases_left": 5, "tool_calls_left": 18}
    fake_calls = [
        {"name": "get_case", "arguments": {"case_no": case_ids[0], "state": "hack"}},
        {"name": "delete_case", "arguments": {"case_no": case_ids[0]}},
        {"name": "get_case", "arguments": {"case_no": "FAKE9999"}},
        {"name": "search_policy", "arguments": {"query": "住宿标准"}},
        {"name": "get_case", "arguments": {"case_no": case_ids[0]}},
    ]
    tasks, probe_gaps, _ = normalize_calls(fake_calls, [case_ids[0]], budget_probe)
    tool_names = [t["tool"] for t in tasks]
    checker.check(
        "模型选白名单外工具被拦",
        "delete_case" not in tool_names and any("不在白名单" in g for g in probe_gaps),
        str(tool_names),
    )
    checker.check(
        "模型编单号被拦",
        all(str(t["args"].get("case_no", "")) != "FAKE9999" for t in tasks)
        and any("FAKE9999" in g for g in probe_gaps),
        str(probe_gaps),
    )
    checker.check(
        "模型多塞的参数被剥掉",
        all("state" not in t["args"] for t in tasks),
        str([t["args"] for t in tasks]),
    )
    checker.check(
        "同参数重复调用被合并",
        len([t for t in tasks if t["tool"] == "get_case" and t["args"].get("case_no") == case_ids[0]]) == 1,
        str(tool_names),
    )
    checker.check(
        "模型自选路径确实生效（status 只查 1 项）",
        any(n == 1 for n in tool_calls[:3]),
        f"前3轮工具数 {tool_calls[:3]}",
    )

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
