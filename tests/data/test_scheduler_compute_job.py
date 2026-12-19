"""计算型任务基类测试：分布式锁、失败退避重试、交易日跳过配置（真实锁/真实事件写入）。"""

from datetime import date

import pytest

from app.data.config.update_strategy import RetryPolicy
from app.data.scheduler.jobs.base.compute_job import ComputeJob
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.trade_calendar_repo import TradeCalendarRepo
from app.data.storage.redis.locks import DistributedLock

pytestmark = pytest.mark.requires_db


class _DailyCoverageJob(ComputeJob):
    """从 MongoDB 领取交易日，按当天实际行情计算覆盖股票数并写入每日统计。"""

    def __init__(self, db, domain: str, max_attempts: int):
        self.db = db
        self.domain = domain
        self._max_attempts = max_attempts

    async def compute(self) -> dict:
        day = await self.db.pending_dates.find_one_and_delete({}, sort=[("_id", 1)])
        quotes = self.db[get_collection_name("daily_quotes", self.market)]
        symbols = await quotes.distinct("symbol", {"trade_date": day["_id"]})
        await self.db.coverage.insert_one({"_id": day["_id"], "rows": len(symbols)})
        return {"status": "ok", "rows": len(symbols)}

    def _get_retry_policy(self) -> RetryPolicy:
        return RetryPolicy(max_attempts=self._max_attempts, backoff_seconds=[0.0, 0.0])


_DATES = ["2026-06-16", "2026-06-17", "2026-06-18"]


async def _coverage_job(db, *, domain="factor_scores", is_open=True, max_attempts=3):
    await TradeCalendarRepo().upsert_many(
        [{"exchange": "SSE", "cal_date": date.today().isoformat(), "is_open": is_open}], "CN"
    )
    await db.pending_dates.insert_many([{"_id": day} for day in _DATES])
    await db[get_collection_name("daily_quotes", "CN")].insert_many(
        [{"trade_date": day, "symbol": symbol} for day in _DATES
         for symbol in ("000001", "000002", "000003")]
    )
    return _DailyCoverageJob(db, domain, max_attempts)


async def _runs(db):
    return len(_DATES) - await db.pending_dates.count_documents({})


async def _events(db, domain: str) -> list[dict]:
    return await db["sync_events"].find(
        {"market": "CN", "domain": domain}
    ).to_list(None)


async def test_compute_job_skipped_when_locked(isolated_mongo_db, real_app_redis):
    holder = DistributedLock("lock:sync:CN:factor_scores", ttl=60)
    assert await holder.acquire() is True
    try:
        assert await real_app_redis.exists(holder.lock_key) == 1
        job = await _coverage_job(isolated_mongo_db)
        result = await job.execute()
        assert result == {"status": "skipped", "reason": "locked"}
        assert await _runs(isolated_mongo_db) == 0
    finally:
        await holder.release()

    result = await job.execute()
    assert result == {"status": "ok", "rows": 3}
    assert await _runs(isolated_mongo_db) == 1
    events = await _events(isolated_mongo_db, "factor_scores")
    locked_events = [
        e for e in events
        if e["event_type"] == "SYNC_SKIPPED" and e.get("reason") == "locked"
    ]
    assert len(locked_events) == 1


async def test_compute_job_retries_until_success(isolated_mongo_db):
    job = await _coverage_job(isolated_mongo_db, max_attempts=3)
    # 已有日期触发真实唯一键冲突，第三个日期可正常写入。
    await isolated_mongo_db.coverage.insert_many([{"_id": day} for day in _DATES[:2]])
    result = await job._execute_unlocked()

    assert result == {"status": "ok", "rows": 3}
    assert await _runs(isolated_mongo_db) == 3
    events = await _events(isolated_mongo_db, "factor_scores")
    types = [e["event_type"] for e in events]
    assert types.count("SYNC_START") == 1
    assert types.count("SYNC_RETRY") == 2
    assert types.count("SYNC_SUCCESS") == 1
    assert types.count("SYNC_FAILED") == 2
    retry_events = [e for e in events if e["event_type"] == "SYNC_RETRY"]
    assert [e["attempt"] for e in retry_events] == [1, 2]
    errors = [e["error"] for e in events if e["event_type"] == "SYNC_FAILED"]
    assert [e["error"] for e in retry_events] == errors
    for day, error in zip(_DATES[:2], errors, strict=True):
        assert "E11000" in error and day in error
    assert await isolated_mongo_db.coverage.find_one({"_id": _DATES[2]}) == {
        "_id": _DATES[2], "rows": 3,
    }


async def test_compute_job_retry_exhausted_returns_failed(isolated_mongo_db):
    job = await _coverage_job(isolated_mongo_db, max_attempts=2)
    # 已有日期触发真实唯一键冲突，第三个日期可正常写入。
    await isolated_mongo_db.coverage.insert_many([{"_id": day} for day in _DATES[:2]])
    result = await job._execute_unlocked()

    assert result["status"] == "failed"
    assert "E11000" in result["error"] and _DATES[1] in result["error"]
    assert await _runs(isolated_mongo_db) == 2
    events = await _events(isolated_mongo_db, "factor_scores")
    types = [e["event_type"] for e in events]
    assert types.count("SYNC_START") == 1
    assert types.count("SYNC_RETRY") == 1
    assert types.count("SYNC_FAILED") == 2
    assert "SYNC_SUCCESS" not in types
    errors = [e["error"] for e in events if e["event_type"] == "SYNC_FAILED"]
    assert result["error"] == errors[-1]
    assert _DATES[0] in errors[0]
    assert await isolated_mongo_db.pending_dates.find_one({}) == {"_id": _DATES[2]}


async def test_compute_job_skips_non_trading_day_by_config(isolated_mongo_db):
    job = await _coverage_job(isolated_mongo_db, is_open=False)
    result = await job._execute_once()
    assert result == {"status": "skipped", "reason": "non_trading_day"}
    assert await _runs(isolated_mongo_db) == 0
    events = await _events(isolated_mongo_db, "factor_scores")
    assert [e["event_type"] for e in events] == ["SYNC_SKIPPED"]


async def test_compute_job_force_sync_bypasses_non_trading_skip(isolated_mongo_db):
    job = await _coverage_job(isolated_mongo_db, is_open=False)
    job.force_sync = True
    result = await job._execute_once()
    assert result == {"status": "ok", "rows": 3}
    assert await _runs(isolated_mongo_db) == 1


async def test_compute_job_natural_day_domain_not_skipped(isolated_mongo_db):
    job = await _coverage_job(isolated_mongo_db, domain="news", is_open=False)
    result = await job._execute_once()
    assert result == {"status": "ok", "rows": 3}
    assert await _runs(isolated_mongo_db) == 1
