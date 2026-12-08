# -*- coding: utf-8 -*-
"""演示数据：造出三张"讲得出故事"的单据。

为什么要这个脚本：界面做完之后，演示要讲的四句话各自都需要一种特定状态的单据——
- 「卡在 N3 是因为金额超标，模型调了三轮工具才判的」→ 需要一张**停在 N3**的单，
  且它的 tool_trace 里必须真的有 2 轮以上、末轮 FINISH，rag_trace 必须带 score；
- 「它引用了这两条制度」→ 需要 score 是新口径落库的（旧数据没有分数）；
- 「同一张单，财务看到待办、员工看到进度」→ 需要单据归属真人、且停在待办上。

手工点出来的单据既慢又容易漏，所以脚本化。**全部走真实 HTTP 接口**，
不直接写库：图状态在 checkpoint 里，手工写库会出现"列表有单、点进去没题可答"。

用法：
    python scripts/seed_demo.py            # 造数据
    python scripts/seed_demo.py --purge-junk   # 顺便列出 1 分钱的历史残留（只列不删）
    python scripts/seed_demo.py --purge-junk --apply   # 真把残留改归属到 TEST
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["LANGSMITH_TRACING"] = "false"

from app.observability.tracing import silence_for_tests  # noqa: E402

silence_for_tests()

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

# (case_id, 事由, 城市, 金额分, 是否超标, 停在哪)
DEMO_CASES: list[tuple[str, str, str, int, bool, str]] = [
    ("DEMO001", "住宿超标，需财务判定核减或例外", "北京", 800_000, True, "N3"),
    ("DEMO002", "常规差旅，等部门负责人确认行程", "太原", 120_000, False, "N1"),
    ("DEMO003", "跨部门联合出差，金额超过审批权限", "上海", 560_000, False, "N6add"),
    # 暂停：N1 直接否决。全库一条都没有，而「暂停」是视觉权重最高的炭黑徽章，
    # 没有样本就等于这条设计主张永远无法在投屏上被验证
    ("DEMO004", "行程未获准，单据暂停", "广州", 320_000, False, "PAUSE"),
]

PREFER = {"N1": "approved", "N2": "submitted", "N3": "pass",
          "N4": "confirm", "N5": "ready", "N6": "approved", "N8": "paid"}


def purge(case_id: str) -> None:
    """清业务表 + checkpoint（同名单重建必须连图状态一起清，否则会静默跳步）。

    两个库的键名不同：业务表用 case_id，checkpoint 用 thread_id（值同样是单号）。
    """
    for path, column, tables in (
        (ROOT / "reimbursement.db", "case_id",
         ("reimbursement_case", "case_event", "human_decision",
          "tool_trace", "rag_trace", "pending_issue", "case_attachment")),
        (ROOT / "checkpoint.db", "thread_id", ("writes", "checkpoints")),
    ):
        con = sqlite3.connect(path)
        for table in tables:
            con.execute(f"delete from {table} where {column}=?", (case_id,))
        con.commit()
        con.close()


def list_junk(apply: bool) -> None:
    """1 分钱的历史残留：把归属改成 TEST，员工列表立刻干净，且完全可逆。

    不删是有意的：这批数据里有几条是历史验收留下的现场，删掉就再也对不上
    当时的报告。改归属既能清场，也能随时改回来。
    """
    con = sqlite3.connect(ROOT / "reimbursement.db")
    rows = con.execute(
        "select case_id, employee_id, status from reimbursement_case "
        "where estimated_cost_cents<=1 order by case_id"
    ).fetchall()
    print(f"\n[1 分钱历史残留] {len(rows)} 张")
    if rows:
        print("  例：", ", ".join(r[0] for r in rows[:8]), "…")
    if apply and rows:
        con.execute(
            "update reimbursement_case set employee_id='TEST' where estimated_cost_cents<=1"
        )
        con.commit()
        print("  已把归属改为 TEST（不删，可随时改回）")
    elif rows:
        print("  未改动。要清理加 --apply")
    con.close()


def hdr(ident: dict) -> dict[str, str]:
    return {
        "X-Employee-Id": ident["employee_id"],
        "X-User-Id": ident["employee_id"],
        "X-Role": ident["role"],
        "X-Projects": ",".join(ident.get("projects") or []),
    }


def drive(client: TestClient, case_id: str, pending: dict, stop_at: str,
          by_role: dict[str, dict]) -> tuple[dict, list[str]]:
    """从当前 pending 一路作答到 stop_at。返回 (最后的 pending, 经过的卡点)。"""
    seen: list[str] = []
    for _ in range(10):
        if not pending:
            break
        node, role = pending.get("node", ""), pending.get("role", "")
        seen.append(f"{node}/{role}")
        if node == stop_at:
            break
        if node == "N6" and stop_at == "N6add" and pending.get("question") == "是否追加批准？":
            break
        ident = by_role.get(role)
        if ident is None:
            print(f"  !! 卡点 {node} 的岗位「{role}」没有对应演示身份，停在原地")
            break
        action = PREFER.get(node)
        if stop_at == "PAUSE" and node == "N1":
            action = "rejected"          # 造一张暂停单：N1 否决即终态
        r = client.post(f"/cases/{case_id}/decisions", headers=hdr(ident), json={
            "node": node, "role": role, "action": action,
            "fields": {}, "note": "演示数据",
        })
        if r.status_code != 200:
            print(f"  !! {node} 作答失败 {r.status_code}: {str(r.json())[:120]}")
            break
        body = r.json()
        pending = body.get("pending") or {}
        if not pending:
            seen.append(f"终点:{body.get('status')}")
            break
    return pending, seen


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--purge-junk", action="store_true", help="列出 1 分钱残留（默认不删）")
    ap.add_argument("--apply", action="store_true", help="配合 --purge-junk，真改归属")
    args = ap.parse_args()

    with TestClient(app, raise_server_exceptions=False) as client:
        opts = client.get("/meta/options").json()
        by_role = {i["role_name"]: i for i in opts["identities"]}
        employee = by_role["员工"]

        for case_id, task, city, cents, over, stop_at in DEMO_CASES:
            purge(case_id)
            # DEMO001 是讲"多轮工具"的那张。注意实测结论：
            # 给一个"重复票据"疑点后，模型是在**第 1 轮并行**调了三个工具
            # （check_missing / check_duplicate / explain_rule），第 2 轮直接 FINISH。
            # 也就是 **3 次工具调用、2 轮**，不是"三轮迭代"。
            # 不要再试图堆疑点凑成三轮：并行调用是这个架构的优点，不是缺陷，
            # 演示台词应当改成"一轮并行查了三件事"，而不是让数据迁就台词。
            story = case_id == "DEMO001"
            r = client.post("/cases", headers=hdr(employee), json={
                "case_id": case_id, "employee_id": employee["employee_id"],
                "trip_task": task, "trip_location": city, "trip_time": "2026-12-15",
                "estimated_cost_cents": cents, "amount_cents": cents,
                "projects": ["P101"],
                "submitted_materials": ["发票", "行程单", "审批单"],
                "missing_documents": [], "has_duplicate": story,
                "over_standard": over, "free_text_note": "",
            })
            if r.status_code != 200:
                print(f"[{case_id}] 建单失败 {r.status_code}: {str(r.json())[:120]}")
                continue
            pending, seen = drive(client, case_id, r.json().get("pending") or {}, stop_at, by_role)

            detail = client.get(f"/cases/{case_id}", headers=hdr(by_role["财务审核员"])).json()
            traces = client.get(f"/cases/{case_id}/traces",
                                headers=hdr(by_role["财务审核员"])).json()
            tools = traces.get("tool_traces") or []
            hits = [h for rt in (traces.get("rag_traces") or []) for h in (rt.get("hits") or [])]
            scored = [h for h in hits if h.get("score")]
            print(f"\n[{case_id}] {task}")
            print(f"  状态 {detail.get('status')} · 待答 {pending.get('node', '—')}")
            print(f"  卡点 {' → '.join(seen)}")
            print(f"  工具 {len(tools)} 次" + (f"（末轮 {tools[-1]['tool_name']}）" if tools else "")
                  + f" · 命中条款 {len(hits)} 条（带分数 {len(scored)} 条）")

        list_junk(args.apply)
        print("\n演示身份下的可见情况：")
        for name in ("员工", "财务审核员", "项目负责人", "部门负责人", "财务负责人"):
            ident = by_role[name]
            n = client.get("/cases?limit=200", headers=hdr(ident)).json().get("total_returned")
            t = client.get("/cases/todos", headers=hdr(ident)).json().get("total_returned")
            print(f"  {name:<6} 可见 {n:>3} 张 · 待办 {t:>2} 张")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
