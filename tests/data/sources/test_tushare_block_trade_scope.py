"""Tushare 大宗交易单位与分页契约测试（真实函数 + 真实 DataFrame）。

官方契约（tushare.pro/document/2?doc_id=161）：vol 单位为万股、amount 单位为
万元，单次最多返回 1,000 行；2018-12-27 官方样例 600436.SH 为 9.49 万股、
825.16 万元，601318.SH 为 55.76 元、1800.00 万股、100368.00 万元。
测试不触网、不读取凭据，异常路径用未连接的真实 TushareConnection 与纯函数验证。
"""

import pandas as pd
import pytest

from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceUnavailableError,
)
from app.data.sources.cn.tushare.adapter import TushareCNAdapter
from app.data.sources.cn.tushare.api.block_trade import (
    _BLOCK_TRADE_MAX_PAGES,
    _BLOCK_TRADE_PAGE_SIZE,
    _ensure_complete,
    _normalize_date,
    _normalize_ts_code,
    _validate_frame,
    fetch_block_trade,
)
from app.data.sources.cn.tushare.api.connection import TushareConnection


class TestOfficialSampleUnits:
    def test_official_20181227_600436_vol_and_amount_scaled(self):
        """官方样例：9.49 万股 → 94,900 股；825.16 万元 → 8,251,600 元。"""
        df = pd.DataFrame(
            [
                {
                    "ts_code": "600436.SH",
                    "trade_date": "20181227",
                    "price": 86.95,
                    "vol": 9.49,
                    "amount": 825.16,
                    "buyer": "买方营业部",
                    "seller": "卖方营业部",
                }
            ]
        )
        rows = TushareCNAdapter().adapt_block_trade(df)
        assert len(rows) == 1
        row = rows[0]
        assert row.symbol == "600436"
        assert row.trade_date == "2018-12-27"
        assert row.volume == 94900.0
        assert row.amount == 8251600.0
        assert row.data_source == "tushare"

    def test_official_20181227_601318_vol_and_amount_scaled(self):
        """官方样例：1800.00 万股 → 18,000,000 股；100368.00 万元 → 1,003,680,000 元。"""
        df = pd.DataFrame(
            [
                {
                    "ts_code": "601318.SH",
                    "trade_date": "20181227",
                    "price": 55.76,
                    "vol": 1800.00,
                    "amount": 100368.00,
                    "buyer": "买方营业部",
                    "seller": "卖方营业部",
                }
            ]
        )
        row = TushareCNAdapter().adapt_block_trade(df)[0]
        assert row.symbol == "601318"
        assert row.trade_date == "2018-12-27"
        assert row.price == 55.76
        assert row.volume == 18000000.0
        assert row.amount == 1003680000.0
        assert row.data_source == "tushare"

    def test_multiple_rows_scaled_with_missing_and_zero_preserved(self):
        df = pd.DataFrame(
            [
                {
                    "ts_code": "600436.SH",
                    "trade_date": "20181227",
                    "vol": 9.49,
                    "amount": 825.16,
                },
                {
                    "ts_code": "300750.SZ",
                    "trade_date": "20261105",
                    "vol": 19.16,
                    "amount": 264.06,
                },
                {
                    "ts_code": "000002.SZ",
                    "trade_date": "20261105",
                    "vol": 1.13,
                    "amount": 1.13,
                },
                {
                    "ts_code": "000003.SZ",
                    "trade_date": "20261105",
                    "vol": 0.0001,
                    "amount": 0.0001,
                },
                {
                    "ts_code": "000004.SZ",
                    "trade_date": "20261105",
                    "vol": 0,
                    "amount": 0,
                },
                {
                    "ts_code": "000005.SZ",
                    "trade_date": "20261105",
                    "vol": None,
                    "amount": None,
                },
                {
                    "ts_code": "000006.SZ",
                    "trade_date": "20261105",
                    "vol": float("nan"),
                    "amount": float("nan"),
                },
            ]
        )
        rows = TushareCNAdapter().adapt_block_trade(df)
        assert [r.volume for r in rows] == [
            94900.0,
            191600.0,
            11300.0,
            1.0,
            0.0,
            None,
            None,
        ]
        assert [r.amount for r in rows] == [
            8251600.0,
            2640600.0,
            11300.0,
            1.0,
            0.0,
            None,
            None,
        ]

    def test_amount_keeps_decimal_precision_without_float_artifact(self):
        """1.13 万元 × 10,000 须为精确 11300.0（直接浮点乘会出现尾差）。"""
        df = pd.DataFrame(
            [
                {
                    "ts_code": "600000.SH",
                    "trade_date": "20261105",
                    "vol": 0.07,
                    "amount": 1.13,
                }
            ]
        )
        row = TushareCNAdapter().adapt_block_trade(df)[0]
        assert row.amount == 11300.0
        assert row.volume == 700.0

    def test_empty_and_missing_date_rows(self):
        assert TushareCNAdapter().adapt_block_trade(pd.DataFrame()) == []
        df = pd.DataFrame(
            [
                {"ts_code": "600436.SH", "trade_date": None, "vol": 9.49, "amount": 825.16},
                {"ts_code": "600436.SH", "trade_date": "20181227", "vol": 9.49, "amount": 825.16},
            ]
        )
        rows = TushareCNAdapter().adapt_block_trade(df)
        assert len(rows) == 1
        assert rows[0].trade_date == "2018-12-27"


class TestRequestContract:
    def test_normalize_date_accepts_documented_forms(self):
        assert _normalize_date("20261201", "trade_date") == "20261201"
        assert _normalize_date("2026-12-01", "trade_date") == "20261201"
        assert _normalize_date(None, "trade_date") is None
        assert _normalize_date("", "trade_date") is None

    @pytest.mark.parametrize("bad", ["2026-02-30", "20261301", "not-a-date"])
    def test_normalize_date_rejects_invalid(self, bad):
        with pytest.raises(DataFormatError):
            _normalize_date(bad, "trade_date")

    @pytest.mark.parametrize("code,expected", [
        ("600436.SH", "600436.SH"),
        ("600436.sh", "600436.SH"),
        ("000001", "000001"),
        (None, None),
    ])
    def test_normalize_ts_code(self, code, expected):
        assert _normalize_ts_code(code) == expected

    @pytest.mark.parametrize("bad", ["ABC", "600436.HK", "12345", ""])
    def test_invalid_code_rejected_or_ignored(self, bad):
        if bad == "":
            assert _normalize_ts_code(bad) is None
            return
        with pytest.raises(DataFormatError):
            _normalize_ts_code(bad)

    @pytest.mark.asyncio
    async def test_invalid_request_rejected_before_upstream(self):
        with pytest.raises(DataFormatError):
            await fetch_block_trade(None, ts_code="BAD")
        with pytest.raises(DataFormatError):
            await fetch_block_trade(None, ts_code="600436.SH", start_date="2026-02-30")
        with pytest.raises(DataFormatError):
            await fetch_block_trade(
                None,
                ts_code="600436.SH",
                start_date="2026-12-02",
                end_date="2026-12-01",
            )

    def test_paging_constants_match_interface_limit(self):
        assert _BLOCK_TRADE_PAGE_SIZE == 1000
        assert _BLOCK_TRADE_MAX_PAGES == 100

    def test_ensure_complete_boundary(self):
        below = pd.DataFrame({"ts_code": ["600436.SH"] * 99_999})
        assert _ensure_complete(below, "ctx") is below
        at_limit = pd.DataFrame({"ts_code": ["600436.SH"] * 100_000})
        with pytest.raises(DataFormatError, match="不完整"):
            _ensure_complete(at_limit, "ctx")

    def test_validate_frame_distinguishes_unavailable_and_format_error(self):
        with pytest.raises(DataSourceUnavailableError):
            _validate_frame(None, "ts_code=600436.SH")
        with pytest.raises(DataFormatError):
            _validate_frame([{"ts_code": "600436.SH"}], "ts_code=600436.SH")
        with pytest.raises(DataFormatError):
            _validate_frame(pd.DataFrame({"foo": [1]}), "ts_code=600436.SH")
        df = pd.DataFrame({"ts_code": ["600436.SH"]})
        assert _validate_frame(df, "ctx") is df

    @pytest.mark.asyncio
    async def test_real_unconfigured_connection_raises_unavailable_not_empty(self):
        conn = TushareConnection()
        if conn.is_available():
            pytest.skip("当前环境已配置 Tushare 凭据，跳过未配置路径（不触网）")
        cases = (
            {"ts_code": "600436.SH", "start_date": "2018-12-01", "end_date": "2018-12-31"},
            {"ts_code": "601318.SH"},
            {"trade_date": "2018-12-27"},
            {},
        )
        for kwargs in cases:
            with pytest.raises(DataSourceUnavailableError):
                await fetch_block_trade(conn, **kwargs)
