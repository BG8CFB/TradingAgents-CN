"""AKShare 业绩预告 API（东方财富 stock_yjyg_em，按报告期查询全市场）。

``stock_yjyg_em(date="YYYYMMDD")`` 的 date 为报告期（0331/0630/0930/1231）；
输出列：序号、股票代码、股票简称、预测指标、业绩变动、预测数值、业绩变动幅度、
业绩变动原因、预告类型、上年同期值、公告日期（不包含报告期列，由本模块注入
``report_period`` 标准列）。
"""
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

_DOMAIN = "earnings_forecast"
_QUARTER_MMDD = ("0331", "0630", "0930", "1231")


def _resolve_report_periods(
    report_period: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    max_periods: int = 4,
) -> List[str]:
    """解析要拉取的季度报告期（YYYYMMDD，倒序）；缺省取最近 4 个已过报告期。"""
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
        for mmdd in reversed(_QUARTER_MMDD):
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
            for mmdd in reversed(_QUARTER_MMDD):
                period = date(year, int(mmdd[:2]), int(mmdd[2:]))
                if period <= end_d:
                    return [f"{year}{mmdd}"]
            year -= 1
    return candidates


async def fetch_earnings_forecast(
    symbol: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    report_period: Optional[str] = None,
) -> pd.DataFrame:
    """获取业绩预告（按报告期调用 stock_yjyg_em，注入 report_period 标准列）。

    symbol 为 None 或 ``__all__`` 时返回全市场；否则按 6 位代码过滤。
    """
    periods = _resolve_report_periods(report_period, start_date, end_date)

    def _fetch() -> pd.DataFrame:
        from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

        frames: List[pd.DataFrame] = []
        for period in periods:
            wait_rate_limit()
            df = call_akshare("stock_yjyg_em", date=period)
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
        raise NetworkError("akshare", _DOMAIN, f"业绩预告获取超时/断连: {exc}") from exc
    except DataFormatError:
        raise
    except Exception as exc:
        raise DataSourceUnavailableError(
            "akshare", _DOMAIN, f"periods={periods}: {exc}"
        ) from exc

    if is_empty_result(df):
        detail = f"periods={periods}" + (f", symbol={symbol}" if symbol else "")
        raise EmptyResultError("akshare", _DOMAIN, f"{detail} 无业绩预告数据")

    if symbol and symbol != "__all__":
        target = normalize_symbol(str(symbol), "CN")
        code_col = next((c for c in ("股票代码", "代码", "symbol") if c in df.columns), None)
        if not code_col:
            raise DataFormatError("akshare", _DOMAIN, "stock_yjyg_em 缺少「股票代码」列")
        codes = df[code_col].map(lambda v: normalize_symbol(str(v), "CN"))
        df = df[codes == target].reset_index(drop=True)
        if df.empty:
            raise EmptyResultError(
                "akshare", _DOMAIN, f"periods={periods}, symbol={target} 无业绩预告数据"
            )

    logger.debug(f"AKShare 业绩预告: {len(df)} 条 (periods={periods})")
    return df
