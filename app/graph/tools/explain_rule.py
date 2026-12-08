# -*- coding: utf-8 -*-
"""规则解释工具：RAG 唯一落点 1（N3）。

build_query → rag_retrieve（≤2 轮规则同义词扩展）→ 基于条款生成带条款号的解释。
检索不到标“规则未覆盖，需唐映秋判断”，不调 LLM、不编造。
同时提供 N5 未决事项引用所需的 RAG 落点 2（retrieve_pending_rule）。

图只调注入的 RagService.search(query, doc_types) 接口，不直连向量库。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.config import get_section
from app.graph.tools._common import call_llm
from app.models.schemas import Clause, RagService, doc_to_clause

if TYPE_CHECKING:
    from app.models.schemas import LLMClient


def _doc_types() -> tuple[str, ...]:
    return tuple(get_section("rag")["doc_types"])


def _synonyms() -> dict[str, list[str]]:
    """规则型同义词表：从 config.yaml 的 rag.synonyms 读取，不调大模型改写查询。"""
    return get_section("rag")["synonyms"]


def build_query(situation: str) -> str:
    """情形 → 检索词；具体 query 构造后续优化。"""
    mapping = {
        "over_standard": ("住宿标准", "超标", "例外审批", "核减"),
        "pending_project": ("项目承担不清", "预算不足", "未决事项"),
        "payment_batch": ("付款批次", "截单"),
    }
    return " ".join(mapping[situation]) if situation in mapping else situation


def rag_retrieve(query: str, ctx: dict, rag: RagService, location: str) -> list[Clause]:
    """调注入的 rag.search（LangSmith Document 格式），转回 Clause；轨迹只读。

    轨迹自包含：命中条款的标题、条款号、正文全文都随记录一起留下，
    配合 _pipeline 回填的解释文本，一条记录就能回答
    "命中哪条 + 那条写了什么 + AI 怎么解释"，不必再跳到 tool_trace 去拼。
    """
    docs = rag.search(query, doc_types=_doc_types())
    hits = [doc_to_clause(d) for d in docs]
    ctx["rag_trace"].append({
        "location": location,
        "query": query,
        "doc_types": list(_doc_types()),
        "hit_basis": [f"{h.doc_title} {h.clause_no}" for h in hits],  # 兼容旧消费点
        "hits": [{
            "chunk_id": h.chunk_id,
            "clause_no": h.clause_no,
            "doc_title": h.doc_title,
            "doc_type": h.doc_type,
            # 分数原本在 Clause 里就有，之前没落库——界面要展示"这条有多可信"
            # 就得回头重算一次检索，等于白丢了一次已经算过的信息
            "score": round(float(h.score or 0.0), 4),
            "content": h.content,
        } for h in hits],
        "basis": "",   # 上下文层（_pipeline.process_rag_basis）回填压缩版
    })
    return hits


def expand_query(query: str) -> str:
    """未命中时按同义词表扩展（最多 2 轮，不调大模型）。"""
    words = query.split()
    synonyms = _synonyms()
    extra = [w for word in words for w in synonyms.get(word, ())]
    new_words = list(dict.fromkeys(words + extra))
    return " ".join(new_words) if new_words != words else query + " 制度 条款"


def rag_retrieve_with_expand(
    query: str, ctx: dict, rag: RagService, location: str
) -> list[Clause]:
    """首检未命中 → 同义词扩展重试，轮数由 config.yaml 的 rag.expand_rounds 控制。"""
    hits = rag_retrieve(query, ctx, rag, location)
    rounds = 0
    expand_rounds = int(get_section("rag")["expand_rounds"])
    while not hits and rounds < expand_rounds:
        rounds += 1
        hits = rag_retrieve(expand_query(query), ctx, rag, f"{location}.expand{rounds}")
    return hits


async def format_basis(
    hits: list[Clause], ctx: dict, location: str, llm: "LLMClient | None" = None
) -> str:
    """基于检索条款生成带条款号的解释；检索不到标“规则未覆盖”，不编造。

    真模型可能编造条款号：生成后校验引用的条款号必须都在检索结果里，
    否则回退到规则拼接（只列真实命中），保证 cited_clauses_exist 成立。
    """
    import re

    if not hits:
        basis = "规则未覆盖，需唐映秋判断"
    else:
        clause_list = "；".join(f"{h.doc_title} {h.clause_no}" for h in hits)
        fallback = f"可选路径及后果（依据：{clause_list}）；选哪条由唐映秋决定"
        if llm is None:
            basis = fallback
        else:
            allowed = {h.clause_no for h in hits}
            clause_text = "\n".join(
                f"- {h.doc_title} {h.clause_no}: {h.content[:300]}" for h in hits
            )
            raw = await call_llm(
                ctx, llm, f"{location}.llm_explain", "基于制度条款生成可选路径及后果",
                messages=[
                    {"role": "system", "content": (
                        "你是差旅报销制度解释助手。只用给定条款说明可选路径及后果，"
                        "条款号必须原样引自给定清单，禁止编造条款号或制度；"
                        "不要替审核员做决定，结尾说明由审核员决定。"
                    )},
                    {"role": "user", "content": f"给定条款：\n{clause_text}\n\n请给出可选路径及后果。"},
                ],
            )
            cited = set(re.findall(r"第\s*\d+\s*条|C\d+-\d+", raw))
            # 案例条款号形如“确认1 / 两次确认留痕”，用子串兜底校验
            fabricated = {c for c in cited if not any(c in a or a in c for a in allowed)}
            # 编造 → 回退到只用真实条款的规则拼接
            basis = fallback if fabricated else f"{raw.strip()}；选哪条由唐映秋决定"

    # 只返回完整解释：压缩与轨迹回填属上下文策略，由 _pipeline 统一处理，
    # 本工具不知道模型最终看到多长（检索命中的条款原文在 hits 里始终完整）。
    return basis


async def explain_rule(
    state: ReimbursementState, ctx: dict, rag: RagService | None = None,
    llm: "LLMClient | None" = None, **kwargs
) -> str:
    """RAG 落点 1：检索差旅制度/标准/例外条件，解释带条款号。"""
    situation = "over_standard" if state.get("over_standard") else state.get("free_text_note") or "over_standard"
    hits = rag_retrieve_with_expand(
        build_query(situation), ctx, rag, "N3.explain_rule.rag_retrieve"
    )
    return await format_basis(hits, ctx, "N3.explain_rule", llm)


async def retrieve_pending_rule(
    ctx: dict, rag: RagService, gap: str, llm: "LLMClient | None" = None
) -> str:
    """RAG 落点 2：N5 未决事项依据；只解释依据，不决定是否阻塞。"""
    query = f"{build_query('pending_project')} {gap}"
    hits = rag_retrieve_with_expand(query, ctx, rag, "N5.retrieve_pending_rule")
    return await format_basis(hits, ctx, "N5.retrieve_pending_rule", llm)
