# -*- coding: utf-8 -*-
"""向量索引存储：sqlite-vec（本地文件，零服务依赖）。

线上换 Chroma/Qdrant 只需替换本模块，接口不变：
    rebuild(chunks, vectors, model_id, dim)
    search(vector, top_k, doc_types) -> list[(chunk_id, score)]
    get_model_id()
过滤走向量库 payload column（doc_type），在 KNN 查询里先筛再算，不是先取 top10 再过滤。

每次操作新建连接：FastAPI 同步端点在线程池执行，跨线程复用 sqlite 连接会报错。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import sqlite_vec

from app.models.schemas import Chunk


class VectorStore:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        return conn

    def rebuild(self, chunks: list[Chunk], vectors: list[list[float]], model_id: str, dim: int) -> None:
        """全量重建：两路索引必须同时重建，这里只负责向量这一路。"""
        conn = self._connect()
        try:
            c = conn
            c.execute("DROP TABLE IF EXISTS vec_chunks")
            c.execute("DROP TABLE IF EXISTS vec_meta")
            c.execute(f"CREATE VIRTUAL TABLE vec_chunks USING vec0(embedding float[{dim}], doc_type TEXT, chunk_id TEXT)")
            c.execute("CREATE TABLE vec_meta (key TEXT PRIMARY KEY, value TEXT)")
            c.executemany(
                "INSERT INTO vec_meta(key, value) VALUES (?, ?)",
                [("model_id", model_id), ("dim", str(dim)), ("count", str(len(chunks)))],
            )
            rows = [
                (idx, sqlite_vec.serialize_float32(vec), chunk.doc_type, chunk.chunk_id)
                for idx, (chunk, vec) in enumerate(zip(chunks, vectors), 1)
            ]
            c.executemany(
                "INSERT INTO vec_chunks(rowid, embedding, doc_type, chunk_id) VALUES (?, ?, ?, ?)", rows
            )
            c.commit()
        finally:
            conn.close()

    def get_model_id(self) -> str | None:
        conn = self._connect()
        try:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vec_meta'"
            ).fetchone()
            if not exists:
                return None  # 索引未构建：线上只读空索引，不报错
            row = conn.execute("SELECT value FROM vec_meta WHERE key='model_id'").fetchone()
            return row[0] if row else None
        finally:
            conn.close()

    def get_dim(self) -> int | None:
        """返回索引写入时的维度；索引未构建返回 None。"""
        conn = self._connect()
        try:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vec_meta'"
            ).fetchone()
            if not exists:
                return None
            row = conn.execute("SELECT value FROM vec_meta WHERE key='dim'").fetchone()
            return int(row[0]) if row else None
        finally:
            conn.close()

    def search(self, vector: list[float], top_k: int, doc_types: tuple[str, ...] | None = None) -> list[tuple[str, float]]:
        """doc_type 过滤在 KNN 内部完成；返回 (chunk_id, 相似度)。"""
        conn = self._connect()
        try:
            sql = "SELECT chunk_id, distance FROM vec_chunks WHERE embedding MATCH ? AND k = ?"
            args: list = [sqlite_vec.serialize_float32(vector), top_k]
            if doc_types:
                placeholders = ",".join("?" for _ in doc_types)
                sql += f" AND doc_type IN ({placeholders})"
                args.extend(doc_types)
            sql += " ORDER BY distance"
            rows = conn.execute(sql, args).fetchall()
            return [(chunk_id, 1.0 / (1.0 + float(distance))) for chunk_id, distance in rows]
        finally:
            conn.close()
