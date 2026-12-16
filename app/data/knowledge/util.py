"""知识库工具函数：publish_ts 解析与 symbol 归一。"""

from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

# symbol 归一化的唯一权威在 app/data/core/symbols.py；此处转发保持既有导入路径
from app.data.core.symbols import normalize_symbol as _normalize  # noqa: E402

# A 股/港股/新闻语料的发布时间均为市场本地时间（北京时间带偏移或朴素串）；
# 统一按 Asia/Shanghai 解释，as_of 的日终截断点也取北京时间当日 23:59:59，
# 避免 UTC 日终相对北京时间多出 8 小时前视窗口。
_LOCAL_TZ = ZoneInfo("Asia/Shanghai")

# 时间键用数值（epoch 秒）而非字符串：规避 Chroma where 区间比较的字符串版本差异
_TIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d",
    "%Y%m%d",
)


def parse_publish_ts(value: Optional[str]) -> Optional[float]:
    """发布时间字符串 → epoch 秒。

    带时区偏移的 ISO 串按偏移解析；无时区的串按市场本地时间（Asia/Shanghai）
    解释——as_of 与索引时间键走同一假设。无法解析返回 None。
    """
    if not value or not isinstance(value, str):
        return None
    s = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        dt = None
        for fmt in _TIME_FORMATS:
            try:
                dt = datetime.strptime(s, fmt)
                break
            except ValueError:
                continue
        if dt is None:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_LOCAL_TZ)
    return dt.timestamp()


def end_of_day_ts(date_str: str) -> Optional[float]:
    """日期串（YYYY-MM-DD）→ 当日 23:59:59 的 epoch 秒（as_of 截断点）。"""
    ts = parse_publish_ts(date_str)
    if ts is None:
        return None
    dt = datetime.fromtimestamp(ts, tz=_LOCAL_TZ)
    dt = dt.replace(hour=23, minute=59, second=59, microsecond=0)
    return dt.timestamp()


def normalize_symbol(symbol: str, market: str) -> str:  # noqa: F811 — 转发权威实现
    """股票代码归一（转发 app.data.core.symbols.normalize_symbol）。"""
    return _normalize(symbol, market)
