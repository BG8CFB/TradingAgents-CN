"""真实 Redis 锁按市场与域隔离，暂停采集的市场不进入同步主体。"""

from datetime import datetime

import pytest

from app.data.core.market import get_market_timezone, is_market_sync_enabled
from app.data.scheduler.jobs.cn import CNAdjFactorsJob, CNDailyQuotesJob
from app.data.scheduler.jobs.hk import HKDailyQuotesJob
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.redis.locks import DistributedLock

pytestmark = pytest.mark.requires_db


@pytest.fixture
async def closed_day(isolated_mongo_db):
    """让真实任务通过互斥后停在休市检查，不访问上游。"""
    today = datetime.now(get_market_timezone("CN")).date().isoformat()
    await isolated_mongo_db[get_collection_name("trade_calendar", "CN")].insert_one(
        {"exchange": "SSE", "cal_date": today, "is_open": False}
    )
    return isolated_mongo_db.sync_events


async def test_same_market_domain_skipped_when_locked(closed_day, real_app_redis):
    holder = DistributedLock("lock:sync:CN:daily_quotes", ttl=60)
    assert await holder.acquire()
    try:
        assert await real_app_redis.exists(holder.lock_key)
        assert await CNDailyQuotesJob().execute() == {"status": "skipped", "reason": "locked"}
        assert await closed_day.count_documents({"event_type": "SYNC_START"}) == 0
    finally:
        await holder.release()

    assert await CNDailyQuotesJob().execute() == {"status": "skipped", "reason": "non_trading_day"}
    assert await closed_day.count_documents({"event_type": "SYNC_START"}) == 1
    assert not await real_app_redis.exists(holder.lock_key)


async def test_different_domain_or_market_not_blocked(closed_day, real_app_redis):
    holder = DistributedLock("lock:sync:CN:daily_quotes", ttl=60)
    other = DistributedLock("lock:sync:HK:daily_quotes", ttl=60)
    assert not is_market_sync_enabled("HK")
    assert await holder.acquire()
    try:
        assert await CNAdjFactorsJob().execute() == {"status": "skipped", "reason": "non_trading_day"}
        assert await other.acquire()
        try:
            assert await real_app_redis.exists(holder.lock_key, other.lock_key) == 2
            assert await HKDailyQuotesJob().execute() == {"status": "skipped", "reason": "market_disabled"}
            assert await closed_day.count_documents({"market": "HK"}) == 0
        finally:
            await other.release()
    finally:
        await holder.release()
    assert not await real_app_redis.exists(holder.lock_key, other.lock_key)
