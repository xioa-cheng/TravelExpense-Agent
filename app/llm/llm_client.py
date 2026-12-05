# -*- coding: utf-8 -*-
"""OpenAI 兼容真模型客户端：httpx 直连，不依赖 langchain。

配置优先级：显式构造参数 > 环境变量 > config.yaml（llm 段）。
密钥只读环境变量 LLM_API_KEY / DEEPSEEK_API_KEY，不进 yaml、不硬编码。
无 key 时明确抛错——本项目已去掉 mock，不允许静默退化成假文本。
"""
from __future__ import annotations

import json
import os
import re
import time
from functools import lru_cache

import httpx

from app.config import get_section

# 连接复用是这里最重要的一条性能约束，不是可选项：
# httpx.post() 每次调用都会新建 Client → 新建 SSLContext → 重新 TCP+TLS 握手。
# 实测并发 30 时 p50 从 474ms 涨到 4198ms，全是重复握手与 GIL 争用。
# 改成进程级共享客户端后，同一个连接被后续请求复用，延迟与并发都回到网络真实水平。
_LIMITS = httpx.Limits(max_connections=200, max_keepalive_connections=50,
                       keepalive_expiry=30.0)


@lru_cache(maxsize=1)
def shared_client() -> httpx.Client:
    """同步共享客户端（N3 手写 ReAct、摘要等同步调用共用）。"""
    return httpx.Client(limits=_LIMITS, timeout=None)


def close_shared_clients() -> None:
    """测试与进程退出时释放同步连接池。"""
    if shared_client.cache_info().currsize:
        shared_client().close()
        shared_client.cache_clear()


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

    def _post(self, payload: dict) -> dict:
        """发 chat/completions，返回 choices[0].message；网络抖动重试。"""
        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = shared_client().post(
                    f"{self.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                    json=payload,
                    timeout=self.timeout,
                )
                if resp.status_code != 200:
                    raise RuntimeError(f"LLM 请求失败 status={resp.status_code}: {resp.text[:200]}")
                data = resp.json()
                try:
                    return data["choices"][0]["message"]
                except (KeyError, IndexError) as exc:
                    raise RuntimeError(f"LLM 返回格式异常: {str(data)[:200]}") from exc
            except httpx.HTTPError as exc:                 # 断连/超时/代理抖动
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(self.retry_backoff * (2 ** (attempt - 1)))
                    continue
        raise RuntimeError(f"LLM 网络请求失败（重试 {self.max_retries} 次）: {type(last_exc).__name__}: {str(last_exc)[:120]}")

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

    def chat(self, messages: list[dict], *, temperature: float = 0.0) -> str:
        """普通对话：返回 content 文本。保留给 call_llm / format_summary 等。"""
        msg = self._post({"model": self.model, "messages": messages, "temperature": temperature})
        return msg.get("content") or ""

    def chat_with_tools(
        self, messages: list[dict], tools: list[dict], *, temperature: float = 0.0
    ) -> dict:
        """Function calling：返回 {"content": str, "tool_calls": [{id,name,arguments}]}。"""
        return self._parse_tool_calls(
            self._post(self._tool_payload(messages, tools, temperature))
        )

    def chat_json(self, messages: list[dict], *, temperature: float = 0.0) -> dict:
        """调 LLM 并解析 JSON；容忍 ```json 包裹，解析失败抛错交由调用方兜底。"""
        text = self.chat(messages, temperature=temperature)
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
