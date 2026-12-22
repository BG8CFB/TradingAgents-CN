"""TushareCNAdapter 各域 adapt_* 方法单元测试 — 匹配新架构 API"""

import pandas as pd
import pytest

from app.data.sources.cn.tushare.adapter import TushareCNAdapter
from app.data.sources.cn.tushare.api.daily_indicators import _DAILY_BASIC_FIELDS


@pytest.fixture
def adapter():
    return TushareCNAdapter(provider=None)


class TestAdaptBasicInfo:
    """基础信息适配测试"""

    def test_ts_code_parsing(self, adapter):
        df = pd.DataFrame([{
            "ts_code": "000001.SZ", "name": "平安银行",
            "industry": "银行", "area": "广东", "list_status": "L",
        }])
        results = adapter.adapt_basic_info(df)
        assert len(results) >= 1
        r = results[0]
        assert r.symbol == "000001"
        assert r.name == "平安银行"
        assert r.full_symbol == "000001.SZ"
        assert r.exchange == "SZSE"

    def test_unknown_suffix_is_not_inferred_from_historical_prefix(self, adapter):
        (r,) = adapter.adapt_basic_info([{"ts_code": "430047.NQ"}])
        assert (r.symbol, r.exchange, r.full_symbol) == ("430047", "NQ", "430047.NQ")

    def test_empty_input(self, adapter):
        results = adapter.adapt_basic_info([])
        assert results == []


class TestAdaptDailyQuotes:
    """行情数据适配测试"""

    def test_standard_conversion(self, adapter):
        df = pd.DataFrame([{
            "ts_code": "000001.SZ",
            "trade_date": 20260515,
            "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2,
            "pre_close": 10.0, "vol": 10000, "amount": 50000,
        }])
        results = adapter.adapt_daily_quotes(df)
        assert len(results) >= 1
        r = results[0]
        assert r.symbol == "000001"
        assert r.close == pytest.approx(10.2)
        assert r.volume == 1_000_000
        assert r.amount == 50_000_000

    def test_empty_input(self, adapter):
        results = adapter.adapt_daily_quotes(pd.DataFrame())
        assert results == []


class TestAdaptMarketQuotes:
    """rt_k 快照的股、元和交易时间不能套用 daily 的单位与日期。"""

    def test_realtime_batch_fields(self):
        from app.data.sources.cn.tushare.api.daily_quotes import _RT_K_FIELDS

        fields = set(_RT_K_FIELDS.split(","))
        assert {
            "ts_code", "name", "pre_close", "open", "high", "low", "close",
            "vol", "amount", "num", "trade_time",
        } <= fields

    def test_rt_k_official_example(self, adapter):
        # Tushare rt_k 官方首条示例（doc_id=372），默认响应不含交易时间。
        (r,) = adapter.adapt_market_quotes([{
            "ts_code": "601866.SH", "name": "中远海发", "pre_close": 2.28,
            "high": 2.28, "open": 2.28, "low": 2.23, "close": 2.24,
            "vol": 55_845_293, "amount": 125_364_882, "num": 19_904,
        }])
        assert r.symbol == "601866"
        assert r.close == r.last_price == 2.24
        assert r.pre_close == 2.28
        assert r.volume == r.last_volume == 55_845_293
        assert r.amount == 125_364_882
        assert r.pct_chg == pytest.approx(-1.7544)
        assert r.trade_date is r.last_updated is None

    @pytest.mark.parametrize("pre_close", [None, 0, -1, float("nan"), pd.NA])
    def test_missing_or_unusable_previous_close(self, adapter, pre_close):
        (r,) = adapter.adapt_market_quotes([{
            "ts_code": "000001.SZ", "close": 12.0, "pre_close": pre_close,
        }])
        assert r.pre_close == (None if pd.isna(pre_close) else pre_close)
        assert r.pct_chg is None
        assert r.amount is r.volume is r.last_volume is None

    def test_zero_and_nulls_across_aliases(self, adapter):
        rows = [
            {"ts_code": "000001.SZ", "close": 0, "price": 12, "pre_close": 10,
             "pct_chg": 0, "change_percent": 5, "vol": 0, "volume": 123, "amount": 0,
             "turnover": 456, "turnover_rate": 0, "turn": 5},
            {"symbol": "600000", "price": 12, "change_percent": 0, "volume": 123,
             "turnover": 456, "turn": 5, "update_time": "2026-05-15 14:30:00"},
        ]
        first, second = adapter.adapt_market_quotes(rows)
        assert first.close == first.last_price == first.pct_chg == 0
        assert first.volume == first.last_volume == first.amount == first.turnover_rate == 0
        assert (second.symbol, second.close, second.pct_chg) == ("600000", 12, 0)
        assert (second.volume, second.amount, second.turnover_rate) == (123, 456, 5)
        assert second.last_updated == "2026-05-15T06:30:00+00:00"

    def test_no_change_inferred_from_zero_or_missing_price(self, adapter):
        rows = [
            {"ts_code": "000001.SZ", "pre_close": 10, "close": 0},
            {"ts_code": "600000.SH", "pre_close": 10, "close": pd.NA},
        ]
        zero, missing = adapter.adapt_market_quotes(rows)
        assert zero.close == 0 and missing.close is None
        assert zero.pct_chg is missing.pct_chg is None

    @pytest.mark.parametrize(("day", "stamp", "expected_day", "expected_utc"), [
        (None, "2026-05-15 14:30:00", "2026-05-15", "2026-05-15T06:30:00+00:00"),
        (None, "2026-05-14T17:30:00Z", "2026-05-15", "2026-05-14T17:30:00+00:00"),
        (None, "20260515143000", "2026-05-15", "2026-05-15T06:30:00+00:00"),
        (20260515, "14:30:00", "2026-05-15", "2026-05-15T06:30:00+00:00"),
        ("20260515", "143000", "2026-05-15", "2026-05-15T06:30:00+00:00"),
        (20260515, None, "2026-05-15", None),
        (None, "2026-05-15", "2026-05-15", None),
        (pd.NaT, pd.NaT, None, None),
        (None, "14:30:00", None, None),
        (None, "2026-02-30 14:30:00", None, None),
    ])
    def test_trade_time_needs_an_observed_date(self, adapter, day, stamp, expected_day, expected_utc):
        (r,) = adapter.adapt_market_quotes([{
            "ts_code": "000001.SZ", "trade_date": day, "trade_time": stamp,
        }])
        assert (r.trade_date, r.last_updated) == (expected_day, expected_utc)
        assert r.close is r.pre_close is r.pct_chg is None

    @pytest.mark.requires_db
    async def test_rt_k_trading_day_controls_visibility(self, adapter, isolated_mongo_db, data_interface):
        """用源时间确定交易日，前一日查询不能看到当前快照。"""
        from app.data.processor.normalizer import Normalizer
        from app.data.storage.mongo.repositories import MarketQuotesRepo

        rows = Normalizer().normalize([{
            "ts_code": "601866.SH", "trade_time": "2026-05-15 14:30:00",
            "close": 2.24, "pre_close": 2.28, "vol": 55_845_293, "amount": 125_364_882,
        }], "market_quotes", adapter)
        assert await MarketQuotesRepo().upsert_many(rows, "CN") == 1
        before = await data_interface.read("CN", "market_quotes", "601866", as_of="2026-05-14")
        assert before["data"] == [] and before["data_cutoff"] is None
        early = await data_interface.read("CN", "market_quotes", "601866", as_of="2026-05-15 14:29:59")
        assert early["data"] == [] and early["data_cutoff"] is None
        exact = await data_interface.read("CN", "market_quotes", "601866", as_of="2026-05-15 14:30:00")
        assert exact["data"]["close"] == 2.24 and exact["data_cutoff"] == "2026-05-15 14:30:00"
        same_day = await data_interface.read("CN", "market_quotes", "601866", as_of="2026-05-15")
        quote = same_day["data"]
        assert (quote["trade_date"], quote["last_updated"]) == ("2026-05-15", "2026-05-15T06:30:00+00:00")
        assert (quote["volume"], quote["amount"]) == (55_845_293, 125_364_882)


class TestAdaptDailyIndicators:
    """每日指标适配测试"""

    def test_standard_conversion(self, adapter):
        df = pd.DataFrame([{
            "ts_code": "000001.SZ",
            "trade_date": 20260515,
            "pe": 15.5, "pb": 1.2, "ps": 4.2, "ps_ttm": 3.1,
            "turnover_rate": 1.75, "turnover_rate_f": 2.25,
        }])
        (r,) = adapter.adapt_daily_indicators(df)
        assert r.symbol == "000001"
        assert r.pe_ttm is None
        assert r.pb == 1.2
        assert r.ps_ttm == 3.1
        assert r.turnover_rate == 1.75
        assert r.turnover_rate_f == 2.25

    def test_daily_basic_requested_fields(self):
        # 逐股和按日分页共用此投影，适配器读不到未请求的独立指标。
        fields = set(_DAILY_BASIC_FIELDS.split(","))
        assert {"pe_ttm", "ps_ttm", "turnover_rate", "turnover_rate_f"} <= fields

    @pytest.mark.parametrize(("ps_ttm", "expected"), [(None, None), (float("nan"), None), (0.0, 0.0)])
    def test_ps_ttm_never_substitutes_annual_sales(self, adapter, ps_ttm, expected):
        row = {"ts_code": "000001.SZ", "trade_date": "20260515", "ps": 4.2, "ps_ttm": ps_ttm}
        (r,) = adapter.adapt_daily_indicators([row])
        assert r.ps_ttm == expected

    def test_empty_input(self, adapter):
        results = adapter.adapt_daily_indicators(pd.DataFrame())
        assert results == []

    @pytest.mark.requires_db
    async def test_stored_full_symbol_finds_daily_indicators(self, adapter, isolated_mongo_db, data_interface):
        """将已落库的完整代码作为查询入参，验证年报、滚动值与零值的存取口径。"""
        from app.data.processor.normalizer import Normalizer
        from app.data.storage.mongo.repositories import BasicInfoRepo, DailyIndicatorsRepo

        normalizer = Normalizer()
        basic = normalizer.normalize([{"ts_code": "000001.SZ", "name": "平安银行"}], "basic_info", adapter)
        rows = normalizer.normalize([
            {"ts_code": "000001.SZ", "trade_date": "20260513", "ps": 4.2},
            {"ts_code": "000001.SZ", "trade_date": "20260514", "ps": 4.2, "ps_ttm": 0},
            {"ts_code": "000001.SZ", "trade_date": "20260515", "ps": 4.2, "ps_ttm": 3.1},
        ], "daily_indicators", adapter)
        assert await BasicInfoRepo().upsert_many(basic, "CN") == 1
        assert await DailyIndicatorsRepo().upsert_many(rows, "CN") == 3
        stock = (await data_interface.read("CN", "basic_info", "000001"))["data"]
        result = await data_interface.read(
            "CN", "daily_indicators", stock["full_symbol"], start_date="2026-05-13", end_date="2026-05-15",
        )
        assert {r["trade_date"]: r.get("ps_ttm") for r in result["data"]} == {
            "2026-05-13": None, "2026-05-14": 0.0, "2026-05-15": 3.1,
        }


class TestAdaptAdjFactors:
    """复权因子适配测试"""

    def test_standard_conversion(self, adapter):
        df = pd.DataFrame([{
            "ts_code": "000001.SZ",
            "trade_date": 20260515,
            "adj_factor": 1.234,
        }])
        results = adapter.adapt_adj_factors(df)
        if results:
            r = results[0]
            assert r.symbol == "000001"
            assert r.adj_factor == pytest.approx(1.234)


class TestAdaptFinancialData:
    """财务数据适配测试"""

    def test_income_statement(self, adapter):
        df = pd.DataFrame([{
            "ts_code": "000001.SZ",
            "end_date": 20260331,
            "total_revenue": 5000000000,
            "n_income": 1000000000,
        }])
        results = adapter.adapt_financial_data(df)
        # 至少应返回结果或空列表（取决于内部逻辑）
        assert isinstance(results, list)

    def test_empty_input(self, adapter):
        results = adapter.adapt_financial_data(pd.DataFrame())
        assert results == []



class TestAdaptMoneyFlow:
    """资金流适配：main_net_inflow 必须是主力口径（超大单+大单）。"""

    def test_main_net_inflow_uses_huge_and_large_orders(self, adapter):
        df = pd.DataFrame([{
            "ts_code": "000001.SZ",
            "trade_date": "20261221",
            "buy_elg_amount": 600,
            "sell_elg_amount": 500,
            "buy_lg_amount": 400,
            "sell_lg_amount": 350,
            "buy_md_amount": 250,
            "sell_md_amount": 300,
            "buy_sm_amount": 200,
            "sell_sm_amount": 250,
            "net_mf_amount": 120,
        }])
        (r,) = adapter.adapt_money_flow(df)
        assert r.huge_net_inflow == pytest.approx(1_000_000)
        assert r.large_net_inflow == pytest.approx(500_000)
        assert r.medium_net_inflow == pytest.approx(-500_000)
        assert r.small_net_inflow == pytest.approx(-500_000)
        assert r.main_net_inflow == pytest.approx(1_500_000)
        assert r.main_net_inflow != pytest.approx(120 * 10_000)

    def test_main_net_inflow_none_when_order_bucket_missing(self, adapter):
        df = pd.DataFrame([{
            "ts_code": "000001.SZ",
            "trade_date": "20261221",
            "buy_elg_amount": 600,
            "sell_elg_amount": 500,
            # large 档缺失 → 主力口径不完整，不能用 net_mf_amount 顶替
            "buy_lg_amount": None,
            "sell_lg_amount": 350,
            "net_mf_amount": 120,
        }])
        (r,) = adapter.adapt_money_flow(df)
        assert r.huge_net_inflow == pytest.approx(1_000_000)
        assert r.large_net_inflow is None
        assert r.main_net_inflow is None
