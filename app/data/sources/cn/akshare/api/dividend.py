"""AKShare 分红送配 API（东方财富 stock_fhps_em，按报告期全市场）。"""
import asyncio
import logging
from datetime import date
from typing import List, Optional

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

_DOMAIN = "dividend"
_SEMI_ANNUAL_MMDD = ("1231", "0630")


def _resolve_semi_annual_periods(
    report_period: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    max_periods: int = 4,
) -> List[str]:
    """解析要拉取的半年度报告期（YYYYMMDD，倒序）；缺省取最近 4 个已过报告期。"""
    if report_period:
        normalized = normalize_day(report_period)
        if not normalized:
            raise DataFormatError("akshare", _DOMAIN, f"非法报告期: {report_period!r}")
        return [normalized.replace("-", "")]

    today = date.today()
    end = normalize_day(end_date) if end_date else None
    end_d = date.fromisoformat(end) if end else today
    if end_d > today:
        end_d = today
    start = normalize_day(start_date) if start_date else None
    start_d = date.fromisoformat(start) if start else None

    candidates: List[str] = []
    year = end_d.year
    while len(candidates) < max_periods and year >= 1990:
        for mmdd in _SEMI_ANNUAL_MMDD:
            period = date(year, int(mmdd[:2]), int(mmdd[2:]))
            if period > end_d:
                continue
            if start_d and period < start_d:
                continue
            candidates.append(f"{year}{mmdd}")
            if len(candidates) >= max_periods:
                break
        year -= 1
    if not candidates:
        # 区间内无报告期边界时仍拉最近一期（支持按公告日增量补披露）
        year = end_d.year
        while year >= 1990:
            for mmdd in _SEMI_ANNUAL_MMDD:
                period = date(year, int(mmdd[:2]), int(mmdd[2:]))
                if period <= end_d:
                    return [f"{year}{mmdd}"]
            year -= 1
    return candidates


async def fetch_dividend(
    report_period: Optional[str] = None,
    symbol: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> pd.DataFrame:
    """获取分红送配方案（按报告期调用 stock_fhps_em，注入 report_period 标准列）。

    symbol 为 None 或 ``__all__`` 时返回全市场；否则按 6 位代码过滤。
    """
    periods = _resolve_semi_annual_periods(report_period, start_date, end_date)

    def _fetch() -> pd.DataFrame:
        from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

        frames: List[pd.DataFrame] = []
        for period in periods:
            wait_rate_limit()
            df = call_akshare("stock_fhps_em", date=period)
            if df is None or df.empty:
                continue
            df = df.copy()
            df["report_period"] = f"{period[:4]}-{period[4:6]}-{period[6:]}"
            frames.append(df)
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    try:
        df = await asyncio.to_thread(_fetch)
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        raise NetworkError("akshare", _DOMAIN, f"分红送配获取超时/断连: {exc}") from exc
    except DataFormatError:
        raise
    except Exception as exc:
        raise DataSourceUnavailableError(
            "akshare", _DOMAIN, f"periods={periods}: {exc}"
        ) from exc

    if not is_empty_result(df):
        if symbol and symbol != "__all__":
            target = normalize_symbol(str(symbol), "CN")
            if "代码" not in df.columns:
                raise DataFormatError("akshare", _DOMAIN, "stock_fhps_em 缺少「代码」列")
            code_series = df["代码"].map(lambda v: normalize_symbol(str(v), "CN"))
            df = df[code_series == target].reset_index(drop=True)

    if is_empty_result(df):
        detail = f"periods={periods}" + (f", symbol={symbol}" if symbol else "")
        raise EmptyResultError("akshare", _DOMAIN, f"分红送配无数据（{detail}）")

    logger.debug(f"AKShare 分红送配: periods={periods} {len(df)} 条")
    return df
