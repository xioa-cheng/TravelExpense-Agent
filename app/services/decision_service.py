# -*- coding: utf-8 -*-
"""DecisionService：提交人工决定 → 校验提问票据 → resume 图 → 落图输出。

三道边界都在这一个方法里，顺序不能换：

① 状态边界：当前卡在哪个节点、该由谁作答，只认 checkpointer 的 interrupt 载荷，
   不认请求体。不一致就拒绝（409/403），绝不让"请求说 N8"写进留痕。
② 幂等边界：每次提问有一个票据 `ask_id`（节点 + 图步数 + 岗位），落到唯一索引上。
   同一票据第二次到达 = 上次 resume 失败后的重试 → 不重复留痕，直接 resume。
③ 身份边界：操作人来自请求头的工号，写进 human_decision 与 case_event。

事务顺序：① 先写人工决定（独立事务，图失败也保留）→ ② 再 resume 图（不占
DB 事务）→ ③ 再写图输出。图执行可能 interrupt 暂停很久，不能占着 DB 事务。
thread_id = case_id，图状态由 checkpointer 持久化，服务重启后仍可 resume。

异步约束与 CaseService 一致：图用 `ainvoke` / `aget_state`，DB 片段写成同步
`_xxx` 私有方法交给 `db_call`。resume 只在 `_resume()` 一处发生——
既是唯一的观测点，也是测试里唯一需要替换的地方。

④ 互斥边界（并发改造后新增）：整段「读快照 → 记决定 → resume → 写结果」按
`case_id` 互斥。唯一索引只能挡住"同一票据写两行"，挡不住"两个请求各 resume 一次
喂给两个不同节点"——后者的结果是单据被推进到错误状态（实测：4 个并发提交全 200，
单据落到"行程未获准"）。互斥是进程内的：主链路用 SQLite + sqlite checkpointer，
本来就不支持多进程共享写，所以进程内互斥等价于全局互斥；将来换 Postgres 多副本，
这里要换成 Redis/DB 锁。
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Any

from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from sqlalchemy.exc import IntegrityError

from app.dao.case_dao import SqlCaseDAO
from app.dao.event_dao import SqlEventDAO
from app.dao.human_decision_dao import SqlHumanDecisionDAO
from app.dao.pending_issue_dao import SqlPendingIssueDAO
from app.dao.rag_trace_dao import SqlRagTraceDAO
from app.dao.tool_trace_dao import SqlToolTraceDAO
from app.db.session import db_call, session_scope
from app.errors import (
    AlreadyAnswered, CaseBusy, CaseNotFound, InvalidAction, NoActiveAsk, RoleMismatch, StateConflict,
)
from app.models.case import (
    CaseRecord,
    CaseResponse,
    EventRecord,
    PendingIssueRecord,
    RagTraceRecord,
    ToolTraceRecord,
)
from app.models.decision import DecisionRequest, HumanDecisionRecord, allowed_actions
from app.models.scope import Viewer
from app.observability import MAIN, agent_context
from app.services.case_service import CaseService
from app.timeutil import to_utc_naive

logger = logging.getLogger(__name__)

# 正在处理中的单据（不要锁对象，只要"谁在用"）：抢不到就直接拒绝。
# set 的"查—加"在 _BUSY_GUARD 内完成，中间没有 await，协程不会交错。
_BUSY: set[str] = set()
_BUSY_GUARD = threading.Lock()


def _claim(case_id: str) -> bool:
    with _BUSY_GUARD:
        if case_id in _BUSY:
            return False
        _BUSY.add(case_id)
        return True


def _release(case_id: str) -> None:
    with _BUSY_GUARD:
        _BUSY.discard(case_id)


class DecisionService:
    def __init__(self, graph: CompiledStateGraph):
        self.graph = graph

    async def submit(self, case_id: str, req: DecisionRequest, actor: Viewer) -> CaseResponse:
        """占位 → 作答 → 释放。占位失败说明这张单正在被处理，重发没有意义。"""
        if not _claim(case_id):
            raise CaseBusy(
                f"单据 {case_id} 正在处理另一条决定，请稍后查询当前待办",
                case_id=case_id,
            )
        try:
            return await self._decide(case_id, req, actor)
        finally:
            _release(case_id)

    async def _decide(self, case_id: str, req: DecisionRequest, actor: Viewer) -> CaseResponse:
        case = await db_call(self._load_case, case_id)
        # 同一个 config 既驱动 resume，也决定 trace 身份：
        # 一次审批对应一条「动作 + 单号」的 run，而不是一坨匿名 LangGraph
        config = CaseService.config(case_id, actor=actor, action=req.action)

        # ---- ① 状态边界：图状态是唯一权威 --------------------------------
        snapshot = await self.graph.aget_state(config)
        if not snapshot.values or not snapshot.tasks:
            raise NoActiveAsk(
                f"单据 {case_id} 当前没有待答问题（状态：{case.status}）",
                case_id=case_id, status=case.status,
            )
        if len(snapshot.tasks) > 1:
            # 并行分支同时挂起时，单次 resume 该喂给谁无法判定，宁可让调用方等待
            raise StateConflict(
                "图当前有多个并行待答任务，暂不支持一次性提交",
                case_id=case_id, task_count=len(snapshot.tasks),
            )
        if not snapshot.tasks[0].interrupts:
            raise StateConflict("当前挂起任务没有提问载荷，无法判定作答对象", case_id=case_id)
        pending = snapshot.tasks[0].interrupts[0].value

        expected = self._expected_ask(pending, snapshot)
        if req.node != expected["node"]:
            raise StateConflict(
                f"单据当前卡在 {expected['node']}，不接受 {req.node} 的决定",
                case_id=case_id, expected=expected,
            )
        if not _role_matches(expected["role"], req.role):
            raise RoleMismatch(
                f"{expected['node']} 当前应由 {expected['role']} 作答，不接受 {req.role}",
                case_id=case_id, expected=expected,
            )
        # 动作也属于"状态边界"：只认该节点定义过的动作。否则一个拼错的值会被
        # 节点算成"非通过"、却被条件边当成"继续往下走"。
        allowed = allowed_actions(expected["node"])
        if req.action not in allowed:
            raise InvalidAction(
                f"{expected['node']} 只接受 {'/'.join(sorted(allowed))}，收到 {req.action!r}",
                case_id=case_id, expected=expected, allowed=sorted(allowed),
            )

        # DTO → 领域对象：HTTP JSON 的 at 是本地墙钟，转成 UTC 再注入图
        fields = dict(req.fields)
        if "at" in fields:
            fields["at"] = to_utc_naive(fields["at"])

        # ---- ② 幂等边界：一张票一份答案 ----------------------------------
        audit_payload = dict(pending.get("payload", {}))
        await db_call(self._record_decision, case_id, req, actor, pending, expected, audit_payload)

        # ---- ②' resume 图（不占 DB 事务；图不碰 DB）----------------------
        result = await self._resume(
            config, {"action": req.action, "fields": fields, "note": req.note}
        )

        # ---- ③ 写图输出（留痕、N3 工具轨迹、RAG 证据、N5 未决事项）--------
        await db_call(self._persist_result, case_id, result, pending, req, actor)

        return CaseService._response(case_id, result)

    async def _resume(self, config: dict, payload: dict[str, Any]) -> dict:
        """恢复图的唯一入口：await 期间事件循环继续服务其它请求。

        追踪也只在这里圈一次上下文——所有审批动作都经过这个口，一处覆盖全部，
        不会出现"某个动作漏了上报"的情况。identity 用同一份 config：业务根 run
        与图 run 共用名字与 metadata，LangGraph 的树才会挂到根上。
        """
        with agent_context(MAIN, identity=config):
            return await self.graph.ainvoke(Command(resume=payload), config)

    # ------------------------------------------------------------------
    # 内部（同步事务片段，统一由 db_call 放进线程执行）
    # ------------------------------------------------------------------
    def _record_decision(
        self, case_id: str, req: DecisionRequest, actor: Viewer,
        pending: dict, expected: dict, audit_payload: dict,
    ) -> None:
        """写一条人工决定；同一票据的重复答案在这里被唯一索引挡下。"""
        with session_scope() as session:
            dao = SqlHumanDecisionDAO(session)
            try:
                dao.append(HumanDecisionRecord(
                    case_id=case_id, node=req.node, role=req.role,
                    question=pending.get("question", ""),
                    decision={"action": req.action, "fields": req.fields, "note": req.note},
                    ai_summary=audit_payload,
                    ask_id=expected["ask_id"], actor_id=actor.employee_id,
                ))
            except IntegrityError:
                # 唯一索引拦下 = 这次提问已经答过。只有"完全同答案"才当重试放行；
                # 否则是同一提问要落两种结论，必须让人看见冲突。
                session.rollback()
                previous = dao.get_by_ask(case_id, expected["ask_id"])
                if previous is None or not _same_answer(previous, req):
                    raise AlreadyAnswered(
                        "同一提问已有不同答案，请刷新后按当前问题重答",
                        case_id=case_id, expected=expected,
                    ) from None
                logger.warning("重复提交同一提问（视为 resume 重试）: %s %s",
                               case_id, expected["ask_id"])

    def _persist_result(
        self, case_id: str, result: dict, pending: dict, req: DecisionRequest, actor: Viewer,
    ) -> None:
        with session_scope() as session:
            SqlCaseDAO(session).update_status(case_id, **CaseService.case_fields(result))
            if result.get("tool_trace"):
                SqlToolTraceDAO(session).append_many(case_id, [
                    ToolTraceRecord(
                        case_id=case_id, round=t["round"], tool_name=t["tool"],
                        args=t.get("args", {}),
                        result_summary={"text": t.get("result_summary", "")},
                    ) for t in result["tool_trace"]
                ])
            if result.get("rag_trace"):
                SqlRagTraceDAO(session).append_many(case_id, [
                    RagTraceRecord(
                        case_id=case_id,
                        node=str(t.get("location", "")).split(".")[0],
                        location=t.get("location", ""),
                        query=t.get("query", ""),
                        doc_types=list(t.get("doc_types", ())),
                        hits=list(t.get("hits", ())),
                        basis=t.get("basis", ""),
                    ) for t in result["rag_trace"]
                ])
            if result.get("pending_issues"):
                SqlPendingIssueDAO(session).append_many(case_id, [
                    PendingIssueRecord(
                        case_id=case_id, issue=i["gap"], owner_role=i["handler"],
                        gap_basis=i.get("gap_basis"),
                    ) for i in result["pending_issues"]
                ])
            # 留痕写的是"真正作答的那个节点"，不是请求体里说的节点
            SqlEventDAO(session).append(EventRecord(
                case_id=case_id, event_type=f"{pending['node']}.{req.action}",
                actor_role=req.role, actor_id=actor.employee_id,
                payload={"note": req.note},
            ))

    def _load_case(self, case_id: str) -> CaseRecord:
        with session_scope() as session:
            case = SqlCaseDAO(session).get(case_id)
        if case is None:
            raise CaseNotFound(f"单据 {case_id} 不存在", case_id=case_id)
        return case

    @staticmethod
    def _expected_ask(pending: dict, snapshot) -> dict:
        """当前提问的权威描述 + 幂等票据。

        ask_id = 节点 @ 图步数 # 岗位（+ 区分键）。三个成分缺一不可：
        - 节点：区分"同一轮里不同节点的提问"
        - 步数：resume 后 step 前进，下一次提问换票（同一 pending 反复查询步数不变）
        - 岗位 + 区分键：N6 会在**同一个 superstep 内**连续 interrupt 两次
          （部门负责人 → 财务负责人追加），两次的 step 相同，靠岗位分开；
          N4 联合项目则是**同一岗位对 P101 / P102 各问一次**，岗位相同，
          只能靠 payload 里的项目分开。

        注意区分键的位置：历史上把项目写进岗位字符串（"项目负责人(P101)"），
        于是 `current_pending_role` 也带着括号，待办箱按角色名相等筛选永远筛不到。
        现在项目留在 payload、只进票据，岗位字段保持纯角色名——两件事解耦。

        异步改造后 `metadata["step"]` 的语义不变（实测 async 下 0 → 1 递增），
        所以票据不会因为换成 ainvoke 而漂移——这是改造前后能对同一条数据
        给出同一个 409 的前提。
        """
        node = str(pending.get("node", ""))
        role = str(pending.get("role", ""))
        project = str((pending.get("payload") or {}).get("项目") or "")
        discriminator = f"{role}[{project}]" if project else role
        step = (snapshot.metadata or {}).get("step")
        if step is None:
            # 老 checkpoint 没有 step：用该快照的创建时刻，仍然"同一 pending 同一票"
            created = getattr(snapshot, "created_at", None)
            stamp = int(created.timestamp()) if created else 0
            ask_id = f"{node}@t{stamp}#{discriminator}"
        else:
            ask_id = f"{node}@{int(step)}#{discriminator}"
        return {"node": node, "role": role, "ask_id": ask_id}


def _role_matches(pending_role: str, role: str) -> bool:
    """岗位比对：只容忍 `项目负责人(P101)` 这种**项目号**后缀，其余括号不放宽。

    为什么要先做括号归一化：库里角色串用的是**全角**括号，只按半角 `(` 切分
    等于没切。这类不一致的失败模式是 409 role_mismatch，看起来像"权限问题"。

    为什么不再剥掉所有括号内容：那会把 `财务审核员（代）` 也匹配成
    `财务审核员`——不报错、权限变大，比 409 难查一个量级。当初要容忍的
    只有"角色名后面跟项目号"这一种真实写法，所以只剥 `(P数字)`。

    带语义的后缀（代理 / 授权 / 临时）必须用独立字段表达，不能塞进角色串：
    这个字段同时被显示、匹配、体例三处消费，改它会一次改三样。
    """
    raw = (pending_role or "").strip()
    want = (role or "").strip()
    if not raw or not want:
        return False
    if raw == want:
        return True
    # 全角/半角括号都认；只匹配末尾的项目号，其余原样保留
    base = re.sub(r"[(（]P\d+[)）]$", "", raw).strip()
    return base == want


def _same_answer(previous: HumanDecisionRecord, req: DecisionRequest) -> bool:
    """判断两次提交是不是"同一答案"：动作、参数、备注都一致才算重试。"""
    decision = previous.decision or {}
    return (
        decision.get("action") == req.action
        and (decision.get("fields") or {}) == (req.fields or {})
        and (decision.get("note") or "") == (req.note or "")
    )
