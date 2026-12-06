# -*- coding: utf-8 -*-
"""会话锁的跨副本验证：为什么这里必须用 Redis，而不是表锁。

单进程自测（`--check lock`）证明不了关键问题：表锁在单进程里也会"看起来互斥"。
真正的问题是**多副本部署**——两个进程各自跑在独立容器里、各有一份 SQLite，
此时 `cs.session_lock` 表是各锁各的，全局互斥完全失效。用户连发两条消息
落到两个副本，一个确认建单、一个取消，状态直接错乱。

这个脚本就复现那个场景：
  每个 worker 用**独立的 CS_DATABASE_URL**（独立 sqlite 文件），
  同时抢同一个 session_id，然后报告自己是否拿到锁。

  表后端   → 两个都拿到（互斥失效，这就是问题本身）
  Redis 后端 → 只有一个拿到（全局互斥成立）

跑法：
    CS_REDIS_URL=redis://127.0.0.1:6379/0 python scripts/check_redis_lock.py
    python scripts/check_redis_lock.py           # 不配 Redis，用来看表锁的失效
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _worker(db_path: str, session_id: str, owner: str, hold: float) -> None:
    """子进程入口：拿锁 → 报告 → 持有 → 释放。"""
    os.environ["CS_DATABASE_URL"] = f"sqlite:///{db_path}"
    sys.path.insert(0, str(ROOT))
    from app.cs.store.base import init_cs_db
    from app.cs.store.lock import release_lock, try_lock

    init_cs_db()
    got = try_lock(session_id, owner, ttl_seconds=10)
    # 三个进程可能同时 print，逐行 flush 避免互相覆盖
    print(f"RESULT {owner} {'GOT' if got else 'DENIED'}", flush=True)
    if got:
        time.sleep(hold)
        release_lock(session_id, owner)


def run_once(label: str, redis_url: str) -> tuple[int, int]:
    session_id = f"xproc_{int(time.time() * 1000)}"
    tmpdir = tempfile.mkdtemp(prefix="cs_lock_")
    n = 3
    hold = 0.6
    # 必须显式置空，不能靠"不设置"：父进程的 CS_REDIS_URL 会被子进程原样继承，
    # 表锁那一轮就会悄悄走 Redis，测出来"表锁也互斥"的假结论（真踩到过）。
    env_extra = {"CS_REDIS_URL": redis_url or ""}

    procs = []
    for i in range(n):
        env = {**os.environ, "CS_DATABASE_URL": f"sqlite:///{tmpdir}/w{i}.db", **env_extra}
        procs.append(
            subprocess.Popen(
                [sys.executable, __file__, "--worker",
                 f"{tmpdir}/w{i}.db", session_id, f"owner{i}", str(hold)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, cwd=str(ROOT),
            )
        )
        time.sleep(0.05)          # 稍微错开启动，让"同时抢"更像是真的同时
    out = []
    for p in procs:
        o, e = p.communicate(timeout=60)
        out.extend(ln for ln in o.splitlines() if ln.startswith("RESULT"))
        if p.returncode != 0:
            print(f"  ! worker 退出码 {p.returncode}: {e.strip()[:200]}")
    got = sum(1 for ln in out if ln.endswith("GOT"))
    print(f"  {label}: {len(out)} 个进程参与，{got} 个拿到锁 → {'GOT ' * got}")

    # 清掉本次的 redis 键，免得污染下一轮
    if redis_url:
        try:
            import redis
            redis.Redis.from_url(redis_url, decode_responses=True).delete(f"cs:lock:{session_id}")
        except Exception:
            pass
    return len(out), got


def main() -> int:
    if "--worker" in sys.argv:
        i = sys.argv.index("--worker")
        _worker(sys.argv[i + 1], sys.argv[i + 2], sys.argv[i + 3], float(sys.argv[i + 4]))
        return 0

    redis_url = (os.getenv("CS_REDIS_URL") or "").strip()
    print("== 跨副本会话锁验证 ==")
    print(f"  副本数 3，各自独立 SQLite；Redis: {redis_url or '（未配置，走表锁）'}")

    fail = 0

    total, got = run_once("表锁（各副本独立库）", "")
    if got > 1:
        print(f"  → 表锁在本场景下失效：{got}/{total} 个副本都拿到了锁。这是预期行为，"
              f"也正是「多副本必须用 Redis」的原因。")
    else:
        print("  → 意外：表锁居然互斥了，检查各 worker 是否真的用了独立库。")
        fail += 1

    if redis_url:
        total, got = run_once("Redis（全局锁）", redis_url)
        if got == 1:
            print("  ✓ Redis 全局互斥成立：3 个副本只放行 1 个")
        else:
            print(f"  ✗ Redis 全局互斥失败：{got}/{total} 拿到了锁")
            fail += 1
    else:
        print("\n  未配置 CS_REDIS_URL，跳过 Redis 分支。要验证请先起容器：")
        print("    docker run -d --name cs-redis -p 6379:6379 redis:7-alpine")
        print("    CS_REDIS_URL=redis://127.0.0.1:6379/0 python scripts/check_redis_lock.py")

    print("\n" + ("✓ 通过" if fail == 0 else f"✗ {fail} 项失败"))
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
