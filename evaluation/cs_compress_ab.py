# -*- coding: utf-8 -*-
"""客服上下文压缩 A/B：锚点保留率与信息损失。

两条轨机制不同，必须分开测：

  A 轨（历史对话摘要）允许用模型 —— 历史是叙述，改写不损失事实性，
       错了下一轮还能重查；但**结论必须逐字保留**，所以比的是
       锚点保留率 + 结论句相似度。
  B 轨（工具返回）只允许规则压缩 —— 让模型总结工具返回，等于给它一次
       改写事实的机会。这一轨只看：字段/标量保住了多少、字节压了多少。

为什么做"阈值扫描"而不是只测一个点：
  真实轨迹里工具返回最大 488B，而 ENVELOPE_DATA_LIMIT = 800 —— 也就是说
  线上从来没触发过信封压缩。只测一个点会得出"压缩没问题"的假结论
  （根本没压）。扫描能回答的是"800 这个数定得对不对、从哪一档开始丢事实"。

用法：
    python -m evaluation.cs_compress_ab                 # 规则摘要（不需要 key）
    python -m evaluation.cs_compress_ab --summary llm   # 真模型摘要
    python -m evaluation.cs_compress_ab --sessions 10 --traces 40

报告：evaluation/reports/cs_compress_ab_<时间戳>.json
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import time
from collections import Counter

from sqlalchemy import func, select

from app.cs.harness.context import (ENVELOPE_DATA_LIMIT, ContextManager, _rule_compress,
                                    _rule_summary)
from app.cs.store.base import init_cs_db
from app.cs.store.tables import ChatMessageRow, ChatSessionRow, ChatToolTraceRow
from app.cs.text import extract_anchors
from app.cs.dao import dao_scope
from evaluation.common import REPORTS_DIR

# 扫描的手术刀：从线上阈值往上、下各切几刀
LIMITS = (800, 400, 200, 120, 80)


# ---------------------------------------------------------------------------
# 取样
# ---------------------------------------------------------------------------
def load_traces(limit: int = 60) -> list[dict]:
    """B 轨样本：真实工具返回。data 为空的行跳过（没东西可压）。"""
    with dao_scope() as dao:
        rows = dao.s.execute(
            select(ChatToolTraceRow)
            .where(ChatToolTraceRow.result.isnot(None))
            .order_by(ChatToolTraceRow.id.desc()).limit(limit)
        ).scalars().all()
        out = []
        for r in rows:
            res = r.result
            if isinstance(res, str):
                try:
                    res = json.loads(res)
                except Exception:
                    res = {}
            data = (res or {}).get("data") or {}
            if not isinstance(data, dict) or not data:
                continue
            out.append({"tool": r.tool_name, "summary": (res or {}).get("summary") or "",
                        "data": data})
    return out


def load_sessions(min_msgs: int = 4, limit: int = 20) -> list[dict]:
    """A 轨样本：有足够轮次、且**最后一轮真的给了结论**的真实会话。

    不能拿"最后一轮 assistant 消息"一律当结论：里面混着追问（"你有 2 张在途单，
    你问的是哪一张"）和规则兜底提示，那些本来就不该逐字保留。用会话行的
    stage 过滤，再用两个模式排掉追问与兜底——否则测的是"摘要有没有抄废话"。
    """
    with dao_scope() as dao:
        sids = dao.s.execute(
            select(ChatMessageRow.session_id)
            .group_by(ChatMessageRow.session_id)
            .having(func.count() >= min_msgs)
            .limit(limit * 3)
        ).scalars().all()
        if not sids:
            return []
        answered = set(dao.s.execute(
            select(ChatSessionRow.session_id)
            .where(ChatSessionRow.session_id.in_(sids),
                   ChatSessionRow.stage == "ANSWERED")
        ).scalars().all())
        rows = dao.s.execute(
            select(ChatMessageRow).where(ChatMessageRow.session_id.in_(answered))
            .order_by(ChatMessageRow.session_id, ChatMessageRow.id)
        ).scalars().all()
        grouped: dict[str, list[dict]] = {}
        for r in rows:
            grouped.setdefault(r.session_id, []).append(
                {"role": r.role, "content": r.content or ""})

    out = []
    for sid, msgs in grouped.items():
        last = next((m["content"] for m in reversed(msgs) if m["role"] == "assistant"), "")
        if not last or len(last) < 40:
            continue
        if "哪一张" in last or "回复『确认』" in last or "规则兜底" in last:
            continue
        out.append({"session_id": sid, "messages": msgs})
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------------------
# B 轨：规则压缩的阈值扫描
# ---------------------------------------------------------------------------
def inflate(data: dict, times: int = 8) -> dict:
    """放大样本：把已有结构复制若干份，模拟"大工具返回"压测阈值边界。

    只复制、不新增字段名、不改语义 —— 不然测的就不是同一份事实了。
    真实数据最大 488B，不放大就永远碰不到 800 以上的档位。
    """
    out = {}
    for k, v in data.items():
        if isinstance(v, list) and v:
            out[k] = v * times
        elif isinstance(v, str) and len(v) > 20:
            out[k] = v * times
        else:
            out[k] = v
    return out


def _scalars(data: dict) -> dict:
    """标量事实（状态、数字、布尔）：这些丢了等于答案丢了。"""
    return {k: v for k, v in (data or {}).items()
            if isinstance(v, (bool, int, float)) or v is None
            or (isinstance(v, str) and len(v) <= 40)}


def run_b_track(traces: list[dict], reports: list[dict]) -> dict:
    print("\n== B 轨：工具返回的规则压缩（阈值扫描） ==")
    print(f"{'上限':>6} {'触发':>5} {'字段保留':>8} {'标量保留':>8} {'锚点保留':>8} {'压缩比':>7}")
    rows = []
    for limit in LIMITS:
        hit = 0
        f_keep = a_keep = ratio = 0.0
        sc_ok = sc_tot = 0
        for t in traces:
            for variant in ("real", "inflated"):
                data = t["data"] if variant == "real" else inflate(t["data"])
                raw = json.dumps(data, ensure_ascii=False, default=str)
                if len(raw) <= limit:
                    continue
                hit += 1
                comp = _rule_compress(data, limit)
                comp_raw = json.dumps(comp, ensure_ascii=False, default=str)

                f_keep += len(comp) / max(len(data), 1)
                # 标量只统计"本来就有标量的样本"：分母为 0 时按 0 算会把
                # "这些样本没有标量" 报成 "标量全丢了"，两种结论完全相反。
                sc_b, sc_a = _scalars(data), _scalars(comp)
                if sc_b:
                    sc_ok += sum(1 for k, v in sc_b.items() if sc_a.get(k) == v)
                    sc_tot += len(sc_b)
                anchors = extract_anchors(raw)
                a_keep += (sum(1 for a in anchors if a in comp_raw) / len(anchors)
                           if anchors else 1.0)
                ratio += len(comp_raw) / max(len(raw), 1)
        n = max(hit, 1)
        row = {"limit": limit, "triggered": hit,
               "field_keep": round(f_keep / n, 4),
               "scalar_keep": round(sc_ok / sc_tot, 4) if sc_tot else None,
               "anchor_keep": round(a_keep / n, 4), "ratio": round(ratio / n, 4)}
        rows.append(row)
        flag = "" if hit else "  （样本未达该档位）"
        scell = f"{row['scalar_keep']:>8.2%}" if row["scalar_keep"] is not None else f"{'n/a':>8}"
        print(f"{limit:>6} {hit:>5} {row['field_keep']:>8.2%} {scell} "
              f"{row['anchor_keep']:>8.2%} {row['ratio']:>7.2%}{flag}")

    live = next((r for r in rows if r["limit"] == ENVELOPE_DATA_LIMIT), None)
    print(f"\n  线上阈值 {ENVELOPE_DATA_LIMIT}B："
          f"触发 {live['triggered'] if live else 0} 个样本"
          f"（真实最大 {max((len(json.dumps(t['data'], ensure_ascii=False, default=str)) for t in traces), default=0)}B）")
    reports.append({"track": "B", "rows": rows})
    return {"rows": rows, "live_triggered": live["triggered"] if live else 0}


# ---------------------------------------------------------------------------
# A 轨：历史摘要
# ---------------------------------------------------------------------------
def _norm(text: str) -> str:
    """去掉空白与标点后再比。判"逐字保留"要对比事实，不是对比排版。

    实测里模型会做 `已建单：T984B787EB8（类别 APPROVAL_STUCK）` →
    `已建单T984B787EB8（类别APPROVAL_STUCK）` 这种"标点归一化"。
    一个冒号算不算改写？事实一个字没变，算改写在工程上毫无意义。
    """
    return re.sub(r"[\s:：,，。;；、\-—()（）\[\]【】\"'“”‘’]", "", text or "")


def _best_similarity(conclusion: str, summary: str) -> float:
    """结论在摘要里的保真度。

    先判"原句是否被搬进摘要"（要求本身就是逐字保留，命中即 1.0）；
    没命中再算 difflib 最佳句相似度作为辅助——它衡量的是"意思还在，
    但措辞被改写了"，那种情况对摘要来说是缺陷，因为摘要会被拿去回答下一轮。

    只用 difflib 会低估：把"卡在项目负责人 P102 承担确认"改写成
    "单据停在项目负责人处等待确认"，语义没变但相似度只有 0.5 上下。
    """
    if not conclusion:
        return 1.0
    if _norm(conclusion) in _norm(summary):
        return 1.0
    sents = [s for s in summary.replace("\n", "。").split("。") if s.strip()]
    if not sents:
        return 0.0
    return max(difflib.SequenceMatcher(None, conclusion, s).ratio() for s in sents)


def run_a_track(sessions: list[dict], use_llm: bool, reports: list[dict]) -> dict:
    print(f"\n== A 轨：历史摘要（{'真模型' if use_llm else '规则'}） ==")
    model = None
    if use_llm:
        from app.llm.llm_client import LLMClient
        model = LLMClient()
    ctx = ContextManager(model=model)

    print(f"{'会话':>26} {'原文':>6} {'摘要':>6} {'压缩比':>7} {'锚点':>6} {'结论':>6}")
    rows, fallback = [], 0
    for s in sessions:
        msgs = s["messages"]
        raw_full = "\n".join(f"{m['role']}: {m['content']}" for m in msgs)
        anchors = extract_anchors(raw_full)
        raw_concl = next((m["content"] for m in reversed(msgs) if m["role"] == "assistant"), "")
        raw_concl = raw_concl.split("。")[0][:120] if raw_concl else ""
        # 走生产路径：锚点 + 结论都交给 summarize，结论由代码兜住
        summary = ctx.summarize(msgs, "", anchors, conclusion=raw_concl)

        # summarize 内部锚点缺失时回退规则版；这里用等值判断把回退次数记出来，
        # 否则"锚点 100% 保留"其实是回退换来的，不是摘要真的保住了。
        raw_trunc = "\n".join(f"{m.get('role')}: {m.get('content', '')[:300]}" for m in msgs[-12:])
        if summary == _rule_summary(raw_trunc, "", anchors):
            fallback += 1

        concl = next((m["content"] for m in reversed(msgs) if m["role"] == "assistant"), "")
        concl = concl.split("。")[0][:120] if concl else ""
        a_ratio = (sum(1 for a in anchors if a in summary) / len(anchors)) if anchors else 1.0
        sim = _best_similarity(concl, summary)
        verbatim = 1.0 if (not concl or _norm(concl) in _norm(summary)) else 0.0
        row = {"session_id": s["session_id"], "raw_chars": len(raw_full),
               "sum_chars": len(summary),
               "compress_ratio": round(len(summary) / max(len(raw_full), 1), 4),
               "anchor_keep": round(a_ratio, 4),
               "conclusion_verbatim": verbatim, "conclusion_sim": round(sim, 4),
               "conclusion": concl, "summary": summary}
        rows.append(row)
        print(f"{s['session_id'][:26]:>26} {row['raw_chars']:>6} {row['sum_chars']:>6} "
              f"{row['compress_ratio']:>7.2%} {row['anchor_keep']:>6.2%} {sim:>6.2f}")

    n = max(len(rows), 1)
    agg = {"samples": len(rows), "fallback_to_rule": fallback,
           "anchor_keep_mean": round(sum(r["anchor_keep"] for r in rows) / n, 4),
           "conclusion_verbatim_rate": round(sum(r["conclusion_verbatim"] for r in rows) / n, 4),
           "conclusion_sim_mean": round(sum(r["conclusion_sim"] for r in rows) / n, 4),
           "compress_ratio_mean": round(sum(r["compress_ratio"] for r in rows) / n, 4)}
    print(f"\n  样本 {agg['samples']} | 回退规则版 {fallback} 次 | "
          f"锚点均值 {agg['anchor_keep_mean']:.2%} | "
          f"结论逐字保留 {agg['conclusion_verbatim_rate']:.1%} | "
          f"相似度 {agg['conclusion_sim_mean']:.2f} | "
          f"平均压到 {agg['compress_ratio_mean']:.1%}")
    reports.append({"track": "A", "mode": "llm" if use_llm else "rule",
                    "aggregate": agg, "rows": rows})
    return agg


# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="客服上下文压缩 A/B")
    ap.add_argument("--summary", choices=["rule", "llm"], default="rule")
    ap.add_argument("--sessions", type=int, default=20)
    ap.add_argument("--traces", type=int, default=60)
    args = ap.parse_args()

    init_cs_db()
    traces = load_traces(args.traces)
    sessions = load_sessions(4, args.sessions)
    if not traces and not sessions:
        print("cs.db 里没有可用的轨迹或会话：先跑一遍 python -m app.cs.selftest --model stub")
        return 2
    print(f"样本：工具返回 {len(traces)} 条 | 会话 {len(sessions)} 个")

    records: list[dict] = []
    b = run_b_track(traces, records)
    a = run_a_track(sessions, args.summary == "llm", records) if sessions else {}

    passed = True
    if a:
        if a["anchor_keep_mean"] < 1.0:
            passed = False
            print("  ✗ A 轨锚点没全保住：摘要丢了单号/条款/金额")
        # 判据用"结论逐字保留率"而不是 difflib 相似度：要求本身就是逐字保留，
        # 改写措辞就是没做到（摘要会被拿去回答下一轮，措辞一改结论就变了）。
        # 相似度只作辅助参考，不参与判定。
        if args.summary == "llm" and a["conclusion_verbatim_rate"] < 0.9:
            passed = False
            print(f"  ✗ A 轨结论逐字保留率 {a['conclusion_verbatim_rate']:.1%} < 90%：摘要改写了结论")
        if a["fallback_to_rule"] == a["samples"] and args.summary == "llm":
            passed = False
            print("  ✗ 全部回退成规则版：真模型摘要一次都没保住锚点")

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    path = REPORTS_DIR / f"cs_compress_ab_{ts}.json"
    path.write_text(json.dumps({
        "summary": {
            "suite": "cs_compress_ab", "summary_mode": args.summary,
            "b_track": b, "a_track": a, "passed": passed,
        },
        "records": records,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n报告：{path}")
    print("✓ 通过" if passed else "✗ 未通过")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
