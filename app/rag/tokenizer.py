# -*- coding: utf-8 -*-
"""统一分词器：jieba 精确模式 + 制度自定义词典。

索引构建与线上查询必须用同一个分词器、同一份词典，否则 BM25 匹配不上。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import jieba

from app.config import resolve_path


def get_tokenizer(dict_path: str | Path | None = None) -> "Tokenizer":
    """词典路径缺省取 config.yaml 的 index.dict_path（相对路径按项目根解析）。

    @lru_cache 只接受可哈希参数，故把解析与缓存拆到内层函数。
    """
    raw = dict_path if dict_path is not None else get_default_dict_path()
    return _get_tokenizer(str(resolve_path(raw)))


def get_default_dict_path() -> str:
    # 延迟 import，避免 config -> tokenizer 方向猜测；config 不依赖 tokenizer，直接导入即可
    from app.config import get_section
    return str(get_section("index")["dict_path"])


@lru_cache(maxsize=4)
def _get_tokenizer(dict_path: str) -> "Tokenizer":
    path = Path(dict_path)
    if not path.exists():
        raise FileNotFoundError(f"jieba 自定义词典不存在: {path}")
    return Tokenizer(path)


class Tokenizer:
    def __init__(self, dict_path: Path):
        jieba.load_userdict(str(dict_path))
        self.dict_path = dict_path

    def cut(self, text: str) -> list[str]:
        """精确模式切词，去掉纯空白与标点。"""
        return [t for t in jieba.cut(text, cut_all=False) if t.strip() and not t.isspace()]
