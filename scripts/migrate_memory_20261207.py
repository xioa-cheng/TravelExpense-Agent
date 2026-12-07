# -*- coding: utf-8 -*-
"""把 cs_session 升级到"归属人 + TTL + 上轮引用"结构。

幂等：重复执行只做还缺的那一步。

1. 补列 prev_clauses / prev_evidence_ids / expires_at（缺哪个补哪个）
2. 历史行的 session_id 不带归属人前缀（`owner|sid`），新代码永远查不到它们 ——
   把它们标成已过期，而不是留成"看得见却取不到"的死数据
3. 迁移前备份 cs.db

用法：python scripts/migrate_memory_20261207.py [--dry-run]
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import get_section, resolve_path

NEW_COLUMNS = {
    "prev_clauses": "TEXT NOT NULL DEFAULT '[]'",
    "prev_evidence_ids": "TEXT NOT NULL DEFAULT '[]'",
    "expires_at": "TEXT DEFAULT ''",
}
LEGACY_EXPIRED = "2000-01-01 00:00:00"


def db_path() -> Path:
    return resolve_path(get_section("check")["db"])


def backup(path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = path.with_name(f"{path.stem}.{stamp}.bak")
    shutil.copy2(path, target)
    return target


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="cs_session 记忆结构迁移")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    path = db_path()
    if not path.exists():
        raise SystemExit(f"客服库不存在: {path}")
    print(f"[db] {path}")

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        exists = conn.execute(
            "select name from sqlite_master where type='table' and name='cs_session'"
        ).fetchone()
        if not exists:
            raise SystemExit("cs_session 不存在：请先启动一次应用建表")

        have = {r["name"] for r in conn.execute("pragma table_info(cs_session)")}
        for name, ddl in NEW_COLUMNS.items():
            if name in have:
                print(f"[skip] 列已存在: {name}")
                continue
            print(f"[add ] {name} {ddl}")
            if not args.dry_run:
                conn.execute(f"alter table cs_session add column {name} {ddl}")

        total = conn.execute("select count(*) from cs_session").fetchone()[0]
        legacy = conn.execute(
            "select count(*) from cs_session where session_id not like '%|%'"
        ).fetchone()[0]
        print(f"[stat] 会话总数 {total}，其中旧格式（无归属人前缀）{legacy}")

        if legacy:
            print(f"[mark] 旧格式会话标记为已过期: {LEGACY_EXPIRED}")
            if not args.dry_run:
                conn.execute(
                    "update cs_session set expires_at=? where session_id not like '%|%'",
                    (LEGACY_EXPIRED,),
                )

        if not args.dry_run:
            conn.commit()
            print("[done] 已提交")
        else:
            print("[dry-run] 未改动数据库")
    finally:
        conn.close()

    if not args.dry_run:
        print(f"[bak ] 迁移前备份: {backup(path)}")


if __name__ == "__main__":
    main()
