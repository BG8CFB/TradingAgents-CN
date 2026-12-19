"""使用首段均值初始化的分析用 EMA 与 MACD，保留中间精度到展示边界。"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

MACD_SAMPLES = 60
_FAST, _SLOW, _SIGNAL = 12, 26, 9
_FOUR_PLACES = Decimal("0.0001")


def ema_series(prices: list[Decimal], window: int) -> list[Decimal]:
    """按时间顺序计算从第 window 根起的 EMA，正窗口且样本充足才有值。"""
    if window <= 0:
        raise ValueError("EMA 窗口必须为正")
    if len(prices) < window:
        return []
    outputs = [sum(prices[:window]) / window]
    for price in prices[window:]:
        # 等价于 alpha=2/(window+1)，先合并分子避免恒价序列出现微小伪交叉。
        outputs.append((2 * price + (window - 1) * outputs[-1]) / (window + 1))
    return outputs


def _display(value: Decimal) -> float:
    rounded = value.quantize(_FOUR_PLACES, rounding=ROUND_HALF_UP)
    return float(rounded) if rounded else 0.0


def _last_cross(dates: list[str], bars: list[Decimal]) -> dict | None:
    """先用未舍入柱体找最近翻转。无法以四位数展示时不得改报更早的交叉。"""
    for index in range(len(bars) - 1, 0, -1):
        previous, current = bars[index - 1], bars[index]
        if not (previous <= 0 < current or previous >= 0 > current):
            continue
        if not _display(current):
            return None
        return {
            "direction": "up" if current > 0 else "down",
            "previous_date": dates[index - 1],
            "date": dates[index],
            "previous_histogram": _display(previous),
            "histogram": _display(current),
        }
    return None


def daily_macd(tail: list[tuple[date, float, float]]) -> dict | None:
    """从同股、已校验的升序日线尾部生成固定 60 根的 MACD 证据。

    输入为交易日、原始收盘、成交量。保留全部 35 个 DIF 用于信号线初始化与递推。
    样本不足或超出十进制展示精度时不提供该指标，不补行或改变区间。
    """
    if len(tail) < MACD_SAMPLES:
        return None
    rows = tail[-MACD_SAMPLES:]
    days = [day.isoformat() for day, _, _ in rows]
    closes = [Decimal(str(close)) for _, close, _ in rows]
    fast = ema_series(closes, _FAST)[_SLOW - _FAST :]
    slow = ema_series(closes, _SLOW)
    differences = [a - b for a, b in zip(fast, slow, strict=True)]
    signals = ema_series(differences, _SIGNAL)
    aligned = differences[_SIGNAL - 1 :]
    histograms = [2 * (dif - dea) for dif, dea in zip(aligned, signals, strict=True)]
    dates = days[-len(signals) :]

    def point(index: int) -> dict:
        return {
            "date": dates[index],
            "dif": _display(aligned[index]),
            "dea": _display(signals[index]),
            "histogram": _display(histograms[index]),
        }

    try:
        result = {
            "method": "ema_sma_seed_12_26_9_double",
            "samples": len(rows),
            "start_date": days[0],
            "dif_start_date": days[_SLOW - 1],
            "signal_start_date": dates[0],
            "previous": point(-2),
            "latest": point(-1),
        }
        if cross := _last_cross(dates, histograms):
            result["last_cross"] = cross
        return result
    except InvalidOperation:
        return None
