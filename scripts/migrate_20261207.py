# -*- coding: utf-8 -*-
"""主链路完整性修复的数据库迁移（幂等、可重入）。

    python scripts/migrate_20261207.py            # 执行
    python scripts/migrate_20261207.py --dry-run  # 只打印将要做什么

做四件事：
1. human_decision 补 ask_id / actor_id 两列（ALTER TABLE ADD COLUMN 是追加，旧代码不受影响）
2. 历史决定回填 ask_id = 'legacy@<decision_id>'，给唯一索引一个不冲突的档案位
3. 建 (case_id, ask_id) 唯一索引 —— 一次提问只有一份答案
4. 建 (case_id, receipt_no) 唯一索引 —— 只限单内，跨单重复留给规则核查去发现

为什么 (case_id, receipt_no) 不加全局唯一：
同一张票报两次正是"重复票据"欺诈场景，库里必须允许它存在，否则 R2 规则失去检材。
数据库只负责挡住"同一张单把同一张票录两遍"这种录入错误。
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.db.config import DATABASE_URL

# 迁移只针对 SQLite 演示库；PostgreSQL 走 Alembic（见 README 的升级路径）
COLUMNS = [
    ("human_decision", "ask_id", "TEXT NOT NULL DEFAULT ''"),
    ("human_decision", "actor_id", "TEXT NOT NULL DEFAULT ''"),
]

INDEXES = [
    ("ux_human_decision_ask",
     "CREATE UNIQUE INDEX IF NOT EXISTS ux_human_decision_ask "
     "ON human_decision (case_id, ask_id)"),
    ("ux_attachment_receipt",
     "CREATE UNIQUE INDEX IF NOT EXISTS ux_attachment_receipt "
     "ON case_attachment (case_id, receipt_no) WHERE receipt_no IS NOT NULL"),
    ("ix_case_status_updated",
     "CREATE INDEX IF NOT EXISTS ix_case_status_updated "
     "ON reimbursement_case (status, updated_at)"),
    ("ix_case_employee",
     "CREATE INDEX IF NOT EXISTS ix_case_employee "
     "ON reimbursement_case (employee_id)"),
    ("ix_human_decision_node",
     "CREATE INDEX IF NOT EXISTS ix_human_decision_node "
     "ON human_decision (case_id, node)"),
]


def db_path() -> Path:
    prefix = "sqlite:///"
    if not DATABASE_URL.startswith(prefix):
        raise SystemExit(f"本脚本只处理 SQLite，当前 DATABASE_URL={DATABASE_URL}")
    raw = DATABASE_URL[len(prefix):]
    if raw.startswith("/"):
        return Path(raw)
    return (PROJECT_ROOT / raw).resolve()


def column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(row[1] == column for row in conn.execute(f"PRAGMA table_info({table})"))


def duplicate_receipts(conn: sqlite3.Connection) -> list[tuple]:
    return conn.execute(
        "SELECT case_id, receipt_no, COUNT(*) FROM case_attachment "
        "WHERE receipt_no IS NOT NULL GROUP BY case_id, receipt_no HAVING COUNT(*) > 1"
    ).fetchall()


def backup(path: Path) -> Path:
    target_dir = PROJECT_ROOT / "data"
    target_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = target_dir / f"{path.stem}.{stamp}.bak"
    shutil.copy2(path, target)
    return target


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    path = db_path()
    if not path.exists():
        raise SystemExit(f"业务库不存在: {path}")
    print(f"[db] {path}")
    if not args.dry_run:
        print(f"[bak ] 迁移前备份: {backup(path)}")

    conn = sqlite3.connect(path)
    try:
        for table, column, ddl in COLUMNS:
            if column_exists(conn, table, column):
                print(f"[skip] {table}.{column} 已存在")
            else:
                print(f"[add ] {table}.{column}")
                if not args.dry_run:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

        has_ask = column_exists(conn, "human_decision", "ask_id")
        if has_ask:
            pending = conn.execute(
                "SELECT COUNT(*) FROM human_decision WHERE ask_id IS NULL OR ask_id = ''"
            ).fetchone()[0]
            print(f"[fill] 历史决定待回填 ask_id: {pending} 行")
            if not args.dry_run and pending:
                conn.execute(
                    "UPDATE human_decision SET ask_id = 'legacy@'||decision_id "
                    "WHERE ask_id IS NULL OR ask_id = ''"
                )
        else:
            print("[plan] 历史决定回填 ask_id = 'legacy@'||decision_id")

        conflicts = duplicate_receipts(conn)
        if conflicts:
            print(f"[warn] 存在 {len(conflicts)} 组同单重复票据，跳过唯一索引:")
            for row in conflicts:
                print("       ", row)

        for name, ddl in INDEXES:
            if name == "ux_attachment_receipt" and conflicts:
                print(f"[skip] {name}（存在重复数据）")
                continue
            if args.dry_run:
                print(f"[plan] {name}")
                continue
            conn.execute(ddl)
            print(f"[ok  ] {name}")

        if not args.dry_run:
            conn.commit()
            print("[done] 已提交")
        else:
            print("[dry-run] 未改动数据库")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
