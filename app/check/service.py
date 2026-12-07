# -*- coding: utf-8 -*-
"""装配层：身份 → 会话锁 → 载入短期记忆 → 跑图 → 写回会话。

这里不做任何业务判断。它只负责把"一次提问"包成一个 run：
一个 run 一个 thread_id、一份独立预算、一份 checkpoint。

异步之后一条 run 的生命周期是：
    async with session_lock(...)      # 同一会话互斥，抢不到直接 409
        memory = await store.load()   # 线程内读
        final  = await graph.ainvoke()  # 模型等待期让出循环，同机其它提问继续
        await store.save()            # 线程内写
锁跨越了这几段 await，所以用的是"占位集合"而不是线程锁（见 session.py）。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any

from app.check.session import SessionStore, session_lock
from app.check.state import new_state
from app.models.scope import Viewer

RECURSION_LIMIT = 25


@dataclass
class CheckService:
    graph: Any
    store: SessionStore

    async def ask(self, *, question: str, viewer: Viewer, session_id: str | None = None) -> dict:
        question = (question or "").strip()
        if not question:
            raise ValueError("question 不能为空")

        session_id = session_id or f"S-{uuid.uuid4().hex[:10]}"
        run_id = f"RUN-{uuid.uuid4().hex[:12]}"
        started = time.perf_counter()

        async with session_lock(session_id):
            memory = await self.store.load(session_id, str(viewer.employee_id or viewer.user_id or ""))
            state = new_state(
                run_id=run_id,
                viewer={
                    "user_id": viewer.user_id,
                    "role": viewer.role,
                    "employee_id": viewer.employee_id,
                    "projects": list(viewer.projects),
                    "display_name": viewer.display_name,
                },
                session_id=session_id,
                question=question,
                session=memory,
            )
            final = await self.graph.ainvoke(
                state,
                config={"configurable": {"thread_id": run_id}, "recursion_limit": RECURSION_LIMIT},
            )
            await self._save(session_id, viewer, memory, question, final)

        facts = final.get("answer_facts") or {}
        return {
            "run_id": run_id,
            "session_id": session_id,
            "answer": final.get("answer_text", ""),
            "verdict": final.get("verdict", ""),
            "intent": final.get("intent", ""),
            "entities": final.get("entities", {}),
            "tool_calls": len(final.get("plan") or []),
            "evidence_ids": list((final.get("evidence_index") or {}).keys()),
            "budget_left": final.get("budget", {}),
            "cases": [c["case_no"] for c in facts.get("cases", [])],
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }

    async def _save(self, session_id: str, viewer: Viewer, memory: dict, question: str, final: dict) -> None:
        facts = final.get("answer_facts") or {}
        # 只把这一轮**确实查到**的单号记为已确认实体；查不到的不进记忆，
        # 否则下一轮"这单"会指到一张根本不存在的单上。
        confirmed = [c["case_no"] for c in facts.get("cases", [])]
        entities = dict((memory.get("entities") or {}))
        if confirmed:
            entities["case_nos"] = confirmed[:2]
        turns = list(memory.get("turns") or [])
        turns.append({"q": question, "a": (final.get("answer_text") or "")[:400]})
        # 只记引用编号，不记条款正文与工具原文：正文留在 evidence/知识库，按 id 取。
        prev_clauses = [
            c.get("clause_no", "") for c in (facts.get("policy") or []) if c.get("clause_no")
        ][:5]
        prev_evidence_ids = list((final.get("evidence_index") or {}).keys())[:8]
        await self.store.save(
            session_id=session_id,
            viewer={
                "user_id": viewer.user_id,
                "role": viewer.role,
                "employee_id": viewer.employee_id,
            },
            turns=turns,
            entities=entities,
            last_answer=(final.get("answer_text") or "")[:400],
            prev_clauses=prev_clauses,
            prev_evidence_ids=prev_evidence_ids,
        )
