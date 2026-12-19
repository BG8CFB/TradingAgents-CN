"""日线统计窗口、无效行、排序和证据摘要的边界。"""

import hashlib
import json
from datetime import date, timedelta

import pytest

from app.engine.orchestrator.data_evidence import build_data_evidence, compute_daily_stats
from app.engine.tools.common.tool_result import (
    error_result,
    format_tool_result,
    no_data_result,
    success_result,
)

AS_OF = "2024-03-05"


def _rows(count: int = 65, *, symbol: str = "000001.SZ", start: date = date(2024, 1, 1)):
    """65 根递增标准日线：close=i+1，volume=(i+1)*100，便于手算。"""
    return [
        {
            "symbol": symbol,
            "trade_date": (start + timedelta(days=idx)).isoformat(),
            "close": float(idx + 1),
            "volume": float((idx + 1) * 100),
        }
        for idx in range(count)
    ]


def _payload(rows) -> str:
    return format_tool_result(success_result(json.dumps(rows)))


def _evidence(rows=None, *, tool_id="daily_quotes", as_of=AS_OF, payload=None):
    return build_data_evidence(
        tool_id=tool_id,
        display_name="日线行情",
        symbol="000001.SZ",
        as_of=as_of,
        payload=_payload(rows if rows is not None else _rows()) if payload is None else payload,
    )


class TestDailyStats:
    def test_computes_all_windows_with_hand_calculated_values(self):
        ev = _evidence()
        assert ev is not None
        stats = {item["days"]: item for item in ev["daily_stats"]}
        assert list(stats) == [3, 5, 10, 20, 60]
        assert stats[3] == {
            "days": 3,
            "start_date": "2024-03-03",
            "end_date": "2024-03-05",
            "mean_close": 64.0,
            "mean_volume": 6400.0,
            "latest_volume": 6500.0,
            "latest_volume_ratio": 1.0156,
            "price_change": {
                "base_date": "2024-03-02", "base_close": 62.0, "end_close": 65.0, "pct": 4.8387,
            },
        }
        assert stats[5]["mean_close"] == 63.0
        assert stats[5]["mean_volume"] == 6300.0
        assert stats[5]["latest_volume_ratio"] == 1.0317
        assert stats[10]["mean_close"] == 60.5
        assert stats[10]["mean_volume"] == 6050.0
        assert stats[10]["latest_volume_ratio"] == 1.0744
        assert stats[20]["mean_close"] == 55.5
        assert stats[20]["mean_volume"] == 5550.0
        assert stats[20]["latest_volume_ratio"] == 1.1712
        assert stats[60]["start_date"] == "2024-01-06"
        assert stats[60]["end_date"] == "2024-03-05"
        assert stats[60]["mean_close"] == 35.5
        assert stats[60]["mean_volume"] == 3550.0
        assert stats[60]["latest_volume"] == 6500.0
        assert stats[60]["latest_volume_ratio"] == 1.831

    def test_change_requires_one_more_close_than_mean(self):
        rows = _rows(60)
        full = _evidence(rows)["daily_stats"]
        assert full[-1]["days"] == 60 and "price_change" not in full[-1]
        assert full[-2]["price_change"]["base_date"] == "2024-02-09"
        assert full[-2]["price_change"]["pct"] == 50.0
        rows = _rows(61)
        rows[0]["close"] = 100.0
        window = _evidence(rows)["daily_stats"][-1]
        assert window["price_change"]["pct"] == -39.0
        rows[0]["close"] = 0
        assert "price_change" not in _evidence(rows)["daily_stats"][-1]

    def test_fully_descending_records_produce_identical_stats(self):
        ascending = _evidence(_rows())
        descending = _evidence(list(reversed(_rows())))
        assert ascending["daily_stats"] == descending["daily_stats"]

    def test_direct_list_data_is_supported(self):
        payload = format_tool_result(success_result(_rows()))
        assert '"data": [' in payload
        ev = _evidence(payload=payload)
        assert ev is not None
        assert [item["days"] for item in ev["daily_stats"]] == [3, 5, 10, 20, 60]

    def test_partial_history_only_emits_complete_windows(self):
        ev = _evidence(_rows(19))
        assert [item["days"] for item in ev["daily_stats"]] == [3, 5, 10]
        short = _evidence(_rows(2))
        assert short is not None and "daily_stats" not in short

    def test_zero_mean_volume_yields_none_ratio(self):
        rows = _rows(3)
        for row in rows:
            row["volume"] = 0
        stats = compute_daily_stats(
            json.loads(_payload(rows))["data"], tool_id="daily_quotes", as_of=AS_OF
        )
        assert stats[-1]["mean_volume"] == 0.0
        assert stats[-1]["latest_volume"] == 0.0
        assert stats[-1]["latest_volume_ratio"] is None

    def test_missing_field_window_not_spliced_across_invalid_row(self):
        early = _rows(50)
        bad = {"symbol": "000001.SZ", "trade_date": "2024-02-20", "volume": 100.0}  # 缺 close
        tail = [
            {
                "symbol": "000001.SZ",
                "trade_date": d,
                "close": float(i + 10),
                "volume": float(i + 1000),
            }
            for i, d in enumerate(["2024-02-21", "2024-02-22", "2024-02-23", "2024-02-24"])
        ]
        ev = _evidence(early + [bad] + tail)
        assert ev is not None
        assert [item["days"] for item in ev["daily_stats"]] == [3]
        assert ev["daily_stats"][0]["start_date"] == "2024-02-22"
        assert ev["daily_stats"][0]["end_date"] == "2024-02-24"

    @pytest.mark.parametrize(
        "bad_row",
        [
            {"trade_date": "2024-03-05", "close": 10.0, "volume": -1.0},
            {"trade_date": "2024-03-05", "close": 10.0, "volume": float("inf")},
            {"trade_date": "2024-03-05", "close": float("nan"), "volume": 10.0},
            {"trade_date": "2024-03-05", "close": "bad", "volume": 10.0},
            {"trade_date": "2024-03-05", "close": -1.0, "volume": 10.0},
            {"trade_date": "2024-03-05", "close": 10**400, "volume": 10.0},
            {"trade_date": "2024-02-30", "close": 10.0, "volume": 10.0},
            {"trade_date": "2024-03-05", "close": 10.0, "volume": 10.0, "period": "weekly"},
        ],
    )
    def test_invalid_tail_row_breaks_windows_without_skipping(self, bad_row):
        rows = _rows(20)
        rows.append(bad_row)
        ev = _evidence(rows)
        assert ev is not None
        assert "daily_stats" not in ev

    def test_date_after_as_of_rejects_stats(self):
        rows = _rows(10)  # 截至 2024-01-10，晚于 as_of 2024-01-05
        ev = _evidence(rows, as_of="2024-01-05")
        assert ev is not None
        assert "daily_stats" not in ev
        assert "2024-01-05" in ev["excerpt"]
        assert "2024-01-06" not in ev["excerpt"]
        assert "2024-01-10" not in ev["excerpt"]

    def test_duplicate_or_unordered_dates_reject_stats(self):
        duplicated = _rows(5)
        duplicated[2]["trade_date"] = duplicated[1]["trade_date"]
        assert "daily_stats" not in _evidence(duplicated)

        unordered = _rows(5)
        unordered[1], unordered[3] = unordered[3], unordered[1]
        assert "daily_stats" not in _evidence(unordered)

    def test_multiple_symbols_reject_stats(self):
        rows = _rows(5)
        rows[0]["symbol"] = "600000.SH"
        assert "daily_stats" not in _evidence(rows)

    def test_non_daily_tool_and_non_standard_payloads_unaffected(self):
        rows = _rows()
        indicators = _evidence(rows, tool_id="daily_indicators")
        assert indicators is not None and "daily_stats" not in indicators

        markdown = "| trade_date | close | volume |\n| --- | --- | --- |\n| 2024-03-05 | 10.0 | 100 |"
        text_ev = _evidence(payload=format_tool_result(success_result(markdown)))
        assert text_ev is not None and "daily_stats" not in text_ev
        assert _evidence(payload=format_tool_result(no_data_result(message="无"))) is None
        assert _evidence(payload=format_tool_result(error_result("DATA_FETCH_ERROR", "x"))) is None

    def test_fingerprint_and_existing_fields_unchanged(self):
        ev = _evidence()
        lines = ["| symbol | trade_date | close | volume |", "| --- | --- | --- | --- |"]
        lines.extend(
            f"| 000001.SZ | {row['trade_date']} | {row['close']} | {row['volume']} |"
            for row in _rows()
        )
        digest = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
        assert ev["sha256"] == digest
        binding = "\x00".join(("daily_quotes", "000001.SZ", AS_OF, digest)).encode("utf-8")
        assert ev["ref"] == "D" + hashlib.sha256(binding).hexdigest()[:8]
        expected_fields = {"ref", "tool_id", "label", "symbol", "as_of", "sha256", "excerpt", "daily_stats"}
        assert expected_fields <= set(ev)
        assert "daily_stats" not in ev["excerpt"]
