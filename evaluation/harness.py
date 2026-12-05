# -*- coding: utf-8 -*-
"""Eval Harness 骨架：load → trial → grade → aggregate。

两个 suite：
  regression 冻结守底线，任何 grader fail 即 fail（不做聚类，直接定位）。
  ramp_up    输出 Recall@5 趋势 + 失败聚类，先看失败簇归因，再看总分。

失败簇（按失败模式归类，优先级从高到低）：
  拒答失效           应拒答用例却检索到条款
  检索空结果         非拒答用例检索为空
  检索未命中         relevant chunk 不在 top5
  生成层编造         answer 引用了检索结果里没有的 clause_no
  grader 自身失败    其它 grader 异常
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from app.config import get_section
from evaluation.common import REPORTS_DIR, doc_chunk_ids, load_tasks, run_trial
from evaluation.graders import grade_task


def default_trials() -> int:
    return int(get_section("eval")["trials"])


def default_recall_k() -> int:
    return int(get_section("eval")["recall_k"])


def recall_at_k(trace: dict, expected_ids: list[str], k: int | None = None) -> float:
    if k is None:
        k = default_recall_k()
    if not expected_ids:
        return 1.0 if not trace["reranked"] else 0.0
    got = set(doc_chunk_ids(trace["reranked"][:k]))
    return len(got & set(expected_ids)) / len(expected_ids)


def classify_failure(task: dict, traces: list[dict], graded: list[dict]) -> str:
    """按失败模式归类：一个 task 多次 trial 只要有任一失败，取首个失败簇。"""
    for trace, grades in zip(traces, graded):
        if any(not g["passed"] for g in grades.values()):
            if task["type"] == "refusal" and trace["reranked"]:
                return "拒答失效"
            if not trace["reranked"]:
                return "检索空结果"
            if "cited_clauses_exist" in grades and not grades["cited_clauses_exist"]["passed"]:
                return "生成层编造"
            if "hit_chunk_ids" in grades and not grades["hit_chunk_ids"]["passed"]:
                return "检索未命中"
            return "grader 自身失败"
    return "通过"


def aggregate(suite: str, rag, trials: int | None = None) -> dict:
    """load → trial → grade → aggregate，返回完整结果并落盘快照。"""
    if trials is None:
        trials = default_trials()
    tasks = load_tasks(suite)
    records = []
    clusters: dict[str, list[str]] = defaultdict(list)

    for task in tasks:
        traces = [run_trial(task, rag) for _ in range(trials)]
        graded = [grade_task(t, task) for t in traces]
        # 多次 trial 全部 grader 通过才判 pass（LLM 随机性下更保守）
        passed = all(all(g["passed"] for g in gs.values()) for gs in graded)
        recall_key = f"recall@{default_recall_k()}"
        recall = sum(recall_at_k(t, task["relevant_chunk_ids"]) for t in traces) / trials
        cluster = "通过" if passed else classify_failure(task, traces, graded)
        clusters[cluster].append(task["query"])
        records.append({
            "query": task["query"],
            "type": task["type"],
            "graders": task["graders"],
            "passed": passed,
            recall_key: round(recall, 3),
            "failure_cluster": cluster,
            "trials": [
                {"transcript": t, "grades": g} for t, g in zip(traces, graded)
            ],
        })

    n = len(records)
    recall_key = f"recall@{default_recall_k()}"
    summary = {
        "suite": suite,
        "trials_per_task": trials,
        "total": n,
        "passed": sum(r["passed"] for r in records),
        "failed": sum(not r["passed"] for r in records),
        f"avg_{recall_key}": round(sum(r[recall_key] for r in records) / n, 4) if n else 0.0,
        "fail_clusters": {k: {"count": len(v), "queries": v} for k, v in sorted(
            clusters.items(), key=lambda kv: -len(kv[1])) if k != "通过"},
    }
    return {"summary": summary, "records": records}


def save_report(result: dict) -> Path:
    """每次跑完落 reports/ 快照，便于看趋势。"""
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    s = result["summary"]
    name = f"{s['suite']}_{datetime.now():%Y%m%d_%H%M%S}.json"
    path = REPORTS_DIR / name
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
