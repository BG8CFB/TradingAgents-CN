"""板块行情数据域测试 — 适配器口径、单位换算、0 值保真与真实 Mongo 读写。

不联网：上游 DataFrame 使用真实列名与真实 schema 形状的测试记录；
仓储与 as_of 读取走容器内真实 MongoDB（独立测试库），测试前后清理。
"""

import logging

import pandas as pd
import pytest

from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.sector_quotes_repo import SectorQuotesRepo
from app.data.sources.cn.akshare.adapter import AKShareCNAdapter
from app.data.sources.cn.akshare.api.sector_quotes import (
    _em_rows_to_frame,
    _prepare_akshare_frame,
    fetch_sector_quotes,
)
from app.data.sources.base.error_codes import DataErrorCode
from app.data.sources.base.exceptions import DataSourceError

pytestmark = pytest.mark.requires_db

ADAPTER_LOGGER = "app.data.sources.cn.akshare.adapter"
SECTOR_CODES = ["BKTEST01", "BKTEST02", "BKTEST03", "BKTEST04"]


def _adapter() -> AKShareCNAdapter:
    return AKShareCNAdapter()


@pytest.fixture(autouse=True)
async def _cleanup(real_mongo_db):
    yield
    await real_mongo_db[get_collection_name("sector_quotes", "CN")].delete_many(
        {"sector_code": {"$in": SECTOR_CODES}}
    )


def _row(sector_code="BKTEST01", trade_date="2026-01-15", **kwargs):
    doc = {
        "symbol": sector_code,
        "market": "CN",
        "data_source": "test",
        "sector_code": sector_code,
        "sector_name": "测试板块",
        "sector_type": "industry",
        "trade_date": trade_date,
        "pct_chg": 1.0,
        "latest_price": 1000.0,
        "amount": 1e8,
    }
    doc.update(kwargs)
    return doc


class TestSectorQuotesAdapter:
    def test_akshare_frame_field_mapping(self):
        df = pd.DataFrame([{
            "排名": 1, "板块名称": "银行", "板块代码": "BK0475",
            "最新价": 1234.5, "涨跌额": 20.0, "涨跌幅": 2.35,
            "总市值": 5e12, "换手率": 0.8, "成交额": 123456789.0,
            "上涨家数": 30, "下跌家数": 5,
            "领涨股票": "平安银行", "领涨股票-涨跌幅": 6.2,
            "sector_type": "industry", "trade_date": "2026-12-17",
        }])
        rows = _adapter().adapt_sector_quotes(df)
        assert len(rows) == 1
        r = rows[0]
        assert r.symbol == "BK0475" and r.sector_code == "BK0475"
        assert r.sector_name == "银行"
        assert r.sector_type == "industry"
        assert r.trade_date == "2026-12-17"
        assert r.pct_chg == 2.35
        assert r.latest_price == 1234.5
        assert r.amount == 123456789.0
        assert r.turnover_rate == 0.8
        assert r.up_count == 30 and r.down_count == 5
        assert r.leading_stock == "平安银行"
        assert r.leading_pct_chg == 6.2
        assert r.market == "CN" and r.data_source == "akshare"

    def test_zero_values_preserved(self):
        df = pd.DataFrame([{
            "板块代码": "BKTEST01", "板块名称": "零值板块",
            "最新价": 0.0, "涨跌幅": 0.0, "换手率": 0.0, "成交额": 0.0,
            "上涨家数": 0, "下跌家数": 0, "领涨股票": "某股",
            "领涨股票-涨跌幅": 0.0, "sector_type": "concept",
            "trade_date": "2026-12-17", "amount": 0.0,
            "pct_chg": 0.0, "latest_price": 0.0, "turnover_rate": 0.0,
        }])
        r = _adapter().adapt_sector_quotes(df)[0]
        assert r.latest_price == 0.0
        assert r.pct_chg == 0.0
        assert r.turnover_rate == 0.0
        assert r.amount == 0.0
        assert r.up_count == 0 and r.down_count == 0
        assert r.leading_pct_chg == 0.0
        # to_db_doc 过滤 None/NaN，但不丢 0 值
        doc = r.to_db_doc()
        assert doc["amount"] == 0.0 and doc["pct_chg"] == 0.0

    def test_amount_unit_wan_yuan_converted_to_yuan(self):
        df = pd.DataFrame([{
            "板块代码": "BKTEST02", "板块名称": "单位板块",
            "成交额": 12.5, "_amount_unit": "万元",
            "sector_type": "industry", "trade_date": "2026-12-17",
        }])
        r = _adapter().adapt_sector_quotes(df)[0]
        assert r.amount == 125000.0

    def test_em_direct_rows_mapping_and_unit(self):
        rows = [{
            "f12": "BK0818", "f14": "概念领涨", "f2": 1000.0, "f3": -1.5,
            "f6": 123456789.0, "f8": 2.1, "f104": 10, "f105": 20,
            "f128": "某概念股", "f136": 9.9,
        }]
        df = _prepare_akshare_frame(
            _em_rows_to_frame(rows, "concept"), "concept", "2026-12-17"
        )
        r = _adapter().adapt_sector_quotes(df)[0]
        assert r.sector_code == "BK0818"
        assert r.sector_name == "概念领涨"
        assert r.sector_type == "concept"
        assert r.trade_date == "2026-12-17"
        assert r.amount == 123456789.0  # 东财 f6 已是元
        assert r.latest_price == 1000.0
        assert r.pct_chg == -1.5
        assert r.up_count == 10 and r.down_count == 20
        assert r.leading_stock == "某概念股"
        assert r.leading_pct_chg == 9.9

    def test_prepare_akshare_frame_injects_type_and_date(self):
        raw = pd.DataFrame([{
            "板块代码": "BK0475", "板块名称": "银行", "涨跌幅": 1.0,
        }])
        df = _prepare_akshare_frame(raw, "industry", "2026-12-17")
        assert list(df["sector_type"]) == ["industry"]
        assert list(df["trade_date"]) == ["2026-12-17"]
        # 原框未被就地修改
        assert "trade_date" not in raw.columns

    def test_empty_dataframe_returns_empty(self):
        assert _adapter().adapt_sector_quotes(pd.DataFrame()) == []
        assert _adapter().adapt_sector_quotes(None) == []

    def test_missing_keys_dropped(self, caplog):
        df = pd.DataFrame([
            {"板块代码": "BK0475", "板块名称": "银行",
             "sector_type": "industry", "trade_date": "2026-12-17"},
            {"板块名称": "缺代码", "trade_date": "2026-12-17"},
            {"板块代码": "BK0476", "板块名称": "缺日期"},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            rows = _adapter().adapt_sector_quotes(df)
        assert len(rows) == 1
        assert rows[0].sector_code == "BK0475"
        msg = " | ".join(r.getMessage() for r in caplog.records)
        assert "sector_quotes" in msg and "2/3" in msg
        assert "sector_code=1" in msg and "trade_date=1" in msg

    @pytest.mark.asyncio
    async def test_fetch_sector_quotes_rejects_historical_end_date(self):
        with pytest.raises(DataSourceError) as exc_info:
            await fetch_sector_quotes(end_date="2020-01-01")
        assert exc_info.value.code == DataErrorCode.NOT_SUPPORTED


class TestSectorQuotesStaticRegistration:
    def test_domain_collection_and_unique_key(self):
        from app.data.core.domain import DataDomain, MARKET_DATA_DOMAINS
        from app.data.storage.mongo.index_definitions import get_unique_key

        assert DataDomain("sector_quotes") is DataDomain.SECTOR_QUOTES
        assert DataDomain.SECTOR_QUOTES in MARKET_DATA_DOMAINS
        assert get_collection_name("sector_quotes", "CN") == "sector_quotes"
        assert get_collection_name("sector_quotes", "HK") == "sector_quotes_hk"
        assert get_unique_key("sector_quotes") == ["sector_code", "trade_date"]

    def test_on_demand_refresh_supports_sector_quotes(self):
        from app.data.core.refresh_service import _SUPPORTED_ON_DEMAND_DOMAINS

        assert "sector_quotes" in _SUPPORTED_ON_DEMAND_DOMAINS


class TestSectorQuotesRepoRealMongo:
    async def test_upsert_idempotent_and_unique_key_overwrite(self, real_mongo_db):
        repo = SectorQuotesRepo()
        n1 = await repo.upsert_many([
            _row("BKTEST01", "2026-01-15", pct_chg=1.0, data_source="akshare"),
            _row("BKTEST02", "2026-01-15", pct_chg=2.0, data_source="akshare"),
        ], "CN")
        assert n1 == 2
        # 同 (sector_code, trade_date) 重写只留一份，后写覆盖
        n2 = await repo.upsert_many([
            _row("BKTEST01", "2026-01-15", pct_chg=3.5, data_source="eastmoney"),
        ], "CN")
        assert n2 == 1
        coll = real_mongo_db[get_collection_name("sector_quotes", "CN")]
        assert await coll.count_documents(
            {"sector_code": {"$in": SECTOR_CODES}, "trade_date": "2026-01-15"}
        ) == 2
        doc = await coll.find_one(
            {"sector_code": "BKTEST01", "trade_date": "2026-01-15"}
        )
        assert doc["pct_chg"] == 3.5
        assert doc["data_source"] == "eastmoney"

    async def test_upsert_skips_missing_key(self, real_mongo_db):
        repo = SectorQuotesRepo()
        n = await repo.upsert_many([
            _row("BKTEST01", "2026-01-15"),
            {"symbol": "BKTEST03", "sector_name": "缺日期", "data_source": "t"},
            {"symbol": "BKTEST04", "trade_date": "2026-01-15", "data_source": "t"},
        ], "CN")
        assert n == 1

    async def test_range_and_latest_snapshot_queries(self, real_mongo_db):
        repo = SectorQuotesRepo()
        await repo.upsert_many([
            _row("BKTEST01", "2026-01-14", sector_type="industry", pct_chg=1.0),
            _row("BKTEST02", "2026-01-15", sector_type="concept", pct_chg=4.0),
            _row("BKTEST03", "2026-01-15", sector_type="industry", pct_chg=-2.0),
            _row("BKTEST04", "2026-01-16", sector_type="industry", pct_chg=9.9),
        ], "CN")

        ranged = await repo.get_by_date_range("CN", "2026-01-14", "2026-01-15")
        assert {r["sector_code"] for r in ranged} == {"BKTEST01", "BKTEST02", "BKTEST03"}
        assert all(r["trade_date"] <= "2026-01-15" for r in ranged)

        concept = await repo.get_by_date_range(
            "CN", "2026-01-14", "2026-01-15", sector_type="concept"
        )
        assert [r["sector_code"] for r in concept] == ["BKTEST02"]

        latest = await repo.get_latest_snapshot("CN", on_or_before="2026-01-15")
        assert {r["sector_code"] for r in latest} == {"BKTEST02", "BKTEST03"}
        assert all(r["trade_date"] == "2026-01-15" for r in latest)

        none_before = await repo.get_latest_snapshot("CN", on_or_before="2026-01-01")
        assert none_before == []

    @pytest.mark.asyncio
    async def test_data_interface_read_as_of_isolation(self, real_mongo_db):
        from app.data.core.interface import DataInterface

        repo = SectorQuotesRepo()
        await repo.upsert_many([
            _row("BKTEST01", "2026-01-15", sector_name="历史板块"),
            _row("BKTEST02", "2026-01-16", sector_name="未来板块"),
        ], "CN")

        di = DataInterface()
        env = await di.read("CN", "sector_quotes", as_of="2026-01-15")
        assert env["domain"] == "sector_quotes"
        assert [d["sector_name"] for d in env["data"]] == ["历史板块"]
        assert env["data_cutoff"] == "2026-01-15"

        # end_date 晚于 as_of 被截断，不返回未来快照
        env2 = await di.read(
            "CN", "sector_quotes", start_date="2026-01-01", end_date="2026-01-31",
            as_of="2026-01-15",
        )
        assert [d["sector_name"] for d in env2["data"]] == ["历史板块"]

        env3 = await di.read(
            "CN", "sector_quotes", start_date="2026-01-15", end_date="2026-01-15"
        )
        assert [d["sector_name"] for d in env3["data"]] == ["历史板块"]
