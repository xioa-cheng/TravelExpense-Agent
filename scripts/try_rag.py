# -*- coding: utf-8 -*-
"""直接在后端代码层跑通 RAG 检索流程（跳过 HTTP、不连业务库、不跑图）。

    python scripts/try_rag.py                       # 默认查询
    python scripts/try_rag.py "付款批次 截单" --doc-types rule
    python scripts/try_rag.py --locations            # 连 N3/N5 两个落点一起验证

流程：分词 → 向量top10 + BM25top10 → RRF 融合 → rerank top5。
需要先建索引：python scripts/indexer/build_index.py --rebuild
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.observability.tracing import silence_for_tests

silence_for_tests()          # 试跑默认不上报

from app.rag.rag_service import RagService


def show_hits(query: str, hits: list) -> None:
    """hits 为 LangSmith Document 列表（search 的直接返回）。"""
    print(f"查询: {query}")
    for i, d in enumerate(hits, 1):
        m = d["metadata"]
        print(f"  {i}. [{m['doc_type']}] {m['doc_title']} {m['clause_no']}  score={m['score']:.3f}")
        print(f"     {d['page_content'][:90].replace(chr(10), ' ')}")


def check_locations(rag: RagService) -> None:
    """验证 N3 explain_rule / N5 retrieve_pending_rule 两个落点。"""
    from app.graph.tools.explain_rule import retrieve_pending_rule

    print("\n=== 落点 1: N3 explain_rule ===")
    ctx1 = {"rag_trace": [], "llm_calls": []}
    hits1 = rag.search("住宿标准 超标 例外审批 核减", doc_types=("rule", "process", "case"))
    ctx1["rag_trace"].append({
        "location": "N3.explain_rule.rag_retrieve",
        "query": "住宿标准 超标 例外审批 核减",
        "hit_basis": [f"{h['metadata']['doc_title']} {h['metadata']['clause_no']}" for h in hits1],
    })
    assert hits1, "N3 未命中条款"
    print("  命中:", [f"{h['metadata']['doc_title']} {h['metadata']['clause_no']}" for h in hits1[:3]])

    print("\n=== 落点 2: N5 retrieve_pending_rule ===")
    ctx2 = {"rag_trace": [], "llm_calls": []}
    basis = retrieve_pending_rule(ctx2, rag, "P102")
    assert "依据" in basis, basis
    print("  gap_basis:", basis[:120])
    print("  检索轨迹:", [t["location"] for t in ctx2["rag_trace"]])


def main() -> None:
    parser = argparse.ArgumentParser(description="单独试跑 RAG 检索")
    parser.add_argument("query", nargs="?", default="住宿超标 例外审批 核减", help="检索词")
    parser.add_argument("--doc-types", nargs="+", default=None,
                        choices=["rule", "process", "case"], help="文档类型过滤")
    parser.add_argument("--locations", action="store_true", help="连 N3/N5 落点一起验证")
    args = parser.parse_args()

    rag = RagService()
    hits = rag.search(args.query, doc_types=tuple(args.doc_types) if args.doc_types else None)
    if not hits:
        print("未命中（索引未构建？先跑 python scripts/indexer/build_index.py --rebuild）")
        return
    print(f"过滤: {args.doc_types or ['rule','process','case']}")
    show_hits(args.query, hits)

    if args.locations:
        check_locations(rag)
        print("\nALL RAG CHECKS PASSED")


if __name__ == "__main__":
    main()
