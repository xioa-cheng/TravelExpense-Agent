# -*- coding: utf-8 -*-
"""工具内部共享：LLM 调用点 + ReAct 轮数上限 + 制度解释压缩与轨迹回填。

所有 LLM 调用都走这里：记一笔只读 llm_calls，再调注入的真模型客户端。
无 mock、无静默降级——没配 key 在构造 LLMClient 时就会报错。
max_rounds 从 config.yaml 的 llm.max_rounds 读取（env LLM_MAX_ROUNDS 可覆盖）。

compress_basis / attach_basis 放这里是为了让 _pipeline 能复用（工具结果处理器
统一调它），同时避免 explain_rule 与 n3_precheck 互相 import 成环。
"""
from __future__ import annotations

import re

from app.config import get_section
from app.models.schemas import LLMClient

_CLAUSE_RE = re.compile(r"第\s*\d+\s*条|C\d+-\d+")
_PATH_RE = re.compile(r"\*\*(路径[一二三四五六七八九十][^*]*)\*\*")
_CONSEQ_RE = re.compile(r"-\s*后果[：:]\s*([^\n]+)")


def max_rounds() -> int:
    return int(get_section("llm")["max_rounds"])


def model_chars() -> int:
    """制度解释的压缩上限（config.yaml llm.explain_rule_chars）。"""
    return int(get_section("llm").get("explain_rule_chars", 160))


def compress_basis(basis: str, limit: int | None = None) -> str:
    """把制度解释压成结论版：条款号 + 路径名 + 后果首句。

    只做抽取、不调模型、不引入原文没有的事实，所以不可能编造条款号。
    压缩后的版本同时用于模型上下文和落库（tool_trace / rag_trace.basis）；
    检索到的条款原文（hits[].content）不受影响，始终完整留档。

    压缩前的典型输入是 format_basis 生成的 600 余字 markdown（路径一/路径二
    各列一遍依据、后果、路径关系、决定边界）；压缩后约 100 字，条款号前置，
    即使超长被截断也不会丢依据。
    """
    limit = model_chars() if limit is None else limit
    if not basis or len(basis) <= limit:
        return basis

    clauses = list(dict.fromkeys(_CLAUSE_RE.findall(basis)))
    paths = [p.strip() for p in _PATH_RE.findall(basis)]
    conseqs = [c.strip().rstrip("。；") for c in _CONSEQ_RE.findall(basis)]

    if paths:
        parts = []
        for i, path in enumerate(paths):
            tail = conseqs[i] if i < len(conseqs) else ""
            tail = re.sub(r"[（(][^）)]*[）)]", "", tail).strip()   # 条款号已前置，去掉嵌套备注
            if len(tail) > 40:
                tail = tail[:40] + "…"
            parts.append(f"{path}（{tail}）" if tail else path)
        core = "；".join(parts)
    else:                                   # 格式不符预期（非 markdown 路径）→ 兜底取首段
        core = " ".join(basis.split())[:limit]

    head = f"〔条款 {'、'.join(clauses)}〕" if clauses else ""
    text = f"{head}{core}；由唐映秋决定"
    return text if len(text) <= limit + 40 else text[: limit + 40].rstrip("；、") + "…"


def attach_basis(ctx: dict, location: str, basis: str) -> None:
    """把解释文本回填到本次检索（含同义词扩展轮）的最后一条轨迹。"""
    for rec in reversed(ctx.get("rag_trace", [])):
        if str(rec.get("location", "")).startswith(location):
            rec["basis"] = basis
            return


async def call_llm(
    ctx: dict,
    llm: LLMClient,
    location: str,
    purpose: str,
    messages: list[dict] | None = None,
) -> str:
    """调真模型：记入只读 llm_calls；messages 缺省时用 purpose 作简单 prompt。

    失败时把状态追加到同一条记录再抛出——否则审计只看到“调用过”，
    分不清是真跑了还是抛错，异常降级会变成无声降级。

    异步的理由：N3 一轮可能并行发起多个工具调用，其中 explain_rule 与
    check_duplicate 都要等模型。同步调用会把等待变成阻塞，并行就退化成串行。

    失败标记必须按**位置**写回，不能用 `[-1]`：并发时另一个工具的记录可能
    已经追加在后面，`[-1]` 会把"失败"标到别人头上——真失败的那条看起来干净，
    成功的工具被记成失败，审计追责直接追反（实测：check_duplicate 抛错，
    标记却落在 explain_rule 上）。append 与取位置之间没有 await，所以位置可靠。
    """
    ctx["llm_calls"].append(f"{location}: {purpose}")
    pos = len(ctx["llm_calls"]) - 1
    msgs = messages or [{"role": "user", "content": purpose}]
    try:
        return await llm.achat(msgs)
    except Exception as exc:
        ctx["llm_calls"][pos] += f" [FAILED {type(exc).__name__}: {str(exc)[:80]}]"
        raise
