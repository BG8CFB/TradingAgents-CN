"""指数 20 期复核证据：真实纯函数 + 确定性等差序列，不触库不联网。"""

import hashlib
import re
from datetime import date, timedelta

from app.engine.orchestrator.agents import _format_daily_review_table
from app.engine.orchestrator.data_evidence import build_data_evidence
from app.engine.tools.common.tool_result import format_tool_result, success_result

SYMBOL, AS_OF = "000300.SH", "2026-11-10"
STAT_KEYS = {"days", "start_date", "end_date", "price_change"}
CHANGE_KEYS = {"base_date", "base_close", "end_close", "pct"}


def _weekdays(start: date, count: int) -> list[str]:
    days, cur = [], start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur.isoformat())
        cur += timedelta(days=1)
    return days


def _rows(count=21, start=date(2026, 10, 13), *, close=None):
    """无 volume 的指数日线；默认 close=100+i，21 个工作日止于 2026-11-10。"""
    days = _weekdays(start, count)
    return [
        {"symbol": SYMBOL, "trade_date": d, "close": float(100 + i) if close is None else close(i),
         "data_source": "test"} for i, d in enumerate(days)
    ]


def _evidence(rows, *, as_of=AS_OF):
    result = success_result(rows)
    result["index_symbol"] = SYMBOL
    return build_data_evidence(
        tool_id="market_quotes", display_name="指数行情", symbol=SYMBOL, as_of=as_of,
        payload=format_tool_result(result),
    )


def _excerpt_dates(ev):
    lines = [ln for ln in ev["excerpt"].splitlines() if ln.startswith(f"| {SYMBOL} |")]
    return [re.search(r"\d{4}-\d{2}-\d{2}", line).group() for line in lines]


def test_20_period_stats_exact_and_without_volume():
    ev = _evidence(_rows())
    assert ev is not None and "daily_stats" not in ev
    stats = ev["index_stats"]
    assert [s["days"] for s in stats] == [3, 5, 10, 20]
    for s in stats:
        assert set(s) == STAT_KEYS and set(s["price_change"]) == CHANGE_KEYS
        ch = s["price_change"]
        assert ch["base_date"] < s["start_date"] <= s["end_date"]
        assert ch["pct"] == round((ch["end_close"] / ch["base_close"] - 1) * 100, 4)
    assert stats[-1] == {
        "days": 20, "start_date": "2026-10-14", "end_date": "2026-11-10",
        "price_change": {"base_date": "2026-10-13", "base_close": 100.0,
                         "end_close": 120.0, "pct": 20.0},
    }
    assert "volume" not in str(stats).lower()


def test_order_completeness_and_descending_equivalence():
    short, tiny = _evidence(_rows(20)), _evidence(_rows(2))
    assert [s["days"] for s in short["index_stats"]] == [3, 5, 10]
    assert "index_stats" not in tiny
    asc, desc = _evidence(_rows()), _evidence(list(reversed(_rows())))
    assert desc["index_stats"] == asc["index_stats"]
    dates = _excerpt_dates(desc)
    assert dates == sorted(dates) and dates[-1] == "2026-11-10"


def test_rejects_snapshot_mixed_symbol_unordered_duplicate_future_and_holes():
    overview = success_result("三大指数概览")
    overview["index_snapshot"] = [
        {"symbol": s, "trade_date": AS_OF, "close": 3000.0 + i, "data_source": "test"}
        for i, s in enumerate(("000001.SH", "399001.SZ", "399006.SZ"))
    ]
    snap = build_data_evidence(
        tool_id="china_market", display_name="市场概览", symbol="000001",
        as_of=AS_OF, payload=format_tool_result(overview),
    )
    assert snap is not None and "index_stats" not in snap and "daily_stats" not in snap
    rows = _rows()
    rows[-1] = {"symbol": SYMBOL, "trade_date": AS_OF, "last_price": 4500.0, "data_source": "test"}
    assert _evidence(rows) is None
    rows = _rows()
    rows[10]["symbol"] = "000001.SH"
    assert _evidence(rows) is None
    rows = _rows()
    rows[1], rows[3] = rows[3], rows[1]
    unordered = _evidence(rows)
    assert unordered is not None and "index_stats" not in unordered
    rows = _rows()
    rows[2]["trade_date"] = rows[1]["trade_date"]
    assert _evidence(rows) is None
    rows = _rows()
    rows[-1]["trade_date"] = "2026-11-11"
    assert _evidence(rows) is None
    rows = _rows()
    del rows[10]["close"]
    assert _evidence(rows) is None


def test_extreme_positive_prices_and_invalid_closes():
    for scale in (1e-300, 1e300):
        ev = _evidence(_rows(close=lambda i, s=scale: s * (i + 1)))
        change = ev["index_stats"][-1]["price_change"]
        assert change["base_close"] > 0 and change["pct"] == 2000.0
    for bad in (0.0, -1.0, float("inf"), float("nan"), 10**400):
        rows = _rows()
        rows[-1]["close"] = bad
        assert _evidence(rows) is None


def test_excerpt_latest_rows_and_ref_binds_all_rows_not_stats():
    rows = _rows(65, start=date(2026, 8, 3))
    ev = _evidence(rows)
    stats = ev["index_stats"]
    assert [s["days"] for s in stats] == [3, 5, 10, 20, 60]
    wide = stats[-1]["price_change"]
    assert wide["base_date"] == rows[-61]["trade_date"] and wide["end_close"] == 164.0
    dates = _excerpt_dates(ev)
    assert dates == sorted(dates) and dates[-1] == rows[-1]["trade_date"]
    assert rows[0]["trade_date"] not in ev["excerpt"]
    lines = ["| symbol | trade_date | close | data_source |", "| --- | --- | --- | --- |"]
    lines += [f"| {SYMBOL} | {r['trade_date']} | {r['close']} | test |" for r in rows]
    digest = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
    binding = "\x00".join(("market_quotes", SYMBOL, AS_OF, digest)).encode("utf-8")
    assert ev["sha256"] == digest
    assert ev["ref"] == "D" + hashlib.sha256(binding).hexdigest()[:8]


def test_review_table_shows_base_end_points_and_20_period_change():
    ev = _evidence(_rows())
    table = _format_daily_review_table([ev])
    rows = [
        line for line in table.splitlines()
        if ev["ref"] in line and re.search(r"(?<!\d)20(?!\d)", line) and "20.0000%" in line
    ]
    assert len(rows) == 1
    for token in (SYMBOL, "2026-10-13", "2026-11-10", "100.0", "120.0", "20.0000%"):
        assert token in rows[0]
