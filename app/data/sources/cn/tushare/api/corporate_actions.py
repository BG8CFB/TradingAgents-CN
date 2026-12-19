"""Tushare A 股已实施公司行动 API（dividend，doc_id=103）。

单次上限 2000 行：单股按 ts_code 一次拉取历史后按除权日闭区间截取；
全市场（symbol 为 None / __all__）按 ex_date 逐日请求。仅请求实施记录
（div_proc='实施'），并在本地复核除权日区间与上海当日可见性；触及 2000 行
上限时无法判断是否截断，按字段异常报错而不是静默视为完整。
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Optional

import pandas as pd

from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceUnavailableError,
    EmptyResultError,
)
from app.data.sources.cn.corporate_actions import (
    coerce_date,
    configured_initial_days,
    is_missing,
    resolve_anchor,
    resolve_window,
    shanghai_today,
)
from app.data.sources.tushare_common.caller import call_tushare

from .connection import TushareConnection

logger = logging.getLogger(__name__)

_SOURCE = "tushare"
_DOMAIN = "corporate_actions"
_METHOD = "dividend"
_DIV_PROC_IMPLEMENTED = "实施"
_MAX_ROWS = 2000
_REQUIRED_RAW_COLUMNS = ("ts_code", "div_proc", "ex_date", "imp_ann_date")
_RAW_COLUMNS = (
    "ts_code",
    "end_date",
    "ann_date",
    "div_proc",
    "stk_div",
    "stk_bo_rate",
    "stk_co_rate",
    "cash_div",
    "cash_div_tax",
    "record_date",
    "ex_date",
    "pay_date",
    "div_listdate",
    "imp_ann_date",
)


def _format_error(message: str) -> DataFormatError:
    return DataFormatError(_SOURCE, _DOMAIN, message)


def _empty_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=list(_RAW_COLUMNS))


def _validate_dividend_frame(df, context: str) -> pd.DataFrame:
    """校验原始返回：None=接口不可用；非 DataFrame/缺列/触顶=数据异常。"""
    if df is None:
        raise DataSourceUnavailableError(
            _SOURCE, _DOMAIN, f"dividend 接口不可用: {context}"
        )
    if not isinstance(df, pd.DataFrame):
        raise _format_error(f"dividend 返回非 DataFrame: {context}")
    if df.empty:
        return df
    missing = [column for column in _REQUIRED_RAW_COLUMNS if column not in df.columns]
    if missing:
        raise _format_error(f"dividend 缺少必要列 {missing}: {context}")
    if len(df) >= _MAX_ROWS:
        raise _format_error(
            f"dividend 达到单次上限 {_MAX_ROWS} 行，结果可能不完整: {context}"
        )
    return df


def _filter_implemented_rows(
    df: pd.DataFrame,
    *,
    start: Optional[date],
    end: date,
    anchor: date,
    context: str,
) -> pd.DataFrame:
    """只保留已实施、除权日在闭区间内且除权日与实施公告日均不晚于截止日的行。"""
    if df.empty:
        return df.copy()
    selected: list[int] = []
    for position in range(len(df)):
        row = df.iloc[position]
        div_proc = row.get("div_proc")
        if is_missing(div_proc) or str(div_proc).strip() != _DIV_PROC_IMPLEMENTED:
            continue
        row_context = f"{context} row={position}"
        ex_date = coerce_date(
            row.get("ex_date"), f"{row_context} ex_date", source=_SOURCE
        )
        if ex_date is None:
            raise _format_error(f"{row_context}: div_proc=实施 缺少 ex_date")
        if ex_date > anchor or ex_date > end:
            continue
        if start is not None and ex_date < start:
            continue
        announce_date = coerce_date(
            row.get("imp_ann_date"),
            f"{row_context} imp_ann_date",
            source=_SOURCE,
        )
        if announce_date is None:
            raise _format_error(
                f"{row_context}: div_proc=实施 缺少 imp_ann_date"
            )
        if announce_date > anchor:
            continue
        selected.append(position)
    if not selected:
        return df.iloc[0:0].copy()
    return df.iloc[selected].reset_index(drop=True)


async def _fetch_single(
    conn: TushareConnection,
    ts_code: str,
    *,
    start: Optional[date],
    end: date,
    anchor: date,
) -> pd.DataFrame:
    context = f"ts_code={ts_code}"
    try:
        df = await call_tushare(
            conn,
            _METHOD,
            _SOURCE,
            _DOMAIN,
            context,
            ts_code=ts_code,
            div_proc=_DIV_PROC_IMPLEMENTED,
        )
    except EmptyResultError:
        return _empty_frame()
    validated = _validate_dividend_frame(df, context)
    if validated.empty:
        return _empty_frame()
    return _filter_implemented_rows(
        validated, start=start, end=end, anchor=anchor, context=context
    )


async def _fetch_batch(
    conn: TushareConnection,
    *,
    start: date,
    end: date,
    anchor: date,
    request_runner=None,
) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    current = start
    while current <= end:
        day_str = current.strftime("%Y%m%d")
        context = f"ex_date={day_str}"
        try:
            if request_runner is None:
                df = await call_tushare(
                    conn,
                    _METHOD,
                    _SOURCE,
                    _DOMAIN,
                    context,
                    ex_date=day_str,
                    div_proc=_DIV_PROC_IMPLEMENTED,
                )
            else:
                df = await request_runner(
                    call_tushare,
                    conn,
                    _METHOD,
                    _SOURCE,
                    _DOMAIN,
                    context,
                    ex_date=day_str,
                    div_proc=_DIV_PROC_IMPLEMENTED,
                )
        except EmptyResultError:
            logger.debug("tushare corporate_actions 无记录: %s", context)
            current += timedelta(days=1)
            continue
        validated = _validate_dividend_frame(df, context)
        if not validated.empty:
            filtered = _filter_implemented_rows(
                validated, start=start, end=end, anchor=anchor, context=context
            )
            if not filtered.empty:
                frames.append(filtered)
        current += timedelta(days=1)
    if not frames:
        return _empty_frame()
    combined = pd.concat(frames, ignore_index=True)
    logger.info("tushare corporate_actions 批量 %s..%s: %d 条", start, end, len(combined))
    return combined


async def fetch_corporate_actions(
    conn: TushareConnection,
    symbol: str = None,
    start_date: str = None,
    end_date: str = None,
    *,
    as_of: str = None,
    request_runner=None,
) -> pd.DataFrame:
    """获取已实施除权除息记录（原始 Tushare DataFrame，保留 ts_code）。

    symbol 为 None / "__all__" 时按 ex_date 逐日拉全市场，每次按日请求交给
    可选的 request_runner 单独重试；否则按 ts_code 一次拉历史后本地截取
    ex_date 闭区间，不使用 runner。返回空 DataFrame 表示区间内无事件；
    接口缺失、网络异常、字段异常与触及 2000 行上限均抛对应数据错误。
    """
    today = shanghai_today()
    anchor = resolve_anchor(as_of, today=today, source=_SOURCE)
    is_batch, start, end = resolve_window(
        symbol,
        start_date,
        end_date,
        anchor=anchor,
        initial_days=configured_initial_days(),
        source=_SOURCE,
    )
    if start is not None and start > end:
        return _empty_frame()
    if is_batch:
        return await _fetch_batch(
            conn,
            start=start,
            end=end,
            anchor=anchor,
            request_runner=request_runner,
        )
    return await _fetch_single(
        conn, str(symbol).strip(), start=start, end=end, anchor=anchor
    )
