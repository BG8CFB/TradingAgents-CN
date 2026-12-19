"""Tushare CN 公司行动（dividend）适配与请求窗口测试。

覆盖源字段映射（税前现金、送股/转增分别取率、实施公告日与到账日区分、
北交所代码）、零值与错数据、重复输入去重，以及 API 层的窗口解析、
除权日/公告日过滤、2000 行上限与接口缺失错误；不使用 mock 或网络桩。
"""

import asyncio
from datetime import date, timedelta

import pandas as pd
import pytest

from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceUnavailableError,
)
from app.data.sources.cn import corporate_actions as cn_actions
from app.data.sources.cn.tushare.adapter import TushareCNAdapter
from app.data.sources.cn.tushare.api import corporate_actions as api

SOURCE = "tushare"
ANCHOR = date(2026, 12, 19)


def _row(**overrides):
    row = {
        "ts_code": "000001.SZ",
        "end_date": "20231231",
        "ann_date": "20240101",
        "div_proc": "实施",
        "stk_div": 0,
        "stk_bo_rate": 0,
        "stk_co_rate": 0,
        "cash_div": 99.99,
        "cash_div_tax": 0.5,
        "record_date": "20240429",
        "ex_date": "20240430",
        "pay_date": "20240506",
        "div_listdate": "20240508",
        "imp_ann_date": "20240423",
    }
    row.update(overrides)
    return row


@pytest.fixture
def adapter():
    return TushareCNAdapter(provider=None)


class TestAdaptTushareCorporateActions:
    def test_cash_uses_pretax_and_implemented_dates(self, adapter):
        records = adapter.adapt_corporate_actions(pd.DataFrame([_row()]))
        assert len(records) == 1
        record = records[0]
        assert (record.symbol, record.market, record.data_source) == (
            "000001",
            "CN",
            SOURCE,
        )
        assert (record.ex_date, record.action_type, record.currency) == (
            "2024-04-30",
            "cash_dividend",
            "CNY",
        )
        assert record.amount == 0.5
        assert isinstance(record.amount, float)
        assert record.announce_date == "2024-04-23"
        assert record.record_date == "2024-04-29"
        assert record.pay_date == "2024-05-06"
        assert record.components == [
            {
                "report_period": "2023-12-31",
                "distribution": "实施分配",
                "announce_date": "2024-04-23",
                "per_share": 0.5,
                "record_date": "2024-04-29",
                "pay_date": "2024-05-06",
            }
        ]
        assert type(record.components[0]["per_share"]) is float

    def test_cash_pay_date_does_not_use_div_listdate(self, adapter):
        records = adapter.adapt_corporate_actions(
            pd.DataFrame([_row(pay_date=None, div_listdate="20240508")])
        )
        assert records[0].pay_date is None

    def test_same_day_cash_bonus_transfer_split_without_stk_div_sum(self, adapter):
        df = pd.DataFrame(
            [
                _row(
                    cash_div_tax=0.6,
                    stk_bo_rate=0.3,
                    stk_co_rate=0.4,
                    stk_div=0.7,
                    pay_date="20240506",
                    div_listdate="20240508",
                )
            ]
        )
        records = adapter.adapt_corporate_actions(df)
        by_type = {record.action_type: record for record in records}
        assert sorted(by_type) == [
            "bonus_issue",
            "capital_transfer",
            "cash_dividend",
        ]
        cash = by_type["cash_dividend"]
        assert cash.amount == 0.6
        assert cash.pay_date == "2024-05-06"
        bonus = by_type["bonus_issue"]
        assert (bonus.ratio_from, bonus.ratio_to) == (1.0, 1.3)
        assert bonus.pay_date == "2024-05-08"
        transfer = by_type["capital_transfer"]
        assert (transfer.ratio_from, transfer.ratio_to) == (1.0, 1.4)
        assert transfer.pay_date == "2024-05-08"
        for record in records:
            assert record.announce_date == "2024-04-23"
            assert record.components[0]["report_period"] == "2023-12-31"
            assert record.components[0]["distribution"] == "实施分配"

    def test_north_exchange_symbol_is_preserved(self, adapter):
        for ts_code, expected in [
            ("920001.BJ", "920001"),
            ("830799.BJ", "830799"),
        ]:
            records = adapter.adapt_corporate_actions(
                pd.DataFrame([_row(ts_code=ts_code)])
            )
            assert records[0].symbol == expected

    def test_non_implemented_and_zero_rows_produce_no_events(self, adapter):
        df = pd.DataFrame(
            [
                _row(div_proc="预案"),
                _row(cash_div_tax=0, stk_bo_rate=0, stk_co_rate=0, stk_div=0),
            ]
        )
        assert adapter.adapt_corporate_actions(df) == []

    def test_missing_cash_is_allowed_with_bonus_component(self, adapter):
        df = pd.DataFrame(
            [_row(cash_div_tax=None, stk_bo_rate=0.2, stk_div=0.2)]
        )
        records = adapter.adapt_corporate_actions(df)
        assert [record.action_type for record in records] == ["bonus_issue"]
        assert records[0].ratio_to == 1.2

    def test_duplicate_rows_do_not_double_amount(self, adapter):
        df = pd.DataFrame([_row(), _row()])
        records = adapter.adapt_corporate_actions(df)
        assert len(records) == 1
        assert records[0].amount == 0.5
        assert len(records[0].components) == 1

    def test_total_only_stock_split_rejected(self, adapter):
        df = pd.DataFrame([_row(cash_div_tax=0, stk_div=0.5)])
        with pytest.raises(DataFormatError, match="stk_div"):
            adapter.adapt_corporate_actions(df)

    def test_missing_imp_ann_date_rejected_even_with_ann_date(self, adapter):
        df = pd.DataFrame([_row(imp_ann_date=None, ann_date="20240101")])
        with pytest.raises(DataFormatError, match="imp_ann_date"):
            adapter.adapt_corporate_actions(df)

    def test_bad_dates_and_negative_total_rejected(self, adapter):
        with pytest.raises(DataFormatError):
            adapter.adapt_corporate_actions(
                pd.DataFrame([_row(ex_date="20241399")])
            )
        with pytest.raises(DataFormatError):
            adapter.adapt_corporate_actions(
                pd.DataFrame([_row(ex_date=None)])
            )
        with pytest.raises(DataFormatError):
            adapter.adapt_corporate_actions(
                pd.DataFrame([_row(cash_div_tax=0, stk_div=-1)])
            )

    def test_record_after_ex_and_pay_before_ex_rejected(self, adapter):
        with pytest.raises(DataFormatError, match="登记日"):
            adapter.adapt_corporate_actions(
                pd.DataFrame([_row(record_date="20240501")])
            )
        with pytest.raises(DataFormatError, match="到账日"):
            adapter.adapt_corporate_actions(
                pd.DataFrame([_row(pay_date="20240429")])
            )

    def test_bad_ts_code_and_missing_columns_rejected(self, adapter):
        with pytest.raises(DataFormatError):
            adapter.adapt_corporate_actions(
                pd.DataFrame([_row(ts_code="00001.SZ")])
            )
        with pytest.raises(DataFormatError):
            adapter.adapt_corporate_actions(
                pd.DataFrame([_row(ts_code="000001.XX")])
            )
        df = pd.DataFrame([_row()]).drop(columns=["cash_div_tax"])
        with pytest.raises(DataFormatError, match="cash_div_tax"):
            adapter.adapt_corporate_actions(df)

    def test_non_numeric_source_value_rejected(self, adapter):
        with pytest.raises(DataFormatError):
            adapter.adapt_corporate_actions(
                pd.DataFrame([_row(cash_div_tax="not-a-number")])
            )

    def test_empty_input_returns_empty(self, adapter):
        assert adapter.adapt_corporate_actions(pd.DataFrame()) == []


class TestCorporateActionsRequestBoundary:
    def test_single_symbol_allows_full_history_dates(self):
        assert cn_actions.resolve_window(
            "000001.SZ", None, None, anchor=ANCHOR, initial_days=14, source=SOURCE
        ) == (False, None, ANCHOR)
        assert cn_actions.resolve_window(
            "000001.SZ",
            "1970-01-01",
            "2099-12-31",
            anchor=ANCHOR,
            initial_days=14,
            source=SOURCE,
        ) == (False, None, ANCHOR)

    @pytest.mark.parametrize("symbol", [None, "__all__", ""])
    def test_batch_missing_start_uses_initial_days_and_caps_end(self, symbol):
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
        assert (end - start).days + 1 == 7

    def test_explicit_range_kept(self):
        assert cn_actions.resolve_window(
            "000001.SZ",
            "2024-01-01",
            "2024-12-31",
            anchor=ANCHOR,
            initial_days=14,
            source=SOURCE,
        ) == (False, date(2024, 1, 1), date(2024, 12, 31))
        assert cn_actions.resolve_window(
            "000001.SZ",
            "20240101",
            "20241231",
            anchor=ANCHOR,
            initial_days=14,
            source=SOURCE,
        ) == (False, date(2024, 1, 1), date(2024, 12, 31))

    def test_reversed_range_rejected(self):
        with pytest.raises(DataFormatError, match="晚于") as exc_info:
            cn_actions.resolve_window(
                "000001.SZ",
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
                "000001.SZ",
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

    def test_configured_initial_days_is_positive(self):
        days = cn_actions.configured_initial_days()
        assert isinstance(days, int) and days > 0

    def test_filter_keeps_only_visible_in_window(self):
        df = pd.DataFrame(
            [
                _row(ex_date="20240430", imp_ann_date="20240423"),
                _row(ex_date="20240101", imp_ann_date="20231220"),
                _row(ex_date="20240506", imp_ann_date="20240423"),
                _row(ex_date="20240430", imp_ann_date="20261220"),
                _row(ex_date="20240430", div_proc="预案"),
                _row(ex_date="20250101", imp_ann_date="20241220"),
            ]
        )
        filtered = api._filter_implemented_rows(
            df,
            start=date(2024, 1, 1),
            end=date(2024, 4, 30),
            anchor=ANCHOR,
            context="test",
        )
        assert filtered["ex_date"].tolist() == ["20240430", "20240101"]

    def test_filter_rejects_missing_dates_for_implemented_row(self):
        df = pd.DataFrame([_row(ex_date="20240430", imp_ann_date=None)])
        with pytest.raises(DataFormatError, match="imp_ann_date"):
            api._filter_implemented_rows(
                df,
                start=date(2024, 1, 1),
                end=date(2024, 4, 30),
                anchor=ANCHOR,
                context="test",
            )

    def test_validate_rejects_2000_row_cap_without_silent_success(self):
        rows = [_row() for _ in range(2000)]
        df = pd.DataFrame(rows)
        with pytest.raises(DataFormatError, match="2000"):
            api._validate_dividend_frame(df, "test")
        assert api._validate_dividend_frame(df.head(1999), "test") is not None

    def test_validate_distinguishes_unavailable_and_bad_frame(self):
        with pytest.raises(DataSourceUnavailableError):
            api._validate_dividend_frame(None, "test")
        with pytest.raises(DataFormatError):
            api._validate_dividend_frame({"not": "frame"}, "test")
        with pytest.raises(DataFormatError, match="缺少必要列"):
            api._validate_dividend_frame(pd.DataFrame([{"ts_code": "000001.SZ"}]), "test")

    def test_fetch_absent_connection_is_unavailable_not_no_event(self):
        with pytest.raises(DataSourceUnavailableError):
            asyncio.run(
                api.fetch_corporate_actions(
                    None, "000001.SZ", "2024-01-01", "2024-12-31"
                )
            )

    def test_fetch_rejects_invalid_dates_before_any_call(self):
        with pytest.raises(DataFormatError):
            asyncio.run(
                api.fetch_corporate_actions(
                    None, "000001.SZ", "2024/01/01", "2024-12-31"
                )
            )
        with pytest.raises(DataFormatError):
            asyncio.run(
                api.fetch_corporate_actions(
                    None, "__all__", "2024-01-01", "2024-12-31", as_of="bad"
                )
            )
