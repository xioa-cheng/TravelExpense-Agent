# -*- coding: utf-8 -*-
"""缺陷修复的回归探针：每条对应 Bug 检查报告里的一个编号，逐条实测而非读码。

    python scripts/probe_bugfixes.py

覆盖：
  1  并发提交同一决定 → 只允许 1 个 200，其余 409，且单据停在 N2（不再被推进）
  2  预算截断 → planner 按单裁 + 记账，observer / answer 的过滤能把它带到答案里
  3  call_llm 并发 → FAILED 标记落在真正失败的那条记录上
  4  未知 action → 400 invalid_action，既不推进也不留痕
  5  N7 状态语义 → 无论是否赶上本批，状态都是"已批准待付款"
  6  Semaphore / 连接池按事件循环隔离 → 跨 asyncio.run 不复用，且弱引用表不累积

写的是真实 app（真图、真库、真 checkpointer），只在探针 1 里跑一条完整决定；
探针 2/3/5 直接调节点函数与工具，不花模型调用。
"""

from __future__ import annotations

import asyncio
import gc
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.observability.tracing import silence_for_tests

silence_for_tests()          # 探针会造单据：默认不上报

import httpx
import uvicorn

from app.llm.llm_client import _SEMAPHORES, _ASYNC_CLIENTS, _semaphore

PREFIX = f"PRB{int(time.time()) % 100000}"
EMP = {"X-Employee-Id": "E1001", "X-Role": "employee"}

_results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  {detail}" if not ok and detail else ""))


async def wait_started(server: uvicorn.Server, timeout: float = 60.0) -> None:
    deadline = time.perf_counter() + timeout
    while not server.started:
        if time.perf_counter() > deadline:
            raise RuntimeError("uvicorn 未能在 60s 内启动")
        await asyncio.sleep(0.05)


async def probe_http(base: str) -> None:
    """探针 1 / 4：走真实 HTTP 边界。"""
    async with httpx.AsyncClient(base_url=base, timeout=120.0) as client:
        # ---- 1 并发提交 ---------------------------------------------------
        case_id = f"{PREFIX}A"
        r = await client.post("/cases", headers=EMP, json={
            "case_id": case_id, "employee_id": "E1001", "trip_task": "探针",
            "trip_location": "太原", "trip_time": "2026-12-08",
            "estimated_cost_cents": 800000, "amount_cents": 800000,
            "projects": ["P101"], "submitted_materials": ["票据"],
        })
        assert r.status_code == 200, r.text
        body = {"node": "N1", "role": "部门负责人", "action": "approved",
                "fields": {}, "note": "并发探针"}

        responses = await asyncio.gather(*[
            client.post(f"/cases/{case_id}/decisions", headers=EMP, json=body)
            for _ in range(4)
        ])
        codes = [r.status_code for r in responses]
        reasons = [r.json().get("code") for r in responses]
        ok_body = next(r.json() for r in responses if r.status_code == 200)
        check("1 并发 4 个相同提交：恰好 1 个 200", codes.count(200) == 1, f"{codes}")
        check("1 其余 3 个被 409 拒绝（busy / state_conflict）",
              codes.count(409) == 3 and all("busy" in (c or "") or "conflict" in (c or "")
                                            for c in reasons if c),
              f"{list(zip(codes, reasons))}")

        # 200 那个响应直接带着"下一问"：停在 N2 才算只推进了一格
        check("1 单据停在 N2（等员工提交）",
              (ok_body.get("pending") or {}).get("node") == "N2", str(ok_body.get("pending")))
        state = (await client.get(f"/cases/{case_id}", headers=EMP)).json()
        check("1 状态未被错误推进（不是暂停/未获准）",
              state["status"] == "申报" and "未获准" not in str(state.get("current_pending_role")),
              f"{state['status']} / {state.get('current_pending_role')}")
        events, decisions = await asyncio.to_thread(db_counts, case_id)
        check("1 留痕恰好 2 条（建单 + N1），人工决定 1 行",
              events == 2 and decisions == 1, f"events={events} decisions={decisions}")

        # ---- 4 未知动作 ---------------------------------------------------
        other = f"{PREFIX}B"
        await client.post("/cases", headers=EMP, json={
            "case_id": other, "employee_id": "E1001", "trip_task": "探针",
            "trip_location": "太原", "trip_time": "2026-12-08",
            "estimated_cost_cents": 100, "amount_cents": 100,
            "projects": ["P101"], "submitted_materials": ["票据"],
        })
        r = await client.post(f"/cases/{other}/decisions", headers=EMP, json={
            "node": "N1", "role": "部门负责人", "action": "acpprove", "fields": {}, "note": ""})
        check("4 未知动作 400 invalid_action",
              r.status_code == 400 and r.json().get("code") == "invalid_action", r.text[:160])
        check("4 400 里给出允许集合",
              bool(r.json().get("allowed")) and "approved" in r.json().get("allowed", []), r.text[:160])
        after = (await client.get(f"/cases/{other}", headers=EMP)).json()
        events, decisions = await asyncio.to_thread(db_counts, other)
        check("4 未知动作既不推进也不留痕",
              after["status"] == "申报" and events == 1 and decisions == 0,
              f"{after['status']} events={events} decisions={decisions}")


def db_counts(case_id: str) -> tuple[int, int]:
    import sqlite3

    conn = sqlite3.connect(PROJECT_ROOT / "reimbursement.db")
    try:
        events = conn.execute("SELECT COUNT(*) FROM case_event WHERE case_id=?",
                              (case_id,)).fetchone()[0]
        decisions = conn.execute("SELECT COUNT(*) FROM human_decision WHERE case_id=?",
                                 (case_id,)).fetchone()[0]
        return events, decisions
    finally:
        conn.close()


async def probe_planner() -> None:
    """探针 2：预算不足时按单裁，并把"谁没查"一路带到 observer 的 gaps。"""
    from app.check.nodes.observer import make_observer
    from app.check.nodes.planner import make_planner
    from app.check.state import budget_init

    state = {
        "intent": "status",
        "entities": {"case_nos": ["C001", "C002", "C003", "C004", "C005", "C006"]},
        "question": "C001..C006 现在什么进度？",
        "budget": budget_init(),          # 跟着 config.yaml 走，不在这里另写一份
        "plan_version": 0, "gaps": [], "trace": [],
    }
    check("2 配置自洽：tool_calls 够 cases×3",
          state["budget"]["tool_calls_left"] >= state["budget"]["cases_left"] * 3,
          f"{state['budget']}")

    out = await make_planner(None)(state)
    covered = {t["args"].get("case_no") for t in out["plan"]}
    check("2 计划覆盖 5 张单（cases=5 生效）", len(covered) == 5, str(sorted(covered)))
    check("2 未查单号在 gaps 里且带原因",
          any("C006" in g and ("预算" in g or "本轮最多核对" in g) for g in out["gaps"]),
          str(out["gaps"]))

    # observer 只保留"预算/单量上限"类 gaps，要确认它认得这条新措辞
    results = {t["task_id"]: {"ok": True, "summary": "", "facts": {"case_no": t["args"]["case_no"]},
                              "items": [], "evidence_id": "", "error_class": ""}
               for t in out["plan"]}
    obs = await make_observer()({"intent": "status", "plan": out["plan"], "results": results,
                                 "budget": out["budget"], "gaps": out["gaps"], "trace": []})
    check("2 verdict=enough（缺的单不在 plan 里，不算 missing）", obs["verdict"] == "enough", obs["verdict"])
    check("2 gaps 穿过 observer 未被清空",
          any("C006" in g for g in obs["gaps"]), str(obs["gaps"]))
    check("2 answer 的过滤规则能取到同一条",
          any("本轮最多核对" in g or "预算" in g for g in obs["gaps"]), str(obs["gaps"]))

    # 工具预算比单量更紧时，措辞要换成"预算不够"，而不是谎称"本轮最多核 5 张"
    tight = dict(state, budget={**budget_init(), "tool_calls_left": 12}, gaps=[], trace=[])
    tight_out = await make_planner(None)(tight)
    check("2 预算更紧时按预算裁并说明原因",
          len({t["args"].get("case_no") for t in tight_out["plan"]}) == 4
          and any("预算" in g for g in tight_out["gaps"]), str(tight_out["gaps"]))


async def probe_llm_calls() -> None:
    """探针 3：并发两条 call_llm，失败标记必须落在自己那行。"""
    from app.graph.tools._common import call_llm

    class Boom:
        async def achat(self, messages):
            await asyncio.sleep(0.01)
            raise RuntimeError("A-tool-boom")

    class Slow:
        async def achat(self, messages):
            await asyncio.sleep(0.05)
            return "ok"

    ctx: dict = {"llm_calls": []}

    async def failing():
        try:
            await call_llm(ctx, Boom(), "N3.check_duplicate", "语义比对")
        except RuntimeError:
            pass

    await asyncio.gather(failing(), call_llm(ctx, Slow(), "N3.explain_rule", "制度解释"))
    duplicate = [c for c in ctx["llm_calls"] if "check_duplicate" in c]
    explain = [c for c in ctx["llm_calls"] if "explain_rule" in c]
    check("3 失败标记落在真正失败的那行",
          duplicate and "FAILED" in duplicate[0] and "A-tool-boom" in duplicate[0], str(ctx["llm_calls"]))
    check("3 成功的工具不被标成失败", explain and "FAILED" not in explain[0], str(ctx["llm_calls"]))


async def probe_n7() -> None:
    """探针 5：N7 的状态与是否赶上批次无关。"""
    from app.graph.nodes.n7_batch import n7

    # 2026-12-08 是周二；本地 10:00 = UTC 02:00，赶得上 13:00 截单
    in_batch = await n7({"approval_timestamp": datetime(2026, 12, 8, 2, 0)})
    missed = await n7({"approval_timestamp": datetime(2026, 12, 8, 10, 0)})
    check("5 赶上批次：状态仍是已批准待付款", in_batch["status"] == "已批准待付款", in_batch["status"])
    check("5 错过批次：状态也是已批准待付款", missed["status"] == "已批准待付款", missed["status"])
    check("5 批次判定未被改坏",
          in_batch["payment_batch_eligible"] is True and missed["payment_batch_eligible"] is False,
          f"{in_batch['payment_batch_eligible']} / {missed['payment_batch_eligible']}")
    check("5 错过批次用 pending_role 表达排下一批",
          "排下一批" in missed["current_pending_role"], missed["current_pending_role"])


def probe_loop_isolation() -> None:
    """探针 6：两次 asyncio.run 拿到不同的 Semaphore，且弱引用表自己清空。"""

    async def grab() -> object:
        return _semaphore()

    first = asyncio.run(grab())
    second = asyncio.run(grab())
    check("6 不同事件循环不复用同一个 Semaphore", first is not second)
    gc.collect()
    check("6 循环回收后弱引用表不累积",
          len(_SEMAPHORES) == 0 and len(_ASYNC_CLIENTS) == 0,
          f"sem={len(_SEMAPHORES)} client={len(_ASYNC_CLIENTS)}")


async def main() -> int:
    from app.main import app

    port = 8732
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    await wait_started(server)
    try:
        await probe_http(f"http://127.0.0.1:{port}")
    finally:
        server.should_exit = True
        await task

    await probe_planner()
    await probe_llm_calls()
    await probe_n7()

    cleanup()

    passed = sum(1 for _, ok, _ in _results if ok)
    print(f"\n结果：{passed} 通过 / {len(_results) - passed} 失败")
    if passed != len(_results):
        for name, ok, detail in _results:
            if not ok:
                print(f"  - {name} {detail}")
        return 1
    return 0


def cleanup() -> None:
    """按 id 清探针单据（含 checkpointer 线程），不留"并发"垃圾。"""
    import sqlite3

    ids = [f"{PREFIX}A", f"{PREFIX}B"]
    conn = sqlite3.connect(PROJECT_ROOT / "reimbursement.db")
    try:
        for table in ("case_event", "case_attachment", "pending_issue", "human_decision",
                      "tool_trace", "rag_trace", "reimbursement_case"):
            conn.executemany(f"DELETE FROM {table} WHERE case_id=?", [(i,) for i in ids])
        conn.commit()
    finally:
        conn.close()

    ck = sqlite3.connect(PROJECT_ROOT / "checkpoint.db")
    try:
        for table in [r[0] for r in ck.execute("SELECT name FROM sqlite_master WHERE type='table'")]:
            cols = [r[1] for r in ck.execute(f"PRAGMA table_info({table})")]
            if "thread_id" in cols:
                ck.executemany(f"DELETE FROM {table} WHERE thread_id=?", [(i,) for i in ids])
        ck.commit()
    finally:
        ck.close()
    print(f"探针数据已清理：{ids}")


if __name__ == "__main__":
    # 必须在起主事件循环之前跑：探针 6 要连续调用两次 asyncio.run
    probe_loop_isolation()
    sys.exit(asyncio.run(main()))
