# -*- coding: utf-8 -*-
"""清理 checkpoint 存量：主链路按单据状态回收线程，客服历史库整体归档。

为什么需要这个脚本：LangGraph 的 checkpointer 只负责写，不负责删。
主链路 `thread_id=case_id`，单据走到「已付款」之后那些 superstep 历史
就再也不会被读了，但它们会一直留在 `checkpoint.db` 里；调试和自测产生的
临时单据（`E2E*`、`DEMO*`、`CMPHTTP*`）更是一锤子买卖，单据本身都不在
业务库里了，checkpoint 却还在。

**只删该删的**，判断规则有两条，都很保守：

1. **孤儿线程**——业务库里查不到这张单。删了不会有任何功能损失：
   `DecisionService.submit` 拿不到单据就直接 404，永远走不到 resume。
2. **终态且久未活动**——状态是「已付款」且最后一次事件早于 `--days` 天。
   终态单据不会再产生 interrupt，历史留着的唯一用途是事后翻查，
   `--days` 就是这个"翻查窗口"。

**绝不删**：非终态单据的线程。那些可能正挂着等人工批（interrupt 在库里），
删掉等于让单据再也推不动——这是本脚本唯一会造成的真实伤害，所以规则
写成"符合条件才删"而不是"不符合条件才留"。

默认干跑，只打印不删。确认无误再加 `--apply`。

顺带处理**已过期的短期记忆**（`cs.db` 的 `cs_session`）：读路径本来就会跳过过期行，
所以删它们不改变可观察行为，只是把"逻辑过期"变成"真的没了"。长期留痕
（`cs_evidence` / `cs_trace`）**刻意不动**——那是审计要查的东西，不属于"死数据"。

用法：
    python scripts/prune_checkpoints.py                     # 看能删什么
    python scripts/prune_checkpoints.py --apply             # 真删（孤儿 + 超期终态）
    python scripts/prune_checkpoints.py --apply --days 7    # 翻查窗口收到 7 天
    python scripts/prune_checkpoints.py --apply --vacuum    # 删完压缩文件
    python scripts/prune_checkpoints.py --legacy-check --apply   # 归档并删除旧客服 checkpoint 库

建议排期：每周一次 `--apply --vacuum`。主链路单条线程约有几十 KB，
业务量小时一个月也就几 MB，不做定时任务问题不大；但一旦接入真实流量，
不回收的增长是线性的，早建习惯。
"""

from __future__ import annotations

import argparse
import asyncio
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import text

from app.config import get_section, resolve_path
from app.db.check_store import connect
from app.db.checkpoint import aclose_checkpointer, make_checkpointer
from app.db.config import CHECKPOINT_DB
from app.db.session import SessionLocal

TERMINAL_STATUS = "已付款"          # 流程唯一终态：钱已经付出去，不会再有 interrupt
ORPHAN_NOTE = "业务库无此单据"


def _as_dt(value) -> datetime | None:
    """SQLite 的 `CURRENT_TIMESTAMP` 经 `text()` 查回来是 str，不是 datetime。

    这里的转换不是多此一举：`max(created_at)` 走原生 SQL，SQLAlchemy 不做列类型
    转换，直接拿去和 datetime 比会抛 TypeError。格式是 `YYYY-MM-DD HH:MM:SS`，
    空格分隔也能被 `fromisoformat` 吃下（3.11+）。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _business_state() -> tuple[dict[str, str], dict[str, datetime]]:
    """返回 (case_id -> status, case_id -> 最后一次事件时间)。

    事件时间由 SQLite 的 `CURRENT_TIMESTAMP` 写入，是 **UTC naive**；
    比较时全程用 UTC，不掺本地时间——这是本项目"入库 UTC"约定的直接结果。
    """
    with SessionLocal() as session:
        status = {
            row.case_id: row.status
            for row in session.execute(text("select case_id, status from reimbursement_case"))
        }
        last = {}
        for row in session.execute(
            text("select case_id, max(created_at) as last_at from case_event group by case_id")
        ):
            at = _as_dt(row.last_at)
            if at is not None:
                last[row.case_id] = at
    return status, last


async def _threads(path: str) -> list[str]:
    """列出 checkpoint 库里的全部 thread_id（读用原生连接，删走 saver API）。"""
    saver = await make_checkpointer(path)
    try:
        async with saver.conn.execute(
            "select distinct thread_id from checkpoints order by thread_id"
        ) as cur:
            rows = await cur.fetchall()
        return [row[0] for row in rows]
    finally:
        await aclose_checkpointer(saver)


def _classify(
    threads: list[str],
    status: dict[str, str],
    last: dict[str, datetime],
    days: int,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """分成 (可删, 保留)，每项带一句理由，便于干跑时逐条核对。"""
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    doomed: list[tuple[str, str]] = []
    kept: list[tuple[str, str]] = []
    for tid in threads:
        state = status.get(tid)
        if state is None:
            doomed.append((tid, ORPHAN_NOTE))
            continue
        if state != TERMINAL_STATUS:
            kept.append((tid, f"未结案（{state}），可能在等人工批"))
            continue
        at = last.get(tid)
        if at is None or at < cutoff:
            doomed.append((tid, f"终态「{state}」且 {days} 天无事件"))
        else:
            kept.append((tid, f"终态但在 {days} 天翻查窗口内"))
    return doomed, kept


def _size(path: str) -> int:
    p = Path(path)
    return p.stat().st_size if p.exists() else 0


def _prune_sessions(apply: bool) -> int:
    """物理删除已过期的短期记忆行。

    读路径（`SqliteSessionStore.load`）本来就会跳过过期行，所以删它们不改变任何
    可观察行为，只是把"逻辑过期"变成"真的没了"。反过来，不删的代价是每次读都要
    多扫一堆死行，且表会一直变胖。

    注意时间基准：`expires_at` 是**本地时间**字符串（写入时用 `datetime.now()`），
    与主链路事件用的 UTC 不是一回事。这里必须按本地时间比，否则会互相错 8 小时。
    """
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = connect()
    try:
        expired = conn.execute(
            "select count(*) from cs_session"
            " where coalesce(expires_at, '') <> '' and expires_at < ?",
            (now,),
        ).fetchone()[0]
        total = conn.execute("select count(*) from cs_session").fetchone()[0]
        if apply and expired:
            conn.execute(
                "delete from cs_session where coalesce(expires_at, '') <> '' and expires_at < ?",
                (now,),
            )
            conn.commit()
        evidence = conn.execute("select count(*) from cs_evidence").fetchone()[0]
        trace = conn.execute("select count(*) from cs_trace").fetchone()[0]
    finally:
        conn.close()

    state = f"已删除 {expired} 条" if (apply and expired) else f"可删 {expired} 条"
    print(f"\n短期记忆 cs_session：{total} 行，过期 {state}")
    print(
        f"长期留痕 cs_evidence {evidence} 行 / cs_trace {trace} 行"
        "　—— 审计要查，脚本刻意不动；确实要清就按 run_id 手工删"
    )
    return 0


async def _prune_main(path: str, days: int, apply: bool, vacuum: bool) -> int:
    status, last = _business_state()
    threads = await _threads(path)
    doomed, kept = _classify(threads, status, last, days)

    before = _size(path)
    print(f"checkpoint 库：{path}（{before / 1024:.1f} KB）")
    print(f"线程 {len(threads)} 个 → 可删 {len(doomed)}，保留 {len(kept)}\n")

    if doomed:
        print("可删：")
        for tid, why in doomed:
            print(f"  - {tid:24} {why}")
        print()

    # 保留项按理由聚合：逐条打印在保留多的时候是噪音，但"为什么留"必须能看见，
    # 否则用户只会看到"删了 2 个、留了 23 个"，无从判断这 23 个是否合理。
    if kept:
        grouped: dict[str, list[str]] = {}
        for tid, why in kept:
            grouped.setdefault(why, []).append(tid)
        print("保留：")
        for why, ids in sorted(grouped.items(), key=lambda kv: -len(kv[1])):
            sample = "、".join(ids[:4]) + ("…" if len(ids) > 4 else "")
            print(f"  · {len(ids):2} 个　{why}　（{sample}）")
        print()

    if not apply:
        print("干跑结束，未删除任何数据。确认无误后加 --apply。")
    elif doomed:
        saver = await make_checkpointer(path)
        deleted = 0
        try:
            for tid, _ in doomed:
                await saver.adelete_thread(tid)
                deleted += 1
        finally:
            await aclose_checkpointer(saver)

        after = _size(path)
        print(f"已删除 {deleted} 个线程；文件 {before / 1024:.1f} KB → {after / 1024:.1f} KB")
        if vacuum:
            # VACUUM 必须在没有活动事务的连接上做：先关 saver，再用裸连接。
            conn = sqlite3.connect(path)
            try:
                conn.execute("VACUUM")
            finally:
                conn.close()
            print(f"VACUUM 后：{_size(path) / 1024:.1f} KB")
        elif after >= before * 0.95:
            print("提示：SQLite 删行不会立刻缩小文件，加 --vacuum 回收空间。")
    else:
        print("没有需要删除的线程。")

    _prune_sessions(apply)
    return 0


def _archive_legacy(apply: bool) -> int:
    """归档客服的历史 checkpoint 库。

    客服改用内存 checkpointer 后，这个库不再被任何代码打开（装配里已经
    没有这一行了）。直接删掉也行，但里面的 run 轨迹可能还有人想翻，
    所以默认移动到 `data/archive/`，而不是 `unlink`。
    """
    path = Path(resolve_path(get_section("check")["legacy_checkpoint_db"]))
    if not path.exists():
        print(f"客服历史库不存在，无需处理：{path}")
        return 0

    size = path.stat().st_size
    print(f"客服历史库：{path}（{size / 1024 / 1024:.1f} MB）")
    print("该库已不被运行时使用（客服 checkpoint 改为内存版）。")

    if not apply:
        print("\n干跑结束。加 --apply 归档到 data/archive/ 并删除原文件。")
        return 0

    archive_dir = Path(resolve_path("data/archive"))
    archive_dir.mkdir(parents=True, exist_ok=True)
    target = archive_dir / f"{path.stem}.{datetime.now():%Y%m%d_%H%M%S}{path.suffix}.bak"
    shutil.move(str(path), str(target))
    # -wal / -shm 一起带走，否则残留文件仍占空间且会被下一次连接当成"半开库"
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{path}{suffix}")
        if sidecar.exists():
            sidecar.unlink(missing_ok=True)
    print(f"\n已归档到 {target}（{size / 1024 / 1024:.1f} MB 释放）")
    return 0


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="清理 LangGraph checkpoint 存量")
    parser.add_argument("--apply", action="store_true", help="真正删除；默认只干跑")
    parser.add_argument("--days", type=int, default=30, help="终态单据的翻查窗口（天）")
    parser.add_argument("--vacuum", action="store_true", help="删完 VACUUM 回收文件空间")
    parser.add_argument(
        "--legacy-check",
        action="store_true",
        help="处理客服的历史 checkpoint 库（归档后删除），不碰主链路",
    )
    args = parser.parse_args(argv)

    if args.legacy_check:
        return _archive_legacy(args.apply)
    return await _prune_main(CHECKPOINT_DB, args.days, args.apply, args.vacuum)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
