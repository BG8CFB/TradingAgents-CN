"""A 股已实施公司行动分项聚合内核。

单位口径（输入已完成换算，均为每股口径）：
- cash_dividend：per_share 为每股税前人民币元，落库 amount 为同日各分项精确求和后的
  每股金额，currency=CNY。
- bonus_issue（送红股）/ capital_transfer（资本公积转增）：per_share 为每股新增股数，
  落库 ratio_from=1、ratio_to=1+每股新增股数，两个类别分别相对原股本。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
import math
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from app.data.config.update_strategy import get_update_strategy
from app.data.schema.domains.corporate_actions import CorporateActionsSchema
from app.data.sources.base.exceptions import DataFormatError

_DOMAIN = "corporate_actions"
_DEFAULT_INITIAL_DAYS = 14
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_EPOCH = date(1970, 1, 1)
_BATCH_SENTINELS = frozenset({"__all__"})
_SUPPORTED_ACTION_TYPES = frozenset(
    {"cash_dividend", "bonus_issue", "capital_transfer"}
)
# 来源仅在下列分配类型下允许报告期缺失（实测巨潮无报告期）。
_OPTIONAL_REPORT_PERIOD_DISTRIBUTIONS = frozenset({"特别分红", "股改分红"})
# 单股分量与聚合结果的合理性上限（现金元/股、送转股/股），超出按字段异常拒绝。
_MAX_PER_SHARE = Decimal("1000000")
_SUM_PRECISION = 60


@dataclass(frozen=True)
class ActionComponent:
    """公司行动分项输入。

    日期均为 ISO YYYY-MM-DD；per_share 为已完成单位换算的正数：
    cash_dividend 用每股税前人民币元，bonus_issue / capital_transfer 用每股新增股数。
    report_period 与 distribution 为非空来源文本，用于区分同一主键下的不同分项；
    仅当 distribution 严格为特别分红或股改分红时，report_period 允许为 None。
    """

    symbol: str
    ex_date: str
    action_type: str
    announce_date: str
    per_share: Decimal
    report_period: str | None
    distribution: str
    record_date: str | None = None
    pay_date: str | None = None


def _format_error(source: str, message: str) -> DataFormatError:
    return DataFormatError(source, _DOMAIN, message)


def _fail(source: str, message: str) -> None:
    raise _format_error(source, message)


def is_missing(value: Any) -> bool:
    """判断来源字段是否为空（None、NaN/NaT 或空白文本）。"""
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return isinstance(value, str) and not value.strip()


def coerce_date(value: Any, field: str, *, source: str) -> date | None:
    """空值返回 None；支持 date/datetime/YYYYMMDD/YYYY-MM-DD，非法格式按来源报错。"""
    if is_missing(value):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    raw = str(value).strip()
    if raw == "1970":
        return _EPOCH
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        compact = f"{raw[:4]}{raw[5:7]}{raw[8:]}"
    elif len(raw) == 8:
        compact = raw
    else:
        raise _format_error(source, f"{field} 日期格式非法: {value!r}")
    if not compact.isdigit():
        raise _format_error(source, f"{field} 日期格式非法: {value!r}")
    try:
        return datetime.strptime(compact, "%Y%m%d").date()
    except ValueError as exc:
        raise _format_error(source, f"{field} 不是有效日期: {value!r}") from exc


def shanghai_today() -> date:
    """返回上海当前日期。"""
    return datetime.now(_SHANGHAI).date()


def is_batch_symbol(symbol: Any) -> bool:
    """批量请求判定：None、空白文本或 ``__all__``。"""
    if symbol is None:
        return True
    text = str(symbol).strip()
    return not text or text in _BATCH_SENTINELS


def configured_positive_int(key: str, default: int) -> int:
    """读取 CN 公司行动同步策略中的正整数配置，缺失或非法回退默认值。"""
    strategy = get_update_strategy("CN", _DOMAIN) or {}
    raw = strategy.get(key, default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def configured_initial_days() -> int:
    return configured_positive_int("initial_days", _DEFAULT_INITIAL_DAYS)


def resolve_anchor(as_of: Any, *, today: date, source: str) -> date:
    """可见性截止日取 as_of 与上海当日中较早者；as_of 缺省用上海当日。"""
    if as_of is None or is_missing(as_of):
        return today
    parsed = coerce_date(as_of, "as_of", source=source)
    return min(parsed, today) if parsed is not None else today


def resolve_window(
    symbol: Any,
    start_date: Any,
    end_date: Any,
    *,
    anchor: date,
    initial_days: int,
    source: str,
) -> tuple[bool, date | None, date]:
    """解析请求窗口 → (是否全市场, 起日, 止日)。

    单股允许缺省起日/止日（全历史）；1970 起日视为无下界。批量必须落在
    有界区间：缺省起日或 1970 起日按 initial_days 天（含止日当天）回看，
    止日按 anchor 封顶。
    """
    is_batch = is_batch_symbol(symbol)
    requested_start = coerce_date(start_date, "start_date", source=source)
    requested_end = coerce_date(end_date, "end_date", source=source)
    if (
        requested_start is not None
        and requested_end is not None
        and requested_start > requested_end
    ):
        raise _format_error(
            source,
            f"start_date {requested_start.isoformat()} 晚于 end_date {requested_end.isoformat()}",
        )
    effective_end = min(requested_end, anchor) if requested_end is not None else anchor
    if is_batch:
        if requested_start is None or requested_start <= _EPOCH:
            days = initial_days if initial_days > 0 else _DEFAULT_INITIAL_DAYS
            start = effective_end - timedelta(days=days - 1)
        else:
            start = requested_start
    else:
        start = (
            None
            if requested_start is None or requested_start <= _EPOCH
            else requested_start
        )
    return is_batch, start, effective_end


def _component_context(component: ActionComponent) -> str:
    return (
        f"symbol={component.symbol!r} ex_date={component.ex_date!r} "
        f"action_type={component.action_type!r} report_period={component.report_period!r} "
        f"distribution={component.distribution!r}"
    )


def _normalize_component(
    component: Any, source: str
) -> ActionComponent | None:
    """校验并规范化单个分项；零值分项返回 None。"""
    if not isinstance(component, ActionComponent):
        _fail(source, f"分项必须为 ActionComponent，实际 {type(component).__name__}")
    context = _component_context(component)

    def text(value: Any, field: str) -> str:
        if not isinstance(value, str) or not value.strip():
            _fail(source, f"{context}: {field} 必须为非空文本")
        return value.strip()

    def iso_date(value: Any, field: str) -> str:
        if (
            not isinstance(value, str)
            or len(value) != 10
            or value[4] != "-"
            or value[7] != "-"
            or not (value[:4].isdigit() and value[5:7].isdigit() and value[8:].isdigit())
        ):
            _fail(
                source,
                f"{context}: {field} 必须为 ISO YYYY-MM-DD 日期，实际 {value!r}",
            )
        try:
            datetime.strptime(value, "%Y-%m-%d")
        except ValueError as exc:
            raise _format_error(
                source, f"{context}: {field} 不是有效日期 {value!r}"
            ) from exc
        return value

    symbol = text(component.symbol, "symbol")
    if len(symbol) != 6 or not symbol.isdigit():
        _fail(source, f"{context}: symbol 必须为 6 位数字字符串，实际 {component.symbol!r}")
    ex_date = iso_date(component.ex_date, "ex_date")
    action_type = text(component.action_type, "action_type")
    if action_type not in _SUPPORTED_ACTION_TYPES:
        _fail(
            source,
            f"{context}: 不支持的 action_type {action_type!r}，"
            f"仅允许 {sorted(_SUPPORTED_ACTION_TYPES)}",
        )
    announce_date = iso_date(component.announce_date, "announce_date")
    distribution = text(component.distribution, "distribution")
    if component.report_period is None:
        if distribution not in _OPTIONAL_REPORT_PERIOD_DISTRIBUTIONS:
            _fail(source, f"{context}: report_period 必须为非空文本")
        report_period = None
    else:
        report_period = text(component.report_period, "report_period")
    record_date = (
        None if component.record_date is None else iso_date(component.record_date, "record_date")
    )
    pay_date = (
        None if component.pay_date is None else iso_date(component.pay_date, "pay_date")
    )
    if record_date is not None and record_date > ex_date:
        _fail(source, f"{context}: 登记日 {record_date} 晚于除权日 {ex_date}")
    if pay_date is not None and pay_date < ex_date:
        _fail(source, f"{context}: 到账日 {pay_date} 早于除权日 {ex_date}")

    raw = component.per_share
    if isinstance(raw, bool) or not isinstance(raw, (Decimal, int, float, str)):
        _fail(source, f"{context}: per_share 必须为数值，实际 {raw!r}")
    if isinstance(raw, Decimal):
        per_share = raw
    else:
        try:
            per_share = Decimal(str(raw).strip())
        except (InvalidOperation, ValueError) as exc:
            raise _format_error(
                source, f"{context}: per_share 无法解析 {raw!r}"
            ) from exc
    if not per_share.is_finite():
        _fail(source, f"{context}: per_share 必须为有限数值，实际 {raw!r}")
    if per_share < 0:
        _fail(source, f"{context}: per_share 不得为负，实际 {raw!r}")
    if per_share > _MAX_PER_SHARE:
        _fail(
            source,
            f"{context}: per_share 超出上限 {_MAX_PER_SHARE}，实际 {per_share}",
        )
    if per_share == 0:
        return None
    return replace(
        component,
        symbol=symbol,
        ex_date=ex_date,
        action_type=action_type,
        announce_date=announce_date,
        per_share=per_share,
        report_period=report_period,
        distribution=distribution,
        record_date=record_date,
        pay_date=pay_date,
    )


def _to_float(
    value: Decimal,
    *,
    field: str,
    source: str,
    context: str,
    greater_than: float | None = None,
) -> float:
    """转 float，并拒绝非有限值、非零值下溢为 0 与低于严格下界的结果。"""
    result = float(value)
    if not math.isfinite(result):
        _fail(source, f"{context}: {field} 转换后为非有限数值")
    if (value != 0 and result == 0) or (
        greater_than is not None and result <= greater_than
    ):
        _fail(source, f"{context}: {field} 数值下溢 {value}")
    return result


def combine_cn_actions(
    components: Iterable[ActionComponent],
    *,
    data_source: str,
) -> list[CorporateActionsSchema]:
    """把单一来源的公司行动分项聚合为 CorporateActionsSchema 记录。

    按 (symbol, ex_date, action_type) 生成记录；分项身份为 (报告期, 分配类型)。
    同身份同值去重，同身份金额或实施公告日冲突报错；同一记录的 record_date、
    pay_date 不得互相冲突；零值分项不造事件。精确求和后转 float，输出与分项
    按固定键排序，重复输入不会翻倍。
    """
    source = data_source.strip() if isinstance(data_source, str) else ""
    if not source:
        raise DataFormatError("unknown", _DOMAIN, "data_source 必须为非空文本")

    # 第一段：规范有效输入（逐项校验、去零，产出规范化分项）。
    normalized: list[ActionComponent] = []
    for component in components:
        item = _normalize_component(component, source)
        if item is not None:
            normalized.append(item)

    # 第二段：按主键分组去重并输出记录。
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in normalized:
        group_key = (item.symbol, item.ex_date, item.action_type)
        group = groups.setdefault(
            group_key,
            {"components": {}, "record_dates": set(), "pay_dates": set()},
        )
        group_context = (
            f"symbol={item.symbol} ex_date={item.ex_date} action_type={item.action_type}"
        )
        if item.record_date is not None:
            group["record_dates"].add(item.record_date)
        if item.pay_date is not None:
            group["pay_dates"].add(item.pay_date)
        for field, bucket in (("record_date", "record_dates"), ("pay_date", "pay_dates")):
            if len(group[bucket]) > 1:
                _fail(source, f"{group_context}: {field} 冲突 {sorted(group[bucket])}")
        identity_context = (
            f"{group_context} report_period={item.report_period} "
            f"distribution={item.distribution}"
        )
        entries = group["components"]
        existing = entries.get((item.report_period, item.distribution))
        if existing is not None:
            if existing.per_share != item.per_share:
                _fail(
                    source,
                    f"{identity_context}: 分项金额冲突 "
                    f"{existing.per_share} != {item.per_share}",
                )
            if existing.announce_date != item.announce_date:
                _fail(
                    source,
                    f"{identity_context}: 分项公告日冲突 "
                    f"{existing.announce_date} != {item.announce_date}",
                )
            # 同值分项去重，仅合并一端缺失的日期（非空日期冲突已由整组日期集合拦截）。
            entries[(item.report_period, item.distribution)] = replace(
                existing,
                record_date=existing.record_date or item.record_date,
                pay_date=existing.pay_date or item.pay_date,
            )
            continue
        entries[(item.report_period, item.distribution)] = item

    records: list[CorporateActionsSchema] = []
    for (symbol, ex_date, action_type), group in sorted(groups.items()):
        entries = sorted(
            group["components"].values(),
            key=lambda item: (
                item.report_period or "",
                item.distribution,
                item.announce_date,
                item.record_date or "",
                item.pay_date or "",
            ),
        )
        with localcontext() as ctx:
            ctx.prec = _SUM_PRECISION
            total = sum((item.per_share for item in entries), Decimal("0"))
            ratio_value = (
                Decimal("1") + total if action_type != "cash_dividend" else total
            )
        if total <= 0:
            continue
        group_context = f"symbol={symbol} ex_date={ex_date} action_type={action_type}"
        if total > _MAX_PER_SHARE:
            _fail(source, f"{group_context}: 聚合值超出上限 {_MAX_PER_SHARE}，实际 {total}")

        component_docs = []
        for item in entries:
            doc: dict[str, Any] = {
                "report_period": item.report_period,
                "distribution": item.distribution,
                "announce_date": item.announce_date,
                "per_share": _to_float(
                    item.per_share,
                    field="per_share",
                    source=source,
                    context=group_context,
                ),
            }
            if item.record_date is not None:
                doc["record_date"] = item.record_date
            if item.pay_date is not None:
                doc["pay_date"] = item.pay_date
            component_docs.append(doc)

        if action_type == "cash_dividend":
            amount = _to_float(
                total, field="amount", source=source, context=group_context
            )
            currency, ratio_from, ratio_to = "CNY", None, None
        else:
            amount = currency = None
            ratio_from = 1.0
            ratio_to = _to_float(
                ratio_value,
                field="ratio_to",
                source=source,
                context=group_context,
                greater_than=1.0,
            )
        records.append(
            CorporateActionsSchema(
                symbol=symbol,
                market="CN",
                data_source=source,
                ex_date=ex_date,
                record_date=next(iter(group["record_dates"]), None),
                pay_date=next(iter(group["pay_dates"]), None),
                action_type=action_type,
                amount=amount,
                currency=currency,
                ratio_from=ratio_from,
                ratio_to=ratio_to,
                announce_date=max(item.announce_date for item in entries),
                components=component_docs,
            )
        )
    return records
