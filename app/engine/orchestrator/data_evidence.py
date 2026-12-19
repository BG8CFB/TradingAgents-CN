"""本地结构化数据证据与引用核验（纯函数，无外部依赖）。

把公开、标准、非敏感的数值数据工具的真实成功 ToolResult 转为可引用的数据证据：
- ref 形如 D + 8 位小写十六进制，绑定工具、标的、基准日与内容摘要；
- excerpt 只保留标准化数据主体（列头 + 最近行），不含 URL、凭据与内部异常；
- 报告中的 [Dxxxxxxxx] 只能引用当前证据集合，未知编号会被移除，其余文本不动。
"""

import hashlib
import json
import math
import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Optional

from app.data.core.index_universe import index_quote_window, resolve_index_target
from app.engine.orchestrator.block_trade_review import build_block_facts
from app.engine.tools.common.index_snapshot import index_daily_row, index_row
from app.engine.tools.common.momentum import MACD_SAMPLES, daily_macd
from app.utils.report_evidence import MAX_EXCERPT_CHARS, is_unsafe_evidence_text as _is_unsafe, rsi14_value

ALLOWED_TOOL_IDS = frozenset(
    {
        "daily_quotes",
        "daily_indicators",
        "money_flow",
        "margin_trade",
        "dragon_tiger",
        "block_trade",
    }
)

DAILY_STATS_WINDOWS = (3, 5, 10, 20, 60)
RSI_PERIODS = 14
RSI_TAIL_ROWS = RSI_PERIODS + 1
DAILY_BARS_LIMIT = max(DAILY_STATS_WINDOWS[-1] + 1, RSI_TAIL_ROWS, MACD_SAMPLES)

_CITATION_RE = re.compile(r"\[(D[0-9a-f]{8})\](?!\()")
_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(?:password|passwd|secret|token|api[_-]?key|authorization|cookie|credential)"
)


def _escape_cell(text: str) -> str:
    cleaned = " ".join(text.replace("|", r"\|").split())
    return cleaned


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _from_records(records: list, as_of: str) -> Optional[tuple[list[str], list[str]]]:
    """标准化记录列表为 Markdown 表头与大表体（未截断）；无可用行返回 None。"""
    rows = [row for row in records if isinstance(row, dict)]
    if any("trade_date" in row for row in rows):
        # 先过滤再确定列，避免未来记录独有的字段名或类型泄露到历史表头。
        cutoff = _parse_trade_date(as_of)
        if not cutoff:
            return None
        rows = [row for row in rows if (day := _parse_trade_date(row.get("trade_date"))) and day <= cutoff]
    if not rows:
        return None

    # 数值域只需原始标量。工具的嵌套元信息不属于行情，不展开、不参与指纹。
    ordered = dict.fromkeys(key for row in rows for key in row)
    columns = [
        key for key in ordered
        if not _SENSITIVE_KEY_RE.search(key) and not _is_unsafe(key)
        and not any(isinstance(row.get(key), (dict, list)) for row in rows)
    ]
    if not columns:
        return None

    header = [
        "| " + " | ".join(_escape_cell(col) for col in columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
    ]
    body: list[str] = []
    for row in rows:
        cells: list[str] = []
        unsafe = False
        for col in columns:
            text = _cell_text(row.get(col))
            if _is_unsafe(text):
                unsafe = True
                break
            cells.append(_escape_cell(text))
        if unsafe:
            continue
        body.append("| " + " | ".join(cells) + " |")
    if not body:
        return None
    return header, body


def _is_table_separator(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and "|" in stripped and "-" in stripped and set(stripped) <= set("|-: ")


def _split_table_cells(line: str) -> list[str]:
    """拆分 Markdown 表格行，保留转义竖线所在的单元格。"""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith(r"\|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", stripped)]


def _trade_date_column(header: list[str]) -> Optional[int]:
    """从标准化表格表头定位 trade_date 列；非表格或没有该列返回 None。"""
    if len(header) < 2 or not _is_table_separator(header[-1]):
        return None
    for idx, cell in enumerate(_split_table_cells(header[-2])):
        if cell == "trade_date":
            return idx
    return None


def _evidence_bodies(
    header: list[str], body: list[str], as_of: str
) -> Optional[tuple[list[str], list[str]]]:
    """有效行按原始顺序生成指纹、按交易日稳定升序展示；普通文本不调整顺序。"""
    column = _trade_date_column(header)
    if column is None:
        return body, body
    cutoff = _parse_trade_date(as_of)
    if not cutoff:
        return None
    dated: list[tuple[date, str]] = []
    for line in body:
        cells = _split_table_cells(line)
        if column >= len(cells):
            continue
        day = _parse_trade_date(cells[column])
        if day is not None and day <= cutoff:
            dated.append((day, line))
    if not dated:
        return None
    original = [line for _, line in dated]
    dated.sort(key=lambda item: item[0])
    return original, [line for _, line in dated]


def _from_text(raw: str) -> Optional[tuple[list[str], list[str]]]:
    """标准化文本/表格数据主体：保留表头（含标题）与数据行，跳过不安全行。"""
    lines = [line.rstrip() for line in raw.splitlines() if line.strip() and not _is_unsafe(line)]
    if not lines:
        return None
    for idx in range(len(lines) - 1):
        if "|" in lines[idx] and _is_table_separator(lines[idx + 1]):
            return lines[: idx + 2], lines[idx + 2 :]
    return [lines[0]], lines[1:]


def _standardize_data(data: Any, as_of: str) -> Optional[tuple[list[str], list[str]]]:
    if isinstance(data, (dict, list)):
        records = [data] if isinstance(data, dict) else data
        if not records:
            return None
        return _from_records(records, as_of)

    if not isinstance(data, str):
        return None
    raw = data.strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return _from_text(raw)

    if isinstance(parsed, (dict, list)):
        records = [parsed] if isinstance(parsed, dict) else parsed
        if not records:
            return None
        return _from_records(records, as_of)
    if parsed is None:
        return None
    return _from_text(raw)


def _truncate_line(line: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(line) <= limit:
        return line
    if limit == 1:
        return "…"
    return line[: limit - 1] + "…"


def _fit_excerpt(header: list[str], body: list[str], limit: int = MAX_EXCERPT_CHARS) -> str:
    """在字数上限内保留表头与最近的数据行（从尾部向前装入，不编造内容）。"""
    header_text = "\n".join(header)
    if not body:
        return _truncate_line(header_text, limit)
    if len(header_text) >= limit:
        return _truncate_line(header_text, limit)

    available = limit - len(header_text) - 1
    if available <= 1:
        return _truncate_line(header_text, limit)

    selected: list[str] = []
    used = 0
    for line in reversed(body):
        cost = len(line) + (1 if selected else 0)
        if used + cost <= available:
            selected.append(line)
            used += cost
        elif not selected:
            selected.append(_truncate_line(line, available))
            break
        else:
            break
    selected.reverse()
    return header_text + "\n" + "\n".join(selected)


def _parse_trade_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) == 8 and text.isdigit():
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _parse_number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _daily_records(data: Any) -> Optional[list]:
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except (TypeError, ValueError):
            return None
    if isinstance(data, dict):
        data = [data]
    if isinstance(data, list) and data and all(isinstance(row, dict) for row in data):
        return data
    return None


def _valid_daily_row(row: dict, as_of: date) -> Optional[tuple[date, float, float]]:
    """标准日线行 → (日期, 收盘价, 成交量)；字段缺失、非日线、越界或数值非法返回 None。"""
    period = row.get("period")
    if period not in (None, "", "daily"):
        return None
    day = _parse_trade_date(row.get("trade_date"))
    if day is None or day > as_of:
        return None
    close = _parse_number(row.get("close"))
    volume = _parse_number(row.get("volume"))
    if close is None or close <= 0 or volume is None or volume < 0:
        return None
    return day, close, volume


def _valid_daily_tail(
    data: Any, *, tool_id: str, as_of: str, limit: int
) -> Optional[list[tuple[date, float, float]]]:
    """校验单股有序标准日线并从最新一侧取连续有效行，返回按日期升序的尾部。

    支持 JSON 字符串记录或直接列表；日期须严格升序或严格倒序且不重复，出现
    晚于基准日的记录则整体返回 None。从最新一侧起取连续有效行，遇到首个无效
    行即停止，不跳过无效行拼接更早记录；至多取 limit 根。
    """
    if tool_id != "daily_quotes":
        return None
    records = _daily_records(data)
    if not records:
        return None
    symbols = {
        str(row.get("symbol")).strip()
        for row in records
        if row.get("symbol") not in (None, "")
    }
    if len(symbols) > 1:
        return None
    as_of_day = _parse_trade_date(as_of)
    if as_of_day is None:
        return None

    dated: list[Optional[date]] = []
    for row in records:
        day = _parse_trade_date(row.get("trade_date"))
        if day is not None and day > as_of_day:
            return None
        dated.append(day)
    known = [day for day in dated if day is not None]
    descending = len(known) >= 2 and known[0] > known[-1]
    if len(known) >= 2:
        ordered = (
            all(a > b for a, b in zip(known, known[1:]))
            if descending
            else all(a < b for a, b in zip(known, known[1:]))
        )
        if not ordered:
            return None

    source = records if descending else reversed(records)
    tail: list[tuple[date, float, float]] = []
    for row in source:
        parsed = _valid_daily_row(row, as_of_day)
        if parsed is None:
            break
        tail.append(parsed)
        if len(tail) == limit:
            break
    tail.reverse()
    return tail


_SYMBOL_SUFFIX_ALIASES = {"SS": "SH", "XSHE": "SZ", "XSHG": "SH"}


def _symbol_identity(value: Any) -> Optional[tuple[str, Optional[str]]]:
    """标的写法归一为（代码, 交易所后缀）；无法识别的文本按原样比较。"""
    if not isinstance(value, str):
        return None
    text = value.strip().upper()
    if not text:
        return None
    prefixed = re.fullmatch(r"(SH|SZ|BJ)(\d{6})", text)
    if prefixed:
        return prefixed.group(2), prefixed.group(1)
    coded = re.fullmatch(r"(\d{6})(?:\.([A-Z]+))?", text)
    if coded:
        suffix = coded.group(2)
        return coded.group(1), _SYMBOL_SUFFIX_ALIASES.get(suffix, suffix) if suffix else None
    if "." in text:
        base, suffix = text.rsplit(".", 1)
        if base:
            return base, _SYMBOL_SUFFIX_ALIASES.get(suffix, suffix) if suffix else None
    return text, None


def _same_symbol(left: str, right: str) -> bool:
    first, second = _symbol_identity(left), _symbol_identity(right)
    if first is None or second is None or first[0] != second[0]:
        return False
    return not (first[1] and second[1] and first[1] != second[1])


def _explicit_symbol_mismatch(records: list, symbol: str) -> bool:
    for row in records:
        raw = row.get("symbol")
        if raw is None:
            continue
        text = str(raw).strip()
        if text and (not symbol or not _same_symbol(text, symbol)):
            return True
    return False


def _daily_bars_from_tail(
    tail: Optional[list[tuple[date, float, float]]],
    data: Any,
    *,
    symbol: str,
) -> Optional[list[dict]]:
    """把已校验日线尾部转为 price_review 可解析的 _daily_bars，异常 OHLC 不附。"""
    if not tail:
        return None
    records = _daily_records(data)
    if not records or _explicit_symbol_mismatch(records, symbol):
        return None
    by_day: dict[date, dict] = {}
    for row in records:
        day = _parse_trade_date(row.get("trade_date"))
        if day is not None:
            by_day[day] = row
    bars: list[dict] = []
    for day, close, _volume in tail:
        row = by_day.get(day)
        if row is None:
            return None
        bar: dict[str, Any] = {"trade_date": day.isoformat(), "close": close}
        open_price = _parse_number(row.get("open"))
        high = _parse_number(row.get("high"))
        low = _parse_number(row.get("low"))
        if open_price is not None and open_price <= 0:
            open_price = None
        if high is not None and (high <= 0 or high < close):
            high = None
        if low is not None and (low <= 0 or low > close):
            low = None
        if open_price is not None and (
            (high is not None and open_price > high) or (low is not None and open_price < low)
        ):
            open_price = None
        if open_price is not None:
            bar["open"] = open_price
        if high is not None:
            bar["high"] = high
        if low is not None:
            bar["low"] = low
        bars.append(bar)
    return bars


def compute_daily_stats(data: Any, *, tool_id: str, as_of: str) -> Optional[list[dict]]:
    """仅对单股、有序且截至基准日有效的标准日线计算完整窗口的可复算统计。

    支持 JSON 字符串记录或直接列表；日期须严格升序或严格倒序且不重复，出现
    晚于基准日的记录则整体不出统计。从最新一侧起取连续有效行，遇到首个无效行
    即停止，不跳过无效行拼接更早记录；不足窗口天数的窗口不生成。
    """
    # N 期收盘价涨跌幅需要第 N+1 根日线作为基价，均值仍只取末 N 根。
    tail = _valid_daily_tail(
        data, tool_id=tool_id, as_of=as_of, limit=DAILY_STATS_WINDOWS[-1] + 1
    )
    return _stats_from_tail(tail)


def _stats_from_tail(tail: Optional[list[tuple[date, float, float]]]) -> Optional[list[dict]]:
    if not tail or len(tail) < DAILY_STATS_WINDOWS[0]:
        return None

    stats: list[dict] = []
    for days in DAILY_STATS_WINDOWS:
        if len(tail) < days:
            continue
        window = tail[-days:]
        mean_close = sum(row[1] for row in window) / days
        mean_volume = sum(row[2] for row in window) / days
        if not math.isfinite(mean_close) or not math.isfinite(mean_volume):
            continue
        latest_volume = window[-1][2]
        ratio = None if mean_volume == 0 else round(latest_volume / mean_volume, 4)
        stat = {
            "days": days,
            "start_date": window[0][0].isoformat(),
            "end_date": window[-1][0].isoformat(),
            "mean_close": round(mean_close, 4),
            "mean_volume": round(mean_volume, 4),
            "latest_volume": round(latest_volume, 4),
            "latest_volume_ratio": ratio,
        }
        if len(tail) > days:
            base_date, base_close, _ = tail[-days - 1]
            end_close = window[-1][1]
            pct = (end_close / base_close - 1) * 100
            if math.isfinite(pct):
                stat["price_change"] = {
                    "base_date": base_date.isoformat(),
                    "base_close": base_close,
                    "end_close": end_close,
                    "pct": round(pct, 4),
                }
        stats.append(stat)
    return stats or None


def compute_rsi14(data: Any, *, tool_id: str, as_of: str) -> Optional[dict]:
    """对单股有效日线末尾 15 根收盘按简单平均法计算 RSI(14)。

    取 14 次收盘变动，正变化求和为 gain_sum、负变化绝对值求和为 loss_sum；
    value = 100 × gain_sum ÷ (gain_sum + loss_sum)。单边涨为 100、单边跌为 0；
    两合计保留至多 8 位小数，value 按所示合计四舍五入至 4 位。全平、非有限、
    舍入后合计为零（精度不足）或末尾有效行不足 15 根时返回 None；过滤与排序
    规则与 compute_daily_stats 一致，不跨过无效行拼接。
    """
    tail = _valid_daily_tail(data, tool_id=tool_id, as_of=as_of, limit=RSI_TAIL_ROWS)
    return _rsi14_from_tail(tail)


def _rsi14_from_tail(tail: Optional[list[tuple[date, float, float]]]) -> Optional[dict]:
    if not tail or len(tail) < RSI_TAIL_ROWS:
        return None
    window = tail[-RSI_TAIL_ROWS:]
    base_day = window[0][0]
    end_day = window[-1][0]
    if (end_day - base_day).days < RSI_PERIODS:
        return None

    # 从价格显示值计算，用已披露的合计复算比例，十进制中点按四舍五入处理。
    closes = [Decimal(str(row[1])) for row in window]
    gain = loss = Decimal(0)
    for prev, curr in zip(closes, closes[1:]):
        if curr > prev:
            gain += curr - prev
        else:
            loss += prev - curr
    try:
        gain = gain.quantize(Decimal("1e-8"), rounding=ROUND_HALF_UP)
        loss = loss.quantize(Decimal("1e-8"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        # 超大价格在当前精度下无法保留所需的小数位，不对外报告近似指标。
        return None
    gain_sum, loss_sum = float(gain), float(loss)
    value = rsi14_value(gain_sum, loss_sum)
    if value is None:
        return None

    return {
        "method": "sma",
        "periods": RSI_PERIODS,
        "base_date": base_day.isoformat(),
        "start_date": window[1][0].isoformat(),
        "end_date": end_day.isoformat(),
        "gain_sum": gain_sum,
        "loss_sum": loss_sum,
        "value": value,
    }


INDEX_SERIES_TOOL_ID = "market_quotes"
INDEX_SNAPSHOT_TOOL_ID = "china_market"
INDEX_SNAPSHOT_LABEL = "市场概览·指数行情"


def _index_stats(series: list[dict]) -> list[dict]:
    """在 _index_series 校验过的点位上按原顺序复算，乱序时保留原始证据但不生成统计。"""
    ordered = series if series[0]["trade_date"] <= series[-1]["trade_date"] else series[::-1]
    if any(a["trade_date"] >= b["trade_date"] for a, b in zip(ordered, ordered[1:])):
        return []

    stats = []
    end = ordered[-1]
    for days in DAILY_STATS_WINDOWS:
        # N 期涨跌需窗口之前的一个收盘点位。
        if len(ordered) <= days:
            continue
        base = ordered[-days - 1]
        pct = (end["close"] / base["close"] - 1.0) * 100.0
        if math.isfinite(pct):
            stats.append(
                {
                    "days": days,
                    "start_date": ordered[-days]["trade_date"],
                    "end_date": end["trade_date"],
                    "price_change": {
                        "base_date": base["trade_date"],
                        "base_close": base["close"],
                        "end_close": end["close"],
                        "pct": round(pct, 4),
                    },
                }
            )
    return stats


def _standardize_index_rows(rows: Any, as_of: str) -> Optional[tuple[list[str], list[str]]]:
    """只按实际指数快照构造可引用表格，排除板块文本与不稳定的耗时字段。"""
    cutoff = _parse_trade_date(as_of)
    if not cutoff or not isinstance(rows, list):
        return None
    lines: dict[str, str] = {}
    for raw in rows:
        row = index_row(raw, cutoff)
        if not row:
            continue
        symbol = row["symbol"]
        # 每个指数只应有一条实际展示的收盘价，不替工具决定两条里面用了哪条。
        if symbol in lines:
            return None
        lines[symbol] = f"| {symbol} | {row['trade_date']} | {row['close']} | {row['data_source']} |"
    if not lines:
        return None
    header = ["| symbol | trade_date | close | data_source |", "| --- | --- | --- | --- |"]
    return header, [lines[key] for key in sorted(lines)]


def _index_series(envelope: dict, symbol: str, as_of: str) -> Optional[list[dict]]:
    """核对实际查询的基准和序列。快照数据、跨指数、重复日期和越界行不能当作点位证据。"""
    target = resolve_index_target(symbol)
    rows = envelope.get("data")
    cutoff = _parse_trade_date(as_of)
    if not cutoff or not target or not isinstance(rows, list) or not rows:
        return None
    market, index = target
    if envelope.get("index_symbol") != index:
        return None
    window = index_quote_window(market, index, cutoff.isoformat())
    days = set()
    validated = []
    for raw in rows:
        row = index_daily_row(raw, cutoff, index)
        if not row or row["trade_date"] in days or (window and row["trade_date"] < window[0]):
            return None
        days.add(row["trade_date"])
        validated.append(row)
    return validated


def build_data_evidence(
    *,
    tool_id: str,
    display_name: str,
    symbol: str,
    as_of: str,
    payload: str,
) -> Optional[dict]:
    """从真实成功的数值数据工具载荷构建一条结构化证据；不合格载荷返回 None。

    只接受白名单工具且 payload 为 status=success 的 ToolResult JSON；china_market
    走独立的 index_snapshot 白名单分支，market_quotes 校验真实基准序列。
    两种指数工具不接受任意行情正文。ref 与 sha256 均绑定
    标准化后的完整数据内容，ref 额外绑定 tool_id/symbol/as_of。
    excerpt 最多 MAX_EXCERPT_CHARS 字，保留列头与最近行，跳过含凭据、外部
    URL 或内部异常的行；表格可识别 trade_date 时按日期取截至基准日的最近行。
    """
    if not isinstance(payload, str) or (
        tool_id not in ALLOWED_TOOL_IDS and tool_id not in (INDEX_SNAPSHOT_TOOL_ID, INDEX_SERIES_TOOL_ID)
    ):
        return None
    try:
        envelope = json.loads(payload)
    except (TypeError, ValueError):
        return None
    if not isinstance(envelope, dict) or envelope.get("status") != "success":
        return None

    if tool_id == INDEX_SNAPSHOT_TOOL_ID:
        standardized = _standardize_index_rows(envelope.get("index_snapshot"), as_of)
        display_name = INDEX_SNAPSHOT_LABEL
    elif tool_id == INDEX_SERIES_TOOL_ID:
        series = _index_series(envelope, symbol, as_of)
        if not series:
            return None
        symbol = series[0]["symbol"]
        display_name = "基准指数日线"
        standardized = _from_records(series, as_of)
    else:
        standardized = _standardize_data(envelope.get("data"), as_of)
    if standardized is None:
        return None
    header, body = standardized
    bodies = _evidence_bodies(header, body, as_of)
    if bodies is None:
        return None
    original, excerpt_body = bodies
    full_content = "\n".join([*header, *original])
    excerpt = _fit_excerpt(header, excerpt_body)
    if not full_content or not excerpt:
        return None

    digest = hashlib.sha256(full_content.encode("utf-8")).hexdigest()
    sym = str(symbol).strip()
    day = str(as_of).strip()
    binding = "\x00".join((tool_id, sym, day, digest)).encode("utf-8")
    ref = "D" + hashlib.sha256(binding).hexdigest()[:8]

    label = " ".join(str(display_name or "").split())
    if not label or _is_unsafe(label):
        label = tool_id

    entry = {
        "ref": ref,
        "tool_id": tool_id,
        "label": label,
        "symbol": sym,
        "as_of": day,
        "sha256": digest,
        "excerpt": excerpt,
    }
    if tool_id == "daily_quotes":
        # 同一份载荷只解析一次，均值、RSI 与 MACD 共享完全相同的有效尾部。
        tail = _valid_daily_tail(
            envelope.get("data"), tool_id=tool_id, as_of=day, limit=DAILY_BARS_LIMIT,
        )
        if daily_stats := _stats_from_tail(tail):
            entry["daily_stats"] = daily_stats
        if rsi14 := _rsi14_from_tail(tail):
            entry["rsi14"] = rsi14
        if daily_bars := _daily_bars_from_tail(tail, envelope.get("data"), symbol=sym):
            entry["_daily_bars"] = daily_bars
            if macd := daily_macd(tail):
                entry["macd"] = macd
    if tool_id == "block_trade":
        # 必须从生成此编号的原始结果核验，不能以截断后的摘录计算逐笔合计。
        facts = build_block_facts(envelope, symbol=sym, as_of=day)
        if facts:
            entry["block_trade_facts"] = facts
    if tool_id == INDEX_SERIES_TOOL_ID:
        index_stats = _index_stats(series)
        if index_stats:
            entry["index_stats"] = index_stats
    return entry


def validate_data_citations(text: str, evidence: list[dict]) -> tuple[str, list[str]]:
    """校验报告中的数据证据引用。

    合法 [Dxxxxxxxx] 须命中 evidence 中的 ref；未知同格式编号从文本移除，
    [n] 与 Markdown 链接 [..](..) 不受影响。返回 (清理后文本, 按出现序去重的
    合法 ref 列表，不含方括号)；不会新增引用。
    """
    known = {
        entry.get("ref")
        for entry in evidence
        if isinstance(entry, dict) and isinstance(entry.get("ref"), str)
    }
    cited: list[str] = []
    seen: set[str] = set()

    def _replace(match: "re.Match[str]") -> str:
        ref = match.group(1)
        if ref in known:
            if ref not in seen:
                seen.add(ref)
                cited.append(ref)
            return match.group(0)
        return ""

    cleaned = _CITATION_RE.sub(_replace, text)
    return cleaned, cited


def _strip_internal_evidence_fields(entry: Any) -> Any:
    """持久化前剥离仅本次运行使用的内部字段，不修改调用方持有的原条目。"""
    if not isinstance(entry, dict):
        return entry
    return {key: value for key, value in entry.items() if key != "_daily_bars"}


def finalize_data_evidence(state: dict) -> None:
    """将本次预加载的证据附在报告上，不接受模型自报的快照或引用状态。

    各分析师仅能引用自己收到的记录。编号由工具、标的、截止日和内容共同决定，
    同一行情可在多个报告中分别出现。没有汇总节点的工作流也保留原始来源。
    运行时内部字段（_daily_bars）不进入持久化摘要，且不改写原证据条目。
    """
    grouped = state.pop("_data_evidence", {})
    summary = state.get("structured_summary")
    if not isinstance(summary, dict):
        if not grouped:
            return
        summary = {}
    else:
        summary = dict(summary)
    summary.pop("data_evidence", None)
    summary.pop("_daily_bars", None)
    evidence = [
        _strip_internal_evidence_fields(item)
        for entries in grouped.values()
        for item in entries
    ]
    if evidence:
        summary["data_evidence"] = evidence
    for field in ("analysis_summary", "investment_recommendation", "uncertainty"):
        if isinstance(summary.get(field), str):
            summary[field], _ = validate_data_citations(summary[field], evidence)
    if summary or isinstance(state.get("structured_summary"), dict):
        state["structured_summary"] = summary
