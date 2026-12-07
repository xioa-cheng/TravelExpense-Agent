# -*- coding: utf-8 -*-
"""时间基准：库里的裸 datetime 一律是 UTC，出站一律带 +08:00。

现状是"两种基准混在一块"：`func.now()` 在 SQLite 下写 UTC，
而 `approval_timestamp` 直接落客户端传来的本地钟点。同一行里两个时间差 8 小时，
读的人无法判断哪个是什么。

修法只做两件事，不给历史数据动刀：
- 入口唯一：任何来自请求的时间字符串，先过 `to_utc_naive()`
- 出口唯一：任何要展示的时间，先过 `iso_local()`

存 UTC 而不是存本地，是因为"排序、跨时区、夏令时"都只在对齐的基准下成立。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from functools import lru_cache
from zoneinfo import ZoneInfo

from app.config import get_section

DEFAULT_TZ = "Asia/Shanghai"
# Windows 自带 Python 不一定装了 tzdata，ZoneInfo 会抛 ZoneInfoNotFoundError。
# 中国自 1991 年起不实行夏令时，东八区用固定偏移与 Asia/Shanghai 等价。
_FIXED_OFFSETS = {"Asia/Shanghai": 8, "PRC": 8, "Etc/GMT-8": 8}


@lru_cache(maxsize=1)
def _tz() -> tzinfo:
    """时区从 config.yaml 的 api.timezone 读；缺 tzdata 时按固定偏移兜底。"""
    try:
        name = get_section("api").get("timezone") or DEFAULT_TZ
    except KeyError:
        name = DEFAULT_TZ
    name = str(name)
    try:
        return ZoneInfo(name)
    except Exception:
        if name in _FIXED_OFFSETS:
            return timezone(timedelta(hours=_FIXED_OFFSETS[name]), name)
        raise


def utc_now() -> datetime:
    """当前 UTC 裸时间（与库里现有数据同一基准，不带 tzinfo）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_utc_naive(value: str | datetime | None) -> datetime | None:
    """请求里的时间 → UTC 裸 datetime。

    无时区标记的输入按"本地墙钟"理解（HTTP 客户端就是这么传的），
    带 tzinfo 的按原偏移换算。这是入库前唯一入口。
    """
    if value is None or value == "":
        return None
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_tz())
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def to_local(value: datetime | None) -> datetime | None:
    """UTC 裸 datetime → 本地 aware datetime。

    给"按本地墙钟判断"的规则用（例如付款批次 13:00 截单）。
    这类规则必须在本地时间上比较，拿 UTC 去比会整体偏 8 小时。
    """
    if not value:
        return None
    return value.replace(tzinfo=timezone.utc).astimezone(_tz())


def iso_local(value: datetime | None) -> str:
    """UTC 裸 datetime → 带偏移的本地 ISO 字符串（出站唯一入口）。"""
    if not value:
        return ""
    return value.replace(tzinfo=timezone.utc).astimezone(_tz()).isoformat(timespec="minutes")
