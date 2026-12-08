# -*- coding: utf-8 -*-
"""OpenAI 兼容真模型客户端：httpx 直连，不依赖 langchain。

配置优先级：显式构造参数 > 环境变量 > config.yaml（llm 段）。
密钥只读环境变量 LLM_API_KEY / DEEPSEEK_API_KEY，不进 yaml、不硬编码。
无 key 时明确抛错——本项目已去掉 mock，不允许静默退化成假文本。

同步与异步两套入口共用同一份 payload 构造与解析（`_tool_payload` /
`_parse_tool_calls` / `_parse_json`），只是传输层不同：

    achat / achat_with_tools / achat_json   ← 图节点、HTTP 请求路径（默认走这套）
    chat  / chat_with_tools  / chat_json    ← 离线脚本、评测、自测（同步进程）

两套都在进程内复用连接池，不做「一次请求一个 Client」——那是 TLS 握手与
GIL 争用的来源（实测并发 30 时 p50 从 474ms 涨到 4198ms）。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
import weakref
from functools import lru_cache

import httpx

from app.config import get_section
from app.observability import llm_run

# 连接复用是这里最重要的一条性能约束，不是可选项。
_LIMITS = httpx.Limits(max_connections=200, max_keepalive_connections=50,
                       keepalive_expiry=30.0)


# ---------------------------------------------------------------------------
# 连接池：同步一份、异步每事件循环一份
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def shared_client() -> httpx.Client:
    """同步共享客户端（离线脚本、评测、同步自测共用）。"""
    return httpx.Client(limits=_LIMITS, timeout=None)


# AsyncClient 与事件循环绑定，不能跨循环共享：按 loop 缓存，退出时统一 aclose。
#
# 键必须是 loop **对象**（弱引用），不能是 `id(loop)`：循环销毁后 id 会被下一个
# 新循环复用，届时这里会把一个绑在死循环上的对象交给新循环，报
# "attached to a different loop"——而这恰恰只在并发压满、真正需要连接池时才炸。
# 用 WeakKeyDictionary 顺带解决了"同进程多次 asyncio.run 会累积"的问题：
# 循环一被回收，条目自己就没了，不需要额外清理逻辑。
_ASYNC_CLIENTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = (
    weakref.WeakKeyDictionary()
)


def shared_async_client() -> httpx.AsyncClient:
    """异步共享客户端：必须在运行中的事件循环里取用。"""
    loop = asyncio.get_running_loop()
    client = _ASYNC_CLIENTS.get(loop)
    if client is None or client.is_closed:
        # 顺手清掉已关闭的条目（现在按 loop 持有，不会再串循环，只需处理显式 close）
        for stale in [k for k, c in _ASYNC_CLIENTS.items() if c.is_closed]:
            _ASYNC_CLIENTS.pop(stale, None)
        client = httpx.AsyncClient(limits=_LIMITS, timeout=None)
        _ASYNC_CLIENTS[loop] = client
    return client


def close_shared_clients() -> None:
    """同步进程退出时释放同步连接池。"""
    if shared_client.cache_info().currsize:
        shared_client().close()
        shared_client.cache_clear()


async def aclose_shared_clients() -> None:
    """异步进程退出（FastAPI lifespan）时释放所有异步连接池。"""
    for loop, client in list(_ASYNC_CLIENTS.items()):
        if not client.is_closed:
            await client.aclose()
        _ASYNC_CLIENTS.pop(loop, None)


# ---------------------------------------------------------------------------
# 并发闸门：模型侧通常有速率上限，突发 fan-out 会把 429 打成主错误
# ---------------------------------------------------------------------------
# 与连接池同理：按 loop 对象弱引用缓存。Semaphore 在 Py3.10+ 不绑循环，
# 但一旦真的阻塞排队就会记住首个循环（`_LoopBoundMixin`），跨循环复用会抛
# RuntimeError——所以"同一个循环才复用"这条必须由键保证，不能靠 id() 猜。
_SEMAPHORES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)


def _semaphore() -> asyncio.Semaphore | None:
    """config: llm.max_concurrency（<=0 表示不限制）。按事件循环各建一个。"""
    limit = int(get_section("llm").get("max_concurrency", 0) or 0)
    if limit <= 0:
        return None
    loop = asyncio.get_running_loop()
    sem = _SEMAPHORES.get(loop)
    if sem is None:
        sem = _SEMAPHORES[loop] = asyncio.Semaphore(limit)
    return sem


class LLMClient:
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
    ) -> None:
        cfg = get_section("llm")
        self.api_key = api_key or os.environ.get("LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY") or ""
        # 显式参数 > config（config 内已应用 env 覆盖：LLM_MODEL / LLM_BASE_URL 等）
        self.base_url = (base_url or cfg["base_url"]).rstrip("/")
        self.model = model or cfg["model"]
        self.timeout = float(cfg["timeout"])
        self.max_retries = int(cfg["max_retries"])
        self.retry_backoff = float(cfg["retry_backoff"])
        self.temperature = float(cfg["temperature"])
        if not self.api_key:
            raise RuntimeError(
                "未配置 LLM_API_KEY（或 DEEPSEEK_API_KEY）：本项目已接入真模型，不再提供 mock 降级"
            )

    # ------------------------------------------------------------------
    # 传输层
    # ------------------------------------------------------------------
    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    def _check(self, resp: httpx.Response) -> tuple[dict, dict]:
        """状态码 + 结构校验，返回 (message, usage)。

        usage 以前被丢掉了：模型每次调用花了多少 prompt/completion token 只能
        事后估算。现在带出来交给观测层，`_post/_apost` 的调用方仍然只拿 message。
        """
        if resp.status_code != 200:
            raise RuntimeError(f"LLM 请求失败 status={resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        try:
            return data["choices"][0]["message"], (data.get("usage") or {})
        except (KeyError, IndexError) as exc:
            raise RuntimeError(f"LLM 返回格式异常: {str(data)[:200]}") from exc

    def _post(self, payload: dict) -> dict:
        """同步发 chat/completions，返回 choices[0].message；网络抖动重试。

        整段包在 `llm_run` 里：一次业务调用=一条 llm run，内部重试次数记在
        metadata 上，而不是变成一串看起来像"模型被调了两次"的平行 run。
        """
        with llm_run(payload) as rec:
            last_exc: Exception | None = None
            for attempt in range(1, self.max_retries + 1):
                try:
                    resp = shared_client().post(
                        f"{self.base_url}/chat/completions",
                        headers=self._headers,
                        json=payload,
                        timeout=self.timeout,
                    )
                    msg, usage = self._check(resp)
                    rec.finish(msg, usage)
                    return msg
                except httpx.HTTPError as exc:                 # 断连/超时/代理抖动
                    last_exc = exc
                    if attempt < self.max_retries:
                        rec.retry(exc)
                        time.sleep(self.retry_backoff * (2 ** (attempt - 1)))
                        continue
            raise RuntimeError(f"LLM 网络请求失败（重试 {self.max_retries} 次）: {type(last_exc).__name__}: {str(last_exc)[:120]}")

    async def _apost(self, payload: dict) -> dict:
        """异步发 chat/completions。

        与同步版的差别只有两处：连接池换成 AsyncClient、退避用 `asyncio.sleep`
        让出事件循环。等待期间该请求不占线程，一个 worker 可以挂几百个在飞的
        模型调用——这正是异步改造要拿到的那部分并发。
        """
        with llm_run(payload) as rec:
            last_exc: Exception | None = None
            for attempt in range(1, self.max_retries + 1):
                try:
                    sem = _semaphore()
                    if sem is None:
                        resp = await shared_async_client().post(
                            f"{self.base_url}/chat/completions",
                            headers=self._headers, json=payload, timeout=self.timeout,
                        )
                    else:
                        async with sem:
                            resp = await shared_async_client().post(
                                f"{self.base_url}/chat/completions",
                                headers=self._headers, json=payload, timeout=self.timeout,
                            )
                    msg, usage = self._check(resp)
                    rec.finish(msg, usage)
                    return msg
                except httpx.HTTPError as exc:
                    last_exc = exc
                    if attempt < self.max_retries:
                        rec.retry(exc)
                        await asyncio.sleep(self.retry_backoff * (2 ** (attempt - 1)))
                        continue
            raise RuntimeError(f"LLM 网络请求失败（重试 {self.max_retries} 次）: {type(last_exc).__name__}: {str(last_exc)[:120]}")

    # ------------------------------------------------------------------
    # payload / 解析（同步异步共用）
    # ------------------------------------------------------------------
    def _tool_payload(self, payload: list[dict], tools: list[dict], temperature: float) -> dict:
        return {
            "model": self.model,
            "messages": payload,
            "temperature": temperature,
            "tools": tools,
            "tool_choice": "auto",
            "thinking": {"type": "disabled"},   # 关闭思考模式：本任务要稳定的结构化工具调用
        }

    @staticmethod
    def _parse_tool_calls(msg: dict) -> dict:
        """tool_calls 里每个 arguments 是 JSON 字符串，这里解析成 dict；
        解析失败/非 dict 兜底空字典，不让格式异常冲垮调用方。
        没有 tool_calls 时调用方视为 FINISH。"""
        calls: list[dict] = []
        for i, c in enumerate(msg.get("tool_calls") or []):
            fn = c.get("function") or {}
            raw = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else raw
            except (json.JSONDecodeError, TypeError):
                args = {}
            if not isinstance(args, dict):
                args = {}
            calls.append({
                "id": c.get("id") or f"call_{i}",
                "name": str(fn.get("name") or ""),
                "arguments": args,
            })
        return {"content": msg.get("content") or "", "tool_calls": calls}

    @staticmethod
    def _parse_json(text: str) -> dict:
        """容忍 ```json 包裹；解析失败抛错交由调用方兜底。"""
        stripped = text.strip()
        fenced = re.search(r"```(?:json)?\s*(.*?)```", stripped, re.DOTALL)
        payload = fenced.group(1).strip() if fenced else stripped
        try:
            result = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise ValueError(f"LLM 未返回合法 JSON: {text[:200]}") from exc
        if not isinstance(result, dict):
            raise ValueError(f"LLM 返回的 JSON 不是对象: {text[:200]}")
        return result

    def _chat_payload(self, messages: list[dict], temperature: float) -> dict:
        return {"model": self.model, "messages": messages, "temperature": temperature}

    # ------------------------------------------------------------------
    # 异步入口（图节点、HTTP 路径默认用这套）
    # ------------------------------------------------------------------
    async def achat(self, messages: list[dict], *, temperature: float = 0.0) -> str:
        msg = await self._apost(self._chat_payload(messages, temperature))
        return msg.get("content") or ""

    async def achat_with_tools(
        self, messages: list[dict], tools: list[dict], *, temperature: float = 0.0
    ) -> dict:
        """Function calling：返回 {"content": str, "tool_calls": [{id,name,arguments}]}。"""
        return self._parse_tool_calls(
            await self._apost(self._tool_payload(messages, tools, temperature))
        )

    async def achat_json(self, messages: list[dict], *, temperature: float = 0.0) -> dict:
        return self._parse_json(await self.achat(messages, temperature=temperature))

    # ------------------------------------------------------------------
    # 同步入口（离线脚本、评测、同步自测）
    # ------------------------------------------------------------------
    def chat(self, messages: list[dict], *, temperature: float = 0.0) -> str:
        """普通对话：返回 content 文本。"""
        msg = self._post(self._chat_payload(messages, temperature))
        return msg.get("content") or ""

    def chat_with_tools(
        self, messages: list[dict], tools: list[dict], *, temperature: float = 0.0
    ) -> dict:
        return self._parse_tool_calls(
            self._post(self._tool_payload(messages, tools, temperature))
        )

    def chat_json(self, messages: list[dict], *, temperature: float = 0.0) -> dict:
        return self._parse_json(self.chat(messages, temperature=temperature))
