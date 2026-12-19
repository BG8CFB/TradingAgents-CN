"""通过应用认证、独立 MongoDB 和真实争锁验证新闻同步回执，不访问上游。"""

import asyncio
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.data.core.interface import DataInterface
from app.data.core.result import DomainRefreshResult, RefreshResult
from app.data.scheduler.engine import SchedulerEngine
from app.data.scheduler.jobs.cn import register_cn_jobs
from app.data.scheduler.monitors import SchedulerMonitor
from app.data.storage.redis.locks import DistributedLock
from app.routers.news_data import NewsSyncRequest, _news_response
from app.services.news_data_service import news_refresh_receipt
from tests.routers.test_sync_market_routes import _hold_lock, _isolated_scheduler  # noqa: F401

URL = "/api/news/sync/start"


async def test_news_sync_requires_admin(user_client, isolated_mongo_db):
    response = await user_client.post(URL, json={})
    assert response.status_code == 403
    assert await isolated_mongo_db.sync_events.count_documents({}) == 0


async def test_news_sync_rejects_bad_symbols_and_unsupported_options(admin_client, isolated_mongo_db):
    values = ("", "   ", "AAPL", "00700.HK", "000001.N", "000000", "1234567", "１２３４５６")
    invalid = [{"symbol": value} for value in values]
    invalid += [{"data_sources": ["akshare"]}, {"hours_back": 24}, {"max_news_per_source": 50}, {"force": True}]
    for payload in invalid:
        # 先验证入口模型会拒绝。避免无效股票代码在回归时进入真实采集。
        with pytest.raises(ValidationError):
            NewsSyncRequest.model_validate(payload)
        response = await admin_client.post(URL, json=payload)
        assert response.status_code == 422
    # 误把 symbol 放在 URL 上时不能静默执行全市场同步。
    assert (await admin_client.post(URL, params={"symbol": "000001"}, json={})).status_code == 422
    assert await isolated_mongo_db.sync_events.count_documents({}) == 0
    assert await isolated_mongo_db.sync_checkpoints.count_documents({}) == 0


@pytest.mark.parametrize("reason", ["scheduler_unavailable", "dispatch_failed"])
async def test_market_news_without_dispatch_returns_failure(admin_client, isolated_mongo_db, reason):
    assert SchedulerEngine.get_instance() is None
    if reason == "dispatch_failed":
        assert SchedulerEngine()._registry.get_job("news", "CN") is None
    response = await admin_client.post(URL, json={})
    body = response.json()
    assert body["success"] is False and body["code"] == 503
    assert "重试" in body["message"]
    assert body["data"] == {
        "market": "CN", "domain": "news", "sync_type": "market", "symbol": None,
        "status": "failed", "reason": reason, "triggered": False,
    }
    events = await isolated_mongo_db.sync_events.find({}).to_list(None)
    assert [(e["market"], e["domain"], e["event_type"], e["reason"]) for e in events] == [
        ("CN", "news", "SYNC_SKIPPED", reason)
    ]


@pytest.mark.parametrize("running", [True, False])
async def test_market_news_reports_real_scheduler_state(admin_client, isolated_mongo_db, running):
    engine = SchedulerEngine()
    register_cn_jobs(engine._registry)
    assert not engine.get_scheduler().running and not engine._job_configs
    monitor = SchedulerMonitor()
    async with _hold_lock("lock:sync:CN:news"):
        if running:
            monitor._monitor_interval = 0.05
            monitor.start(engine.get_scheduler())
            monitor.on_task_start("CN", "news")
        try:
            body = (await admin_client.post(URL, json={"symbol": None})).json()
        finally:
            await asyncio.gather(*(task for task in asyncio.all_tasks() if task.get_name() == "manual_sync_cn_news"))
            if running:
                monitor.on_task_complete("CN", "news", success=True)
                monitor.stop()
    assert body["success"] is True
    data = body["data"]
    assert data["status"] == ("already_running" if running else "triggered")
    assert data["triggered"] is True
    assert (data["task_id"], data["job_id"]) == ("CN:news", "cn_news")
    assert data["sync_type"] == "market" and data["symbol"] is None
    assert ("正在执行" if running else "已提交") in body["message"]
    events = await isolated_mongo_db.sync_events.find({}).to_list(None)
    assert [(e["domain"], e["event_type"], e["reason"]) for e in events] == (
        [] if running else [("news", "SYNC_SKIPPED", "locked")]
    )
    assert await isolated_mongo_db.sync_checkpoints.count_documents({}) == 0


async def test_stock_news_lock_does_not_report_a_second_refresh(admin_client, isolated_mongo_db):
    async with _hold_lock("lock:CN:news:000001"):
        body = (await admin_client.post(URL, json={"symbol": " sz000001 "})).json()
    assert body["success"] is True
    assert "本次未执行" in body["message"]
    data = body["data"]
    assert data["sync_type"] == "stock" and data["symbol"] == "000001"
    assert data["status"] == "already_running" and data["triggered"] is False
    assert "task_id" not in data and "job_id" not in data
    assert await isolated_mongo_db.sync_checkpoints.count_documents({}) == 0
    assert await isolated_mongo_db.sync_events.count_documents({}) == 0


async def test_stock_news_preserves_domain_timeout(isolated_mongo_db, real_app_redis):
    """实际刷新等锁超时后，跨域摘要为 failed，接口仍应准确返回超时。"""
    symbol = f"60{uuid4().int % 10000:04d}"
    key = f"lock:CN:news:{symbol}"
    lock = DistributedLock(key, ttl=60)
    assert await lock.acquire()
    try:
        assert await real_app_redis.get(key) is not None
        result = await DataInterface.get_instance().refresh(
            "CN", symbol, domains=["news"], force=True, overall_timeout=0.05,
        )
        assert await real_app_redis.get(key) is not None
        assert result.status == "failed" and result.domains["news"].status == "timeout"
        body = _news_response(**news_refresh_receipt(result))
        assert body["success"] is False and body["code"] == 504
        assert body["data"]["status"] == "timeout" and "超时" in body["message"]
        assert "error" not in body["data"] and "task_id" not in body["data"]
        assert await isolated_mongo_db.sync_checkpoints.count_documents({}) == 0
    finally:
        await lock.release()


@pytest.mark.parametrize(
    ("state", "count", "success", "message"),
    [
        ("refreshed", 3, True, "已写入 3 条"),
        ("refreshed", 0, True, "无新增数据"),
        ("fresh", 0, True, "无新增数据"),
        ("no_data", 0, True, "无新增数据"),
        ("skipped", 0, False, "已跳过"),
        ("failed", 0, False, "失败"),
    ],
)
def test_stock_news_receipt_contract(state, count, success, message):
    """只验证结果结构的转换，不调用采集器。未知跳过原因不得提示同域正在刷新。"""
    news = DomainRefreshResult(domain="news", status=state, record_count=count)
    if not success:
        news.error = "内部诊断"
    result = RefreshResult(symbol="600000", market="CN", domains={"news": news})
    result.compute_status()
    body = _news_response(**news_refresh_receipt(result))
    assert body["success"] is success
    assert message in body["message"] and "内部诊断" not in str(body)
    data = body["data"]
    assert data["status"] == state and data["triggered"] is success
    assert "task_id" not in data and "job_id" not in data
    if success:
        assert data["records"] == count
    else:
        assert body["code"] == 503 and "重试" in body["message"]
