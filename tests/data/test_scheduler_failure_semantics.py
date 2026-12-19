"""同步任务失败语义与交易日配置测试，验证真实 MongoDB 中的事件和检查点。

覆盖：
- 全部 symbol 失败：不更新检查点、写 SYNC_FAILED、返回 failed
- 部分失败：更新检查点、写 SYNC_PARTIAL、返回 success + partial
- 无 error 的 0 条结果：合法空数据，按成功处理
- __all__/批量路径：error 非空判失败，无 error 的 0 条按成功
- trading_day_only 从 update_strategy.yaml 读取，缺失回退 MARKET_DATA_DOMAINS
"""

from datetime import date

import pytest

from app.data.scheduler.jobs.base.sync_job import BaseSyncJob
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.trade_calendar_repo import TradeCalendarRepo


class _MongoImportJob(BaseSyncJob):
    """从 MongoDB 导入按标的发布的快照，区分未发布、已发布空批次和写入异常。"""

    def __init__(self, db, domain: str):
        super().__init__("CN", domain)
        self.source = db.published_batches

    def get_cron(self) -> str:
        return "0 0 * * *"

    def get_timezone(self) -> str:
        return "Asia/Shanghai"

    async def _fetch_and_write(self, router, symbol: str, start_date: str) -> dict:
        batch = await self.source.find_one_and_update(
            {"_id": symbol}, {"$inc": {"reads": 1}}
        )
        if batch is None:
            return {"count": 0, "data_source": self.source.name, "error": f"{symbol} 未发布"}
        count = await self._write_records(batch["records"])
        return {"count": count, "data_source": self.source.name}


async def _connect_job(db, symbols):
    await db[get_collection_name("basic_info", "CN")].insert_many(
        [{"symbol": symbol, "list_status": "L"} for symbol in symbols]
    )
    # 让日期类型不合法的记录在目标仓储真实写入时失败。
    await db.create_collection(
        get_collection_name("connect_status", "CN"), validator={"trade_date": {"$type": "string"}}
    )
    job = _MongoImportJob(db, "connect_status")
    job.force_sync = True
    return job


async def _closed_market_job(db, domain):
    await TradeCalendarRepo().upsert_many(
        [{"exchange": "SSE", "cal_date": date.today().isoformat(), "is_open": False}], "CN"
    )
    await db.published_batches.insert_one(
        {"_id": "__all__", "records": [{"content_hash": "market-close", "title": "收盘"}]}
    )
    return _MongoImportJob(db, domain)


async def _events(db, domain: str) -> list[dict]:
    return await db["sync_events"].find(
        {"market": "CN", "domain": domain}
    ).to_list(None)


class TestAllSymbolsFailed:
    @pytest.mark.asyncio
    async def test_all_failed_does_not_advance_checkpoint(self, isolated_mongo_db):
        job = await _connect_job(isolated_mongo_db, ["A", "B"])
        await job.source.insert_one(
            {"_id": "A", "records": [{"symbol": "A", "trade_date": 20260618}]}
        )
        result = await job._execute_once()

        assert result["status"] == "failed"
        assert result["failed_count"] == 2
        assert "A" in result["error"] and "B" in result["error"]
        assert len(result["error"]) <= 503
        assert "'code': 121" in result["error"] and "B 未发布" in result["error"]

        cp = await job._checkpoint.get_checkpoint("CN", "connect_status", "scheduled")
        assert cp is None

        events = await _events(isolated_mongo_db, "connect_status")
        types = [e["event_type"] for e in events]
        assert "SYNC_FAILED" in types
        assert "SYNC_SUCCESS" not in types
        failed_event = next(e for e in events if e["event_type"] == "SYNC_FAILED")
        assert failed_event["failed_count"] == 2
        assert failed_event["failed_symbols"] == ["A", "B"]

    @pytest.mark.asyncio
    async def test_single_symbol_failure(self, isolated_mongo_db):
        job = await _connect_job(isolated_mongo_db, ["ONLY"])
        result = await job._execute_once()
        assert result["status"] == "failed"
        assert result["failed_count"] == 1
        assert await job._checkpoint.get_checkpoint("CN", "connect_status", "scheduled") is None


class TestPartialFailure:
    @pytest.mark.asyncio
    async def test_partial_keeps_successes_and_writes_partial_event(self, isolated_mongo_db):
        job = await _connect_job(isolated_mongo_db, ["A", "B", "C"])
        records = [{"symbol": "A", "trade_date": f"2026-06-{day}"} for day in range(15, 20)]
        await job.source.insert_many(
            [
                {"_id": "A", "records": records},
                {"_id": "C", "records": [{"symbol": "C", "trade_date": 20260618}]},
            ]
        )
        result = await job._execute_once()

        assert result["status"] == "success"
        assert result.get("partial") is True
        assert result["failed_count"] == 2
        assert result["count"] == 5
        target = isolated_mongo_db[get_collection_name("connect_status", "CN")]
        assert await target.find({}, {"_id": 0}).sort("trade_date").to_list(None) == records

        cp = await job._checkpoint.get_checkpoint("CN", "connect_status", "scheduled")
        assert cp is not None

        events = await _events(isolated_mongo_db, "connect_status")
        types = [e["event_type"] for e in events]
        assert "SYNC_PARTIAL" in types
        assert "SYNC_SUCCESS" not in types
        partial = next(e for e in events if e["event_type"] == "SYNC_PARTIAL")
        assert partial["failed_count"] == 2
        assert set(partial["failed_symbols"]) == {"B", "C"}
        assert "'code': 121" in partial["error"] and "B 未发布" in partial["error"]

    @pytest.mark.asyncio
    async def test_partial_failed_symbols_truncated_to_twenty(self, isolated_mongo_db):
        symbols = [f"S{i:02d}" for i in range(25)]
        job = await _connect_job(isolated_mongo_db, symbols)
        await job.source.insert_one(
            {"_id": "S00", "records": [{"symbol": "S00", "trade_date": "2026-06-18"}]}
        )
        result = await job._execute_once()
        assert result["status"] == "success" and result["failed_count"] == 24
        events = await _events(isolated_mongo_db, "connect_status")
        partial = next(e for e in events if e["event_type"] == "SYNC_PARTIAL")
        assert len(partial["failed_symbols"]) == 20
        assert partial["failed_symbols"][0] == "S01"
        assert partial["failed_symbols"] == symbols[1:21]


class TestLegalEmptyBatch:
    @pytest.mark.asyncio
    async def test_all_empty_without_error_is_success(self, isolated_mongo_db):
        job = _MongoImportJob(isolated_mongo_db, "news")
        job.force_sync = True
        await job.source.insert_one({"_id": "__all__", "records": []})
        result = await job._execute_once()
        assert result["status"] == "success"
        assert not result.get("partial")
        assert result["count"] == 0
        assert await job._checkpoint.get_checkpoint("CN", "news", "scheduled") is not None
        events = await _events(isolated_mongo_db, "news")
        assert [e["event_type"] for e in events if e["event_type"] != "SYNC_START"] == [
            "SYNC_SUCCESS"
        ]

    @pytest.mark.asyncio
    async def test_batch_error_non_empty_is_failed(self, isolated_mongo_db):
        job = _MongoImportJob(isolated_mongo_db, "news")
        job.force_sync = True
        result = await job._execute_once()
        assert result["status"] == "failed"
        assert "__all__ 未发布" in result["error"]
        assert await job._checkpoint.get_checkpoint("CN", "news", "scheduled") is None
        events = await _events(isolated_mongo_db, "news")
        assert any(e["event_type"] == "SYNC_FAILED" for e in events)


class TestTradingDayOnlyConfig:
    def test_update_strategy_values_preserve_existing_semantics(self):
        from app.data.config.update_strategy import get_update_strategy, is_trading_day_only

        assert get_update_strategy("CN", "daily_quotes")["trading_day_only"] is True
        assert get_update_strategy("CN", "news")["trading_day_only"] is False
        for domain in ("trade_calendar", "basic_info", "financial_data", "news"):
            assert get_update_strategy("CN", domain)["trading_day_only"] is False
        for domain in ("daily_quotes", "index_quotes", "factor_scores", "sector_quotes"):
            assert get_update_strategy("CN", domain)["trading_day_only"] is True
        assert is_trading_day_only("HK", "basic_info") is False
        assert is_trading_day_only("HK", "daily_quotes") is True
        assert is_trading_day_only("US", "news") is False
        assert is_trading_day_only("US", "market_quotes") is True
        assert is_trading_day_only("CN", "dividend") is False
        assert is_trading_day_only("CN", "concepts") is True

    @pytest.mark.asyncio
    async def test_market_domain_skips_on_non_trading_day(self, isolated_mongo_db):
        job = await _closed_market_job(isolated_mongo_db, "daily_quotes")
        result = await job._execute_once()
        assert result == {"status": "skipped", "reason": "non_trading_day"}
        assert "reads" not in await job.source.find_one({"_id": "__all__"})

    @pytest.mark.asyncio
    async def test_natural_day_domain_not_skipped_on_non_trading_day(self, isolated_mongo_db):
        job = await _closed_market_job(isolated_mongo_db, "news")
        result = await job._execute_once()
        assert result["status"] == "success"
        assert (await job.source.find_one({"_id": "__all__"}))["reads"] == 1
        assert result["count"] == 1
        assert await isolated_mongo_db[get_collection_name("news", "CN")].count_documents({}) == 1
