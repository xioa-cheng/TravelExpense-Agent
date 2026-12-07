# -*- coding: utf-8 -*-
"""把 cs.db 里仍有效的短期记忆灌进 Redis（一次性，可重复跑）。

为什么需要这一步：Redis 接手后读路径**优先** Redis。历史会话只存在于
`cs_session` 表里，不回填的话，切换那一刻正在进行的对话会"失忆"——
明明上一句刚确认过单号，下一句就问你哪张单。

幂等：同一个键重复写只是覆盖同值。TTL 按原 `expires_at` 的剩余时间算，
已经过期的直接跳过（它们在 Redis 里本来也不该存在）。

    python scripts/migrate_session_to_redis.py            # 正式灌
    python scripts/migrate_session_to_redis.py --dry-run  # 只看会灌多少
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.check.session import TIME_FMT   # noqa: E402
from app.config import PROJECT_ROOT, get_section, resolve_path   # noqa: E402

MIN_TTL_SECONDS = 60                      # 剩不到 1 分钟的没有回填价值


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写入")
    args = parser.parse_args(argv)

    settings = get_section("redis")
    url = str(settings.get("url") or "")
    if not url:
        print("[abort] config.yaml 的 redis.url 为空，当前是纯 SQLite 模式，无需迁移")
        return 1

    db_path = resolve_path(get_section("check")["db"])
    if not db_path.exists():
        print(f"[abort] 找不到 {db_path}")
        return 1

    import sqlite3

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("select * from cs_session").fetchall()
    finally:
        conn.close()

    now = datetime.now()
    planned: list[tuple[str, int, dict]] = []
    expired = broken = 0
    for row in rows:
        try:
            expires_at = datetime.strptime(row["expires_at"], TIME_FMT) if row["expires_at"] else None
        except (TypeError, ValueError):
            expires_at = None
        if expires_at is None:
            expired += 1                  # 迁移脚本标记的 2000-01-01 也落在这里
            continue
        ttl = int((expires_at - now).total_seconds())
        if ttl < MIN_TTL_SECONDS:
            expired += 1
            continue
        try:
            payload = {
                "turns": json.loads(row["turns"] or "[]"),
                "entities": json.loads(row["entities"] or "{}"),
                "last_answer": row["last_answer"] or "",
                "prev_clauses": json.loads(row["prev_clauses"] or "[]"),
                "prev_evidence_ids": json.loads(row["prev_evidence_ids"] or "[]"),
                "meta": {
                    "user_id": row["user_id"] or "",
                    "role": row["role"] or "",
                    "employee_id": row["employee_id"] or "",
                    "migrated_from": "cs.db",
                },
            }
        except (TypeError, ValueError):
            broken += 1
            continue
        planned.append((row["session_id"], ttl, payload))

    print(f"源库 {db_path.name}: 共 {len(rows)} 行，可回填 {len(planned)}，"
          f"过期/无有效期 {expired}，格式损坏 {broken}")
    if args.dry_run or not planned:
        print("dry-run，未写入" if args.dry_run else "无需回填")
        return 0

    import redis

    client = redis.Redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=float(settings.get("connect_timeout", 3.0)),
        socket_timeout=float(settings.get("socket_timeout", 3.0)),
    )
    client.ping()

    prefix = str(settings.get("key_prefix", "cs:"))
    written = 0
    for session_id, ttl, payload in planned:
        client.setex(f"{prefix}sess:{session_id}", ttl, json.dumps(payload, ensure_ascii=False))
        written += 1

    print(f"已写入 Redis: {written} 条（前缀 {prefix}sess:）")
    print(f"校验：redis-cli --scan --pattern '{prefix}sess:*' | wc -l")
    return 0


if __name__ == "__main__":
    sys.exit(main())
