"""AKShare 大宗交易 API"""
import asyncio
import logging
import re
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd
import requests

from app.data.core.symbols import normalize_symbol
from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceError,
    DataSourceUnavailableError,
    EmptyResultError,
    RateLimitedError,
    TokenInvalidError,
)
from app.data.sources.base.mappers import (
    is_empty_result,
    map_http_status_to_error,
    map_network_exception,
)
from app.data.sources.cn.akshare.api.compat import AkshareInterfaceError, call_akshare

logger = logging.getLogger(__name__)

_DOMAIN = "block_trade"
# 东财 stock_dzjy_mrmx 单次只拉 pageSize=5000 的第一页，满页时必须拆分区间
_PAGE_SIZE = 5000
_CN_CODE = re.compile(r"(?:(?:SH|SZ|BJ)[0-9]{6}|[0-9]{6}(?:\.(?:SH|SZ|BJ))?)", re.I)
_DATE_TEXT = re.compile(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}")
_REQUIRED_COLUMNS = (
    "证券代码",
    "证券简称",
    "交易日期",
    "成交价",
    "成交量",
    "成交额",
    "买方营业部",
    "卖方营业部",
)


def _stock_code(value: Any) -> str:
    text = str(value).strip()
    if not _CN_CODE.fullmatch(text):
        raise DataFormatError("akshare", _DOMAIN, "大宗交易股票代码无效")
    return normalize_symbol(text, "CN")


def _day(value: Any) -> str:
    if value is not None and not pd.isna(value):
        try:
            if isinstance(value, date):
                return value.strftime("%Y-%m-%d")
            text = str(value).strip()
            if _DATE_TEXT.fullmatch(text):
                return datetime.strptime(text.replace("-", ""), "%Y%m%d").date().isoformat()
        except (TypeError, ValueError):
            pass
    raise DataFormatError("akshare", _DOMAIN, "大宗交易日期无效")


def normalize_block_trade_request(
    symbol: Any, start_date: Any, end_date: Any,
) -> tuple[str | None, str, str]:
    """校验代码与必填闭区间，返回六位代码与 ISO 日期；整市请求代码为空。"""
    code = (
        None
        if symbol is None or str(symbol).strip() in ("", "__all__")
        else _stock_code(symbol)
    )
    if start_date is None or str(start_date).strip() == "":
        raise DataFormatError("akshare", _DOMAIN, "大宗交易缺少开始日期")
    if end_date is None or str(end_date).strip() == "":
        raise DataFormatError("akshare", _DOMAIN, "大宗交易缺少结束日期")
    start = _day(start_date)
    end = _day(end_date)
    if start > end:
        raise DataFormatError("akshare", _DOMAIN, "大宗交易起始日不能晚于结束日")
    return code, start, end


def validate_block_trade_frame(frame: Any) -> pd.DataFrame:
    """校验源返回结构：空表合法，非空表必须字段齐全且每行代码、日期有效。"""
    if not isinstance(frame, pd.DataFrame) or not frame.columns.is_unique:
        raise DataFormatError("akshare", _DOMAIN, "大宗交易返回结构异常")
    if frame.empty:
        return frame
    missing = [column for column in _REQUIRED_COLUMNS if column not in frame.columns]
    if missing:
        raise DataFormatError(
            "akshare", _DOMAIN, f"大宗交易缺少字段: {', '.join(missing)}"
        )
    for value in frame["证券代码"]:
        _stock_code(value)
    for value in frame["交易日期"]:
        _day(value)
    return frame


def filter_block_trade_rows(
    frame: pd.DataFrame,
    symbol: Any,
    start: Any,
    end: Any,
) -> pd.DataFrame:
    """按标准代码与闭区间保留行；格式错误抛 DataFormatError，不改动原表。"""
    target = (
        None
        if symbol is None or str(symbol).strip() in ("", "__all__")
        else _stock_code(symbol)
    )
    start_day = _day(start)
    end_day = _day(end)
    if start_day > end_day:
        raise DataFormatError("akshare", _DOMAIN, "大宗交易起始日不能晚于结束日")
    checked = validate_block_trade_frame(frame)
    if checked.empty:
        return checked.reset_index(drop=True)
    codes = checked["证券代码"].map(_stock_code)
    days = checked["交易日期"].map(_day)
    selected = (days >= start_day) & (days <= end_day)
    if target is not None:
        selected &= codes == target
    return checked.loc[selected].reset_index(drop=True)


def full_page_children(start: str, end: str) -> tuple[tuple[str, str], tuple[str, str]]:
    """满页区间按自然日对半拆成两个不重叠子区间；单日仍满视为数据不完整。"""
    start_day = date.fromisoformat(_day(start))
    end_day = date.fromisoformat(_day(end))
    if start_day > end_day:
        raise DataFormatError("akshare", _DOMAIN, "大宗交易起始日不能晚于结束日")
    if start_day == end_day:
        raise DataFormatError(
            "akshare",
            _DOMAIN,
            f"单日 {start_day.isoformat()} 返回满 {_PAGE_SIZE} 条，数据不完整",
        )
    middle = start_day + timedelta(days=(end_day - start_day).days // 2)
    return (
        (start_day.isoformat(), middle.isoformat()),
        ((middle + timedelta(days=1)).isoformat(), end_day.isoformat()),
    )


def classify_fetch_error(exc: Exception, context: str) -> DataSourceError:
    """保留已有源异常，按状态码或异常类型分类，不透传请求参数正文。"""
    if isinstance(exc, DataSourceError):
        return exc
    status = getattr(getattr(exc, "response", None), "status_code", None) or getattr(
        exc, "code", None
    )
    if isinstance(status, int):
        # 404 不能证明该区间没有大宗交易。
        if status == 404:
            return DataSourceUnavailableError("akshare", _DOMAIN, context)
        return map_http_status_to_error(status, "akshare", _DOMAIN, context)
    if isinstance(
        exc, (ConnectionError, TimeoutError, requests.ConnectionError, requests.Timeout)
    ):
        return map_network_exception(exc, "akshare", _DOMAIN, context)
    message = str(exc).lower()
    if any(key in message for key in ("too many requests", "http 429", "限流", "访问频繁")):
        return RateLimitedError("akshare", _DOMAIN, context)
    if any(key in message for key in ("unauthorized", "forbidden", "认证失败", "无权限")):
        return TokenInvalidError("akshare", _DOMAIN, context)
    if isinstance(
        exc,
        (KeyError, IndexError, AttributeError, ValueError, TypeError, AkshareInterfaceError),
    ):
        return DataFormatError("akshare", _DOMAIN, context)
    return DataSourceUnavailableError("akshare", _DOMAIN, context)


def _call_source(start: str, end: str) -> Any:
    from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

    wait_rate_limit()
    return call_akshare(
        "stock_dzjy_mrmx",
        symbol="A股",
        start_date=start.replace("-", ""),
        end_date=end.replace("-", ""),
    )


async def _fetch_segment(start: str, end: str) -> pd.DataFrame:
    try:
        raw = await asyncio.to_thread(_call_source, start, end)
    except Exception as exc:
        if isinstance(exc, DataSourceError):
            raise
        raise classify_fetch_error(
            exc, f"start_date={start}, end_date={end}"
        ) from exc
    return validate_block_trade_frame(raw)


async def _fetch_complete(start: str, end: str) -> pd.DataFrame:
    """取完闭区间；源返回满页时递归拆分，叶段按日期截取，分界不重叠。"""
    frame = await _fetch_segment(start, end)
    if len(frame) < _PAGE_SIZE:
        return filter_block_trade_rows(frame, None, start, end)
    left, right = full_page_children(start, end)
    logger.warning(
        "AKShare 大宗交易 %s 至 %s 返回满页 %s 条，拆分区间 %s~%s / %s~%s",
        start, end, len(frame), left[0], left[1], right[0], right[1],
    )
    left_frame = await _fetch_complete(*left)
    right_frame = await _fetch_complete(*right)
    parts = [part for part in (left_frame, right_frame) if not part.empty]
    if not parts:
        return frame.iloc[0:0]
    return pd.concat(parts, ignore_index=True)


async def fetch_block_trade(
    start_date: str,
    end_date: str,
    symbol: str | None = None,
) -> pd.DataFrame:
    """获取 A 股大宗交易；整市请求保留，单股只返回本股。

    Args:
        start_date: 开始日期 YYYYMMDD 或 YYYY-MM-DD
        end_date: 结束日期（闭区间）
        symbol: 单股代码；None/空/__all__ 表示全市场

    Raises:
        NetworkError / RateLimitedError / TokenInvalidError / DataSourceUnavailableError:
            源请求失败或异常
        DataFormatError: 返回结构异常、参数无效或单日满页无法取全
        EmptyResultError: 格式完整但目标区间无记录
    """
    code, start, end = normalize_block_trade_request(symbol, start_date, end_date)
    rows = await _fetch_complete(start, end)
    if not rows.empty:
        rows = filter_block_trade_rows(rows, code, start, end)
    if is_empty_result(rows):
        logger.warning(
            "AKShare 大宗交易返回空: symbol=%s, start_date=%s, end_date=%s",
            code or "__all__", start, end,
        )
        raise EmptyResultError(
            "akshare",
            _DOMAIN,
            f"{code or '全市场'} 在 {start} 至 {end} 无大宗交易数据",
        )
    logger.debug(
        "AKShare 大宗交易: symbol=%s, %s-%s, %s 条",
        code or "__all__", start, end, len(rows),
    )
    return rows.reset_index(drop=True)
