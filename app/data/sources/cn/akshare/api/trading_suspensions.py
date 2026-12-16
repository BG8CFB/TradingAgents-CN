"""AKShare 停复牌 API（东方财富数据中心 stock_tfp_em，按日期查询停复牌信息表）。

注意：akshare 1.20.78 的 ``stock_zh_a_stop_em`` 实为「两网及退市」行情列表
（列：最新价/涨跌幅/代码/名称等，无停牌原因/停复牌时间），并非停复牌数据；
停复牌接口是 ``stock_tfp_em(date="YYYYMMDD")``，返回列：
序号、代码、名称、停牌时间、停牌截止时间、停牌期限、停牌原因、所属市场、预计复牌时间。
"""
import asyncio
import logging
from datetime import datetime
from typing import Optional

import pandas as pd

from app.data.core.as_of import normalize_day
from app.data.core.market import get_market_timezone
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

_DOMAIN = "trading_suspensions"


def _today_cn() -> str:
    return datetime.now(get_market_timezone("CN")).strftime("%Y-%m-%d")


async def fetch_trading_suspensions(
    symbol: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    trade_date: Optional[str] = None,
) -> pd.DataFrame:
    """获取停复牌信息（stock_tfp_em，按查询日返回全市场停复牌记录）。

    查询日优先级：trade_date > end_date > 当日（A 股时区）；查询日不晚于当日。
    symbol 给定时按代码过滤；start_date/end_date 给定时按「停牌时间」区间过滤。
    """
    today = _today_cn()
    day = (
        normalize_day(trade_date) if trade_date
        else normalize_day(end_date) if end_date
        else today
    )
    if not day:
        raise DataFormatError("akshare", _DOMAIN, f"非法查询日期: {trade_date or end_date!r}")
    if day > today:
        day = today
    compact = day.replace("-", "")

    def _fetch() -> pd.DataFrame:
        from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

        wait_rate_limit()
        return call_akshare("stock_tfp_em", date=compact)

    try:
        df = await asyncio.to_thread(_fetch)
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        raise NetworkError("akshare", _DOMAIN, f"停复牌获取超时/断连: {exc}") from exc
    except Exception as exc:
        raise DataSourceUnavailableError("akshare", _DOMAIN, f"date={day}: {exc}") from exc

    if is_empty_result(df):
        raise EmptyResultError("akshare", _DOMAIN, f"date={day} 无停复牌数据")
    df = df.copy()

    code_col = next((c for c in ("代码", "股票代码", "symbol") if c in df.columns), None)
    if symbol and symbol != "__all__" and code_col:
        target = normalize_symbol(str(symbol), "CN")
        codes = df[code_col].map(lambda v: normalize_symbol(str(v), "CN"))
        df = df[codes == target].reset_index(drop=True)

    sd = normalize_day(start_date) if start_date else None
    ed = normalize_day(end_date) if end_date else None
    date_col = next((c for c in ("停牌时间", "停牌日期", "suspend_date") if c in df.columns), None)
    if (sd or ed) and date_col and not df.empty:
        days = df[date_col].map(normalize_day)
        mask = days.notna()
        if sd:
            mask &= days >= sd
        if ed:
            mask &= days <= ed
        df = df[mask].reset_index(drop=True)

    if is_empty_result(df):
        raise EmptyResultError(
            "akshare", _DOMAIN,
            f"date={day}" + (f", symbol={symbol}" if symbol else "") + " 无停复牌数据",
        )
    logger.debug(f"AKShare 停复牌({day}): {len(df)} 条")
    return df
