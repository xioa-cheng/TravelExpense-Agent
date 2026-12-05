# -*- coding: utf-8 -*-
"""跑回归集（冻结底线）：任何 grader fail 即 fail，不做失败聚类。

    python evaluation/run_regression.py

评估 trace 进独立 LangSmith 项目 reimbursement-rag-eval，不污染开发 trace。
无 API key 时自动关 tracing（避免多次 trial 打 401 噪音）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# 评估项目隔离：必须早于任何 app 导入（langsmith 在 import 时读环境变量）
os.environ["LANGSMITH_PROJECT"] = "reimbursement-rag-eval"
if not os.environ.get("LANGSMITH_API_KEY"):
    os.environ["LANGSMITH_TRACING"] = "false"

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import get_section
from app.rag.rag_service import RagService
from evaluation.harness import aggregate, save_report


def main() -> int:
    rag = RagService()
    result = aggregate("regression", rag)
    s = result["summary"]
    path = save_report(result)

    recall_key = f"avg_recall@{get_section('eval')['recall_k']}"
    print("=== 回归集（冻结底线）===")
    print(f"总数 {s['total']}  通过 {s['passed']}  失败 {s['failed']}  "
          f"平均Recall@{get_section('eval')['recall_k']} {s[recall_key]}")
    print("\n失败用例（直接定位，不做聚类）：")
    failed = [r for r in result["records"] if not r["passed"]]
    if not failed:
        print("  无")
    for r in failed:
        detail = "; ".join(
            f"{k}={v['detail']}" for t in r["trials"] for k, v in t["grades"].items() if not v["passed"]
        )
        print(f"  - {r['query']}: {detail[:120]}")
    print(f"\n报告快照: {path}")
    return 0 if s["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
