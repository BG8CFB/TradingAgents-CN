"""数据层 as_of 历史时点读取契约测试。

覆盖 DataInterface.read(as_of=...) / Reader.get_data(as_of=...)：
- 行情域按 trade_date 截断（as_of 与 end_date > as_of 截断）
- financial_data 按 announce_date 过滤，缺失公告日的记录不得返回
- news 按 publish_time 过滤（日期/时间两种 as_of，兼容 publish_ts）
- envelope 携带 as_of 回显与 data_cutoff
- refresh 路径的 as_of 过滤与增量区间上界截断
"""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.data.core.refresh_service import DataRefreshService, filter_records_for_as_of
from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig
from app.data.storage.mongo.collections import get_collection_name

CN_SYM = "900101"
DATES = ["2026-01-05", "2026-01-06", "2026-01-07"]


async def _seed_quotes(db):
    await db[get_collection_name("daily_quotes", "CN")].insert_many([
        {"symbol": CN_SYM, "trade_date": d, "period": "daily",
         "close": 10.0 + i, "data_source": "test"}
        for i, d in enumerate(DATES)
    ])


class TestQuotesAsOf:
    async def test_as_of_truncates_future_rows(self, isolated_mongo_db, data_interface):
        await _seed_quotes(isolated_mongo_db)

        env = await data_interface.read(
            "CN", "daily_quotes", symbol=CN_SYM, as_of="2026-01-06",
        )

        assert [d["trade_date"] for d in env["data"]] == DATES[:2]
        assert env["as_of"] == "2026-01-06"
        assert env["data_cutoff"] == "2026-01-06"

    async def test_end_date_beyond_as_of_is_capped(self, isolated_mongo_db, data_interface):
        await _seed_quotes(isolated_mongo_db)

        env = await data_interface.read(
            "CN", "daily_quotes", symbol=CN_SYM,
            start_date="2026-01-01", end_date="2026-12-31",
            as_of="2026-01-06",
        )

        assert [d["trade_date"] for d in env["data"]] == DATES[:2]
        assert env["data_cutoff"] == "2026-01-06"

    async def test_end_date_before_as_of_is_respected(self, isolated_mongo_db, data_interface):
        await _seed_quotes(isolated_mongo_db)

        env = await data_interface.read(
            "CN", "daily_quotes", symbol=CN_SYM,
            start_date="2026-01-01", end_date="2026-01-05",
            as_of="2026-01-06",
        )

        assert [d["trade_date"] for d in env["data"]] == ["2026-01-05"]
        assert env["data_cutoff"] == "2026-01-05"

    async def test_envelope_without_as_of_reports_cutoff(self, isolated_mongo_db, data_interface):
        await _seed_quotes(isolated_mongo_db)

        env = await data_interface.read("CN", "daily_quotes", symbol=CN_SYM)

        assert env["as_of"] is None
        assert env["data_cutoff"] == DATES[-1]

    async def test_invalid_as_of_raises_value_error(self, isolated_mongo_db, data_interface):
        with pytest.raises(ValueError, match="as_of"):
            await data_interface.read("CN", "daily_quotes", symbol=CN_SYM, as_of="2026/01/06")


class TestFinancialAsOf:
    def _docs(self, symbol):
        return [
            {"symbol": symbol, "report_period": "2025-03-31", "statement_type": "indicator",
             "announce_date": "2025-04-20", "revenue": 100.0, "data_source": "test"},
            {"symbol": symbol, "report_period": "2025-06-30", "statement_type": "indicator",
             "announce_date": "2025-08-20", "revenue": 200.0, "data_source": "test"},
            # 基准日之后才披露 → 不可见
            {"symbol": symbol, "report_period": "2025-09-30", "statement_type": "indicator",
             "announce_date": "2026-03-01", "revenue": 300.0, "data_source": "test"},
            # 缺公告日 → 无法证明当时已披露，as_of 模式下不得返回
            {"symbol": symbol, "report_period": "2025-12-31", "statement_type": "indicator",
             "revenue": 400.0, "data_source": "test"},
            {"symbol": symbol, "report_period": "2025-02-28", "statement_type": "indicator",
             "announce_date": "", "revenue": 500.0, "data_source": "test"},
        ]

    async def test_announce_date_filter_and_missing_excluded(self, patrol_db, data_interface):
        await patrol_db[get_collection_name("financial_data", "CN")].insert_many(
            self._docs(CN_SYM)
        )

        env = await data_interface.read(
            "CN", "financial_data", symbol=CN_SYM, as_of="2026-01-15",
        )

        periods = {d["report_period"] for d in env["data"]}
        assert periods == {"2025-03-31", "2025-06-30"}
        assert env["data_cutoff"] == "2025-08-20"

    async def test_filter_applies_before_limit(self, patrol_db, data_interface):
        """未来/缺公告日的记录不得占用 limit 名额把可选旧记录挤掉。"""
        docs = [
            {"symbol": CN_SYM, "report_period": "2025-12-31", "statement_type": "indicator",
             "announce_date": "2026-03-01", "revenue": 999.0, "data_source": "test"},
            {"symbol": CN_SYM, "report_period": "2025-06-30", "statement_type": "indicator",
             "announce_date": "2025-08-20", "revenue": 200.0, "data_source": "test"},
        ]
        await patrol_db[get_collection_name("financial_data", "CN")].insert_many(docs)

        env = await data_interface.read(
            "CN", "financial_data", symbol=CN_SYM,
            filters={"limit": 1}, as_of="2026-01-15",
        )

        assert [d["report_period"] for d in env["data"]] == ["2025-06-30"]

    async def test_without_as_of_keeps_legacy_behavior(self, patrol_db, data_interface):
        await patrol_db[get_collection_name("financial_data", "CN")].insert_many(
            self._docs(CN_SYM)
        )

        env = await data_interface.read("CN", "financial_data", symbol=CN_SYM)

        assert len(env["data"]) == 5


class TestNewsAsOf:
    def _docs(self, symbol):
        return [
            {"symbol": symbol, "title": "旧闻", "publish_time": "2026-01-10 09:00:00",
             "content": "old", "data_source": "test"},
            {"symbol": symbol, "title": "当日盘后", "publish_time": "2026-02-01 15:00:00",
             "content": "same-day", "data_source": "test"},
            {"symbol": symbol, "title": "未来新闻", "publish_time": "2026-02-02 08:00:00",
             "content": "future", "data_source": "test"},
            {"symbol": symbol, "title": "无时间", "content": "missing", "data_source": "test"},
        ]

    async def test_publish_time_filter_with_date_as_of(self, isolated_mongo_db, data_interface):
        await isolated_mongo_db[get_collection_name("news", "CN")].insert_many(self._docs(CN_SYM))

        env = await data_interface.read(
            "CN", "news", symbol=CN_SYM, as_of="2026-02-01",
        )

        titles = {d["title"] for d in env["data"]}
        assert "旧闻" in titles
        assert "当日盘后" in titles  # 纯日期 as_of 含当日全天
        assert "未来新闻" not in titles
        assert "无时间" not in titles
        assert env["data_cutoff"] == "2026-02-01 15:00:00"

    async def test_publish_time_filter_with_datetime_as_of(self, isolated_mongo_db, data_interface):
        await isolated_mongo_db[get_collection_name("news", "CN")].insert_many(self._docs(CN_SYM))

        env = await data_interface.read(
            "CN", "news", symbol=CN_SYM, as_of="2026-02-01T12:00:00",
        )

        titles = {d["title"] for d in env["data"]}
        assert titles == {"旧闻"}
        assert env["data_cutoff"] == "2026-01-10 09:00:00"

    async def test_publish_ts_epoch_compatible(self, isolated_mongo_db, data_interface):
        sh = ZoneInfo("Asia/Shanghai")
        past_ts = datetime(2026, 1, 10, 9, 0, 0, tzinfo=sh).timestamp()
        future_ts = datetime(2026, 2, 20, 9, 0, 0, tzinfo=sh).timestamp()
        await isolated_mongo_db[get_collection_name("news", "CN")].insert_many([
            {"symbol": CN_SYM, "title": "旧闻epoch", "publish_ts": past_ts, "data_source": "test"},
            {"symbol": CN_SYM, "title": "未来epoch", "publish_ts": future_ts, "data_source": "test"},
        ])

        env = await data_interface.read("CN", "news", symbol=CN_SYM, as_of="2026-02-01")

        assert [d["title"] for d in env["data"]] == ["旧闻epoch"]


class TestOtherDomainsAsOf:
    async def test_money_flow_margin_block_dragon_tiger_filtered(self, patrol_db, data_interface):
        """逐笔展开包含 MongoDB 聚合阶段，在独立真库验证四个域的日期边界。"""
        for domain, rows in [
            ("money_flow", [{"trade_date": "2026-01-05"}, {"trade_date": "2026-02-10"}]),
            ("margin_trading", [{"trade_date": "2026-01-05"}, {"trade_date": "2026-02-10"}]),
            ("block_trade", [{"trade_date": "2026-01-05"}, {"trade_date": "2026-02-10"}]),
            ("dragon_tiger", [{"trade_date": "2026-01-05"}, {"trade_date": "2026-02-10"}]),
        ]:
            coll = patrol_db[get_collection_name(domain, "CN")]
            await coll.insert_many([
                {"symbol": CN_SYM, "data_source": "test", **r} for r in rows
            ])

        for domain in ("money_flow", "margin_trading", "block_trade", "dragon_tiger"):
            env = await data_interface.read(
                "CN", domain, symbol=CN_SYM, as_of="2026-01-15",
            )
            assert [d["trade_date"] for d in env["data"]] == ["2026-01-05"], domain
            assert env["data_cutoff"] == "2026-01-05", domain


class TestRefreshAsOf:
    def test_filter_records_for_as_of_drops_unseen(self):
        records = [
            {"trade_date": "2026-01-05"},
            {"trade_date": "2026-02-10"},
        ]
        kept, dropped = filter_records_for_as_of("daily_quotes", records, "2026-01-15")
        assert kept == [{"trade_date": "2026-01-05"}]
        assert dropped == 1

        fin = [
            {"announce_date": "2025-08-20"},
            {"announce_date": "2026-03-01"},
            {"announce_date": None},
            {},
        ]
        kept, dropped = filter_records_for_as_of("financial_data", fin, "2026-01-15")
        assert kept == [{"announce_date": "2025-08-20"}]
        assert dropped == 3

        news = [
            {"publish_time": "2026-01-10 09:00:00"},
            {"publish_time": "2026-02-20 09:00:00"},
            {},
        ]
        kept, dropped = filter_records_for_as_of("news", news, "2026-01-15")
        assert kept == [{"publish_time": "2026-01-10 09:00:00"}]
        assert dropped == 2

        static = [{"symbol": "000001", "name": "x"}]
        kept, dropped = filter_records_for_as_of("basic_info", static, "2026-01-15")
        assert kept == static and dropped == 0

    async def test_incremental_range_capped_to_as_of(self, isolated_mongo_db):
        coll = isolated_mongo_db[get_collection_name("daily_quotes", "CN")]
        await coll.insert_many([
            {"symbol": CN_SYM, "trade_date": "2026-01-10", "close": 10.0},
            {"symbol": CN_SYM, "trade_date": "2026-02-01", "close": 11.0},
        ])
        svc = DataRefreshService(CapabilityRegistry(), PriorityConfig())

        start, end, latest = await svc._get_incremental_date_range(
            "CN", CN_SYM, "daily_quotes", as_of="2026-01-15",
        )

        assert end == "2026-01-15"
        # 未来行不参与最新日期基线
        assert latest == "2026-01-10"
        assert start == "2026-01-03"

    async def test_empty_incremental_range_anchors_to_as_of(self, isolated_mongo_db):
        svc = DataRefreshService(CapabilityRegistry(), PriorityConfig())

        start, end, latest = await svc._get_incremental_date_range(
            "CN", "900199", "daily_quotes", as_of="2026-01-15",
        )

        assert end == "2026-01-15"
        assert latest is None
        assert start == "2025-11-16"  # 2026-01-15 − 60 天
