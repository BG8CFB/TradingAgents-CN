"""大宗交易同源事实提取与报告金额核验（纯函数；输入不可信不抛异常）。"""

from __future__ import annotations
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

_MAX_RECORDS, _MAX_DATA_CHARS = 50, 200_000
_MAX_SEGMENT_CHARS, _MAX_REVIEW_CHARS, _MAX_EVIDENCE_ITEMS = 500, 4_000, 200
_MAX_AMOUNT_CHARS = 32
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_AMOUNT_RE = re.compile(r"[0-9]{1,24}(?:\.[0-9]{1,2})?(?:[eE][+-]?[0-9]{1,2})?")
_REF_RE, _CITE_RE = re.compile(r"D[0-9a-f]{8}"), re.compile(r"\[(D[0-9a-f]{8})\]")
_DATE_IN_TEXT_RE, _SHORT_DATE_RE = (
    re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)"),
    re.compile(r"(?<![\d-])(\d{2})-(\d{2})(?![\d-])"),
)
_SENTENCE_SPLIT_RE, _COUNT_RE = (
    re.compile(r"[。！？!?；;\n]+"),
    re.compile(r"(?<![0-9一二三四五六七八九十百千])[两二2]\s*笔"),
)
_ANY_COUNT_RE = re.compile(r"([一二三四五六七八九十两\d]{1,3})\s*笔")
_HYPOTHETICAL_RE = re.compile(r"如果|假如|假设|若|并非|不是|除非|预计|可能|或将|拟")
_FOREIGN_RE = re.compile(r"美元|港元|港币|欧元|日元|英镑|USD|HKD|EUR|JPY|GBP|[$€£]")
_SCOPE_UNCERTAIN_RE = re.compile(
    r"(?:或\s*)?(?:不止|超过|不足|至少|最多|不到|多于|少于|另有|未满|未达|未必)[^，。；\n]{0,6}笔"
    r"|(?<![0-9])(?:两|二|2)\s*笔\s*(?:以上|以下|左右|余|多)"
)
_FEE_AFTER_TOTAL_RE = re.compile(
    r"^\s*(?:[，,、；;（(]\s*)?(?:其中|另含|另计|含|包含|包括|佣金|税费|手续费|印花税|交易费用?)"
)
_APPROX_PREFIX_RE = re.compile(r"(?:大约|约|近|逾|超过|不足|至少|最多|估计|预计|至|到|[-—–~～≈><])\s*$")
_APPROX_SUFFIX_RE = re.compile(r"^\s*(?:左右|上下|以上|以下|余|多|附近)")
_PRICE_PREFIX_RE = re.compile(
    r"(?:成交价|价格|单价|股价|收盘价|开盘价|最高价|最低价|每股|元/股|报价)"
    r"\s*(?:分别|各|均)?\s*(?:为|是|在|：|:|=)?\s*$"
)
_NUM = r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,7}|[0-9]{1,24})(?:\.[0-9]{1,2})?(?![0-9]|[,.][0-9])"
_SEP = r"\s*(?:元\s*)?(?:与|和|及|加|、|，|,|＋|\+)\s*"
_PAIR_TEXT = r"(?<![0-9,.])(?P<a>" + _NUM + r")" + _SEP + r"(?P<b>" + _NUM + r")\s*元"
_PAIR_RE = re.compile(_PAIR_TEXT)
_TWO_TOTAL_RE = re.compile(
    _PAIR_TEXT + r"\s*(?:[，,、；;]\s*)?(?:合计|总计|共计|共|=|＝)\s*(?:为|达)?\s*(?P<c>" + _NUM + r")\s*元"
)
_PAIR_CONTINUE_RE, _PRICE_SUFFIX_RE = (
    re.compile(r"\s*(?:[、，,+＋]|与|和|及|加)\s*" + _NUM),
    re.compile(r"^\s*(?:/\s*股|成交|买入|卖出)"),
)
_ISSUE_ARITHMETIC = "大宗交易金额有误：两笔分项之和与所列合计不一致，请按逐笔金额重新核算合计。"
_ISSUE_EVIDENCE = "大宗交易金额与同源证据不符：所列两笔金额与引用证据当日逐笔不一致，请按证据更正。"


def _plain(dec: Decimal) -> str:
    text = format(dec, "f")
    return (text.rstrip("0").rstrip(".") if "." in text else text) or "0"


def _day(value: Any) -> Optional[date]:
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _amount_text(value: Any) -> Optional[str]:
    if isinstance(value, bool) or value is None:
        return None
    if not isinstance(value, (str, int, float, Decimal)):
        return None
    text = value.strip() if isinstance(value, str) else str(value)
    if len(text) > _MAX_AMOUNT_CHARS or not _AMOUNT_RE.fullmatch(text):
        return None
    try:
        dec = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if not dec.is_finite() or dec < 0 or (dec != 0 and dec.adjusted() >= 24):
        return None
    out = _plain(dec)
    if "." in out and len(out.rsplit(".", 1)[1]) > 2:
        return None
    return format(dec, ".2f")


def _claim_decimal(text: str) -> Optional[Decimal]:
    canonical = _amount_text(text.replace(",", ""))
    return Decimal(canonical) if canonical is not None else None


def _valid_facts(raw: Any) -> Optional[dict[str, list[str]]]:
    if not isinstance(raw, dict) or not raw or len(raw) > _MAX_RECORDS:
        return None
    clean, total = {}, 0
    for day, values in raw.items():
        if not isinstance(values, list) or not values or total + len(values) > _MAX_RECORDS:
            return None
        texts = [_amount_text(v) for v in values]
        if _day(day) is None or not texts or any(t is None for t in texts):
            return None
        total += len(texts)
        clean[day] = texts
    return clean


def _pair_allowed(seg: str, match: "re.Match[str]") -> bool:
    start, end = match.start(), match.end()
    before, tail = seg[:start].rstrip(), seg[end:]
    # 后文对走势的预测不改变前面已经明确陈述的分项及其合计。
    if _HYPOTHETICAL_RE.search(before):
        return False
    # 中文逗号既可分隔笔数与金额，也可处于长串金额之间，后者不能只摘两笔。
    if re.search(r"\d\s*(?:元\s*)?[、，,+＋与和及加]$", before) or _PAIR_CONTINUE_RE.match(tail):
        return False
    if _PRICE_SUFFIX_RE.match(tail) or _PRICE_PREFIX_RE.search(seg[max(0, start - 16) : start]):
        return False
    return not (_APPROX_PREFIX_RE.search(seg[max(0, start - 10) : start]) or _APPROX_SUFFIX_RE.match(tail[:6]))


def _block_entries(evidence: Any) -> list[tuple[str, dict[str, list[str]]]]:
    if not isinstance(evidence, (list, tuple)):
        return []
    if len(evidence) > _MAX_EVIDENCE_ITEMS:
        return []
    # 不同分析师可以引用同一份来源。相同编号下有冲突时不能任选其中一份。
    grouped = {}
    for item in evidence:
        if not isinstance(item, dict) or item.get("tool_id") != "block_trade":
            continue
        ref = item.get("ref")
        if not isinstance(ref, str) or not _REF_RE.fullmatch(ref):
            continue
        facts = _valid_facts(item.get("block_trade_facts"))
        signature = (item.get("symbol"), item.get("as_of"), facts)
        if ref in grouped and grouped[ref] != signature:
            grouped[ref] = None
        else:
            grouped[ref] = signature
    return [(ref, fact[2]) for ref, fact in grouped.items() if fact and fact[2]]


def _evidence_facts(evidence: Any, ref: str) -> Optional[dict[str, list[str]]]:
    matches = [f for r, f in _block_entries(evidence) if r == ref]
    return matches[0] if len(matches) == 1 else None


def build_block_facts(envelope: Any, *, symbol: Any, as_of: Any) -> dict[str, list[str]]:
    """同一次 block_trade 成功 ToolResult → 日期降序 {YYYY-MM-DD: [元金额字符串]}。
    status 须缺省/success，scope 未截断/非旧明细/金额完整且 shown 匹配；data 为
    ≤50 条 JSON 数组字符串；逐笔同股、合法 YYYY-MM-DD 不晚于 as_of、grouped、
    amount 非负≤2位小数；任一无效或歧义返回 {}。每日保持原顺序并保留等额重复。
    """
    try:
        cutoff = _day(as_of.strip()) if isinstance(as_of, str) else None
        if not isinstance(envelope, dict) or envelope.get("status") != "success" or cutoff is None:
            return {}
        scope = envelope.get("block_trade_scope")
        shown = scope.get("shown") if isinstance(scope, dict) else None
        if (
            not isinstance(symbol, str)
            or not symbol.strip()
            or isinstance(shown, bool)
            or not isinstance(shown, int)
            or not 0 < shown <= _MAX_RECORDS
            or any(scope.get(k) is not False for k in ("truncated", "legacy", "incomplete_amounts"))
        ):
            return {}
        data = envelope.get("data")
        if not isinstance(data, str) or len(data) > _MAX_DATA_CHARS:
            return {}
        records = json.loads(data, parse_float=Decimal)
        if not isinstance(records, list) or len(records) != shown:
            return {}
        target, facts = symbol.strip(), {}
        for row in records:
            if not isinstance(row, dict) or row.get("detail_status") != "grouped":
                return {}
            day, amount = _day(row.get("trade_date")), _amount_text(row.get("amount"))
            row_symbol = row.get("symbol")
            if (
                day is None
                or amount is None
                or day > cutoff
                or not isinstance(row_symbol, str)
                or row_symbol.strip() != target
            ):
                return {}
            facts.setdefault(day.isoformat(), []).append(amount)
        return {day: facts[day] for day in sorted(facts, reverse=True)}
    except (ValueError, InvalidOperation, RecursionError):
        return {}


def format_block_review(evidence: Any) -> str:
    """证据列表 → 含 [来源编号]、日期、笔数、逐笔与样本合计（元）的中文多行提示；无数据返回空串。"""
    try:
        lines = ["同源大宗交易证据（仅限所列样本，金额单位：元）："]
        for ref, facts in _block_entries(evidence):
            for day in sorted(facts, reverse=True):
                values = facts[day]
                total = sum((Decimal(v) for v in values), Decimal(0))
                line = f"[{ref}] {day} 共 {len(values)} 笔：{'、'.join(values)} 元，样本合计 {_plain(total)} 元"
                if len("\n".join([*lines, line])) > _MAX_REVIEW_CHARS:
                    return "\n".join(lines) if len(lines) > 1 else ""
                lines.append(line)
        return "\n".join(lines) if len(lines) > 1 else ""
    except Exception:
        return ""


def _segment_issue(seg: str, evidence: Any) -> Optional[str]:
    for m in _TWO_TOTAL_RE.finditer(seg):
        if _FEE_AFTER_TOTAL_RE.match(seg[m.end() :]):
            return None
        a, b, c = (_claim_decimal(m.group(k)) for k in "abc")
        if (
            _COUNT_RE.search(seg[max(0, m.start() - 120) : m.start()])
            and _pair_allowed(seg, m)
            and None not in (a, b, c)
            and a + b != c
        ):
            return _ISSUE_ARITHMETIC
    return _evidence_pair_issue(seg, evidence) if _COUNT_RE.search(seg) else None


def _evidence_pair_issue(seg: str, evidence: Any) -> Optional[str]:
    refs, counts = _CITE_RE.findall(seg), _ANY_COUNT_RE.findall(seg)
    if len(set(refs)) != 1 or not counts or any(c not in {"两", "二", "2"} for c in counts):
        return None
    full = _DATE_IN_TEXT_RE.findall(seg)
    if len(set(full)) > 1 or any(_day(d) is None for d in full):
        return None
    short = set(_SHORT_DATE_RE.findall(seg))
    if any(_day(f"2000-{mo}-{da}") is None for mo, da in short):
        return None
    full_md = {(d[5:7], d[8:10]) for d in full}
    if short and full and not short.issubset(full_md):
        return None
    if len(short) > 1:
        return None
    pairs = [
        (a, b)
        for m in _PAIR_RE.finditer(seg)
        if _pair_allowed(seg, m)
        and (a := _claim_decimal(m.group("a"))) is not None
        and (b := _claim_decimal(m.group("b"))) is not None
    ]
    facts = _evidence_facts(evidence, refs[0])
    if len(pairs) != 1 or facts is None:
        return None
    target = full[0] if full else None
    if not full:
        matches = [d for d in facts if (d[5:7], d[8:10]) in short]
        if len(matches) != 1:
            return None
        target = matches[0]
    values = facts.get(target)
    if values is None or len(values) != 2:
        return None
    a, b = pairs[0]
    return None if sorted((a, b)) == sorted(Decimal(v) for v in values) else _ISSUE_EVIDENCE


def block_amount_issue(content: Any, evidence: Any = ()) -> str:
    """检查规则可确定的大宗交易金额冲突，返回空串或固定中文纠错提示。

    仅在同句含“大宗”或“机构专用卖单”时对显式精确人民币两笔分项与合计做
    Decimal 验算；同句另含唯一 [D编号] 与日期且证据当日恰好两笔时比较无序两笔
    （保留重复）。价格、约数、外币、假设语气、跨句与歧义上下文均不判断。
    """
    if not isinstance(content, str) or not content:
        return ""
    # 按句限长而非截断整篇，长报告末尾同样需要核验。
    for seg in _SENTENCE_SPLIT_RE.split(content):
        seg = seg.strip()
        if (
            not seg
            or len(seg) > _MAX_SEGMENT_CHARS
            or ("大宗" not in seg and "机构专用卖单" not in seg)
            or _FOREIGN_RE.search(seg)
            or _SCOPE_UNCERTAIN_RE.search(seg)
        ):
            continue
        if issue := _segment_issue(seg, evidence):
            return issue
    return ""
