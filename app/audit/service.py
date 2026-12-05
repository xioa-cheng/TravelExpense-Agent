# -*- coding: utf-8 -*-
"""审计报告服务：取数 → 规则判定 → 渲染 → 落盘，一条顺序流水线。

没有循环、没有工具选择、没有第二次模型调用——这四步顺序写死。
会话 Agent 通过 build_audit_report 工具调它，一次调用拿回摘要与链接。

报告是快照不是视图：生成时把 findings 冻结进 HTML，业务数据后续变化
不重渲染。要新结论就新开一次扫描（新 report_id）。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from app.audit import checks, loader, render
from app.config import PROJECT_ROOT

REPORT_DIR = PROJECT_ROOT / "data" / "audit_reports"
RULE_VERSION = "v1.0"
_SEV = ("P0", "P1", "P2", "P3")


def _next_report_id(now: datetime) -> str:
    """AR-20261204-001：按天递增，靠扫描目录取当天最大序号。"""
    day = now.strftime("%Y%m%d")
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    existing = [
        int(m.group(1))
        for p in REPORT_DIR.glob(f"AR-{day}-*.html")
        if (m := re.match(rf"AR-{day}-(\d+)\.html$", p.name))
    ]
    return f"AR-{day}-{(max(existing) + 1 if existing else 1):03d}"


def build_audit_report(
    scope: str = "all",
    since: str | None = None,
    created_by: str = "系统规则引擎",
) -> dict:
    """跑一次审计，产出 HTML 报告。

    scope: "all" / "C001,C002" / "2026-11-01..2026-11-30"
    since: 额外下界（仅当 scope 不是指定单号时生效），如 "2026-11-01"
    """
    parsed = loader.parse_scope(scope)
    if since and not parsed.case_ids and not parsed.since:
        until = parsed.until or datetime.now().strftime("%Y-%m-%d 23:59:59")
        parsed = loader.Scope(since=since, until=until, label=f"{since} ~ {until[:10]}")

    facts = loader.load_facts(loader.load_case_ids(parsed))
    findings = checks.run_checks(facts)

    now = datetime.now()
    counts = {sev: sum(1 for f in findings if f["severity"] == sev) for sev in _SEV}
    report = {
        "scan_id": _next_report_id(now),
        "ran_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "data_as_of": now.strftime("%Y-%m-%d %H:%M:%S"),
        "scope": parsed.label,
        "rule_version": RULE_VERSION,
        "created_by": created_by,
        "stat": facts["stats"],
        "counts": counts,
        "checks_run": [{"id": cid, "name": name, "source": src} for cid, name, src, _ in checks.CHECKS],
        "c2_stat": checks.c2_summary(facts),
        "findings": findings,
    }

    html = render.render_html(report)
    path = REPORT_DIR / f"{report['scan_id']}.html"
    path.write_text(html, encoding="utf-8")

    # 同一份 findings 另存一份 JSON：便于外部复核"报告里的数字是不是这几条算出来的"
    meta_path = REPORT_DIR / f"{report['scan_id']}.json"
    meta_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "report_id": report["scan_id"],
        "url": f"/audit/reports/{report['scan_id']}.html",
        "path": str(path),
        "scope": parsed.label,
        "cases": facts["stats"]["cases"],
        "total": len(findings),
        "p0": counts["P0"],
        "p1": counts["P1"],
        "p2": counts["P2"],
        "p3": counts["P3"],
        "top": [
            {"severity": f["severity"], "check": f["check_id"],
             "subject": f["subject"], "title": f["title"]}
            for f in findings[:5]
        ],
    }


def read_report(report_id: str) -> Path | None:
    """按报告编号取 HTML 路径。编号格式不合法直接当不存在，不抛错。"""
    if not re.fullmatch(r"AR-\d{8}-\d{3}", report_id or ""):
        return None
    path = REPORT_DIR / f"{report_id}.html"
    return path if path.exists() else None
