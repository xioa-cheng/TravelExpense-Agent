# -*- coding: utf-8 -*-
"""Markdown 切块器：front-matter 解析 + 按 ## 条款标题切块。

独立可单测：不 import FastAPI、不连向量库、不读索引。
front-matter 缺字段、切分为空都报错，不静默跳过。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.config import get_section
from app.models.schemas import Chunk

REQUIRED_FIELDS = ("doc_title", "doc_type", "effective_date", "related_cases", "related_stage")


def _max_chars() -> int:
    """单块过长再按句切的阈值，从 config.yaml 的 index.max_chars 读取。"""
    return int(get_section("index")["max_chars"])


def parse_front_matter(path: Path) -> tuple[dict, str]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise ValueError(f"{path.name}: 缺 front-matter 起始 ---")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError(f"{path.name}: 缺 front-matter 结束 ---")
    meta = yaml.safe_load(text[4:end]) or {}
    missing = [f for f in REQUIRED_FIELDS if not meta.get(f)]
    if missing:
        raise ValueError(f"{path.name}: front-matter 缺字段 {missing}")
    if meta["doc_type"] not in ("rule", "process", "case"):
        raise ValueError(f"{path.name}: doc_type 非法 {meta['doc_type']}")
    body = text[end + 5:].strip()
    if not body:
        raise ValueError(f"{path.name}: 正文为空")
    return meta, body


def _clause_no_and_title(heading: str) -> tuple[str, str]:
    """从 ## 标题里抽条款号；无编号时用标题文本。"""
    m = re.match(r"^(第\s*\d+\s*条|[A-Z]\d{3}-\d+|环节\s*\d+|确认\s*\d+)\s*(.*)$", heading)
    if m:
        return m.group(1).replace(" ", ""), heading
    return heading, heading


def _split_long(text: str) -> list[str]:
    max_chars = _max_chars()
    if len(text) <= max_chars:
        return [text]
    parts, buf = [], ""
    for sentence in re.split(r"(?<=。)", text):
        if len(buf) + len(sentence) > max_chars and buf:
            parts.append(buf.strip())
            buf = ""
        buf += sentence
    if buf.strip():
        parts.append(buf.strip())
    return parts


def chunk_file(path: Path) -> list[Chunk]:
    meta, body = parse_front_matter(path)
    lines = body.splitlines()
    sections: list[tuple[str, str, list[str]]] = []  # (clause_no, title, body_lines)
    current: tuple[str, str, list[str]] | None = None

    for line in lines:
        if line.startswith("## "):
            heading = line[3:].strip()
            if not heading:
                raise ValueError(f"{path.name}: 空 ## 标题")
            clause_no, title = _clause_no_and_title(heading)
            current = (clause_no, title, [])
            sections.append(current)
        elif line.startswith("# "):
            continue  # 文档主标题不单独成块
        elif current is not None:
            current[2].append(line)

    if not sections:
        raise ValueError(f"{path.name}: 未切出任何 ## 条款块")

    doc_type = meta["doc_type"]
    chunks: list[Chunk] = []
    for clause_no, title, body_lines in sections:
        content = "\n".join(body_lines).strip()
        if not content:
            raise ValueError(f"{path.name}/{clause_no}: 块正文为空")
        pieces = _split_long(f"{title}\n{content}")
        for idx, piece in enumerate(pieces, 1):
            suffix = f"-{idx}" if len(pieces) > 1 else ""
            chunk_no = f"{clause_no}{suffix}"
            chunks.append(Chunk(
                chunk_id=f"{doc_type}:{path.stem}:{chunk_no}",
                clause_no=chunk_no,
                doc_title=meta["doc_title"],
                doc_type=doc_type,
                content=piece,
                effective_date=str(meta["effective_date"]),
                related_cases=tuple(meta["related_cases"]),
                related_stage=tuple(meta["related_stage"]),
            ))
    return chunks


def chunk_dir(raw_dir: Path) -> list[Chunk]:
    files = sorted(p for p in raw_dir.rglob("*.md") if p.is_file())
    if not files:
        raise ValueError(f"{raw_dir}: 没有找到 .md 知识库文档")
    chunks: list[Chunk] = []
    for path in files:
        chunks.extend(chunk_file(path))
    ids = [c.chunk_id for c in chunks]
    if len(ids) != len(set(ids)):
        raise ValueError("chunk_id 冲突，检查文档名与条款号")
    return chunks
