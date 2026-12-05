# -*- coding: utf-8 -*-
"""离线可运行的确定性 Embedder（演示用）。

入库和查询共用同一个 Embedder；model_id 写进向量索引元数据，
换 embedding 模型必须全量重建向量索引（RagService 启动时校验）。

演示版用 token hash 分桶代替模型向量，这样无需下载模型/联网即可跑通
"向量路 + BM25 路 + RRF + rerank" 的完整链路；换真实模型只需实现同样接口。
"""

from __future__ import annotations

import hashlib
import math

from app.config import get_section
from app.rag.tokenizer import Tokenizer


class HashEmbedder:
    """dim / model_id 从 config.yaml 的 index 段读取，改后必须全量重建索引。"""

    def __init__(self, tokenizer: Tokenizer, dim: int | None = None):
        cfg = get_section("index")
        self.tokenizer = tokenizer
        self.dim = dim if dim is not None else int(cfg["dim"])
        self.model_id = cfg["model_id"]

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for token in self.tokenizer.cut(text):
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if digest[4] % 2 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]
