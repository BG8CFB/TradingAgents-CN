"""市场相关工具函数。"""

from datetime import datetime, date
from typing import TYPE_CHECKING, Optional
from zoneinfo import ZoneInfo

from app.data.schema.base.markets import MarketType, MARKET_META

if TYPE_CHECKING:
    from app.core.config import Settings


def is_market_sync_enabled(market: str, *, config: Optional["Settings"] = None) -> bool:
    """判断是否允许发起市场同步，默认读取运行配置，不限制已有数据的读取。"""
    code = market.strip().upper() if isinstance(market, str) else ""
    if code == "CN":
        return True
    if code not in ("HK", "US"):
        return False
    if config is None:
        from app.core.config import settings

        config = settings
    return config.HK_UNIFIED_ENABLED if code == "HK" else config.US_UNIFIED_ENABLED


def get_market_timezone(market: str):
    """获取市场时区。"""
    meta = MARKET_META.get(MarketType(market))
    if meta:
        return ZoneInfo(meta.timezone)
    return ZoneInfo("UTC")


def to_market_time(utc_dt: datetime, market: str) -> datetime:
    """UTC 时间转为市场本地时间。"""
    tz = get_market_timezone(market)
    return utc_dt.astimezone(tz)


def to_utc(market_dt: datetime, market: str) -> datetime:
    """市场本地时间转为 UTC。"""
    tz = get_market_timezone(market)
    localized = market_dt.replace(tzinfo=tz)
    return localized.astimezone(ZoneInfo("UTC"))


async def is_trading_day(market: str, target_date: Optional[date] = None) -> bool:
    """查询指定日是否开市，缺省日期按该交易所的本地时区计算。"""
    if target_date is None:
        target_date = datetime.now(get_market_timezone(market)).date()

    from app.data.storage.mongo.repositories.trade_calendar_repo import TradeCalendarRepo

    meta = MARKET_META.get(MarketType(market))
    if not meta:
        return False

    repo = TradeCalendarRepo()
    exchange = meta.exchanges[0] if meta.exchanges else ""
    return await repo.is_trading_day(target_date.isoformat(), exchange, market)


async def get_latest_trade_day(
    market: str, before: Optional[date] = None
) -> Optional[date]:
    """查询 <= before（默认为交易所当地日期）的最近一个交易日。

    无交易日历数据时返回 None，由调用方决定兜底策略。
    """
    if before is None:
        before = datetime.now(get_market_timezone(market)).date()

    from datetime import timedelta

    from app.data.storage.mongo.repositories.trade_calendar_repo import TradeCalendarRepo

    meta = MARKET_META.get(MarketType(market))
    if not meta:
        return None

    repo = TradeCalendarRepo()
    exchange = meta.exchanges[0] if meta.exchanges else ""
    # 向前取 30 天窗口，足以覆盖任意节假日连休
    start = before - timedelta(days=30)
    docs = await repo.get_range(
        exchange, market, start.isoformat(), before.isoformat()
    )
    open_days = [
        d["cal_date"] for d in docs
        if d.get("is_open") and d.get("cal_date")
    ]
    if not open_days:
        return None
    latest = max(open_days)
    try:
        return date.fromisoformat(latest)
    except ValueError:
        return None


def is_dst(market: str) -> bool:
    """判断市场是否处于夏令时。"""
    tz = get_market_timezone(market)
    now = datetime.now(tz)
    return bool(now.dst())
