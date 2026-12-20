"""A 股自动入口与手动重刷共享域任务、交易日历和互斥锁。"""

import asyncio
from datetime import datetime

import pytest

from app.core.config import settings
from app.data.core.market import get_market_timezone
from app.data.scheduler.checkpoint import CheckpointManager
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.redis.locks import DistributedLock

pytestmark = pytest.mark.requires_db
CN = get_market_timezone("CN")


@pytest.fixture
async def scheduled(scheduler_engine):
    """只启动调度清单，避免触发外部采集。"""
    scheduler_engine._register_all_jobs()
    scheduler = scheduler_engine.get_scheduler()
    scheduler.start(paused=True)
    try:
        yield scheduler_engine
    finally:
        scheduler.shutdown(wait=False)
        await asyncio.sleep(0)


@pytest.fixture
async def locked(scheduled, isolated_mongo_db, real_app_redis):
    """使用真实跨进程锁，按被锁任务写入的终态事件核对调用顺序。"""
    locks = [DistributedLock(f"lock:sync:CN:{d}", ttl=60) for d in ("basic_info", "trade_calendar", "daily_quotes", "market_quotes")]
    held = []
    try:
        for lock in locks:
            assert await lock.acquire()
            held.append(lock)
        yield isolated_mongo_db
    finally:
        for lock in held:
            await lock.release()


async def _skipped_domains(db):
    records = await db.sync_events.find({"event_type": "SYNC_SKIPPED"}).sort("_id", 1).to_list(None)
    return [row["domain"] for row in records]


@pytest.mark.parametrize(("clock", "cron", "expected"), [
    ("", "", "09:00"), ("06:42", "", "06:42"), ("06:42", "18 7 * * *", "07:18"),
    ("invalid", "", "09:00"), ("08:01", "60 25 * * *", "09:00"),
])
async def test_single_basics_schedule(scheduled, clock, cron, expected):
    config = settings.model_copy(update={
        "SYNC_STOCK_BASICS_ENABLED": True, "SYNC_STOCK_BASICS_TIME": clock,
        "SYNC_STOCK_BASICS_CRON": cron, "TIMEZONE": "Asia/Shanghai",
    })
    scheduled._load_all_schedules(config=config)
    scheduled._load_all_schedules(config=config)
    jobs = [j for j in scheduled.get_scheduler().get_jobs() if j.id == "cn_basic_info"]
    assert len(jobs) == 1
    following = jobs[0].trigger.get_next_fire_time(None, datetime(2026, 1, 5, tzinfo=CN))
    assert following.strftime("%H:%M") == expected


async def test_bootstrap_only_when_empty_and_respects_pause(scheduled, locked):
    scheduled._load_all_schedules(config=settings.model_copy(update={"SYNC_STOCK_BASICS_ENABLED": False}))
    assert await scheduled.bootstrap_cn_basics() == "disabled"
    assert await scheduled.trigger_job("CN", "basic_info", automatic=True) == "paused"
    assert await _skipped_domains(locked) == []
    assert await scheduled.trigger_job("CN", "basic_info") == "cn_basic_info"
    assert await _skipped_domains(locked) == ["trade_calendar", "basic_info"]
    scheduled.get_scheduler().resume_job("cn_basic_info")
    assert await scheduled.bootstrap_cn_basics() == "dispatched"
    await locked[get_collection_name("basic_info", "CN")].insert_one({"symbol": "000001"})
    assert await scheduled.bootstrap_cn_basics() == "populated"
    assert await _skipped_domains(locked) == ["trade_calendar", "basic_info"] * 2


async def test_dependencies_require_todays_checkpoint_and_rows(scheduled, locked):
    scheduled._load_all_schedules(config=settings.model_copy(update={"SYNC_STOCK_BASICS_ENABLED": True}))
    today = datetime.now(CN).date().isoformat()
    checkpoints = CheckpointManager()
    for domain in ("trade_calendar", "basic_info"):
        await checkpoints.update_checkpoint("CN", domain, "scheduled", today, 1)
    await scheduled.trigger_job("CN", "daily_quotes")
    assert await _skipped_domains(locked) == ["trade_calendar", "basic_info", "daily_quotes"]
    await locked[get_collection_name("trade_calendar", "CN")].insert_one(
        {"exchange": "SSE", "cal_date": today, "is_open": False}
    )
    await scheduled.trigger_job("CN", "daily_quotes")
    assert (await _skipped_domains(locked))[3:] == ["basic_info", "daily_quotes"]
    await locked[get_collection_name("basic_info", "CN")].insert_one({"symbol": "000001"})
    await scheduled.trigger_job("CN", "daily_quotes")
    assert (await _skipped_domains(locked))[5:] == ["daily_quotes"]
    await scheduled.trigger_job("CN", "basic_info")
    assert (await _skipped_domains(locked))[6:] == ["basic_info"]
    await checkpoints.reset_checkpoint("CN", "basic_info", "scheduled")
    await scheduled.trigger_job("CN", "daily_quotes")
    assert (await _skipped_domains(locked))[7:] == ["basic_info", "daily_quotes"]
    scheduled.get_scheduler().pause_job("cn_basic_info")
    await scheduled.trigger_job("CN", "daily_quotes")
    assert (await _skipped_domains(locked))[9:] == ["daily_quotes"]


async def test_intraday_only_dispatches_with_open_session_and_enabled_job(scheduled, locked):
    config = settings.model_copy(update={"QUOTES_INGEST_ENABLED": True, "QUOTES_INGEST_INTERVAL_SECONDS": 417})
    scheduled._load_all_schedules(config=config)
    scheduler = scheduled.get_scheduler()
    interval = scheduler.get_job("cn_market_quotes_intraday")
    assert interval.trigger.interval.total_seconds() == 417
    assert scheduler.get_job("cn_market_quotes").next_run_time is not None
    await locked[get_collection_name("trade_calendar", "CN")].insert_many([
        {"exchange": "SSE", "cal_date": "2026-01-05", "is_open": True},
        {"exchange": "SSE", "cal_date": "2026-01-04", "is_open": False},
        {"exchange": "SSE", "cal_date": "2026-01-07", "is_open": True, "is_half_day": True},
    ])
    for day, clock in [(4, "10:33"), (5, "09:29"), (5, "11:30"), (5, "12:59"), (5, "15:00"), (6, "14:26"), (7, "13:00")]:
        await interval.func(datetime.fromisoformat(f"2026-01-{day:02}T{clock}+08:00"))
    assert await _skipped_domains(locked) == []
    for clock in ("09:30", "11:29", "13:00", "14:59"):
        await interval.func(datetime.fromisoformat(f"2026-01-05T{clock}+08:00"))
    await interval.func(datetime(2026, 1, 7, 10, tzinfo=CN))
    assert await _skipped_domains(locked) == ["market_quotes"] * 5
    scheduler.pause_job("cn_market_quotes_intraday")
    await interval.func(datetime(2026, 1, 5, 10, tzinfo=CN))
    assert len(await _skipped_domains(locked)) == 5
    scheduled._load_all_schedules(config=config.model_copy(update={"QUOTES_INGEST_ENABLED": False}))
    assert scheduler.get_job("cn_market_quotes_intraday") is None
    assert scheduler.get_job("cn_market_quotes").next_run_time is not None
