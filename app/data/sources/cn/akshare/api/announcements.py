"""AKShare 公告元数据 API（东财公告大全 / 个股公告通道）。"""
import asyncio
import logging
import pandas as pd

from app.data.core.as_of import normalize_day
from app.data.core.symbols import normalize_symbol
from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceUnavailableError,
    EmptyResultError,
    NetworkError,
)
from app.data.sources.base.mappers import is_empty_result
from app.data.sources.cn.akshare.api.compat import call_akshare

logger = logging.getLogger(__name__)

_DOMAIN = "announcements"


async def fetch_announcements_by_date(
    date: str, symbol: str = "全部"
) -> pd.DataFrame:
    """按日期获取全市场公告（stock_notice_report，symbol 为公告类别）。"""
    day = normalize_day(date)
    if not day:
        raise DataFormatError("akshare", _DOMAIN, f"非法公告日期: {date!r}")
    compact = day.replace("-", "")

    def _fetch() -> pd.DataFrame:
        from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

        wait_rate_limit()
        return call_akshare("stock_notice_report", symbol=symbol, date=compact)

    try:
        df = await asyncio.to_thread(_fetch)
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        raise NetworkError("akshare", _DOMAIN, f"公告获取超时/断连: {exc}") from exc
    except Exception as exc:
        raise DataSourceUnavailableError("akshare", _DOMAIN, f"date={day}: {exc}") from exc

    if is_empty_result(df):
        raise EmptyResultError("akshare", _DOMAIN, f"date={day} 无公告数据")
    logger.debug(f"AKShare 公告({day}): {len(df)} 条")
    return df


async def fetch_announcements_by_symbol(
    symbol: str, limit: int = 50
) -> pd.DataFrame:
    """按个股获取公告（复用共享东财公告通道 fetch_em_notices）。"""
    code = normalize_symbol(str(symbol), "CN")
    from app.data.sources.cn.shared.news_channels import fetch_em_notices

    try:
        items = await fetch_em_notices(code, limit=limit)
    except Exception as exc:
        if isinstance(exc, (DataSourceUnavailableError, DataFormatError)):
            raise
        raise DataSourceUnavailableError(
            "eastmoney", _DOMAIN, f"symbol={code} 公告获取失败: {exc}"
        ) from exc

    if is_empty_result(items):
        raise EmptyResultError("eastmoney", _DOMAIN, f"symbol={code} 无公告数据")
    logger.debug(f"东财个股公告({code}): {len(items)} 条")
    return pd.DataFrame(items)
