"""300750 真实日线从原始工具结果到分析师、下游与持久摘要的 MACD 口径。"""

import json

import pytest

from app.engine.orchestrator.agents import _format_daily_review_table
from app.engine.orchestrator.data_evidence import build_data_evidence, finalize_data_evidence
from app.engine.tools.builtin.calc import ema

# 同一标的复盘用的原始日线。多留一日，防止把涨跌幅的额外基期当作 EMA 初值。
_BARS = (
    ("2026-08-07", 388.07, 25519302),
    ("2026-08-10", 393.87, 23160930),
    ("2026-08-11", 390.4, 16299162),
    ("2026-08-12", 393.93, 20236434),
    ("2026-08-13", 396.3, 24429304),
    ("2026-08-14", 393.93, 15930154),
    ("2026-08-17", 399.98, 20399838),
    ("2026-08-18", 396.26, 16933180),
    ("2026-08-19", 389, 21157158),
    ("2026-08-20", 385, 17909645),
    ("2026-08-21", 391.15, 20449615),
    ("2026-08-24", 387.89, 13972968),
    ("2026-08-25", 376.73, 26064594),
    ("2026-08-26", 379, 20716240),
    ("2026-08-27", 373, 23373782),
    ("2026-08-28", 368.5, 26376977),
    ("2026-08-31", 363.55, 26242387),
    ("2026-09-01", 358.1, 19808688),
    ("2026-09-02", 348.29, 27806728),
    ("2026-09-03", 349.5, 26286404),
    ("2026-09-04", 351, 22738097),
    ("2026-09-07", 348.2, 24678820),
    ("2026-09-08", 335.49, 51955096),
    ("2026-09-09", 336.84, 39024000),
    ("2026-09-10", 338.06, 29118430),
    ("2026-09-11", 330.51, 27659996),
    ("2026-09-14", 337.11, 26184902),
    ("2026-09-15", 316.36, 48048297),
    ("2026-09-16", 305.48, 78716301),
    ("2026-09-17", 304.3, 34489561),
    ("2026-09-18", 301.95, 38071252),
    ("2026-09-21", 297.1, 49488323),
    ("2026-09-22", 304.63, 47381066),
    ("2026-09-23", 301, 24744055),
    ("2026-09-24", 293.5, 28008499),
    ("2026-09-28", 291.99, 33914360),
    ("2026-09-29", 286.8, 29875746),
    ("2026-09-30", 291.11, 29699471),
    ("2026-10-08", 286.75, 36682465),
    ("2026-10-09", 297.75, 54152671),
    ("2026-10-12", 298.38, 41706382),
    ("2026-10-13", 289.1, 40883532),
    ("2026-10-14", 280.12, 33459123),
    ("2026-10-15", 278.5, 41995232),
    ("2026-10-16", 277, 29742445),
    ("2026-10-19", 267.02, 31146043),
    ("2026-10-20", 259.08, 58855939),
    ("2026-10-21", 227.9, 138345203),
    ("2026-10-22", 220.41, 91935721),
    ("2026-10-23", 237.6, 111479879),
    ("2026-10-26", 238, 61920704),
    ("2026-10-27", 233, 37504953),
    ("2026-10-28", 229.14, 44387920),
    ("2026-10-29", 229.07, 37482175),
    ("2026-10-30", 232.92, 44152616),
    ("2026-11-02", 240.19, 52279321),
    ("2026-11-03", 249.32, 62350283),
    ("2026-11-04", 252.88, 56244087),
    ("2026-11-05", 264.06, 69351191),
    ("2026-11-06", 254.22, 57164793),
    ("2026-11-09", 248.64, 43512749),
)


def _records():
    return [
        {"trade_date": day, "symbol": "300750", "close": close, "volume": volume}
        for day, close, volume in _BARS
    ]


def _entry(rows):
    return build_data_evidence(
        tool_id="daily_quotes",
        display_name="日线行情",
        symbol="300750",
        as_of="2026-11-09",
        payload=json.dumps({"status": "success", "data": rows}),
    )


def test_public_history_start_dates_values_cross_and_persistence():
    rows = _records()
    entry = _entry(rows)
    macd = entry["macd"]
    assert macd == {
      "method": "ema_sma_seed_12_26_9_double", "samples": 60,
      "start_date": "2026-08-10", "dif_start_date": "2026-09-14", "signal_start_date": "2026-09-24",
      "previous": {"date": "2026-11-06", "dif": -15.1070, "dea": -20.7772, "histogram": 11.3404},
      "latest": {"date": "2026-11-09", "dif": -14.0755, "dea": -19.4369, "histogram": 10.7227},
      "last_cross": {"direction": "up", "previous_date": "2026-10-30", "date": "2026-11-02",
                     "previous_histogram": -0.3762, "histogram": 2.1388}
    }
    assert _entry(rows[1:])["macd"] == macd
    assert _entry(list(reversed(rows)))["macd"] == macd
    series = ",".join(str(row["close"]) for row in rows[1:])
    assert "249.5687" in ema(series, 12)
    assert "263.6442" in ema(series, 26)

    table = _format_daily_review_table([entry])
    for value in (
        "MACD", "12", "26", "9", "35", entry["ref"], "2026-08-10", "2026-09-14", "2026-09-24",
        "2026-11-06", "2026-11-09", "-14.0755", "-19.4369", "10.7227", "11.3404",
        "2026-10-30", "2026-11-02", "上穿", "-0.3762", "2.1388",
    ):
        assert value in table
    state = {"_data_evidence": {"market": [entry]}}
    finalize_data_evidence(state)
    published = state["structured_summary"]["data_evidence"][0]
    assert published["macd"] == macd and "_daily_bars" not in published


@pytest.mark.parametrize(
    "field, value",
    [
        ("period", "weekly"),
        ("trade_date", "2026-11-10"),
        ("trade_date", "2026-11-09"),
        ("close", None),
        ("volume", -1),
        ("symbol", "600519"),
    ],
)
def test_no_macd_for_invalid_tail_or_foreign_symbol(field, value):
    rows = _records()
    rows[-2][field] = value
    assert "macd" not in (_entry(rows) or {})


def test_no_silent_shortening_or_substitution():
    rows = _records()
    short = _entry(rows[-59:])
    assert "macd" not in short and "rsi14" in short
    assert "MACD" not in _format_daily_review_table([short])
    for row in rows:
        row["symbol"] = "600519"
    assert "macd" not in (_entry(rows) or {})
