# -*- coding: utf-8 -*-
"""路由：把一句话分到三个域之一。规则优先，规则不中才问模型。

为什么规则优先：制度问法与进度问法在词面上高度可分（"能不能报" vs "到哪了"），
规则命中率高、延迟 0、可解释、可回归。模型只在没命中时兜底，
且兜不住也没关系——回落 policy 是安全的，它只查制度、不碰单据、不写库。

单号定位单独一层：用户说"我这单"，系统必须自己找出是哪一张。
找不到就问，绝不猜——猜错一张答下去，比不答危险得多。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.cs.text import CASE_NO_RE, normalize

POLICY_WORDS = re.compile(
    r"制度|规定|标准|能不能报|能报吗|可以报吗|报不报|发票|抬头|超标|住宿|打车|出租车|"
    r"交通费|餐补|补贴|限额|上限|条款|第几条|怎么算|算不算"
)
PROGRESS_WORDS = re.compile(
    r"没动静|进度|到哪|到哪了|卡住|卡在|催|几天|为什么退|退回|驳回|核减|少了|少算|"
    r"没到账|还没|多久|什么时候|审批|批了|审核到|流程走"
)
# 建单/转人工是第三类意图，必须单独一路：把它混进 progress 会导致
# 用户说"帮我建个单"时系统去查状态，永远建不出单。
SERVICE_WORDS = re.compile(
    r"建单|建个单|开单|开个单|工单|转人工|找人工|人工客服|催办|投诉|帮我找人|找人处理"
)

OPEN_STATUSES = ("申报", "核定", "待项目", "待批准", "已批准待付款")


@dataclass
class RouteResult:
    domain: str = "policy"
    confidence: float = 0.0
    reason: str = ""
    case_no: str = ""
    clarify: dict | None = None
    candidates: list[dict] = field(default_factory=list)
    unavailable: str = ""        # 用户明确报了这个单号，但查不到/无权看


def locate_open_cases(viewer, env, limit: int = 5) -> list[dict]:
    """找出该用户名下的在途单据。查不到就返回空，绝不返回别人的单。"""
    from app.cs.identity import scope_of

    scope = scope_of(viewer)
    if scope.is_empty or env.ro_scope is None:
        return []
    try:
        from app.dao.case_dao import SqlCaseDAO
        with env.ro_scope() as s:
            rows = SqlCaseDAO(s).list(scope, limit=limit)
    except Exception:
        return []
    out = []
    for c in rows:
        if (c.status or "") not in OPEN_STATUSES:
            continue
        if not scope.allows(c):
            continue
        out.append({"case_no": c.case_id, "status": c.status,
                    "location": c.trip_location or ""})
    return out


def _pick_case(query: str, viewer, env, entities: dict,
               carried: str = "") -> tuple[str, dict | None, list[dict]]:
    """返回 (单号, 追问包, 候选列表)。

    单号来源四层，按可信度递减：
      ① 正则直接认出的 BX 形态；
      ② 从原话里抽 token 再去库里验证——库里还有人工命名的单号（N5GAP002 这种），
         光靠正则猜必然认不出，所以"认不出就查库"比"扩大正则"安全；
      ③ 上一轮已经确认过的单号（`carried`），但必须仍是本人的在途单才用——
         "那上面的待办人是谁"不该因为上一轮问过就盲目复用，万一那张单已经完结；
      ④ 都认不出 → 查该用户的在途单，一张直接用，多张就问。
    """
    from app.cs.identity import scope_of
    from app.cs.text import case_tokens

    explicit = (entities or {}).get("case_no") or []
    if explicit:
        return explicit[0], None, []

    scope = scope_of(viewer)
    tokens = case_tokens(query)
    denied = ""
    if env.ro_scope is not None and not scope.is_empty and tokens:
        from app.dao.case_dao import SqlCaseDAO
        try:
            with env.ro_scope() as s:
                dao = SqlCaseDAO(s)
                for t in tokens[:6]:
                    c = dao.get(t)
                    if c is not None and scope.allows(c):
                        return c.case_id, None, []
                    if c is not None and not denied:
                        # 单号真实存在，但不在这人的数据范围内。
                        # 绝不能"降级"成拿他自己那张单来答——那是答非所问，
                        # 而且变相确认了"这个单号存在"。
                        denied = t
        except Exception:
            pass
    if denied:
        return "", {"kind": "unavailable", "case_no": denied}, []

    cands = locate_open_cases(viewer, env)
    # ③ 跨轮继承：只认在途单里的那一张，不认记忆里的"曾经提到过"
    if carried and any(c["case_no"] == carried for c in cands):
        return carried, None, cands
    if len(cands) == 1 and not tokens:
        return cands[0]["case_no"], None, cands
    if len(cands) == 1 and tokens:
        # 用户报了一个我认不出的单号，而他名下只有一张：不能默默换成这张答下去，
        # 一旦问的不是这张，答案看着很专业、结论全错。问一句最省事。
        c0 = cands[0]
        return "", {"kind": "unknown_case", "candidates": cands,
                    "question": f"你说的 {'、'.join(tokens[:2])} 我这边没查到。"
                                f"你名下在途的只有 {c0['case_no']}（{c0['status']}），是这一张吗？"}, cands
    if len(cands) > 1:
        lines = "；".join(f"{i + 1}. {c['case_no']}（{c['status']}"
                          f"{'，' + c['location'] if c['location'] else ''}）"
                          for i, c in enumerate(cands))
        head = "你问的是哪一张？" if not tokens else f"你说的 {'、'.join(tokens[:2])} 我这边没查到。你问的是哪一张？"
        return "", {"kind": "clarify_case", "candidates": cands,
                    "question": f"你有 {len(cands)} 张在途单，{head}{lines}"}, cands
    if tokens:
        return "", {"kind": "unavailable", "case_no": tokens[0]}, []
    return "", None, []


def _route_of(picked: tuple, domain: str, conf: float, reason: str) -> "RouteResult":
    """把 _pick_case 的三元组翻成 RouteResult。三种情况都在这儿收口，别散在调用点。"""
    case_no, clarify, cands = picked
    kind = (clarify or {}).get("kind") or ""
    if kind == "unavailable":
        return RouteResult(domain=domain, confidence=conf, reason="CASE_UNAVAILABLE",
                           unavailable=clarify.get("case_no") or "")
    if clarify:
        return RouteResult(domain=domain, confidence=conf, reason="NEED_CLARIFY",
                           clarify=clarify, candidates=cands)
    return RouteResult(domain=domain, confidence=conf, reason=reason,
                       case_no=case_no, candidates=cands)


def route(query: str, viewer, env, entities: dict, model=None,
          pending=None, carried: str = "") -> RouteResult:
    q = normalize(query)

    # ① 有等确认的动作，且用户在回应 → 继续 service 域
    from app.cs.text import is_confirm
    if pending is not None and is_confirm(q):
        return RouteResult(domain="service", confidence=0.99, reason="PENDING_CONFIRM",
                           case_no=(pending.payload or {}).get("case_no", ""))

    has_case = bool(CASE_NO_RE.search(q))
    if not has_case:
        # 库里还有非 BX 形态的单号（N5GAP002 这种），所以"像单号"也算带单号，
        # 交给 _pick_case 去库里验证。验证不中会回落到在途单/追问，不会瞎猜。
        from app.cs.text import case_tokens
        has_case = bool(case_tokens(q))
    hit_policy = bool(POLICY_WORDS.search(q))
    hit_progress = bool(PROGRESS_WORDS.search(q))
    hit_service = bool(SERVICE_WORDS.search(q))

    # ② 制度词优先：问标准时不需要单据
    if hit_policy and not has_case and not hit_service:
        return RouteResult(domain="policy", confidence=0.9, reason="RULE_POLICY")

    # ②' 建单/转人工：先定位是哪个单，再进 service 域（待确认后才真写库）
    if hit_service:
        return _route_of(_pick_case(q, viewer, env, entities, carried),
                         "service", 0.9, "RULE_SERVICE")

    # ③ 进度词或带单号 → progress，并定位单据
    if hit_progress or has_case:
        return _route_of(_pick_case(q, viewer, env, entities, carried),
                         "progress", 0.85, "RULE_PROGRESS")

    # ④ 都不中：问模型。模型不可用/不确定都回落 policy（最安全的域）
    if model is not None:
        try:
            r = model.chat_json([
                {"role": "system",
                 "content": ("把用户问题分类，只返回 JSON：{\"intent\":\"policy|progress\","
                             "\"confidence\":0~1,\"reason\":\"简短中文\"}。"
                             "问制度标准口径→policy；问某张单的状态进展→progress；拿不准填 policy。")},
                {"role": "user", "content": q},
            ])
            intent = str(r.get("intent") or "").strip().lower()
            conf = float(r.get("confidence") or 0.0)
            if intent in ("policy", "progress") and conf >= 0.5:
                if intent == "progress":
                    return _route_of(_pick_case(q, viewer, env, entities, carried),
                                     "progress", conf, "MODEL_PROGRESS")
                return RouteResult(domain="policy", confidence=conf, reason="MODEL_POLICY")
        except Exception:
            pass

    return RouteResult(domain="policy", confidence=0.3, reason="FALLBACK_POLICY")
