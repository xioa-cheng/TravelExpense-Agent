# -*- coding: utf-8 -*-
"""知识库离线总入口：解析+切分 → chunks.jsonl → 向量索引 + BM25 索引。

    python scripts/indexer/build_index.py --rebuild

不经过 FastAPI；两路索引同时重建，只重建一路会导致 RRF 融合时 chunk 对不上。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import get_section, resolve_path
from scripts.indexer.build_bm25_index import build_bm25
from scripts.indexer.build_vector_index import build_vector
from scripts.indexer.chunker import chunk_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="构建 RAG 离线索引")
    parser.add_argument("--rebuild", action="store_true", help="全量重建两路索引")
    args = parser.parse_args()
    if not args.rebuild:
        raise SystemExit("请显式传 --rebuild 以全量重建两路索引")

    # 三个目录统一从 config.yaml 的 index 段读取，与 RagService 读索引路径保持同源
    index_cfg = get_section("index")
    raw_dir = resolve_path(index_cfg["raw_dir"])
    chunks_dir = resolve_path(index_cfg["chunks_dir"])
    index_dir = resolve_path(index_cfg["index_dir"])
    chunks = chunk_dir(raw_dir)

    chunks_dir.mkdir(parents=True, exist_ok=True)
    chunks_file = chunks_dir / "chunks.jsonl"
    with chunks_file.open("w", encoding="utf-8") as f:
        for chunk in chunks:
            f.write(json.dumps(chunk.to_record(), ensure_ascii=False) + "\n")

    counts = {t: sum(1 for c in chunks if c.doc_type == t) for t in ("rule", "process", "case")}
    print(f"[chunks] {len(chunks)} 块 rule={counts['rule']} process={counts['process']} case={counts['case']} -> {chunks_file}")
    build_vector(chunks, chunks_file, index_dir)
    build_bm25(chunks, index_dir)
    print("[done] 两路索引已由同一份 chunks.jsonl、同一 chunk_id 同时重建")


if __name__ == "__main__":
    main()
