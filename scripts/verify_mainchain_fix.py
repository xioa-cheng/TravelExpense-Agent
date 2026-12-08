# -*- coding: utf-8 -*-
"""主链路完整性验收：15 条 HTTP 级用例，跑真实 app（真图、真库、真 checkpointer）。

    python scripts/verify_mainchain_fix.py          # 跑完自动清理验收单
    python scripts/verify_mainchain_fix.py --keep    # 保留数据便于手工看

原则：不 mock 图、不 mock DAO。唯一被替换的是"图执行失败"那一条——
要验"resume 失败后重发不重复留痕"，就必须真的让 resume 抛一次。

异步改造后本节的两处调整：
- 待答问题只从 HTTP 响应取（不再直接读 checkpointer 的 get_state）。
  这样验的还是对外契约，而不是内部实现；
- "图执行失败"改成替换 `DecisionService._resume`——resume 在图里只有这一个
  入口，替换它比替换 graph 上的方法更稳（也不依赖图对象可否赋值）。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.observability.tracing import silence_for_tests

silence_for_tests()          # 验收默认不上报：假单据的轨迹不进线上 project

from fastapi.testclient import TestClient

from app.main import app
from app.models.case import SubmitRequest
from app.models.scope import Viewer
from app.runtime import get_runtime
from app.services.decision_service import DecisionService

DB = PROJECT_ROOT / "reimbursement.db"
CKPT = PROJECT_ROOT / "checkpoint.db"
PREFIX = f"VFY{int(time.time()) % 100000}"

EMP = {"X-Employee-Id": "E1001", "X-Role": "employee"}
OTHER = {"X-Employee-Id": "E2002", "X-Role": "employee"}
AUDITOR = {"X-Employee-Id": "E9001", "X-Role": "auditor"}

ACTIONS = {"N1": "approved", "N2": "submitted", "N3": "pass",
           "N4": "confirm", "N5": "ready", "N6": "approved", "N8": "paid"}
FIELDS = {"N6": {"at": "2026-12-08T10:00:00"}, "N8": {"receipt": "RCPT-VFY"}}


class Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failed: list[str] = []

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        if ok:
            self.passed += 1
            print(f"  PASS  {name}")
        else:
            self.failed.append(name)
            print(f"  FAIL  {name}  {detail}")


def sql(query: str, params: tuple = ()) -> list[tuple]:
    conn = sqlite3.connect(DB)
    try:
        return conn.execute(query, params).fetchall()
    finally:
        conn.close()


def count_events(case_id: str) -> int:
    return sql("SELECT COUNT(*) FROM case_event WHERE case_id=?", (case_id,))[0][0]


def count_decisions(case_id: str, node: str) -> int:
    return sql("SELECT COUNT(*) FROM human_decision WHERE case_id=? AND node=?",
               (case_id, node))[0][0]


def drive(client: TestClient, case_id: str, headers: dict, opened: dict, limit: int = 20) -> dict:
    """按响应里的 pending 逐个作答，直到没有 pending 或到达上限。

    每一次 POST 都返回"下一个待答"，所以整条驱动链只依赖对外契约，
    不需要回头读 checkpointer —— 也就不会因为内部存储换成异步而失效。
    """
    payload = opened
    for _ in range(limit):
        pending = payload.get("pending")
        if not pending:
            return client.get(f"/cases/{case_id}", headers=headers).json()
        node = pending["node"]
        if node not in ACTIONS:
            raise AssertionError(f"未收录的节点 {node}")
        r = client.post(f"/cases/{case_id}/decisions", headers=headers, json={
            "node": node, "role": pending["role"], "action": ACTIONS[node],
            "fields": FIELDS.get(node, {}), "note": "verify",
        })
        assert r.status_code == 200, f"{node} 作答失败: {r.status_code} {r.text}"
        payload = r.json()
    raise AssertionError("流程未在 20 步内结束")


def new_case(client: TestClient, case_id: str, projects: list[str] | None = None) -> dict:
    r = client.post("/cases", headers=EMP, json={
        "case_id": case_id, "employee_id": "E1001", "trip_task": "验收",
        "trip_location": "太原", "trip_time": "2026-12-08", "estimated_cost_cents": 800000,
        "amount_cents": 800000, "projects": projects or ["P101"],
        "submitted_materials": ["票据"], "missing_documents": [],
        "has_duplicate": False, "over_standard": False, "free_text_note": "",
    })
    assert r.status_code == 200, f"建单失败: {r.status_code} {r.text}"
    return r.json()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()

    ck = Checker()
    print(f"验收批次前缀: {PREFIX}")
    created: list[str] = []          # 本次真正建过的单号，清理按 id 删（见 cleanup）

    with TestClient(app, raise_server_exceptions=False) as client:
        # ---- 1 正常全流程 -------------------------------------------------
        print("\n[1] 正常全流程 N1→N8")
        case = f"{PREFIX}A"
        created.append(case)
        first = new_case(client, case)
        ck.check("建单停在 N1", first["pending"]["node"] == "N1", first)
        ck.check("建单留痕带工号", sql(
            "SELECT actor_id FROM case_event WHERE case_id=? AND event_type='CASE_CREATED'",
            (case,))[0][0] == "E1001")

        # ---- 2 伪造节点 ---------------------------------------------------
        print("\n[2] 在 N1 冒充 N8 提交")
        before = count_events(case)
        r = client.post(f"/cases/{case}/decisions", headers=EMP, json={
            "node": "N8", "role": "出纳", "action": "paid", "fields": {}, "note": "伪"})
        ck.check("伪造节点被拒 409", r.status_code == 409, r.text)
        ck.check("返回 expected.node=N1", r.json().get("expected", {}).get("node") == "N1", r.text)
        ck.check("伪造请求未产生留痕", count_events(case) == before)

        # ---- 3 冒用岗位 ---------------------------------------------------
        print("\n[3] 在 N1 用出纳岗位作答")
        r = client.post(f"/cases/{case}/decisions", headers=EMP, json={
            "node": "N1", "role": "出纳", "action": "approved", "fields": {}, "note": ""})
        ck.check("岗位不符 403", r.status_code == 403, r.text)
        ck.check("岗位不符未推进状态",
                 client.get(f"/cases/{case}", headers=EMP).json()["status"] == "申报")
        ck.check("岗位不符未留痕", count_decisions(case, "N1") == 0)

        # ---- 4 正常推进 + 时区 --------------------------------------------
        print("\n[4] 正常作答到终态")
        final = drive(client, case, EMP, first)
        ck.check("终态已付款", final["status"] == "已付款", final["status"])
        ck.check("N6 追加批准两次留痕（>5000）", count_decisions(case, "N6") == 2,
                 count_decisions(case, "N6"))
        shown = final.get("approval_timestamp", "")
        ck.check("批准时间出站带 +08:00", shown.endswith("+08:00"), shown)
        ck.check("批准时间本地墙钟未被 UTC 化", shown.startswith("2026-12-08T10:00"), shown)

        # ---- 5 已结束单据再提交 -------------------------------------------
        print("\n[5] 已付款单再提交")
        r = client.post(f"/cases/{case}/decisions", headers=EMP, json={
            "node": "N8", "role": "出纳", "action": "paid", "fields": {}, "note": ""})
        ck.check("已结束 409 case_closed",
                 r.status_code == 409 and r.json()["code"] == "case_closed", r.text)

        # ---- 6 重复建单 ---------------------------------------------------
        print("\n[6] 重复 case_id 建单")
        r = client.post("/cases", headers=EMP, json={
            "case_id": case, "employee_id": "E1001", "trip_task": "x", "trip_location": "x",
            "trip_time": "x", "estimated_cost_cents": 1, "amount_cents": 1})
        ck.check("重复单号 409 而非 500",
                 r.status_code == 409 and r.json()["code"] == "duplicate_case", r.text)

        # ---- 7 缺身份 -----------------------------------------------------
        print("\n[7] 缺身份头")
        r = client.post("/cases", json={
            "case_id": f"{PREFIX}NOID", "employee_id": "E1001", "trip_task": "x",
            "trip_location": "x", "trip_time": "x", "estimated_cost_cents": 1, "amount_cents": 1})
        ck.check("无工号 401", r.status_code == 401, r.text)

        # ---- 8 越权查单 ---------------------------------------------------
        print("\n[8] 查单范围")
        ck.check("他人单 404", client.get(f"/cases/{case}", headers=OTHER).status_code == 404)
        ck.check("审核角色可查", client.get(f"/cases/{case}", headers=AUDITOR).status_code == 200)

        # ---- 9 N4 联合项目两次提问 ----------------------------------------
        print("\n[9] N4 联合项目：P101/P102 各问一次")
        joint = f"{PREFIX}B"
        created.append(joint)
        new_case(client, joint, projects=["P101", "P102"])
        r = client.post(f"/cases/{joint}/decisions", headers=EMP, json={
            "node": "N1", "role": "部门负责人", "action": "approved", "fields": {}, "note": ""})
        r = client.post(f"/cases/{joint}/decisions", headers=EMP, json={
            "node": "N2", "role": "员工", "action": "submitted", "fields": {}, "note": ""})
        r = client.post(f"/cases/{joint}/decisions", headers=EMP, json={
            "node": "N3", "role": "财务审核员", "action": "pass", "fields": {}, "note": ""})
        # 岗位统一成角色名之后，项目改由 payload 携带：同一角色会对 P101/P102
        # 各提一次问，只靠 role 已经分不出是哪一次了
        ck.check("N4 第一个提问是 P101",
                 (r.json().get("pending") or {}).get("payload", {}).get("项目") == "P101", r.json())
        r = client.post(f"/cases/{joint}/decisions", headers=EMP, json={
            "node": "N4", "role": "项目负责人", "action": "confirm", "fields": {}, "note": "P101"})
        ck.check("N4 第二个提问是 P102",
                 (r.json().get("pending") or {}).get("payload", {}).get("项目") == "P102",
                 r.json())
        asks = sql("SELECT ask_id FROM human_decision WHERE case_id=? AND node='N4' ORDER BY decision_id",
                   (joint,))
        ck.check("两次提问票据不同（唯一索引不误伤）",
                 len(asks) == 1, asks)  # 此时只答了 P101

        client.post(f"/cases/{joint}/decisions", headers=EMP, json={
            "node": "N4", "role": "项目负责人", "action": "confirm", "fields": {}, "note": "P102"})
        asks = [r[0] for r in sql(
            "SELECT ask_id FROM human_decision WHERE case_id=? AND node='N4' ORDER BY decision_id",
            (joint,))]
        ck.check("N4 两条决定并存", len(asks) == 2, asks)
        ck.check("N4 两条票据互不相同", len(set(asks)) == 2, asks)

        # ---- 10 resume 失败后重发不重复留痕 --------------------------------
        print("\n[10] 同一 body 重放（模拟 resume 失败一次）")
        retry_case = f"{PREFIX}C"
        created.append(retry_case)
        new_case(client, retry_case)
        body = {"node": "N1", "role": "部门负责人", "action": "approved",
                "fields": {}, "note": "retry"}

        real_resume = DecisionService._resume
        state = {"n": 0}

        async def flaky(self, config, payload):
            state["n"] += 1
            if state["n"] == 1:
                raise RuntimeError("模拟图执行失败")
            return await real_resume(self, config, payload)

        DecisionService._resume = flaky
        try:
            r1 = client.post(f"/cases/{retry_case}/decisions", headers=EMP, json=body)
            r2 = client.post(f"/cases/{retry_case}/decisions", headers=EMP, json=body)
        finally:
            DecisionService._resume = real_resume

        ck.check("首次失败为 5xx", r1.status_code >= 500, r1.status_code)
        ck.check("重发成功推进", r2.status_code == 200, r2.text)
        ck.check("重发未重复留痕", count_decisions(retry_case, "N1") == 1,
                 count_decisions(retry_case, "N1"))

        # ---- 11 并发取号 ---------------------------------------------------
        print("\n[11] 并发建单取号")
        case_service = get_runtime().case_service
        actor = Viewer(user_id="E1001", role="员工", employee_id="E1001")
        req = SubmitRequest(employee_id="E1001", trip_task="并发", trip_location="x",
                            trip_time="x", estimated_cost_cents=1, amount_cents=1,
                            projects=[], submitted_materials=[])
        with ThreadPoolExecutor(max_workers=6) as pool:
            ids = list(pool.map(lambda _: case_service._create_case(req, actor), range(6)))
        created.extend(ids)          # 自动取号拿到的是 C0xx，前缀删不掉，必须记下来
        ck.check("6 个单号互不相同", len(set(ids)) == 6, ids)

    # ---- 清理 -------------------------------------------------------------
    if not args.keep:
        cleanup(created)
        print(f"\n验收数据已清理（本次 {len(created)} 张）")
    else:
        print(f"\n保留验收数据（前缀 {PREFIX}）")

    print(f"\n结果：{ck.passed} 通过 / {len(ck.failed)} 失败")
    if ck.failed:
        for name in ck.failed:
            print(f"  - {name}")
        sys.exit(1)


def cleanup(created: list[str]) -> None:
    """按 id 清，不按前缀清。

    第 11 项走的是自动取号，生成 C0xx 而不是 VFY 前缀——按前缀删永远碰不到它们，
    每跑一次验收就在业务库留 6 张"并发"单据（实测已攒到 C056–C067，还推高了
    `_next_id()` 的号段）。所以本次建过的单号全部收集起来按 id 删；前缀只保留
    "顺带清理历史遗留"的作用。
    """
    targets = set(created)
    conn = sqlite3.connect(DB)
    try:
        targets |= {r[0] for r in conn.execute(
            "SELECT case_id FROM reimbursement_case WHERE case_id LIKE 'VFY%'")}
        targets = sorted(targets)
        for table in ("case_event", "case_attachment", "pending_issue", "human_decision",
                      "tool_trace", "rag_trace", "reimbursement_case"):
            conn.executemany(f"DELETE FROM {table} WHERE case_id=?",
                             [(case_id,) for case_id in targets])
        conn.commit()
    finally:
        conn.close()

    if not targets:
        return

    ck = sqlite3.connect(CKPT)
    try:
        tables = [r[0] for r in ck.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            cols = [r[1] for r in ck.execute(f"PRAGMA table_info({table})")]
            if "thread_id" in cols:
                ck.executemany(f"DELETE FROM {table} WHERE thread_id=?",
                               [(case_id,) for case_id in targets])
        ck.commit()
    finally:
        ck.close()


if __name__ == "__main__":
    main()
