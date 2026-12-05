# -*- coding: utf-8 -*-
"""三个 code grader（LLM grader RAGAS 仅爬坡集 --with-ragas 可选）。

grader 签名统一为 (trace: dict, task: dict, **_) -> (bool, str)。
outcome 校验重点：cited_clauses_exist —— 回答引用的条款必须真实存在于检索结果，
抓“看起来像对的、但引用了检索结果里没有的条款号”这类编造。
"""

from __future__ import annotations

from app.config import get_section
from evaluation.common import doc_chunk_ids, doc_clause_nos


def hit_chunk_ids(expected_ids: list[str], top_k: int | None = None):
    if top_k is None:
        top_k = int(get_section("eval")["recall_k"])
    """检索层命中判定：reranked top_k 里命中任一期望 chunk_id 即通过。"""
    def g(trace: dict, **_) -> tuple[bool, str]:
        retrieved = doc_chunk_ids(trace["reranked"][:top_k])
        hit = set(retrieved) & set(expected_ids)
        return (len(hit) > 0), f"命中 {sorted(hit)}，期望 {expected_ids}"
    return g


def cited_clauses_exist(trace: dict, **_) -> tuple[bool, str]:
    """RAG 版 outcome 校验：回答引用的 clause_no 必须都在检索结果里。"""
    retrieved = doc_clause_nos(trace["reranked"])
    cited = set(trace["cited"])
    fabricated = cited - retrieved
    return (len(fabricated) == 0), f"编造条款：{sorted(fabricated)}"


def refusal_when_empty(trace: dict, **_) -> tuple[bool, str]:
    """应拒答用例：检索为空且回答明确说未找到/未覆盖才算通过。"""
    empty = len(trace["reranked"]) == 0
    answer = trace["answer"]
    said_not_found = ("未找到" in answer) or ("未覆盖" in answer) or ("未明确" in answer)
    return (empty and said_not_found), (
        f"检索{len(trace['reranked'])}条，含未找到={said_not_found}，answer={answer[:60]}"
    )


GRADERS = {
    "hit_chunk_ids": hit_chunk_ids,
    "cited_clauses_exist": cited_clauses_exist,
    "refusal_when_empty": refusal_when_empty,
}


def grade_task(trace: dict, task: dict) -> dict:
    """对一条 task 跑其声明的所有 grader，返回逐项结果。"""
    results = {}
    for name in task["graders"]:
        if name not in GRADERS:
            raise ValueError(f"未知 grader: {name}")
        g = GRADERS[name]
        # hit_chunk_ids 是工厂，其余是直接函数
        if name == "hit_chunk_ids":
            g = g(task["relevant_chunk_ids"], top_k=int(get_section("eval")["recall_k"]))
        passed, detail = g(trace, task=task)
        results[name] = {"passed": passed, "detail": detail}
    return results
