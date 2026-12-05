# -*- coding: utf-8 -*-
"""CsService：一次会话的编排。抢锁 → 装配 → 路由 → 域循环 → 收口 → 落库。

七段，每段只做一件事。刻意不做的事：这里不调模型润色答案（那是 synthesize 的活），
也不做跨域协商（域间不通信，需要两域就串行两域）。

降级原则：十种故障都不许变成 500。客服入口出 500 的伤害比答错一次大十倍——
员工会认定"系统又坏了"，然后回微信问人，这个入口就废了。
"""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import replace

from app.cs import tools as registry
from app.cs.dao import dao_scope
from app.cs.domains.specs import get_domain
from app.cs.harness.context import ContextManager
from app.cs.harness.loop import LoopDeps, run_domain_loop
from app.cs.harness.ports import ToolEnv
from app.cs.harness.trace import TraceSink
from app.cs.router import RouteResult, route
from app.cs.state import CSState, PendingAction, PendingActionKind, Stage, now_iso
from app.cs.store.lock import release_lock, try_lock
from app.cs.synthesize import finalize_text, synthesize
from app.cs.text import (CASE_NO_RE, extract_anchors, extract_entities, is_cancel,
                         is_confirm, normalize, pick_ordinal)

# 建单类别由规则推断，不让模型自由填：类别直接决定派给谁，
# 模型填错就会派错人，而这个错误坐席要花半天才发现。
_CATEGORY_RULES = (
    (re.compile(r"上传|附件|传不上|材料|发票|扫描"), "UPLOAD_FAIL"),
    (re.compile(r"不批|没人批|审批|领导|催|拖着"), "APPROVAL_STUCK"),
    (re.compile(r"核减|少算|少了|扣|金额不对"), "DEDUCTION_DISPUTE"),
    (re.compile(r"没到账|到账|打款|付款|批次"), "PAYMENT_DELAY"),
    (re.compile(r"制度|规定|标准|口径|能不能报"), "POLICY_UNCLEAR"),
)


def infer_category(text: str) -> str:
    for pattern, cat in _CATEGORY_RULES:
        if pattern.search(text or ""):
            return cat


def carried_case(turns: list[dict]) -> str:
    """上一轮用户亲口说过的单号。

    只从 **user** 消息里取：assistant 的追问会把两三个候选单号都念一遍，
    从那里继承等于随机挑一张，比不继承更危险。

    注意不能只用 `CASE_NO_RE`（只认 BX 加 10 位数字）：库里大量是 N5GAP002 这种
    人工命名单号，只认正则等于这条继承永远不生效——第一版就是这么白写的。
    """
    from app.cs.text import case_tokens

    for t in reversed(turns or []):
        if (t.get("role") or "") != "user":
            continue
        c = t.get("content") or ""
        nos = CASE_NO_RE.findall(c) or case_tokens(c)
        if nos:
            return nos[-1]
    return ""


def resolve_clarify(query: str, candidates: list[dict]) -> str:
    """用户对"哪一张"的回答：说序号或直接说单号，都算答清了。"""
    if not candidates:
        return ""
    nos = [str(c.get("case_no") or "") for c in candidates]
    for n in CASE_NO_RE.findall(query or ""):
        if n in nos:
            return n
    from app.cs.text import case_tokens
    for t in case_tokens(query or ""):
        if t in [x.upper() for x in nos]:
            return t
    idx = pick_ordinal(query, len(candidates))
    return nos[idx - 1] if idx else ""
    return "OTHER"


class CsService:
    def __init__(self, model, rag=None, ro_scope=None, ctx: ContextManager | None = None) -> None:
        if model is None:
            # 不做静默降级：没有模型就是配错了，让它早点暴露。
            # 自测时显式传 StubModel —— 那是"故意没有模型"，不是"忘了配"。
            raise ValueError("CsService 需要 model（生产传 LLMClient，自测传 StubModel）")
        from app.db.readonly import ro_session_scope

        self.model = model
        self.rag = rag
        self.ro_scope = ro_scope or ro_session_scope
        self.ctx = ctx or ContextManager(model=model)
        self.env = ToolEnv(rag=rag, ro_scope=self.ro_scope, dao_factory=dao_scope)

    # ------------------------------------------------------------------
    def handle(self, session_id: str, query: str, viewer, owner: str | None = None) -> dict:
        """处理一句话，返回结构化结果。同步实现，SSE 由 api 层用线程池包。"""
        query = (query or "").strip()
        if not query:
            return {"answer": "请把问题说得具体一点，比如『北京住宿一天能报多少』。",
                    "stage": Stage.ANSWERED.value, "intent": "", "clauses": [],
                    "suggestions": [], "ticket_no": "", "degrade": "", "trace_id": ""}

        owner = owner or uuid.uuid4().hex[:8]
        if not try_lock(session_id, owner):
            # 抢不到不排队：排队对用户表现为"卡住了"
            return {"answer": "上一条还在处理，稍等一下再发。",
                    "stage": Stage.INTAKE.value, "intent": "", "clauses": [],
                    "suggestions": [], "ticket_no": "", "degrade": "BUSY",
                    "trace_id": ""}

        try:
            return self._run(session_id, query, viewer)
        except Exception as exc:                    # 兜底：绝不 500
            return {"answer": "这次没处理成功，你可以再发一次，或者让我帮你转人工。",
                    "stage": Stage.DEGRADED.value, "intent": "", "clauses": [],
                    "suggestions": [{"label": "转人工", "action": "escalate"}],
                    "ticket_no": "", "degrade": f"SERVICE_ERROR:{type(exc).__name__}",
                    "trace_id": ""}
        finally:
            release_lock(session_id, owner)

    # ------------------------------------------------------------------
    def _load(self, session_id: str, viewer, query: str, *, persist: bool = True) -> dict:
        """一次把本轮需要的会话状态全读出来，出 with 后不再持有事务。

        `persist=False` 供 preview_context 用：预览窗口不能把"看一眼"
        变成往会话里插一条用户消息。
        """
        uid = viewer.user_id or viewer.employee_id
        with dao_scope() as dao:
            row = dao.ensure_session(session_id, uid, viewer.role, viewer.employee_id)
            # 先读历史再写本次消息：否则本次问题会在窗口里出现两次
            # （一次来自历史轮次，一次来自尾部的"[用户这句话]"），模型会当成两个问题。
            turns = dao.recent_messages(session_id, 6)
            if persist:
                dao.append_message(session_id, "user", query)
            pending = PendingAction.from_dict(row.pending_action)
            return {
                "uid": uid,
                "turns": turns,
                "pending": pending,
                "summary": row.summary or "",
                "turn_count": int(row.turn_count or 0),
                "tickets": [{"ticket_no": t.ticket_no, "status": t.status,
                             "title": t.title or ""} for t in dao.list_open_tickets(uid)],
                "memories": dao.list_memory(uid),
            }

    # ------------------------------------------------------------------
    def _run(self, session_id: str, query: str, viewer) -> dict:
        uid = viewer.user_id or viewer.employee_id
        # 每次请求一份 env：session_id 要进工具（建单号要用它做幂等键）
        env = replace(self.env, session_id=session_id)

        loaded = self._load(session_id, viewer, query)
        turns, pending = loaded["turns"], loaded["pending"]
        summary, turn_count = loaded["summary"], loaded["turn_count"]
        tickets, memories = loaded["tickets"], loaded["memories"]

        state = CSState(session_id=session_id, viewer=viewer, query=query)
        state.summary = summary
        state.pending_action = pending
        state.normalized = normalize(query)
        state.entities = extract_entities(state.normalized)
        state.trace_id = uuid.uuid4().hex[:12]
        state.stage = Stage.INTAKE

        # ② 用户取消：清掉待确认动作，不做任何写操作
        if pending is not None and is_cancel(state.normalized):
            return self._persist_simple(
                session_id, state, turn_count,
                answer="好的，这次不建单。如果后面还需要，直接说一声。",
                stage=Stage.ANSWERED, clear_pending=True, intent="",
            )

        user_confirmed = pending is not None and is_confirm(state.normalized)

        # ②' 已确认建单：由代码直接执行。
        # 确认这一步本身已经是明确动作，不需要让模型再决策一次；
        # 走代码路径的好处是确定、可测、且不会因为模型措辞不同而漏建。
        if (user_confirmed and pending is not None
                and pending.kind == PendingActionKind.CONFIRM_CREATE_TICKET.value):
            return self._execute_ticket(session_id, state, turn_count, pending, env)

        # ②'' 上一轮问过"哪一张"：用户回"第2张"或直接报单号，就地解决。
        # 不解析这一步，追问就变成死循环——问完还是问，员工会直接关掉窗口。
        forced = ""
        if pending is not None and pending.kind == PendingActionKind.CLARIFY_CASE.value:
            cands = (pending.payload or {}).get("candidates") or []
            chosen = resolve_clarify(state.normalized, cands)
            if chosen:
                state.entities["case_no"] = [chosen]
                forced = (pending.payload or {}).get("domain") or "progress"
                route_res = RouteResult(domain=forced, confidence=0.99,
                                        reason="CLARIFY_RESOLVED", case_no=chosen)
                pending = None                     # 已解决，别再让下游当成还有待办
                # 循环看到的是"用户这句话"。原话可能只有"第2张"，单号并不在字面上，
                # 模型无从判断查哪一张；把解析结果补进这句话，别让它去猜。
                state.query = f"{state.query}（指的是 {chosen}）"
            else:
                # 没答清（问了别的事）→ 丢掉这次澄清，按正常路由走，别把上一条追问挂死
                pending = None

        # ③ 路由
        if not forced:
            route_res = route(state.normalized, viewer, env, state.entities,
                              model=self.model, pending=pending,
                              carried=carried_case(turns))
        state.pending_action = pending          # 澄清已解决的话，这里要跟着清掉
        state.intent = route_res.domain
        state.stage = Stage.ROUTED

        # 单号是"继承"来的、原话字面上没有 → 补进本轮这句话。
        # 否则模型看到的用户输入是"那它到哪一步了"，只能猜，猜错就是答错别人的单。
        if route_res.case_no and route_res.case_no not in (state.query or ""):
            state.query = f"{state.query}（指的是 {route_res.case_no}）"

        # ④ 用户明确报了一个查不到/无权看的单号：直接说查不到，不解释原因。
        # 不换一张他自己的单来答，也不确认"这个单号存在"（那本身就是信息泄露）。
        if route_res.unavailable:
            return self._persist_simple(
                session_id, state, turn_count,
                answer=(f"你说的 {route_res.unavailable} 我这边查不到。"
                        f"如果是单号抄错了，麻烦核对一下；确实有这张单但看不到，"
                        f"通常是权限范围的问题，可以让我转人工核对。"),
                stage=Stage.ANSWERED, clear_pending=True, intent=route_res.domain,
            )

        # ⑤ 无身份还想查单据：不进域循环。
        # 进去只会连撞 NOT_FOUND，留下一堆 DEGRADED 和知识缺口记录，
        # 把 Curator 的信号源污染成"大家在问不存在的东西"，实际只是没登录。
        if route_res.domain in ("progress", "service") and not route_res.case_no:
            from app.cs.identity import scope_of
            if scope_of(viewer).is_empty:
                return self._persist_simple(
                    session_id, state, turn_count,
                    answer=("查单据要先用公司账号登录，我这边才能确认这些单是不是你的。"
                            "制度类的问题不用登录，你可以直接问。"),
                    stage=Stage.ANSWERED, clear_pending=True, intent=route_res.domain,
                )

        # ⑥ 需要澄清（多张在途单 / 报了个认不出的单号）：写 pending_action，直接问，不调模型
        if route_res.clarify:
            pa = PendingAction(
                kind=PendingActionKind.CLARIFY_CASE.value,
                payload={"candidates": route_res.clarify.get("candidates") or [],
                         "question": route_res.clarify.get("question", ""),
                         # 记住是哪个域问的：用户回"第2张"时要回到同一个域继续办，
                         # 而不是重新猜一遍意图
                         "domain": route_res.domain},
                asked_at=now_iso(),
            )
            return self._persist_simple(
                session_id, state, turn_count,
                answer=route_res.clarify.get("question", "你说的是哪一张单？"),
                stage=Stage.CLARIFY, pending=pa, intent=route_res.domain,
            )

        if route_res.case_no:
            nos = state.entities.setdefault("case_no", [])
            if route_res.case_no not in nos:
                nos.append(route_res.case_no)

        # ④' 进 service 域但还没确认：先由代码追问，不调模型。
        # 建单是承诺，必须拿到明确确认；让模型去问，问不问、问全不全全看它心情。
        if route_res.domain == "service" and not user_confirmed:
            cat = infer_category(state.normalized)
            case_no = (state.entities.get("case_no") or [""])[0]
            pa = PendingAction(
                kind=PendingActionKind.CONFIRM_CREATE_TICKET.value,
                payload={"category": cat, "case_no": case_no,
                         "title": f"{cat}：{(state.query or '')[:28]}",
                         "detail": (state.query or "")[:300]},
                asked_at=now_iso(),
            )
            rel = f"，关联单号 {case_no}" if case_no else ""
            ans = (f"我可以帮你建一张工单（类别 {cat}{rel}）。"
                   f"坐席接手时会看到这张单的当前状态、卡住的原因和你说过的话，不用你再重复一遍。"
                   f"要现在建吗？回复『确认』就行。")
            return self._persist_simple(session_id, state, turn_count, answer=ans,
                                        stage=Stage.CLARIFY, pending=pa, intent="service")

        # ⑤ 域循环
        spec = get_domain(route_res.domain)
        # 本次请求独立的上下文实例：provider 上带请求级状态（工单、近轮），
        # 共用会让上一轮/上一个会话的东西串进这一轮的窗口。
        ctx = self.ctx.fork()
        ctx.set_turns(turns)
        # 必须无条件写（包括空列表）：有 `if tickets:` 判断的话，本轮没有工单时
        # 上一轮的工单会原样留在 provider 里继续被装配。
        # 遍历全部 provider（不能 break）：工单、记忆分属两个 provider，
        # 谁先谁后取决于 DEFAULT_PROVIDERS 的顺序，写死第一个命中就走会漏掉后面的。
        for p in ctx.providers:
            if hasattr(p, "open_tickets"):
                p.open_tickets = tickets
            if hasattr(p, "entries"):
                p.entries = memories

        sink = TraceSink()
        deps = LoopDeps(model=self.model, registry=registry, ctx=ctx,
                        sink=sink, env=env, user_confirmed=user_confirmed)
        outcome = run_domain_loop(spec, state, deps)

        # 调试用：CS_DEBUG=1 时打印模型实际看到的窗口（含证据段是否装配上）
        if os.getenv("CS_DEBUG") == "1":
            for m in ctx.build(spec, state, outcome.evidence):
                print(f"[cs:{m['role']}] {m['content'][:200]}")

        # ⑥ 收口（0 次模型）
        result = synthesize(state, outcome, spec)

        # ⑦ 落库
        ticket_no = ""
        for e in outcome.evidence:
            tn = (e.get("data") or {}).get("ticket_no")
            if tn:
                ticket_no = tn

        stage = Stage.ANSWERED
        if ticket_no:
            stage = Stage.ESCALATED
        elif outcome.status == "FAILED":
            stage = Stage.DEGRADED

        new_summary = summary
        if turn_count and (turn_count + 1) % 6 == 0:
            anchors = extract_anchors("\n".join(m.get("content", "") for m in turns))
            new_summary = ctx.summarize(turns, summary, anchors,
                                        conclusion=result["answer"])

        with dao_scope() as dao:
            dao.append_message(session_id, "assistant", result["answer"], result["clauses"])
            dao.update_session(
                session_id, stage=stage.value, turn_count=turn_count + 1,
                last_degrade=outcome.degrade or "",
                pending_action=None,
                summary=new_summary,
            )
            # 轨迹落库：这张表就是 ReplayModel 的数据源
            for e in outcome.evidence:
                name = e.get("tool") or ""
                if not name or name == "_hint" or not e.get("round"):
                    continue
                dao.append_trace(
                    session_id=session_id, domain=spec.name, round_no=int(e["round"]),
                    tool_name=name, args=e.get("args") or {},
                    ok=bool(e.get("ok")), reason=str(e.get("reason") or ""), ms=0,
                    result={"summary": e.get("summary"), "data": e.get("data")},
                )
            # 答不上来 → 记缺口，供 Curator 取材
            if not any(e.get("ok") for e in outcome.evidence):
                dao.append_gap(session_id, spec.name, query,
                               reason=outcome.degrade or "NO_EVIDENCE")

        # ⑧ 长期记忆：答完之后才写，且必须过三道硬拒
        self._remember(uid, state, outcome)

        out = state.to_public()
        out.update({
            "answer": result["answer"],
            "clauses": result["clauses"],
            "suggestions": result["suggestions"],
            "ticket_no": ticket_no,
            "stage": stage.value,
            "intent": route_res.domain,
            "degrade": outcome.degrade,
            "guard_hits": result["guard_hits"],
            "trace_events": sink.summary(),
        })
        return out

    # ------------------------------------------------------------------
    def _remember(self, uid: str, state: CSState, outcome) -> None:
        """把"查到的结论"沉淀成情景记忆。写不写由规则定，不由模型定。

        三道硬拒（任一命中就不写）：
          1. 没证据 —— evidence_ref 为空。记忆一旦没有溯源，下一轮就会被当成
             事实复述，错误因此被固化，比不记更糟；
          2. 含禁语 —— "三天内到账"这种话写进记忆，等于把它变成公司口径；
          3. 不归属本人 —— 单号必须来自本轮本人可查的结果，别人的单不写。

        刻意不记：寒暄、用户的情绪、以及"没查到"（那是 kb_gap 的活，两条路不混）。
        """
        from app.cs.harness.guard import assert_forbidden

        src = None
        for e in outcome.evidence:
            name = str(e.get("tool") or "")
            if name in ("_hint", "") or not e.get("ok"):
                continue
            if e.get("summary"):
                src = e
                break
        if src is None:                                   # 硬拒 1：没证据
            return

        data = src.get("data") or {}
        case_no = str(data.get("case_no") or "")
        if not case_no:
            nos = (state.entities or {}).get("case_no") or []
            case_no = str(nos[0]) if nos else ""
        if not case_no:                                   # 硬拒 3：不属于任何本人单据
            return

        content = f"{now_iso()[:10]} 查过 {case_no}：{src.get('summary') or ''}"
        if len(content) < 20:                             # 太短的结论没有复用价值
            return
        if assert_forbidden(content):                     # 硬拒 2：禁语
            return

        try:
            with dao_scope() as dao:
                dao.upsert_memory(uid, "episodic", case_no, content[:300],
                                  evidence_ref=f"{src.get('tool')}#{src.get('round')}")
        except Exception:
            pass                                          # 记忆写失败不影响本次回答

    # ------------------------------------------------------------------
    def preview_context(self, session_id: str, query: str, viewer) -> list[dict]:
        """只装配窗口、不调模型也不落库：看清"模型到底看到了什么"。

            模型答错时，第一个要回答的问题永远是"它当时看到了什么"。
            靠猜窗口内容调提示词，等于闭着眼睛改代码。
        """
        loaded = self._load(session_id, viewer, query, persist=False)
        state = CSState(session_id=session_id, viewer=viewer, query=query)
        state.summary = loaded["summary"]
        state.pending_action = loaded["pending"]
        state.normalized = normalize(query)
        state.entities = extract_entities(state.normalized)

        ctx = self.ctx.fork()
        ctx.set_turns(loaded["turns"])
        for p in ctx.providers:
            if hasattr(p, "open_tickets"):
                p.open_tickets = loaded["tickets"]
            if hasattr(p, "entries"):
                p.entries = loaded["memories"]
        # 空证据也要能看结构：用空列表走一遍装配，能确认哪些段挂了、预算够不够
        return ctx.build(get_domain("progress"), state, [])

    # ------------------------------------------------------------------
    def _execute_ticket(self, session_id: str, state: CSState, turn_count: int,
                        pending: PendingAction, env) -> dict:
        """执行已确认的建单。确认过就不再过闸门，但仍要过禁语与身份检查。"""
        p = pending.payload or {}
        args = {
            "category": p.get("category") or "OTHER",
            "title": (p.get("title") or "人工协助")[:40],
            "detail": (p.get("detail") or state.query or "")[:500],
            "case_no": p.get("case_no") or "",
        }
        res = registry.call("create_ticket", args, state.viewer, env)
        ticket_no = (res.data or {}).get("ticket_no", "") if res.ok else ""

        if res.ok:
            answer = (f"已建单：{ticket_no}（类别 {args['category']}）。"
                      f"接下来由坐席跟进，你可以在『我的工单』里看到进展。")
            stage = Stage.ESCALATED
        else:
            answer = ("这次没能建单（" + (res.reason or "系统繁忙") + "）。"
                      "你可以稍后再试，或者直接联系财务值班同事。")
            stage = Stage.DEGRADED

        answer, hits = finalize_text(answer, [{"ok": res.ok, "data": res.data,
                                               "summary": res.summary}], state)
        with dao_scope() as dao:
            dao.append_message(session_id, "assistant", answer)
            dao.update_session(session_id, stage=stage.value, turn_count=turn_count + 1,
                               pending_action=None)
            if ticket_no:
                dao.append_trace(session_id, "service", 1, "create_ticket",
                                 args, True, "", 0, {"ticket_no": ticket_no})
        return {
            "session_id": session_id, "answer": answer, "stage": stage.value,
            "intent": "service", "clauses": [], "ticket_no": ticket_no,
            "suggestions": ([{"label": "查看我的工单", "url": "/cs/tickets"}] if ticket_no else []),
            "degrade": "" if res.ok else res.reason,
            "guard_hits": hits, "trace_id": state.trace_id,
        }

    # ------------------------------------------------------------------
    def _persist_simple(self, session_id: str, state: CSState, turn_count: int, *,
                        answer: str, stage: Stage, pending: PendingAction | None = None,
                        clear_pending: bool = False, intent: str = "") -> dict:
        with dao_scope() as dao:
            dao.append_message(session_id, "assistant", answer)
            dao.update_session(
                session_id, stage=stage.value, turn_count=turn_count + 1,
                pending_action=None if clear_pending else (pending.to_dict() if pending else None),
            )
        return {
            "session_id": session_id, "answer": answer, "stage": stage.value,
            "intent": intent, "clauses": [], "suggestions": [], "ticket_no": "",
            "degrade": "", "trace_id": state.trace_id,
        }

    # ------------------------------------------------------------------
    def health(self, viewer) -> dict:
        """给前端/运维看的状态。不返回任何业务数据。"""
        from app.cs.store.base import CS_DATABASE_URL
        from app.cs.store.lock import lock_stats

        return {
            "status": "ok",
            "cs_db": CS_DATABASE_URL,
            "tools": len(registry.all_specs()),
            "domains": ["policy", "progress", "service"],
            "model": type(self.model).__name__,
            "rag": bool(self.rag),
            "viewer": {
                "user_id": viewer.user_id,
                "role": viewer.role,
                "employee_id": viewer.employee_id,
                "full_access": viewer.is_full_access,
            },
            "locks": lock_stats(),
        }
