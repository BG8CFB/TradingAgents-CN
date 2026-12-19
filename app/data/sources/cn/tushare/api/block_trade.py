"""Tushare 大宗交易 API（block_trade，doc_id=161；单次上限 1000 行）。"""

import re
from datetime import date, datetime
from typing import Optional

import pandas as pd

from app.data.sources.base.exceptions import DataFormatError, DataSourceUnavailableError
from app.data.sources.tushare_common.caller import call_tushare, call_tushare_paged

from .connection import TushareConnection

_DOMAIN = "block_trade"
_SOURCE = "tushare"

_BLOCK_TRADE_PAGE_SIZE = 1000
_BLOCK_TRADE_MAX_PAGES = 100
_BLOCK_TRADE_MAX_ROWS = _BLOCK_TRADE_PAGE_SIZE * _BLOCK_TRADE_MAX_PAGES

_DATE_COMPACT_RE = re.compile(r"^\d{8}$")
_DATE_DASH_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TS_CODE_RE = re.compile(r"^(\d{6})(?:\.(SH|SZ|BJ))?$")


def _normalize_date(value, field: str) -> Optional[str]:
    """规范化日期为 YYYYMMDD；空值视为未指定，格式或日历非法抛 DataFormatError。"""
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y%m%d")
    raw = str(value).strip()
    if not raw:
        return None
    try:
        if _DATE_COMPACT_RE.fullmatch(raw):
            parsed = datetime.strptime(raw, "%Y%m%d").date()
        elif _DATE_DASH_RE.fullmatch(raw):
            parsed = datetime.strptime(raw, "%Y-%m-%d").date()
        else:
            raise ValueError
    except ValueError:
        raise DataFormatError(_SOURCE, _DOMAIN, f"{field} 日期格式非法: {value!r}")
    return parsed.strftime("%Y%m%d")


def _normalize_ts_code(value) -> Optional[str]:
    """校验并规范化证券代码（6 位数字，可选 .SH/.SZ/.BJ 后缀）。"""
    if value is None:
        return None
    raw = str(value).strip().upper()
    if not raw:
        return None
    matched = _TS_CODE_RE.fullmatch(raw)
    if not matched:
        raise DataFormatError(_SOURCE, _DOMAIN, f"ts_code 证券代码非法: {value!r}")
    code, suffix = matched.group(1), matched.group(2)
    return f"{code}.{suffix}" if suffix else code


def _validate_frame(df, context: str) -> pd.DataFrame:
    """None 视为接口不可用；非 DataFrame 或缺 ts_code 抛 DataFormatError。"""
    if df is None:
        raise DataSourceUnavailableError(_SOURCE, _DOMAIN, f"block_trade 接口不可用: {context}")
    if not isinstance(df, pd.DataFrame):
        raise DataFormatError(_SOURCE, _DOMAIN, f"block_trade 返回非 DataFrame: {context}")
    if "ts_code" not in df.columns:
        raise DataFormatError(_SOURCE, _DOMAIN, f"block_trade 缺少必要列 ts_code: {context}")
    return df


def _ensure_complete(df: pd.DataFrame, context: str) -> pd.DataFrame:
    """达到分页上限行数时无法区分取完与截断，按不完整报 DataFormatError。"""
    if len(df) >= _BLOCK_TRADE_MAX_ROWS:
        raise DataFormatError(
            _SOURCE,
            _DOMAIN,
            f"block_trade 分页达到上限 {_BLOCK_TRADE_MAX_ROWS} 行，结果可能不完整: {context}",
        )
    return df


async def _fetch_paged(conn: TushareConnection, context: str, params: dict) -> pd.DataFrame:
    """经公共分页取数；None 视为接口不可用，达到页数上限按不完整报错。"""
    df = await call_tushare_paged(
        conn,
        "block_trade",
        _SOURCE,
        _DOMAIN,
        context,
        page_size=_BLOCK_TRADE_PAGE_SIZE,
        max_pages=_BLOCK_TRADE_MAX_PAGES,
        **params,
    )
    return _ensure_complete(_validate_frame(df, context), context)


async def fetch_block_trade(
    conn: TushareConnection,
    ts_code: str = None,
    trade_date: str = None,
    start_date: str = None,
    end_date: str = None,
    limit: int = 500,
) -> Optional[pd.DataFrame]:
    """获取大宗交易数据：带日期查询分页，全参数缺省保留 limit 兼容入口。"""
    ts_code = _normalize_ts_code(ts_code)
    trade_date = _normalize_date(trade_date, "trade_date")
    start_date = _normalize_date(start_date, "start_date")
    end_date = _normalize_date(end_date, "end_date")
    if start_date and end_date and end_date < start_date:
        raise DataFormatError(_SOURCE, _DOMAIN, f"end_date {end_date} 早于 start_date {start_date}")

    kwargs = {}
    if ts_code:
        kwargs["ts_code"] = ts_code
    if trade_date:
        kwargs["trade_date"] = trade_date
    if start_date:
        kwargs["start_date"] = start_date
    if end_date:
        kwargs["end_date"] = end_date

    context = (
        f"ts_code={ts_code}"
        if ts_code
        else f"trade_date={trade_date or (start_date, end_date)}"
    )
    has_date = bool(trade_date or start_date or end_date)
    if not ts_code:
        if not has_date:
            # 三无参数兼容入口：保持单个 limit 参数语义，不退化成重复 limit 分页
            kwargs["limit"] = limit
            df = await call_tushare(conn, "block_trade", _SOURCE, _DOMAIN, context, **kwargs)
            return _validate_frame(df, context)
        return await _fetch_paged(conn, context, kwargs)
    if has_date:
        return await _fetch_paged(conn, context, kwargs)
    df = await call_tushare(conn, "block_trade", _SOURCE, _DOMAIN, context, **kwargs)
    return _validate_frame(df, context)
