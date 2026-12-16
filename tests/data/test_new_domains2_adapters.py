"""四个新增 A 股数据域测试 — 适配器归一、静态注册与真实 Mongo 读写。

覆盖 macro / concepts / trading_suspensions / earnings_forecast：
- 纯函数适配器：真实列名映射、单位换算、缺键丢行、0 值保真、空 DataFrame
- 真实 Mongo：仓储 upsert 幂等与唯一键覆盖、DataInterface read/read_latest/as_of
- 静态注册：DataDomain、集合名、唯一键、refresh/normalizer 注册与 as_of 可见性

不联网、不 mock：上游 DataFrame 使用真实列名与真实 schema 形状的测试记录；
仓储与读取走容器内真实 MongoDB（独立测试库），测试前后清理测试数据。
"""

import logging
from datetime import date, timedelta

import pandas as pd
import pytest

from app.data.core.as_of import (
    is_record_visible,
    macro_period_day,
    mongo_as_of_filter,
)
from app.data.core.domain import (
    DOMAIN_SEMANTIC_TYPE,
    MARKET_DATA_DOMAINS,
    DataDomain,
)
from app.data.core.interface import DataInterface
from app.data.core.refresh_service import (
    _INCREMENTAL_DOMAINS,
    _SUPPORTED_ON_DEMAND_DOMAINS,
    filter_records_for_as_of,
)
from app.data.core.registry.capability import CapabilityRegistry
from app.data.processor.normalizer import DOMAIN_METHOD_MAP
from app.data.sources.cn.akshare.adapter import (
    AKShareCNAdapter,
    _parse_macro_period,
)
from app.data.sources.cn.akshare.api.earnings_forecast import _resolve_report_periods
from app.data.sources.cn.akshare.api.macro import resolve_macro_families
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.index_definitions import get_unique_key
from app.data.storage.mongo.repositories.concepts_repo import ConceptsRepo
from app.data.storage.mongo.repositories.earnings_forecast_repo import EarningsForecastRepo
from app.data.storage.mongo.repositories.macro_repo import MacroRepo
from app.data.storage.mongo.repositories.trading_suspensions_repo import (
    TradingSuspensionsRepo,
)

pytestmark = pytest.mark.requires_db

ADAPTER_LOGGER = "app.data.sources.cn.akshare.adapter"
DOMAINS = ["macro", "concepts", "trading_suspensions", "earnings_forecast"]
TEST_SYMBOLS = ["910001", "910002", "910003", "910004"]
TEST_INDICATORS = [
    "910001_gdp", "910001_cpi", "910001_ppi", "910001_pmi", "910001_m2",
]


def _adapter() -> AKShareCNAdapter:
    return AKShareCNAdapter()


def _drop_counts(caplog) -> str:
    return " | ".join(r.getMessage() for r in caplog.records)


async def _purge(db) -> None:
    for domain in DOMAINS:
        coll = db[get_collection_name(domain, "CN")]
        if domain == "macro":
            await coll.delete_many({"indicator_code": {"$in": TEST_INDICATORS}})
        else:
            await coll.delete_many({"symbol": {"$in": TEST_SYMBOLS}})


@pytest.fixture
async def clean_domains(real_mongo_db):
    """真实 Mongo + 四个新集合测试数据前后清理。"""
    await _purge(real_mongo_db)
    yield real_mongo_db
    await _purge(real_mongo_db)


# ============================================================
# 宏观指标 adapter
# ============================================================


class TestMacroAdapter:
    def test_gdp_quarter_frame_mapping(self):
        df = pd.DataFrame([{
            "季度": "2026年第3季度",
            "国内生产总值-绝对值": 320000.0,
            "国内生产总值-同比增长": 5.2,
            "第一产业-绝对值": 20000.0,
            "第一产业-同比增长": 3.1,
            "第二产业-绝对值": 150000.0,
            "第二产业-同比增长": 5.5,
            "第三产业-绝对值": 150000.0,
            "第三产业-同比增长": 5.4,
        }])
        rows = _adapter().adapt_macro(df)
        by_code = {r.indicator_code: r for r in rows}
        assert set(by_code) == {"gdp", "gdp_yoy"}
        gdp = by_code["gdp"]
        assert gdp.symbol == "gdp" and gdp.market == "CN"
        assert gdp.data_source == "akshare"
        assert gdp.period == "2026Q3"
        assert gdp.value == pytest.approx(320000.0)
        assert gdp.unit == "亿元"
        assert gdp.publish_date is None
        yoy = by_code["gdp_yoy"]
        assert yoy.period == "2026Q3" and yoy.value == pytest.approx(5.2)
        assert yoy.unit == "%"

    def test_cpi_month_frame_mapping_and_zero_preserved(self):
        df = pd.DataFrame([{
            "月份": "2026年9月份",
            "全国-当月": 100.2,
            "全国-同比增长": 0.4,
            "全国-环比增长": 0.0,
            "全国-累计": 1.2,
            "城市-当月": 100.1,
            "城市-同比增长": 0.3,
            "城市-环比增长": 0.0,
            "城市-累计": 1.1,
            "农村-当月": 100.5,
            "农村-同比增长": 0.6,
            "农村-环比增长": 0.0,
            "农村-累计": 1.3,
        }])
        rows = _adapter().adapt_macro(df)
        by_code = {r.indicator_code: r for r in rows}
        assert set(by_code) == {"cpi", "cpi_mom", "cpi_acc"}
        assert by_code["cpi"].period == "2026-09"
        assert by_code["cpi"].value == pytest.approx(0.4)
        assert by_code["cpi"].unit == "%"
        assert by_code["cpi_mom"].value == 0.0
        assert by_code["cpi_mom"].to_db_doc()["value"] == 0.0
        assert by_code["cpi_acc"].value == pytest.approx(1.2)

    def test_ppi_pmi_m2_frames(self):
        ppi = _adapter().adapt_macro(pd.DataFrame([{
            "月份": "2026年8月份",
            "当月": 99.5,
            "当月同比增长": -1.2,
            "累计": -0.8,
        }]))
        assert {r.indicator_code: r.value for r in ppi} == {
            "ppi": -1.2, "ppi_acc": -0.8,
        }
        assert all(r.period == "2026-08" for r in ppi)

        pmi = _adapter().adapt_macro(pd.DataFrame([{
            "月份": "2026年9月份",
            "制造业-指数": 50.1,
            "制造业-同比增长": 0.5,
            "非制造业-指数": 51.2,
            "非制造业-同比增长": 0.0,
        }]))
        by_code = {r.indicator_code: r for r in pmi}
        assert by_code["pmi"].value == pytest.approx(50.1)
        assert by_code["pmi"].unit == "指数"
        assert by_code["pmi_non_manufacturing"].value == pytest.approx(51.2)
        assert by_code["pmi_non_manufacturing"].unit == "指数"

        m2 = _adapter().adapt_macro(pd.DataFrame([{
            "月份": "2026年9月份",
            "货币和准货币(M2)-数量(亿元)": 3200000.0,
            "货币和准货币(M2)-同比增长": 8.1,
            "货币和准货币(M2)-环比增长": 0.6,
            "货币(M1)-数量(亿元)": 680000.0,
            "货币(M1)-同比增长": 3.2,
            "货币(M1)-环比增长": 0.3,
            "流通中的现金(M0)-数量(亿元)": 130000.0,
            "流通中的现金(M0)-同比增长": 10.1,
            "流通中的现金(M0)-环比增长": 0.8,
        }]))
        by_code = {r.indicator_code: r for r in m2}
        assert by_code["m2"].value == pytest.approx(3200000.0)
        assert by_code["m2"].unit == "亿元"
        assert by_code["m2_yoy"].value == pytest.approx(8.1)
        assert by_code["m1"].period == "2026-09"

    def test_standard_frame_mapping_and_missing_rows(self, caplog):
        df = pd.DataFrame([
            {
                "indicator_code": "910001_cpi", "indicator_name": "测试CPI",
                "period": "2026-10-31", "value": 0.0, "unit": "%",
                "publish_date": date(2026, 11, 10),
            },
            {"indicator_name": "缺指标", "period": "2026-09", "value": 1.0},
            {"indicator_code": "910001_ppi", "value": 1.0},
            {"indicator_code": "910001_pmi", "period": "2026-09"},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            rows = _adapter().adapt_macro(df)
        assert len(rows) == 1
        r = rows[0]
        assert r.indicator_code == "910001_cpi"
        assert r.symbol == "910001_cpi"
        assert r.indicator_name == "测试CPI"
        assert r.period == "2026-10-31"
        assert r.value == 0.0
        assert r.publish_date == "2026-11-10"
        msg = _drop_counts(caplog)
        assert "macro" in msg and "3/4" in msg
        assert "indicator_code=1" in msg and "period=1" in msg and "value=1" in msg

    def test_period_parsing_variants(self):
        assert _parse_macro_period("2026年第4季度") == "2026Q4"
        assert _parse_macro_period("2026年第1-4季度") == "2026Q4"
        assert _parse_macro_period("2026Q3") == "2026Q3"
        assert _parse_macro_period("2026年9月份") == "2026-09"
        assert _parse_macro_period("2026-09-30") == "2026-09-30"
        assert _parse_macro_period(None) is None

    def test_empty_dataframe_and_none(self):
        assert _adapter().adapt_macro(pd.DataFrame()) == []
        assert _adapter().adapt_macro(None) == []

    def test_resolve_macro_families(self):
        assert resolve_macro_families(None) == ["gdp", "cpi", "ppi", "pmi", "m2"]
        assert resolve_macro_families("gdp_yoy") == ["gdp"]
        assert resolve_macro_families("m1_yoy") == ["m2"]
        assert resolve_macro_families("cpi") == ["cpi"]


# ============================================================
# 概念题材 adapter
# ============================================================


class TestConceptsAdapter:
    def test_em_cons_frame_mapping(self):
        df = pd.DataFrame([{
            "序号": 1,
            "代码": "910001",
            "名称": "测试股份",
            "最新价": 12.5,
            "涨跌幅": 3.2,
            "板块代码": "BK9101",
            "板块名称": "测试概念",
            "trade_date": "2026-12-17",
        }])
        rows = _adapter().adapt_concepts(df)
        assert len(rows) == 1
        r = rows[0]
        assert r.symbol == "910001" and r.market == "CN"
        assert r.data_source == "akshare"
        assert r.concept_code == "BK9101"
        assert r.concept_name == "测试概念"
        assert r.trade_date == "2026-12-17"

    def test_standard_columns_aliases(self):
        df = pd.DataFrame([{
            "concept_code": "BK9102",
            "concept_name": "别名概念",
            "symbol": "sz910002",
            "trade_date": date(2026, 12, 16),
        }])
        r = _adapter().adapt_concepts(df)[0]
        assert r.symbol == "910002"
        assert r.trade_date == "2026-12-16"

    def test_missing_keys_dropped(self, caplog):
        df = pd.DataFrame([
            {"板块代码": "BK9101", "代码": "910001", "板块名称": "有效"},
            {"代码": "910002", "板块名称": "缺概念代码"},
            {"板块代码": "BK9102", "板块名称": "概念列表行无成分代码"},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            rows = _adapter().adapt_concepts(df)
        assert len(rows) == 1
        msg = _drop_counts(caplog)
        assert "concepts" in msg and "2/3" in msg
        assert "concept_code=1" in msg and "symbol=1" in msg

    def test_empty_dataframe_and_none(self):
        assert _adapter().adapt_concepts(pd.DataFrame()) == []
        assert _adapter().adapt_concepts(None) == []


# ============================================================
# 停复牌 adapter
# ============================================================


class TestTradingSuspensionsAdapter:
    def test_stock_tfp_em_frame_mapping(self):
        df = pd.DataFrame([{
            "序号": 1,
            "代码": "910001",
            "名称": "测试股份",
            "停牌时间": date(2026, 1, 10),
            "停牌截止时间": date(2026, 1, 16),
            "停牌期限": "6个交易日",
            "停牌原因": "筹划重大资产重组",
            "所属市场": "深交所",
            "预计复牌时间": date(2026, 1, 19),
        }])
        rows = _adapter().adapt_trading_suspensions(df)
        assert len(rows) == 1
        r = rows[0]
        assert r.symbol == "910001" and r.market == "CN"
        assert r.data_source == "akshare"
        assert r.suspend_date == "2026-01-10"
        assert r.resume_date == "2026-01-19"
        assert r.suspend_type == "停牌"
        assert r.reason == "筹划重大资产重组"

    def test_suspend_type_normalization_and_optional_fields(self):
        df = pd.DataFrame([
            {"代码": "910001", "停牌时间": "2026-01-17",
             "停复牌类型": "复牌", "停牌原因": "复牌"},
            {"代码": "910002", "停牌时间": "2026-02-01",
             "类型": "未知类型"},
        ])
        rows = _adapter().adapt_trading_suspensions(df)
        assert len(rows) == 2
        assert rows[0].suspend_type == "复牌"
        assert rows[0].resume_date is None
        assert rows[1].suspend_type == "其他"
        assert rows[1].reason is None

    def test_missing_keys_dropped(self, caplog):
        df = pd.DataFrame([
            {"代码": "910001", "停牌时间": date(2026, 1, 10), "停牌原因": "有效"},
            {"停牌时间": date(2026, 1, 10), "停牌原因": "缺代码"},
            {"代码": "910002", "停牌原因": "缺停牌时间"},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            rows = _adapter().adapt_trading_suspensions(df)
        assert len(rows) == 1
        msg = _drop_counts(caplog)
        assert "trading_suspensions" in msg and "2/3" in msg
        assert "symbol=1" in msg and "suspend_date=1" in msg

    def test_empty_dataframe_and_none(self):
        assert _adapter().adapt_trading_suspensions(pd.DataFrame()) == []
        assert _adapter().adapt_trading_suspensions(None) == []


# ============================================================
# 业绩预告 adapter
# ============================================================


class TestEarningsForecastAdapter:
    def _frame(self, **overrides):
        row = {
            "序号": 1,
            "股票代码": "910001",
            "股票简称": "测试股份",
            "预测指标": "归属于上市公司股东的净利润",
            "业绩变动": "净利润较上年同期增加",
            "预测数值": 125000000.0,
            "业绩变动幅度": 150.5,
            "业绩变动原因": "主营业务收入增长",
            "预告类型": "预增",
            "上年同期值": 50000000.0,
            "公告日期": date(2026, 10, 15),
            "report_period": "2026-09-30",
        }
        row.update(overrides)
        return pd.DataFrame([row])

    def test_em_frame_mapping(self):
        rows = _adapter().adapt_earnings_forecast(self._frame())
        assert len(rows) == 1
        r = rows[0]
        assert r.symbol == "910001" and r.market == "CN"
        assert r.data_source == "akshare"
        assert r.report_period == "2026-09-30"
        assert r.forecast_type == "预增"
        assert r.net_profit_min == pytest.approx(125000000.0)
        assert r.net_profit_max == pytest.approx(125000000.0)
        assert r.change_pct_min == pytest.approx(150.5)
        assert r.change_pct_max == pytest.approx(150.5)
        assert r.announce_date == "2026-10-15"
        assert r.summary == "净利润较上年同期增加"

    def test_unit_conversion_to_yuan(self):
        df = pd.DataFrame([{
            "股票代码": "910001",
            "预告类型": "预增",
            "report_period": "2026-09-30",
            "公告日期": date(2026, 10, 15),
            "净利润-下限": 12000.0,
            "净利润-上限": 18000.0,
            "净利润单位": "万元",
            "业绩变动幅度-下限": -30.0,
            "业绩变动幅度-上限": 20.0,
        }])
        r = _adapter().adapt_earnings_forecast(df)[0]
        assert r.net_profit_min == pytest.approx(1.2e8)
        assert r.net_profit_max == pytest.approx(1.8e8)
        assert r.change_pct_min == pytest.approx(-30.0)
        assert r.change_pct_max == pytest.approx(20.0)

    def test_inline_units_and_range_strings(self):
        df = pd.DataFrame([{
            "股票代码": "910001",
            "预告类型": "扭亏",
            "report_period": "2026-09-30",
            "公告日期": date(2026, 10, 15),
            "预测数值": "1.5亿~2.2亿元",
            "业绩变动幅度": "50%~80%",
        }])
        r = _adapter().adapt_earnings_forecast(df)[0]
        assert r.net_profit_min == pytest.approx(1.5e8)
        assert r.net_profit_max == pytest.approx(2.2e8)
        assert r.change_pct_min == pytest.approx(50.0)
        assert r.change_pct_max == pytest.approx(80.0)

    def test_zero_values_preserved(self):
        df = self._frame(预测数值=0.0, 业绩变动幅度=0.0, 公告日期=None)
        r = _adapter().adapt_earnings_forecast(df)[0]
        assert r.net_profit_min == 0.0 and r.net_profit_max == 0.0
        assert r.change_pct_min == 0.0 and r.change_pct_max == 0.0
        assert r.announce_date is None
        doc = r.to_db_doc()
        assert doc["net_profit_min"] == 0.0 and doc["change_pct_min"] == 0.0

    def test_missing_keys_dropped(self, caplog):
        df = pd.DataFrame([
            {"股票代码": "910001", "report_period": "2026-09-30",
             "预告类型": "预增", "公告日期": date(2026, 10, 15)},
            {"report_period": "2026-09-30", "预告类型": "预增"},
            {"股票代码": "910002", "预告类型": "预增"},
            {"股票代码": "910003", "report_period": "2026-09-30"},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            rows = _adapter().adapt_earnings_forecast(df)
        assert len(rows) == 1
        msg = _drop_counts(caplog)
        assert "earnings_forecast" in msg and "3/4" in msg
        assert "symbol=1" in msg and "report_period=1" in msg
        assert "forecast_type=1" in msg

    def test_empty_dataframe_and_none(self):
        assert _adapter().adapt_earnings_forecast(pd.DataFrame()) == []
        assert _adapter().adapt_earnings_forecast(None) == []

    def test_report_period_resolution(self):
        assert _resolve_report_periods(report_period="2026-09-30") == ["20260930"]
        today = date.today()
        periods = _resolve_report_periods(
            start_date=(today - timedelta(days=370)).isoformat(),
            end_date=today.isoformat(),
            max_periods=4,
        )
        assert len(periods) == 4
        assert periods == sorted(periods, reverse=True)
        assert all(p[-4:] in ("0331", "0630", "0930", "1231") for p in periods)


# ============================================================
# 静态注册与 as_of 可见性
# ============================================================


class TestNewDomains2StaticRegistration:
    def test_domain_collection_unique_key_and_registries(self):
        expected_collections = {
            "macro": "stock_macro",
            "concepts": "stock_concepts",
            "trading_suspensions": "stock_trading_suspensions",
            "earnings_forecast": "stock_earnings_forecast",
        }
        expected_keys = {
            "macro": ["indicator_code", "period"],
            "concepts": ["concept_code", "symbol"],
            "trading_suspensions": ["symbol", "suspend_date", "suspend_type"],
            "earnings_forecast": ["symbol", "report_period", "forecast_type"],
        }
        for domain in DOMAINS:
            assert DataDomain(domain).value == domain
            assert DataDomain(domain) in DOMAIN_SEMANTIC_TYPE
            assert DataDomain(domain) not in MARKET_DATA_DOMAINS
            base = expected_collections[domain]
            assert get_collection_name(domain, "CN") == base
            assert get_collection_name(domain, "HK") == f"{base}_hk"
            assert get_collection_name(domain, "US") == f"{base}_us"
            assert get_unique_key(domain) == expected_keys[domain]
            assert DOMAIN_METHOD_MAP[domain] == f"adapt_{domain}"
            assert domain in _SUPPORTED_ON_DEMAND_DOMAINS
            assert domain in _INCREMENTAL_DOMAINS

    def test_data_interface_reader_and_capability_registered(self):
        reader = DataInterface().reader
        registry = CapabilityRegistry()
        for domain in DOMAINS:
            assert reader.supports_domain(domain)
            assert "akshare" in registry.get_available_sources(domain, market="CN")

    def test_as_of_visibility_rules(self):
        # macro：发布日优先；缺 publish_date 时按 period 期末日兜底
        assert is_record_visible(
            "macro", {"publish_date": "2026-10-18", "period": "2026Q3"}, "2026-10-18"
        )
        assert not is_record_visible(
            "macro", {"publish_date": "2026-10-18", "period": "2026Q3"}, "2026-10-17"
        )
        assert is_record_visible("macro", {"period": "2026Q3"}, "2026-09-30")
        assert not is_record_visible("macro", {"period": "2026Q3"}, "2026-09-29")
        assert is_record_visible("macro", {"period": "2026-09"}, "2026-09-30")
        assert not is_record_visible("macro", {"period": "2026-09"}, "2026-09-29")
        assert not is_record_visible("macro", {}, "2026-12-31")
        assert macro_period_day("2026Q3") == "2026-09-30"
        assert macro_period_day("2026-02") == "2026-02-28"
        assert macro_period_day("2026-09-30") == "2026-09-30"
        assert mongo_as_of_filter("macro", "2026-09-30") is None

        # concepts：按快照日
        assert is_record_visible("concepts", {"trade_date": "2026-01-10"}, "2026-01-10")
        assert not is_record_visible(
            "concepts", {"trade_date": "2026-01-11"}, "2026-01-10"
        )
        assert not is_record_visible("concepts", {}, "2026-01-10")

        # trading_suspensions：按停牌日，缺主字段不返回
        assert is_record_visible(
            "trading_suspensions", {"suspend_date": "2026-01-10"}, "2026-01-10"
        )
        assert not is_record_visible(
            "trading_suspensions", {"suspend_date": "2026-01-11"}, "2026-01-10"
        )
        assert not is_record_visible("trading_suspensions", {}, "2026-01-10")

        # earnings_forecast：按公告日，缺公告日保守不返回
        assert is_record_visible(
            "earnings_forecast", {"announce_date": "2026-10-15"}, "2026-10-15"
        )
        assert not is_record_visible(
            "earnings_forecast", {"announce_date": "2026-10-16"}, "2026-10-15"
        )
        assert not is_record_visible(
            "earnings_forecast", {"report_period": "2026-09-30"}, "2026-12-31"
        )

        kept, dropped = filter_records_for_as_of(
            "earnings_forecast",
            [
                {"announce_date": "2026-10-15"},
                {"announce_date": "2026-10-20"},
                {},
            ],
            "2026-10-15",
        )
        assert kept == [{"announce_date": "2026-10-15"}]
        assert dropped == 2


# ============================================================
# 真实 Mongo — 仓储 upsert / 唯一键覆盖 / as_of 读取
# ============================================================


def _macro_doc(indicator_code="910001_gdp", period="2026Q3", **kw):
    doc = {
        "symbol": indicator_code,
        "market": "CN",
        "data_source": "test",
        "indicator_code": indicator_code,
        "indicator_name": indicator_code,
        "period": period,
        "value": 310000.0,
        "unit": "亿元",
    }
    doc.update(kw)
    return doc


def _concept_doc(concept_code="BK9101", symbol="910001", trade_date="2026-01-10", **kw):
    doc = {
        "symbol": symbol,
        "market": "CN",
        "data_source": "test",
        "concept_code": concept_code,
        "concept_name": f"概念-{concept_code}",
        "trade_date": trade_date,
    }
    doc.update(kw)
    return doc


def _susp_doc(
    symbol="910001", suspend_date="2026-01-10", suspend_type="停牌", **kw,
):
    doc = {
        "symbol": symbol,
        "market": "CN",
        "data_source": "test",
        "suspend_date": suspend_date,
        "resume_date": "2026-01-17",
        "suspend_type": suspend_type,
        "reason": "重大事项",
    }
    doc.update(kw)
    return doc


def _forecast_doc(
    symbol="910001", report_period="2026-09-30", forecast_type="预增",
    announce_date="2026-10-15", **kw,
):
    doc = {
        "symbol": symbol,
        "market": "CN",
        "data_source": "test",
        "report_period": report_period,
        "forecast_type": forecast_type,
        "net_profit_min": 1.5e8,
        "net_profit_max": 2.5e8,
        "change_pct_min": 100.0,
        "change_pct_max": 150.0,
        "announce_date": announce_date,
        "summary": "业绩预增",
    }
    doc.update(kw)
    return doc


class TestNewDomains2RealMongo:
    async def test_repos_skip_records_missing_unique_key_fields(self, clean_domains):
        assert await MacroRepo().upsert_many([
            {"indicator_code": "910001_gdp", "symbol": "910001_gdp",
             "value": 1.0, "data_source": "t"},
        ], "CN") == 0
        assert await ConceptsRepo().upsert_many([
            {"concept_code": "BK9101", "data_source": "t"},
        ], "CN") == 0
        assert await TradingSuspensionsRepo().upsert_many([
            {"symbol": "910001", "suspend_date": "2026-01-10", "data_source": "t"},
        ], "CN") == 0
        assert await EarningsForecastRepo().upsert_many([
            {"symbol": "910001", "report_period": "2026-09-30", "data_source": "t"},
        ], "CN") == 0

    async def test_macro_repo_upsert_as_of_and_latest(self, clean_domains):
        repo = MacroRepo()
        n1 = await repo.upsert_many([
            _macro_doc("910001_gdp", "2026Q2", value=300000.0,
                       publish_date="2026-07-15"),
            _macro_doc("910001_gdp", "2026Q3", value=310000.0,
                       publish_date="2026-10-18"),
            _macro_doc("910001_cpi", "2026-09", value=0.5, unit="%"),
        ], "CN")
        assert n1 == 3
        n2 = await repo.upsert_many([
            _macro_doc("910001_gdp", "2026Q3", value=315000.0,
                       publish_date="2026-10-18", data_source="akshare"),
        ], "CN")
        assert n2 == 1
        coll = clean_domains[get_collection_name("macro", "CN")]
        assert await coll.count_documents(
            {"indicator_code": {"$in": TEST_INDICATORS}}
        ) == 3
        doc = await coll.find_one({"indicator_code": "910001_gdp", "period": "2026Q3"})
        assert doc["value"] == 315000.0 and doc["data_source"] == "akshare"

        direct = await repo.get_by_indicator(
            "910001_gdp", "CN", as_of="2026-10-01"
        )
        assert [d["period"] for d in direct] == ["2026Q2"]

        di = DataInterface()
        env = await di.read(
            "CN", "macro", symbol="910001_gdp", as_of="2026-10-01"
        )
        assert [d["period"] for d in env["data"]] == ["2026Q2"]
        assert env["data_cutoff"] == "2026-07-15"
        env2 = await di.read(
            "CN", "macro", symbol="910001_gdp", as_of="2026-10-18"
        )
        assert {d["period"] for d in env2["data"]} == {"2026Q2", "2026Q3"}
        assert env2["data_cutoff"] == "2026-10-18"
        env3 = await di.read(
            "CN", "macro", filters={"indicator_code": "910001_cpi"},
            as_of="2026-09-30",
        )
        assert [d["period"] for d in env3["data"]] == ["2026-09"]
        assert env3["data_cutoff"] == "2026-09-30"
        env4 = await di.read(
            "CN", "macro", filters={"indicator_code": "910001_cpi"},
            as_of="2026-09-29",
        )
        assert env4["data"] == []
        env5 = await di.read(
            "CN", "macro",
            filters={"indicator_code": "910001_cpi", "period": "2026-09"},
        )
        assert len(env5["data"]) == 1
        latest = await di.read_latest("CN", "macro", "910001_gdp")
        assert latest["period"] == "2026Q3" and latest["value"] == 315000.0

    async def test_concepts_repo_upsert_and_as_of(self, clean_domains):
        repo = ConceptsRepo()
        n1 = await repo.upsert_many([
            _concept_doc("BK9101", "910001", "2026-01-10", concept_name="概念A"),
            _concept_doc("BK9101", "910002", "2026-01-10", concept_name="概念A"),
            _concept_doc("BK9102", "910001", "2026-01-12", concept_name="概念B"),
        ], "CN")
        assert n1 == 3
        n2 = await repo.upsert_many([
            _concept_doc("BK9101", "910001", "2026-01-10",
                         concept_name="概念A改", data_source="akshare"),
        ], "CN")
        assert n2 == 1
        coll = clean_domains[get_collection_name("concepts", "CN")]
        assert await coll.count_documents({"symbol": {"$in": TEST_SYMBOLS}}) == 3
        doc = await coll.find_one({"concept_code": "BK9101", "symbol": "910001"})
        assert doc["concept_name"] == "概念A改"
        assert doc["data_source"] == "akshare"

        direct = await repo.get_by_concept("BK9101", "CN", as_of="2026-01-11")
        assert {d["symbol"] for d in direct} == {"910001", "910002"}

        di = DataInterface()
        env = await di.read(
            "CN", "concepts", symbol="910001", as_of="2026-01-11"
        )
        assert [d["concept_code"] for d in env["data"]] == ["BK9101"]
        assert env["data_cutoff"] == "2026-01-10"
        env2 = await di.read(
            "CN", "concepts", filters={"concept_code": "BK9101"},
            as_of="2026-01-11",
        )
        assert {d["symbol"] for d in env2["data"]} == {"910001", "910002"}
        assert env2["data_cutoff"] == "2026-01-10"
        env3 = await di.read("CN", "concepts", as_of="2026-01-12")
        assert len(env3["data"]) == 1
        assert env3["data"][0]["concept_code"] == "BK9102"
        assert env3["data_cutoff"] == "2026-01-12"
        env4 = await di.read("CN", "concepts", symbol="910001")
        assert {d["concept_code"] for d in env4["data"]} == {"BK9101", "BK9102"}
        latest = await di.read_latest("CN", "concepts", "910001")
        assert latest["concept_code"] == "BK9102"

    async def test_trading_suspensions_repo_upsert_and_as_of(self, clean_domains):
        repo = TradingSuspensionsRepo()
        n1 = await repo.upsert_many([
            _susp_doc("910001", "2026-01-10", "停牌"),
            _susp_doc("910001", "2026-01-17", "复牌", resume_date=None,
                      reason=None),
            _susp_doc("910001", "2026-02-05", "停牌"),
            _susp_doc("910002", "2026-01-11", "停牌"),
        ], "CN")
        assert n1 == 4
        n2 = await repo.upsert_many([
            _susp_doc("910001", "2026-01-10", "停牌",
                      reason="筹划重大资产重组", data_source="akshare"),
        ], "CN")
        assert n2 == 1
        coll = clean_domains[get_collection_name("trading_suspensions", "CN")]
        assert await coll.count_documents({"symbol": {"$in": TEST_SYMBOLS}}) == 4
        doc = await coll.find_one({
            "symbol": "910001", "suspend_date": "2026-01-10",
            "suspend_type": "停牌",
        })
        assert doc["reason"] == "筹划重大资产重组"
        assert doc["data_source"] == "akshare"

        direct = await repo.get_by_symbol("910001", "CN", as_of="2026-01-25")
        assert [d["suspend_date"] for d in direct] == ["2026-01-17", "2026-01-10"]

        di = DataInterface()
        env = await di.read(
            "CN", "trading_suspensions", symbol="910001", as_of="2026-01-25"
        )
        assert [d["suspend_date"] for d in env["data"]] == ["2026-01-17", "2026-01-10"]
        assert env["data_cutoff"] == "2026-01-17"
        env2 = await di.read(
            "CN", "trading_suspensions", symbol="910001",
            filters={"suspend_type": "停牌"}, as_of="2026-01-12",
        )
        assert [d["suspend_date"] for d in env2["data"]] == ["2026-01-10"]
        assert env2["data_cutoff"] == "2026-01-10"
        latest = await di.read_latest("CN", "trading_suspensions", "910001")
        assert latest["suspend_date"] == "2026-02-05"

    async def test_earnings_forecast_repo_upsert_and_as_of(self, clean_domains):
        repo = EarningsForecastRepo()
        n1 = await repo.upsert_many([
            _forecast_doc("910001", "2026-09-30", "预增", "2026-10-15"),
            _forecast_doc("910001", "2025-12-31", "预减", "2026-01-20"),
            _forecast_doc("910002", "2026-09-30", "预增", "2026-10-20"),
            _forecast_doc("910001", "2026-06-30", "扭亏", announce_date=None),
        ], "CN")
        assert n1 == 4
        n2 = await repo.upsert_many([
            _forecast_doc("910001", "2026-09-30", "预增", "2026-10-15",
                          net_profit_max=2.6e8, data_source="akshare"),
        ], "CN")
        assert n2 == 1
        coll = clean_domains[get_collection_name("earnings_forecast", "CN")]
        assert await coll.count_documents({"symbol": {"$in": TEST_SYMBOLS}}) == 4
        doc = await coll.find_one({
            "symbol": "910001", "report_period": "2026-09-30",
            "forecast_type": "预增",
        })
        assert doc["net_profit_max"] == 2.6e8
        assert doc["data_source"] == "akshare"

        direct = await repo.get_by_symbol("910001", "CN", as_of="2026-10-01")
        assert [d["report_period"] for d in direct] == ["2025-12-31"]

        di = DataInterface()
        env = await di.read(
            "CN", "earnings_forecast", symbol="910001", as_of="2026-10-15"
        )
        assert [d["report_period"] for d in env["data"]] == [
            "2026-09-30", "2025-12-31",
        ]
        assert env["data_cutoff"] == "2026-10-15"
        env2 = await di.read(
            "CN", "earnings_forecast", symbol="910001",
            start_date="2026-01-01", end_date="2026-12-31",
            as_of="2026-10-15",
        )
        assert [d["report_period"] for d in env2["data"]] == ["2026-09-30"]
        assert env2["data_cutoff"] == "2026-10-15"
        env3 = await di.read(
            "CN", "earnings_forecast", symbol="910001",
            filters={"forecast_type": "预增"}, as_of="2026-10-01",
        )
        assert env3["data"] == []
        latest = await di.read_latest("CN", "earnings_forecast", "910001")
        assert latest["report_period"] == "2026-09-30"
