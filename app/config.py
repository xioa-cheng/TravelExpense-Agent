# -*- coding: utf-8 -*-
"""统一配置加载器：config.yaml 单一真相源，环境变量覆盖优先级更高。

    get_config() -> dict            # 全量配置（只读约定：调用方不要改返回的 dict）
    get_section("rag") -> dict      # 单个 section
    resolve_path("knowledge/index") # 相对路径按项目根解析

优先级：显式 os.environ > config.yaml。密钥不进 yaml，只读环境变量。
配置在首次访问时加载并缓存；测试用 reset_config_cache() 清缓存后重读。

依赖方向：config 是最底层基础模块，不 import app 内任何其它模块，避免循环。
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = PROJECT_ROOT / "config.yaml"

# 环境变量 -> (section, key, 类型转换)。只覆盖「部署时可能临时改」的项，
# 索引结构参数（dim/model_id/max_chars）故意不给 env 覆盖：必须与索引文件保持一致，
# 只允许改 yaml 后显式全量重建，避免 env 偷偷改参数导致线上读旧索引。
_ENV_OVERRIDES: dict[str, tuple[str, str, Any]] = {
    "LLM_MODEL": ("llm", "model", str),
    "LLM_BASE_URL": ("llm", "base_url", str),
    "LLM_TIMEOUT": ("llm", "timeout", float),
    "LLM_MAX_RETRIES": ("llm", "max_retries", int),
    "LLM_MAX_ROUNDS": ("llm", "max_rounds", int),
    "RAG_TOP_K": ("rag", "top_k", int),
    "RAG_FINAL_K": ("rag", "final_k", int),
    "RRF_K": ("rag", "rrf_k", int),
    "EVAL_TRIALS": ("eval", "trials", int),
    "EVAL_RECALL_K": ("eval", "recall_k", int),
    "API_REQUIRE_IDENTITY": ("api", "require_identity", lambda v: v.lower() not in ("0", "false", "no")),
    "REDIS_URL": ("redis", "url", str),
}


@lru_cache(maxsize=1)
def get_config() -> dict[str, Any]:
    """加载 config.yaml 并应用环境变量覆盖；结果缓存，整个进程共享一份。"""
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(f"统一配置文件不存在: {CONFIG_PATH}")
    cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    if not isinstance(cfg, dict):
        raise ValueError(f"config.yaml 顶层必须是映射: {CONFIG_PATH}")
    required = {"llm", "rag", "index", "eval"}
    missing = required - cfg.keys()
    if missing:
        raise ValueError(f"config.yaml 缺 section: {sorted(missing)}")

    for env_name, (section, key, cast) in _ENV_OVERRIDES.items():
        raw = os.environ.get(env_name)
        if raw is not None and raw != "":
            try:
                cfg[section][key] = cast(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"环境变量 {env_name}={raw!r} 无法转为 {cast.__name__}") from exc
    return cfg


def get_section(name: str) -> dict[str, Any]:
    cfg = get_config()
    if name not in cfg:
        raise KeyError(f"config.yaml 无 section: {name}")
    section = cfg[name]
    if not isinstance(section, dict):
        raise ValueError(f"config.yaml section {name} 必须是映射")
    return section


def resolve_path(value: str | Path) -> Path:
    """相对路径按项目根解析，绝对路径原样返回。"""
    p = Path(value)
    return p if p.is_absolute() else PROJECT_ROOT / p


def reset_config_cache() -> None:
    """仅供测试：清缓存以重新读取 yaml / 环境变量。"""
    get_config.cache_clear()
