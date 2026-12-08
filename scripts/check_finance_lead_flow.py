# -*- coding: utf-8 -*-
"""验证 >5000 元的追加批准链路：从建单一路走到付款，每个卡点都由它要求的岗位作答。

这条链路之前是断的：N6 把追加批准的岗位写成 "财务负责人 顾明岚"，
这个字符串不在 ROLE_ALIASES、也不在 FULL_ACCESS_ROLES 里，`scope_for` 给它
空范围 —— 单据能走到追加批准，但**没有任何身份查得到它**，等于卡死。

断言分三段：
① 每个卡点的 role 都能在演示身份表里找到人（找不到就是配置缺口，不是测试的事）
② 追加批准那一步，财务负责人确实查得到这张单（404 就说明范围表没修好）
③ 追加批准后单据继续推进，而不是停在原地
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["LANGSMITH_TRACING"] = "false"

from app.observability.tracing import silence_for_tests  # noqa: E402

silence_for_tests()

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

CASE_ID = "FLEAD001"
AMOUNT = 560_000              # 5600 元 > 5000，必须触发追加批准
PREFER = {"N1": "approved", "N2": "submitted", "N3": "pass",
          "N4": "confirm", "N5": "ready", "N6": "approved", "N8": "paid"}

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"  [{'ok' if ok else 'XX'}] {name}" + (f"  -> {detail}" if detail else ""))


def hdr(ident: dict) -> dict[str, str]:
    return {
        "X-Employee-Id": ident["employee_id"],
        "X-User-Id": ident["employee_id"],
        "X-Role": ident["role"],
        "X-Projects": ",".join(ident.get("projects") or []),
    }


def purge(case_id: str) -> None:
    """清业务表 + checkpoint。

    checkpoint 必须一起清：图状态里记着 `project_allocation`，同名单重建时
    N4 会认为"这个项目已经确认过"直接跳过，链路看着"跑通了"其实少走了一步。
    业务表删了、图状态还在，是最容易骗过自己的一种残留。
    """
    import sqlite3

    con = sqlite3.connect(ROOT / "reimbursement.db")
    for table in ("reimbursement_case", "case_event", "human_decision",
                  "tool_trace", "rag_trace", "pending_issue", "case_attachment"):
        con.execute(f"delete from {table} where case_id=?", (case_id,))
    con.commit()
    con.close()

    ck = sqlite3.connect(ROOT / "checkpoint.db")
    for table in ("writes", "checkpoints"):
        ck.execute(f"delete from {table} where thread_id=?", (case_id,))
    ck.commit()
    ck.close()


def main() -> int:
    with TestClient(app, raise_server_exceptions=False) as client:
        opts = client.get("/meta/options").json()
        by_role = {i["role_name"]: i for i in opts["identities"]}
        employee = by_role["员工"]

        purge(CASE_ID)
        r = client.post("/cases", headers=hdr(employee), json={
            "case_id": CASE_ID, "employee_id": employee["employee_id"],
            "trip_task": "追加批准链路验证", "trip_location": "北京",
            "trip_time": "2026-12-12", "estimated_cost_cents": AMOUNT,
            "amount_cents": AMOUNT, "projects": ["P101"],
            "submitted_materials": ["票据", "行程单"], "missing_documents": [],
            "has_duplicate": False, "over_standard": False, "free_text_note": "",
        })
        check("建单（5600 元）", r.status_code == 200, str(r.json().get("status")))
        pending = r.json().get("pending") or {}

        seen: list[str] = []
        additional_checked = False
        for step in range(12):
            if not pending:
                break
            node, role = pending.get("node", ""), pending.get("role", "")
            seen.append(f"{node}/{role}")

            ident = by_role.get(role)
            check(f"卡点 {node} 的岗位「{role}」在演示身份表里有人",
                  ident is not None, "" if ident else "缺口：没人能认领这个卡点")
            if ident is None:
                break

            if node == "N6" and pending.get("question") == "是否追加批准？":
                # ② 财务负责人必须查得到这张单，否则点进去就是 404
                g = client.get(f"/cases/{CASE_ID}", headers=hdr(ident))
                check("追加批准：财务负责人查得到这张单（不是 404）",
                      g.status_code == 200, f"{g.status_code}")
                if g.status_code == 200:
                    check("查单返回的 pending 就是追加批准",
                          (g.json().get("pending") or {}).get("question") == "是否追加批准？",
                          str(g.json().get("pending"))[:80])
                td = client.get("/cases/todos", headers=hdr(ident)).json()
                check("追加批准：这张单出现在财务负责人待办里",
                      CASE_ID in [i["case_id"] for i in td.get("items", [])],
                      f"待办 {len(td.get('items', []))} 张")
                additional_checked = True

            action = PREFER.get(node)
            r = client.post(f"/cases/{CASE_ID}/decisions", headers=hdr(ident), json={
                "node": node, "role": role, "action": action,
                "fields": {}, "note": "链路验证",
            })
            check(f"作答 {node}.{action}（{role}）", r.status_code == 200,
                  f"{r.status_code} {str(r.json())[:80]}")
            if r.status_code != 200:
                break
            body = r.json()
            pending = body.get("pending") or {}
            if not pending and body.get("status") in ("已付款", "暂停"):
                check(f"链路终点状态 = {body.get('status')}", True, "")
                break

        check("确实走到了追加批准这一步", additional_checked, f"经过 {len(seen)} 个卡点")
        # 卡点序列必须完整：checkpoint 残留会让 N4 被静默跳过，
        # 而"少了 N4 却全绿"正是这类验证最容易放过自己的地方
        check("卡点序列包含 N4（图状态不是残留的）",
              any(s.startswith("N4/") for s in seen), " → ".join(seen))
        final = client.get(f"/cases/{CASE_ID}", headers=hdr(by_role["财务审核员"])).json()
        check("最终状态已推进（不是卡在待批准）",
              final.get("status") in ("已批准待付款", "已付款"), str(final.get("status")))
        print("\n卡点序列：", " → ".join(seen))

    print(f"\n=== 结果：{len(PASS)}/{len(PASS) + len(FAIL)} ===")
    for f in FAIL:
        print("  - 失败：", f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
