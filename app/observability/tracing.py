# -*- coding: utf-8 -*-
"""LangSmith 接入层：按 agent 分区上报（主链路 / 客服各用一套 key 与 project）。

为什么需要这一层，而不是在业务里裸写 `@traceable` + 环境变量：

1. **一个进程里有两条业务线**。主链路（报销审批图）与客服（只读核对图）挂在
   同一个 FastAPI app 上。LangSmith SDK 的 Client 是进程级单例，读一次环境变量
   就把 endpoint/api_key/project 定死了——只配环境变量，两条线必然共用同一个
   key 与同一个 project，界面上混在一起，出了问题也分不清是谁的。
   解法是 `tracing_context(client=..., project_name=...)`：**按 run 树**指定
   上报对象。实测子 run（graph → tool → retriever）会继承父 run 的 client，
   `asyncio.create_task` 与 `asyncio.to_thread` 都不丢上下文，所以只用在
   "图入口"包一层就够，RAG 之类被共享的组件不需要各自配置。

2. **命名**。图 run 只给 thread_id 时，界面里每条都叫「LangGraph」，排查只能
   按时间戳一张张点开——有追踪但不可用。

3. **投影**。RAG 默认上报会带上条款正文，等于把知识库复制一份到 SaaS；
   这里按白名单只留证据指针。

4. **密钥不落在代码里**。key 从 `.env.local`（git 忽略）或环境变量读，
   本模块只按名字取，不存明文、不打印。

优先级（从高到低）：显式环境变量 > `.env.local` > 代码默认值。
硬开关：`LANGSMITH_TRACING=false/0/off` 时所有 agent 一律不上报。

观测是旁路：写元数据、建 client 失败都只降级，绝不让一次审批失败。
"""
from __future__ import annotations

import contextlib
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

_log = logging.getLogger(__name__)

# agent 名：业务侧只认这两个字符串，具体 key/project 全在配置里
MAIN = "main"
CHECK = "check"

# agent → 环境变量名。新增 agent 只加一行，不动业务代码。
_ENV_KEYS: dict[str, tuple[str, str]] = {
    MAIN: ("LANGSMITH_API_KEY", "LANGSMITH_PROJECT"),
    CHECK: ("LANGSMITH_CHECK_API_KEY", "LANGSMITH_CHECK_PROJECT"),
}
_DEFAULT_PROJECT = {MAIN: "reimbursement-rag", CHECK: "reimbursement-rag-check"}

_ENV_FILE = ".env.local"

# ---------------------------------------------------------------- 本地凭据文件


def load_local_env(path: str | Path | None = None) -> bool:
    """把 `.env.local` 读进 os.environ。已存在的环境变量优先，不覆盖。

    为什么手写这十几行而不引 python-dotenv：只支持 `KEY=VALUE` 与 `#` 注释
    两种语法，够用；少一个依赖就少一处版本冲突。

    返回是否真读到了文件。读不到是常态（CI、他人机器），不打日志。
    """
    if path is None:
        # app/observability/tracing.py → 上两级是项目根
        path = Path(__file__).resolve().parents[2] / _ENV_FILE
    file = Path(path)
    if not file.is_file():
        return False
    try:
        for raw in file.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:       # 显式环境变量优先
                os.environ[key] = value
        return True
    except OSError:                                 # 权限/编码问题：按"没配"处理
        _log.debug("obs: 读取 %s 失败", file, exc_info=True)
        return False


# ------------------------------------------------------------------ profile

@dataclass(frozen=True)
class Profile:
    name: str
    api_key: str
    project: str
    endpoint: str
    enabled: bool
    reason: str

    @property
    def ready(self) -> bool:
        return self.enabled and bool(self.api_key)


def _global_switch() -> bool | None:
    """`LANGSMITH_TRACING` 的三态：None=自动（看有没有 key），True/False=硬开关。"""
    raw = (os.environ.get("LANGSMITH_TRACING") or "").strip().lower()
    if raw in ("false", "0", "off", "no"):
        return False
    if raw in ("true", "1", "on", "yes"):
        return True
    return None


def profile(name: str) -> Profile:
    """读环境变量得到一个 agent 的上报配置（每次现读，脚本可先 load 再取）。"""
    if name not in _ENV_KEYS:
        raise KeyError(f"未知 agent: {name}（可选 {sorted(_ENV_KEYS)}）")
    key_var, project_var = _ENV_KEYS[name]
    api_key = (os.environ.get(key_var) or "").strip()
    project = (os.environ.get(project_var) or "").strip() or _DEFAULT_PROJECT[name]
    endpoint = (os.environ.get("LANGSMITH_ENDPOINT") or "").strip()

    switch = _global_switch()
    if switch is False:
        return Profile(name, api_key, project, endpoint, False, "LANGSMITH_TRACING 已显式关闭")
    if not api_key:
        # 关键：没配 key 就**不上报**，绝不回落到别的 agent 的 key/project——
        # 否则客服的提问会混进主链路的 project，比不报更糟
        return Profile(name, "", project, endpoint, False, f"未设置 {key_var}")
    return Profile(name, api_key, project, endpoint, True, "ok")


# --------------------------------------------------------------------- client
# Client 是线程安全的长连接对象，按「key+project+endpoint」缓存：
# key 变了要换新对象，否则改了 .env.local 重启前一直用旧钥匙。
_CLIENTS: dict[tuple[str, str, str], Any] = {}
_CLIENT_LOCK = threading.Lock()


def _client(p: Profile) -> Any:
    from langsmith import Client

    cache_key = (p.api_key, p.project, p.endpoint)
    with _CLIENT_LOCK:
        client = _CLIENTS.get(cache_key)
        if client is None:
            kwargs: dict[str, Any] = {"api_key": p.api_key}
            if p.endpoint:
                kwargs["api_url"] = p.endpoint
            client = _CLIENTS[cache_key] = Client(**kwargs)
        return client


def _warm_client(p: Profile) -> None:
    """建 client 会同步 GET /info 探能力（几百毫秒）。放启动路径预热，
    免得第一笔业务请求替它付这笔网络延迟。"""
    try:
        _client(p)
    except Exception:                               # noqa: BLE001
        _log.warning("obs: 预热 LangSmith client 失败（agent=%s），该 agent 将不上报", p.name)


def warm_up(agents: tuple[str, ...] = (MAIN, CHECK)) -> dict[str, str]:
    """启动期调用：把要上报的 agent 的 client 先建好。返回各 agent 的状态。"""
    out: dict[str, str] = {}
    for name in agents:
        p = profile(name)
        if p.ready:
            _warm_client(p)
            out[name] = f"{p.project}"
        else:
            out[name] = f"off（{p.reason}）"
    return out


# -------------------------------------------------------------------- context

@contextlib.contextmanager
def agent_context(
    name: str,
    *,
    identity: dict | None = None,
) -> Iterator[Profile]:
    """在图入口包一层：此后该 run 树里所有 span 都报给这个 agent 的 key/project。

    **为什么还要建一个"业务根 run"**（identity 给定时）：
    LangGraph 的图 run 走的是 LangChain callback 体系，它在建 run 时会读
    `tracing_context["parent"]` 决定父节点（`langchain_core/callbacks/manager.py`
    的 `_configure`）。只设 client/project、不设父 run 的话，图 run 是**另一个
    根**，而节点里 `@span`/`llm_run` 建出来的又是第三个根——界面上三条并列的
    trace，看不出是一笔业务。
    实测（2026-12-07）：不建根时 `rag.search` 的 trace_id 与图 run 不同，
    `parent_run_id` 为空。建根后三者同 trace。

    关闭时显式传 `enabled=False`，是为了挡住"全局开了、但该 agent 没配 key"
    的串流——不挡的话它会用环境变量里的默认 key 报上去。

    **注意 try 的作用域**：只包"进上下文"这一步。如果把 `yield` 也包进 try，
    业务抛出的异常会被这里接住、然后二次 yield，contextlib 会抛
    `generator didn't stop after throw()`——真实错误被替换成一个更难懂的
    RuntimeError，等于观测层把业务故障藏了。
    """
    p = profile(name)
    ctx = None
    if p.ready:
        try:
            from langsmith import tracing_context

            ctx = tracing_context(client=_client(p), project_name=p.project, enabled=True)
        except Exception:                           # noqa: BLE001
            # 建 client / 取上下文失败：降级成不追踪，业务继续
            _log.warning("obs: 进入追踪上下文失败（agent=%s），本轮不上报", name, exc_info=True)
            ctx = None
    if ctx is None:
        with _no_trace():
            yield p
        return
    with ctx:
        if identity and identity.get("run_name"):
            with _root_run(identity):
                yield p
        else:
            yield p


@contextlib.contextmanager
def _root_run(identity: dict) -> Iterator[None]:
    """业务动作的根 run：一笔建单 / 一次审批 / 一问客服就是一条 trace。

    inputs 只放身份白名单（单号、动作、人），不重复图 run 的完整 State——
    否则同一个 payload 上云两次，而 State 里含 viewer 身份。
    """
    name = str(identity.get("run_name") or "")
    meta = dict(identity.get("metadata") or {})
    tags = [str(t) for t in (identity.get("tags") or ())]
    try:
        from langsmith.run_helpers import trace

        ctx = trace(name=name, run_type="chain", inputs=meta, tags=tags, metadata=meta)
    except Exception:                               # noqa: BLE001
        _log.warning("obs: 创建业务根 run 失败，本轮降级为不上报", exc_info=True)
        yield
        return

    with ctx as run:
        try:
            yield
        except BaseException:                       # 异常原样上抛，只由 trace 记账
            raise
        try:
            run.end(outputs={"status": "ok"})
        except Exception:                           # noqa: BLE001  观测失败不影响业务
            _log.debug("obs: 收尾业务根 run 失败", exc_info=True)


@contextlib.contextmanager
def _no_trace() -> Iterator[None]:
    """显式关掉本轮追踪。同样只保护"进上下文"，不放宽异常处理。"""
    ctx = None
    try:
        from langsmith import tracing_context

        ctx = tracing_context(enabled=False)
    except Exception:                               # noqa: BLE001
        ctx = None
    if ctx is None:
        yield
        return
    with ctx:
        yield


# --------------------------------------------------------------------- flush

def flush_tracing() -> None:
    """把后台队列推完再退出。不 flush 会丢掉最后一批 run（进程退出时队列还在内存里）。"""
    from langsmith import Client

    with _CLIENT_LOCK:
        clients = list(_CLIENTS.values())
    for client in clients:
        try:
            if isinstance(client, Client):
                client.flush()
        except Exception:                           # noqa: BLE001
            _log.debug("obs: flush 失败", exc_info=True)


async def aflush_tracing() -> None:
    """异步版：flush 是同步阻塞调用，丢线程执行，避免卡住关停路径上的事件循环。"""
    import asyncio

    await asyncio.to_thread(flush_tracing)


# -------------------------------------------------------------------- status

def status() -> dict[str, Any]:
    """给 /health 用：每个 agent 报不报、报去哪个 project、为什么不报。不含 key。"""
    info: dict[str, Any] = {}
    for name in _ENV_KEYS:
        p = profile(name)
        info[name] = {
            "enabled": p.ready,
            "project": p.project,
            "key": "set" if p.api_key else "unset",
            "reason": p.reason,
        }
    return info


def bootstrap_env() -> None:
    """兼容层：给不经过 `agent_context` 的入口（评测、离线脚本、RAG 单跑）
    一个默认上报目标——沿用主链路的 key 与 project。

    注意顺序：必须在任何 langchain/langgraph/langsmith import 之前调用，
    因为 SDK 首次上报时会缓存环境变量。

    **不会覆盖显式的关闭开关**：测试入口已调 `silence_for_tests()` 关掉时，
    这里再开就是把假单据灌进线上 project。
    """
    if _global_switch() is False:
        return
    p = profile(MAIN)
    os.environ["LANGSMITH_PROJECT"] = p.project
    os.environ["LANGSMITH_TRACING"] = "true" if p.ready else "false"


def silence_for_tests() -> bool:
    """测试/验收类入口默认不上报。返回是否仍然开启。

    为什么必须有这一条：验收脚本每跑一次会造十几张假单据、每张几十个 span。
    key 配好之后如果不关，这些噪音会和真实单据的轨迹混在同一个 project 里，
    之后排查真实问题时先得做一遍"哪些是测试数据"的排除。

    需要临时看 trace 时：`LANGSMITH_TRACE_TESTS=1 python scripts/...`
    """
    keep = (os.environ.get("LANGSMITH_TRACE_TESTS") or "").strip().lower()
    if keep in ("1", "true", "on", "yes"):
        return True
    os.environ["LANGSMITH_TRACING"] = "false"
    return False


# ------------------------------------------------------- 图 run 身份与 span 投影

def graph_config(
    thread_id: str,
    *,
    run_name: str = "",
    tags: tuple[str, ...] | list[str] = (),
    metadata: dict[str, Any] | None = None,
    recursion_limit: int | None = None,
) -> dict:
    """构造 `graph.ainvoke` 的 config：checkpoint 键 + 追踪身份一次给全。

    `run_name` 是界面上那一行的标题，`metadata` 是筛选维度（按 case_id 搜单、
    按 employee_id 找人、按 action 筛动作）。追踪关闭时这些字段对 LangGraph
    完全无害——只是几个没人读的 dict 项。
    """
    config: dict[str, Any] = {"configurable": {"thread_id": thread_id}}
    if run_name:
        config["run_name"] = run_name
    if tags:
        config["tags"] = [str(t) for t in tags]
    md = {k: v for k, v in (metadata or {}).items() if v not in (None, "")}
    if md:
        config["metadata"] = md
    if recursion_limit:
        config["recursion_limit"] = recursion_limit
    return config


def span(name: str, run_type: str = "tool", **kwargs: Any) -> Callable:
    """统一 span 装饰器。

    关闭追踪时 `traceable` 内部直接调用原函数（不产生任何网络请求），所以不需要
    「先判开关再决定要不要装饰」——那样反而让装饰行为依赖 import 顺序，更隐蔽。
    """
    from langsmith import traceable

    return traceable(name=name, run_type=run_type, **kwargs)


# --------------------------------------------------------------- LLM run
# 模型调用是 httpx 直连 `/chat/completions`，没有走 langchain 的 ChatModel，
# SDK 在 HTTP 层看不到它。不补这一层，一条 trace 里能看到图、节点、工具、
# 检索，唯独看不到"模型收到什么、回了什么、花了多少 token"——而那通常是
# 排查问题的第一现场（提示词被谁拼坏了、模型是不是没按格式回、重试了几次）。
#
# 投影口径与 RAG 一致：不整段上云。prompt 与回复各截到
# `LANGSMITH_LLM_PREVIEW_CHARS`（默认 1200 字，0=不限），工具参数另截短。
# 一条长 system prompt 全文上云，等于把内部提示词工程复制到 SaaS。

def _preview_limit() -> int:
    raw = (os.environ.get("LANGSMITH_LLM_PREVIEW_CHARS") or "").strip() or "1200"
    try:
        return max(0, int(raw))
    except ValueError:
        return 1200


def _clip(value: Any, limit: int | None = None) -> str:
    text = value if isinstance(value, str) else str(value)
    n = _preview_limit() if limit is None else limit
    if n and len(text) > n:
        return f"{text[:n]}…[截断 {len(text) - n} 字]"
    return text


def _proj_messages(messages: Any) -> list[dict]:
    """OpenAI messages → 界面可渲染的 chat 消息，内容按上限截断。"""
    out: list[dict] = []
    for m in messages or ():
        if not isinstance(m, dict):
            out.append({"role": "unknown", "content": _clip(m)})
            continue
        item: dict[str, Any] = {"role": m.get("role") or "user"}
        content = m.get("content")
        if isinstance(content, list):                 # 多模态分段：只留文本，占位其他
            parts: list[str] = []
            for seg in content:
                if isinstance(seg, dict) and seg.get("type") == "text":
                    parts.append(_clip(seg.get("text")))
                elif isinstance(seg, dict):
                    parts.append(f"<{seg.get('type')}>")
            item["content"] = " ".join(parts)
        elif content is not None:
            item["content"] = _clip(content)
        calls = m.get("tool_calls")
        if calls:
            item["tool_calls"] = [
                {
                    "name": ((c.get("function") or {}).get("name") or ""),
                    "arguments": _clip((c.get("function") or {}).get("arguments"), 400),
                }
                for c in calls if isinstance(c, dict)
            ]
        out.append(item)
    return out


class _LlmRecorder:
    """一次模型调用的记录器。追踪未开启时所有方法都是空操作。"""

    __slots__ = ("run", "attempts")

    def __init__(self, run: Any) -> None:
        self.run = run
        self.attempts = 0

    def retry(self, exc: BaseException) -> None:
        self.attempts += 1
        if self.run is not None:
            try:
                self.run.add_metadata({"llm_attempts": self.attempts,
                                       "llm_last_error": type(exc).__name__})
            except Exception:                        # noqa: BLE001
                pass

    def finish(self, message: dict, usage: dict | None = None) -> None:
        """把模型回复写进 run。失败只降级，不影响返回值。"""
        if self.run is None:
            return
        try:
            calls = [
                {
                    "id": c.get("id") or f"call_{i}",
                    "type": "tool_call",
                    "name": ((c.get("function") or {}).get("name") or ""),
                    "arguments": _clip((c.get("function") or {}).get("arguments"), 800),
                }
                for i, c in enumerate(message.get("tool_calls") or []) if isinstance(c, dict)
            ]
            choice: dict[str, Any] = {
                "message": {"role": "assistant",
                            "content": _clip(message.get("content") or "")},
            }
            if calls:
                choice["message"]["tool_calls"] = calls
            outputs: dict[str, Any] = {"choices": [choice]}
            if usage:
                outputs["usage"] = usage       # prompt/completion/total tokens
            self.run.end(outputs=outputs)
        except Exception:                            # noqa: BLE001
            _log.debug("obs: 写 LLM run 输出失败", exc_info=True)


@contextlib.contextmanager
def llm_run(payload: dict, *, name: str = "llm.chat") -> Iterator[_LlmRecorder]:
    """包一次模型调用（含内部重试），产生 run_type=llm 的子 run。

    为什么在 payload 这一层而不是在 `chat/achat` 入口：同步与异步、普通与
    function-calling 六条路径最后都汇到 `_post/_apost`，而 payload 里已经带齐
    model/messages/tools/temperature——一处挂上，六条全覆盖。

    未开启追踪时直接返回空记录器，不建 run、不发网络请求。
    """
    try:
        from langsmith.utils import tracing_is_enabled

        enabled = tracing_is_enabled()
    except Exception:                                # noqa: BLE001
        enabled = False
    if not enabled:
        yield _LlmRecorder(None)
        return

    try:
        from langsmith.run_helpers import trace

        ctx = trace(
            name=name,
            run_type="llm",
            inputs={
                "model": payload.get("model"),
                "messages": _proj_messages(payload.get("messages")),
                "tools": [((t.get("function") or {}).get("name") or "")
                          for t in (payload.get("tools") or []) if isinstance(t, dict)],
                "temperature": payload.get("temperature"),
            },
            metadata={"model": payload.get("model")},
        )
    except Exception:                                # noqa: BLE001
        _log.warning("obs: 创建 LLM run 失败，本次调用不上报", exc_info=True)
        yield _LlmRecorder(None)
        return

    with ctx as run:
        yield _LlmRecorder(run)


def annotate_current_run(**metadata: Any) -> None:
    """给当前 span 补运行期才知道的字段（索引版本、命中数、重试次数）。

    拿不到 run（未开启追踪）是常态而非异常，静默返回即可，不打日志。
    """
    clean = {k: v for k, v in metadata.items() if v not in (None, "")}
    if not clean:
        return
    try:
        from langsmith.run_helpers import get_current_run_tree

        tree = get_current_run_tree()
        if tree is not None:
            tree.add_metadata(clean)
    except Exception:                       # noqa: BLE001  观测失败不影响业务
        _log.debug("obs: 写 run 元数据失败", exc_info=True)
