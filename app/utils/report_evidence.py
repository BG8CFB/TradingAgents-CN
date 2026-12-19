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
