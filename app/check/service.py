# -*- coding: utf-8 -*-
"""装配层：身份 → 会话锁 → 载入短期记忆 → 跑图 → 写回会话 → 释放工作记忆。

这里不做任何业务判断。它只负责把"一次提问"包成一个 run：
一个 run 一个 thread_id、一份独立预算、一份 checkpoint。

异步之后一条 run 的生命周期是：
    async with lock(会话键)           # 同一会话互斥，抢不到直接 409
        memory = await store.load()   # Redis（竖降级到 SQLite）
        final  = await graph.ainvoke()  # 模型等待期让出循环，同机其它提问继续
        await store.save()            # 双写：Redis 热存 + SQLite 冷备
      finally: discard(run_id)        # 工作记忆用完即焚
锁跨越了这几段 await，所以用的是"占位"而不是线程锁（见 session.py）。
`store` 与 `lock` 都是可替换的：未配 Redis 时是 SQLite + 进程内占位，
配了则是 RedisSessionStore + RedisSessionLock（见 redis_store.py）。

**为什么要显式释放工作记忆**：客服的 thread_id 是 `run_id`，一次提问一个，
它与主链路的 `case_id` 不是一回事——主链路要长期保存（resume 靠它找 interrupt
位置），客服没有任何跨 run 的 resume 需求（下一轮靠短期记忆接上下文）。
不释放的后果是每问一句就在 checkpointer 里留一份谁都读不到的 State：
落盘版会堆成几十 MB 的死数据，内存版则是一份只增不减的字典。
所以 run 结束就删，这不是"清理"，是把它本该有的生命周期写对。
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from app.check.session import SessionStore, session_key, session_lock
from app.check.state import new_state
from app.models.scope import Viewer
from app.observability import CHECK, agent_context, graph_config

RECURSION_LIMIT = 25
_log = logging.getLogger(__name__)


async def discard_run(graph: Any, run_id: str) -> None:
    """删掉一个 run 的 checkpoint；不支持删除的后端静默跳过。

    失败不往上抛：工作记忆已经不用了，删不掉只是多占一点空间，
    没有理由让它把一次已经成功的提问变成 500。但必须留下日志——
    悄悄删不掉的后果是内存/磁盘慢慢涨，这种问题最难查。
    """
    checkpointer = getattr(graph, "checkpointer", None)
    delete = getattr(checkpointer, "adelete_thread", None)
    if delete is None:
        return
    try:
        await delete(run_id)
    except Exception as exc:                       # 不阻断返回
        _log.warning("释放 run %s 的工作记忆失败：%s: %s", run_id, type(exc).__name__, exc)


@dataclass
class CheckService:
    graph: Any
    store: SessionStore
    # 会话互斥工厂：接受「会话键」，返回异步上下文管理器。
    # 两个实现（进程内 / Redis）签名一致，所以这里只当默认值用。
    lock: Callable[[str], Any] = session_lock

    async def ask(self, *, question: str, viewer: Viewer, session_id: str | None = None) -> dict:
        question = (question or "").strip()
        if not question:
            raise ValueError("question 不能为空")

        session_id = session_id or f"S-{uuid.uuid4().hex[:10]}"
        run_id = f"RUN-{uuid.uuid4().hex[:12]}"
        owner = str(viewer.employee_id or viewer.user_id or "")
        started = time.perf_counter()

        # 锁键与存储键同构：同一编号在不同人手里是两个窗口，互斥也该分开
        try:
            async with self.lock(session_key(owner, session_id)):
                memory = await self.store.load(session_id, owner)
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
                # agent_context(check)：客服整条 run 树（plan→act→工具→RAG→answer）
                # 报给客服自己的 key 与 project，不混进主链路的审批单据流。
                # identity 复用同一份 config：根 run 与图 run 同名同 metadata，
                # 图的节点树才会挂到根下，而不是各建一条 trace。
                # 客服的 run 按「会话」命名而不是 run_id：同一会话连问几句
                # 在界面是同一组，排查"为什么第三句答错了"能顺着看下来。
                cfg = graph_config(
                    run_id,
                    run_name=f"check.ask:{session_id}",
                    tags=("check", "kefu"),
                    metadata={
                        "run_id": run_id,
                        "session_id": session_id,
                        "employee_id": viewer.employee_id,
                        "role": viewer.role,
                    },
                    recursion_limit=RECURSION_LIMIT,
                )
                with agent_context(CHECK, identity=cfg):
                    final = await self.graph.ainvoke(state, cfg)
                await self._save(session_id, viewer, memory, question, final)
        finally:
            # 放在锁外面：抢锁失败（SessionBusy）时也要收掉这个 run_id 的痕迹。
            # 虽然抢锁失败时图还没跑、根本没有 checkpoint，删一次是 no-op，
            # 但"由同一处收尾"比"某些分支记得收尾"更难写错。
            await discard_run(self.graph, run_id)

        facts = final.get("answer_facts") or {}
        return {
            "run_id": run_id,
            "session_id": session_id,
            "answer": final.get("answer_text", ""),
            "verdict": final.get("verdict", ""),
            "intent": final.get("intent", ""),
            # 意图判定走了哪一层（l0_rule / l1_meta / l2_lite / l3_full / fallback）。
            # 对外暴露是为了能统计各层命中率——分层是否划算，要靠这个数说话。
            "intent_how": final.get("intent_how", ""),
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
        # 截断必须在这里做，而不是只让存储层各截一次。
        # 原因是一个真实的 bug：`session._save` 里的 `turns[-max_turns:]` 是重新绑定
        # 局部变量，切片产生新 list，调用方传进 store.save 的那个 list 一条没少。
        # SQLite 内部截了、Redis 用原来那份写，于是 Redis 里每轮 +1 永不回收，
        # 与冷备的轮数永远对不上。在这里截一次，两个后端拿到的是同一份。
        limit = int(getattr(self.store, "max_turns", 6) or 6)
        turns = turns[-limit:]
        # 只记引用编号，不记条款正文与工具原文：正文留在 evidence/知识库，按 id 取。
        prev_clauses = [
            c.get("clause_no", "") for c in (facts.get("policy") or []) if c.get("clause_no")
        ][:5]
        prev_evidence_ids = list((final.get("evidence_index") or {}).keys())[:8]
        if not prev_evidence_ids:
            # 本轮没查库（闲聊、问历史）时保留"最近一次查库"的证据编号。
            # 否则用户查完单、问过一轮"我刚才说啥"、再问"你调了什么工具"，
            # 会答成"没查库"——他问的明明是查单那次。这个字段的语义是
            # 「最近一次查库用了什么」，不是「上一轮用了什么」。
            prev_evidence_ids = list(memory.get("prev_evidence_ids") or [])[:8]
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

    def describe_memory(self) -> dict:
        """health 用：当前跑的是哪套记忆后端、有没有在降级。

        不在这里探测 Redis——health 不该引发额外往返；只报熔断器已经观测到的状态。
        """
        out: dict[str, Any] = {}
        for name, obj in (("store", self.store), ("lock", self.lock)):
            describe = getattr(obj, "describe", None)
            if callable(describe):
                out[name] = describe()
            else:
                out[name] = {"backend": type(obj).__name__}
        return out
