"""AKShare CN 公司行动（巨潮实施明细）适配与候选/窗口纯函数测试。

适配案例使用真实实施公告口径：300750 的 2023 年度与特别分红同日
（20.11 + 30.17 = 50.28 元/10 股，实施公告日 2024-04-23）、2025 年
年度与特别同日（21.78 + 47.79 = 69.57 元/10 股，实施公告日 2026-04-15）。
本文件不发起网络请求、不使用 mock 或桩；外网与隔离 Mongo 由主控验证。
"""

import asyncio
from datetime import date, timedelta

import pandas as pd
import pytest

from app.data.sources.base.exceptions import DataFormatError, EmptyResultError
from app.data.sources.cn import corporate_actions as cn_actions
from app.data.sources.cn.akshare.adapter import AKShareCNAdapter
from app.data.sources.cn.akshare.api import corporate_actions as api

SOURCE = "akshare"
ANCHOR = date(2026, 12, 19)


def _adapter() -> AKShareCNAdapter:
    return AKShareCNAdapter()


def _row(**overrides):
    row = {
        "symbol": "300750",
        "实施方案公告日期": date(2024, 4, 23),
        "分红类型": "年度分红",
        "送股比例": float("nan"),
        "转增比例": float("nan"),
        "派息比例": 20.11,
        "股权登记日": date(2024, 4, 29),
        "除权日": date(2024, 4, 30),
        "派息日": date(2024, 4, 30),
        "股份到账日": float("nan"),
        "实施方案分红说明": "每10股派20.11元",
        "报告时间": "2023年报",
    }
    row.update(overrides)
    return row


class TestAdaptAkshareCorporateActions:
    def test_same_day_annual_and_special_cash_summed(self):
        df = pd.DataFrame(
            [
                _row(分红类型="年度分红", 派息比例=20.11),
                _row(分红类型="特别分红", 派息比例=30.17),
            ]
        )
        records = _adapter().adapt_corporate_actions(df)
        assert len(records) == 1
        record = records[0]
        assert (record.symbol, record.market, record.data_source) == (
            "300750",
            "CN",
            SOURCE,
        )
        assert record.action_type == "cash_dividend"
        assert record.currency == "CNY"
        assert record.amount == 5.028
        assert type(record.amount) is float
        assert (record.ex_date, record.record_date, record.pay_date) == (
            "2024-04-30",
            "2024-04-29",
            "2024-04-30",
        )
        assert record.announce_date == "2024-04-23"
        components = {item["distribution"]: item for item in record.components}
        assert set(components) == {"年度分红", "特别分红"}
        assert components["年度分红"]["per_share"] == 2.011
        assert components["特别分红"]["per_share"] == 3.017
        for item in components.values():
            assert type(item["per_share"]) is float
            assert item["report_period"] == "2023年报"
            assert item["announce_date"] == "2024-04-23"

    def test_same_day_2025_annual_and_special_cash_summed(self):
        df = pd.DataFrame(
            [
                _row(
                    分红类型="年度分红",
                    派息比例=21.78,
                    报告时间="2025年报",
                    实施方案公告日期=date(2026, 4, 15),
                    股权登记日=date(2026, 4, 15),
                    除权日=date(2026, 4, 16),
                    派息日=date(2026, 4, 16),
                ),
                _row(
                    分红类型="特别分红",
                    派息比例=47.79,
                    报告时间="2025年报",
                    实施方案公告日期=date(2026, 4, 15),
                    股权登记日=date(2026, 4, 15),
                    除权日=date(2026, 4, 16),
                    派息日=date(2026, 4, 16),
                ),
            ]
        )
        records = _adapter().adapt_corporate_actions(df)
        assert len(records) == 1
        assert records[0].amount == 6.957
        assert records[0].ex_date == "2026-04-16"
        assert records[0].announce_date == "2026-04-15"

    def test_bonus_and_transfer_ratios_per_ten_shares_to_per_share(self):
        df = pd.DataFrame(
            [
                _row(
                    送股比例=2.0,
                    转增比例=3.0,
                    派息比例=float("nan"),
                    股份到账日=date(2024, 5, 8),
                )
            ]
        )
        records = _adapter().adapt_corporate_actions(df)
        by_type = {record.action_type: record for record in records}
        assert sorted(by_type) == ["bonus_issue", "capital_transfer"]
        bonus = by_type["bonus_issue"]
        assert (bonus.ratio_from, bonus.ratio_to) == (1.0, 1.2)
        assert bonus.pay_date == "2024-05-08"
        assert bonus.components[0]["per_share"] == 0.2
        assert type(bonus.components[0]["per_share"]) is float
        transfer = by_type["capital_transfer"]
        assert (transfer.ratio_from, transfer.ratio_to) == (1.0, 1.3)
        assert transfer.pay_date == "2024-05-08"
        assert transfer.components[0]["per_share"] == 0.3
        assert type(transfer.components[0]["per_share"]) is float

    def test_cash_and_stock_pay_dates_stay_separate(self):
        df = pd.DataFrame(
            [
                _row(
                    派息比例=5.0,
                    送股比例=1.0,
                    派息日=date(2024, 4, 30),
                    股份到账日=date(2024, 5, 8),
                )
            ]
        )
        by_type = {
            record.action_type: record
            for record in _adapter().adapt_corporate_actions(df)
        }
        assert by_type["cash_dividend"].pay_date == "2024-04-30"
        assert by_type["bonus_issue"].pay_date == "2024-05-08"

    def test_zero_ratios_produce_no_event(self):
        df = pd.DataFrame(
            [_row(派息比例=0, 送股比例=0, 转增比例=0, 派息日=float("nan"))]
        )
        assert _adapter().adapt_corporate_actions(df) == []

    def test_duplicate_rows_do_not_double_amount(self):
        df = pd.DataFrame([_row(), _row()])
        records = _adapter().adapt_corporate_actions(df)
        assert len(records) == 1
        assert records[0].amount == 2.011
        assert len(records[0].components) == 1

    def test_empty_input_returns_empty(self):
        assert _adapter().adapt_corporate_actions(pd.DataFrame()) == []

    def test_missing_required_column_rejected(self):
        df = pd.DataFrame([_row()]).drop(columns=["派息比例"])
        with pytest.raises(DataFormatError, match="缺少必要列"):
            _adapter().adapt_corporate_actions(df)

    def test_missing_required_dates_and_text_rejected(self):
        with pytest.raises(DataFormatError, match="除权日"):
            _adapter().adapt_corporate_actions(
                pd.DataFrame([_row(除权日=float("nan"))])
            )
        with pytest.raises(DataFormatError, match="实施方案公告日期"):
            _adapter().adapt_corporate_actions(
                pd.DataFrame([_row(实施方案公告日期=float("nan"))])
            )
        with pytest.raises(DataFormatError, match="报告时间"):
            _adapter().adapt_corporate_actions(
                pd.DataFrame([_row(报告时间=float("nan"))])
            )
        with pytest.raises(DataFormatError, match="分红类型"):
            _adapter().adapt_corporate_actions(
                pd.DataFrame([_row(分红类型=float("nan"))])
            )

    def test_bad_numbers_symbol_and_dates_rejected(self):
        with pytest.raises(DataFormatError):
            _adapter().adapt_corporate_actions(
                pd.DataFrame([_row(派息比例="not-a-number")])
            )
        with pytest.raises(DataFormatError, match="不得为负"):
            _adapter().adapt_corporate_actions(
                pd.DataFrame([_row(派息比例=-1.0)])
            )
        with pytest.raises(DataFormatError, match="symbol"):
            _adapter().adapt_corporate_actions(pd.DataFrame([_row(symbol="3007500")]))
        with pytest.raises(DataFormatError):
            _adapter().adapt_corporate_actions(
                pd.DataFrame([_row(除权日="2024-02-30")])
            )

    def test_record_after_ex_and_pay_before_ex_rejected(self):
        with pytest.raises(DataFormatError, match="登记日"):
            _adapter().adapt_corporate_actions(
                pd.DataFrame([_row(股权登记日=date(2024, 5, 1))])
            )
        with pytest.raises(DataFormatError, match="到账日"):
            _adapter().adapt_corporate_actions(
                pd.DataFrame([_row(派息日=date(2024, 4, 29))])
            )

    def test_special_dividend_without_report_period_allowed(self):
        df = pd.DataFrame(
            [
                _row(
                    symbol="600519",
                    分红类型="特别分红",
                    报告时间=float("nan"),
                    派息比例=191.06,
                    实施方案公告日期=date(2023, 12, 14),
                    股权登记日=date(2023, 12, 19),
                    除权日=date(2023, 12, 20),
                    派息日=date(2023, 12, 20),
                )
            ]
        )
        records = _adapter().adapt_corporate_actions(df)
        assert len(records) == 1
        record = records[0]
        assert record.symbol == "600519"
        assert record.action_type == "cash_dividend"
        assert record.amount == 19.106
        assert type(record.amount) is float
        component = record.components[0]
        assert component["report_period"] is None
        assert component["distribution"] == "特别分红"
        assert component["per_share"] == 19.106

    def test_restructuring_transfer_without_report_period_allowed(self):
        df = pd.DataFrame(
            [
                _row(
                    symbol="600519",
                    分红类型="股改分红",
                    报告时间=float("nan"),
                    派息比例=float("nan"),
                    送股比例=float("nan"),
                    转增比例=10.0,
                    实施方案公告日期=date(2006, 5, 17),
                    股权登记日=date(2006, 5, 18),
                    除权日=date(2006, 5, 19),
                    派息日=float("nan"),
                )
            ]
        )
        records = _adapter().adapt_corporate_actions(df)
        assert len(records) == 1
        record = records[0]
        assert record.symbol == "600519"
        assert record.action_type == "capital_transfer"
        assert (record.ratio_from, record.ratio_to) == (1.0, 2.0)
        component = record.components[0]
        assert component["report_period"] is None
        assert component["distribution"] == "股改分红"

    def test_same_day_non_periodic_duplicates_dedup(self):
        row = _row(
            symbol="600519",
            分红类型="特别分红",
            报告时间=float("nan"),
            派息比例=219.1,
            实施方案公告日期=date(2022, 12, 21),
            股权登记日=date(2022, 12, 26),
            除权日=date(2022, 12, 27),
            派息日=date(2022, 12, 27),
        )
        records = _adapter().adapt_corporate_actions(pd.DataFrame([row, row]))
        assert len(records) == 1
        assert records[0].amount == 21.91
        assert len(records[0].components) == 1
        assert records[0].components[0]["report_period"] is None
        assert records[0].components[0]["distribution"] == "特别分红"

    def test_non_exempt_distribution_still_requires_report_period(self):
        with pytest.raises(DataFormatError, match="报告时间"):
            _adapter().adapt_corporate_actions(
                pd.DataFrame(
                    [_row(分红类型="中期分红", 报告时间=float("nan"))]
                )
            )


class TestCorporateActionsRequestBoundary:
    def test_single_symbol_allows_full_history_dates(self):
        assert cn_actions.resolve_window(
            "300750", None, None, anchor=ANCHOR, initial_days=14, source=SOURCE
        ) == (False, None, ANCHOR)
        assert cn_actions.resolve_window(
            "300750",
            "1970-01-01",
            "2099-12-31",
            anchor=ANCHOR,
            initial_days=14,
            source=SOURCE,
        ) == (False, None, ANCHOR)

    @pytest.mark.parametrize("symbol", [None, "__all__", ""])
    def test_batch_missing_start_uses_initial_days_including_today(self, symbol):
        is_batch, start, end = cn_actions.resolve_window(
            symbol,
            None,
            "2099-12-31",
            anchor=ANCHOR,
            initial_days=14,
            source=SOURCE,
        )
        assert is_batch is True
        assert end == ANCHOR
        assert start == ANCHOR - timedelta(days=13)
        assert (end - start).days + 1 == 14

    def test_batch_1970_start_uses_initial_days_relative_to_end(self):
        is_batch, start, end = cn_actions.resolve_window(
            "__all__",
            "1970-01-01",
            "2024-05-10",
            anchor=ANCHOR,
            initial_days=7,
            source=SOURCE,
        )
        assert is_batch is True
        assert end == date(2024, 5, 10)
        assert start == date(2024, 5, 4)

    def test_explicit_range_kept(self):
        assert cn_actions.resolve_window(
            "300750",
            "2024-01-01",
            "2024-12-31",
            anchor=ANCHOR,
            initial_days=14,
            source=SOURCE,
        ) == (False, date(2024, 1, 1), date(2024, 12, 31))
        assert cn_actions.resolve_window(
            "300750",
            "20240101",
            "20241231",
            anchor=ANCHOR,
            initial_days=14,
            source=SOURCE,
        ) == (False, date(2024, 1, 1), date(2024, 12, 31))

    def test_reversed_range_rejected(self):
        with pytest.raises(DataFormatError, match="晚于") as exc_info:
            cn_actions.resolve_window(
                "300750",
                "2024-05-01",
                "2024-04-01",
                anchor=ANCHOR,
                initial_days=14,
                source=SOURCE,
            )
        assert exc_info.value.source == SOURCE

    @pytest.mark.parametrize("bad_date", ["2026-12--03", "202612-03"])
    def test_malformed_date_formats_rejected(self, bad_date):
        with pytest.raises(DataFormatError) as exc_info:
            cn_actions.resolve_window(
                "300750",
                bad_date,
                "2026-12-31",
                anchor=ANCHOR,
                initial_days=14,
                source=SOURCE,
            )
        assert exc_info.value.source == SOURCE

    def test_anchor_uses_as_of_and_caps_at_shanghai_today(self):
        assert cn_actions.resolve_anchor(
            "2024-01-01", today=ANCHOR, source=SOURCE
        ) == date(2024, 1, 1)
        assert cn_actions.resolve_anchor(
            "2099-12-31", today=ANCHOR, source=SOURCE
        ) == ANCHOR
        assert cn_actions.resolve_anchor(
            None, today=ANCHOR, source=SOURCE
        ) == ANCHOR

    def test_configured_defaults_are_positive(self):
        assert cn_actions.configured_initial_days() > 0
        assert api._configured_candidate_quarters() > 0

    def test_fetch_rejects_bad_inputs_before_any_network_call(self):
        with pytest.raises(DataFormatError, match="晚于"):
            asyncio.run(
                api.fetch_corporate_actions("300750", "2024-06-01", "2024-01-01")
            )
        with pytest.raises(DataFormatError):
            asyncio.run(
                api.fetch_corporate_actions("300750", "2024/01/01", "2024-12-31")
            )
        with pytest.raises(DataFormatError):
            asyncio.run(
                api.fetch_corporate_actions(
                    "__all__", "2024-01-01", "2024-12-31", as_of="bad"
                )
            )
        with pytest.raises(DataFormatError, match="股票代码"):
            asyncio.run(
                api.fetch_corporate_actions("ABC", "2024-01-01", "2024-12-31")
            )
        with pytest.raises(EmptyResultError, match="无有效日期"):
            asyncio.run(
                api.fetch_corporate_actions("300750", "2099-01-01", "2099-12-31")
            )


class TestCandidateDiscovery:
    def test_candidate_periods_default_four_quarters_before_start(self):
        assert api._candidate_report_periods(
            date(2026, 12, 6), date(2026, 12, 19), anchor=ANCHOR
        ) == [
            date(2025, 12, 31),
            date(2026, 3, 31),
            date(2026, 6, 30),
            date(2026, 9, 30),
        ]

    def test_candidate_periods_union_in_range_and_before_start(self):
        assert api._candidate_report_periods(
            date(2026, 6, 30), date(2026, 9, 30), anchor=ANCHOR, quarters=4
        ) == [
            date(2025, 6, 30),
            date(2025, 9, 30),
            date(2025, 12, 31),
            date(2026, 3, 31),
            date(2026, 6, 30),
            date(2026, 9, 30),
        ]

    def test_candidate_periods_exclude_unfinished_quarter(self):
        assert api._candidate_report_periods(
            date(2026, 10, 1), date(2026, 12, 31), anchor=ANCHOR, quarters=2
        ) == [date(2026, 6, 30), date(2026, 9, 30)]

    def test_extract_candidates_only_implemented_in_window_dedup_sorted(self):
        df = pd.DataFrame(
            [
                {
                    "代码": "300750",
                    "除权除息日": date(2026, 10, 15),
                    "方案进度": "实施分配",
                    "派息比例": 999.0,
                },
                {
                    "代码": "600000",
                    "除权除息日": "2026-12-19",
                    "方案进度": "实施分配",
                },
                {
                    "代码": "000001",
                    "除权除息日": date(2026, 9, 30),
                    "方案进度": "实施分配",
                },
                {
                    "代码": "000002",
                    "除权除息日": date(2026, 12, 20),
                    "方案进度": "实施分配",
                },
                {
                    "代码": "000003",
                    "除权除息日": date(2026, 10, 20),
                    "方案进度": "预案",
                },
                {
                    "代码": "300750",
                    "除权除息日": date(2026, 10, 16),
                    "方案进度": "实施分配",
                },
                {
                    "代码": "000004",
                    "除权除息日": float("nan"),
                    "方案进度": "实施分配",
                },
            ]
        )
        symbols = api._candidate_days(
            df,
            start=date(2026, 10, 1),
            end=date(2026, 12, 19),
            anchor=ANCHOR,
            context="test",
        )
        assert symbols == {
            "300750": {date(2026, 10, 15), date(2026, 10, 16)},
            "600000": {date(2026, 12, 19)},
        }

    def test_extract_candidates_rejects_missing_columns_and_bad_date(self):
        with pytest.raises(DataFormatError, match="缺少必要列"):
            api._candidate_days(
                pd.DataFrame([{"代码": "300750"}]),
                start=date(2026, 10, 1),
                end=date(2026, 12, 19),
                anchor=ANCHOR,
                context="test",
            )
        with pytest.raises(DataFormatError):
            api._candidate_days(
                pd.DataFrame(
                    [
                        {
                            "代码": "300750",
                            "除权除息日": "2026-13-40",
                            "方案进度": "实施分配",
                        }
                    ]
                ),
                start=date(2026, 10, 1),
                end=date(2026, 12, 19),
                anchor=ANCHOR,
                context="test",
            )
        assert (
            api._candidate_days(
                pd.DataFrame(),
                start=date(2026, 10, 1),
                end=date(2026, 12, 19),
                anchor=ANCHOR,
                context="test",
            )
            == {}
        )


def _cninfo_row(**overrides):
    row = {
        "除权日": date(2024, 4, 30),
        "实施方案公告日期": date(2024, 4, 23),
        "分红类型": "年度分红",
        "报告时间": "2023年报",
    }
    row.update(overrides)
    return row


class TestCninfoWindowFilter:
    def test_filter_keeps_visible_window_rows_and_attaches_symbol(self):
        df = pd.DataFrame(
            [
                _cninfo_row(除权日=date(2024, 4, 30)),
                _cninfo_row(
                    除权日=date(2023, 12, 29),
                    实施方案公告日期=date(2023, 12, 20),
                ),
                _cninfo_row(
                    除权日=date(2025, 1, 2),
                    实施方案公告日期=date(2024, 12, 20),
                ),
                _cninfo_row(
                    除权日=date(2024, 6, 1),
                    实施方案公告日期=date(2025, 1, 1),
                ),
                _cninfo_row(
                    除权日=float("nan"),
                    实施方案公告日期=date(2024, 3, 1),
                ),
                _cninfo_row(
                    除权日=date(2024, 1, 2),
                    实施方案公告日期=date(2023, 12, 28),
                ),
            ]
        )
        filtered = api._filter_cninfo_rows(
            df,
            symbol="300750",
            start=date(2024, 1, 1),
            end=date(2024, 12, 31),
            anchor=date(2024, 12, 31),
            context="test",
        )
        assert len(filtered) == 2
        assert "symbol" in filtered.columns
        assert set(filtered["symbol"]) == {"300750"}
        assert [str(value)[:10] for value in filtered["除权日"]] == [
            "2024-04-30",
            "2024-01-02",
        ]
        assert filtered.index.tolist() == [0, 1]

    def test_filter_allows_unbounded_start(self):
        df = pd.DataFrame(
            [
                _cninfo_row(
                    除权日=date(2015, 1, 2),
                    实施方案公告日期=date(2014, 12, 20),
                )
            ]
        )
        filtered = api._filter_cninfo_rows(
            df,
            symbol="300750",
            start=None,
            end=ANCHOR,
            anchor=ANCHOR,
            context="test",
        )
        assert len(filtered) == 1
        assert filtered.iloc[0]["symbol"] == "300750"

    def test_filter_rejects_missing_announce_date_without_inference(self):
        df = pd.DataFrame(
            [
                _cninfo_row(
                    除权日=date(2024, 4, 30),
                    实施方案公告日期=float("nan"),
                )
            ]
        )
        with pytest.raises(DataFormatError, match="实施方案公告日期"):
            api._filter_cninfo_rows(
                df,
                symbol="300750",
                start=date(2024, 1, 1),
                end=date(2024, 12, 31),
                anchor=date(2024, 12, 31),
                context="test",
            )

    def test_filter_rejects_invalid_date_and_missing_columns(self):
        with pytest.raises(DataFormatError):
            api._filter_cninfo_rows(
                pd.DataFrame([_cninfo_row(除权日="2024-13-40")]),
                symbol="300750",
                start=date(2024, 1, 1),
                end=date(2024, 12, 31),
                anchor=date(2024, 12, 31),
                context="test",
            )
        with pytest.raises(DataFormatError, match="缺少必要列"):
            api._filter_cninfo_rows(
                pd.DataFrame([{"除权日": date(2024, 4, 30)}]),
                symbol="300750",
                start=date(2024, 1, 1),
                end=date(2024, 12, 31),
                anchor=date(2024, 12, 31),
                context="test",
            )
        assert api._filter_cninfo_rows(
            pd.DataFrame(),
            symbol="300750",
            start=date(2024, 1, 1),
            end=date(2024, 12, 31),
            anchor=date(2024, 12, 31),
            context="test",
        ).empty
