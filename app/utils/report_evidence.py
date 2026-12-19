"""在证据生成和旧快照导出两端执行相同的文本限制，不解析任意对象。"""

import math
import re
from datetime import date
from decimal import Decimal
from typing import Any

from app.utils.tool_markup import has_tool_markup

MAX_EXCERPT_CHARS = 1000

_UNSAFE_TEXT_RE = re.compile(
    r"(?i)(?:https?://|ftp://|www\.|password\s*[:=]|passwd\s*[:=]|api[_-]?key\s*[:=]"
    r"|secret\s*[:=]|authorization\s*[:=]|bearer\s+\S+|traceback \(most recent call last\)"
    r'|(?:token|cookie|credential|password|secret|authorization|api[_-]?key)["\x27]?\s*[:=]'
    r'|file "|exception:|获取失败)'
    r'|file://|<\s*/?[a-zA-Z][^>]*>|(?:^|\s)\w*(?:Error|Exception):|!\['
)


def is_unsafe_evidence_text(text: str) -> bool:
    """标识不应保留在本地数值证据里的链接、标记、凭据和错误上下文。"""
    return has_tool_markup(text) or bool(_UNSAFE_TEXT_RE.search(text))


def rsi14_value(gain: float, loss: float) -> float | None:
    """由两项非负的披露合计复算 RSI，超过八位小数、非有限或无变动则不展示。"""
    if not all(math.isfinite(n) and n >= 0 for n in (gain, loss)):
        return None
    up, down = (Decimal(str(n)).scaleb(8) for n in (gain, loss))
    if up != int(up) or down != int(down):
        return None
    total = int(up) + int(down)
    if not total:
        return None
    # 单位为万分之一，按整数余数四舍五入，避免浮点误差把相邻结果都判为有效。
    return ((int(up) * 1_000_000 + total // 2) // total) / 10_000


def parse_rsi14(raw: Any, as_of: Any) -> dict | None:
    """解析原始收盘简单 RSI 证据，日期、方法或合计无法按披露精度核对时返回空。"""
    if not isinstance(raw, dict) or raw.get("method") != "sma" or raw.get("periods") != 14:
        return None
    dates = (raw.get("base_date"), raw.get("start_date"), raw.get("end_date"), as_of)
    if not all(isinstance(s, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", s) for s in dates):
        return None
    try:
        base, start, end, cutoff = (date.fromisoformat(s) for s in dates)
    except ValueError:
        return None
    # 十四次变化至少要跨十四天，从首次变化到最后一次至少相隔十三天。
    if not base < start < end <= cutoff or (end - start).days < 13:
        return None
    numbers = (raw.get("gain_sum"), raw.get("loss_sum"), raw.get("value"))
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in numbers):
        return None
    try:
        gain, loss, value = map(float, numbers)
    except OverflowError:
        return None
    if not math.isfinite(gain + loss) or value != rsi14_value(gain, loss):
        return None
    return {
        "method": "sma", "periods": 14,
        "base_date": dates[0], "start_date": dates[1], "end_date": dates[2],
        "gain_sum": gain, "loss_sum": loss, "value": value,
    }


_MACD_METHOD = "ema_sma_seed_12_26_9_double"
_MACD_SAMPLES = 60
_MACD_HISTOGRAM_TOLERANCE = 0.00025 + 1e-9


def _macd_day(value: Any) -> str | None:
    """校验公历日期，保留可按字符串排序的 YYYY-MM-DD 格式。"""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return None
    try:
        date.fromisoformat(value)
    except ValueError:
        return None
    return value


def _macd_number(value: Any) -> float | None:
    """只读取已按四位小数披露的值，避免二次舍入把错误记录修饰成合法交叉。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    if not math.isfinite(number) or round(number, 4) != number:
        return None
    return number or 0.0


def _macd_point(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    day = _macd_day(raw.get("date"))
    dif, dea, histogram = (_macd_number(raw.get(key)) for key in ("dif", "dea", "histogram"))
    if day is None or dif is None or dea is None or histogram is None:
        return None
    # DIF、DEA 和双倍柱分别在最终展示时舍入，最大复算误差是五个半单位。
    if abs(histogram - 2 * (dif - dea)) > _MACD_HISTOGRAM_TOLERANCE:
        return None
    return {"date": day, "dif": dif, "dea": dea, "histogram": histogram}


def _macd_cross(raw: Any, signal_start: str, previous: dict, latest: dict) -> dict | None:
    """核对交叉方向、日期与最近两根已披露日线，缺少必要字段时不补值。"""
    if not isinstance(raw, dict):
        return None
    direction = raw.get("direction")
    before, after = _macd_day(raw.get("previous_date")), _macd_day(raw.get("date"))
    left, right = _macd_number(raw.get("previous_histogram")), _macd_number(raw.get("histogram"))
    if before is None or after is None or left is None or right is None:
        return None
    if not signal_start <= before < after <= latest["date"]:
        return None
    if not ((direction == "up" and left <= 0 < right) or (direction == "down" and left >= 0 > right)):
        return None
    # 末两根是相邻样本。末日交叉必须与两端逐一吻合，不能插入另一个交易日。
    if after == latest["date"]:
        if before != previous["date"] or left != previous["histogram"] or right != latest["histogram"]:
            return None
    elif after > previous["date"] or (after == previous["date"] and right != previous["histogram"]):
        return None
    elif any(right * point["histogram"] < 0 for point in (previous, latest)):
        # 若交叉后已出现相反符号的柱，较早的交叉不能称为最后一次。
        return None
    return {
        "direction": direction, "previous_date": before, "date": after,
        "previous_histogram": left, "histogram": right,
    }


def parse_macd(raw: Any, as_of: Any) -> dict | None:
    """校验日线 MACD 快照并返回可公开字段。无法按截止日核算时仅省略该指标。"""
    if not isinstance(raw, dict) or raw.get("method") != _MACD_METHOD:
        return None
    samples = raw.get("samples")
    if not isinstance(samples, (int, float)) or samples != _MACD_SAMPLES:
        return None
    cutoff = _macd_day(as_of)
    start = _macd_day(raw.get("start_date"))
    dif_start = _macd_day(raw.get("dif_start_date"))
    signal_start = _macd_day(raw.get("signal_start_date"))
    previous, latest = _macd_point(raw.get("previous")), _macd_point(raw.get("latest"))
    if cutoff is None or start is None or dif_start is None or signal_start is None:
        return None
    if previous is None or latest is None:
        return None
    if not start < dif_start < signal_start < previous["date"] < latest["date"] <= cutoff:
        return None

    result = {
        "method": _MACD_METHOD, "samples": _MACD_SAMPLES,
        "start_date": start, "dif_start_date": dif_start, "signal_start_date": signal_start,
        "previous": previous, "latest": latest,
    }
    if "last_cross" in raw:
        cross = _macd_cross(raw["last_cross"], signal_start, previous, latest)
        if cross is None:
            return None
        result["last_cross"] = cross
    elif previous["histogram"] * latest["histogram"] < 0:
        # 零可能来自舍入，只有严格异号才能断定缺了可核对的交叉。
        return None
    return result
