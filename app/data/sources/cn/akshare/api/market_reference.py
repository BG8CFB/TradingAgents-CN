"""AKShare 市场参考数据 API：交易日历与基准指数日线。

交易日历来自新浪 ``tool_trade_date_hist_sina``，仅支持默认 SSE。上游只给出
开市日序列，本模块按「上游覆盖边界 ∩ 请求区间」展开全部自然日，闭市日
``is_open=False``，``pretrade_date`` 取该自然日之前最近的开市日。

指数日线来自新浪 ``stock_zh_index_daily``（新版候选 ``index_zh_daily_sina``），
接受 ``NNNNNN.SH`` / ``NNNNNN.SZ`` 规范码及注册表中已登记的北证 ``NNNNNN.BJ``
规范码。输出只保留价格字段，不猜测
成交量/成交额单位；``pre_close`` 由全量序列上一行收盘计算后再按请求区间裁剪。
"""

from __future__ import annotations

import asyncio
import logging
import re
from bisect import bisect_left
from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

import pandas as pd

from app.data.core.as_of import normalize_day
from app.data.core.index_universe import is_cn_index_exchange_allowed
from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceError,
    DataSourceUnavailableError,
    EmptyResultError,
    NetworkError,
)
from app.data.sources.base.mappers import is_empty_result, map_network_exception
from app.data.sources.cn.akshare.api.compat import call_akshare

logger = logging.getLogger(__name__)

_SOURCE = "akshare"
_DOMAIN_CALENDAR = "trade_calendar"
_DOMAIN_INDEX = "index_quotes"
_FETCH_TIMEOUT_SECONDS = 30.0
_INDEX_SYMBOL_RE = re.compile(r"^(\d{6})\.(SH|SZ|BJ)$")


def _parse_bound(value: Any, label: str, domain: str) -> Optional[str]:
    """把可选日期参数归一为 YYYY-MM-DD；空值表示不设边界，非法值报错。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    day = normalize_day(text)
    if day is None:
        raise DataFormatError(_SOURCE, domain, f"非法{label}: {value!r}")
    return day


async def _run_fetch(fetch: Callable[[], Any], domain: str, timeout_context: str) -> Any:
    """在线程中执行同步取数并施加有限等待，统一异常分类。"""
    try:
        return await asyncio.wait_for(asyncio.to_thread(fetch), timeout=_FETCH_TIMEOUT_SECONDS)
    except DataSourceError:
        raise
    except asyncio.TimeoutError as exc:
        raise NetworkError(
            _SOURCE,
            domain,
            f"{timeout_context}超时（>{_FETCH_TIMEOUT_SECONDS:g}s）",
        ) from exc
    except (ConnectionError, TimeoutError) as exc:
        raise map_network_exception(exc, _SOURCE, domain)
    except (KeyError, IndexError, AttributeError, ValueError, TypeError) as exc:
        raise DataFormatError(_SOURCE, domain, f"{timeout_context}: {exc}") from exc
    except Exception as exc:
        raise DataSourceUnavailableError(_SOURCE, domain, f"{timeout_context}: {exc}") from exc


def _as_dataframe(raw: Any, domain: str) -> pd.DataFrame:
    """把上游结果统一为 DataFrame；结构无法转换时抛 DataFormatError。"""
    if isinstance(raw, pd.DataFrame):
        return raw
    try:
        return pd.DataFrame(raw)
    except (TypeError, ValueError) as exc:
        raise DataFormatError(_SOURCE, domain, f"上游返回无法转换为表格: {exc}") from exc


def _trade_days_from_frame(df: pd.DataFrame) -> List[str]:
    """提取上游全量开市日并排序去重；缺少日期列或无有效日期时报错。"""
    if "trade_date" not in df.columns:
        raise DataFormatError(_SOURCE, _DOMAIN_CALENDAR, "日历返回缺少 trade_date 列")
    days = sorted({day for day in df["trade_date"].map(normalize_day) if day})
    if not days:
        raise DataFormatError(_SOURCE, _DOMAIN_CALENDAR, "日历返回无有效 trade_date")
    return days


def _build_calendar(trading_days: List[str], start_date: Optional[str], end_date: Optional[str]) -> pd.DataFrame:
    """按上游覆盖边界与请求区间交集展开自然日并标注开市与前一开市日。"""
    full_start, full_end = trading_days[0], trading_days[-1]
    eff_start = max(full_start, start_date) if start_date else full_start
    eff_end = min(full_end, end_date) if end_date else full_end
    if eff_start > eff_end:
        raise EmptyResultError(
            _SOURCE,
            _DOMAIN_CALENDAR,
            f"请求区间 {start_date or full_start}~{end_date or full_end} 与上游覆盖 {full_start}~{full_end} 无交集",
        )

    trading_set = set(trading_days)
    rows: List[Dict[str, Any]] = []
    current = date.fromisoformat(eff_start)
    last = date.fromisoformat(eff_end)
    while current <= last:
        iso = current.isoformat()
        index = bisect_left(trading_days, iso)
        rows.append(
            {
                "exchange": "SSE",
                "cal_date": iso,
                "is_open": iso in trading_set,
                "pretrade_date": trading_days[index - 1] if index > 0 else None,
            }
        )
        current += timedelta(days=1)
    return pd.DataFrame(rows, columns=["exchange", "cal_date", "is_open", "pretrade_date"])


async def fetch_trade_calendar(
    exchange: str = "SSE",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> pd.DataFrame:
    """获取 A 股交易日历（仅 SSE）。

    Args:
        exchange: 交易所，仅支持 ``SSE``（空值按默认 ``SSE``）。
        start_date: 请求起始日（YYYY-MM-DD / YYYYMMDD，空表示上游最早）。
        end_date: 请求截止日（同上，空表示上游最晚）。

    Returns:
        列 exchange / cal_date / is_open / pretrade_date；区间被裁剪到上游
        全量最早与最晚交易日，区间内每个自然日一行，不越过覆盖边界。

    Raises:
        DataFormatError: 非法交易所或日期参数、上游结构异常。
        NetworkError: 取数超时或断连。
        EmptyResultError: 上游返回空表，或请求区间与上游覆盖无交集。
        DataSourceUnavailableError: 其他上游异常。
    """
    raw_exchange = str(exchange).strip() if exchange is not None else ""
    normalized_exchange = raw_exchange.upper() if raw_exchange else "SSE"
    if normalized_exchange != "SSE":
        raise DataFormatError(
            _SOURCE,
            _DOMAIN_CALENDAR,
            f"AKShare 交易日历仅支持 SSE，收到 exchange={exchange!r}",
        )
    start_day = _parse_bound(start_date, "起始日期", _DOMAIN_CALENDAR)
    end_day = _parse_bound(end_date, "截止日期", _DOMAIN_CALENDAR)
    if start_day and end_day and start_day > end_day:
        raise DataFormatError(
            _SOURCE,
            _DOMAIN_CALENDAR,
            f"起始日期晚于截止日期: {start_day} > {end_day}",
        )

    def _fetch() -> Any:
        from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

        wait_rate_limit()
        return call_akshare("tool_trade_date_hist_sina")

    raw = await _run_fetch(_fetch, _DOMAIN_CALENDAR, "交易日历拉取")
    if is_empty_result(raw):
        raise EmptyResultError(_SOURCE, _DOMAIN_CALENDAR, "交易日历返回空表")
    df = _as_dataframe(raw, _DOMAIN_CALENDAR)
    trading_days = _trade_days_from_frame(df)
    result = _build_calendar(trading_days, start_day, end_day)
    logger.debug(
        "AKShare 交易日历: %s~%s, 自然日 %d 条, 开市 %d 天",
        result["cal_date"].iloc[0],
        result["cal_date"].iloc[-1],
        len(result),
        int(result["is_open"].sum()),
    )
    return result


def _normalize_index_symbol(symbol: Any) -> Tuple[str, str]:
    """校验并转换指数规范码，返回 (大写规范码, 新浪前缀码)。

    沪深指数沿用 6 位数字加 .SH/.SZ；北证指数仅放开指数宇宙中已登记的代码。
    """
    if not isinstance(symbol, str):
        raise DataFormatError(_SOURCE, _DOMAIN_INDEX, f"非法指数规范码: {symbol!r}")
    canonical = symbol.strip().upper()
    match = _INDEX_SYMBOL_RE.fullmatch(canonical)
    if match is None:
        raise DataFormatError(
            _SOURCE,
            _DOMAIN_INDEX,
            f"非法指数规范码: {symbol!r}（仅支持 6 位数字加 .SH/.SZ/.BJ）",
        )
    digits, exchange = match.group(1), match.group(2)
    if not is_cn_index_exchange_allowed(digits, exchange):
        raise DataFormatError(_SOURCE, _DOMAIN_INDEX, f"未登记的北证指数或交易所标识错误: {symbol!r}")
    return canonical, f"{exchange.lower()}{digits}"


def _prepare_index_frame(raw_df: pd.DataFrame, symbol: str, start_day: str, end_day: str) -> pd.DataFrame:
    """校验列、去重排序、由全量上一行收盘计算 pre_close 后按闭区间过滤。"""
    required = ("date", "open", "high", "low", "close")
    missing = [col for col in required if col not in raw_df.columns]
    if missing:
        raise DataFormatError(
            _SOURCE,
            _DOMAIN_INDEX,
            f"{symbol} 指数日线缺少列: {', '.join(missing)}",
        )

    out = pd.DataFrame(index=raw_df.index)
    out["date"] = raw_df["date"].map(normalize_day)
    for col in ("open", "high", "low", "close"):
        out[col] = pd.to_numeric(raw_df[col], errors="coerce")
    out = out.dropna(subset=["date", "open", "high", "low", "close"])
    if out.empty:
        raise DataFormatError(_SOURCE, _DOMAIN_INDEX, f"{symbol} 指数日线无有效日期或价格")

    out = out.sort_values("date", kind="mergesort").drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)
    out["pre_close"] = out["close"].shift(1)

    mask = (out["date"] >= start_day) & (out["date"] <= end_day)
    result = out.loc[mask].copy()
    if result.empty:
        raise EmptyResultError(
            _SOURCE,
            _DOMAIN_INDEX,
            f"symbol={symbol} {start_day}~{end_day} 无指数日线",
        )

    result.insert(0, "symbol", symbol)
    result["trade_date"] = result["date"]
    result = result[["symbol", "trade_date", "open", "high", "low", "close", "pre_close"]].reset_index(drop=True)
    return result


async def fetch_index_quotes(
    symbol: str,
    start_date: str,
    end_date: str,
) -> pd.DataFrame:
    """获取 A 股基准指数日线（新浪接口，无成交量/成交额单位猜测）。

    Args:
        symbol: 指数规范码，接受 6 位数字加 ``.SH`` / ``.SZ``，以及已登记的北证 ``.BJ``。
        start_date: 请求起始日（闭区间）。
        end_date: 请求截止日（闭区间）。

    Returns:
        列 symbol / trade_date / open / high / low / close / pre_close；
        ``pre_close`` 用全量排序去重后的上一行 close 计算，首行无前值时为 NaN。

    Raises:
        DataFormatError: 指数规范码、日期参数非法或上游结构异常。
        NetworkError: 取数超时或断连。
        EmptyResultError: 上游返回空表或请求区间内无记录。
        DataSourceUnavailableError: 其他上游异常。
    """
    canonical_symbol, sina_symbol = _normalize_index_symbol(symbol)
    start_day = _parse_bound(start_date, "起始日期", _DOMAIN_INDEX)
    end_day = _parse_bound(end_date, "截止日期", _DOMAIN_INDEX)
    if start_day is None or end_day is None:
        raise DataFormatError(
            _SOURCE,
            _DOMAIN_INDEX,
            f"起始日期与截止日期均不能为空: {start_date!r} ~ {end_date!r}",
        )
    if start_day > end_day:
        raise DataFormatError(
            _SOURCE,
            _DOMAIN_INDEX,
            f"起始日期晚于截止日期: {start_day} > {end_day}",
        )

    def _fetch() -> Any:
        from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

        wait_rate_limit()
        return call_akshare("stock_zh_index_daily", symbol=sina_symbol)

    raw = await _run_fetch(_fetch, _DOMAIN_INDEX, f"指数日线拉取 symbol={canonical_symbol}")
    if is_empty_result(raw):
        raise EmptyResultError(
            _SOURCE,
            _DOMAIN_INDEX,
            f"symbol={canonical_symbol} 指数日线返回空表",
        )
    raw_df = _as_dataframe(raw, _DOMAIN_INDEX)
    result = _prepare_index_frame(raw_df, canonical_symbol, start_day, end_day)
    logger.debug(
        "AKShare 指数日线: %s %s~%s, %d 条",
        canonical_symbol,
        start_day,
        end_day,
        len(result),
    )
    return result
