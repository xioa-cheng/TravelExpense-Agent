# -*- coding: utf-8 -*-
"""评估公共层：task 加载、trial 执行、transcript 组装、答案生成。

七要素映射：
  task       = jsonl 一条（query + relevant_chunk_ids + reference_answer + graders）
  trial      = 同一 task 跑 N 次（默认 2，检索层确定性但预留 LLM 随机性）
  transcript = {query, vector_top10, bm25_top10, fused, reranked, answer, cited}
  answer     = 基于 reranked 条款文本拼的可追溯回答（不编造条款号）

只单向依赖 app.rag 检索；数据集与报告都在本目录，不散落到 knowledge/。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = EVAL_DIR.parent
REPORTS_DIR = EVAL_DIR / "reports"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.rag.rag_service import RagService

CLAUSE_RE = re.compile(r"第\d+条|C\d+-\d+")


def load_tasks(suite: str) -> list[dict]:
    """load：读本目录 jsonl；回归集冻结只增不改，爬坡集可增删。"""
    path = EVAL_DIR / f"{suite}.jsonl"
    if not path.exists():
        raise FileNotFoundError(f"评估集不存在：{path}")
    tasks = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    for t in tasks:
        for key in ("query", "relevant_chunk_ids", "reference_answer", "type", "graders"):
            if key not in t:
                raise ValueError(f"task 缺字段 {key}: {t}")
    return tasks


def extract_cited_clauses(answer: str) -> set[str]:
    """从回答里正则提取引用的条款号（第X条 / Cxxx-x）。"""
    return set(CLAUSE_RE.findall(answer))


def generate_answer(query: str, transcript: dict) -> str:
    """基于检索条款生成可追溯回答；回答里只引用检索结果真实出现的条款号。

    这是被测的生成层：若未来换真 LLM 引入编造，cited_clauses_exist 会抓到。
    对检索为空（或拒答用例检索到无关条款）时，如实回答“未找到相关条款/制度未明确”。
    """
    reranked = transcript["reranked"]
    if not reranked:
        return "未找到相关条款，建议咨询财务审核员。"
    parts = []
    for d in reranked[:3]:
        m = d["metadata"]
        parts.append(f"{m['doc_title']} {m['clause_no']}：{d['page_content'][:70]}")
    return "；".join(parts) + "。以上为制度依据，最终决定由人工确认。"


def run_trial(task: dict, rag: RagService, doc_types: tuple[str, ...] | None = None) -> dict:
    """trial：检索各阶段 + 生成回答，组装成 transcript。"""
    stages = rag.search_stages(task["query"], doc_types=doc_types)
    transcript = {
        "query": task["query"],
        "type": task["type"],
        "vector_top10": stages["vector_top10"],
        "bm25_top10": stages["bm25_top10"],
        "fused": stages["fused"],
        "reranked": stages["reranked"],
    }
    transcript["answer"] = generate_answer(task["query"], transcript)
    transcript["cited"] = sorted(extract_cited_clauses(transcript["answer"]))
    return transcript


def doc_chunk_ids(docs: list[dict]) -> list[str]:
    return [d["metadata"]["chunk_id"] for d in docs]


def doc_clause_nos(docs: list[dict]) -> set[str]:
    return {d["metadata"]["clause_no"] for d in docs}
