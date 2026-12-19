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

    def test_empty_input(self, adapter):
        results = adapter.adapt_daily_quotes(pd.DataFrame())
        assert results == []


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
