"""行情状态只读正式全市场事件与调度器，验证真实 HTTP、Mongo、Redis 和 APScheduler。"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from apscheduler.triggers.interval import IntervalTrigger

from app.data.scheduler.engine import SchedulerEngine
from app.data.scheduler.jobs.cn import CNMarketQuotesJob
from app.data.scheduler.monitors import SchedulerMonitor
from app.data.storage.redis.locks import DistributedLock
from app.utils.time_utils import to_config_tz
from tests.routers.test_sync_market_routes import _isolated_scheduler  # noqa: F401

URL = "/api/stocks/sync-status/quotes"
DOMAIN = {"market": "CN", "domain": "market_quotes"}


async def _status(client):
    response = await client.get(URL)
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    return body["data"]


async def test_empty_market_status_ignores_legacy_and_single_stock_updates(user_client, isolated_mongo_db):
    await isolated_mongo_db.quotes_ingestion_status.insert_one({
        "job": "quotes_ingestion", "success": True, "data_source": "old", "interval_seconds": 360,
    })
    await isolated_mongo_db.sync_checkpoints.insert_one({
        **DOMAIN, "scope": "single", "trigger": "manual", "symbol": "000001", "record_count": 1,
    })
    await isolated_mongo_db.sync_events.insert_many([
        {**DOMAIN, "market": "HK", "event_type": "SYNC_SUCCESS"},
        {**DOMAIN, "domain": "daily_quotes", "event_type": "SYNC_SUCCESS"},
    ])
    data = await _status(user_client)
    assert data["market"] == "CN" and data["domain"] == "market_quotes" and data["scope"] == "market"
    assert data["status"] == "never" and not data["running"]
    assert data["success"] is data["records_count"] is data["data_source"] is None
    assert data["last_sync_time"] is data["last_sync_time_iso"] is None
    assert data["interval_seconds"] is data["interval_minutes"] is None
    assert SchedulerEngine.get_instance() is None


async def test_latest_market_event_preserves_zero_and_actual_source(user_client, isolated_mongo_db):
    newest = datetime(2024, 1, 4, 7, 36, tzinfo=timezone.utc)
    await isolated_mongo_db.sync_events.insert_many([
        {**DOMAIN, "event_type": "SYNC_SUCCESS", "source": "akshare", "created_at": newest, "record_count": 0},
        {**DOMAIN, "event_type": "SYNC_FAILED", "created_at": "2024-01-04T15:35:00+08:00"},
    ])
    data = await _status(user_client)
    assert data["status"] == "success" and data["success"] is True and data["running"] is False
    assert data["records_count"] == 0 and data["data_source"] == "akshare"
    assert data["last_sync_time"] == to_config_tz(newest).strftime("%Y-%m-%d %H:%M:%S")
    assert datetime.fromisoformat(data["last_sync_time_iso"]) == newest
    assert data["error_message"] is None


@pytest.mark.parametrize("event_type,status", [
    ("SYNC_FAILED", "failed"), ("SYNC_PARTIAL", "partial"), ("SYNC_START", "unknown"), ("SYNC_RETRY", "unknown"),
])
async def test_non_success_event_does_not_reuse_old_result(user_client, isolated_mongo_db, event_type, status):
    await isolated_mongo_db.sync_events.insert_many([
        {**DOMAIN, "event_type": "SYNC_SUCCESS", "data_source": "akshare",
         "created_at": "2024-01-04T06:00:00Z", "record_count": 100},
        {**DOMAIN, "event_type": event_type, "updated_at": "2024-01-04T07:00:00Z",
         "error": "timeout internal-provider-detail", "record_count": 12 if status == "partial" else None},
    ])
    data = await _status(user_client)
    assert data["status"] == status and data["running"] is False
    assert data["success"] is (False if status == "failed" else None)
    assert data["records_count"] == (12 if status == "partial" else None)
    assert data["data_source"] is None and "internal-provider-detail" not in str(data)
    if status == "failed":
        assert data["error_message"] == "同步超时"


async def test_actual_lock_skip_is_not_success(user_client, isolated_mongo_db, real_app_redis):
    holder = DistributedLock("lock:sync:CN:market_quotes", ttl=60)
    assert await holder.acquire()
    try:
        assert await real_app_redis.exists(holder.lock_key)
        assert await CNMarketQuotesJob().execute() == {"status": "skipped", "reason": "locked"}
        data = await _status(user_client)
        assert data["status"] == "skipped" and data["success"] is None
        assert data["error_message"] == "任务锁占用"
        assert await isolated_mongo_db.sync_events.count_documents({"event_type": "SYNC_START"}) == 0
    finally:
        await holder.release()


async def test_monitor_only_reports_active_cn_snapshot(user_client, isolated_mongo_db):
    monitor = SchedulerMonitor()
    monitor._monitor_interval = 0.05
    monitor.start(SchedulerEngine().get_scheduler())
    try:
        monitor.on_task_start("CN", "daily_quotes")
        assert not (await _status(user_client))["running"]
        monitor.on_task_start("CN", "market_quotes")
        data = await _status(user_client)
        assert data["status"] == "running" and data["running"] is True
        assert data["success"] is data["records_count"] is None
    finally:
        monitor.on_task_complete("CN", "market_quotes", success=True)
        monitor.on_task_complete("CN", "daily_quotes", success=True)
        monitor.stop()
    assert not (await _status(user_client))["running"]


async def test_only_running_intraday_interval_is_visible(user_client, isolated_mongo_db):
    """任务首个触发时点在次日，测试仅验证真实调度和暂停，不采集行情。"""
    scheduler = SchedulerEngine().get_scheduler()
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    job = scheduler.add_job(
        CNMarketQuotesJob().execute, IntervalTrigger(seconds=135, start_date=tomorrow),
        id="cn_market_quotes_intraday",
    )
    scheduler.start(paused=True)
    try:
        assert (await _status(user_client))["interval_seconds"] is None
        scheduler.resume()
        data = await _status(user_client)
        assert data["interval_seconds"] == 135 and data["interval_minutes"] == 2.25
        job.pause()
        data = await _status(user_client)
        assert data["interval_seconds"] is data["interval_minutes"] is None
        job.reschedule("date", run_date=tomorrow)
        assert (await _status(user_client))["interval_seconds"] is None
        assert await isolated_mongo_db.sync_events.count_documents({}) == 0
    finally:
        scheduler.shutdown(wait=False)
        await asyncio.sleep(0)
