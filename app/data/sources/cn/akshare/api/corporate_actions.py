"""AKShare A 股已实施公司行动，按代码与除权日核对。

全市场摘要仅用于发现候选。优先保留巨潮完整分项，缺日由东财和新浪
两份个股明细交叉核对。任一候选明细失败时保留原同步水位。
返回附 symbol 的巨潮兼容列，按除权日和实施公告日双截止。

"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, timedelta
from typing import Optional

import pandas as pd

from app.data.core.symbols import normalize_symbol
from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceError,
    DataSourceUnavailableError,
    EmptyResultError,
    NetworkError,
)
from app.data.sources.cn.akshare.api.action_confirm import confirmed_action_rows
from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit
from app.data.sources.cn.akshare.api.compat import AkshareInterfaceError, call_akshare
from app.data.sources.cn.corporate_actions import (
    coerce_date,
    configured_initial_days,
    configured_positive_int,
    is_missing,
    resolve_anchor,
    resolve_window,
    shanghai_today,
)

logger = logging.getLogger(__name__)

_SOURCE = "akshare"
_DOMAIN = "corporate_actions"
_DEFAULT_CANDIDATE_QUARTERS = 4
_EPOCH = date(1970, 1, 1)
_CANDIDATE_IMPLEMENTED = "实施分配"
_CNINFO_REQUIRED_COLUMNS = ("除权日", "实施方案公告日期")
_CANDIDATE_REQUIRED_COLUMNS = ("代码", "除权除息日", "方案进度")


def _format_error(message: str) -> DataFormatError:
    return DataFormatError(_SOURCE, _DOMAIN, message)


def _normalize_cn_symbol(value, *, context: str) -> str:
    if is_missing(value):
        raise _format_error(f"{context}: 缺少股票代码")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    symbol = normalize_symbol(str(value).strip(), "CN")
    if len(symbol) != 6 or not symbol.isdigit():
        raise _format_error(f"{context}: 股票代码非法 {value!r}")
    return symbol


def _configured_candidate_quarters() -> int:
    return configured_positive_int("candidate_quarters", _DEFAULT_CANDIDATE_QUARTERS)


def _quarter_end(year: int, quarter: int) -> date:
    month = quarter * 3
    return date(year, month, 31 if month in (3, 12) else 30)


def _quarter_of(day: date) -> int:
    return (day.month - 1) // 3 + 1


def _prev_quarter_end(day: date) -> date:
    quarter = _quarter_of(day)
    if quarter == 1:
        return _quarter_end(day.year - 1, 4)
    return _quarter_end(day.year, quarter - 1)


def _next_quarter_end(day: date) -> date:
    quarter = _quarter_of(day)
    if quarter == 4:
        return _quarter_end(day.year + 1, 1)
    return _quarter_end(day.year, quarter + 1)


def _latest_quarter_end_on_or_before(day: date) -> date:
    candidate = _quarter_end(day.year, _quarter_of(day))
    return candidate if candidate <= day else _prev_quarter_end(candidate)


def _first_quarter_end_on_or_after(day: date) -> date:
    candidate = _quarter_end(day.year, _quarter_of(day))
    return candidate if candidate >= day else _next_quarter_end(candidate)


def _candidate_report_periods(
    start: date, end: date, *, anchor: date, quarters: int = 4
) -> list[date]:
    """返回需获取全市场候选的季末报告期（升序去重）。

    包含请求区间 [start, end] 内已结束的季末，以及起点前最近 quarters 个
    已结束季末；「已结束」以 anchor（上海当日或 as_of）封顶。
    """
    count = quarters if isinstance(quarters, int) and quarters > 0 else _DEFAULT_CANDIDATE_QUARTERS
    effective_end = min(end, anchor)
    selected: set[date] = set()
    if start <= effective_end:
        current = _first_quarter_end_on_or_after(start)
        while current <= effective_end:
            selected.add(current)
            current = _next_quarter_end(current)
    upper = min(start - timedelta(days=1), anchor)
    if upper >= _EPOCH:
        previous = _latest_quarter_end_on_or_before(upper)
        for _ in range(count):
            if previous < _EPOCH:
                break
            selected.add(previous)
            if previous.year <= 1970 and _quarter_of(previous) == 1:
                break
            previous = _prev_quarter_end(previous)
    return sorted(selected)


def _candidate_days(
    df: pd.DataFrame,
    *,
    start: date | None,
    end: date,
    anchor: date,
    context: str,
    symbol: str | None = None,
) -> dict[str, set[date]]:
    """保留窗口内每只股票的全部实施日，避免同股不同日只补一笔。"""
    if df.empty:
        return {}
    required = _CANDIDATE_REQUIRED_COLUMNS if symbol is None else ("除权除息日", "方案进度")
    missing = [column for column in required if column not in df.columns]
    if missing:
        raise _format_error(f"{context} 缺少必要列 {missing}")
    candidates: dict[str, set[date]] = {}
    for position in range(len(df)):
        row = df.iloc[position]
        progress = row.get("方案进度")
        if is_missing(progress) or str(progress).strip() != _CANDIDATE_IMPLEMENTED:
            continue
        row_context = f"{context} row={position}"
        ex_date = coerce_date(
            row.get("除权除息日"),
            f"{row_context} 除权除息日",
            source=_SOURCE,
        )
        if ex_date is None:
            continue
        if (start is not None and ex_date < start) or ex_date > min(end, anchor):
            continue
        code = symbol or _normalize_cn_symbol(row.get("代码"), context=f"{row_context} 代码")
        candidates.setdefault(code, set()).add(ex_date)
    return candidates


def _filter_cninfo_rows(
    df: Optional[pd.DataFrame],
    *,
    symbol: str,
    start: Optional[date],
    end: date,
    anchor: date,
    context: str,
) -> pd.DataFrame:
    """按除权日窗口与可见性过滤巨潮实施明细，并在返回帧首列附 symbol。"""
    if df is None:
        return pd.DataFrame()
    if df.empty:
        return df.iloc[0:0].copy()
    missing = [column for column in _CNINFO_REQUIRED_COLUMNS if column not in df.columns]
    if missing:
        raise _format_error(f"stock_dividend_cninfo 缺少必要列 {missing}: {context}")
    selected: list[int] = []
    for position in range(len(df)):
        row = df.iloc[position]
        row_context = f"{context} row={position}"
        ex_date = coerce_date(
            row.get("除权日"), f"{row_context} 除权日", source=_SOURCE
        )
        if ex_date is None:
            continue
        if start is not None and ex_date < start:
            continue
        if ex_date > end or ex_date > anchor:
            continue
        announce_date = coerce_date(
            row.get("实施方案公告日期"),
            f"{row_context} 实施方案公告日期",
            source=_SOURCE,
        )
        if announce_date is None:
            raise _format_error(
                f"{row_context}: 除权日 {ex_date.isoformat()} 缺少实施方案公告日期，不得推断"
            )
        if announce_date > anchor:
            continue
        selected.append(position)
    if not selected:
        return df.iloc[0:0].copy()
    out = df.iloc[selected].reset_index(drop=True).copy()
    if "symbol" in out.columns:
        out["symbol"] = symbol
    else:
        out.insert(0, "symbol", symbol)
    return out


async def _call_source(logical_name: str, *, context: str, **kwargs) -> pd.DataFrame:
    """经兼容解析、线程与限频调用 AKShare 接口，统一映射错误类型。"""
    def _fetch():
        wait_rate_limit()
        return call_akshare(logical_name, **kwargs)

    try:
        df = await asyncio.to_thread(_fetch)
    except DataSourceError:
        raise
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        raise NetworkError(
            _SOURCE, _DOMAIN, f"{logical_name} 网络异常（{context}）: {exc}"
        ) from exc
    except AkshareInterfaceError as exc:
        raise DataSourceUnavailableError(
            _SOURCE, _DOMAIN, f"{logical_name} 接口不可用（{context}）: {exc}"
        ) from exc
    except Exception as exc:
        raise DataSourceUnavailableError(
            _SOURCE,
            _DOMAIN,
            f"{logical_name} 调用失败（{context}）: {type(exc).__name__}: {exc}",
        ) from exc
    if df is None:
        raise DataSourceUnavailableError(
            _SOURCE, _DOMAIN, f"{logical_name} 返回 None（{context}）"
        )
    if not isinstance(df, pd.DataFrame):
        raise _format_error(
            f"{logical_name} 返回非 DataFrame（{context}）: {type(df).__name__}"
        )
    return df


async def _call_with_retry(
    request_runner,
    logical_name: str,
    *,
    context: str,
    **kwargs,
) -> pd.DataFrame:
    """批量路径按单个请求应用重试；未传 runner 时保持直接调用。"""
    if request_runner is None:
        return await _call_source(logical_name, context=context, **kwargs)
    return await request_runner(_call_source, logical_name, context=context, **kwargs)


async def _fetch_single(
    symbol,
    *,
    start: Optional[date],
    end: date,
    anchor: date,
    expected: set[date] | None = None,
    request_runner=None,
) -> pd.DataFrame:
    target = _normalize_cn_symbol(symbol, context="symbol")
    context = f"symbol={target}"
    raw = await _call_with_retry(
        request_runner,
        "stock_dividend_cninfo",
        context=context,
        symbol=target,
    )
    filtered = _filter_cninfo_rows(
        raw, symbol=target, start=start, end=end, anchor=anchor, context=context
    )
    east = None
    if expected is None:
        # 按股只查个股接口。全市场路径已有候选，正常覆盖时不再逐股请求东财。
        east = await _call_with_retry(
            request_runner,
            "stock_fhps_detail_em",
            context=context,
            symbol=target,
        )
        expected = _candidate_days(
            east, start=start, end=end, anchor=anchor, context=context, symbol=target
        ).get(target, set())
    # 巨潮已列出但实施公告晚于历史截止的日期也不能改用别的来源提早放出。
    covered = {coerce_date(v, "除权日", source=_SOURCE) for v in raw.get("除权日", ())}
    missing = expected - covered
    if missing:
        if east is None:
            east = await _call_with_retry(
                request_runner,
                "stock_fhps_detail_em",
                context=context,
                symbol=target,
            )
        sina = await _call_with_retry(
            request_runner,
            "stock_history_dividend_detail",
            context=context,
            symbol=target,
            indicator="分红",
        )
        supplement = confirmed_action_rows(target, missing, east, sina, anchor=anchor)
        return supplement if filtered.empty else pd.concat([filtered, supplement], ignore_index=True)
    if filtered.empty:
        raise EmptyResultError(
            _SOURCE, _DOMAIN, f"无窗口内已实施记录（{context}, window={start or 'ALL'}..{end}）"
        )
    return filtered


async def _fetch_batch(
    *,
    start: date,
    end: date,
    anchor: date,
    candidate_quarters: int,
    request_runner=None,
) -> pd.DataFrame:
    periods = _candidate_report_periods(
        start, end, anchor=anchor, quarters=candidate_quarters
    )
    candidates: dict[str, set[date]] = {}
    for period in periods:
        period_arg = period.strftime("%Y%m%d")
        context = f"stock_fhps_em date={period_arg}"
        candidate_df = await _call_with_retry(
            request_runner,
            "stock_fhps_em",
            context=context,
            date=period_arg,
        )
        dates = _candidate_days(
            candidate_df, start=start, end=end, anchor=anchor, context=context
        )
        for code, days in dates.items():
            candidates.setdefault(code, set()).update(days)
    if not candidates:
        raise EmptyResultError(
            _SOURCE,
            _DOMAIN,
            f"stock_fhps_em 窗口内无实施分配候选（window={start}..{end}, "
            f"quarters={[p.isoformat() for p in periods]}）",
        )
    frames: list[pd.DataFrame] = []
    for code, days in sorted(candidates.items()):
        try:
            detail = await _fetch_single(
                code,
                start=start,
                end=end,
                anchor=anchor,
                expected=days,
                request_runner=request_runner,
            )
        except EmptyResultError as exc:
            raise _format_error(f"候选 {code} 无可核对的已实施明细") from exc
        frames.append(detail)
    combined = pd.concat(frames, ignore_index=True)
    logger.info(
        "akshare corporate_actions 批量 %s..%s: 候选 %d 只, 明细 %d 条",
        start,
        end,
        len(candidates),
        len(combined),
    )
    return combined


async def fetch_corporate_actions(
    symbol: str = None,
    start_date: str = None,
    end_date: str = None,
    *,
    as_of: str = None,
    request_runner=None,
) -> pd.DataFrame:
    """获取 A 股已实施公司行动（兼容巨潮字段，附 symbol 列）。

    symbol 为空或 __all__ 时先按季度发现候选，否则仅查询个股明细。
    缺口日须由两份明细核对后补入。批量路径将每次源调用交给可选的
    request_runner 单独重试；单股路径不使用。返回帧已过滤到除权日闭区间
    且除权日、实施公告日均不晚于可见性截止日；无事件抛 EmptyResultError，
    接口缺失、网络错误与字段异常抛各自对应的数据源错误。
    """
    today = shanghai_today()
    anchor = resolve_anchor(as_of, today=today, source=_SOURCE)
    initial_days = configured_initial_days()
    candidate_quarters = _configured_candidate_quarters()
    is_batch, start, end = resolve_window(
        symbol,
        start_date,
        end_date,
        anchor=anchor,
        initial_days=initial_days,
        source=_SOURCE,
    )
    if start is not None and start > end:
        raise EmptyResultError(
            _SOURCE,
            _DOMAIN,
            f"请求窗口无有效日期（window={start}..{end}）",
        )
    if is_batch:
        return await _fetch_batch(
            start=start,
            end=end,
            anchor=anchor,
            candidate_quarters=candidate_quarters,
            request_runner=request_runner,
        )
    return await _fetch_single(symbol, start=start, end=end, anchor=anchor)
