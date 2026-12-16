"""AKShare 研报评级 API（东方财富 stock_research_report_em，按 symbol 拉取）。"""
import asyncio
import logging
from typing import Optional

import pandas as pd

from app.data.core.as_of import normalize_day
from app.data.core.symbols import normalize_symbol
from app.data.sources.base.exceptions import (
    DataSourceUnavailableError,
    EmptyResultError,
    NetworkError,
)
from app.data.sources.base.mappers import is_empty_result
from app.data.sources.cn.akshare.api.compat import call_akshare

logger = logging.getLogger(__name__)

_DOMAIN = "research_reports"


async def fetch_research_reports(
    symbol: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> pd.DataFrame:
    """获取个股研报（东财全部历史，按发布日期区间过滤）。"""
    code = normalize_symbol(str(symbol), "CN")

    def _fetch() -> pd.DataFrame:
        from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

        wait_rate_limit()
        return call_akshare("stock_research_report_em", symbol=code)

    try:
        df = await asyncio.to_thread(_fetch)
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        raise NetworkError("akshare", _DOMAIN, f"研报获取超时/断连: {exc}") from exc
    except Exception as exc:
        raise DataSourceUnavailableError("akshare", _DOMAIN, f"symbol={code}: {exc}") from exc

    if is_empty_result(df):
        raise EmptyResultError("akshare", _DOMAIN, f"symbol={code} 无研报数据")

    sd = normalize_day(start_date) if start_date else None
    ed = normalize_day(end_date) if end_date else None
    if (sd or ed) and "日期" in df.columns:
        days = df["日期"].map(normalize_day)
        mask = days.notna()
        if sd:
            mask &= days >= sd
        if ed:
            mask &= days <= ed
        df = df[mask].reset_index(drop=True)
        if df.empty:
            raise EmptyResultError(
                "akshare", _DOMAIN,
                f"symbol={code} start_date={sd} end_date={ed} 区间内无研报",
            )

    logger.debug(f"AKShare 研报: {code} {len(df)} 条")
    return df
