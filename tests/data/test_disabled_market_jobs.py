"""关闭市场时，旧队列与管理操作都不能重新启动采集。"""

import asyncio
from uuid import uuid4

import pytest
from apscheduler.schedulers.base import STATE_PAUSED

from app.core.config import settings
from app.data.scheduler.refresh_consumer import refresh_queue_consumer_loop
from app.services.scheduler_service import SchedulerService, is_scheduler_job_enabled
from app.worker.scheduler_setup import _register_hk_auxiliary_jobs, _register_us_auxiliary_jobs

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


async def test_disabled_markets_register_no_auxiliary_jobs(paused_scheduler):
    _register_hk_auxiliary_jobs(paused_scheduler)
    _register_us_auxiliary_jobs(paused_scheduler)
    assert not paused_scheduler.get_jobs()


@pytest.mark.parametrize("market", ["HK", "US"])
async def test_auxiliary_jobs_follow_market_then_individual_switches(market, paused_scheduler):
    config = settings.model_copy(
        update={
            "HK_UNIFIED_ENABLED": market == "HK",
            "US_UNIFIED_ENABLED": market == "US",
            "HK_BASIC_INFO_SYNC_ENABLED": True,
            "US_BASIC_INFO_SYNC_ENABLED": True,
            f"{market}_DAILY_QUOTES_SYNC_ENABLED": False,
            f"{market}_STATUS_CHECK_ENABLED": True,
        }
    )
    _register_hk_auxiliary_jobs(paused_scheduler, config=config)
    _register_us_auxiliary_jobs(paused_scheduler, config=config)
    jobs = {job.id: job for job in paused_scheduler.get_jobs()}
    prefix = market.lower()
    assert set(jobs) == {f"{prefix}_basic_info_sync", f"{prefix}_daily_quotes_sync", f"{prefix}_status_check"}
    assert jobs[f"{prefix}_basic_info_sync"].next_run_time is not None
    assert jobs[f"{prefix}_daily_quotes_sync"].next_run_time is None
    assert jobs[f"{prefix}_status_check"].next_run_time is not None
    assert paused_scheduler.state == STATE_PAUSED


@pytest.mark.parametrize("market", ["HK", "US"])
@pytest.mark.parametrize("action", ["resume", "trigger"])
@pytest.mark.parametrize("domain", ["daily_quotes", "basic_info_sync"])
async def test_cannot_revive_old_jobs(market, action, domain, paused_scheduler, scheduler_engine, isolated_mongo_db):
    config = settings.model_copy(update={f"{market}_UNIFIED_ENABLED": True})
    scheduler_engine._load_all_schedules(config=config)
    _register_hk_auxiliary_jobs(paused_scheduler, config=config)
    _register_us_auxiliary_jobs(paused_scheduler, config=config)
    service = SchedulerService(paused_scheduler)
    job_id = f"{market.lower()}_{domain}"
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


async def test_consumer_preserves_disabled_markets_before_pop():
    """使用未连接 Redis 时的进程内真实队列；空域消息即使被误取也不会触发采集。"""
    from app.core.redis_client import get_optional_redis
    from app.data.storage.redis.pubsub import RefreshQueue, _memory_queues

    assert get_optional_redis() is None
    markets = ("CN", "HK", "US")
    assert not any(_memory_queues.get(f"queue:refresh:{market}") for market in markets)
    queue = RefreshQueue()
    symbol = uuid4().hex
    for market in markets:
        await queue.publish_refresh(market, symbol, "")
    consumer = asyncio.create_task(refresh_queue_consumer_loop())
    try:
        await asyncio.sleep(0)
    finally:
        consumer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await consumer
        remaining = {market: await queue.pop_refresh(market) for market in markets}
    assert remaining["CN"] is None
    for market in ("HK", "US"):
        assert remaining[market] == {"market": market, "symbol": symbol, "domain": ""}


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
