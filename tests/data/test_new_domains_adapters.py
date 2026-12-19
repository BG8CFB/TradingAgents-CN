"""四个新增 A 股投研数据域测试 — 适配器归一、静态注册与真实 Mongo 读写。

覆盖 dividend / shareholder / research_reports / announcements：
- 纯函数适配器：列映射、单位/百分比、缺键丢行、0 值保真、空 DataFrame
- 真实 Mongo：仓储 upsert 幂等与唯一键覆盖、DataInterface read/read_latest/as_of
- 静态注册：DataDomain、集合名、唯一键、refresh/normalizer 注册与 as_of 可见性

不联网、不 mock：上游 DataFrame 使用真实列名与真实 schema 形状的测试记录；
仓储与读取走容器内真实 MongoDB（独立测试库），测试前后清理测试数据。
"""

import logging
from datetime import date

import pandas as pd
import pytest

from app.data.core.as_of import is_record_visible, mongo_as_of_filter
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
from app.data.sources.cn.akshare.adapter import AKShareCNAdapter
from app.data.sources.cn.akshare.api.dividend import _resolve_semi_annual_periods
from app.data.sources.cn.akshare.api.shareholder import _to_gdfx_symbol
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.index_definitions import get_unique_key
from app.data.storage.mongo.repositories.announcements_repo import AnnouncementsRepo
from app.data.storage.mongo.repositories.dividend_repo import DividendRepo
from app.data.storage.mongo.repositories.research_reports_repo import ResearchReportsRepo
from app.data.storage.mongo.repositories.shareholder_repo import ShareholderRepo

pytestmark = pytest.mark.requires_db

ADAPTER_LOGGER = "app.data.sources.cn.akshare.adapter"
DOMAINS = ["dividend", "shareholder", "research_reports", "announcements"]
TEST_SYMBOLS = ["910001", "910002", "910003", "910004"]


def _adapter() -> AKShareCNAdapter:
    return AKShareCNAdapter()


def _drop_counts(caplog) -> str:
    return " | ".join(r.getMessage() for r in caplog.records)


@pytest.fixture
async def clean_domains(isolated_mongo_db):
    """使用每例独立的真实库，并按业务唯一键校验各域的幂等写入。"""
    for domain in DOMAINS:
        coll = isolated_mongo_db[get_collection_name(domain, "CN")]
        await coll.create_index([(key, 1) for key in get_unique_key(domain)], unique=True)
    return isolated_mongo_db


# ============================================================
# 分红送配 adapter
# ============================================================


class TestDividendAdapter:
    def test_em_frame_mapping_and_per_ten_conversion(self):
        df = pd.DataFrame([{
            "代码": "910001",
            "名称": "测试银行",
            "送转股份-送转总比例": 5.0,
            "送转股份-送转比例": 3.0,
            "送转股份-转股比例": 2.0,
            "现金分红-现金分红比例": 2.5,
            "现金分红-股息率": 1.2,
            "预案公告日": date(2026, 1, 10),
            "股权登记日": date(2026, 1, 20),
            "除权除息日": date(2026, 1, 21),
            "方案进度": "实施分配",
            "report_period": "2025-12-31",
        }])
        rows = _adapter().adapt_dividend(df)
        assert len(rows) == 1
        r = rows[0]
        assert r.symbol == "910001" and r.market == "CN" and r.data_source == "akshare"
        assert r.report_period == "2025-12-31"
        assert r.cash_dividend == pytest.approx(0.25)     # 每 10 股派 2.5 元
        assert r.bonus_ratio == pytest.approx(0.3)        # 每 10 股送 3 股
        assert r.transfer_ratio == pytest.approx(0.2)     # 每 10 股转 2 股
        assert r.plan_text == "每10股送3股转2股派2.5元(含税)"
        assert r.announce_date == "2026-01-10"
        assert r.record_date == "2026-01-20"
        assert r.ex_date == "2026-01-21"
        assert r.progress == "实施分配"
        assert r.plan_id and len(r.plan_id) == 16

    def test_zero_values_preserved(self):
        df = pd.DataFrame([{
            "代码": "910001",
            "送转股份-送转比例": 0.0,
            "送转股份-转股比例": 0.0,
            "现金分红-现金分红比例": 0.0,
            "预案公告日": date(2026, 1, 10),
            "report_period": "2025-12-31",
        }])
        r = _adapter().adapt_dividend(df)[0]
        assert r.cash_dividend == 0.0
        assert r.bonus_ratio == 0.0
        assert r.transfer_ratio == 0.0
        doc = r.to_db_doc()
        assert doc["cash_dividend"] == 0.0 and doc["bonus_ratio"] == 0.0
        assert doc["transfer_ratio"] == 0.0

    def test_missing_keys_dropped(self, caplog):
        df = pd.DataFrame([
            {"代码": "910001", "report_period": "2025-12-31",
             "现金分红-现金分红比例": 1.0, "预案公告日": date(2026, 1, 10)},
            {"report_period": "2025-12-31", "现金分红-现金分红比例": 1.0},
            {"代码": "910002", "现金分红-现金分红比例": 1.0},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            rows = _adapter().adapt_dividend(df)
        assert len(rows) == 1
        msg = _drop_counts(caplog)
        assert "dividend" in msg and "2/3" in msg
        assert "symbol=1" in msg and "report_period=1" in msg

    def test_plan_id_deterministic_and_exdate_optional(self):
        base = {
            "代码": "910001", "report_period": "2025-06-30",
            "现金分红-现金分红比例": 1.0, "预案公告日": date(2025, 8, 10),
        }
        no_ex = pd.DataFrame([dict(base)])
        rows1 = _adapter().adapt_dividend(no_ex)
        rows2 = _adapter().adapt_dividend(pd.DataFrame([dict(base)]))
        assert len(rows1) == 1 and rows1[0].ex_date is None
        assert rows1[0].plan_id == rows2[0].plan_id
        later = _adapter().adapt_dividend(pd.DataFrame([{
            **base, "除权除息日": date(2025, 9, 20),
        }]))[0]
        assert later.plan_id != rows1[0].plan_id
        assert later.ex_date == "2025-09-20"

    def test_empty_dataframe_and_none(self):
        assert _adapter().adapt_dividend(pd.DataFrame()) == []
        assert _adapter().adapt_dividend(None) == []

    def test_semi_annual_period_resolution(self):
        assert _resolve_semi_annual_periods(report_period="2025-06-30") == ["20250630"]
        periods = _resolve_semi_annual_periods(
            start_date="2024-01-01", end_date="2025-12-31", max_periods=4
        )
        assert periods == ["20251231", "20250630", "20241231", "20240630"]


# ============================================================
# 股东股本 adapter
# ============================================================


class TestShareholderAdapter:
    def test_top10_holder_mapping_and_units(self):
        df = pd.DataFrame([{
            "symbol": "910001",
            "holder_type": "top10_holder",
            "report_period": "2025-09-30",
            "announce_date": "2025-10-25",
            "名次": 1,
            "股东名称": "测试控股有限公司",
            "股份类型": "A股",
            "持股数": 1000000,
            "占总股本持股比例": 5.5,
            "增减": "1.5万",
            "变动比率": 1.2,
        }])
        rows = _adapter().adapt_shareholder(df)
        assert len(rows) == 1
        r = rows[0]
        assert r.symbol == "910001" and r.holder_type == "top10_holder"
        assert r.report_period == "2025-09-30"
        assert r.holder_name == "测试控股有限公司"
        assert r.hold_amount == 1000000.0
        assert r.hold_ratio == 5.5
        assert r.change_amount == 15000.0
        assert r.change_ratio == 1.2
        assert r.holder_count is None
        assert r.announce_date == "2025-10-25"

    def test_float_holder_type_inferred_from_columns(self):
        df = pd.DataFrame([{
            "代码": "910001",
            "报告期": "2025-09-30",
            "股东名称": "流通股东甲",
            "持股数": 500000,
            "占总流通股本持股比例": 3.25,
            "增减": "新进",
            "变动比率": 0.0,
        }])
        r = _adapter().adapt_shareholder(df)[0]
        assert r.holder_type == "top10_float_holder"
        assert r.hold_ratio == 3.25
        assert r.change_amount is None
        assert r.change_ratio == 0.0
        assert r.announce_date is None
        assert not is_record_visible("shareholder", r.to_db_doc(), "2025-10-01")

    def test_zero_values_and_unchanged_preserved(self):
        df = pd.DataFrame([
            {"symbol": "910001", "holder_type": "top10_holder",
             "report_period": "2025-09-30", "股东名称": "零值股东",
             "持股数": 0, "占总股本持股比例": 0.0,
             "增减": "不变", "变动比率": 0.0},
            {"symbol": "910001", "report_period": "2025-09-30",
             "股东户数统计截止日": date(2025, 9, 30),
             "股东户数-本次": 0, "股东户数公告日期": date(2025, 10, 25)},
        ])
        rows = _adapter().adapt_shareholder(df)
        assert len(rows) == 2
        top = rows[0]
        assert top.hold_amount == 0.0 and top.hold_ratio == 0.0
        assert top.change_amount == 0.0 and top.change_ratio == 0.0
        assert top.to_db_doc()["hold_amount"] == 0.0
        cnt = rows[1]
        assert cnt.holder_type == "holder_count"
        assert cnt.holder_name == "__count__"
        assert cnt.holder_count == 0
        assert cnt.report_period == "2025-09-30"
        assert cnt.announce_date == "2025-10-25"

    def test_holder_count_injection(self):
        df = pd.DataFrame([{
            "代码": "910001",
            "股东户数统计截止日": date(2025, 6, 30),
            "股东户数-本次": 12345,
            "股东户数-公告日期": date(2025, 8, 20),
            "股东户数公告日期": date(2025, 8, 20),
        }])
        r = _adapter().adapt_shareholder(df)[0]
        assert r.holder_type == "holder_count"
        assert r.holder_name == "__count__"
        assert r.holder_count == 12345
        assert r.announce_date == "2025-08-20"

    def test_missing_keys_dropped(self, caplog):
        df = pd.DataFrame([
            {"symbol": "910001", "holder_type": "top10_holder",
             "report_period": "2025-09-30", "股东名称": "股东甲", "持股数": 1},
            {"holder_type": "top10_holder", "report_period": "2025-09-30",
             "股东名称": "缺代码", "持股数": 1},
            {"symbol": "910002", "holder_type": "top10_holder",
             "股东名称": "缺报告期", "持股数": 1},
            {"symbol": "910003", "holder_type": "top10_holder",
             "report_period": "2025-09-30", "持股数": 1},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            rows = _adapter().adapt_shareholder(df)
        assert len(rows) == 1
        msg = _drop_counts(caplog)
        assert "shareholder" in msg and "3/4" in msg
        assert "symbol=1" in msg and "report_period=1" in msg and "holder_name=1" in msg

    def test_empty_dataframe_and_none(self):
        assert _adapter().adapt_shareholder(pd.DataFrame()) == []
        assert _adapter().adapt_shareholder(None) == []

    def test_gdfx_symbol_conversion(self):
        assert _to_gdfx_symbol("600000") == "SH600000"
        assert _to_gdfx_symbol("000001") == "SZ000001"
        assert _to_gdfx_symbol("430047") == "BJ430047"
        assert _to_gdfx_symbol("sh600519") == "SH600519"


# ============================================================
# 研报评级 adapter
# ============================================================


class TestResearchReportsAdapter:
    def _frame(self, **overrides):
        row = {
            "序号": 1,
            "股票代码": "910001",
            "股票简称": "测试股份",
            "报告名称": "2026年深度研究报告",
            "东财评级": "买入",
            "机构": "测试证券",
            "近一月个股研报数": 3,
            "2026-盈利预测-收益": 1.2,
            "行业": "银行",
            "日期": date(2026, 1, 15),
            "报告PDF链接": "https://pdf.dfcfw.com/pdf/H3_ABC123_1.pdf",
            "目标价": 12.5,
            "作者": "张三",
            "摘要": "盈利改善，维持买入评级",
        }
        row.update(overrides)
        return pd.DataFrame([row])

    def test_em_frame_mapping_and_report_id(self):
        rows = _adapter().adapt_research_reports(self._frame())
        assert len(rows) == 1
        r = rows[0]
        assert r.symbol == "910001"
        assert r.title == "2026年深度研究报告"
        assert r.institution == "测试证券"
        assert r.rating == "买入"
        assert r.target_price == 12.5
        assert r.publish_date == "2026-01-15"
        assert r.author == "张三"
        assert r.summary == "盈利改善，维持买入评级"
        assert r.url == "https://pdf.dfcfw.com/pdf/H3_ABC123_1.pdf"
        assert r.report_id and len(r.report_id) == 24
        r2 = _adapter().adapt_research_reports(self._frame())[0]
        assert r2.report_id == r.report_id
        r3 = _adapter().adapt_research_reports(self._frame(报告名称="另一篇研报"))[0]
        assert r3.report_id != r.report_id

    def test_zero_target_price_preserved(self):
        r = _adapter().adapt_research_reports(self._frame(目标价=0.0))[0]
        assert r.target_price == 0.0
        assert r.to_db_doc()["target_price"] == 0.0

    def test_missing_keys_dropped(self, caplog):
        df = pd.DataFrame([
            {"股票代码": "910001", "报告名称": "有效报告", "日期": date(2026, 1, 15)},
            {"报告名称": "缺代码", "日期": date(2026, 1, 15)},
            {"股票代码": "910002", "日期": date(2026, 1, 15)},
            {"股票代码": "910003", "报告名称": "缺日期"},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            rows = _adapter().adapt_research_reports(df)
        assert len(rows) == 1
        msg = _drop_counts(caplog)
        assert "research_reports" in msg and "3/4" in msg
        assert "symbol=1" in msg and "title=1" in msg and "publish_date=1" in msg

    def test_empty_dataframe_and_none(self):
        assert _adapter().adapt_research_reports(pd.DataFrame()) == []
        assert _adapter().adapt_research_reports(None) == []


# ============================================================
# 公告元数据 adapter
# ============================================================


class TestAnnouncementsAdapter:
    def test_notice_report_frame_mapping(self):
        df = pd.DataFrame([{
            "代码": "910001",
            "名称": "测试股份",
            "公告标题": "关于2025年度利润分配的公告",
            "公告类型": "重大事项",
            "公告日期": date(2026, 1, 15),
            "网址": "https://data.eastmoney.com/notices/detail/910001/AN20260115001.html",
        }])
        rows = _adapter().adapt_announcements(df)
        assert len(rows) == 1
        r = rows[0]
        assert r.symbol == "910001"
        assert r.title == "关于2025年度利润分配的公告"
        assert r.announce_date == "2026-01-15"
        assert r.announce_type == "重大事项"
        assert r.url.endswith("AN20260115001.html")
        assert r.announcement_id == "AN20260115001"
        assert r.summary is None

    def test_em_notice_channel_frame_mapping(self):
        df = pd.DataFrame([{
            "symbol": "910002",
            "title": "关于股东大会决议的公告",
            "content": "正文",
            "summary": "决议摘要",
            "url": "https://data.eastmoney.com/notices/detail/910002/AN20260116002.html",
            "source": "东方财富公告",
            "publish_time": "2026-01-16 00:00:00",
            "data_source": "em_notice",
            "type": "announcement",
        }])
        r = _adapter().adapt_announcements(df)[0]
        assert r.symbol == "910002"
        assert r.announce_date == "2026-01-16"
        assert r.announce_type == "announcement"
        assert r.summary == "决议摘要"
        assert r.announcement_id == "AN20260116002"

    def test_deterministic_id_without_url(self):
        df = pd.DataFrame([{
            "代码": "910001", "公告标题": "无链接公告",
            "公告日期": date(2026, 1, 15), "公告类型": "信息变更",
        }])
        id1 = _adapter().adapt_announcements(df)[0].announcement_id
        id2 = _adapter().adapt_announcements(df.copy())[0].announcement_id
        assert id1 == id2 and len(id1) == 24
        other = _adapter().adapt_announcements(df.assign(公告标题="另一条公告"))[0]
        assert other.announcement_id != id1

    def test_missing_keys_dropped(self, caplog):
        df = pd.DataFrame([
            {"代码": "910001", "公告标题": "有效公告", "公告日期": date(2026, 1, 15)},
            {"公告标题": "缺代码", "公告日期": date(2026, 1, 15)},
            {"代码": "910002", "公告日期": date(2026, 1, 15)},
            {"代码": "910003", "公告标题": "缺日期"},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            rows = _adapter().adapt_announcements(df)
        assert len(rows) == 1
        msg = _drop_counts(caplog)
        assert "announcements" in msg and "3/4" in msg
        assert "symbol=1" in msg and "title=1" in msg and "announce_date=1" in msg

    def test_empty_dataframe_and_none(self):
        assert _adapter().adapt_announcements(pd.DataFrame()) == []
        assert _adapter().adapt_announcements(None) == []


# ============================================================
# 静态注册与 as_of 可见性
# ============================================================


class TestNewDomainsStaticRegistration:
    @pytest.mark.parametrize("announcement", [None, "", "2025-02-29", "2025-09-30junk", "2025-10-02"])
    def test_shareholder_refresh_requires_disclosure(self, announcement):
        unknown = {"report_period": "2025-09-30", "announce_date": announcement}
        published = {"report_period": "2025-09-30", "announce_date": "2025-10-01"}
        assert not is_record_visible("shareholder", unknown, "2025-10-01")
        assert is_record_visible("shareholder", published, "2025-10-01")
        assert filter_records_for_as_of("shareholder", [unknown, published], "2025-10-01") == ([published], 1)
        assert filter_records_for_as_of("shareholder", [unknown, published], None) == ([unknown, published], 0)

    def test_domain_collection_unique_key_and_registries(self):
        expected_collections = {
            "dividend": "stock_dividend",
            "shareholder": "stock_shareholder",
            "research_reports": "stock_research_reports",
            "announcements": "stock_announcements",
        }
        expected_keys = {
            "dividend": ["symbol", "report_period", "plan_id"],
            "shareholder": [
                "symbol", "report_period", "holder_type", "holder_name",
            ],
            "research_reports": ["symbol", "report_id"],
            "announcements": ["symbol", "announcement_id"],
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
        assert is_record_visible(
            "announcements", {"announce_date": "2026-01-15"}, "2026-01-15"
        )
        assert not is_record_visible(
            "announcements", {"announce_date": "2026-01-16"}, "2026-01-15"
        )
        assert is_record_visible(
            "research_reports", {"publish_date": "2026-01-15"}, "2026-01-15"
        )
        assert not is_record_visible(
            "research_reports", {"publish_date": "2026-01-16"}, "2026-01-15"
        )
        assert is_record_visible(
            "dividend", {"announce_date": "2026-01-10"}, "2026-01-15"
        )
        assert not is_record_visible(
            "dividend", {"announce_date": "2026-01-20"}, "2026-01-15"
        )
        # 缺公告日时按兜底日期 ex_date 判定
        assert is_record_visible(
            "dividend", {"ex_date": "2026-01-10"}, "2026-01-15"
        )
        assert not is_record_visible(
            "dividend", {"ex_date": "2026-01-20"}, "2026-01-15"
        )
        assert not is_record_visible(
            "shareholder", {"report_period": "2025-09-30"}, "2026-01-15"
        )
        assert not is_record_visible(
            "shareholder", {"report_period": "2026-03-31"}, "2026-01-15"
        )

        kept, dropped = filter_records_for_as_of(
            "announcements",
            [
                {"announce_date": "2026-01-10"},
                {"announce_date": "2026-02-01"},
                {},
            ],
            "2026-01-15",
        )
        assert kept == [{"announce_date": "2026-01-10"}]
        assert dropped == 2


# ============================================================
# 真实 Mongo — 仓储 upsert / 唯一键覆盖 / as_of 读取
# ============================================================


def _div_doc(symbol="910001", report_period="2025-12-31", plan_id="plan-a", **kw):
    doc = {
        "symbol": symbol,
        "market": "CN",
        "data_source": "test",
        "report_period": report_period,
        "plan_id": plan_id,
        "plan_text": "每10股派1元(含税)",
        "cash_dividend": 0.1,
        "announce_date": "2026-01-10",
        "ex_date": "2026-01-15",
    }
    doc.update(kw)
    return doc


def _sh_doc(
    symbol="910001", report_period="2025-09-30", holder_type="top10_holder",
    holder_name="股东甲", **kw,
):
    doc = {
        "symbol": symbol,
        "market": "CN",
        "data_source": "test",
        "holder_type": holder_type,
        "report_period": report_period,
        "holder_name": holder_name,
        "hold_amount": 1000000.0,
        "hold_ratio": 5.5,
        "announce_date": "2025-10-25",
    }
    doc.update(kw)
    return doc


def _rr_doc(
    symbol="910001", report_id="r1", publish_date="2026-01-10", **kw,
):
    doc = {
        "symbol": symbol,
        "market": "CN",
        "data_source": "test",
        "report_id": report_id,
        "title": f"研报-{report_id}",
        "institution": "测试证券",
        "rating": "买入",
        "publish_date": publish_date,
    }
    doc.update(kw)
    return doc


def _ann_doc(
    symbol="910001", announcement_id="a1", announce_date="2026-01-10", **kw,
):
    doc = {
        "symbol": symbol,
        "market": "CN",
        "data_source": "test",
        "announcement_id": announcement_id,
        "title": f"公告-{announcement_id}",
        "announce_date": announce_date,
        "announce_type": "重大事项",
    }
    doc.update(kw)
    return doc


class TestNewDomainsRealMongo:
    async def test_repos_skip_records_missing_unique_key_fields(self, clean_domains):
        assert await DividendRepo().upsert_many([
            {"symbol": "910004", "report_period": "2025-12-31", "data_source": "t"},
        ], "CN") == 0
        assert await ShareholderRepo().upsert_many([
            {"symbol": "910004", "report_period": "2025-09-30",
             "holder_type": "top10_holder", "data_source": "t"},
        ], "CN") == 0
        assert await ResearchReportsRepo().upsert_many([
            {"symbol": "910004", "publish_date": "2026-01-10", "data_source": "t"},
        ], "CN") == 0
        assert await AnnouncementsRepo().upsert_many([
            {"symbol": "910004", "announce_date": "2026-01-10", "data_source": "t"},
        ], "CN") == 0

    async def test_dividend_repo_upsert_as_of_and_latest(self, clean_domains):
        repo = DividendRepo()
        n1 = await repo.upsert_many([
            _div_doc("910001", "2025-12-31", "plan-a",
                     announce_date="2026-01-10", cash_dividend=0.1),
            _div_doc("910001", "2025-12-31", "plan-b",
                     announce_date="2026-02-01", cash_dividend=0.2),
            _div_doc("910002", "2025-12-31", "plan-c",
                     announce_date="2026-01-12", cash_dividend=0.3),
        ], "CN")
        assert n1 == 3
        n2 = await repo.upsert_many([
            _div_doc("910001", "2025-12-31", "plan-a",
                     announce_date="2026-01-10", cash_dividend=0.15,
                     data_source="akshare"),
        ], "CN")
        assert n2 == 1
        coll = clean_domains[get_collection_name("dividend", "CN")]
        assert await coll.count_documents({"symbol": {"$in": TEST_SYMBOLS}}) == 3
        doc = await coll.find_one(
            {"symbol": "910001", "report_period": "2025-12-31", "plan_id": "plan-a"}
        )
        assert doc["cash_dividend"] == 0.15
        assert doc["data_source"] == "akshare"

        direct = await repo.get_by_symbol("910001", "CN", as_of="2026-01-20")
        assert [d["plan_id"] for d in direct] == ["plan-a"]

        di = DataInterface()
        env = await di.read("CN", "dividend", symbol="910001", as_of="2026-01-20")
        assert {d["plan_id"] for d in env["data"]} == {"plan-a"}
        assert env["data_cutoff"] == "2026-01-10"
        env2 = await di.read("CN", "dividend", symbol="910001", as_of="2026-02-01")
        assert {d["plan_id"] for d in env2["data"]} == {"plan-a", "plan-b"}
        assert env2["data_cutoff"] == "2026-02-01"
        latest = await di.read_latest("CN", "dividend", "910001")
        assert latest["plan_id"] == "plan-b"

    @pytest.mark.parametrize("symbol", ["910001", None], ids=["single", "market"])
    async def test_shareholder_only_published_rows_before_limit(self, clean_domains, symbol):
        """报告期独立于公告日。不可见的前排行不能挤掉已披露的行。"""
        coll = clean_domains[get_collection_name("shareholder", "CN")]
        missing = _sh_doc(holder_name="a")
        missing.pop("announce_date")
        rows = [
            missing,
            _sh_doc(holder_name="b", announce_date=None),
            _sh_doc(holder_name="c", announce_date=""),
            _sh_doc(holder_name="d", announce_date="2025-02-29"),
            _sh_doc(holder_name="e", announce_date="2025-09-30junk"),
            _sh_doc(holder_name="f", announce_date="2025-10-02"),
            _sh_doc(holder_name="g", announce_date="2025-10-01"),
            _sh_doc(holder_name="h", report_period="2025-06-30", announce_date="2025-08-20"),
        ]
        await coll.insert_many(rows)
        di = DataInterface()
        current = await di.read("CN", "shareholder", symbol=symbol)
        assert [d["holder_name"] for d in current["data"]] == list("abcdefgh")
        historical = await di.read(
            "CN", "shareholder", symbol=symbol, as_of="2025-10-01", filters={"limit": 1},
        )
        assert [d["holder_name"] for d in historical["data"]] == ["g"]
        assert "_id" not in historical["data"][0]
        assert historical["data_cutoff"] == "2025-10-01"
        previous = await di.read("CN", "shareholder", symbol=symbol, as_of="2025-09-30")
        assert [d["holder_name"] for d in previous["data"]] == ["h"]
        quarter = await di.read(
            "CN", "shareholder", symbol=symbol, as_of="2025-10-02",
            start_date="2025-09-30", end_date="2025-09-30",
        )
        assert [d["holder_name"] for d in quarter["data"]] == ["f", "g"]
        query = mongo_as_of_filter("shareholder", "2025-10-01")
        assert sorted(await coll.distinct("holder_name", query)) == ["g", "h"]
        assert await coll.count_documents({}) == len(rows)

    async def test_shareholder_latest_filters_before_projection(self, clean_domains):
        await ShareholderRepo().upsert_many([
            _sh_doc(holder_name="later", announce_date="2025-10-25"),
            _sh_doc(holder_name="known", report_period="2025-06-30", announce_date="2025-08-20"),
        ], "CN")
        di = DataInterface()
        assert (await di.read_latest("CN", "shareholder", "910001"))["holder_name"] == "later"
        visible = await di.read_latest(
            "CN", "shareholder", "910001", projection={"holder_name": 1}, as_of_date="2025-10-01",
        )
        assert visible == {"holder_name": "known"}
        assert await di.read_latest("CN", "shareholder", "910001", as_of_date="2025-08-19") is None

    async def test_shareholder_repo_upsert_and_as_of(self, clean_domains):
        repo = ShareholderRepo()
        n1 = await repo.upsert_many([
            _sh_doc("910001", "2025-09-30", "top10_holder", "股东甲",
                    announce_date="2025-10-25", hold_amount=100.0),
            _sh_doc("910001", "2025-09-30", "top10_holder", "股东乙",
                    announce_date="2025-10-25", hold_amount=50.0),
            _sh_doc("910001", "2025-09-30", "holder_count", "__count__",
                    announce_date="2025-10-25", holder_count=1234),
            _sh_doc("910001", "2025-06-30", "top10_holder", "股东丙",
                    announce_date="2025-08-20", hold_amount=30.0),
        ], "CN")
        assert n1 == 4
        n2 = await repo.upsert_many([
            _sh_doc("910001", "2025-09-30", "top10_holder", "股东甲",
                    announce_date="2025-10-25", hold_amount=120.0,
                    data_source="akshare"),
        ], "CN")
        assert n2 == 1
        coll = clean_domains[get_collection_name("shareholder", "CN")]
        assert await coll.count_documents({"symbol": {"$in": TEST_SYMBOLS}}) == 4
        doc = await coll.find_one({
            "symbol": "910001", "report_period": "2025-09-30",
            "holder_type": "top10_holder", "holder_name": "股东甲",
        })
        assert doc["hold_amount"] == 120.0

        direct = await repo.get_by_symbol(
            "910001", "CN", holder_type="top10_holder", as_of="2025-10-25"
        )
        assert {d["holder_name"] for d in direct} == {"股东甲", "股东乙", "股东丙"}

        di = DataInterface()
        env = await di.read(
            "CN", "shareholder", symbol="910001", as_of="2025-10-01"
        )
        assert {d["report_period"] for d in env["data"]} == {"2025-06-30"}
        assert env["data_cutoff"] == "2025-08-20"
        env2 = await di.read(
            "CN", "shareholder", symbol="910001",
            filters={"holder_type": "top10_holder"}, as_of="2025-10-25",
        )
        assert len(env2["data"]) == 3
        assert all(d["holder_type"] == "top10_holder" for d in env2["data"])

    async def test_research_reports_repo_upsert_and_as_of(self, clean_domains):
        repo = ResearchReportsRepo()
        n1 = await repo.upsert_many([
            _rr_doc("910001", "r1", "2026-01-10"),
            _rr_doc("910001", "r2", "2026-02-05"),
            _rr_doc("910002", "r3", "2026-01-12"),
        ], "CN")
        assert n1 == 3
        n2 = await repo.upsert_many([
            _rr_doc("910001", "r1", "2026-01-10", rating="增持",
                    data_source="akshare"),
        ], "CN")
        assert n2 == 1
        coll = clean_domains[get_collection_name("research_reports", "CN")]
        assert await coll.count_documents({"symbol": {"$in": TEST_SYMBOLS}}) == 3
        doc = await coll.find_one({"symbol": "910001", "report_id": "r1"})
        assert doc["rating"] == "增持" and doc["data_source"] == "akshare"

        di = DataInterface()
        env = await di.read(
            "CN", "research_reports", symbol="910001", as_of="2026-01-20"
        )
        assert [d["report_id"] for d in env["data"]] == ["r1"]
        assert env["data_cutoff"] == "2026-01-10"
        env2 = await di.read(
            "CN", "research_reports", symbol="910001",
            start_date="2026-01-01", end_date="2026-01-31",
            as_of="2026-02-28",
        )
        assert [d["report_id"] for d in env2["data"]] == ["r1"]
        env3 = await di.read(
            "CN", "research_reports", symbol="910001", as_of="2026-02-05"
        )
        assert {d["report_id"] for d in env3["data"]} == {"r1", "r2"}
        assert env3["data_cutoff"] == "2026-02-05"
        latest = await di.read_latest("CN", "research_reports", "910001")
        assert latest["report_id"] == "r2"

    async def test_announcements_repo_upsert_as_of_and_latest(self, clean_domains):
        repo = AnnouncementsRepo()
        n1 = await repo.upsert_many([
            _ann_doc("910001", "a1", "2026-01-10"),
            _ann_doc("910001", "a2", "2026-02-05"),
            _ann_doc("910002", "a3", "2026-01-12"),
        ], "CN")
        assert n1 == 3
        n2 = await repo.upsert_many([
            _ann_doc("910001", "a1", "2026-01-10", title="更正后的标题",
                     data_source="akshare"),
        ], "CN")
        assert n2 == 1
        coll = clean_domains[get_collection_name("announcements", "CN")]
        assert await coll.count_documents({"symbol": {"$in": TEST_SYMBOLS}}) == 3
        doc = await coll.find_one({"symbol": "910001", "announcement_id": "a1"})
        assert doc["title"] == "更正后的标题"
        assert doc["data_source"] == "akshare"

        direct = await repo.get_by_symbol("910001", "CN", as_of="2026-01-20")
        assert [d["announcement_id"] for d in direct] == ["a1"]

        di = DataInterface()
        env = await di.read(
            "CN", "announcements", symbol="910001", as_of="2026-01-20"
        )
        assert [d["announcement_id"] for d in env["data"]] == ["a1"]
        assert env["data_cutoff"] == "2026-01-10"
        env2 = await di.read(
            "CN", "announcements", symbol="910001", as_of="2026-02-05"
        )
        assert {d["announcement_id"] for d in env2["data"]} == {"a1", "a2"}
        assert env2["data_cutoff"] == "2026-02-05"
        latest = await di.read_latest("CN", "announcements", "910001")
        assert latest["announcement_id"] == "a2"
