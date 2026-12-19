"""关闭市场时，旧队列与管理操作都不能重新启动采集。"""

import asyncio
import json
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from apscheduler.schedulers.base import STATE_PAUSED

from app.core.config import settings
from app.data.scheduler.cron import cron_trigger
from app.data.scheduler.refresh_consumer import consume_refresh_batch
from app.data.storage.redis.pubsub import RefreshQueue
from app.services.scheduler_service import SchedulerService, is_scheduler_job_enabled
from app.worker.scheduler_setup import _register_market_status_checks, _run_market_status_check

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def paused_scheduler(scheduler_engine):
    """只检查任务清单和调度状态，不启动任何外部采集。"""
    scheduler = scheduler_engine.get_scheduler()
    scheduler.start(paused=True)
    try:
        yield scheduler
    finally:
        scheduler.shutdown(wait=False)
        await asyncio.sleep(0)


@pytest.mark.parametrize(("market", "zone", "exchange"), [
    ("CN", "Asia/Shanghai", "SSE"),
    ("HK", "Asia/Hong_Kong", "HKEX"),
    ("US", "America/New_York", "NYSE"),
])
async def test_calendar_default_day_uses_local_market(market, zone, exchange, isolated_mongo_db):
    """同一时刻三个市场的自然日可以不同。查询已有日历不触发采集。"""
    from app.data.core.market import get_latest_trade_day, is_trading_day
    from app.data.storage.mongo.collections import get_collection_name

    today = datetime.now(ZoneInfo(zone)).date()
    await isolated_mongo_db[get_collection_name("trade_calendar", market)].insert_many([
        {"cal_date": (today + timedelta(days=d)).isoformat(), "exchange": exchange, "is_open": d != 0}
        for d in (-1, 0, 1)
    ])
    assert not await is_trading_day(market)
    assert await get_latest_trade_day(market) == today - timedelta(days=1)
    assert await is_trading_day(market, today + timedelta(days=1))


async def test_disabled_markets_register_no_auxiliary_jobs(paused_scheduler):
    _register_market_status_checks(paused_scheduler)
    assert not paused_scheduler.get_jobs()


@pytest.mark.parametrize("market", ["HK", "US"])
async def test_auxiliary_jobs_follow_market_then_individual_switches(market, paused_scheduler, scheduler_engine):
    config = settings.model_copy(
        update={
            "HK_UNIFIED_ENABLED": market == "HK",
            "US_UNIFIED_ENABLED": market == "US",
            "HK_BASIC_INFO_SYNC_ENABLED": True,
            "US_BASIC_INFO_SYNC_ENABLED": True,
            f"{market}_DAILY_QUOTES_SYNC_ENABLED": False,
            f"{market}_STATUS_CHECK_ENABLED": True,
            f"{market}_BASIC_INFO_SYNC_CRON": "17 9 * * 1-5",
            f"{market}_DAILY_QUOTES_SYNC_CRON": "30 5 * * 2-6",
            f"{market}_STATUS_CHECK_CRON": "45 10 * * 0",
            "TIMEZONE": "Asia/Shanghai",
        }
    )
    scheduler_engine._register_all_jobs()
    for _ in range(2):
        scheduler_engine._load_all_schedules(config=config)
        _register_market_status_checks(paused_scheduler, config=config)
    jobs = {job.id: job for job in paused_scheduler.get_jobs() if job.id.startswith(("hk_", "us_"))}
    prefix = market.lower()
    domains = {f"{prefix}_{d}" for m, d in scheduler_engine._job_configs if m == market}
    assert set(jobs) == domains | {f"{prefix}_status_check"}
    basic, daily, status = (jobs[f"{prefix}_{d}"] for d in ("basic_info", "daily_quotes", "status_check"))
    assert basic.next_run_time is not None
    assert daily.next_run_time is None
    assert status.next_run_time is not None
    assert all(str(job.trigger.timezone) == config.TIMEZONE for job in (basic, daily, status))
    start = datetime(2026, 1, 4, tzinfo=ZoneInfo(config.TIMEZONE))  # 周日
    for job, expected in ((basic, "01-05 09:17"), (daily, "01-06 05:30"), (status, "01-04 10:45")):
        assert job.trigger.get_next_fire_time(None, start).strftime("%m-%d %H:%M") == expected
    assert scheduler_engine._registry.get_job("daily_quotes", market)["class"]
    assert basic.func.__module__ == daily.func.__module__ == "app.data.scheduler.engine"
    assert status.func is _run_market_status_check
    assert status.kwargs == {"market": market}
    assert not scheduler_engine._can_run_job(market, "daily_quotes", force=False, config=config)
    assert scheduler_engine._can_run_job(market, "daily_quotes", force=True, config=config)
    assert not scheduler_engine._can_run_job(market, "daily_quotes", force=True)
    paused_scheduler.resume_job(daily.id)
    assert scheduler_engine._can_run_job(market, "daily_quotes", force=False, config=config)
    paused_scheduler.pause_job(basic.id)
    assert not scheduler_engine._can_run_job(market, "basic_info", force=False, config=config)
    assert paused_scheduler.state == STATE_PAUSED


@pytest.mark.parametrize(("market", "zone", "time"), [
    ("CN", "Asia/Shanghai", "16:15"),
    ("HK", "Asia/Hong_Kong", "18:30"),
    ("US", "America/New_York", "16:30"),
])
async def test_market_yaml_keeps_local_time_and_weekdays(market, zone, time, scheduler_engine, paused_scheduler):
    config = settings.model_copy(update={f"{market}_UNIFIED_ENABLED": True})
    scheduler_engine._load_all_schedules(config=config)
    job = paused_scheduler.get_job(f"{market.lower()}_daily_quotes")
    assert job.next_run_time is not None and str(job.trigger.timezone) == zone
    for month, friday, monday in ((1, 2, 5), (7, 3, 6)):
        start = datetime(2026, month, friday, 23, tzinfo=ZoneInfo(zone))
        fire = job.trigger.get_next_fire_time(None, start)
        assert (fire.day, fire.strftime("%H:%M")) == (monday, time)
    assert paused_scheduler.state == STATE_PAUSED


@pytest.mark.parametrize(("weekdays", "dates"), [
    ("*/2", [4, 6, 8, 10, 11]),
    ("sun,0,7", [4, 11, 18]),
    ("mon-fri", [5, 6, 7, 8, 9, 12]),
    ("1-5/2,7", [4, 5, 7, 9, 11]),
    ("Tue,THU,sat", [6, 8, 10]),
])
async def test_cron_uses_sunday_origin(weekdays, dates):
    trigger = cron_trigger(f"0 8 * * {weekdays}", "Asia/Hong_Kong")
    now = datetime(2026, 1, 4, tzinfo=ZoneInfo("Asia/Hong_Kong"))
    previous = None
    for day in dates:
        previous = trigger.get_next_fire_time(previous, previous or now)
        assert (previous.year, previous.month, previous.day, previous.hour) == (2026, 1, day, 8)


@pytest.mark.parametrize("expr", ["0 8 * * 8", "0 8 * * */0", "0 8 * * 6-3", "0 8 * *"])
async def test_cron_rejects_invalid_weekdays_or_arity(expr):
    with pytest.raises(ValueError):
        cron_trigger(expr, "America/New_York")


@pytest.mark.parametrize("market", ["HK", "US"])
async def test_market_status_uses_only_local_data(market, paused_scheduler, isolated_mongo_db):
    from app.data.core.interface import DataInterface
    from app.data.storage.mongo.collections import get_collection_name

    day = "2026-01-05"
    await isolated_mongo_db[get_collection_name("basic_info", market)].insert_one(
        {"symbol": "LOCAL", "updated_at": day}
    )
    await isolated_mongo_db[get_collection_name("daily_quotes", market)].insert_many([
        {"symbol": "LOCAL", "trade_date": day},
        {"symbol": "LOCAL", "trade_date": "2026-01-09", "period": "weekly"},
    ])
    health = dict(data_source="local", domain="daily_quotes", circuit_state="closed",
                  success_rate_1h=None, total_calls=0)
    await isolated_mongo_db.source_health.insert_one({"market": market, **health})
    config = settings.model_copy(update={f"{market}_UNIFIED_ENABLED": True, f"{market}_STATUS_CHECK_ENABLED": False})
    _register_market_status_checks(paused_scheduler, config=config)
    status = paused_scheduler.get_job(f"{market.lower()}_status_check")
    assert status.next_run_time is None
    assert (await status.func(**status.kwargs))["reason"] == "market_disabled"
    DataInterface.reset_instance()
    try:
        result = await _run_market_status_check(market, config=config)
        assert result == {
            "market": market, "basic_info_count": 1, "daily_quotes_count": 2,
            "latest_basic_info_update": day, "latest_trade_date": day, "source_health": [health],
        }
        assert not await isolated_mongo_db.sync_events.count_documents({})
        assert not await isolated_mongo_db.sync_checkpoints.count_documents({})
    finally:
        DataInterface.reset_instance()
    assert paused_scheduler.state == STATE_PAUSED


@pytest.mark.parametrize("market", ["HK", "US"])
@pytest.mark.parametrize("action", ["resume", "trigger"])
@pytest.mark.parametrize("domain", ["daily_quotes", "basic_info", "basic_info_sync", "status_check"])
async def test_cannot_revive_old_jobs(market, action, domain, paused_scheduler, scheduler_engine, isolated_mongo_db):
    config = settings.model_copy(update={f"{market}_UNIFIED_ENABLED": True})
    scheduler_engine._load_all_schedules(config=config)
    _register_market_status_checks(paused_scheduler, config=config)
    service = SchedulerService(paused_scheduler)
    job_id = f"{market.lower()}_{domain}"
    if domain == "basic_info_sync":
        # 旧任务 ID 仍须受总开关保护。只在暂停调度器上将真实域任务登记到旧 ID。
        original = paused_scheduler.get_job(f"{market.lower()}_basic_info")
        paused_scheduler.add_job(original.func, original.trigger, id=job_id, next_run_time=None)
    paused_scheduler.pause_job(job_id)
    assert not is_scheduler_job_enabled(job_id)
    assert await service.get_job(job_id)
    if action == "resume":
        assert not await service.resume_job(job_id)
    else:
        assert not await service.trigger_job(job_id)
    assert paused_scheduler.state == STATE_PAUSED
    assert paused_scheduler.get_job(job_id).next_run_time is None
    assert await isolated_mongo_db.scheduler_executions.count_documents({}) == 0
    history = await service.get_job_history(job_id)
    assert len(history) == 1
    assert history[0]["action"] == action
    assert history[0]["status"] == "failed"
    assert history[0]["error_message"] == "market_disabled"


async def test_cn_and_maintenance_jobs_still_resumable(paused_scheduler, scheduler_engine, isolated_mongo_db):
    scheduler_engine._load_all_schedules()
    service = SchedulerService(paused_scheduler)
    for job_id in ("cn_daily_quotes", "check_zombie_tasks"):
        assert is_scheduler_job_enabled(job_id)
        paused_scheduler.pause_job(job_id)
        assert await service.resume_job(job_id)
        assert paused_scheduler.get_job(job_id).next_run_time is not None
    assert paused_scheduler.state == STATE_PAUSED


@pytest.mark.parametrize("fallback", [False, True], ids=["redis", "memory"])
async def test_consumer_preserves_disabled_markets_before_pop(real_app_redis, caplog, fallback):
    """真实 Redis 及写读失败后的进程内队列均跨实例共享；空域消息不会发起采集。"""
    redis = real_app_redis
    prefix = f"test:refresh:{uuid4().hex}"
    keys = {market: f"{prefix}:{market}" for market in ("CN", "HK", "US")}
    producer = RefreshQueue(key_prefix=prefix)
    consumer = RefreshQueue(key_prefix=prefix)
    owned = []
    try:
        for market, key in keys.items():
            assert RefreshQueue().key_for(market) == f"queue:refresh:{market}"
            if fallback:
                # 用非列表临时键触发真实 WRONGTYPE，不切换应用连接或清理共享队列。
                assert await redis.set(key, prefix, nx=True, ex=120)
            else:
                assert not await redis.exists(key)
            owned.append(key)
            count = 11 if market == "CN" else 1
            for index in range(count):
                await producer.publish_refresh(market, f"{market}-{index}", "")
            if not fallback:
                assert await redis.llen(key) == count
                assert await redis.expire(key, 120)

        assert await consume_refresh_batch(consumer) == 10
        if not fallback:
            assert json.loads(await redis.lindex(keys["CN"], 0))["symbol"] == "CN-10"
        assert await consume_refresh_batch(consumer) == 1
        assert await consume_refresh_batch(consumer) == 0
        assert await consumer.pop_refresh("CN") is None
        if fallback:
            # 读操作会留下 WRONGTYPE 记录，可区分出队前拦截与取出再放回。
            reads = [line for line in caplog.messages if "读取" in line and "WRONGTYPE" in line]
            assert reads and all(keys["CN"] in line for line in reads)
        for market in ("HK", "US"):
            if not fallback:
                assert await redis.llen(keys[market]) == 1
            assert await consumer.pop_refresh(market) == {"market": market, "symbol": f"{market}-0", "domain": ""}
            assert await consumer.pop_refresh(market) is None
        if fallback:
            assert await redis.mget(owned) == [prefix] * 3
            assert any("写入" in line and "WRONGTYPE" in line for line in caplog.messages)
    finally:
        if owned:
            await redis.delete(*owned)


@pytest.mark.parametrize(("market", "symbol"), [("HK", "00700"), ("US", "AAPL")])
async def test_disabled_market_blocks_refresh_and_dispatch(market, symbol, isolated_mongo_db):
    """覆盖显式强刷、读缺失自动补数、门面手动同步与底层派发，均不调用来源。"""
    from app.data.core.interface import DataInterface
    from app.data.core.market import is_market_sync_enabled
    from app.data.processor.fallback_router import FallbackRouter

    assert not is_market_sync_enabled(market)
    di = DataInterface()
    result = await di.refresh(market, symbol, ["daily_quotes"], force=True)
    assert result.status == "skipped" and result.error == "market_disabled"
    assert result.domains["daily_quotes"].error == "market_disabled"
    result = await di.read(market, "daily_quotes", symbol, auto_refresh=True)
    assert result["data"] == []
    assert result["refresh"]["error"] == "market_disabled"
    with pytest.raises(ValueError, match="market_disabled"):
        await di.trigger_sync(market.lower(), "daily_quotes")
    fetched = await FallbackRouter.get_instance().fetch(market, "daily_quotes", symbol)
    assert not fetched.success and fetched.error == "market_disabled" and not fetched.records
    assert not await isolated_mongo_db.sync_events.count_documents({})
    assert not await isolated_mongo_db.sync_checkpoints.count_documents({})


@pytest.mark.parametrize("action", ["resume", "trigger"])
async def test_scheduler_endpoint_explains_disabled_market(action, paused_scheduler, admin_client):
    """从管理接口触发关闭市场的旧任务时，客户端能获知拒绝原因。"""
    from app.services import scheduler_service

    previous = scheduler_service._scheduler_instance, scheduler_service._scheduler_service
    try:
        scheduler_service.set_scheduler_instance(paused_scheduler)
        scheduler_service._scheduler_service = None
        response = await admin_client.post(f"/api/scheduler/jobs/hk_basic_info_sync/{action}")
        assert response.status_code == 400
        assert "未启用" in response.text
    finally:
        scheduler_service._scheduler_instance, scheduler_service._scheduler_service = previous


async def test_memory_refresh_waiting_for_redis_recovery(real_app_redis):
    """入队时 Redis 失败、消费时已恢复，遗留进程消息仍可被同一市场的消费器读取。"""
    from app.data.storage.redis.pubsub import RefreshQueue

    prefix = f"queue:test:{uuid4().hex}"
    writer = RefreshQueue(key_prefix=prefix)
    reader = RefreshQueue(key_prefix=prefix)
    key = writer.key_for("CN")
    assert await real_app_redis.set(key, prefix, nx=True, ex=30)
    try:
        await writer.publish_refresh("CN", "000001", "basic_info")
        assert await real_app_redis.get(key) == prefix
        await real_app_redis.delete(key)
        assert await reader.pop_refresh("CN") == {"market": "CN", "symbol": "000001", "domain": "basic_info"}
        assert await reader.pop_refresh("CN") is None
    finally:
        await real_app_redis.delete(key)
