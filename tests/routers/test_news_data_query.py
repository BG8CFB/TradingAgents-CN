"""使用实际 API 与两种发布时间存储口径验证工作台和个股新闻查询。"""

from datetime import timedelta

import pytest

from app.data.core.as_of import normalize_timestamp
from app.utils.time_utils import now_utc
from tests.routers.test_sync_market_routes import _hold_lock


@pytest.fixture
async def latest_news(isolated_mongo_db):
    now = now_utc()
    await isolated_mongo_db.stock_news.insert_many([
        {"symbol": "000001", "title": "旧记录", "publish_time": now - timedelta(hours=2)},
        {"symbol": "000001", "title": "标准记录", "publish_time": normalize_timestamp(now - timedelta(minutes=5))},
        {"symbol": "000001", "title": "未发布", "publish_time": now + timedelta(minutes=10)},
        {"symbol": "000001", "title": "已超期", "publish_time": normalize_timestamp(now - timedelta(days=2))},
    ])


async def test_latest_news_counts_both_formats_before_limit(user_client, latest_news):
    body = (await user_client.get("/api/news/latest", params={"limit": 1, "hours_back": 24})).json()
    assert body["success"] is True
    assert body["data"]["total_count"] == 2
    assert [row["title"] for row in body["data"]["news"]] == ["标准记录"]
    market = (await user_client.get("/api/news/latest?symbol=")).json()
    assert [row["title"] for row in market["data"]["news"]] == ["标准记录", "旧记录"]


async def test_news_query_uses_normalized_stock_and_local_data(user_client, latest_news):
    async with _hold_lock("lock:CN:news:000001"):
        body = (await user_client.get("/api/news/query/000001.SZ?limit=1")).json()
    assert body["success"] is True
    data = body["data"]
    assert data["symbol"] == "000001" and data["total_count"] == 2
    assert data["data_source"] == data["status"] == "database"
    assert [row["title"] for row in data["news"]] == ["标准记录"]


async def test_news_query_does_not_call_locked_refresh_realtime(user_client):
    async with _hold_lock("lock:CN:news:000002"):
        body = (await user_client.get("/api/news/query/000002")).json()
    assert body["success"] is True and "正在刷新" in body["message"]
    data = body["data"]
    assert data["status"] == "already_running" and data["data_source"] is None
    assert data["news"] == [] and data["total_count"] == 0
