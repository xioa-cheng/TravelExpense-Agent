# -*- coding: utf-8 -*-
"""LLM span 验收探针：用本地假 LangSmith + 假模型端点，验证 `llm_run` 的行为。

为什么要假端点：真 key 每跑一次就往线上 project 灌一批假单据的 llm run，
之后排查真实问题时先得剔除测试数据。这里把上报截在本地，只看"发出去的
字段对不对"。

为什么必须分进程：LangSmith Client 是进程级单例，且 SDK 首次上报会缓存
endpoint/环境变量。同一进程里"关一次再开一次"得到的结论是假的。

用法：
    python scripts/verify_llm_span.py            # 父进程调度五个场景
    python scripts/verify_llm_span.py --case ok  # 单跑某个场景（调试用）

五个场景：
    ok      正常调用：1 条 run_type=llm 的子 run，父子关系、prompt、回复、token
    off     追踪关闭：零上报、零请求，业务照常拿到结果
    retry   断连一次后成功：仍只有 1 条 llm run，metadata 记 attempts=1
    fail    两次全断连：抛 RuntimeError（类型不被观测层改写），run 带 error
    clip    超长 prompt：按 LANGSMITH_LLM_PREVIEW_CHARS 截断
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ------------------------------------------------------------------ 假服务端

class _Sink:
    """收集 LangSmith 上报的 run（post/patch 按 id 逐字段合并）。"""

    def __init__(self) -> None:
        self.runs: dict[str, dict] = {}
        self.requests: list[str] = []
        self.parts: list[str] = []


def _split_multipart(raw: bytes, ctype: str) -> list[tuple[str, bytes]]:
    m = re.search(r"boundary=(?:\"([^\"]+)\"|([^;]+))", ctype or "")
    if not m:
        return []
    boundary = (m.group(1) or m.group(2)).strip().encode()
    parts: list[tuple[str, bytes]] = []
    for chunk in raw.split(b"--" + boundary):
        if not chunk.strip(b"-\r\n"):
            continue
        head, _, body = chunk.partition(b"\r\n\r\n")
        name = re.search(rb'name="([^"]+)"', head)
        if name:
            parts.append((name.group(1).decode(), body.rstrip(b"\r\n-")))
    return parts


def _merge(runs: dict[str, dict], payload) -> None:
    # post 可能是单个对象，也可能是打包的 list（SDK 批量上报）
    if isinstance(payload, list):
        for item in payload:
            _merge(runs, item)
        return
    if not isinstance(payload, dict):
        return
    rid = payload.get("id")
    if not rid:
        return
    cur = runs.setdefault(rid, {})
    for k, v in payload.items():
        if isinstance(v, dict) and isinstance(cur.get(k), dict):
            cur[k] = {**cur[k], **v}
        elif v is not None:
            cur[k] = v


def _apply_part(runs: dict[str, dict], name: str, body: bytes) -> None:
    """SDK 把一个 run 拆成多个 part：post.<id> 主字段，以及 .inputs/.outputs/.extra。

    只认整包会把 inputs（在 `.inputs` 分片里）整段丢掉，看起来像"没上报 prompt"。
    """
    if not name.startswith(("post.", "patch.")):
        return
    try:
        obj = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return
    rid, _, sub = name.split(".", 1)[1].partition(".")
    if not sub:
        _merge(runs, obj)
        return
    if sub == "events":
        return                                  # 子事件流不在断言范围
    runs.setdefault(rid, {})[sub] = obj          # inputs/outputs/extra/error…


class _LsHandler(BaseHTTPRequestHandler):
    sink: _Sink

    def log_message(self, *a):
        pass

    def do_GET(self):
        body = b'{"version": "0.16.3", "instance_flags": {}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        self.sink.requests.append(self.path)
        for name, body in _split_multipart(raw, self.headers.get("Content-Type", "")):
            self.sink.parts.append(name)
            _apply_part(self.sink.runs, name, body)
        resp = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        try:
            self.wfile.write(resp)
        except OSError:            # SDK 有时先断连，不影响已收到的数据
            pass


def _start_ls() -> tuple[ThreadingHTTPServer, _Sink]:
    sink = _Sink()
    handler = type("H", (_LsHandler,), {"sink": sink})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, sink


class _LlmHandler(BaseHTTPRequestHandler):
    """假模型：mode=ok 正常回包；mode=drop_first 首次断连；mode=drop_all 全断连。"""
    mode = "ok"
    seen = 0

    def log_message(self, *a):
        pass

    def do_POST(self):
        type(self).seen += 1
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        drop = self.mode == "drop_all" or (self.mode == "drop_first" and self.seen == 1)
        if drop:
            self.close_connection = True
            try:
                self.connection.close()      # 空响应 → httpx.RemoteProtocolError
            except OSError:
                pass
            return
        body = json.dumps({
            "choices": [{
                "message": {"role": "assistant", "content": "批准：金额在标准内",
                            "tool_calls": [{"id": "call_1", "type": "function",
                                            "function": {"name": "decide",
                                                         "arguments": "{\"action\":\"approve\"}"}}]},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 31, "completion_tokens": 9, "total_tokens": 40},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _start_llm(mode: str) -> tuple[ThreadingHTTPServer, str]:
    handler = type("L", (_LlmHandler,), {"mode": mode, "seen": 0})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


# ------------------------------------------------------------------ 场景


def _new_client(llm_base: str, *, tracing: bool, endpoint: str):
    from app.observability.tracing import silence_for_tests

    if tracing:
        os.environ["LANGSMITH_TRACING"] = "true"
        os.environ["LANGSMITH_API_KEY"] = "lsv2_pt_local_probe"
        os.environ["LANGSMITH_ENDPOINT"] = endpoint
        os.environ["LANGSMITH_PROJECT"] = "probe-llm-span"
    else:
        silence_for_tests()

    from app.llm.llm_client import LLMClient

    c = LLMClient(api_key="sk-local-probe", base_url=llm_base, model="probe-model")
    c.max_retries = 2
    c.retry_backoff = 0.01
    return c


def _settle() -> None:
    """推完上报队列。必须 flush 全局缓存的那个 client——trace() 用它，
    这里另建一个 Client 只能 flush 自己的空队列。"""
    from langsmith.run_trees import get_cached_client

    try:
        get_cached_client().flush()
    except Exception:
        pass
    time.sleep(0.5)


def _case_ok() -> dict:
    ls, sink = _start_ls()
    llm, base = _start_llm("ok")
    c = _new_client(base, tracing=True, endpoint=f"http://127.0.0.1:{ls.server_address[1]}")

    from langsmith.run_helpers import trace

    with trace(name="outer.chain", run_type="chain", inputs={"case": "ok"}) as outer:
        text = c.chat([{"role": "system", "content": "你是审批员"},
                       {"role": "user", "content": "报销 800 元住宿"}])
        outer.end(outputs={"text": text})
    _settle()

    llm_runs = [r for r in sink.runs.values() if r.get("run_type") == "llm"]
    assert len(llm_runs) == 1, f"应只有 1 条 llm run，实际 {len(llm_runs)}: {[r.get('name') for r in llm_runs]}"
    run = llm_runs[0]
    assert run.get("name") == "llm.chat", run.get("name")

    outers = [r for r in sink.runs.values() if r.get("name") == "outer.chain"]
    assert len(outers) == 1, "outer.chain 未上报"
    assert run.get("parent_run_id") == outers[0]["id"], "llm run 没有挂在父链路上"

    assert text == "批准：金额在标准内", f"业务返回值被观测层改了: {text!r}"
    msgs = (run.get("inputs") or {}).get("messages") or []
    assert [m.get("role") for m in msgs] == ["system", "user"], msgs
    assert msgs[1].get("content") == "报销 800 元住宿", msgs
    assert (run.get("inputs") or {}).get("model") == "probe-model"

    choices = (run.get("outputs") or {}).get("choices") or []
    assert choices and choices[0]["message"]["content"] == "批准：金额在标准内", choices
    assert (run.get("outputs") or {}).get("usage", {}).get("total_tokens") == 40, run.get("outputs")
    return {"runs": len(sink.runs), "llm_runs": 1, "total_tokens": 40}


def _case_off() -> dict:
    ls, sink = _start_ls()
    llm, base = _start_llm("ok")
    c = _new_client(base, tracing=False, endpoint=f"http://127.0.0.1:{ls.server_address[1]}")

    text = c.chat([{"role": "user", "content": "关掉追踪也要能回答"}])
    time.sleep(0.4)
    assert text == "批准：金额在标准内", text
    assert not sink.runs, f"关闭追踪仍上报了 {len(sink.runs)} 条"
    assert sink.requests == [], f"关闭追踪仍打了网络请求: {sink.requests}"
    return {"runs": 0, "requests": 0}


def _case_retry() -> dict:
    ls, sink = _start_ls()
    llm, base = _start_llm("drop_first")
    c = _new_client(base, tracing=True, endpoint=f"http://127.0.0.1:{ls.server_address[1]}")

    text = c.chat([{"role": "user", "content": "重试场景"}])
    _settle()
    assert text == "批准：金额在标准内", text
    llm_runs = [r for r in sink.runs.values() if r.get("run_type") == "llm"]
    assert len(llm_runs) == 1, f"重试被记成了多条 run: {len(llm_runs)}"
    meta = (llm_runs[0].get("extra") or {}).get("metadata") or {}
    assert meta.get("llm_attempts") == 1, f"metadata 未记重试: {meta}"
    return {"llm_runs": 1, "attempts": meta.get("llm_attempts")}


def _case_fail() -> dict:
    ls, sink = _start_ls()
    llm, base = _start_llm("drop_all")
    c = _new_client(base, tracing=True, endpoint=f"http://127.0.0.1:{ls.server_address[1]}")

    err = None
    try:
        c.chat([{"role": "user", "content": "全失败场景"}])
    except Exception as exc:                       # noqa: BLE001
        err = exc
    _settle()
    assert isinstance(err, RuntimeError), f"异常类型被改写: {type(err).__name__}: {err}"
    assert "LLM 网络请求失败" in str(err), str(err)
    llm_runs = [r for r in sink.runs.values() if r.get("run_type") == "llm"]
    assert len(llm_runs) == 1, f"失败调用应留 1 条 run，实际 {len(llm_runs)}"
    assert llm_runs[0].get("error"), \
        (f"失败 run 没有 error 字段; parts={sink.parts} "
         f"run={json.dumps(llm_runs[0], ensure_ascii=False)[:300]}")
    return {"exc": type(err).__name__, "error": str(llm_runs[0].get("error"))[:60]}


def _case_clip() -> dict:
    ls, sink = _start_ls()
    llm, base = _start_llm("ok")
    os.environ["LANGSMITH_LLM_PREVIEW_CHARS"] = "50"
    c = _new_client(base, tracing=True, endpoint=f"http://127.0.0.1:{ls.server_address[1]}")

    long_text = "发票明细" * 200
    c.chat([{"role": "user", "content": long_text}])
    _settle()
    run = next(r for r in sink.runs.values() if r.get("run_type") == "llm")
    content = run["inputs"]["messages"][0]["content"]
    assert len(content) < len(long_text), "长 prompt 未截断"
    assert content.startswith("发票明细"), "截断破坏了开头"
    assert "截断" in content, content[-30:]
    return {"orig": len(long_text), "sent": len(content)}


CASES = {"ok": _case_ok, "off": _case_off, "retry": _case_retry,
         "fail": _case_fail, "clip": _case_clip}


def _child(case: str) -> int:
    try:
        info = CASES[case]()
    except AssertionError as exc:
        print(json.dumps({"case": case, "ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"case": case, "ok": True, "info": info}, ensure_ascii=False))
    return 0


def main() -> int:
    if "--case" in sys.argv:
        return _child(sys.argv[sys.argv.index("--case") + 1])

    failed = 0
    for case in CASES:
        # 每个场景独立进程：Client 与 SDK 的环境缓存都是进程级的
        p = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--case", case],
                           cwd=str(ROOT), capture_output=True, text=True, timeout=120)
        line = next((ln for ln in reversed(p.stdout.splitlines()) if ln.startswith("{")), "")
        try:
            r = json.loads(line)
        except ValueError:
            r = {"case": case, "ok": False, "error": (p.stderr or p.stdout)[-400:]}
        mark = "PASS" if r.get("ok") else "FAIL"
        detail = r.get("info") if r.get("ok") else r.get("error")
        print(f"[{mark}] {case:6s} {json.dumps(detail, ensure_ascii=False)}")
        failed += 0 if r.get("ok") else 1
    print(f"\n{len(CASES) - failed}/{len(CASES)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
