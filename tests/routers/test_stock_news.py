"""股票详情新闻卡片的真实 HTTP、新闻窗口与公告索引回归。"""

from datetime import timedelta

import pytest

from app.data.core.as_of import normalize_timestamp
from app.utils.time_utils import now_utc
from tests.routers.test_sync_market_routes import _hold_lock


@pytest.fixture
async def stock_feed(isolated_mongo_db):
    """一份公告被语料与公告索引同时收录，另一份只在公告索引存在。"""
    now = now_utc()
    today = normalize_timestamp(now)[:10]
    yesterday = normalize_timestamp(now - timedelta(days=1))[:10]
    await isolated_mongo_db.stock_news.insert_many([
        {"symbol": "300750", "title": "研究进展", "source": "财经报", "publish_time": now - timedelta(minutes=40)},
        {"symbol": "300750", "title": "半年报", "type": "announcement", "data_source": "akshare",
         "publish_time": normalize_timestamp(now - timedelta(minutes=2)), "url": "https://example.org/annual"},
        {"symbol": "300750", "title": "未发布", "publish_time": now + timedelta(minutes=1)},
        {"symbol": "300750", "title": "旧文", "publish_time": now - timedelta(days=8)},
        {"symbol": "000001", "title": "其他股票", "publish_time": now - timedelta(minutes=3)},
    ])
    await isolated_mongo_db.stock_announcements.insert_many([
        {"symbol": "300750", "title": "半年报", "announce_date": today, "announcement_id": "1",
         "url": "https://example.org/annual"},
        {"symbol": "300750", "title": "审议结果", "announce_date": yesterday, "announcement_id": "2",
         "data_source": "akshare", "summary": "审议通过"},
        {"symbol": "300750", "title": "旧公告", "announce_date": "2018-01-02", "announcement_id": "3"},
        {"symbol": "300750", "title": "未来公告", "announce_date": "2099-12-31", "announcement_id": "4"},
    ])


async def test_stock_news_respects_window_deduplicates_and_preserves_precision(user_client, stock_feed):
    body = (await user_client.get("/api/stocks/300750.SZ/news?days=3")).json()
    assert body["success"]
    data = body["data"]
    assert data["symbol"] == "300750"
    assert data["source"] == data["status"] == "database"
    assert [(row["title"], row["type"]) for row in data["items"]] == [
        ("半年报", "announcement"), ("研究进展", "news"), ("审议结果", "announcement")
    ]
    assert data["items"][0]["source"] == "akshare"
    assert data["items"][1]["source"] == "财经报"
    assert len(data["items"][-1]["time"]) == 10
    assert data["items"][-1]["summary"] == "审议通过"


async def test_excluding_announcements_happens_before_limit(user_client, stock_feed):
    data = (await user_client.get("/api/stocks/300750/news?days=3&include_announcements=false&limit=1")).json()["data"]
    assert [item["title"] for item in data["items"]] == ["研究进展"]


async def test_stock_page_explains_busy_news_refresh_and_retains_announcements(user_client, isolated_mongo_db):
    await isolated_mongo_db.stock_announcements.insert_one({
        "symbol": "300750", "announcement_id": "local", "title": "本地公告",
        "announce_date": normalize_timestamp(now_utc())[:10],
    })
    async with _hold_lock("lock:CN:news:300750"):
        data = (await user_client.get("/api/stocks/300750/news")).json()["data"]
    assert data["status"] == "already_running"
    assert data["source"] == "database"
    assert [item["title"] for item in data["items"]] == ["本地公告"]


@pytest.mark.parametrize("params", ["days=0", "limit=0", "limit=-1"])
async def test_news_window_requires_positive_limits(user_client, stock_feed, params):
    assert (await user_client.get("/api/stocks/300750/news?" + params)).status_code == 422
