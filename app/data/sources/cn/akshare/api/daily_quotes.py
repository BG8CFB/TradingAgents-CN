"""
AKShare 日线行情 API
"""
import asyncio
import logging

import pandas as pd

from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceUnavailableError,
    EmptyResultError,
)
from app.data.sources.base.mappers import is_empty_result, map_network_exception
from app.data.sources.cn.akshare.api.compat import call_akshare

logger = logging.getLogger(__name__)

_DOMAIN = "daily_quotes"

# 新浪日线不返回昨收；回退时向前多取若干自然日（覆盖春节等长假）再裁剪回请求区间
_SINA_PREV_CLOSE_LOOKBACK_DAYS = 20


def _compact_day(value: str) -> str:
    return str(value or "").replace("-", "").strip()[:8]


def _iso_day(value: str) -> str:
    raw = _compact_day(value)
    if len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    return str(value or "")


def _shift_compact_day(value: str, days: int) -> str:
    from datetime import datetime, timedelta

    raw = _compact_day(value)
    if len(raw) != 8 or not raw.isdigit():
        return raw
    return (datetime.strptime(raw, "%Y%m%d") + timedelta(days=days)).strftime("%Y%m%d")


def _prepare_sina_daily_frame(df, start_date: str, end_date: str):
    """给新浪日线补 pre_close（上一交易日收盘）并裁掉多取的前置行。"""
    if df is None or df.empty:
        return df
    out = df.copy()
    date_col = "date" if "date" in out.columns else ("日期" if "日期" in out.columns else None)
    close_col = "close" if "close" in out.columns else ("收盘" if "收盘" in out.columns else None)
    if date_col is None:
        return out
    out[date_col] = pd.to_datetime(out[date_col]).dt.strftime("%Y-%m-%d")
    out = out.sort_values(date_col).reset_index(drop=True)
    if close_col and "pre_close" not in out.columns and "昨收" not in out.columns:
        out["pre_close"] = pd.to_numeric(out[close_col], errors="coerce").shift(1)
    req_start = _iso_day(start_date)
    req_end = _iso_day(end_date)
    mask = pd.Series(True, index=out.index)
    if req_start:
        mask &= out[date_col] >= req_start
    if req_end:
        mask &= out[date_col] <= req_end
    return out[mask].reset_index(drop=True)


async def fetch_daily_quotes(
    code: str,
    start_date: str,
    end_date: str,
    period: str = "daily",
    adjust: str = "",
) -> pd.DataFrame:
    """获取 A 股历史行情（不复权）

    复权约定（与 Tushare 批量路径一致）：库里只存不复权价，前/后复权由
    消费方用 adj_factors 域的累计复权因子现算，默认 adjust=""。

    Raises:
        NetworkError: 网络/超时异常（可重试）
        DataFormatError: AKShare 返回结构异常（不可重试）
        EmptyResultError: 返回空数据（不可重试）
        DataSourceUnavailableError: 其他未知异常
    """
    try:
        period_map = {"daily": "daily", "weekly": "weekly", "monthly": "monthly"}
        ak_period = period_map.get(period, "daily")

        def _fetch():
            from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit
            wait_rate_limit()
            try:
                return call_akshare(
                    "stock_zh_a_hist",
                    symbol=code, period=ak_period,
                    start_date=start_date.replace("-", ""),
                    end_date=end_date.replace("-", ""),
                    adjust=adjust,
                )
            except Exception as exc:
                # 东财 stock_zh_a_hist / stock_zh_a_hist_em 在部分网络环境被
                # 整体拒绝（RemoteDisconnected）；回退到新浪历史行情
                # （旧名 stock_zh_a_daily，1.20.78 为 stock_zh_a_hist_sina；
                # 仅日线，列名 date/open/... 与 adapter 的英文字段映射兼容）。
                # 注意 requests.ConnectionError 不是内置 ConnectionError 子类，
                # 这里按异常名判定网络族错误
                if period != "daily" or not isinstance(
                    exc, (ConnectionError, TimeoutError)
                ) and type(exc).__name__ not in (
                    "ConnectionError",
                    "ConnectTimeout",
                    "ReadTimeout",
                    "ChunkedEncodingError",
                    "ProtocolError",
                    "Push2RateLimitError",
                ):
                    raise
                from app.data.sources.cn.akshare.api.adj_factors import _to_sina_symbol
                wait_rate_limit()
                sina_df = call_akshare(
                    "stock_zh_a_daily",
                    symbol=_to_sina_symbol(code), adjust=adjust,
                    start_date=_shift_compact_day(start_date, -_SINA_PREV_CLOSE_LOOKBACK_DAYS),
                    end_date=end_date.replace("-", ""),
                )
                if sina_df is not None and not sina_df.empty:
                    sina_df = sina_df.reset_index() if sina_df.index.name == "date" else sina_df
                    sina_df = _prepare_sina_daily_frame(sina_df, start_date, end_date)
                return sina_df

        df = await asyncio.to_thread(_fetch)
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        # 网络异常：可重试
        raise map_network_exception(exc, "akshare", _DOMAIN)
    except (KeyError, IndexError, AttributeError, ValueError) as exc:
        # 数据格式异常：AKShare 返回结构不符合预期，不可重试
        raise DataFormatError("akshare", _DOMAIN, f"code={code}: {exc}")
    except Exception as exc:
        # 其他未知异常
        raise DataSourceUnavailableError("akshare", _DOMAIN, f"code={code}: {exc}")

    # 空结果：业务正确但无数据，不可重试
    if is_empty_result(df):
        logger.warning(f"AKShare 行情返回空: code={code}")
        raise EmptyResultError("akshare", _DOMAIN, f"code={code} 无行情数据")

    # 东财/新浪接口返回的 df 不含代码列，adapter 会把 symbol 解析成
    # "".zfill(6)="000000" 入库；与 daily_indicators 一致，这里注入 symbol 列
    df = df.copy()
    df["symbol"] = code

    logger.debug(f"AKShare 行情: {code} {len(df)} 条")
    return df
