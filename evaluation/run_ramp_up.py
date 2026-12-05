# -*- coding: utf-8 -*-
"""跑爬坡集：Recall@5 + 失败聚类；可选 --with-ragas。

    python evaluation/run_ramp_up.py
    python evaluation/run_ramp_up.py --with-ragas   # 可选 LLM judge（需额外依赖/密钥）

先看失败簇归因，再看总分：修最大的失败簇，验证“修一个等于修六个”。
回归集不跑 RAGAS（LLM judge 有随机性，不适合 pass/fail）；拒答类始终 code grader 判定。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# 评估项目隔离：必须早于任何 app 导入
os.environ["LANGSMITH_PROJECT"] = "reimbursement-rag-eval"
if not os.environ.get("LANGSMITH_API_KEY"):
    os.environ["LANGSMITH_TRACING"] = "false"

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import get_section
from app.rag.rag_service import RagService
from evaluation.common import load_tasks
from evaluation.harness import aggregate, save_report


def try_ragas(result: dict) -> None:
    """可选 RAGAS faithfulness：缺依赖或 key 时明确提示，不影响 code grader 结果。"""
    try:
        from ragas import evaluate
        from ragas.metrics import faithfulness
    except ImportError:
        print("\n[RAGAS] 未安装 ragas，跳过。安装：pip install ragas")
        return
    if not os.environ.get("OPENAI_API_KEY"):
        print("\n[RAGAS] 未设置 OPENAI_API_KEY，跳过。")
        return
    tasks = {t["query"]: t for t in load_tasks("ramp_up")}
    rows = []
    for rec in result["records"]:
        t = rec["trials"][0]["transcript"]
        rows.append({
            "question": rec["query"],
            "answer": t["answer"],
            "contexts": [d["page_content"] for d in t["reranked"]],
            "ground_truth": tasks.get(rec["query"], {}).get("reference_answer", ""),
        })
    if not rows:
        return
    try:
        from datasets import Dataset
        score = evaluate(Dataset.from_list(rows), metrics=[faithfulness])
        print(f"\n[RAGAS] faithfulness = {score['faithfulness']:.4f}")
    except Exception as exc:  # RAGAS 依赖多，失败只提示不中断
        print(f"\n[RAGAS] 运行失败（不影响 code grader）：{type(exc).__name__}: {str(exc)[:120]}")


def main() -> int:
    parser = argparse.ArgumentParser(description="跑爬坡集（Recall@5 + 失败聚类）")
    parser.add_argument("--with-ragas", action="store_true", help="可选 RAGAS faithfulness")
    args = parser.parse_args()

    rag = RagService()
    result = aggregate("ramp_up", rag)
    s = result["summary"]
    path = save_report(result)

    recall_key = f"avg_recall@{get_section('eval')['recall_k']}"
    print("=== 爬坡集 ===")
    print(f"总数 {s['total']}  通过 {s['passed']}  失败 {s['failed']}  "
          f"平均Recall@{get_section('eval')['recall_k']} {s[recall_key]}")
    print("\n失败聚类（先看归因，再看总分）：")
    if not s["fail_clusters"]:
        print("  无失败")
    for name, info in s["fail_clusters"].items():
        print(f"  [{name}] {info['count']} 条:")
        for q in info["queries"]:
            print(f"      - {q}")
    print(f"\n报告快照: {path}")

    if args.with_ragas:
        try_ragas(result)
    return 0  # 爬坡集是调优参考，失败不视为命令失败


if __name__ == "__main__":
    sys.exit(main())
