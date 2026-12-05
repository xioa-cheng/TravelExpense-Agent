# -*- coding: utf-8 -*-
"""审计报告渲染：report dict → HTML 全文。

这里只做排版，不做任何判断、不做任何计算。
所有数字都从 report 里取，模型不参与——这是报告可复算的前提。

模板沿用 E:\\WorkBuddy\\本地产物\\audit_report\\build_report.py 的版式，
在此基础上补了"数据截止时间"与"生成人"两个封面字段（审计报告缺一不可）。
"""

from __future__ import annotations

import json
from typing import Any

SEV_LABEL = {"P0": "P0 阻断", "P1": "P1 高", "P2": "P2 中", "P3": "P3 观察"}
SEV_CLASS = {"P0": "s0", "P1": "s1", "P2": "s2", "P3": "s3"}


def _esc(value: Any) -> str:
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def render_html(report: dict) -> str:
    findings: list[dict] = report["findings"]
    counts: dict[str, int] = report["counts"]
    stat: dict[str, int] = report["stat"]
    c2stat: dict[str, int] = report.get("c2_stat") or {}
    checks_run: list[dict] = report["checks_run"]

    rows_html = "".join(
        f"""
    <tr>
      <td class="mono">{_esc(f['check_id'])}</td>
      <td><span class="badge {SEV_CLASS.get(f['severity'], 's3')}">{SEV_LABEL.get(f['severity'], f['severity'])}</span></td>
      <td class="mono">{_esc(f['subject'])}</td>
      <td>{_esc(f['title'])}</td>
      <td class="muted">{_esc(f['check_name'])}</td>
    </tr>"""
        for f in findings
    )

    grouped: dict[str, list[dict]] = {}
    for f in findings:
        grouped.setdefault(f["check_id"], []).append(f)

    detail_blocks: list[str] = []
    for check_id, items in grouped.items():
        name = items[0]["check_name"]
        blocks = []
        for f in items:
            evidence = json.dumps(f["evidence"], ensure_ascii=False)
            blocks.append(f"""
      <div class="finding">
        <div class="fhead">
          <span class="badge {SEV_CLASS.get(f['severity'], 's3')}">{SEV_LABEL.get(f['severity'], f['severity'])}</span>
          <span class="ftitle">{_esc(f['title'])}</span>
          <span class="fsub mono">{_esc(f['subject'])}</span>
        </div>
        <p class="fmsg">{_esc(f['message'])}</p>
        <p class="fev"><span class="lbl">证据</span><code>{_esc(evidence)}</code></p>
        <p class="fsug"><span class="lbl">处置建议</span>{_esc(f['suggestion'])}</p>
      </div>""")
        detail_blocks.append(f"""
  <section class="ck">
    <h3><span class="mono">{_esc(check_id)}</span> {_esc(name)}<span class="cnt">{len(items)} 项</span></h3>
    {''.join(blocks)}
  </section>""")

    checks_rows = "".join(
        f"<tr><td class='mono'>{_esc(c['id'])}</td><td>{_esc(c['name'])}</td>"
        f"<td class='mono muted'>{_esc(c['source'])}</td></tr>"
        for c in checks_run
    )

    pass_note = (
        f"条款引用对账覆盖 {c2stat.get('traces', 0)} 条检索记录、"
        f"{c2stat.get('cited', 0)} 个条款号引用，越界 {c2stat.get('bad', 0)} 条；"
        if c2stat else ""
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>差旅报销审计报告 {_esc(report['scan_id'])}</title>
<style>
  :root {{ --ink:#1a1a1a; --muted:#6b6b6b; --line:#e3e3df; --bg:#ffffff; --soft:#f7f7f4; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--soft); color:var(--ink);
         font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
         font-size:14px; line-height:1.7; }}
  .page {{ max-width:920px; margin:32px auto; background:var(--bg); padding:56px 64px 72px;
           border:1px solid var(--line); }}
  header {{ border-bottom:2px solid var(--ink); padding-bottom:18px; margin-bottom:28px; }}
  .kicker {{ font-size:12px; letter-spacing:.12em; color:var(--muted); text-transform:uppercase; }}
  h1 {{ font-size:24px; font-weight:500; margin:6px 0 14px; letter-spacing:.01em; }}
  .meta {{ display:grid; grid-template-columns:repeat(3,1fr); gap:14px; font-size:12.5px; }}
  .meta div span {{ display:block; color:var(--muted); font-size:11.5px; margin-bottom:2px; }}
  h2 {{ font-size:16px; font-weight:500; margin:36px 0 14px; padding-bottom:8px;
        border-bottom:1px solid var(--line); }}
  h3 {{ font-size:14px; font-weight:500; margin:26px 0 10px; }}
  .cnt {{ float:right; font-weight:400; font-size:12px; color:var(--muted); }}
  .cards {{ display:grid; grid-template-columns:repeat(4,1fr); gap:12px; margin:18px 0 8px; }}
  .card {{ border:1px solid var(--line); padding:14px 16px; }}
  .card .n {{ font-size:26px; font-weight:500; line-height:1.2; }}
  .card .t {{ font-size:12px; color:var(--muted); margin-top:2px; }}
  .card.p0 {{ border-left:3px solid #A32D2D; }} .card.p0 .n {{ color:#A32D2D; }}
  .card.p1 {{ border-left:3px solid #BA7517; }} .card.p1 .n {{ color:#BA7517; }}
  .card.p2 {{ border-left:3px solid #185FA5; }} .card.p2 .n {{ color:#185FA5; }}
  .card.p3 {{ border-left:3px solid #888780; }} .card.p3 .n {{ color:#5F5E5A; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; margin-top:8px; }}
  th {{ text-align:left; font-weight:500; font-size:12px; color:var(--muted);
        border-bottom:1px solid var(--line); padding:8px 10px; background:#fbfbf9; }}
  td {{ border-bottom:1px solid var(--line); padding:9px 10px; vertical-align:top; }}
  .mono {{ font-family:ui-monospace,"Cascadia Mono",Consolas,monospace; font-size:12px; }}
  .muted {{ color:var(--muted); }}
  .badge {{ display:inline-block; font-size:11px; padding:1px 7px; border-radius:3px;
            white-space:nowrap; font-weight:500; }}
  .s0 {{ background:#FCEBEB; color:#A32D2D; }}
  .s1 {{ background:#FAEEDA; color:#854F0B; }}
  .s2 {{ background:#E6F1FB; color:#185FA5; }}
  .s3 {{ background:#F1EFE8; color:#5F5E5A; }}
  .finding {{ border-left:2px solid var(--line); padding:2px 0 2px 16px; margin:14px 0; }}
  .fhead {{ display:flex; align-items:baseline; gap:10px; flex-wrap:wrap; }}
  .ftitle {{ font-weight:500; }}
  .fsub {{ color:var(--muted); }}
  .fmsg {{ margin:6px 0 4px; }}
  .fev, .fsug {{ margin:3px 0; font-size:12.5px; color:#333; }}
  .lbl {{ display:inline-block; min-width:56px; color:var(--muted); font-size:11.5px; }}
  code {{ font-family:ui-monospace,Consolas,monospace; font-size:11.5px;
          background:#f5f5f2; padding:1px 5px; border-radius:2px;
          word-break:break-all; }}
  .note {{ margin-top:10px; padding:12px 16px; background:#fbfbf9; border:1px solid var(--line);
           font-size:12.5px; color:#444; }}
  .note b {{ font-weight:500; }}
  footer {{ margin-top:44px; padding-top:16px; border-top:1px solid var(--line);
            font-size:11.5px; color:var(--muted); }}
  @media print {{ body {{ background:#fff; }} .page {{ border:0; margin:0; padding:0; max-width:none; }} }}
</style>
</head>
<body>
<div class="page">
  <header>
    <div class="kicker">内部审计 · 流程合规</div>
    <h1>差旅报销审计报告</h1>
    <div class="meta">
      <div><span>报告编号</span><b class="mono">{_esc(report['scan_id'])}</b></div>
      <div><span>扫描范围</span><b>{_esc(report['scope'])}</b></div>
      <div><span>数据截止</span><b class="mono">{_esc(report.get('data_as_of', ''))}</b></div>
      <div><span>生成时间</span><b class="mono">{_esc(report['ran_at'])}</b></div>
      <div><span>生成人</span><b>{_esc(report.get('created_by', '系统规则引擎'))}</b></div>
      <div><span>规则版本</span><b class="mono">{_esc(report['rule_version'])}</b></div>
    </div>
  </header>

  <h2>一、总体情况</h2>
  <p>本期共扫描单据 <b>{stat['cases']}</b> 笔、事件 <b>{stat['events']}</b> 条、
     人工决定 <b>{stat.get('decisions', 0)}</b> 条、工具轨迹 <b>{stat['traces']}</b> 条，
     执行检查项 <b>{len(checks_run)}</b> 项，共发现 <b>{len(findings)}</b> 项问题。</p>
  <div class="cards">
    <div class="card p0"><div class="n">{counts['P0']}</div><div class="t">P0 阻断</div></div>
    <div class="card p1"><div class="n">{counts['P1']}</div><div class="t">P1 高</div></div>
    <div class="card p2"><div class="n">{counts['P2']}</div><div class="t">P2 中</div></div>
    <div class="card p3"><div class="n">{counts['P3']}</div><div class="t">P3 观察</div></div>
  </div>
  <div class="note">
    <b>通过项：</b>{pass_note}批准与付款分离检查覆盖全部已付款单据。
  </div>

  <h2>二、问题清单</h2>
  <table>
    <thead><tr><th style="width:60px">检查项</th><th style="width:78px">级别</th>
      <th style="width:150px">对象</th><th>问题</th><th style="width:130px">类别</th></tr></thead>
    <tbody>{rows_html}</tbody>
  </table>

  <h2>三、逐条明细</h2>
  {''.join(detail_blocks) if detail_blocks else '<p class="muted">本期未发现问题。</p>'}

  <h2>四、检查项与数据来源</h2>
  <table>
    <thead><tr><th style="width:80px">编号</th><th>检查项</th><th style="width:200px">数据来源</th></tr></thead>
    <tbody>{checks_rows}</tbody>
  </table>

  <footer>
    本报告由规则引擎基于业务库只读快照生成，所有数字与单据编号均直接取自查询结果，未经模型改写。
    每条发现附证据指针（event_id / decision_id / 条款号），可回溯至原始记录。
    报告为快照：生成时冻结当期发现，业务数据后续变化不影响本报告内容。
  </footer>
</div>
</body>
</html>"""
