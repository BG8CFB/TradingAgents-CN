"""时间窗口矛盾核验（纯函数；输入不可信不抛异常）。

核对正文中 RSI(14) 的日期区间与预测观察日的交易日序号：仅在唯一有效的
daily_quotes 同股证据下，对明确绑定到过短区间的 RSI(14)、基准日之后自然日数
不足以到达的“第 N 个交易日”，以及同句或同行自称未核实开市日却写出未来具体
日期的观察窗口，返回中文纠错提示，其余返回空串。
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Optional

from app.utils.report_evidence import parse_rsi14

_MAX_SEGMENT_CHARS, _MAX_EVIDENCE_ITEMS = 500, 500
_MAX_CONTENT_CHARS, _MAX_SEGMENTS = 200_000, 4000
_MAX_RSI_BIND_CHARS, _MAX_ANCHOR_GAP = 80, 24
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_REF_RE = re.compile(r"D[0-9a-fA-F]{8}")
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_CODE_RE = re.compile(r"(?<![\d.])\d{6}(?!\d)")
_HK_CODE_RE = re.compile(
    r"(?<![\d.])0\d{4}(?:\.HK)?(?!\d)(?!\.\d)"
    r"(?!\s*(?:元|万元|亿元|万|亿|股|手|天|日|个|%))",
    re.I,
)

_MD = r"[\s*_`~]{0,4}"
_DATE_TOKEN_SRC = (
    r"(?<![\d])(?:\d{4}-\d{1,2}-\d{1,2}|\d{4}/\d{1,2}/\d{1,2}"
    r"|\d{4}年\d{1,2}月\d{1,2}日|\d{1,2}月\d{1,2}日"
    r"|(?<![\d-])\d{1,2}-\d{1,2}(?![\d-]))"
)
_DATE_TOKEN_RE = re.compile(_DATE_TOKEN_SRC)
_RANGE_SEP_RE = re.compile(rf"\s*{_MD}(?:[-~～—–－]|至|到){_MD}\s*")

_INTERFERENCE_RE = re.compile(
    r"指数|创业板指|上证|深证|沪深|恒生|纳斯达克|标普|道琼斯|中证|大盘"
    r"|周线|月线|季线|年线|周K|月K|分钟|分时|小时|复权"
    r"|(?i:Wilder|SMMA|EMA)|指数平滑|加权|平滑"
    r"|如果|假如|假设|若|一旦|除非|条件|前提|可能|或将|有望"
    r"|历史|回顾|复盘|回溯|此前|当时|曾经|当年|去年|上季|昨日|昨天|明天"
)
_RSI_INTERFERENCE_RE = re.compile(
    rf"(?:{_INTERFERENCE_RE.pattern})|预计|预测|预期|未来"
)
_RSI14_RE = re.compile(
    rf"(?<![A-Za-z0-9])RSI{_MD}(?:[（(]{_MD}14{_MD}[）)]|14(?!\d))",
    re.I,
)
_ANY_RSI_RE = re.compile(
    rf"(?<![A-Za-z0-9])RSI{_MD}(?:[（(]{_MD}\d{{1,2}}{_MD}[）)]|\d{{1,2}}(?!\d))",
    re.I,
)
_ORDINAL_RE = re.compile(
    rf"第{_MD}(\d{{1,3}}|[一二三四五六七八九十两]{{1,3}}){_MD}(?:个)?{_MD}交易日"
)
_ORDINAL_RANGE_RE = re.compile(
    rf"第{_MD}(?P<first>\d{{1,3}}|[一二三四五六七八九十两]{{1,3}}){_MD}(?:个)?{_MD}"
    rf"(?:[-~～—–－]|至|到){_MD}(?:第)?{_MD}"
    rf"(?P<last>\d{{1,3}}|[一二三四五六七八九十两]{{1,3}}){_MD}(?:个)?{_MD}交易日"
)
_CONFLICT_MARKER_RE = re.compile(
    r"(?:未来)?开市日.{0,6}未核实"
    r"|未核实.{0,6}(?:未来)?开市日"
    r"|未核实[，,\s]{0,4}(?:仅标|仅标注|只标)"
    r"|按常规日历"
    r"|仅标(?:注)?(?:交易日)?序号"
    r"|此为推断"
)
_CONFLICT_EXTRA_INTERFERENCE_RE = re.compile(
    r"通知日期|通知日|公告日期|披露日期|财报预计日|预计披露日|预计公告日|预约披露"
)
_CONFLICT_GAP_TOKEN = (
    r"按(?:常规日|交易日)历|常规日历|推算|预计|约|为|是|即|计|"
    r"对应|落在|指向|标注为?|记为|写为|观察窗口|观察日|时点|日期|首日|"
    r"交易日|窗口|日历|的|在|于|起|算"
)
_CONFLICT_GAP_RE = re.compile(
    rf"^[\s*_`（）()\[\]【】{{}}<>《》：:.\-—–|]*"
    rf"(?:(?:{_CONFLICT_GAP_TOKEN})[\s*_`（）()\[\]【】{{}}<>《》：:.\-—–|]*)*$"
)
_ANCHOR_GAP_RE = re.compile(r"^[\s*_`]*(?:计|起算|算|开始计算)?[\s*_`]*$")
_ANCHOR_DATE_RE = re.compile(rf"(?:自|从)\s*({_DATE_TOKEN_SRC})\s*(?:起|开始|之后|后)")
_EVENT_ANCHOR_RE = re.compile(
    r"(?:上市|挂牌|发行|财报|业绩|公告|分红|除权|除息|复牌|解禁|定增|配股|突破|跌破|新高|新低|以来)"
    r"(?:后|之后|起|以来)?\s*(?:的)?\s*第"
)
_TIGHT_GAP_RE = re.compile(
    # 不跨逗号或顿号配对，避免把“首日 11-10，第 7 个交易日…”中的两个目标合并。
    r"^[\s*_`（）()\[\]【】{}<>《》：:.\-—–|为是即对应指标注观察窗口的日]*"
    r"(?:(?:按交易日历)?约?为\s*)?$"
)
_BINDING_TOKEN = (
    r"[\s\d.%+~*_`（）()\[\]【】{}<>《》，,：:、；;.\-—–|]"
    r"|的|为|是|在|于|以|约|近|达|等于|数值|值|结果|读数|标成|标为|标注为|标注"
    r"|写成|写为|记为|记作|从|自|到|至|起|区间|期间|窗口|观察窗口|观察期|日期"
    r"|起止|时间|范围|统计|计算|对应|变动|变化|本次|基日|首变动日|基准日|覆盖"
    r"|截至|截止|和|及|与|其中|其|该|记录|列为|给出|分别|显示|录得|日涨跌幅度累加|日涨跌额|简单平均法|原始收盘"
)
_BINDING_FILLER_RE = re.compile(_BINDING_TOKEN)


def _day(value: Any) -> Optional[date]:
    try:
        return (
            date.fromisoformat(value)
            if isinstance(value, str) and _DATE_RE.fullmatch(value)
            else None
        )
    except ValueError:
        return None


def _safe_date(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _read_token(text: str) -> Optional[tuple[Optional[int], int, int]]:
    """读取单个日期片段，返回 (年或 None, 月, 日)；格式或范围非法返回 None。"""
    patterns = (
        (r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", True),
        (r"(\d{4})年(\d{1,2})月(\d{1,2})日", True),
        (r"(\d{1,2})月(\d{1,2})日", False),
        (r"(\d{1,2})-(\d{1,2})", False),
    )
    for pattern, has_year in patterns:
        matched = re.fullmatch(pattern, text)
        if matched is None:
            continue
        if has_year:
            year, month, day = (int(part) for part in matched.groups())
            return (year, month, day) if _safe_date(year, month, day) else None
        month, day = (int(part) for part in matched.groups())
        return (None, month, day) if _safe_date(2000, month, day) else None
    return None


def _resolve_near(token: tuple[Optional[int], int, int], reference: date) -> Optional[date]:
    """缺年份时取最接近参照日的合法年份，覆盖跨年与倒序写法。"""
    year, month, day = token
    if year is not None:
        return _safe_date(year, month, day)
    candidates = [
        value
        for offset in (-1, 0, 1)
        if (value := _safe_date(reference.year + offset, month, day)) is not None
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda value: (abs((value - reference).days), value > reference))


def _resolve_future(token: tuple[Optional[int], int, int], as_of: date) -> Optional[date]:
    """缺年份的观察日取未来日期；12 月分析绑定 1 月时按下一年，历史回顾另行排除。"""
    year, month, day = token
    if year is not None:
        return _safe_date(year, month, day)
    value = _safe_date(as_of.year, month, day)
    if value is not None and value > as_of:
        return value
    if as_of.month == 12 and month == 1:
        next_value = _safe_date(as_of.year + 1, month, day)
        if next_value is not None and next_value > as_of:
            return next_value
    return None


def _evidence_context(
    evidence: Any,
) -> Optional[tuple[tuple[str, ...], str, str, date, Optional[dict]]]:
    """同一标的、截止日才可比较。RSI 口径缺失或冲突时仍可独立核对交易日序号。"""
    if not isinstance(evidence, (list, tuple)) or len(evidence) > _MAX_EVIDENCE_ITEMS:
        return None
    refs: dict[str, None] = {}
    symbol = ""
    cutoff = None
    rsi = None
    conflicted = False
    for item in evidence:
        if not isinstance(item, dict):
            return None
        if item.get("tool_id") != "daily_quotes":
            continue
        ref, stock, day = item.get("ref"), item.get("symbol"), _day(item.get("as_of"))
        if not isinstance(ref, str) or not _REF_RE.fullmatch(ref):
            return None
        if not isinstance(stock, str) or not stock.strip() or day is None:
            return None
        if refs and (symbol != stock.strip() or cutoff != day):
            return None
        symbol, cutoff = stock.strip(), day
        refs[ref] = None
        if item.get("rsi14") is not None:
            parsed = parse_rsi14(item["rsi14"], item["as_of"])
            if not parsed or (rsi and rsi != parsed):
                conflicted = True
            rsi = parsed
    if not refs or cutoff is None:
        return None
    return tuple(refs), symbol, cutoff.isoformat(), cutoff, None if conflicted else rsi


def _segments(content: str):
    for index, raw in enumerate(_SENTENCE_SPLIT_RE.split(content)):
        if index >= _MAX_SEGMENTS:
            return
        segment = raw.strip()
        if segment and len(segment) <= _MAX_SEGMENT_CHARS:
            yield segment


def _segment_allowed(
    seg: str, refs: tuple[str, ...], symbol: str, interference: re.Pattern[str]
) -> bool:
    if interference.search(seg):
        return False
    if any(ref not in refs for ref in _REF_RE.findall(seg)):
        return False
    plain = _REF_RE.sub("", seg)
    if any(code not in symbol for code in _CODE_RE.findall(plain)):
        return False
    if any(code not in symbol for code in _HK_CODE_RE.findall(plain)):
        return False
    return True


def _primary_ref(seg: str, refs: tuple[str, ...]) -> str:
    for ref in _REF_RE.findall(seg):
        if ref in refs:
            return ref
    return refs[0]


def _range_pairs(seg: str, reference: date):
    tokens: list[tuple[int, int, tuple[Optional[int], int, int]]] = []
    for match in _DATE_TOKEN_RE.finditer(seg):
        token = _read_token(match.group(0))
        if token is not None:
            tokens.append((match.start(), match.end(), token))
    for (s1, e1, t1), (s2, e2, t2) in zip(tokens, tokens[1:]):
        if not _RANGE_SEP_RE.fullmatch(seg[e1:s2]):
            continue
        first = _resolve_near(t1, reference)
        second = _resolve_near(t2, reference)
        if first is None or second is None:
            continue
        low, high = (first, second) if first <= second else (second, first)
        yield s1, e2, low, high


def _rsi_bound(seg: str, range_start: int, range_end: int, refs: tuple[str, ...]) -> bool:
    """判断区间是否明确绑定到相邻 RSI(14)，排除无明确关联的数值与指标。"""
    for match in _RSI14_RE.finditer(seg):
        if match.end() <= range_start:
            gap_start, gap_end = match.end(), range_start
        elif match.start() >= range_end:
            gap_start, gap_end = range_end, match.start()
        else:
            continue
        if gap_end - gap_start > _MAX_RSI_BIND_CHARS:
            continue
        between = seg[gap_start:gap_end]
        if _ANY_RSI_RE.search(between) or _DATE_TOKEN_RE.search(between):
            continue
        cleaned = _REF_RE.sub(lambda m: "" if m.group(0) in refs else m.group(0), between)
        # 表格同一行可能还有均量等独立窗口，须核实中间文字确实描述 RSI。
        if not _BINDING_FILLER_RE.sub("", cleaned):
            return True
    return False


def _rsi_window_issue(
    content: str, refs: tuple[str, ...], symbol: str, rsi: Optional[dict]
) -> str:
    if rsi is None:
        return ""
    base, start, end = (date.fromisoformat(rsi[key]) for key in ("base_date", "start_date", "end_date"))
    for seg in _segments(content):
        if not _segment_allowed(seg, refs, symbol, _RSI_INTERFERENCE_RE):
            continue
        for range_start, range_end, low, high in _range_pairs(seg, end):
            if high != end or low <= start:
                continue
            if not _rsi_bound(seg, range_start, range_end, refs):
                continue
            ref = _primary_ref(seg, refs)
            return (
                f"RSI(14) 区间有误（编号 [{ref}]）：基日 {base.isoformat()}，"
                f"14 次收盘变化区间为 {start.isoformat()} 至 {end.isoformat()}"
                f"（可从基日或首变动日起算）。所写区间 {low.isoformat()} 至 {high.isoformat()} 过短，"
                f"无法覆盖 14 次变化，请按实际窗口改写。"
            )
    return ""


def _ordinal_number(text: str) -> Optional[int]:
    if text.isdigit():
        value = int(text)
    else:
        digits = {
            "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
            "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
        }
        if "十" in text:
            left, _, right = text.partition("十")
            if (left and left not in digits) or (right and right not in digits):
                return None
            value = (digits[left] if left else 1) * 10 + (digits[right] if right else 0)
        elif len(text) == 1 and text in digits:
            value = digits[text]
        else:
            return None
    return value if 1 <= value <= 500 else None


def _has_foreign_anchor(seg: str, as_of: date) -> bool:
    """显式锚定到其他日期、事件或上市以来的序号，不是本次预测的时间窗。"""
    if _EVENT_ANCHOR_RE.search(seg):
        return True
    for match in _ANCHOR_DATE_RE.finditer(seg):
        token = _read_token(match.group(1))
        day = _resolve_future(token, as_of) if token is not None else None
        if day != as_of:
            return True
    return False


def _paired_dates(seg: str, dates: list[tuple[int, int, date]], o_s: int, o_e: int):
    for d_s, d_e, day in dates:
        if d_e <= o_s:
            gap, dist = seg[d_e:o_s], o_s - d_e
        elif o_e <= d_s:
            gap, dist = seg[o_e:d_s], d_s - o_e
        else:
            continue
        if dist > _MAX_ANCHOR_GAP:
            continue
        if not gap or _TIGHT_GAP_RE.fullmatch(gap):
            yield day, d_s, d_e


_START_ENDPOINT_RE = re.compile(
    r"(?:首日|第一日|起始日|开始日|起算日|起点|起始|开始)[\s*_`：:]*$"
)


def _at_range_start(
    seg: str, d_s: int, d_e: int, first: int, day: date, single_by_day: dict
) -> bool:
    """日期明示为区间首端（首日或已与首个序号绑定）时不按末端序号核对。"""
    if first in single_by_day.get(day, ()):
        return True
    return bool(_START_ENDPOINT_RE.search(seg[max(0, d_s - 12):d_s]))


def _observation_pairs(seg: str, as_of: date):
    """配对同句内相邻的观察日与“第 N 个交易日”或“第 A–B 个交易日”，多候选不配对。"""
    dates: list[tuple[int, int, date]] = []
    for match in _DATE_TOKEN_RE.finditer(seg):
        token = _read_token(match.group(0))
        if token is None:
            continue
        day = _resolve_future(token, as_of)
        if day is not None:
            dates.append((match.start(), match.end(), day))
    range_indices: set[int] = set()
    for index, ((_, e1, _), (s2, _, _)) in enumerate(zip(dates, dates[1:])):
        if _RANGE_SEP_RE.fullmatch(seg[e1:s2]):
            range_indices.update((index, index + 1))
    # 日期范围自身是多日区间，不能把首端当作单个观察日绑定到序号。
    usable = [item for i, item in enumerate(dates) if i not in range_indices]
    single_by_day: dict[date, set[int]] = {}
    singles: list[tuple[date, int]] = []
    for match in _ORDINAL_RE.finditer(seg):
        number = _ordinal_number(match.group(1))
        if number is None:
            continue
        paired = list(_paired_dates(seg, usable, match.start(), match.end()))
        if len(paired) == 1:
            day = paired[0][0]
            singles.append((day, number))
            single_by_day.setdefault(day, set()).add(number)
    for day, number in singles:
        yield day, number, None
    for match in _ORDINAL_RANGE_RE.finditer(seg):
        first = _ordinal_number(match.group("first"))
        last = _ordinal_number(match.group("last"))
        if first is None or last is None:
            continue
        low, high = (first, last) if first <= last else (last, first)
        paired = list(_paired_dates(seg, usable, match.start(), match.end()))
        if len(paired) != 1:
            continue
        day, d_s, d_e = paired[0]
        number = low if _at_range_start(seg, d_s, d_e, low, day, single_by_day) else high
        yield day, number, f"{low}–{high}"


def _observation_day_issue(
    content: str, refs: tuple[str, ...], symbol: str, as_of_text: str, as_of: date
) -> str:
    for seg in _segments(content):
        if not _segment_allowed(seg, refs, symbol, _INTERFERENCE_RE):
            continue
        if _has_foreign_anchor(seg, as_of):
            continue
        for day, number, label in _observation_pairs(seg, as_of):
            if day <= as_of:
                continue
            elapsed = (day - as_of).days
            if elapsed >= number:
                continue
            ref = _primary_ref(seg, refs)
            ordinal = (
                f"第 {number} 个交易日"
                if label is None
                else f"第 {label} 个交易日中的第 {number} 个交易日"
            )
            return (
                f"预测观察日有误（编号 [{ref}]）：基准日 {as_of_text} 至 {day.isoformat()} "
                f"仅经过 {elapsed} 个自然日，不可能是{ordinal}（至少需 {number} 个自然日）。"
                f"无开市日历时请使用相对交易日序号。"
            )
    return ""


def _has_foreign_anchor_for_conflict(seg: str, as_of: date) -> bool:
    """未来起算锚点属于本次展望；过去锚点与事件锚点仍视为其他基准。"""
    if _EVENT_ANCHOR_RE.search(seg):
        return True
    for match in _ANCHOR_DATE_RE.finditer(seg):
        token = _read_token(match.group(1))
        day = _resolve_future(token, as_of) if token is not None else None
        if day is None or day <= as_of:
            return True
    return False


def _conflict_bound_dates(seg: str, as_of: date) -> list[date]:
    """列出同句中明确绑定起算锚点或交易日序号的未来日期。"""
    dates: list[tuple[int, int, date]] = []
    for match in _DATE_TOKEN_RE.finditer(seg):
        token = _read_token(match.group(0))
        if token is None:
            continue
        day = _resolve_future(token, as_of)
        if day is not None:
            dates.append((match.start(), match.end(), day))
    found: set[date] = set()
    ordinals = list(_ORDINAL_RE.finditer(seg))
    ranges = list(_ORDINAL_RANGE_RE.finditer(seg))
    for match in (*ordinals, *ranges):
        candidates: list[tuple[int, date]] = []
        for d_start, d_end, day in dates:
            if d_end <= match.start():
                gap = seg[d_end:match.start()]
            elif match.end() <= d_start:
                gap = seg[match.end():d_start]
            else:
                continue
            if _CONFLICT_GAP_RE.fullmatch(gap):
                candidates.append((len(gap), day))
        if candidates:
            nearest = min(distance for distance, _ in candidates)
            days = {day for distance, day in candidates if distance == nearest}
            if len(days) == 1:
                found.add(next(iter(days)))
    for match in _ANCHOR_DATE_RE.finditer(seg):
        token = _read_token(match.group(1))
        day = _resolve_future(token, as_of) if token is not None else None
        if day is None:
            continue
        for ordinal in (*ordinals, *ranges):
            if ordinal.start() < match.end():
                continue
            gap = seg[match.end():ordinal.start()]
            if len(gap) <= _MAX_ANCHOR_GAP and _ANCHOR_GAP_RE.fullmatch(gap):
                found.add(day)
                break
    return sorted(day for day in found if day > as_of)


def _observation_conflict_issue(
    content: str, refs: tuple[str, ...], symbol: str, as_of: date
) -> str:
    """未来日期与“未核实开市日、仅标序号”等同句或同行并存时提示改用相对序号。"""
    remaining = _MAX_SEGMENTS
    for line in content.splitlines():
        line_marked = bool(_CONFLICT_MARKER_RE.search(line))
        for raw in _SENTENCE_SPLIT_RE.split(line):
            if remaining <= 0:
                return ""
            remaining -= 1
            seg = raw.strip()
            if not seg or len(seg) > _MAX_SEGMENT_CHARS:
                continue
            if not (line_marked or _CONFLICT_MARKER_RE.search(seg)):
                continue
            if not _segment_allowed(seg, refs, symbol, _INTERFERENCE_RE):
                continue
            if _CONFLICT_EXTRA_INTERFERENCE_RE.search(seg):
                continue
            if _has_foreign_anchor_for_conflict(seg, as_of):
                continue
            days = _conflict_bound_dates(seg, as_of)
            if not days:
                continue
            ref = _primary_ref(seg, refs)
            listed = "、".join(day.isoformat() for day in days)
            return (
                f"预测观察日表述冲突（编号 [{ref}]）：同句或同行已注明未核实开市日、"
                f"按常规日历推算或仅标序号，却给出具体日期 {listed}；"
                f"请去掉具体日期，仅使用相对交易日序号。"
            )
    return ""


def window_issue(content: Any, evidence: Any = ()) -> str:
    """核验内容中的 RSI(14) 时间区间与预测观察日交易日序号，返回空串或纠错提示。

    仅当 evidence 中存在唯一有效 daily_quotes 证据（同股、同截止日；完全相同
    副本可重复；混股、多个截止日、损坏或冲突不判断）时核对：
    - RSI(14) 区间结束于 rsi14.end_date 且起点晚于 start_date 时，视为不可能覆盖
      14 次收盘变化的过短区间；起点为 base_date 或 start_date 时接受。
    - 基准日之后的明确日期被标为第 N 个交易日，且两者自然日数小于 N 时报错，
      不依赖未来行情或交易日历；多日序号“第 A–B 个交易日”默认按末端 B 核对，
      日期明示为区间首端时不按末端误判；条件句、历史回顾、其他证券/编号/指数/算法、
      锚定其他日期或事件的序号与无明确关联的数值均不判断。
    - 本次展望明确绑定未来日期（含起算与“第 A–B 个交易日”）且同句或同行明示
      未核实开市日、仅标序号等情况时，提示去掉具体日期、仅用相对序号，不声称
      已核对未来日历；历史复盘、通知日期、财报预计日、其他基准、条件语句及
      不含冲突标记的可达日期保持原行为。
    """
    if not isinstance(content, str) or not content or len(content) > _MAX_CONTENT_CHARS:
        return ""
    if "RSI" not in content.upper() and "交易日" not in content:
        return ""
    try:
        found = _evidence_context(evidence)
        if found is None:
            return ""
        refs, symbol, as_of_text, cutoff, rsi = found
        if rsi is not None:
            if issue := _rsi_window_issue(content, refs, symbol, rsi):
                return issue
        if "交易日" in content:
            if issue := _observation_day_issue(content, refs, symbol, as_of_text, cutoff):
                return issue
            return _observation_conflict_issue(content, refs, symbol, cutoff)
        return ""
    except (ArithmeticError, TypeError, ValueError):
        return ""
