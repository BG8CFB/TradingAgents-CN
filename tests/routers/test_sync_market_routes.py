"""通过真实认证和独立 MongoDB 验证三市场路由，持锁时禁止进入上游采集。"""

import asyncio
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone

import pytest

from app.core.config import settings
from app.data.config import load_yaml
from app.data.core.interface import DataInterface
from app.data.core.registry.priority import PriorityConfig
from app.data.scheduler.engine import SchedulerEngine
from app.data.scheduler.jobs.hk import register_hk_jobs
from app.data.scheduler.monitors import SchedulerMonitor
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo
from app.data.storage.redis.client import get_redis
from app.data.storage.redis.locks import DistributedLock


@pytest.fixture(autouse=True)
def _isolated_scheduler():
    """隔离调度器及监控单例，避免继承其他用例的任务或运行状态。"""
    previous = SchedulerEngine.get_instance()
    previous_monitor = SchedulerMonitor._instance
    SchedulerEngine._instance = None
    SchedulerMonitor._instance = None
    DataInterface.reset_instance()
    try:
        yield
    finally:
        SchedulerEngine._instance = previous
        SchedulerMonitor._instance = previous_monitor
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


@contextmanager
def _enabled_market(market):
    """只在持锁或无执行器的独立测试进程内启用当前市场，并还原初值。"""
    if market == "CN":
        yield
        return
    key = f"{market.upper()}_UNIFIED_ENABLED"
    previous = getattr(settings, key)
    try:
        setattr(settings, key, True)
        yield
    finally:
        setattr(settings, key, previous)


@pytest.mark.parametrize(("market", "symbol"), [("HK", "00700"), ("US", "AAPL")])
@pytest.mark.parametrize("operation", ["refresh", "sync"])
async def test_market_disabled_never_starts_collection(admin_client, isolated_mongo_db, market, symbol, operation):
    assert SchedulerEngine.get_instance() is None
    base = f"/api/{market.lower()}/data"
    if operation == "refresh":
        async with _hold_lock(f"lock:{market}:daily_quotes:{symbol}"):
            resp = await admin_client.post(
                f"{base}/refresh/{symbol}", json={"domains": ["daily_quotes"], "force": True}
            )
    else:
        resp = await admin_client.post(f"{base}/sync/daily_quotes", json={"domain": "daily_quotes"})
    body = resp.json()
    assert resp.status_code == 200
    assert body["success"] is False
    assert body["code"] == 400
    assert market in body["message"] and "未启用" in body["message"]
    data = body["data"]
    assert data["market"] == market
    if operation == "refresh":
        assert data["symbol"] == symbol
    else:
        assert data["domain"] == "daily_quotes"
    assert data["status"] == data["reason"] == "market_disabled"
    assert data["triggered"] is False
    assert await isolated_mongo_db.sync_events.count_documents({}) == 0
    assert await isolated_mongo_db.sync_checkpoints.count_documents({}) == 0


@pytest.mark.parametrize(("market", "symbol"), [("HK", "00700"), ("US", "AAPL")])
async def test_stock_and_freshness_are_read_only(user_client, isolated_mongo_db, market, symbol):
    """存量资料和过期行情仍可查看，不应因读请求排队补数。"""
    from app.data.storage.redis.pubsub import _memory_queues

    assert get_redis() is None
    queue_key = f"queue:refresh:{market}"
    before = list(_memory_queues.get(queue_key, []))
    old = datetime(2024, 1, 3, tzinfo=timezone.utc)
    info = isolated_mongo_db[get_collection_name("basic_info", market)]
    quotes = isolated_mongo_db[get_collection_name("daily_quotes", market)]
    await info.insert_one({"symbol": symbol, "name": symbol, "updated_at": old})
    await quotes.insert_many(
        [
            {"symbol": symbol, "trade_date": day, "period": "daily", "updated_at": old}
            for day in ("2024-01-02", "2024-01-03")
        ]
    )
    base = f"/api/{market.lower()}/data"
    basic = (await user_client.get(f"{base}/stock/{symbol}?domain=basic_info")).json()
    row = basic["data"]["basic_info"]
    assert row["total"] == len(row["items"]) == 1
    assert row["items"][0]["symbol"] == symbol
    daily = (await user_client.get(f"{base}/stock/{symbol}?domain=daily_quotes&page_size=1")).json()
    series = daily["data"]["daily_quotes"]
    assert series["total"] == 2
    assert [item["trade_date"] for item in series["items"]] == ["2024-01-03"]
    status = (await user_client.get(f"{base}/refresh/{symbol}/status")).json()["data"]
    assert status["symbol"] == symbol
    assert status["domains"]["basic_info"] == "stale"
    assert status["domains"]["daily_quotes"] == "stale"
    assert status["domains"]["daily_indicators"] == "unknown"
    assert _memory_queues.get(queue_key, []) == before
    assert await isolated_mongo_db.sync_events.count_documents({}) == 0


@pytest.fixture
def priority_config():
    """执行侧跨实例共享缓存，切换临时数据库时隔离三市场。"""
    config = PriorityConfig()
    markets = ("CN", "HK", "US")
    for market in markets:
        config.invalidate_cache(market)
    try:
        yield config
    finally:
        for market in markets:
            config.invalidate_cache(market)


@pytest.mark.parametrize("market", ["CN", "HK", "US"])
async def test_saved_priority_is_visible_in_source_config(admin_client, isolated_mongo_db, priority_config, market):
    """写入独立库的优先级应覆盖同市场默认值，保留可同步能力清单。"""
    from app.data.core.registry.capability import CapabilityRegistry
    from app.data.scheduler.jobs import registered_domains

    base = f"/api/{market.lower()}/data"
    domain = "daily_quotes"
    registry = CapabilityRegistry()
    sources = registry.get_available_sources(domain, market=market)
    assert sources
    priority = [sources[-1]]
    before = (await admin_client.get(f"{base}/source-config")).json()["data"]
    assert before["priorities"][domain] != priority
    default = load_yaml("default_priorities.yaml")[market][domain]
    assert before["priorities"][domain] == default
    assert await priority_config.get_priority(market, domain) == default
    # 旧文档顶层的 sources 仍可查看，再保存后以 value.sources 为准。
    legacy = [sources[0]]
    assert legacy != priority
    await isolated_mongo_db.system_configs.insert_one(
        {
            "config_type": "data_source_priority",
            "market": market,
            "domain": domain,
            "config_key": "default",
            "sources": legacy,
        }
    )
    old = (await admin_client.get(f"{base}/source-config")).json()["data"]
    assert old["priorities"][domain] == legacy
    assert await priority_config.get_priority(market, domain) == legacy
    response = await admin_client.put(f"{base}/config/priority/{domain}", json={"priority": priority})
    assert response.json()["success"] is True
    # 不经过管理页二次读库，直接验证 FallbackRouter 使用的优先级和排序。
    effective = await priority_config.get_priority(market, domain)
    assert effective == priority
    assert registry.get_ordered_sources(market, domain, user_priority=effective)[0] == priority[0]
    effective.clear()
    assert await PriorityConfig().get_priority(market, domain) == priority
    stored = await isolated_mongo_db.system_configs.find_one(
        {"config_type": "data_source_priority", "market": market, "domain": domain}
    )
    assert stored["value"]["sources"] == priority
    saved = (await admin_client.get(f"{base}/source-config")).json()["data"]
    assert saved["syncable_domains"] == registered_domains(market)
    assert saved["priorities"][domain] == priority
    reset = await admin_client.put(f"{base}/config/priority/{domain}", json={"priority": []})
    assert reset.json()["success"] is True
    assert await priority_config.get_priority(market, domain) == default
    current = (await admin_client.get(f"{base}/source-config")).json()["data"]
    assert current["priorities"][domain] == default


async def test_priority_key_date_and_market_precedence(admin_client, isolated_mongo_db, priority_config):
    """旧记录按时间取最新，显式 default 先于旧键，其他配置不参与排序。"""
    domain = "daily_quotes"
    cn = {"config_type": "data_source_priority", "domain": domain, "market": "CN"}
    hk = {**cn, "market": "HK"}
    older = "2025-01-01T08:00:00+08:00"
    newer = datetime(2025, 1, 1, 1, tzinfo=timezone.utc)
    await isolated_mongo_db.system_configs.insert_many(
        [
            {**cn, "config_key": "custom", "sources": ["baostock"]},
            {**cn, "updated_at": "2026-01-01", "sources": ["tushare"]},
            {**cn, "config_key": "default", "updated_at": newer, "value": {"sources": ["akshare"]}},
            {**cn, "config_key": "default", "updated_at": older, "sources": ["baostock"]},
            {**cn, "domain": "basic_info", "updated_at": "2025-01-01T01:00:00.555999Z", "sources": ["akshare"]},
            {**cn, "domain": "basic_info", "updated_at": "2025-01-01T01:00:00.555001Z", "sources": ["baostock"]},
            {**hk, "updated_at": newer, "sources": ["yfinance_hk"]},
            {**hk, "config_key": None, "updated_at": "2025-01-01T10:00:00.123456+08:00", "sources": ["akshare_hk"]},
            {**cn, "market": "US", "config_key": "custom", "sources": ["finnhub"]},
        ]
    )
    di = DataInterface.get_instance()
    assert (await di.get_config("CN", domain))["value"]["sources"] == ["akshare"]
    # ISO 旧记录可相差不到一毫秒，不能截成 BSON 毫秒后按插入顺序取值。
    assert (await di.get_config("CN", "basic_info"))["sources"] == ["akshare"]
    assert (await di.get_config("HK", domain))["sources"] == ["akshare_hk"]
    assert await di.get_config("US", domain) is None
    expected = {"CN": ["akshare"], "HK": ["akshare_hk"], "US": load_yaml("default_priorities.yaml")["US"][domain]}
    for market, sources in expected.items():
        assert await priority_config.get_priority(market, domain) == sources
        result = (await admin_client.get(f"/api/{market.lower()}/data/source-config")).json()["data"]
        assert result["priorities"][domain] == sources
        assert set(result["priorities"]) == set(result["capability_matrix"])
    # 写入新格式的显式重置后，不能重新读到仍存在的旧键。
    reset = await admin_client.put(f"/api/hk/data/config/priority/{domain}", json={"priority": []})
    assert reset.json()["success"] is True
    assert await priority_config.get_priority("HK", domain) == load_yaml("default_priorities.yaml")["HK"][domain]
    assert await priority_config.get_priority("CN", domain) == expected["CN"]


async def test_priority_read_failure_is_not_cached_as_configuration(admin_client, isolated_mongo_db, priority_config):
    """真实 MongoDB 视图转换失败后，管理页报错，执行侧降级且恢复后立即重读。"""
    domain = "daily_quotes"
    row = {"config_type": "data_source_priority", "market": "CN", "domain": domain}
    await isolated_mongo_db.imports.insert_one({**row, "date": "invalid-date", "sources": ["akshare"]})
    await isolated_mongo_db.create_collection(
        "system_configs",
        viewOn="imports",
        pipeline=[{"$match": {"$expr": {"$ne": [{"$toDate": "$date"}, None]}}}],
    )
    body = (await admin_client.get("/api/cn/data/source-config")).json()
    assert body["success"] is False and body["code"] == 500 and body["data"] is None
    assert await priority_config.get_priority("CN", domain) == load_yaml("default_priorities.yaml")["CN"][domain]
    await isolated_mongo_db.imports.update_one(row, {"$set": {"date": "2025-01-01"}})
    assert await priority_config.get_priority("CN", domain) == ["akshare"]
    await isolated_mongo_db.imports.update_one(row, {"$set": {"sources": ["baostock"]}})
    assert await PriorityConfig().get_priority("CN", domain) == ["akshare"]
    current = (await admin_client.get("/api/cn/data/source-config")).json()["data"]
    assert current["priorities"][domain] == ["baostock"]
    assert await priority_config.get_priority("CN", domain) == ["baostock"]


@pytest.mark.parametrize(("market", "symbol"), [("CN", "000001"), ("HK", "00700"), ("US", "AAPL")])
async def test_quality_check_scope_depends_on_explicit_domain(admin_client, isolated_mongo_db, market, symbol):
    """指定域检查历史缺失，全量巡检仅使用近期窗口和窗口分母。"""
    today = datetime.now(timezone.utc).date()
    quotes = isolated_mongo_db[get_collection_name("daily_quotes", market)]
    await quotes.insert_many(
        [
            {"symbol": symbol, "trade_date": (today - timedelta(days=40)).isoformat()},
            {"symbol": symbol, "trade_date": (today - timedelta(days=1)).isoformat()},
            {"symbol": symbol, "trade_date": today.isoformat(), "close": 10},
        ]
    )
    path = f"/api/{market.lower()}/data/quality/check"
    single = (await admin_client.post(path, params={"domain": "daily_quotes"})).json()["data"]["results"]
    all_domains = (await admin_client.post(path)).json()["data"]["results"]
    assert set(single) == {"daily_quotes"}
    assert len(all_domains) > 1
    exact, recent = single["daily_quotes"], all_domains["daily_quotes"]
    assert exact["total_records"] == recent["total_records"] == 3
    assert "scope" not in exact
    assert recent["scope"] == "recent_30d"
    assert exact["issues"] == [{"type": "missing_field", "field": "close", "count": 2, "percentage": 66.67}]
    assert recent["issues"] == [{"type": "missing_field", "field": "close", "count": 1, "percentage": 50.0}]


@pytest.mark.parametrize(
    ("market", "symbol", "force"),
    [("HK", "00700", False), ("US", "AAPL", True)],
)
async def test_refresh_endpoint_returns_200(admin_client, isolated_mongo_db, market, symbol, force):
    """即使强制刷新，也要在股票锁被占用时跳过该域，返回完整状态。"""
    async with _hold_lock(f"lock:{market}:daily_quotes:{symbol}"):
        with _enabled_market(market):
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


@pytest.mark.parametrize("market", ["cn", "hk", "us"])
async def test_sync_status_returns_200(admin_client, market):
    resp = await admin_client.get(f"/api/{market}/data/sync/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["data"]["market_sync_enabled"] is (market == "cn")
    assert body["data"]["items"] == []
    assert body["data"]["total"] == 0
    assert isinstance(body["data"]["running"], list)
    if market != "cn":
        with _enabled_market(market):
            enabled = await admin_client.get(f"/api/{market}/data/sync/status")
            assert enabled.json()["data"]["market_sync_enabled"] is True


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
        with _enabled_market("HK"):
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


async def test_running_domain_is_not_dispatched_twice(admin_client, isolated_mongo_db):
    """监控已登记同域执行时，触发接口回显原任务，不再提交后台任务。"""
    engine = SchedulerEngine()
    register_hk_jobs(engine._registry)
    monitor = SchedulerMonitor()
    # 独立监控实例缩短轮询间隔，stop 时线程能在当前测试内退出。
    monitor._monitor_interval = 0.05
    monitor.start(engine.get_scheduler())
    try:
        async with _hold_lock("lock:sync:HK:daily_quotes"):
            monitor.on_task_start("HK", "daily_quotes")
            try:
                with _enabled_market("HK"):
                    resp = await admin_client.post("/api/hk/data/sync/daily_quotes", json={"domain": "daily_quotes"})
            finally:
                await asyncio.gather(
                    *(task for task in asyncio.all_tasks() if task.get_name() == "manual_sync_hk_daily_quotes")
                )
                monitor.on_task_complete("HK", "daily_quotes", success=True)
    finally:
        monitor.stop()
    body = resp.json()
    assert body["success"] is True
    assert body["data"]["triggered"] is True
    assert body["data"]["status"] == "already_running"
    assert body["data"]["task_id"] == "HK:daily_quotes"
    assert await isolated_mongo_db.sync_events.count_documents({}) == 0


@pytest.mark.parametrize(
    ("market", "domain", "mode"),
    [
        ("hk", "daily_quotes", "delta"),
        ("us", "daily_quotes", "delta"),
        ("hk", "unknown_domain", "incremental"),
    ],
)
async def test_trigger_invalid_request_rejected(admin_client, isolated_mongo_db, market, domain, mode):
    with _enabled_market(market):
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


@pytest.mark.parametrize(
    ("params", "reason", "label"),
    [
        ({}, "scheduler_unavailable", "调度器不可用"),
        ({"mode": "incremental"}, "scheduler_unavailable", "调度器不可用"),
        ({"mode": "full"}, "dispatch_failed", "调度失败"),
    ],
    ids=["default", "incremental", "unregistered"],
)
@pytest.mark.parametrize("market", ["CN", "HK", "US"])
async def test_undispatched_sync_records_skip(admin_client, isolated_mongo_db, params, reason, label, market):
    """未启动引擎或未登记任务时，响应与原始事件保留原因码，事件列表展示对应类别。"""
    assert SchedulerEngine.get_instance() is None
    if reason == "dispatch_failed":
        engine = SchedulerEngine()
        assert not engine.get_scheduler().running
        assert not engine._registry.get_job("daily_quotes", market)
    base = f"/api/{market.lower()}/data"
    with _enabled_market(market):
        resp = await admin_client.post(f"{base}/sync/daily_quotes", json={"domain": "daily_quotes", **params})
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is False
    assert body["code"] == 503
    assert label in body["message"] and "重试" in body["message"]
    data = body["data"]
    assert data["market"] == market
    assert data["domain"] == "daily_quotes"
    assert data["status"] == "failed"
    assert data["reason"] == reason
    assert data["triggered"] is False
    assert "task_id" not in data

    stored = await isolated_mongo_db.sync_events.find({}).to_list(None)
    assert [(row["market"], row["domain"], row["event_type"], row["reason"]) for row in stored] == [
        (market, "daily_quotes", "SYNC_SKIPPED", reason)
    ]
    assert "task_id" not in stored[0]

    resp = await admin_client.get(f"{base}/sync/events")
    assert resp.status_code == 200
    events = resp.json()["data"]
    assert events["total"] == len(events["items"]) == 1
    event = events["items"][0]
    assert event["event_type"] == "SYNC_SKIPPED"
    assert event["reason"] == label
    assert event["domain"] == "daily_quotes"
    assert await isolated_mongo_db.sync_events.count_documents({"event_type": "SYNC_START"}) == 0
    assert await isolated_mongo_db.sync_checkpoints.count_documents({}) == 0
