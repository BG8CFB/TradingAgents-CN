"""工具层日期窗口辅助：把分析基准日（as_of）作为取数窗口上界，防止前视。

数据层统一以 YYYY-MM-DD 业务日期存储与比较；工具入参兼容 YYYYMMDD 与
YYYY-MM-DD，这里统一归一后再交给 DataInterface。
"""

from datetime import datetime, timedelta
from typing import Mapping, Optional, Tuple
from zoneinfo import ZoneInfo

from app.utils.time_utils import now_config_tz

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def shanghai_today() -> str:
    """当前上海日期（YYYY-MM-DD），历史分析判定统一基准。"""
    return datetime.now(_SHANGHAI_TZ).strftime("%Y-%m-%d")


def is_historical_analysis(trade_date: Optional[str], config: Optional[Mapping] = None) -> bool:
    """过往日期与显式验证任务限制主动工具。是否预取数据是独立选项。"""
    if config and config.get("historical_mode"):
        return True
    day = normalize_day(trade_date)
    return bool(day and day < shanghai_today())


def normalize_day(value: Optional[str]) -> Optional[str]:
    """把 YYYYMMDD / YYYY-MM-DD（可带时间）归一为 YYYY-MM-DD；非法返回 None。"""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    if len(s) == 8 and s.isdigit():
        s = f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    day = s[:10]
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return None
    return day


def resolve_window(
    start_date: Optional[str],
    end_date: Optional[str],
    current_date: Optional[str],
    lookback_days: int,
) -> Tuple[str, str, Optional[str]]:
    """解析取数窗口，返回 (start_date, end_date, as_of)（均为 YYYY-MM-DD）。

    current_date（分析基准日）给定时：窗口上界截到基准日，缺省上界取基准日，
    缺省下界取「基准日 − lookback_days」，as_of 回传基准日本身供数据层过滤。
    current_date 缺省时（直接调用/最新分析）：上界默认当日，as_of 为 None。
    """
    anchor = normalize_day(current_date)
    if anchor:
        end = normalize_day(end_date) or anchor
        if end > anchor:
            end = anchor
        start = normalize_day(start_date) or (
            datetime.strptime(anchor, "%Y-%m-%d") - timedelta(days=lookback_days)
        ).strftime("%Y-%m-%d")
        return start, end, anchor

    end = normalize_day(end_date) or now_config_tz().strftime("%Y-%m-%d")
    start = normalize_day(start_date) or (
        datetime.strptime(end, "%Y-%m-%d") - timedelta(days=lookback_days)
    ).strftime("%Y-%m-%d")
    return start, end, None
