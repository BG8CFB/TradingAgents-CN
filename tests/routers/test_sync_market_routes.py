"""通过真实认证和独立 MongoDB 验证港美同步路由，持锁时禁止进入上游采集。"""

import asyncio
from contextlib import asynccontextmanager

import pytest

from app.data.core.interface import DataInterface
from app.data.scheduler.engine import SchedulerEngine
from app.data.scheduler.jobs.hk import register_hk_jobs
from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo
from app.data.storage.redis.client import get_redis
from app.data.storage.redis.locks import DistributedLock


@pytest.fixture(autouse=True)
def _isolated_scheduler():
    """隔离调度器单例，避免继承其他用例的定时任务、依赖图或同步回调。"""
    previous = SchedulerEngine.get_instance()
    SchedulerEngine._instance = None
    DataInterface.reset_instance()
    try:
        yield
    finally:
        SchedulerEngine._instance = previous
        DataInterface.reset_instance()


@asynccontextmanager
async def _hold_lock(key):
    # ASGI 客户端不启动应用生命周期。固定使用原生进程内锁，避免 Redis 断连时切换锁后端。
    if get_redis() is not None:
        pytest.fail("本用例需要独立的进程内锁，已连接 Redis 时不允许提交刷新或同步")
    holder = DistributedLock(key, ttl=120)
    if not await holder.acquire():
        pytest.fail(f"未能预先持有 {key}，停止提交")
    try:
        async with asyncio.timeout(30):
            yield
    finally:
        await holder.release()


@pytest.mark.parametrize(
    ("market", "symbol", "force"),
    [("HK", "00700", False), ("US", "AAPL", True)],
)
async def test_refresh_endpoint_returns_200(admin_client, isolated_mongo_db, market, symbol, force):
    """即使强制刷新，也要在股票锁被占用时跳过该域，返回完整状态。"""
    async with _hold_lock(f"lock:{market}:daily_quotes:{symbol}"):
        resp = await admin_client.post(
            f"/api/{market.lower()}/data/refresh/{symbol}",
            json={"domains": ["daily_quotes"], "force": force},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    data = body["data"]
    assert data["symbol"] == symbol
    assert data["status"] == "skipped"
    assert data["duration_ms"] >= 0
    assert set(data["domains"]) == {"daily_quotes"}
    domain = data["domains"]["daily_quotes"]
    assert domain["status"] == "skipped"
    assert domain["records"] == 0
    assert domain["data_source"] is None
    assert await isolated_mongo_db.sync_checkpoints.count_documents({}) == 0


@pytest.mark.parametrize(("market", "symbol"), [("hk", "00700"), ("us", "AAPL")])
async def test_refresh_requires_admin(user_client, market, symbol):
    """普通用户即使只传空域列表，也不能触发管理员刷新。"""
    response = await user_client.post(f"/api/{market}/data/refresh/{symbol}", json={"domains": []})
    assert response.status_code == 403


@pytest.mark.parametrize("market", ["hk", "us"])
async def test_sync_status_returns_200(admin_client, market):
    resp = await admin_client.get(f"/api/{market}/data/sync/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["data"]["items"] == []
    assert body["data"]["total"] == 0
    assert isinstance(body["data"]["running"], list)


async def test_sync_status_with_domain_filter(admin_client):
    """相同市场的其他域、相同域的其他市场均不能出现在筛选结果中。"""
    repo = MetadataRepo()
    for market, domain in [("HK", "daily_quotes"), ("HK", "news"), ("US", "daily_quotes")]:
        await repo.update_checkpoint(market, domain, "akshare", "2026-09-11", 3)

    resp = await admin_client.get("/api/hk/data/sync/status?domain=daily_quotes")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["total"] == len(data["items"]) == 1
    row = data["items"][0]
    assert (row["market"], row["domain"]) == ("HK", "daily_quotes")


async def test_trigger_via_scheduler_engine_returns_immediately(admin_client, isolated_mongo_db):
    """仅注册真实港股任务，不启动定时器；提交后后台任务应在争锁时终止。"""
    engine = SchedulerEngine()
    register_hk_jobs(engine._registry)
    assert not engine.get_scheduler().running
    assert not engine._job_configs

    async with _hold_lock("lock:sync:HK:daily_quotes"):
        try:
            resp = await admin_client.post(
                "/api/hk/data/sync/daily_quotes",
                json={"domain": "daily_quotes", "mode": "full", "source": "akshare"},
            )
        finally:
            # 任务可能已结束。仍在运行时必须等到它写入终态事件才能释放锁。
            await asyncio.gather(
                *(task for task in asyncio.all_tasks() if task.get_name() == "manual_sync_hk_daily_quotes")
            )

    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert "task_id" not in body
    data = body["data"]
    assert data["task_id"] == "HK:daily_quotes"
    assert data["job_id"] == "hk_daily_quotes"
    assert data["mode"] == "full"
    assert data["status"] == "triggered"
    assert data["triggered"] is True
    events = await isolated_mongo_db.sync_events.find({"market": "HK"}).to_list(None)
    assert [(e["domain"], e["event_type"], e["reason"]) for e in events] == [("daily_quotes", "SYNC_SKIPPED", "locked")]
    assert await isolated_mongo_db.sync_checkpoints.count_documents({}) == 0


@pytest.mark.parametrize(
    ("market", "domain", "mode"),
    [
        ("hk", "daily_quotes", "delta"),
        ("us", "daily_quotes", "delta"),
        ("hk", "unknown_domain", "incremental"),
    ],
)
async def test_trigger_invalid_request_rejected(admin_client, isolated_mongo_db, market, domain, mode):
    resp = await admin_client.post(f"/api/{market}/data/sync/{domain}", json={"domain": domain, "mode": mode})
    body = resp.json()
    assert body["success"] is False
    assert body["code"] == 400
    assert await isolated_mongo_db.sync_events.count_documents({}) == 0


@pytest.mark.parametrize("market", ["hk", "us"])
async def test_sync_events_returns_200(admin_client, market):
    resp = await admin_client.get(f"/api/{market}/data/sync/events")
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["data"]["items"] == []
    assert body["data"]["total"] == 0


@pytest.mark.parametrize("params", [{}, {"mode": "incremental"}], ids=["default", "incremental"])
async def test_trigger_fallback_branch_and_sync_events(admin_client, isolated_mongo_db, params):
    """未启动调度引擎时只记录触发事件；同一任务可在港股事件接口回读。"""
    assert SchedulerEngine.get_instance() is None
    assert DataInterface.get_instance()._sync_trigger_callback is None
    resp = await admin_client.post(
        "/api/hk/data/sync/daily_quotes",
        json={"domain": "daily_quotes", **params},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    data = body["data"]
    assert data["task_id"].startswith("sync_HK_daily_quotes_")
    assert data["mode"] == "incremental"
    assert data["triggered"] is True

    resp = await admin_client.get("/api/hk/data/sync/events")
    assert resp.status_code == 200
    events = resp.json()["data"]
    assert events["total"] == len(events["items"]) == 1
    event = events["items"][0]
    assert event["event_type"] == "SYNC_START"
    assert event["domain"] == "daily_quotes"
    assert event["task_id"] == data["task_id"]
    assert await isolated_mongo_db.sync_checkpoints.count_documents({}) == 0
