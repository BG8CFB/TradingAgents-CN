"""AKShare 股东股本 API（东财十大股东/十大流通股东/股东户数）。"""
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

_DOMAIN = "shareholder"


def _to_gdfx_symbol(symbol: str) -> str:
    """标准 6 位代码 → 东财 gdfx 接口要求的大写市场前缀格式（SH/SZ/BJ）。"""
    code = normalize_symbol(str(symbol), "CN")
    if code.startswith(("SH", "SZ", "BJ")):
        return code
    if code.startswith(("60", "68", "90")):
        return f"SH{code}"
    if code.startswith(("0", "3", "20")):
        return f"SZ{code}"
    if code.startswith(("4", "8", "92")):
        return f"BJ{code}"
    return f"SH{code}"


def _quarter_periods(
    report_period: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    max_periods: int = 4,
) -> List[str]:
    """解析要拉取的季度报告期（YYYYMMDD，倒序）。"""
    if report_period:
        normalized = normalize_day(report_period)
        if not normalized:
            raise DataFormatError("akshare", _DOMAIN, f"非法报告期: {report_period!r}")
        return [normalized.replace("-", "")]

    today = date.today()
    end_d = date.fromisoformat(normalize_day(end_date)) if end_date and normalize_day(end_date) else today
    if end_d > today:
        end_d = today
    normalized_start = normalize_day(start_date) if start_date else None
    start_d = date.fromisoformat(normalized_start) if normalized_start else None

    periods: List[str] = []
    year = end_d.year
    quarter_ends = ((12, 31), (9, 30), (6, 30), (3, 31))
    while len(periods) < max_periods and year >= 1990:
        for month, day in quarter_ends:
            p = date(year, month, day)
            if p > end_d:
                continue
            if start_d and p < start_d:
                continue
            periods.append(f"{year}{month:02d}{day:02d}")
            if len(periods) >= max_periods:
                break
        year -= 1
    if not periods:
        year = end_d.year
        while year >= 1990:
            for month, day in quarter_ends:
                p = date(year, month, day)
                if p <= end_d:
                    return [f"{year}{month:02d}{day:02d}"]
            year -= 1
    return periods


def _inject_top10(df: pd.DataFrame, symbol: str, report_period: str, holder_type: str) -> pd.DataFrame:
    """给 top10 原始 DataFrame 注入标准列（holder_type/report_period/symbol）。"""
    if df is None or df.empty:
        return pd.DataFrame()
    out = df.copy()
    out["symbol"] = normalize_symbol(symbol, "CN")
    out["holder_type"] = holder_type
    out["report_period"] = f"{report_period[:4]}-{report_period[4:6]}-{report_period[6:]}"
    return out


async def fetch_shareholder_top10(
    symbol: str, report_period: str
) -> pd.DataFrame:
    """获取指定标的指定报告期的十大股东 + 十大流通股东（合并 DataFrame）。"""
    em_symbol = _to_gdfx_symbol(symbol)
    period = normalize_day(report_period)
    if not period:
        raise DataFormatError("akshare", _DOMAIN, f"非法报告期: {report_period!r}")
    period_compact = period.replace("-", "")

    def _fetch() -> pd.DataFrame:
        from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

        frames: List[pd.DataFrame] = []
        errors: List[str] = []
        for logical, holder_type in (
            ("stock_gdfx_top_10_em", "top10_holder"),
            ("stock_gdfx_free_top_10_em", "top10_float_holder"),
        ):
            try:
                wait_rate_limit()
                df = call_akshare(logical, symbol=em_symbol, date=period_compact)
                prepared = _inject_top10(df, symbol, period_compact, holder_type)
                if not prepared.empty:
                    frames.append(prepared)
            except Exception as exc:  # noqa: BLE001 - 单个接口失败保留另一类数据
                errors.append(f"{logical}: {exc}")
                logger.warning(f"AKShare {logical} 获取失败({symbol}/{period}): {exc}")
        if not frames:
            if errors:
                raise DataSourceUnavailableError(
                    "akshare", _DOMAIN, f"symbol={symbol}, period={period}: {'; '.join(errors)}"
                )
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    try:
        df = await asyncio.to_thread(_fetch)
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        raise NetworkError("akshare", _DOMAIN, f"股东股本获取超时/断连: {exc}") from exc
    except DataSourceUnavailableError:
        raise
    except DataFormatError:
        raise
    except Exception as exc:
        raise DataSourceUnavailableError(
            "akshare", _DOMAIN, f"symbol={symbol}, period={period}: {exc}"
        ) from exc

    if is_empty_result(df):
        raise EmptyResultError(
            "akshare", _DOMAIN, f"symbol={symbol} period={period} 无十大股东数据"
        )
    return df


async def fetch_holder_count(symbol: str) -> pd.DataFrame:
    """获取个股股东户数历史（stock_zh_a_gdhs_detail_em，注入 holder_count 标准列）。"""
    code = normalize_symbol(str(symbol), "CN")

    def _fetch() -> pd.DataFrame:
        from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

        wait_rate_limit()
        return call_akshare("stock_zh_a_gdhs_detail_em", symbol=code)

    try:
        df = await asyncio.to_thread(_fetch)
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        raise NetworkError("akshare", _DOMAIN, f"股东户数获取超时/断连: {exc}") from exc
    except Exception as exc:
        raise DataSourceUnavailableError("akshare", _DOMAIN, f"symbol={code}: {exc}") from exc

    if is_empty_result(df):
        raise EmptyResultError("akshare", _DOMAIN, f"symbol={code} 无股东户数数据")
    out = df.copy()
    out["symbol"] = code
    out["holder_type"] = "holder_count"
    out["holder_name"] = "__count__"
    if "股东户数统计截止日" in out.columns:
        out["report_period"] = out["股东户数统计截止日"].map(normalize_day)
    return out


async def fetch_shareholder(
    symbol: str,
    report_period: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> pd.DataFrame:
    """按需获取股东股本：区间的季度报告期 top10 + 全量股东户数明细。"""
    periods = _quarter_periods(report_period, start_date, end_date)
    frames: List[pd.DataFrame] = []
    errors: List[str] = []

    for period in periods:
        try:
            df = await fetch_shareholder_top10(symbol, period)
        except EmptyResultError:
            continue
        except Exception as exc:  # noqa: BLE001 - 失败记录后尝试其它报告期/户数
            errors.append(str(exc))
            continue
        frames.append(df)

    try:
        count_df = await fetch_holder_count(symbol)
        if "report_period" in count_df.columns:
            period_set = {f"{p[:4]}-{p[4:6]}-{p[6:]}" for p in periods}
            if report_period:
                count_df = count_df[count_df["report_period"] == normalize_day(report_period)]
            elif start_date or end_date:
                sd = normalize_day(start_date) if start_date else None
                ed = normalize_day(end_date) if end_date else None
                rp = count_df["report_period"]
                mask = rp.notna()
                if sd:
                    mask &= rp >= sd
                if ed:
                    mask &= rp <= ed
                count_df = count_df[mask]
            elif period_set:
                count_df = count_df[count_df["report_period"].isin(period_set)]
        if not count_df.empty:
            frames.append(count_df)
    except EmptyResultError:
        pass
    except Exception as exc:  # noqa: BLE001
        errors.append(str(exc))

    if not frames:
        if errors:
            raise DataSourceUnavailableError(
                "akshare", _DOMAIN, f"symbol={symbol}: {'; '.join(errors)}"
            )
        raise EmptyResultError("akshare", _DOMAIN, f"symbol={symbol} 无股东股本数据")
    return pd.concat(frames, ignore_index=True)
