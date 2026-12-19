"""报告正文价格端点与百分比核验（纯函数；输入不可信不抛异常）。

依据同股日线证据核对明确的日期、字段、价格与百分比组合：涨跌幅为
（终值 ÷ 初值 − 1）×100，下降或回撤的无符号描述允许使用绝对幅度。
先核对两个价格锚点再按展示精度比较；目标价、估值区间、均线、指数、
跨标的、条件测算及存在歧义或干扰的句子不判断。
"""

from __future__ import annotations

import math
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, NamedTuple, Optional

_MAX_SEGMENT_CHARS, _MAX_EVIDENCE_ITEMS, _MAX_BARS, _MAX_CONTEXT_CHARS = 500, 500, 61, 200
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_REF_RE = re.compile(r"D[0-9a-fA-F]{8}")
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_CODE_RE = re.compile(r"(?<![\d.])\d{6}(?!\d)")
_INTERFERENCE_RE = re.compile(
    r"指数|创业板指|上证|深证|沪深|恒生|纳斯达克|标普|道琼斯|中证|大盘"
    r"|均线|周线|月线|季线|年线|周K|月K|分钟|分时|小时|复权"
    r"|目标价|估值|合理区间"
    r"|如果|假如|假设|若|预计|预测|预期|可能|或将|未来|一旦|除非|条件|前提|有望"
    r"|昨日|昨天|前日|上周|上月|当时|曾经|此前|历史上|当年|去年|上季|明日|明天"
)
_PCT_RE = re.compile(r"(?P<pct>[+−-]?\d{1,4}(?:\.\d{1,6})?)\s*%")
_CLOSED_PAREN_RE = re.compile(r"[（(][^（）()]*[）)]")
# 只有两个报价之间的变动及其直接修饰的百分比可比。即使同句只有两个报价，
# 阻力位列表、单日 K 线与期间换手率也不天然共享分母。
_FORWARD_RE = re.compile(r"(?:起)?(?:反弹|上涨|上升|下跌|回落|跌|涨|升|降|回撤|回升|反弹上涨)?(?:至|到|→|->)")
_BACKWARD_RE = re.compile(r"(?:相较于?|较|相比|比|自|从)")
_MOVE_RE = re.compile(
    r"(?:起|以来)?(?:累计|区间|共|合计)?(?:上涨|下跌|上升|回落|升|涨|跌|降|回升|涨跌幅|涨幅|跌幅|"
    r"变动幅度|变动|涨跌|回撤幅度|回撤|反弹幅度|反弹|回落幅度|涨幅达|涨幅约)?(?:为|约为|约|达|了)?"
)
_ANCHOR_RE = re.compile(
    r"(?P<date>(?:\d{4}-)?\d{2}-\d{2})?\s*"
    r"(?P<field>收盘价|收盘|最高价|最高|最低价|最低|开盘价|开盘)\s*[:：]?\s*"
    r"(?P<price>\d+(?:\.\d+)?)(?![\d.%])"
)
_FIELDS = {
    "收盘": "close",
    "收盘价": "close",
    "最高": "high",
    "最高价": "high",
    "最低": "low",
    "最低价": "low",
    "开盘": "open",
    "开盘价": "open",
}
_FIELD_NAMES = {"close": "收盘", "high": "最高", "low": "最低", "open": "开盘"}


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


def _parse_bars(as_of: date, raw: Any) -> Optional[tuple[dict, ...]]:
    """校验 _daily_bars：日期升序、不晚于 as_of、字段合理；损坏或冲突返回 None。"""
    if not isinstance(raw, list) or not raw or len(raw) > _MAX_BARS:
        return None
    bars: list[dict] = []
    prev: Optional[date] = None
    for item in raw:
        if not isinstance(item, dict):
            return None
        trade, close = _day(item.get("trade_date")), _number(item.get("close"))
        if trade is None or close is None or trade > as_of or (prev is not None and trade <= prev):
            return None
        bar = {"date": trade, "close": close}
        for key in ("open", "high", "low"):
            value = item.get(key)
            if key in item and value is not None:
                num = _number(value)
                if num is None:
                    return None
                bar[key] = num
        if ("high" in bar and "low" in bar and bar["high"] < bar["low"]) or (
            "high" in bar and close > bar["high"]
        ) or ("low" in bar and close < bar["low"]):
            return None
        bars.append(bar)
        prev = trade
    return tuple(bars)


def _parse_evidence(item: dict) -> Optional[tuple[str, str, date, tuple[dict, ...]]]:
    ref, symbol, as_of_raw = item.get("ref"), item.get("symbol"), item.get("as_of")
    if (
        not isinstance(ref, str)
        or not _REF_RE.fullmatch(ref)
        or not isinstance(symbol, str)
        or not symbol.strip()
        or not isinstance(as_of_raw, str)
    ):
        return None
    as_of = _day(as_of_raw.strip())
    if as_of is None:
        return None
    bars = _parse_bars(as_of, item.get("_daily_bars"))
    return (ref, symbol.strip(), as_of, bars) if bars is not None else None


def _daily_evidence(evidence: Any) -> Optional[tuple[set[str], str, date, tuple[dict, ...]]]:
    """收集唯一有效 daily_quotes 日线证据；损坏、冲突或缺失返回 None。"""
    if not isinstance(evidence, (list, tuple)) or not evidence or len(evidence) > _MAX_EVIDENCE_ITEMS:
        return None
    if any(not isinstance(item, dict) for item in evidence):
        return None
    daily = [_parse_evidence(item) for item in evidence if item.get("tool_id") == "daily_quotes"]
    if not daily or any(item is None for item in daily):
        return None
    first = daily[0]
    if any(item[1] != first[1] or item[2] != first[2] or item[3] != first[3] for item in daily):
        return None
    return {item[0] for item in daily}, first[1], first[2], first[3]


def _month_day(raw: str, as_of: date) -> Optional[date]:
    for year in (as_of.year, as_of.year - 1):
        value = _day(f"{year}-{raw}")
        if value is not None and value <= as_of:
            return value
    return None


def _resolve_anchor(match, as_of: date, bars: tuple[dict, ...]) -> Optional[tuple[dict, str, Decimal]]:
    """核对锚点日期、字段与展示价格；无日期时仅在唯一匹配时采用。"""
    raw_date, field = match.group("date"), _FIELDS[match.group("field")]
    shown = Decimal(match.group("price"))
    places = -shown.as_tuple().exponent
    if places < 0 or places > 6:
        return None
    if raw_date is not None:
        target = _day(raw_date) if len(raw_date) == 10 else _month_day(raw_date, as_of)
        bar = next((b for b in bars if b["date"] == target), None)
        if bar is None or field not in bar or _quantize(bar[field], places) != shown:
            return None
        return bar, field, shown
    hits = [b for b in bars if field in b and _quantize(b[field], places) == shown]
    return (hits[0], field, shown) if len(hits) == 1 else None


def _issue_for(seg: str, match, floor: int, as_of: date, bars: tuple[dict, ...], refs: set[str]) -> str:
    token = match.group("pct").replace("−", "-")
    places = -Decimal(token).as_tuple().exponent
    if places < 2 or places > 6:
        return ""
    context = seg[max(floor, match.start() - _MAX_CONTEXT_CHARS):match.start()]
    while True:  # 忽略已闭合括注，避免把附属低点当作另一端点
        stripped = _CLOSED_PAREN_RE.sub(" ", context)
        if stripped == context:
            break
        context = stripped
    anchors = list(_ANCHOR_RE.finditer(context))
    if len(anchors) != 2:
        return ""
    connector = re.sub(r"[\s*（(，,]", "", context[anchors[0].end() : anchors[1].start()])
    suffix = re.sub(r"[\s*（(，,：:]", "", context[anchors[1].end() :])
    if not _MOVE_RE.fullmatch(suffix):
        return ""
    resolved = [_resolve_anchor(anchor, as_of, bars) for anchor in anchors]
    if any(item is None for item in resolved):
        return ""
    first, second = resolved
    if first[0]["date"] == second[0]["date"]:
        return ""
    if first[0]["date"] < second[0]["date"] and _FORWARD_RE.fullmatch(connector):
        base, end = first, second
    elif first[0]["date"] > second[0]["date"] and _BACKWARD_RE.fullmatch(connector):
        base, end = second, first
    else:
        return ""
    ratio = (end[0][end[1]] / base[0][base[1]] - 1) * 100
    correct = _quantize(ratio, places)
    stated = Decimal(token)
    has_sign = token[0] in "+-"
    ok = stated == correct if has_sign else abs(stated) == abs(correct)
    if ok:
        return ""
    cited = [ref for ref in _REF_RE.findall(seg) if ref in refs]
    ref = cited[0] if cited else sorted(refs)[0]
    shown = correct if has_sign else abs(correct)
    return (
        f"价格变动百分比有误（编号 [{ref}]）：{base[0]['date'].isoformat()} "
        f"{_FIELD_NAMES[base[1]]} {base[0][base[1]]} 至 {end[0]['date'].isoformat()} "
        f"{_FIELD_NAMES[end[1]]} {end[0][end[1]]} 按（终值÷初值−1）×100 应为 "
        f"{shown:.{places}f}%，原文为 {token}%。请核对日期、字段与报价后改写。"
    )


def price_move_issue(content: Any, evidence: Any = ()) -> str:
    """核验内容中明确的日期、字段、价格与百分比组合，返回空串或中文纠错提示。

    仅当 evidence 中存在有效 daily_quotes 日线证据（含 _daily_bars，同一证券、
    日期升序且不超过 61 条，无损坏或冲突）时判断；按同股日线先核对两个锚点，
    再以展示精度比较涨跌幅。支持反向叙述与无符号回撤幅度；目标价、估值、
    均线、指数、跨标的、条件测算、异源引用及有歧义或干扰的句子不判断。
    """
    if not isinstance(content, str) or not content or not _PCT_RE.search(content):
        return ""
    try:
        found = _daily_evidence(evidence)
        if found is None:
            return ""
        refs, symbol, as_of, bars = found
        for seg in _SENTENCE_SPLIT_RE.split(content):
            seg = seg.strip()
            if (
                not seg
                or len(seg) > _MAX_SEGMENT_CHARS
                or _INTERFERENCE_RE.search(seg)
                or any(ref not in refs for ref in _REF_RE.findall(seg))
                or any(code not in symbol for code in _CODE_RE.findall(_REF_RE.sub("", seg)))
            ):
                continue
            floor = 0
            for match in _PCT_RE.finditer(seg):
                if issue := _issue_for(seg, match, floor, as_of, bars, refs):
                    return issue
                floor = match.end()
        return ""
    except (ArithmeticError, ValueError):
        return ""


_INDEX_TOOL_ID = "market_quotes"
_INDEX_CUTOFF_RE = re.compile(
    r"(?P<prefix>截止|截至)\s*(?:到)?\s*(?P<date>\d{4}-\d{2}-\d{2})\s*(?:交易日)?\s*收盘(?:价)?"
    r"(?!\s*(?:后|前|之前|之后|以来|左右|附近))"
    r"(?:\s*[，,、]?\s*[（(]?\s*即\s*(?P<equiv>\d{4}-\d{2}-\d{2})\s*(?:交易日)?\s*收盘(?:价)?)?"
)
_INDEX_CUTOFF_EXCLUDE_RE = re.compile(
    r"历史|去年|去年同期|上年同期|往期|往年|以往|此前|过去|当年|前年|更早|对照|回看|复盘"
    r"|样本|起点|起算|基期|基日|观察期|统计区间|上一交易日|上个交易日|上周|上月|上季"
    r"|如果|假如|假设|若|预计|预测|预期|可能|或将|未来|一旦|除非|条件|前提|有望"
    r"|目标价|估值|合理区间"
)
_CITATION_GAP_RE = re.compile(r"[\s,，、;；/和与及\[\]【】()（）]*")
_EXPLICIT_INDEX_CODE_RE = re.compile(
    r"(?<![0-9A-Za-z])(?:\d{6}\.(?:SH|SZ|BJ)|HSI|SPX)(?![0-9A-Za-z])", re.I
)


def _index_stats_common_end(stats: Any) -> Optional[tuple[date, tuple]]:
    """校验 index_stats 结构并返回 (共同末日, 规范化签名)；缺失或冲突返回 None。"""
    if not isinstance(stats, list) or not stats:
        return None
    common: Optional[date] = None
    signature: list[tuple] = []
    for stat in stats:
        if not isinstance(stat, dict):
            return None
        end = _day(stat.get("end_date"))
        if end is None:
            return None
        days = stat.get("days")
        if "days" in stat:
            if isinstance(days, bool) or not isinstance(days, int) or days <= 0:
                return None
        else:
            days = -1
        start: Optional[date] = None
        if "start_date" in stat:
            start = _day(stat.get("start_date"))
            if start is None or start > end:
                return None
        if common is None:
            common = end
        elif end != common:
            return None
        signature.append((days, start.isoformat() if start else "", end.isoformat()))
    return common, tuple(sorted(signature))


class _IndexWindow(NamedTuple):
    symbol: str
    as_of: date
    end_date: date
    signature: tuple


def _parse_index_evidence(item: dict) -> Optional[_IndexWindow]:
    ref, symbol, as_of_raw = item.get("ref"), item.get("symbol"), item.get("as_of")
    if not isinstance(ref, str) or not _REF_RE.fullmatch(ref):
        return None
    if not isinstance(symbol, str):
        return None
    sym = symbol.strip()
    if not sym or len(sym) > 32 or any(ch.isspace() for ch in sym):
        return None
    if not isinstance(as_of_raw, str):
        return None
    as_of = _day(as_of_raw.strip())
    if as_of is None:
        return None
    parsed = _index_stats_common_end(item.get("index_stats"))
    if parsed is None:
        return None
    end_date, signature = parsed
    if end_date > as_of:
        return None
    return _IndexWindow(sym, as_of, end_date, signature)


def _index_evidence(evidence: Any) -> Optional[dict[str, _IndexWindow]]:
    """收集有效 market_quotes 证据；同 ref 冲突或损坏条目标记为不可判断。"""
    if not isinstance(evidence, (list, tuple)) or not evidence or len(evidence) > _MAX_EVIDENCE_ITEMS:
        return None
    if any(not isinstance(item, dict) for item in evidence):
        return None
    parsed_map: dict[str, _IndexWindow] = {}
    conflicted: set[str] = set()
    for item in evidence:
        if item.get("tool_id") != _INDEX_TOOL_ID:
            continue
        ref = item.get("ref")
        parsed = _parse_index_evidence(item)
        if parsed is None:
            if isinstance(ref, str) and _REF_RE.fullmatch(ref):
                conflicted.add(ref)
                parsed_map.pop(ref, None)
            continue
        if ref in conflicted:
            continue
        prev = parsed_map.get(ref)
        if prev is not None and prev != parsed:
            conflicted.add(ref)
            parsed_map.pop(ref, None)
            continue
        parsed_map[ref] = parsed
    return parsed_map


def _index_cutoff_conflict(cited: date, as_of: date, end_date: date) -> bool:
    """仅把与共同末日明确不符的日期判为冲突；休市日分析时点与不确定区间放行。"""
    if cited == end_date:
        return False
    if cited == as_of and as_of > end_date:
        return False
    if end_date < cited < as_of:
        return False
    return True


def _bound_index_ref(seg: str, citations: list[re.Match], pos: int) -> Optional[str]:
    """取截止短语前最近的引用；紧邻出现多个不同引用视为歧义返回 None。"""
    before = [item for item in citations if item.end() <= pos]
    if not before:
        return None
    cluster = [before[-1]]
    for prev in reversed(before[:-1]):
        if not _CITATION_GAP_RE.fullmatch(seg[prev.end():cluster[0].start()]):
            break
        cluster.insert(0, prev)
    refs = {item.group(0) for item in cluster}
    return next(iter(refs)) if len(refs) == 1 else None


def _index_cutoff_message(ref: str, symbol: str, cited: date, end_date: date) -> str:
    return (
        f"指数截止日引用有误（编号 [{ref}]）：原文标注 {cited.isoformat()} 收盘，"
        f"但引用证据中 {symbol} 的 index_stats 共同末日为 {end_date.isoformat()}。"
        f"请按实际截止行情日 {end_date.isoformat()} 改写后重新提交。"
    )


def index_cutoff_issue(content: Any, evidence: Any = ()) -> str:
    """核验已引指数证据后的“截止/截至…收盘”是否与 index_stats 共同末日一致。

    仅处理同句引用在前且指向有效 market_quotes 证据的明确截止日；同 ref 冲突、
    index_stats 末日不一致、多引用歧义、历史对照、样本起点、条件表述及休市日
    分析时点与最新数据末日不等的情况不判断。冲突时返回中文纠错提示，否则空串。
    """
    if not isinstance(content, str) or not content:
        return ""
    if "截止" not in content and "截至" not in content:
        return ""
    index_map = _index_evidence(evidence)
    if not index_map:
        return ""
    for seg in _SENTENCE_SPLIT_RE.split(content):
        seg = seg.strip()
        if not seg or len(seg) > _MAX_SEGMENT_CHARS or _INDEX_CUTOFF_EXCLUDE_RE.search(seg):
            continue
        citations = list(_REF_RE.finditer(seg))
        named_codes = {token.upper() for token in _EXPLICIT_INDEX_CODE_RE.findall(seg)}
        for match in _INDEX_CUTOFF_RE.finditer(seg):
            ref = _bound_index_ref(seg, citations, match.start())
            if ref is None:
                continue
            entry = index_map.get(ref)
            if entry is None:
                continue
            if named_codes and named_codes != {entry.symbol.upper()}:
                continue
            for key in ("date", "equiv"):
                raw = match.group(key)
                if raw is None:
                    continue
                cited = _day(raw)
                if cited is not None and _index_cutoff_conflict(cited, entry.as_of, entry.end_date):
                    return _index_cutoff_message(ref, entry.symbol, cited, entry.end_date)
    return ""
