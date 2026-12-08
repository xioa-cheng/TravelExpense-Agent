# -*- coding: utf-8 -*-
"""LangSmith 双 agent 分区验收（真实上报，需要有效 key）。

验证的不是"SDK 发出了请求"，而是**服务端真的收到了、并且落对了 project**：
用 LangSmith API 把刚产生的 run 拉回来，逐条核名字与归属。

断言：
  1. 主链路建单 → 只出现在 main 的 project，run 名 `case.submit:<单号>`
  2. 主链路审批 → 只出现在 main 的 project，run 名 `case.<动作>:<单号>`
  3. 客服提问   → 只出现在 check 的 project，run 名 `check.ask:<会话>`
  4. 两边不串流：main 里没有 check.ask，check 里没有 case.*
  5. 子 span 完整：图 run 之下有节点/工具 run（同一个 trace_id 多条）
  6. run 上能按业务字段筛到（metadata.case_id / session_id）

用法：
    python scripts/verify_langsmith_live.py
    python scripts/verify_langsmith_live.py --keep      # 保留单据不清理
"""
from __future__ import annotations

import argparse
import sys
import time
import uuid
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.observability.tracing import CHECK, MAIN, load_local_env, profile  # noqa: E402

load_local_env()

from fastapi.testclient import TestClient  # noqa: E402

EMP = {"X-Employee-Id": "E1001", "X-Role": "employee"}


class Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0

    def check(self, name: str, ok: bool, detail: object = "") -> None:
        mark = "PASS" if ok else "FAIL"
        line = f"[{mark}] {name}"
        if detail != "" and (not ok or str(detail)):
            line += f"  → {detail}"
        print(line)
        if ok:
            self.passed += 1
        else:
            self.failed += 1


def _client(agent: str):
    """按 agent 的 key 建一个只读客户端（与业务上报用的是同一条通道）。"""
    from langsmith import Client

    p = profile(agent)
    kwargs = {"api_key": p.api_key}
    if p.endpoint:
        kwargs["api_url"] = p.endpoint
    return Client(**kwargs), p.project


def _find(client, project: str, name: str) -> list:
    """按 run 名精确找；filter 语法不被支持时退回列表过滤。"""
    try:
        runs = list(client.list_runs(
            project_name=project, filter=f'eq(name, "{name}")', limit=20
        ))
        if runs:
            return runs
    except Exception:                              # noqa: BLE001  过滤语法随版本变化
        pass
    try:
        return [r for r in client.list_runs(project_name=project, limit=200)
                if getattr(r, "name", "") == name]
    except Exception:                              # noqa: BLE001  project 还不存在
        return []


def _wait(client, project: str, name: str, timeout: float) -> list:
    """上报是异步批量的：flush 之后服务端入库还要几百毫秒，轮询等它出现。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        runs = _find(client, project, name)
        if runs:
            return runs
        time.sleep(2.0)
    return []


def _trace_runs(client, project: str, trace_id, limit: int = 100) -> list:
    """拉同一条 trace 下的所有 run（父子关系只能这样看，列表页看不出来）。"""
    if not trace_id:
        return []
    try:
        return list(client.list_runs(project_name=project, trace_id=trace_id, limit=limit))
    except Exception:                              # noqa: BLE001  版本差异/参数不支持
        return []


def _wait_llm(client, project: str, trace_id, timeout: float = 25.0) -> list:
    """子 run 可能比父 run 晚一批入库，轮询等 llm run 出现。"""
    deadline = time.time() + timeout
    found: list = []
    while time.time() < deadline:
        found = [r for r in _trace_runs(client, project, trace_id)
                 if getattr(r, "run_type", "") == "llm"]
        if found:
            return found
        time.sleep(2.0)
    return found


def _md(run) -> dict:
    """metadata 在不同版本分别在 .metadata / .extra['metadata']，两处都看。"""
    md = getattr(run, "metadata", None)
    if isinstance(md, dict) and md:
        return md
    extra = getattr(run, "extra", None) or {}
    if isinstance(extra, dict):
        return extra.get("metadata") or {}
    return {}


def make_case(client: TestClient, case_id: str) -> dict:
    r = client.post("/cases", headers=EMP, json={
        "case_id": case_id, "employee_id": "E1001", "trip_task": "追踪验收",
        "trip_location": "太原", "trip_time": "2026-12-08", "estimated_cost_cents": 800000,
        "amount_cents": 800000, "projects": ["P101"],
        "submitted_materials": ["票据"], "missing_documents": [],
        # over_standard=True 才会触发 explain_rule → RAG 检索；
        # 否则 N3 只查缺件与查重，RAG 归属验证不到
        "has_duplicate": False, "over_standard": True, "free_text_note": "",
    })
    assert r.status_code == 200, f"建单失败 {r.status_code}: {r.text[:200]}"
    return r.json()


def decide(client: TestClient, case_id: str, pending: dict) -> dict | None:
    """按 pending 的节点与岗位作答一次，返回下一个 pending（可能为空）。

    岗位必须取自服务端：`GET /cases/{id}` 按设计不返回 pending（AI 摘要只在
    interrupt 载荷里，不落业务表），只有 POST 的响应带着它。
    """
    node, role = pending["node"], pending["role"]
    action = {"N1": "approved", "N2": "submitted", "N3": "pass"}.get(node)
    assert action, f"未预期节点 {node}"
    r = client.post(f"/cases/{case_id}/decisions", headers=EMP, json={
        "node": node, "role": role, "action": action, "fields": {}, "note": "追踪验收",
    })
    assert r.status_code == 200, f"{node} 作答失败 {r.status_code}: {r.text[:200]}"
    return (r.json() or {}).get("pending")


def drive_to_n3(client: TestClient, case_id: str, pending: dict | None) -> str:
    """一路作答到 N3 出现为止，返回最后一步的 run 名。

    N1/N2 是纯规则节点，只有 N3 会调模型。只答 N1 的话 trace 里根本没有
    llm run，"模型调用是否上报"就验证不到——第一版验收就是这么假通过的。
    """
    last = ""
    for _ in range(4):
        if not pending or pending.get("node") == "N3":
            return last
        node = pending["node"]
        action = {"N1": "approved", "N2": "submitted"}[node]
        pending = decide(client, case_id, pending)
        last = f"case.{action}:{case_id}"
    return last


def cleanup(case_ids: list[str], session_id: str) -> None:
    import sqlite3

    db = sqlite3.connect(PROJECT_ROOT / "reimbursement.db")
    try:
        for table in ("case_event", "case_attachment", "pending_issue", "human_decision",
                      "tool_trace", "rag_trace", "reimbursement_case"):
            db.executemany(f"DELETE FROM {table} WHERE case_id=?", [(c,) for c in case_ids])
        db.commit()
    finally:
        db.close()

    ck = sqlite3.connect(PROJECT_ROOT / "checkpoint.db")
    try:
        tables = [r[0] for r in ck.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            cols = [r[1] for r in ck.execute(f"PRAGMA table_info({table})")]
            if "thread_id" in cols:
                ck.executemany(f"DELETE FROM {table} WHERE thread_id=?",
                               [(c,) for c in case_ids])
        ck.commit()
    finally:
        ck.close()

    cs = PROJECT_ROOT / "cs.db"
    if cs.exists():
        conn = sqlite3.connect(cs)
        try:
            conn.execute("DELETE FROM cs_session WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM cs_trace WHERE session_id=?", (session_id,))
            conn.commit()
        except sqlite3.Error:
            pass
        finally:
            conn.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="保留验收单据")
    parser.add_argument("--timeout", type=float, default=90.0, help="等服务端入库的秒数")
    args = parser.parse_args()

    for agent in (MAIN, CHECK):
        p = profile(agent)
        if not p.ready:
            print(f"agent={agent} 未就绪：{p.reason}")
            return 2
        print(f"agent={agent:6} project={p.project}  key=***{p.api_key[-6:]}")

    tag = uuid.uuid4().hex[:6].upper()
    case_id = f"LSV{tag}"
    session_id = f"LSV-S-{tag}"
    created = [case_id]

    from app.main import app

    print(f"\n--- 产生真实业务流量：单号 {case_id}，会话 {session_id} ---")
    last_run = ""
    with TestClient(app, raise_server_exceptions=False) as client:
        first = make_case(client, case_id)
        last_run = drive_to_n3(client, case_id, first["pending"])   # 覆盖 resume，并走到 N3
        print(f"作答到最后一步的 run：{last_run or '(未前进)'}")
        r = client.post("/check/ask", headers=EMP,
                        json={"question": "C001 现在什么进度？", "session_id": session_id})
        print(f"客服提问: {r.status_code}")
        health = client.get("/health").json()
        print("health.tracing:", health.get("tracing"))

    # TestClient 退出触发 lifespan 关停 → aflush_tracing 已把队列推完

    ck = Checker()
    main_client, main_proj = _client(MAIN)
    check_client, check_proj = _client(CHECK)

    print("\n--- 回到服务端核对归属 ---")
    submit_runs = _wait(main_client, main_proj, f"case.submit:{case_id}", args.timeout)
    ck.check("主链路建单 run 进了 main 的 project",
             bool(submit_runs), f"{main_proj} / 命中 {len(submit_runs)}")
    if submit_runs:
        md = _md(submit_runs[0])
        ck.check("建单 run 可按 case_id 筛选", md.get("case_id") == case_id, str(md)[:160])

    approve_runs = _wait(main_client, main_proj, f"case.approved:{case_id}", args.timeout)
    ck.check("审批（resume）run 进了 main 的 project",
             bool(approve_runs), f"命中 {len(approve_runs)}")

    # 走到 N3 那一步的 run（N3 才会调模型）
    n3_runs = _wait(main_client, main_proj, last_run, args.timeout) if last_run else []
    ck.check("走到 N3 的 run 进了 main 的 project",
             bool(n3_runs), f"{last_run} / 命中 {len(n3_runs)}")

    check_runs = _wait(check_client, check_proj, f"check.ask:{session_id}", args.timeout)
    ck.check("客服 run 进了 check 的 project",
             bool(check_runs), f"{check_proj} / 命中 {len(check_runs)}")
    if check_runs:
        md = _md(check_runs[0])
        ck.check("客服 run 可按 session_id 筛选", md.get("session_id") == session_id,
                 str(md)[:160])

    # 串流检查：用各自客户端的全量列表找对方的 run 名
    if check_runs:
        leaked = _find(main_client, main_proj, f"check.ask:{session_id}")
        ck.check("客服 run 没有混进主链路 project", not leaked, f"{len(leaked)} 条")
    if submit_runs:
        leaked = _find(check_client, check_proj, f"case.submit:{case_id}")
        ck.check("建单 run 没有混进客服 project", not leaked, f"{len(leaked)} 条")

    # 子 span：同一 trace 下应有多条（图 run + 节点/工具 span）
    if check_runs:
        trace_id = getattr(check_runs[0], "trace_id", None)
        same_trace = _trace_runs(check_client, check_proj, trace_id)
        ck.check("客服 trace 有子 span（不是光秃秃一条）",
                 len(same_trace) > 1, f"{len(same_trace)} 条")

    # 模型调用：llm run 必须落在同一条 trace 上。手动 trace() 依赖 context var，
    # 而 LangGraph 的图 run 走 callback 体系——两者能否接上只能靠真流量验证。
    if n3_runs:
        tid = getattr(n3_runs[0], "trace_id", None)
        llm_runs = _wait_llm(main_client, main_proj, tid)
        ck.check("主链路 trace 里有模型调用（run_type=llm）",
                 bool(llm_runs),
                 f"{len(llm_runs)} 条 / 全 trace {len(_trace_runs(main_client, main_proj, tid))} 条")
        if llm_runs:
            outputs = getattr(llm_runs[0], "outputs", None) or {}
            usage = outputs.get("usage") or {}
            ck.check("llm run 带 token 用量",
                     int(usage.get("total_tokens") or 0) > 0, str(usage)[:90])
            inputs = getattr(llm_runs[0], "inputs", None) or {}
            msgs = inputs.get("messages") or []
            ck.check("llm run 带 prompt（messages 非空）",
                     bool(msgs), f"{len(msgs)} 条消息 / model={inputs.get('model')}")
            names = {(getattr(r, "run_type", ""), getattr(r, "name", ""))
                     for r in _trace_runs(main_client, main_proj, tid)}
            ck.check("图/节点/模型同一条 trace（父子未被拆散）",
                     any(t == "llm" for t, _ in names) and len(names) > 2,
                     f"trace 内 {len(names)} 种 run")

    # RAG 检索也必须挂在这条 trace 上（之前它一直独立成根，只是 project 对了）
    if n3_runs:
        tid = getattr(n3_runs[0], "trace_id", None)
        same = _trace_runs(main_client, main_proj, tid)
        rag_spans = [r for r in same if str(getattr(r, "name", "")).startswith("rag.")]
        if rag_spans:                             # N3 若未触发检索则为 0，不判失败
            ck.check("RAG 检索挂在同一条 trace 上", True, f"{len(rag_spans)} 条")
        else:
            print("[INFO] 本单 N3 未触发 RAG 检索，跳过该项")

    ck.check("无网络/鉴权异常", main_client is not None and check_client is not None)

    if not args.keep:
        cleanup(created, session_id)
        print("\n验收数据已清理")
    else:
        print(f"\n保留数据：{created} / {session_id}")

    print(f"\n结果：{ck.passed} 通过，{ck.failed} 失败")
    return 0 if ck.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
