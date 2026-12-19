"""日线证据简单平均 RSI(14) 的窗口、边界与字段契约。"""

import json
from datetime import date, timedelta

import pytest

from app.engine.orchestrator.data_evidence import (
    build_data_evidence,
    compute_daily_stats,
    compute_rsi14,
)
from app.engine.tools.common.tool_result import format_tool_result, success_result

AS_OF = "2024-01-08"
SYMBOL = "000001.SZ"
# 基准 2023-12-25，14 次变动跨年到 2024-01-08：涨 20（3+2+5+1+4+2+3），跌 18（1+4+2+1+3+2+5）。
EXACT_CLOSES = [
    100.0, 103.0, 102.0, 104.0, 100.0, 105.0, 103.0, 104.0,
    103.0, 107.0, 104.0, 106.0, 104.0, 107.0, 102.0,
]
EXPECTED_RSI14 = {
    "method": "sma",
    "periods": 14,
    "base_date": "2023-12-25",
    "start_date": "2023-12-26",
    "end_date": "2024-01-08",
    "gain_sum": 20.0,
    "loss_sum": 18.0,
    "value": 52.6316,
}


def _rows_from_closes(closes, *, start=date(2023, 12, 25), symbol=SYMBOL):
    return [
        {
            "symbol": symbol,
            "trade_date": (start + timedelta(days=idx)).isoformat(),
            "close": float(close),
            "volume": 100.0,
        }
        for idx, close in enumerate(closes)
    ]


def _payload(rows) -> str:
    return format_tool_result(success_result(json.dumps(rows)))


def _evidence(rows, *, tool_id="daily_quotes", as_of=AS_OF, payload=None):
    return build_data_evidence(
        tool_id=tool_id,
        display_name="日线行情",
        symbol=SYMBOL,
        as_of=as_of,
        payload=_payload(rows) if payload is None else payload,
    )


def test_analyst_preload_uses_verified_simple_rsi_and_its_dates():
    from app.engine.orchestrator.agents import _format_daily_review_table

    ev = _evidence(_rows_from_closes(EXACT_CLOSES))
    prompt = _format_daily_review_table([ev])
    for text in ("原始收盘", "简单平均", "RSI(14)", "基日 2023-12-25",
                 "2023-12-26 至 2024-01-08", "上涨合计 20", "下跌绝对额合计 18", "52.6316"):
        assert text in prompt
    assert f"[{ev['ref']}] {SYMBOL}" in prompt
    for bad in (None, {**EXPECTED_RSI14, "value": 99}, {**EXPECTED_RSI14, "method": "ema"}):
        assert "RSI(14)" not in _format_daily_review_table([{**ev, "rsi14": bad}])
    assert "RSI(14)" not in _format_daily_review_table([{**ev, "tool_id": "market_quotes"}])


class TestRsi14Exact:
    def test_decimal_ties_round_half_up_using_disclosed_sums(self):
        # 100 × 1/128 = 0.78125，正好在四位小数的分界线上。
        rows = _rows_from_closes([200, 201] + [74] * 13)
        rsi = _evidence(rows)["rsi14"]
        assert (rsi["gain_sum"], rsi["loss_sum"], rsi["value"]) == (1, 127, 0.7813)

        tiny_gain = _evidence(_rows_from_closes([100] + [100.000000005] * 14))["rsi14"]
        assert tiny_gain["gain_sum"] == 0.00000001
        assert tiny_gain["value"] == 100

    def test_exact_values_and_strict_fields_across_year_boundary(self):
        ev = _evidence(_rows_from_closes(EXACT_CLOSES))
        assert ev is not None
        assert ev["rsi14"] == EXPECTED_RSI14
        assert set(ev["rsi14"]) == {
            "method",
            "periods",
            "base_date",
            "start_date",
            "end_date",
            "gain_sum",
            "loss_sum",
            "value",
        }
        assert ev["rsi14"]["base_date"] < ev["rsi14"]["start_date"] < ev["rsi14"]["end_date"]
        assert ev["rsi14"]["end_date"] <= ev["as_of"]

    def test_daily_stats_structure_and_tail_helper_unchanged(self):
        rows = _rows_from_closes(EXACT_CLOSES)
        ev = _evidence(rows)
        assert ev is not None
        assert [item["days"] for item in ev["daily_stats"]] == [3, 5, 10]
        for stat in ev["daily_stats"]:
            assert "rsi" not in json.dumps(stat)
            assert set(stat) <= {
                "days",
                "start_date",
                "end_date",
                "mean_close",
                "mean_volume",
                "latest_volume",
                "latest_volume_ratio",
                "price_change",
            }
        data = json.loads(_payload(rows))["data"]
        assert compute_daily_stats(data, tool_id="daily_quotes", as_of=AS_OF) == ev["daily_stats"]

    def test_direct_list_and_json_string_inputs_match(self):
        rows = _rows_from_closes(EXACT_CLOSES)
        data = json.loads(_payload(rows))["data"]
        assert compute_rsi14(data, tool_id="daily_quotes", as_of=AS_OF) == EXPECTED_RSI14
        assert compute_rsi14(json.dumps(rows), tool_id="daily_quotes", as_of=AS_OF) == EXPECTED_RSI14

    def test_fully_descending_records_produce_identical_rsi(self):
        rows = _rows_from_closes(EXACT_CLOSES)
        ascending = _evidence(rows)
        descending = _evidence(list(reversed(rows)))
        assert ascending["rsi14"] == descending["rsi14"] == EXPECTED_RSI14


class TestRsi14Boundaries:
    def test_single_sided_up_is_100(self):
        ev = _evidence(_rows_from_closes([10.0 + idx for idx in range(15)]))
        rsi = ev["rsi14"]
        assert rsi["gain_sum"] == 14.0
        assert rsi["loss_sum"] == 0.0
        assert rsi["value"] == 100.0

    def test_single_sided_down_is_0(self):
        ev = _evidence(_rows_from_closes([100.0 - idx for idx in range(15)]))
        rsi = ev["rsi14"]
        assert rsi["gain_sum"] == 0.0
        assert rsi["loss_sum"] == 14.0
        assert rsi["value"] == 0.0

    def test_all_flat_omits_rsi(self):
        ev = _evidence(_rows_from_closes([10.0] * 15))
        assert ev is not None
        assert "rsi14" not in ev

    def test_insufficient_precision_omits_rsi(self):
        closes = [1.0 + idx * 1e-10 for idx in range(15)]
        ev = _evidence(_rows_from_closes(closes))
        assert ev is not None
        assert "rsi14" not in ev

    def test_sums_kept_to_eight_decimals(self):
        closes = [100.0]
        for idx in range(14):
            closes.append(closes[-1] + (0.123456784 if idx % 2 == 0 else -0.123456784))
        rsi = _evidence(_rows_from_closes(closes))["rsi14"]
        assert rsi["gain_sum"] == 0.86419749
        assert rsi["loss_sum"] == 0.86419749
        assert rsi["value"] == 50.0

    def test_fourteen_rows_without_base_close_omits_rsi(self):
        ev = _evidence(_rows_from_closes(EXACT_CLOSES[:14]))
        assert ev is not None
        assert "rsi14" not in ev
        assert [item["days"] for item in ev["daily_stats"]] == [3, 5, 10]

    def test_future_record_rejects_rsi(self):
        rows = _rows_from_closes(EXACT_CLOSES)
        ev = _evidence(rows, as_of="2024-01-07")
        assert ev is not None
        assert "rsi14" not in ev

    def test_multiple_symbols_reject_rsi(self):
        rows = _rows_from_closes(EXACT_CLOSES)
        rows[0]["symbol"] = "600000.SH"
        ev = _evidence(rows)
        assert ev is not None
        assert "rsi14" not in ev

    def test_unordered_or_duplicate_dates_reject_rsi(self):
        rows = _rows_from_closes(EXACT_CLOSES)
        duplicated = [dict(row) for row in rows]
        duplicated[-1]["trade_date"] = duplicated[-2]["trade_date"]
        assert "rsi14" not in _evidence(duplicated)

        unordered = [dict(row) for row in rows]
        unordered[3], unordered[4] = unordered[4], unordered[3]
        assert "rsi14" not in _evidence(unordered)

    @pytest.mark.parametrize(
        "bad_row",
        [
            {"symbol": SYMBOL, "trade_date": "2024-01-09", "close": float("nan"), "volume": 100.0},
            {"symbol": SYMBOL, "trade_date": "2024-01-09", "close": float("inf"), "volume": 100.0},
            {"symbol": SYMBOL, "trade_date": "2024-01-09", "close": "bad", "volume": 100.0},
            {"symbol": SYMBOL, "trade_date": "2024-01-09", "close": 0.0, "volume": 100.0},
            {"symbol": SYMBOL, "trade_date": "2024-01-09", "close": -1.0, "volume": 100.0},
            {"symbol": SYMBOL, "trade_date": "2024-01-09", "close": 10.0, "volume": -1.0},
            {"symbol": SYMBOL, "trade_date": "2024-01-09", "volume": 100.0},
            {"symbol": SYMBOL, "trade_date": "2024-02-30", "close": 10.0, "volume": 100.0},
            {"symbol": SYMBOL, "trade_date": "2024-01-09", "close": 10.0, "volume": 100.0, "period": "weekly"},
            {"symbol": SYMBOL, "trade_date": "2024-01-09", "close": 10**400, "volume": 100.0},
        ],
    )
    def test_invalid_tail_row_breaks_without_skipping(self, bad_row):
        rows = _rows_from_closes(EXACT_CLOSES)
        rows.append(bad_row)
        ev = _evidence(rows)
        assert ev is not None
        assert "rsi14" not in ev

    def test_invalid_row_before_short_tail_not_spliced(self):
        early = _rows_from_closes(EXACT_CLOSES)
        bad = {"symbol": SYMBOL, "trade_date": "2024-01-09", "volume": 100.0}  # 缺 close
        late = _rows_from_closes([60.0, 61.0, 62.0], start=date(2024, 1, 10))
        ev = _evidence(early + [bad] + late, as_of="2024-01-12")
        assert ev is not None
        assert "rsi14" not in ev
        assert [item["days"] for item in ev["daily_stats"]] == [3]

    def test_non_daily_tool_and_non_record_payload_skip_rsi(self):
        rows = _rows_from_closes(EXACT_CLOSES)
        indicators = _evidence(rows, tool_id="daily_indicators")
        assert indicators is not None and "rsi14" not in indicators
        markdown = (
            "| trade_date | close | volume |\n| --- | --- | --- |\n"
            "| 2024-01-08 | 10.0 | 100 |"
        )
        text_ev = _evidence(
            rows,
            payload=format_tool_result(success_result(markdown)),
        )
        assert text_ev is not None and "rsi14" not in text_ev
        assert compute_rsi14(rows, tool_id="money_flow", as_of=AS_OF) is None
