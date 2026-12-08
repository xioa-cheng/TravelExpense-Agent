# -*- coding: utf-8 -*-
"""直接在后端代码层跑通 LangGraph 图流程（跳过 HTTP、不连业务库）。

    python scripts/try_graph.py            # 跑全部案例
    python scripts/try_graph.py C001       # 只跑一笔

用临时 AsyncSqliteSaver 存 checkpoint，按 thread_id=case_id 隔离；
人工卡点由脚本自动喂 Command(resume=...) 模拟，打印每步节点/角色/决定和最终状态。
全流程 async：图用 ainvoke，saver 用异步版（与线上同一条执行路径）。
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.observability.tracing import silence_for_tests

silence_for_tests()          # 冒烟默认不上报

from langgraph.types import Command

from app.db.checkpoint import aclose_checkpointer, make_checkpointer
from app.graph.build import build_graph
from app.llm.llm_client import LLMClient
from app.rag.rag_service import RagService
from app.timeutil import to_utc_naive

# 每笔案例：金额(分)、项目、是否超标、备注、N6 批准时刻
CASES = {
    "C001": dict(amount=56_000, projects=("P101",), over=False, note="", at="2026-09-11T10:00:00"),
    "C003": dict(amount=433_000, projects=("P101", "P102"), over=False, note="", at="2026-09-11T10:00:00"),
    "C005": dict(amount=238_600, projects=("P101",), over=True, note="住宿超标", at="2026-09-11T10:00:00"),
    "C007": dict(amount=98_000, projects=("P101",), over=False, note="", at="2026-09-11T16:00:00"),  # 16:00 错过截单
    "C010": dict(amount=845_000, projects=("P101",), over=False, note="", at="2026-09-11T10:00:00"),  # >5000 追加
}


def decide(node: str, role: str, case_id: str, at: str) -> dict:
    """模拟人工决定：按节点/角色自动给 action，不替业务规则做判断。"""
    if node == "N1":
        return {"action": "approved"}
    if node == "N2":
        return {"action": "submitted"}
    if node == "N3":
        return {"action": "pass"}
    if node == "N4":
        # C003 留一个缺口：P102 不确认 → N5 产生未决事项（带 RAG gap_basis）
        if case_id == "C003" and "P102" in role:
            return {"action": "pending"}
        return {"action": "confirm"}
    if node == "N5":
        return {"action": "ready"}
    if node == "N6":
        if "顾明岚" in role:
            return {"action": "approved"}
        # 时间契约同 HTTP：state 里的时间是 UTC，脚本喂的 at 是本地墙钟，先换算
        return {"action": "approved",
                "fields": {"at": to_utc_naive(datetime.fromisoformat(at))}}
    if node == "N8":
        return {"action": "paid", "fields": {"receipt": "R-001"}}
    raise AssertionError(f"未知人工卡点: {node}/{role}")


async def run_case(graph, case_id: str, spec: dict) -> dict:
    config = {"configurable": {"thread_id": case_id}}
    initial = {
        "case_id": case_id,
        "submitted_materials": ("票据", "住宿明细", "工作确认", "供餐声明"),
        "projects": spec["projects"],
        "missing_documents": (),
        "has_duplicate": False,
        "over_standard": spec["over"],
        "free_text_note": spec["note"],
        "amount_cents": spec["amount"],
        "trace": ["START"],
    }
    result = await graph.ainvoke(initial, config)
    print(f"\n=== {case_id} ===")
    for step in range(1, 30):
        interrupts = result.get("__interrupt__") or []
        if not interrupts:
            break
        iv = interrupts[0].value
        node, role = iv["node"], iv["role"]
        d = decide(node, role, case_id, spec["at"])
        print(f"  {step}. 卡点 {node}/{role} → {d['action']}")
        result = await graph.ainvoke(Command(resume=d), config)
    else:
        raise AssertionError(f"{case_id} 卡点超过 30 步")

    print(f"  结果: status={result.get('status')} calculated={result.get('calculated_cents')} "
          f"approved={result.get('approved_amount_cents')} batch={result.get('payment_batch_eligible')}")
    if result.get("rag_trace"):
        print(f"  RAG 轨迹: {[t['location'] for t in result['rag_trace']]}")
    if result.get("pending_issues"):
        print(f"  未决事项: {[i['gap'] for i in result['pending_issues']]}")
    print(f"  节点轨迹: {result.get('trace')}")
    return result


async def main() -> None:
    cases = sys.argv[1:] or list(CASES)
    for case_id in cases:
        if case_id not in CASES:
            raise SystemExit(f"未知案例 {case_id}，可选: {', '.join(CASES)}")

    tmp = tempfile.mkdtemp(prefix="try-graph-")
    checkpointer = await make_checkpointer(f"{tmp}/checkpoint.db")
    graph = build_graph(RagService(), LLMClient(), checkpointer)

    try:
        results = {cid: await run_case(graph, cid, CASES[cid]) for cid in cases}
    finally:
        await aclose_checkpointer(checkpointer)

    print("\n=== 关键断言 ===")
    if "C001" in results:
        assert results["C001"]["status"] == "已付款", results["C001"]["status"]
        print("C001 正常短途 → 已付款 OK")
    if "C003" in results:
        r = results["C003"]
        assert r["calculated_cents"] == 433_000 and r.get("approved_amount_cents") is None
        assert len(r["pending_issues"]) == 1 and r["pending_issues"][0]["gap_basis"]
        print("C003 calculated=433000 / approved=None / 一条 gap_basis OK")
    if "C005" in results:
        assert any(t.get("location", "").startswith("N3.explain_rule") for t in results["C005"]["rag_trace"])
        print("C005 N3 explain_rule 命中条款 OK")
    if "C007" in results:
        r = results["C007"]
        assert r["status"] == "已批准待付款" and not r["payment_batch_eligible"]
        print("C007 错过截单不进 N8 OK")
    if "C010" in results:
        assert results["C010"]["status"] == "已付款"
        print("C010 >5000 追加批准 → 已付款 OK")
    print("ALL GRAPH CHECKS PASSED")


if __name__ == "__main__":
    asyncio.run(main())
