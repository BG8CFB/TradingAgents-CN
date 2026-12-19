"""AKShare CN 除权日缺口双明细核对纯函数。

东财与新浪明细按缺失除权日逐日核对：单日各唯一、进度已实施、公告日与
登记日相等、每 10 股现金/送股/转增按十进制相等，缺失仅对显式零补零，
送转合计给出时须匹配；任何日期、金额或结构歧义均抛 DataFormatError。
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

import pandas as pd

from app.data.sources.base.exceptions import DataFormatError
from app.data.sources.cn.corporate_actions import coerce_date, is_missing

_SOURCE = "akshare"
_DOMAIN = "corporate_actions"
_DISTRIBUTION = "实施分配（东财与新浪核对）"
_MAX_PER_TEN = Decimal("10000000")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_OUTPUT_COLUMNS = ["symbol", "除权日", "实施方案公告日期", "股权登记日", "分红类型", "报告时间", "派息比例", "送股比例", "转增比例"]
_EAST_COLUMNS = ("方案进度", "报告期", "最新公告日期", "股权登记日", "除权除息日", "现金分红-现金分红比例", "送转股份-送股比例", "送转股份-转股比例")
_SINA_COLUMNS = ("进度", "公告日期", "除权除息日", "股权登记日", "派息", "送股", "转增")


def _error(message: str) -> DataFormatError:
    return DataFormatError(_SOURCE, _DOMAIN, message)


def _day(value: Any, label: str) -> date:
    if isinstance(value, (datetime, date)):
        return value.date() if isinstance(value, datetime) else value
    raise _error(f"{label} 必须为日期: {value!r}")


def _row_date(value: Any, field: str, context: str) -> date:
    """date/datetime/Timestamp 或真实 ISO YYYY-MM-DD；缺失或非法报错。"""
    if is_missing(value):
        raise _error(f"{context}: 缺少 {field}")
    if isinstance(value, (datetime, date)):
        return _day(value, field)
    text = str(value).strip()
    if not _ISO_DATE_RE.fullmatch(text):
        raise _error(f"{context}: {field} 日期格式非法 {value!r}")
    day = coerce_date(text, field, source=_SOURCE)
    if day is None:
        raise _error(f"{context}: {field} 日期非法 {value!r}")
    return day


def _money(value: Any, field: str, context: str) -> Optional[Decimal]:
    """每 10 股口径的非负有限 Decimal；缺失返回 None。"""
    if is_missing(value):
        return None
    if isinstance(value, bool):
        raise _error(f"{context}: {field} 必须为数值，实际 {value!r}")
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise _error(f"{context}: {field} 无法解析 {value!r}") from exc
    if not amount.is_finite() or amount < 0 or amount > _MAX_PER_TEN:
        raise _error(f"{context}: {field} 须非负有限且不超保护上限，实际 {value!r}")
    return amount


def _reconcile(
    east_value: Optional[Decimal], sina_value: Optional[Decimal], field: str, context: str
) -> Decimal:
    """两源十进制核对；缺失项仅在对方为显式零时视作零。"""
    if east_value is None and sina_value is None:
        raise _error(f"{context}: {field} 两源均缺失，无法核对")
    if east_value is None or sina_value is None:
        side, present = ("东财", sina_value) if east_value is None else ("新浪", east_value)
        if present == 0:
            return Decimal("0")
        raise _error(f"{context}: {field} {side}缺失而对方为 {present}，非显式零不得视作零")
    if east_value != sina_value:
        raise _error(f"{context}: {field} 两源不一致 东财={east_value} 新浪={sina_value}")
    return east_value


def _index_by_ex_date(df: pd.DataFrame, source: str) -> dict[date, list[tuple[int, Any]]]:
    """按除权日归组行；缺失除权日的非目标行跳过，非法日期报错。"""
    index: dict[date, list[tuple[int, Any]]] = {}
    for position, (_, row) in enumerate(df.iterrows()):
        raw = row.get("除权除息日")
        if not is_missing(raw):
            day = _row_date(raw, "除权除息日", f"{source} row={position}")
            index.setdefault(day, []).append((position, row))
    return index


def _one_row(index: dict, day: date, source: str, context: str) -> tuple[int, Any]:
    matches = index.get(day, [])
    if not matches:
        raise _error(f"{context}: {source}明细漏日（无匹配除权日记录，可能日期缺失）")
    if len(matches) > 1:
        raise _error(f"{context}: {source}明细同日不唯一（{len(matches)} 条），拒绝冲突")
    return matches[0]


def _require_progress(value: Any, expected: str, source: str, field: str, context: str) -> None:
    text = "" if is_missing(value) else str(value).strip()
    if text != expected:
        raise _error(f"{context}: {source} {field} 非已实施（期望 {expected!r}，实际 {value!r}）")


def confirmed_action_rows(
    symbol: str, missing_days: set[date], east: pd.DataFrame,
    sina: pd.DataFrame, *, anchor: date,
) -> pd.DataFrame:
    """逐日核对东财与新浪实施明细，返回缺失除权日的巨潮兼容确认行。

    symbol 须为 6 位字符串；日期仅接受 date/datetime/Timestamp 或 ISO
    YYYY-MM-DD；每 10 股比例以 Decimal 输出，由适配器换算为每股。
    """
    if not isinstance(symbol, str) or len(symbol) != 6 or not symbol.isdigit():
        raise _error(f"symbol 非法: {symbol!r}")
    cutoff = _day(anchor, "anchor")
    raw_days = () if missing_days is None else missing_days
    try:
        days = sorted({_day(item, "missing_days") for item in raw_days})
    except TypeError as exc:
        raise _error(f"missing_days 必须为日期集合: {missing_days!r}") from exc
    for day in days:
        if day > cutoff:
            raise _error(f"缺日 {day} 晚于可见截止日 {cutoff}（未来）")
    if not days:
        return pd.DataFrame(columns=_OUTPUT_COLUMNS)
    for frame, columns, name in (
        (east, _EAST_COLUMNS, "东财"),
        (sina, _SINA_COLUMNS, "新浪"),
    ):
        if not isinstance(frame, pd.DataFrame):
            raise _error(f"{name}明细必须为 DataFrame，实际 {type(frame).__name__}")
        absent = [column for column in columns if column not in frame.columns]
        if absent:
            raise _error(f"{name} 明细缺少必要列 {absent}")
    east_index = _index_by_ex_date(east, "东财")
    sina_index = _index_by_ex_date(sina, "新浪")
    rows: list[dict[str, Any]] = []
    for day in days:
        context = f"symbol={symbol} ex_date={day.isoformat()}"
        east_pos, east_row = _one_row(east_index, day, "东财", context)
        sina_pos, sina_row = _one_row(sina_index, day, "新浪", context)
        east_context = f"{context} 东财 row={east_pos}"
        sina_context = f"{context} 新浪 row={sina_pos}"
        _require_progress(east_row.get("方案进度"), "实施分配", "东财", "方案进度", east_context)
        _require_progress(sina_row.get("进度"), "实施", "新浪", "进度", sina_context)
        announce_east = _row_date(east_row.get("最新公告日期"), "最新公告日期", east_context)
        announce_sina = _row_date(sina_row.get("公告日期"), "公告日期", sina_context)
        record_east = _row_date(east_row.get("股权登记日"), "股权登记日", east_context)
        record_sina = _row_date(sina_row.get("股权登记日"), "股权登记日", sina_context)
        if announce_east != announce_sina:
            raise _error(f"{context}: 实施公告日不一致 东财={announce_east} 新浪={announce_sina}")
        if record_east != record_sina:
            raise _error(f"{context}: 股权登记日不一致 东财={record_east} 新浪={record_sina}")
        if announce_east > cutoff:
            raise _error(f"{context}: 实施公告日 {announce_east} 晚于可见截止日 {cutoff}（未来）")
        for label, value in (("实施公告日", announce_east), ("股权登记日", record_east)):
            if value > day:
                raise _error(f"{context}: {label} {value} 晚于除权日 {day}")
        report_period = _row_date(east_row.get("报告期"), "报告期", east_context).isoformat()
        cash, bonus, transfer = (
            _reconcile(
                _money(east_row.get(east_field), east_field, east_context),
                _money(sina_row.get(sina_field), sina_field, sina_context),
                field, context,
            )
            for field, east_field, sina_field in (
                ("现金分红（派息）", "现金分红-现金分红比例", "派息"),
                ("送股", "送转股份-送股比例", "送股"),
                ("转增", "送转股份-转股比例", "转增"),
            )
        )
        for source, row, row_context, column in (
            ("东财", east_row, east_context, "送转股份-送转总比例"),
            ("新浪", sina_row, sina_context, "送转总比例"),
        ):
            raw_total = row.get(column)
            if not is_missing(raw_total):
                total = _money(raw_total, column, row_context)
                if total != bonus + transfer:
                    raise _error(
                        f"{context}: {source} 送转合计 {column}={total} "
                        f"与送股+转增 {bonus + transfer} 不一致"
                    )
        rows.append({
            "symbol": symbol, "除权日": day.isoformat(), "分红类型": _DISTRIBUTION,
            "实施方案公告日期": announce_east.isoformat(),
            "股权登记日": record_east.isoformat(), "报告时间": report_period,
            "派息比例": cash, "送股比例": bonus, "转增比例": transfer,
        })
    return pd.DataFrame(rows, columns=_OUTPUT_COLUMNS)
