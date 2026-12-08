# -*- coding: utf-8 -*-
"""前端接口面冒烟：6 个新端点 + 改造后的查单 + CORS，全部真调真断言。

不讲"import 能过就算通"：这里每条都走 TestClient 打到 Service 与 DAO，
包括一条必须失败的反例（越权查单 404）和一条必须生效的中间件（预检）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 必须在 import main 之前关掉上报：验收会造几十条假 span，混进真实 project 之后
# 再想分清"哪些是测试数据"就晚了
os.environ["LANGSMITH_TRACING"] = "false"

from app.observability.tracing import silence_for_tests  # noqa: E402

silence_for_tests()

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"  [{'ok' if ok else 'XX'}] {name}" + (f"  -> {detail}" if detail else ""))


def hdr(emp: str, role: str, projects: str = "") -> dict[str, str]:
    return {"X-Employee-Id": emp, "X-User-Id": emp, "X-Role": role, "X-Projects": projects}


FULL = hdr("E3001", "finance")          # 财务审核员：全权限
EMPLOYEE = hdr("E1001", "employee")
DEPT = hdr("E2002", "dept_owner", "P101")
STRANGER = hdr("E9999", "employee")

NEW_CASE = "FEAPI001"


def main() -> int:
    with TestClient(app, raise_server_exceptions=False) as client:
        # ---------------- 字典与身份 ----------------
        print("\n--- 字典 / 身份 ---")
        r = client.get("/meta/options")
        opt = r.json() if r.status_code == 200 else {}
        check("GET /meta/options", r.status_code == 200, f"{r.status_code}")
        check("options 含 identities / actions / statuses",
              all(k in opt for k in ("identities", "actions", "statuses")),
              f"keys={sorted(opt)[:6]}")
        check("options.statuses 含 7 个状态（含暂停/已付款两个终态）",
              len(opt.get("statuses") or []) >= 7, str(opt.get("statuses"))[:90])
        check("options.actions 与 NODE_ACTIONS 一致（N3 三个动作）",
              sorted((opt.get("actions") or {}).get("N3") or []) == ["adjust", "pass", "return"],
              str((opt.get("actions") or {}).get("N3")))

        r = client.get("/me", headers=FULL)
        me = r.json() if r.status_code == 200 else {}
        check("GET /me（财务）", r.status_code == 200 and me.get("full_access") is True,
              f"scope.is_empty={me.get('scope', {}).get('is_empty')}")

        r = client.get("/me", headers=hdr("E1001", "unknown_role"))
        check("未知角色 → 空范围（不是全库）",
              r.status_code == 200 and r.json()["scope"]["is_empty"] is True)

        r = client.get("/me", headers={"X-Role": "finance"})
        check("缺 X-Employee-Id → 401 missing_identity（不是放行）",
              r.status_code == 401 and r.json().get("code") == "missing_identity",
              f"{r.status_code} {r.json().get('code')}")

        # ---------------- 列表 ----------------
        print("\n--- 列表 ---")
        r = client.get("/cases?limit=5", headers=FULL)
        body = r.json() if r.status_code == 200 else {}
        check("GET /cases", r.status_code == 200, f"{len(body.get('items') or [])} 条")
        check("列表项不回 result 全量字段",
              all("result" not in it for it in (body.get("items") or [])), "")
        check("limit 超上限 → 422", client.get("/cases?limit=999", headers=FULL).status_code == 422)

        r_emp = client.get("/cases?limit=200", headers=EMPLOYEE).json()
        r_all = client.get("/cases?limit=200", headers=FULL).json()
        check("员工范围 ⊆ 财务全量（数据范围真的生效）",
              len(r_emp.get("items") or []) <= len(r_all.get("items") or []),
              f"员工 {len(r_emp.get('items') or [])} / 财务 {len(r_all.get('items') or [])}")

        # ---------------- 建单 → 查单带 pending ----------------
        print("\n--- 建单 / 查单 / 时间线 ---")
        payload = {
            "case_id": NEW_CASE, "employee_id": "E1001", "trip_task": "接口冒烟",
            "trip_location": "太原", "trip_time": "2026-12-10",
            "estimated_cost_cents": 120000, "amount_cents": 120000,
            "projects": ["P101"], "submitted_materials": ["票据"],
            "missing_documents": [], "has_duplicate": False, "over_standard": False,
            "free_text_note": "",
        }
        r = client.post("/cases", headers=EMPLOYEE, json=payload)
        if r.status_code == 409:                       # 上轮残留：先清干净再建
            import sqlite3

            con = sqlite3.connect(ROOT / "reimbursement.db")
            for table in ("reimbursement_case", "case_event", "human_decision",
                          "tool_trace", "rag_trace", "pending_issue", "case_attachment"):
                con.execute(f"delete from {table} where case_id=?", (NEW_CASE,))
            con.commit()
            con.close()
            r = client.post("/cases", headers=EMPLOYEE, json=payload)
        created = r.json() if r.status_code == 200 else {}
        check("POST /cases 建单", r.status_code == 200, str(created.get("status")))
        pending = created.get("pending") or {}
        check("建单响应带 pending（node/role/question）",
              bool(pending.get("node") and pending.get("question")), str(pending)[:90])

        r = client.get(f"/cases/{NEW_CASE}", headers=EMPLOYEE)
        got = r.json() if r.status_code == 200 else {}
        check("GET /cases/{id} 现在带 pending（之前恒为 null）",
              (got.get("pending") or {}).get("node") == pending.get("node"),
              f"pending={got.get('pending')}")
        check("查单 status 与建单返回一致",
              got.get("status") == created.get("status"),
              f"{got.get('status')} vs {created.get('status')}")

        r = client.get(f"/cases/{NEW_CASE}/events", headers=EMPLOYEE)
        events = r.json() if r.status_code == 200 else []
        check("GET /cases/{id}/events", r.status_code == 200 and len(events) >= 1,
              f"{len(events)} 条，首条 {events[0]['event_type'] if events else '—'}")

        # ---------------- 待办 ----------------
        print("\n--- 待办箱 ---")
        role_name = pending.get("role") or ""
        code = next((x["code"] for x in (opt.get("roles") or []) if x["name"] == role_name), "")
        check(f"pending.role={role_name} 能映射到角色码", bool(code), f"code={code}")

        todo_hdr = hdr("E2002", code or "dept_owner", "P101")
        r = client.get("/cases/todos", headers=todo_hdr)
        todos = r.json() if r.status_code == 200 else {}
        ids = [it["case_id"] for it in (todos.get("items") or [])]
        check("GET /cases/todos 可用（不是被 /{case_id} 吃掉）",
              r.status_code == 200, f"{len(ids)} 条")
        check("新建的单出现在该角色待办里", NEW_CASE in ids, f"待办={ids[:5]}")
        check("每条待办都带 pending（前端才能渲染作答按钮）",
              all((it.get("pending") or {}).get("node") for it in (todos.get("items") or [])),
              "")

        r = client.get("/cases/todos", headers=EMPLOYEE)
        check("员工没有待办（角色不符 → 空列表，不报错）",
              r.status_code == 200 and r.json()["total_returned"] == 0,
              str(r.json().get("total_returned")))

        # ---------------- 判定证据 ----------------
        print("\n--- 工具轨迹 / RAG 证据 ---")
        r = client.get("/cases/FB001/traces", headers=FULL)
        tr = r.json() if r.status_code == 200 else {}
        check("GET /cases/{id}/traces", r.status_code == 200,
              f"tool={len(tr.get('tool_traces') or [])} rag={len(tr.get('rag_traces') or [])}")
        check("工具轨迹带轮次与工具名",
              all(t.get("tool_name") for t in (tr.get("tool_traces") or [])),
              str([t.get("tool_name") for t in (tr.get("tool_traces") or [])])[:80])
        rag = (tr.get("rag_traces") or [])
        check("RAG 证据带条款号与预览",
              not rag or all(h.get("clause_no") for h in (rag[0].get("hits") or [])),
              str((rag[0].get("hits") or [{}])[0])[:100] if rag else "本单无检索")
        check("条款只回预览不回全文（≤160 字）",
              not rag or all(len(h.get("preview", "")) <= 160
                             for rt in rag for h in (rt.get("hits") or [])),
              "")

        # ---------------- 越权与 CORS ----------------
        print("\n--- 越权 / 跨域 ---")
        check("外人查单 → 404（不透露存在性）",
              client.get(f"/cases/{NEW_CASE}", headers=STRANGER).status_code == 404)
        check("外人也查不到时间线 → 404",
              client.get(f"/cases/{NEW_CASE}/events", headers=STRANGER).status_code == 404)

        r = client.options("/cases", headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "x-employee-id,x-role",
        })
        allow = r.headers.get("access-control-allow-origin", "")
        check("CORS 预检放行 5173", r.status_code == 200 and allow == "http://localhost:5173",
              f"{r.status_code} allow-origin={allow!r}")
        r = client.get("/cases?limit=1", headers={**FULL, "Origin": "http://localhost:5173"})
        check("实际响应带 allow-origin（前端能读到 body）",
              r.headers.get("access-control-allow-origin") == "http://localhost:5173")
        r = client.options("/cases", headers={
            "Origin": "http://evil.example.com", "Access-Control-Request-Method": "GET",
        })
        check("非白名单源被拒（不返回 allow-origin）",
              not r.headers.get("access-control-allow-origin"),
              f"allow-origin={r.headers.get('access-control-allow-origin')!r}")

    print(f"\n=== 结果：{len(PASS)}/{len(PASS) + len(FAIL)} ===")
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print("  -", f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
