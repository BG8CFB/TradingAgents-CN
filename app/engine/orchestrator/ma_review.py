"""价格与均线比较的分母核验（纯函数；输入不可信不抛异常）。

核对 MA3/5/10/20/60（含“N日均线”写法）与收盘价带百分比的明确比较：以参照项
为分母为正确口径，只对足以辨认方向和分母的比较作判断。支持明示价格插入、
当前窗口日期括注与“差/共”连接；价格取自 daily_stats，不从摘录猜数。
"""

from __future__ import annotations

import math
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional

_ALLOWED_DAYS = frozenset({3, 5, 10, 20, 60})
_MAX_SEGMENT_CHARS, _MAX_EVIDENCE_ITEMS = 500, 500
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_REF_RE = re.compile(r"D[0-9a-fA-F]{8}")
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_CODE_RE = re.compile(r"(?<![\d.])\d{6}(?!\d)")
_SCOPE_DATE_RE = re.compile(
    r"(?P<iso>\d{4}-\d{2}-\d{2})"
    r"|(?P<cn_year>\d{4})年(?:(?P<cn_month>\d{1,2})月(?P<cn_day>\d{1,2})日)?"
    r"|(?P<month>\d{1,2})月(?P<day>\d{1,2})日"
    r"|(?<![\d-])(?P<short_month>\d{2})-(?P<short_day>\d{2})(?![\d-])"
)
_INTERFERENCE_RE = re.compile(
    r"指数|创业板指|上证|深证|沪深|恒生|纳斯达克|标普|道琼斯|中证|大盘"
    r"|周线|月线|季线|年线|周K|月K|分钟|分时|小时|复权"
    r"|如果|假如|假设|若|预计|预测|预期|可能|或将|未来|一旦|除非|条件|前提|有望"
    r"|昨日|昨天|前日|上周|上月|当时|曾经|此前|历史上|当年|去年|上季|明日|明天"
)
_RANGE_AFTER_RE = re.compile(r"^\s*(?:(?:[-~～—–]|至|到)\s*\d|以上|以下|以内|以外|为限)")

_S = r"[\s*]{0,4}"
_CLOSE = r"(?:收盘价|收盘)"
_PCT = r"(?P<pct>[+-]?\d{1,4}\.\d{2,6})(?!\d)\s*%"
_PRICE = r"\d{1,8}(?:\.\d{1,8})?"
_MA_DAYS = r"(?:3|5|10|20|60)"
_MA = rf"(?:(?<![A-Za-z0-9])MA\s*{_MA_DAYS}(?![0-9])|(?<![\dA-Za-z]){_MA_DAYS}\s*日均线)"


def _gap(name: str) -> str:
    """主语后只容许原值与排版标记，避免跨过否定、其他均线或者另一比较对象。"""
    return rf"[\s*（(=:：]{{0,8}}(?:(?P<{name}_value>{_PRICE})(?!\d)(?!\.\d)(?!\s*%)元?[\s*）)]{{0,8}})?"


def _window(name: str) -> str:
    """可选的当前窗口日期括注；起止日期分别捕获以便与证据窗口比对。"""
    return (
        rf"(?:[\s*]{{0,4}}(?P<{name}_window>[（(]\s*"
        rf"(?P<{name}_start>\d{{4}}-\d{{2}}-\d{{2}})\s*[~～—–\-至]\s*"
        rf"(?P<{name}_end>\d{{4}}-\d{{2}}-\d{{2}})\s*[）)]))?"
    )


_CONNECTOR = (
    r"(?:[\s*，,]{0,4}(?:差(?:值|额)?|共|合计|总计)[\s*：:为是=≈~]{0,6}"
    r"|[\s*（(：:约近达为是≈~=]{0,8})"
)
_MA_UP = (
    rf"(?:(?:高悬|高企)\s*于{_S}{_CLOSE}{_S}上方|(?:高于|高出|超出|高过){_S}{_CLOSE}"
    rf"|(?:在|位于){_S}{_CLOSE}{_S}上方|(?:较|比){_S}{_CLOSE}{_S}高(?:出)?)"
)
_MA_DOWN = (
    rf"(?:(?:低于|低出|下穿){_S}{_CLOSE}|(?:在|位于){_S}{_CLOSE}{_S}下方"
    rf"|(?:较|比){_S}{_CLOSE}{_S}低(?:出)?)"
)
_CLOSE_DOWN = (
    rf"(?:(?:低于|低出|下穿){_S}{_MA}|(?:在|位于){_S}{_MA}{_S}下方"
    rf"|(?:较|比){_S}{_MA}{_S}低(?:出)?)"
)
_CLOSE_UP = (
    rf"(?:(?:高于|高出|超出|高过){_S}{_MA}|(?:在|位于){_S}{_MA}{_S}上方"
    rf"|(?:较|比){_S}{_MA}{_S}高(?:出)?)"
)
# (正则, 声称 MA 高于收盘, 以收盘价为自然分母)
_PATTERNS = (
    (
        re.compile(
            rf"{_MA}{_gap('ma')}{_window('ma')}{_MA_UP}{_gap('close')}{_window('close')}{_CONNECTOR}{_PCT}",
            re.I,
        ),
        True,
        True,
    ),
    (
        re.compile(
            rf"{_MA}{_gap('ma')}{_window('ma')}{_MA_DOWN}{_gap('close')}{_window('close')}{_CONNECTOR}{_PCT}",
            re.I,
        ),
        False,
        True,
    ),
    (
        re.compile(
            rf"{_CLOSE}{_gap('close')}{_window('close')}{_CLOSE_DOWN}{_gap('ma')}{_window('ma')}{_CONNECTOR}{_PCT}",
            re.I,
        ),
        True,
        False,
    ),
    (
        re.compile(
            rf"{_CLOSE}{_gap('close')}{_window('close')}{_CLOSE_UP}{_gap('ma')}{_window('ma')}{_CONNECTOR}{_PCT}",
            re.I,
        ),
        False,
        False,
    ),
)
_DAYS_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])MA\s*|(?<![\dA-Za-z])(?=\d{1,2}\s*日均线))"
    r"(?P<days>3|5|10|20|60)(?![0-9])",
    re.I,
)


def _day(value: Any) -> Optional[date]:
    try:
        return date.fromisoformat(value) if isinstance(value, str) and _DATE_RE.fullmatch(value) else None
    except ValueError:
        return None


def _number(value: Any) -> Optional[Decimal]:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    dec = Decimal(str(value))
    return dec if dec.is_finite() and dec > 0 else None


def _quantize(value: Decimal, places: int) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def _scope_date_value(match: "re.Match[str]", reference: date) -> Optional[date]:
    """解析历史作用域日期；仅年份等无法定位到日的写法返回 None。"""
    if match.group("iso"):
        return _day(match.group("iso"))
    if match.group("cn_year"):
        if match.group("cn_month") is None:
            return None
        try:
            return date(
                int(match.group("cn_year")),
                int(match.group("cn_month")),
                int(match.group("cn_day")),
            )
        except ValueError:
            return None
    month = match.group("month") or match.group("short_month")
    day = match.group("day") or match.group("short_day")
    try:
        return date(reference.year, int(month), int(day))
    except ValueError:
        return None


def _scope_dates_match_current(text: str, as_of: date, window_end: date) -> bool:
    """作用域中出现的日期须与证据当前窗口一致才继续核对；无日期视为当前。"""
    current = {as_of, window_end}
    for match in _SCOPE_DATE_RE.finditer(text):
        if _scope_date_value(match, as_of) not in current:
            return False
    return True


def _parse_daily(item: dict) -> Optional[tuple[str, str, str, dict]]:
    """校验一条 daily_quotes 结构化证据，返回 (ref, symbol, as_of, 窗口统计)。"""
    ref, symbol, as_of = item.get("ref"), item.get("symbol"), item.get("as_of")
    if (
        not isinstance(ref, str)
        or not _REF_RE.fullmatch(ref)
        or not isinstance(symbol, str)
        or not symbol.strip()
        or not isinstance(as_of, str)
    ):
        return None
    as_of = as_of.strip()
    cutoff, stats = _day(as_of), item.get("daily_stats")
    if cutoff is None or not isinstance(stats, list) or not stats:
        return None
    parsed = {}
    for stat in stats:
        if not isinstance(stat, dict):
            return None
        days, end = stat.get("days"), _day(stat.get("end_date"))
        mean = _number(stat.get("mean_close"))
        start_raw = stat.get("start_date")
        start = _day(start_raw) if start_raw is not None else None
        if (
            isinstance(days, bool)
            or not isinstance(days, int)
            or days <= 0
            or end is None
            or end > cutoff
            or mean is None
            or (start_raw is not None and start is None)
            or (start is not None and start > end)
        ):
            return None
        change = stat.get("price_change")
        if change is None and days not in _ALLOWED_DAYS:
            continue
        close = _number(change.get("end_close")) if isinstance(change, dict) else None
        if close is None or (days in _ALLOWED_DAYS and days in parsed):
            return None
        if days in _ALLOWED_DAYS:
            parsed[days] = (mean, close, end, start)
    return (ref, symbol.strip(), as_of, parsed) if parsed else None


def _daily_evidence(evidence: Any) -> Optional[tuple[str, str, date, dict]]:
    """收集唯一有效 daily_quotes 结构化证据；冲突、损坏或多份歧义返回 None。"""
    if not isinstance(evidence, (list, tuple)) or len(evidence) > _MAX_EVIDENCE_ITEMS:
        return None
    if any(not isinstance(item, dict) for item in evidence):
        return None
    daily = [_parse_daily(item) for item in evidence if item.get("tool_id") == "daily_quotes"]
    if not daily or any(item is None for item in daily):
        return None
    first = daily[0]
    if any(item != first for item in daily):  # 仅允许完全相同的重复证据
        return None
    ref, symbol, as_of, stats = first
    cutoff = _day(as_of)
    if cutoff is None:
        return None
    return ref, symbol, cutoff, stats


def _price_matches(text: Optional[str], value: Decimal) -> bool:
    """明示价格按展示精度与证据值一致；未写价格视为无约束。"""
    if text is None:
        return True
    shown = Decimal(text)
    places = -shown.as_tuple().exponent
    return 0 <= places <= 8 and _quantize(value, places) == shown


def _window_matches(match, start: Optional[date], end: date) -> bool:
    """文本中的窗口日期括注须与证据的起止日一致；缺开始日则无法确认。"""
    for name in ("ma", "close"):
        if match.group(f"{name}_window") is None:
            continue
        if (
            start is None
            or match.group(f"{name}_start") != start.isoformat()
            or match.group(f"{name}_end") != end.isoformat()
        ):
            return False
    return True


def _issue_for(seg, match, ref, stat, stated_above, denom_close, days, as_of: date):
    text = match.group("pct")
    places = -Decimal(text).as_tuple().exponent
    start_pos, end_pos = match.start(), match.end()
    left = max(seg.rfind("，", 0, start_pos), seg.rfind(",", 0, start_pos)) + 1
    rights = [i for i in (seg.find("，", end_pos), seg.find(",", end_pos)) if i != -1]
    right = min(rights) if rights else len(seg)
    ma, close, end, start = stat
    if (
        not _price_matches(match.groupdict().get("ma_value"), ma)
        or not _price_matches(match.groupdict().get("close_value"), close)
        or not _window_matches(match, start, end)
    ):
        return ""
    clause = seg[left:right]
    for name in ("ma", "close"):
        if match.group(f"{name}_window") is not None:
            a = max(match.start(f"{name}_window") - left, 0)
            b = min(match.end(f"{name}_window") - left, len(clause))
            if a < b:
                clause = clause[:a] + " " * (b - a) + clause[b:]
    if places < 2 or places > 6 or _RANGE_AFTER_RE.match(seg[end_pos:]):
        return ""
    preceding = ""
    if left > 0:
        prev_left = max(seg.rfind("，", 0, left - 1), seg.rfind(",", 0, left - 1)) + 1
        preceding = seg[prev_left:left - 1]
    if not _scope_dates_match_current(preceding + clause, as_of, end):
        return ""
    ratio_close = abs((ma - close) / close * 100)
    ratio_ma = abs((ma - close) / ma * 100)
    rc, rm = _quantize(ratio_close, places), _quantize(ratio_ma, places)
    if rc == rm:
        return ""
    stated, above = abs(Decimal(text)), ma > close
    if stated_above == above:
        correct, wrong = (rc, rm) if denom_close else (rm, rc)
        if stated == correct or stated != wrong:
            return ""
    elif stated not in (rc, rm):
        return ""
    pc, pm = _quantize(ratio_close, 4), _quantize(ratio_ma, 4)
    first = f"MA{days} {'高于' if above else '低于'}收盘 {pc}%"
    second = f"收盘{'低于' if above else '高于'} MA{days} {pm}%"
    return (
        f"均线比较百分比有误（编号 [{ref}]）：以收盘价为分母应为“{first}”，"
        f"以 MA{days} 为分母应为“{second}”。请按所写方向选择正确分母并改写。"
    )


def ma_comparison_issue(content: Any, evidence: Any = ()) -> str:
    """核验内容中 MA3/5/10/20/60 与收盘价的明确百分比比较，返回空串或中文纠错提示。

    仅当 evidence 中存在唯一有效的 daily_quotes 结构化证据（完全相同副本可重复；
    冲突、缺值或损坏不判断），且句子无异源引用、其他标的、指数、非日线、预测、
    条件与历史日期干扰时核对。支持明示价格、当前窗口日期括注与“差/共”连接；
    明示价格或窗口与证据不一致时不判断。百分比须至少两位小数；命中错误分母且
    与正确口径在所示精度下可区分，或方向颠倒且命中任一比例时返回提示；其余返回空串。
    """
    if not isinstance(content, str) or "收盘" not in content or not _DAYS_RE.search(content):
        return ""
    try:
        found = _daily_evidence(evidence)
        if found is None:
            return ""
        ref, symbol, as_of, stats = found
        for seg in _SENTENCE_SPLIT_RE.split(content):
            seg = seg.strip()
            if (
                not seg
                or len(seg) > _MAX_SEGMENT_CHARS
                or _INTERFERENCE_RE.search(seg)
                or any(x != ref for x in _REF_RE.findall(seg))
                or any(code not in symbol for code in _CODE_RE.findall(_REF_RE.sub("", seg)))
            ):
                continue
            for pattern, stated_above, denom_close in _PATTERNS:
                for match in pattern.finditer(seg):
                    day_match = _DAYS_RE.search(match.group(0))
                    if day_match is None:
                        continue
                    days = int(day_match.group("days"))
                    stat = stats.get(days)
                    if stat is not None and (
                        issue := _issue_for(
                            seg, match, ref, stat, stated_above, denom_close, days, as_of
                        )
                    ):
                        return issue
        return ""
    except (ArithmeticError, ValueError):
        return ""
