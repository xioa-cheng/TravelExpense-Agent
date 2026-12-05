# -*- coding: utf-8 -*-
"""BM25 索引离线构建（由 build_index.py 调用，也可单独运行）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import get_section, resolve_path
from app.models.schemas import Chunk
from app.rag.retriever.bm25 import BM25Index
from app.rag.tokenizer import get_tokenizer


def build_bm25(chunks: list[Chunk], index_dir: Path) -> None:
    BM25Index.build(
        chunks, get_tokenizer(),
        index_dir / "bm25" / "corpus.jsonl",
        index_dir / "bm25" / "bm25.pkl",
    )
    print(f"[bm25] {len(chunks)} chunks -> {index_dir / 'bm25'}")


if __name__ == "__main__":
    index_cfg = get_section("index")
    chunks_file = resolve_path(index_cfg["chunks_dir"]) / "chunks.jsonl"
    if not chunks_file.exists():
        raise SystemExit("请先运行 build_index.py 生成 chunks.jsonl")
    items = [Chunk.from_record(json.loads(line)) for line in chunks_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    build_bm25(items, resolve_path(index_cfg["index_dir"]))
