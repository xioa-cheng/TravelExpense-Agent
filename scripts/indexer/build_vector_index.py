# -*- coding: utf-8 -*-
"""向量索引离线构建（由 build_index.py 调用，也可单独运行）。

入库和查询共用同一个 Embedder；换 embedding 模型必须全量重建。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import get_section, resolve_path
from app.models.schemas import Chunk
from app.rag.embedder.hash_embedder import HashEmbedder
from app.rag.store.vector_store import VectorStore
from app.rag.tokenizer import get_tokenizer


def build_vector(chunks: list[Chunk], chunks_path: Path, index_dir: Path) -> None:
    embedder = HashEmbedder(get_tokenizer())
    vectors = [embedder.embed(chunk.content) for chunk in chunks]
    store = VectorStore(index_dir / "vector" / "index.db")
    store.rebuild(chunks, vectors, embedder.model_id, embedder.dim)  # 每次操作自带连接，无需 close
    print(f"[vector] {len(chunks)} chunks -> {index_dir / 'vector' / 'index.db'} (model={embedder.model_id})")


if __name__ == "__main__":
    index_cfg = get_section("index")
    chunks_file = resolve_path(index_cfg["chunks_dir"]) / "chunks.jsonl"
    if not chunks_file.exists():
        raise SystemExit("请先运行 build_index.py 生成 chunks.jsonl")
    items = [Chunk.from_record(json.loads(line)) for line in chunks_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    build_vector(items, chunks_file, resolve_path(index_cfg["index_dir"]))
