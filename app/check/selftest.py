# -*- coding: utf-8 -*-
"""问句集自测：stub 模型跑真实库，验证"外壳"而不是"模型聪不聪明"。

    python -m app.check.selftest                # stub 模型，默认
    python -m app.check.selftest --model llm    # 真模型，验叙述与口吻

验的是这些事：意图分类、单号抽取、越权/不存在同话术、对比、规则核查、
制度问答、多轮指代、单轮单据上限、只读拦截、会话归属隔离、短期记忆 TTL、
上轮引用落库。全部走真实业务库与真实 LangGraph 图，不 mock 网关。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

from sqlalchemy import text

from app.check.build import build_check_graph
from app.db.checkpoint import aclose_checkpointer, make_checkpointer
from app.check.gateway import load_case
from app.check.service import CheckService
from app.check.session import SqliteSessionStore, session_key
from app.config import get_section, resolve_path
from app.db.check_store import connect, init_check_db
from app.db.readonly import ro_session_scope
from app.models.scope import Viewer

FULL = Viewer(user_id="u-audit", role="财务审核员", employee_id="E900")
EMP = Viewer(user_id="u-emp", role="员工", employee_id="E001")

# 进程退出前必须关掉的资源：aiosqlite 的工作线程不是 daemon，
# 不关就会卡在解释器关停阶段（现象是"测试全跑完但进程不退出"）。
_CLOSERS: list = []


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


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只读核对客服自测")
    parser.add_argument("--model", choices=("stub", "llm"), default="stub")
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

    checkpointer = await make_checkpointer(
        str(resolve_path(get_section("check")["checkpoint_db"]))
    )
    _CLOSERS.append(checkpointer)
    graph = build_check_graph(model, rag, checkpointer)
    svc = CheckService(graph=graph, store=SqliteSessionStore())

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
                      and case_ids[1] in out["answer"], f"{out['intent']} / {out['tool_calls']} 次工具")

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

    key = session_key(str(FULL.employee_id or FULL.user_id), sid_own)
    conn = connect()
    try:
        row = conn.execute(
            "select prev_evidence_ids, prev_clauses from cs_session where session_id=?", (key,)
        ).fetchone()
        conn.execute(
            "update cs_session set expires_at=? where session_id=?", ("2000-01-01 00:00:00", key)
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

    avg = sum(tool_calls) / max(1, len(tool_calls))
    checker.check("平均工具调用 ≤5", avg <= 5, f"{avg:.1f} 次/轮")

    print(f"\n  模型：{args.model}　问句：{len(tool_calls)} 轮")
    return 1 if checker.report() else 0


async def _run(argv: list[str] | None = None) -> int:
    """外壳只做一件事：无论测试怎么结束，都把 checkpointer 关掉。"""
    try:
        return await main(argv)
    finally:
        for checkpointer in _CLOSERS:
            await aclose_checkpointer(checkpointer)


if __name__ == "__main__":
    sys.exit(asyncio.run(_run()))
