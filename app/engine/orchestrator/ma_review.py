"""价格与均线比较的分母核验（纯函数；输入不可信不抛异常）。

核对 MA5/10/20/60 与收盘价带百分比的明确比较：以参照项为分母为正确口径，
只对足以辨认方向和分母的比较作判断。价格取自 daily_stats，不从摘录猜数。
"""

from __future__ import annotations

import math
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional

_ALLOWED_DAYS = frozenset({5, 10, 20, 60})
_MAX_SEGMENT_CHARS, _MAX_EVIDENCE_ITEMS = 500, 500
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_REF_RE = re.compile(r"D[0-9a-fA-F]{8}")
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_CODE_RE = re.compile(r"(?<![\d.])\d{6}(?!\d)")
_CLAUSE_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}|\d{4}年|\d{1,2}月\d{1,2}日|(?<![\d-])\d{2}-\d{2}(?![\d-])")
_INTERFERENCE_RE = re.compile(
    r"指数|创业板指|上证|深证|沪深|恒生|纳斯达克|标普|道琼斯|中证|大盘"
    r"|周线|月线|季线|年线|周K|月K|分钟|分时|小时|复权"
    r"|如果|假如|假设|若|预计|预测|预期|可能|或将|未来|一旦|除非|条件|前提|有望"
    r"|昨日|昨天|前日|上周|上月|当时|曾经|此前|历史上|当年|去年|上季|明日|明天"
)
_RANGE_AFTER_RE = re.compile(r"^\s*(?:(?:[-~～—–]|至|到)\s*\d|以上|以下|以内|以外|为限)")

_S = r"[\s*]{0,4}"
# 主语后只容许原值与排版标记，避免跨过否定、其他均线或者另一比较对象。
_GAP = r"[\s*（(=:：]{0,8}(?:\d{1,8}(?:\.\d{1,8})?元?[\s*）)]{0,8})?"
_TAIL, _CLOSE = r"[\s*（(：:约近达为是≈~]{0,8}?", r"(?:收盘价|收盘)"
_MA = r"(?<![A-Za-z0-9])MA\s*(?:5|10|20|60)(?![0-9])"
_PCT = r"(?P<pct>[+-]?\d{1,4}\.\d{2,6})(?!\d)\s*%"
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
    (re.compile(rf"{_MA}{_GAP}{_MA_UP}{_TAIL}{_PCT}", re.I), True, True),
    (re.compile(rf"{_MA}{_GAP}{_MA_DOWN}{_TAIL}{_PCT}", re.I), False, True),
    (re.compile(rf"{_CLOSE}{_GAP}{_CLOSE_DOWN}{_TAIL}{_PCT}", re.I), True, False),
    (re.compile(rf"{_CLOSE}{_GAP}{_CLOSE_UP}{_TAIL}{_PCT}", re.I), False, False),
)
_DAYS_RE = re.compile(r"MA\s*(5|10|20|60)", re.I)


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
        if (
            isinstance(days, bool)
            or not isinstance(days, int)
            or days <= 0
            or end is None
            or end > cutoff
            or mean is None
        ):
            return None
        change = stat.get("price_change")
        if change is None and days not in _ALLOWED_DAYS:
            continue
        close = _number(change.get("end_close")) if isinstance(change, dict) else None
        if close is None or (days in _ALLOWED_DAYS and days in parsed):
            return None
        if days in _ALLOWED_DAYS:
            parsed[days] = (mean, close, end)
    return (ref, symbol.strip(), as_of, parsed) if parsed else None


def _daily_evidence(evidence: Any) -> Optional[tuple[str, str, dict]]:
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
    ref, symbol, _, stats = first
    return ref, symbol, stats


def _issue_for(seg, match, ref, stat, stated_above, denom_close, days):
    text = match.group("pct")
    places = -Decimal(text).as_tuple().exponent
    start, end = match.start(), match.end()
    left = max(seg.rfind("，", 0, start), seg.rfind(",", 0, start)) + 1
    rights = [i for i in (seg.find("，", end), seg.find(",", end)) if i != -1]
    if (
        places < 2
        or places > 6
        or _RANGE_AFTER_RE.match(seg[end:])
        or _CLAUSE_DATE_RE.search(seg[left : min(rights) if rights else len(seg)])
    ):
        return ""
    ma, close, _ = stat
    ratio_close, ratio_ma = abs((ma - close) / close * 100), abs((ma - close) / ma * 100)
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
    """核验内容中 MA5/10/20/60 与收盘价的明确百分比比较，返回空串或中文纠错提示。

    仅当 evidence 中存在唯一有效的 daily_quotes 结构化证据（完全相同副本可重复；
    冲突、缺值或损坏不判断），且句子无异源引用、其他标的、指数、非日线、预测、
    条件与历史日期干扰时核对。百分比须至少两位小数；命中错误分母且与正确口径
    在所示精度下可区分，或方向颠倒且命中任一比例时返回提示；其余返回空串。
    """
    if not isinstance(content, str) or "收盘" not in content or not _DAYS_RE.search(content):
        return ""
    try:
        found = _daily_evidence(evidence)
        if found is None:
            return ""
        ref, symbol, stats = found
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
                    days = int(day_match.group(1))
                    stat = stats.get(days)
                    if stat is not None and (
                        issue := _issue_for(seg, match, ref, stat, stated_above, denom_close, days)
                    ):
                        return issue
        return ""
    except (ArithmeticError, ValueError):
        return ""
