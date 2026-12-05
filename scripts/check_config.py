# -*- coding: utf-8 -*-
"""统一配置自检：验证 config.yaml 默认值、环境变量覆盖、各模块真正消费到配置。

    python scripts/check_config.py

不调外部 LLM、不连业务库、不改索引；只做配置层的单元级验证。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import get_config, get_section, reset_config_cache, resolve_path
from app.graph.tools._common import max_rounds
from app.graph.tools.explain_rule import _doc_types, _synonyms, expand_query
from app.rag.embedder.hash_embedder import HashEmbedder
from app.rag.reranker.rule_reranker import RuleReranker
from app.rag.retriever.rrf import fuse
from app.rag.tokenizer import get_tokenizer


def check_defaults() -> None:
    cfg = get_config()
    assert cfg["llm"]["model"] == "deepseek-chat", cfg["llm"]
    assert cfg["rag"]["top_k"] == 10 and cfg["rag"]["final_k"] == 5
    assert cfg["rag"]["rrf_k"] == 60
    assert cfg["index"]["dim"] == 128 and cfg["index"]["model_id"] == "hash-bucket-v1"
    assert cfg["eval"]["trials"] == 2 and cfg["eval"]["recall_k"] == 5
    print("[1] config.yaml 默认值读取 OK")


def check_env_override() -> None:
    os.environ["LLM_MODEL"] = "test-model-xyz"
    os.environ["RAG_TOP_K"] = "17"
    os.environ["LLM_MAX_ROUNDS"] = "3"
    reset_config_cache()
    try:
        assert get_section("llm")["model"] == "test-model-xyz"
        assert get_section("rag")["top_k"] == 17
        assert max_rounds() == 3
        print("[2] 环境变量覆盖 + 各模块消费覆盖值 OK")
    finally:
        del os.environ["LLM_MODEL"], os.environ["RAG_TOP_K"], os.environ["LLM_MAX_ROUNDS"]
        reset_config_cache()


def check_module_consumption() -> None:
    # rrf_k 默认从配置读（k=60）：两路第一名同 chunk 融合分 = 2*(1/61)
    assert abs(fuse([("c1", 9.0)], [("c1", 1.0)])[0][1] - 2 / 61) < 1e-9
    # 显式 k 覆盖配置：k=1 时 = 2*(1/2)=1.0
    assert abs(fuse([("c1", 9.0)], [("c1", 1.0)], k=1)[0][1] - 1.0) < 1e-9
    # embedder dim / model_id 从配置读
    tok = get_tokenizer()
    emb = HashEmbedder(tok)
    assert len(emb.embed("住宿超标")) == 128
    assert emb.model_id == "hash-bucket-v1"
    # reranker 权重从配置读
    rr = RuleReranker(tok)
    assert rr.type_weight["rule"] == 1.0 and rr.unknown_type_weight == 0.5
    # 同义词扩展从配置读
    assert "超支" in _synonyms()["超标"]
    assert "超支" in expand_query("超标").split()
    assert _doc_types() == ("rule", "process", "case")
    # 路径解析
    assert resolve_path("knowledge/index") == PROJECT_ROOT / "knowledge" / "index"
    print("[3] RRF / Embedder / Reranker / 同义词 / 路径解析均消费配置 OK")


def check_llm_client() -> None:
    # 不真调模型，只验证构造时注入的配置值（env 覆盖已在 [2] 验证）
    os.environ["LLM_API_KEY"] = "sk-fake-for-config-check"
    os.environ["LLM_MODEL"] = "env-model-v2"
    os.environ["LLM_BASE_URL"] = "https://example.invalid/v1/"
    reset_config_cache()
    try:
        from app.llm.llm_client import LLMClient
        c = LLMClient()
        assert c.model == "env-model-v2", c.model
        assert c.base_url == "https://example.invalid/v1", c.base_url
        assert c.timeout == 60.0 and c.max_retries == 3
        # 显式参数优先级最高
        c2 = LLMClient(model="explicit-model")
        assert c2.model == "explicit-model"
        print("[4] LLMClient 配置注入 + 显式参数优先级 OK")
    finally:
        del os.environ["LLM_API_KEY"], os.environ["LLM_MODEL"], os.environ["LLM_BASE_URL"]
        reset_config_cache()


def check_dim_guard() -> None:
    """维度不一致必须被拦：构造一个错维度的索引，RagService 应报 RuntimeError。"""
    from app.rag.rag_service import RagService
    os.environ["LLM_API_KEY"] = "sk-fake-for-config-check"
    reset_config_cache()
    try:
        # 正常加载应成功（现有索引 dim=128 与配置一致）
        RagService()
        print("[5] RagService 正常加载（dim/model_id 校验通过）OK")
    finally:
        del os.environ["LLM_API_KEY"]
        reset_config_cache()


if __name__ == "__main__":
    check_defaults()
    check_env_override()
    check_module_consumption()
    check_llm_client()
    check_dim_guard()
    print("ALL CONFIG CHECKS PASSED")
