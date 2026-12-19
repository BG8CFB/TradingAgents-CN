"""Tushare 单股龙虎榜日期范围契约测试（真实函数 + 真实 DataFrame）。"""

from datetime import datetime, timedelta

import pandas as pd
import pytest

from app.data.core.refresh_service import HISTORY_DAYS_MAX_DAYS
from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceUnavailableError,
    EmptyResultError,
)
from app.data.sources.cn.tushare.api import dragon_tiger as dt
from app.data.sources.cn.tushare.api.connection import TushareConnection
from app.utils.time_utils import now_config_tz


def _today():
    return now_config_tz().date()


def _raw_row(ts_code, trade_date, reason="日涨幅偏离值达7%", net_amount=1000.0):
    """top_list 原始字段行，供 _validate_day_frame 直接校验。"""
    return {
        "ts_code": ts_code,
        "trade_date": trade_date,
        "name": "测试股",
        "close": 10.5,
        "pct_change": 7.2,
        "turnover_rate": 12.3,
        "amount": 100000.0,
        "l_sell": 500.0,
        "l_buy": 1500.0,
        "l_amount": 2000.0,
        "net_amount": net_amount,
        "net_rate": 10.0,
        "amount_rate": 20.0,
        "float_values": 1000000.0,
        "reason": reason,
    }


class TestSymbolScanDates:
    def test_explicit_range_is_closed_and_not_truncated_to_31(self):
        today = _today()
        start = today - timedelta(days=39)
        dates = dt._symbol_scan_dates(None, start.isoformat(), today.isoformat(), today)
        assert len(dates) == 40
        assert dates[0] == start.strftime("%Y%m%d")
        assert dates[-1] == today.strftime("%Y%m%d")

    def test_trade_date_takes_priority_over_start_and_end(self):
        today = _today()
        day = (today - timedelta(days=1)).strftime("%Y%m%d")
        assert dt._symbol_scan_dates(day, "2026-01-01", "2026-01-31", today) == [day]

    def test_end_only_defaults_to_61_days_anchored_at_explicit_end(self):
        today = dt.date(2026, 12, 19)
        dates = dt._symbol_scan_dates(None, None, "2026-11-09", today)
        assert len(dates) == 61
        assert dates[0] == "20260910"
        assert dates[-1] == "20261109"

    def test_end_clipped_to_today(self):
        today = dt.date(2026, 12, 19)
        dates = dt._symbol_scan_dates(None, "2026-12-17", "2099-12-31", today)
        assert dates == ["20261217", "20261218", "20261219"]

    def test_no_dates_uses_legacy_marker(self):
        assert dt._symbol_scan_dates(None, None, None, _today()) is None
        legacy = dt._legacy_symbol_scan_dates(dt.date(2026, 12, 19))
        assert len(legacy) == 30
        assert legacy[0] == "20261219"
        assert legacy[-1] == "20261120"

    def test_future_trade_date_is_skipped(self):
        today = _today()
        future = (today + timedelta(days=1)).strftime("%Y%m%d")
        assert dt._symbol_scan_dates(future, None, None, today) == []

    def test_explicit_range_at_history_max_difference_is_legal(self):
        today = _today()
        start = today - timedelta(days=HISTORY_DAYS_MAX_DAYS)
        dates = dt._symbol_scan_dates(None, start.isoformat(), today.isoformat(), today)
        assert len(dates) == HISTORY_DAYS_MAX_DAYS + 1
        assert dates[0] == start.strftime("%Y%m%d")
        assert dates[-1] == today.strftime("%Y%m%d")

    def test_over_history_max_raises_instead_of_silent_truncation(self):
        today = _today()
        start = today - timedelta(days=HISTORY_DAYS_MAX_DAYS + 1)
        with pytest.raises(DataFormatError):
            dt._symbol_scan_dates(
                None, start.isoformat(), today.isoformat(), today
            )

    def test_invalid_date_raises_format_error(self):
        with pytest.raises(DataFormatError):
            dt._symbol_scan_dates(None, "2026-13-40", None, _today())


class TestFrameValidation:
    def test_valid_single_stock_frame_passes(self):
        df = pd.DataFrame([_raw_row("000001.SZ", "20261218")])
        out = dt._validate_day_frame(df, "20261218", "000001.SZ")
        assert len(out) == 1
        assert out.iloc[0]["ts_code"] == "000001.SZ"
        assert out.iloc[0]["reason"] == "日涨幅偏离值达7%"

    def test_missing_columns_non_empty_frame_raises_format_error(self):
        with pytest.raises(DataFormatError):
            dt._validate_day_frame(
                pd.DataFrame([{"trade_date": "20261218"}]), "20261218"
            )

    @pytest.mark.parametrize(
        "empty_frame",
        [
            pd.DataFrame(),
            pd.DataFrame(columns=["trade_date"]),
        ],
        ids=["no-columns", "missing-ts-code"],
    )
    def test_missing_columns_empty_frame_raises_format_error(self, empty_frame):
        with pytest.raises(DataFormatError):
            dt._validate_day_frame(empty_frame, "20261218", "000001.SZ")

    def test_empty_frame_with_required_columns_is_business_empty(self):
        empty = pd.DataFrame(columns=["ts_code", "trade_date"])
        out = dt._validate_day_frame(empty, "20261218", "000001.SZ")
        assert out.empty
        assert list(out.columns) == ["ts_code", "trade_date"]

    def test_none_frame_raises_data_source_unavailable(self):
        with pytest.raises(DataSourceUnavailableError):
            dt._validate_day_frame(None, "20261218", "000001.SZ")

    def test_mismatched_date_is_not_empty(self):
        df = pd.DataFrame([_raw_row("000001.SZ", "20261217")])
        with pytest.raises(DataFormatError):
            dt._validate_day_frame(df, "20261218", "000001.SZ")

    def test_mismatched_symbol_is_not_empty(self):
        df = pd.DataFrame([_raw_row("000002.SZ", "20261218")])
        with pytest.raises(DataFormatError):
            dt._validate_day_frame(df, "20261218", "000001.SZ")

    def test_malformed_symbol_or_date_raises_format_error(self):
        with pytest.raises(DataFormatError):
            dt._validate_day_frame(
                pd.DataFrame([_raw_row("BAD", "20261218")]), "20261218"
            )
        with pytest.raises(DataFormatError):
            dt._validate_day_frame(
                pd.DataFrame([_raw_row("000001.SZ", "2026-99-99")]), "20261218"
            )


@pytest.mark.asyncio
class TestFetchOfflineContract:
    async def test_unavailable_real_connection_raises_unavailable(self):
        day = _today().strftime("%Y%m%d")
        conn = TushareConnection()
        assert conn.is_available() is False
        with pytest.raises(DataSourceUnavailableError):
            await dt.fetch_dragon_tiger(
                conn, trade_date=day, ts_code="000001.SZ"
            )

    async def test_unavailable_real_connection_raises_even_without_dates(self):
        conn = TushareConnection()
        assert conn.is_available() is False
        with pytest.raises(DataSourceUnavailableError):
            await dt.fetch_dragon_tiger(conn, ts_code="000001.SZ")

    async def test_missing_symbol_interface_none_is_unavailable_not_empty(self):
        day = _today().strftime("%Y%m%d")
        conn = TushareConnection()
        with pytest.raises(DataSourceUnavailableError):
            await dt._fetch_by_date(conn, dates=[day], ts_code="000001.SZ")

    async def test_missing_full_market_interface_none_is_unavailable(self):
        day = _today().strftime("%Y%m%d")
        conn = TushareConnection()
        with pytest.raises(DataSourceUnavailableError):
            await dt._fetch_by_date(conn, trade_date=day)

    async def test_future_trade_date_does_not_reach_interface(self):
        future = (_today() + timedelta(days=1)).strftime("%Y%m%d")
        conn = TushareConnection()
        with pytest.raises(EmptyResultError):
            dates = dt._symbol_scan_dates(future, None, None, _today())
            await dt._fetch_by_date(conn, dates=dates, ts_code="000001.SZ")

    async def test_explicit_date_does_not_use_or_overwrite_legacy_cache(self):
        day = _today().strftime("%Y%m%d")
        canonical = "009999.SZ"
        dt._symbol_cache.set(canonical, dt._NOT_FOUND_SENTINEL)
        try:
            with pytest.raises(DataSourceUnavailableError):
                await dt.fetch_dragon_tiger(
                    TushareConnection(), trade_date=day, ts_code=canonical
                )
            assert dt._symbol_cache.get(canonical) is dt._NOT_FOUND_SENTINEL
        finally:
            dt._symbol_cache.invalidate(canonical)

    async def test_unavailable_legacy_no_date_does_not_use_stale_cache(self):
        canonical = "009998.SZ"
        cached = pd.DataFrame([_raw_row(canonical, "20260105")])
        dt._symbol_cache.set(canonical, cached)
        try:
            with pytest.raises(DataSourceUnavailableError):
                await dt.fetch_dragon_tiger(
                    TushareConnection(), ts_code=canonical
                )
            assert dt._symbol_cache.get(canonical) is cached
        finally:
            dt._symbol_cache.invalidate(canonical)


class TestBatchRangeExpansion:
    def test_full_market_range_within_cap_is_closed(self):
        today = datetime(2026, 12, 19)
        days = dt._expand_range_days("2026-01-01", "2026-01-31", today)
        assert len(days) == 31
        assert days[0] == "20260101"
        assert days[-1] == "20260131"

    def test_full_market_range_keeps_31_day_batch_cap(self):
        today = datetime(2026, 12, 19)
        days = dt._expand_range_days("2026-01-01", "2026-12-31", today)
        assert len(days) == dt._RANGE_DAY_LIMIT == 31
        assert days[0] == "20260101"
        assert days[-1] == "20260131"
