"""AKShare 龙虎榜 API"""
import asyncio
import logging
import re
from datetime import date, datetime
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
from app.data.sources.base.mappers import is_empty_result, map_http_status_to_error, map_network_exception
from app.data.sources.cn.akshare.api.compat import AkshareInterfaceError, call_akshare

logger = logging.getLogger(__name__)

_DOMAIN = "dragon_tiger"
_INDEX_PAGE_SIZE = 1000
_CN_CODE = re.compile(r"(?:(?:SH|SZ|BJ)[0-9]{6}|[0-9]{6}(?:\.(?:SH|SZ|BJ))?)", re.I)


def _stock_code(value: Any) -> str:
    text = str(value).strip()
    if not _CN_CODE.fullmatch(text):
        raise DataFormatError("akshare", _DOMAIN, "龙虎榜股票代码无效")
    return normalize_symbol(text, "CN")


def _day(value: Any) -> str:
    if value is not pd.NaT:
        try:
            if isinstance(value, date):
                return value.strftime("%Y-%m-%d")
            text = str(value).strip()
            if re.fullmatch(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
                return datetime.strptime(text.replace("-", ""), "%Y%m%d").date().isoformat()
        except ValueError:
            pass
    raise DataFormatError("akshare", _DOMAIN, "龙虎榜日期无效")


def normalize_dragon_tiger_request(
    symbol: Any, start_date: Any, end_date: Any,
) -> tuple[str | None, str | None, str | None]:
    """校验股票和闭区间，返回六位代码与 ISO 日期，整市请求的代码为空。"""
    code = None if symbol is None or str(symbol).strip() in ("", "__all__") else _stock_code(symbol)
    start = _day(start_date) if start_date is not None and str(start_date).strip() else None
    end = _day(end_date) if end_date is not None and str(end_date).strip() else None
    if start and end and start > end:
        raise DataFormatError("akshare", _DOMAIN, "龙虎榜起始日不能晚于结束日")
    return code, start, end


def select_index_dates(
    frame: Any, symbol: str, start: str, end: str,
) -> tuple[bool, list[str]]:
    """验证日期索引覆盖后才允许据此缩小明细请求，不完整时返回 False 回退查明细。"""
    if not isinstance(frame, pd.DataFrame) or frame.empty or not frame.columns.is_unique:
        return False, []
    try:
        if set(frame["股票代码"].map(_stock_code)) != {_stock_code(symbol)}:
            return False, []
        days = set(frame["交易日"].map(_day))
    except (KeyError, DataFormatError):
        return False, []
    if len(frame) >= _INDEX_PAGE_SIZE and min(days) > start:
        return False, []
    return True, sorted(day for day in days if start <= day <= end)


def filter_detail_rows(
    frame: pd.DataFrame, symbol: str, start: str | None, end: str | None,
    *, expected_days: list[str] | None = None,
) -> pd.DataFrame:
    """仅保留目标股票的区间明细。缺少身份、日期或索引命中不一致均视为格式错误。"""
    if not isinstance(frame, pd.DataFrame) or not frame.columns.is_unique:
        raise DataFormatError("akshare", _DOMAIN, "龙虎榜明细格式异常")
    if frame.empty and not expected_days:
        return frame
    try:
        codes = frame["代码"].map(_stock_code)
        days = frame["上榜日"].map(_day)
    except KeyError as exc:
        raise DataFormatError("akshare", _DOMAIN, "龙虎榜明细缺少代码或上榜日") from exc
    selected = codes == _stock_code(symbol)
    if start:
        selected &= days >= start
    if end:
        selected &= days <= end
    if expected_days is not None and set(days[selected]) != set(expected_days):
        raise DataFormatError("akshare", _DOMAIN, "上榜日期索引与明细不一致")
    return frame.loc[selected].reset_index(drop=True)


def classify_fetch_error(exc: Exception, context: str) -> DataSourceError:
    """保留既有源异常，按状态或异常类型分类，不透传可能含参数的请求正文。"""
    if isinstance(exc, DataSourceError):
        return exc
    status = getattr(getattr(exc, "response", None), "status_code", None) or getattr(exc, "code", None)
    if isinstance(status, int):
        # HTTP 404 不能证明没有上榜。
        if status == 404:
            return DataSourceUnavailableError("akshare", _DOMAIN, context)
        return map_http_status_to_error(status, "akshare", _DOMAIN, context)
    if isinstance(exc, (ConnectionError, TimeoutError, requests.ConnectionError, requests.Timeout)):
        return map_network_exception(exc, "akshare", _DOMAIN, context)
    message = str(exc).lower()
    if any(key in message for key in ("too many requests", "http 429", "限流", "访问频繁")):
        return RateLimitedError("akshare", _DOMAIN, context)
    if any(key in message for key in ("unauthorized", "forbidden", "认证失败", "无权限")):
        return TokenInvalidError("akshare", _DOMAIN, context)
    if isinstance(exc, (KeyError, IndexError, AttributeError, ValueError, TypeError, AkshareInterfaceError)):
        return DataFormatError("akshare", _DOMAIN, context)
    return DataSourceUnavailableError("akshare", _DOMAIN, context)


def _fetch(api: str, **params: str) -> pd.DataFrame:
    from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

    wait_rate_limit()
    try:
        return call_akshare(api, **params)
    except DataSourceError:
        raise
    except Exception as exc:
        raise classify_fetch_error(exc, f"龙虎榜 {api} 调用失败") from exc


async def fetch_dragon_tiger(
    start_date: str = "", end_date: str = "", symbol: str | None = None,
) -> pd.DataFrame:
    """分批次或单股读取上榜明细。业务空抛 EmptyResultError，格式及源故障由路由回退。"""
    code, start, end = normalize_dragon_tiger_request(symbol, start_date, end_date)
    expected = None
    if code and start and end:
        try:
            index = await asyncio.to_thread(_fetch, "stock_lhb_stock_detail_date_em", symbol=code)
        except (DataFormatError, EmptyResultError):
            # 日期索引只是优化，缺失、改版时仍有全榜明细可以核对。
            logger.debug("上榜日期索引不可用，改查原区间明细 %s", code)
        else:
            covered, days = select_index_dates(index, code, start, end)
            if covered:
                if not days:
                    raise EmptyResultError("akshare", _DOMAIN, f"{code} 在 {start} 至 {end} 无上榜日期")
                expected = days
                start, end = days[0], days[-1]

    params = {}
    if start:
        params["start_date"] = start.replace("-", "")
    if end:
        params["end_date"] = end.replace("-", "")
    frame = await asyncio.to_thread(_fetch, "stock_lhb_detail_em", **params)
    if code:
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            raise DataFormatError("akshare", _DOMAIN, "全榜明细为空，无法核对单股")
        frame = filter_detail_rows(frame, code, start, end, expected_days=expected)
    if is_empty_result(frame):
        raise EmptyResultError("akshare", _DOMAIN, f"{code or '全市场'} 在 {start} 至 {end} 无龙虎榜记录")
    return frame
