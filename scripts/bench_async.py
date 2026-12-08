# -*- coding: utf-8 -*-
"""异步改造的并发验收：同一台机器上，串行 vs 并发跑一批真实请求。

    python scripts/bench_async.py                # 默认 8 并发
    python scripts/bench_async.py --n 20         # 加大并发

量的东西只有一个：**墙钟时间**。
- `/cases/{id}` 是纯 DB 读，考的是"DB 让出循环"有没有做到；
- `/check/ask` 是「意图识别 → 计划 → 3 个只读工具 → 叙述」，含 1 次模型调用，
  考的是"模型等待期能不能叠起来"。

判定标准不是绝对数值（那取决于机器和上游），而是并发 N 个的耗时
应当接近串行 1 个的耗时——即 N 个请求的模型等待真的重叠了。
如果并发 N 个的耗时 ≈ 串行 N 个，说明请求在串行排队，异步没生效。

服务在**本进程内**起来（uvicorn.Server 跑在同一个事件循环），
不依赖外部端口，也不改数据库状态（只读路由）。
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.observability.tracing import silence_for_tests

silence_for_tests()          # 压测默认不上报

import httpx
import uvicorn


async def wait_started(server: uvicorn.Server, timeout: float = 30.0) -> None:
    deadline = time.perf_counter() + timeout
    while not server.started:
        if time.perf_counter() > deadline:
            raise RuntimeError("uvicorn 未能在 30s 内启动")
        await asyncio.sleep(0.05)


async def timed(coro_factory) -> float:
    started = time.perf_counter()
    await coro_factory()
    return (time.perf_counter() - started) * 1000


def stats(name: str, serial_ms: list[float], concurrent_ms: float) -> dict:
    total_serial = sum(serial_ms)
    p50 = statistics.median(serial_ms) if serial_ms else 0.0
    speedup = total_serial / concurrent_ms if concurrent_ms else 0.0
    print(
        f"  {name:<22} 单次 p50 {p50:7.0f}ms · 串行合计 {total_serial:7.0f}ms · "
        f"并发合计 {concurrent_ms:7.0f}ms · 加速 {speedup:4.1f}×"
    )
    return {"p50_ms": p50, "serial_ms": total_serial, "concurrent_ms": concurrent_ms,
            "speedup": speedup}


async def main(n: int) -> int:
    from app.main import app

    port = 8731
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    await wait_started(server)

    base = f"http://127.0.0.1:{port}"
    headers = {"X-Role": "auditor", "X-Employee-Id": "E9001", "X-User-Id": "u-bench"}
    results: dict[str, dict] = {}

    try:
        async with httpx.AsyncClient(base_url=base, timeout=120.0) as client:
            # 1) 纯 DB 读：串行 vs 并发
            ids = ["C001", "C002", "C003", "C004"]
            serial = []
            for case_id in ids:
                serial.append(await timed(lambda cid=case_id: client.get(f"/cases/{cid}", headers=headers)))
            concurrent = await timed(lambda: asyncio.gather(*[
                client.get(f"/cases/{ids[i % len(ids)]}", headers=headers) for i in range(n)
            ]))
            results["db_read"] = stats(f"GET /cases ×{n}", serial, concurrent)

            # 2) 模型等待：串行 vs 并发（每个请求独立会话，避免触发同会话互斥）
            # 串行样本如实跑满 n 个，不做外推——外推出来的加速比不可信。
            def ask(index: int):
                return client.post(
                    "/check/ask",
                    headers=headers,
                    json={"question": "C001 现在到哪一步了？", "session_id": f"BENCH-{index}"},
                )

            serial = []
            for i in range(n):
                serial.append(await timed(lambda idx=i: ask(idx)))
            concurrent = await timed(lambda: asyncio.gather(*[ask(i) for i in range(n)]))
            results["check_ask"] = stats(f"POST /check/ask ×{n}", serial, concurrent)

            # 3) 同会话并发必须被互斥挡住（409），而不是悄悄跑两轮
            sid = "BENCH-SAME"
            responses = await asyncio.gather(*[
                client.post("/check/ask", headers=headers,
                            json={"question": "C001 到哪了？", "session_id": sid})
                for _ in range(3)
            ], return_exceptions=True)
            codes = sorted(
                r.status_code if hasattr(r, "status_code") else "ERR" for r in responses
            )
            ok = codes.count(200) == 1 and 409 in codes
            print(f"  同会话并发             状态码 {codes} → {'互斥生效' if ok else '互斥失效'}")
            results["session_lock"] = {"codes": codes, "ok": ok}
    finally:
        server.should_exit = True
        await task

    print("\n结论：")
    print(f"  DB 读并发加速 {results['db_read']['speedup']:.1f}×"
          f"（纯 I/O 隔离，只证明循环没被卡住）")
    print(f"  模型调用并发加速 {results['check_ask']['speedup']:.1f}×"
          f"（这个数才代表异步真正的收益）")
    failed = not results["session_lock"]["ok"]
    return 1 if failed else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=8, help="并发请求数")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.n)))
