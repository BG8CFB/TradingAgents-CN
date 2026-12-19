"""市场概览提供给分析师并可在报告中核对的指数收盘快照。"""

import math
import re
from datetime import date
from typing import Optional, TypedDict

from app.data.core.index_universe import INDEX_UNIVERSE

# 概览仅列指定的三只指数。单指数窗口必须显式指定已登记的预期代码。
_REGISTERED_INDICES = frozenset(code for market in INDEX_UNIVERSE.values() for code in market)
MARKET_INDICES = {code: meta["name"] for code, meta in INDEX_UNIVERSE["CN"].items() if meta.get("overview")}
_SOURCE = re.compile(r"[A-Za-z0-9._-]{1,64}")


class IndexSnapshotRow(TypedDict):
    """一次查询中实际使用的指数、交易日、收盘点位和来源。"""

    symbol: str
    trade_date: str
    close: float
    data_source: str


def index_row(raw: object, cutoff: Optional[date], *, expected: Optional[str] = None) -> Optional[IndexSnapshotRow]:
    """从不可信载荷提取固定列。标的、来源、收盘价或时点不合格时返回 None。"""
    if cutoff is None or not isinstance(raw, dict):
        return None
    symbol = raw.get("symbol")
    if not isinstance(symbol, str):
        return None
    if expected is None:
        if symbol not in MARKET_INDICES:
            return None
    elif symbol != expected or symbol not in _REGISTERED_INDICES:
        return None
    source = raw.get("data_source")
    if not isinstance(source, str) or not _SOURCE.fullmatch(source):
        return None
    raw_day = raw.get("trade_date")
    if not isinstance(raw_day, str):
        return None
    if len(raw_day) == 8 and raw_day.isdigit():
        raw_day = f"{raw_day[:4]}-{raw_day[4:6]}-{raw_day[6:]}"
    close = raw.get("close")
    if isinstance(close, bool) or not isinstance(close, (int, float)):
        return None
    try:
        day = date.fromisoformat(raw_day)
        value = float(close)
    except (ValueError, OverflowError):
        return None
    if day.isoformat() != raw_day or day > cutoff or value <= 0 or not math.isfinite(value):
        return None
    return {"symbol": symbol, "trade_date": raw_day, "close": value, "data_source": source}


def index_daily_row(raw: object, cutoff: date, expected: str) -> Optional[dict]:
    """为单指数日线和引用复核提取同样的中立行情列。空值或异常量额不按零计算。"""
    row = index_row(raw, cutoff, expected=expected)
    if row is None or not isinstance(raw, dict):
        return None
    fields = dict(row)
    for key in ("open", "high", "low", "pre_close", "volume", "amount", "change", "pct_chg"):
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        try:
            num = float(value)
        except OverflowError:
            continue
        if not math.isfinite(num):
            continue
        if key in ("volume", "amount") and num < 0:
            continue
        if key in ("open", "high", "low", "pre_close") and num <= 0:
            continue
        fields[key] = num
    return fields
