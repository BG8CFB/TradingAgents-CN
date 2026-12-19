"""验证新闻发布时间在不同存储类型、时区下共用同一筛选窗口。"""

from datetime import datetime, timedelta, timezone

import pytest

from app.data.core.interface import DataInterface
from app.data.storage.mongo.index_definitions import INDEX_DEFINITIONS
from app.services.news_data_service import NewsDataService, NewsQueryParams


@pytest.fixture
async def window(isolated_mongo_db):
    coll = isolated_mongo_db.stock_news
    for keys, unique in INDEX_DEFINITIONS["news"]:
        await coll.create_index(keys, unique=unique)
    start = datetime(2026, 1, 1, 15, 59, tzinfo=timezone.utc)
    end = start + timedelta(minutes=3)
    rows = [
        ("early", {"publish_time": start - timedelta(milliseconds=1)}),
        ("a", {"publish_time": start}),
        ("b", {"publish_time": "2026-01-02 00:00:00"}),
        ("c", {"publish_time": "2026-01-01T16:00:00Z"}),
        ("d", {"publish_ts": (start + timedelta(minutes=2)).timestamp()}),
        ("e", {"publish_time": "2026-01-02 00:02:00", "type": "announcement"}),
        ("late", {"publish_time": "2026-01-02 00:02:01"}),
        ("invalid", {"publish_time": "2026-01-02 XX", "publish_ts": end.timestamp()}),
        ("other", {"symbol": "600000", "publish_time": end}),
    ]
    await coll.insert_many([
        {"_id": key, "symbol": "000001", "title": key, "content_hash": key, **fields} for key, fields in rows
    ])
    return start, end


@pytest.mark.parametrize("order", [1, -1])
async def test_news_range_and_order_before_paging(window, order):
    start, end = window
    service = NewsDataService()
    params = NewsQueryParams(symbol="000001", start_time=start, end_time=end, limit=2, sort_order=order)
    seen = []
    for skip in (0, 2, 4, 6):
        params.skip = skip
        page = await service.query_news(params, include_total=True)
        assert page["total"] == 5
        assert len(page["items"]) == min(max(5 - skip, 0), 2)
        seen.extend(page["items"])
    assert [row["title"] for row in seen] == list("abcde")[::order]
    assert [row["publish_time"] for row in seen] == [
        "2026-01-01 23:59:00", "2026-01-02 00:00:00", "2026-01-02 00:00:00",
        "2026-01-02 00:01:00", "2026-01-02 00:02:00",
    ][::order]
    assert all("_id" not in row for row in seen)
    params.skip = 2
    assert await service.query_news(params) == seen[2:4]


async def test_news_projection_preserves_temporal_order_without_count(window):
    start, end = window
    result = await DataInterface.get_instance().screen(
        "CN", "news", filters={"publish_time": {"$gte": start, "$lte": end}, "symbol": "000001"},
        projection={"title": 1}, sort=[("publish_time", -1)], skip=1, limit=2, include_total=False,
    )
    assert result == {"total": None, "items": [{"title": "d"}, {"title": "c"}]}


async def test_news_excludes_announcements_before_limit_and_count(window):
    start, end = window
    params = NewsQueryParams(
        symbol="000001", start_time=start, end_time=end, include_announcements=False, limit=1,
    )
    page = await NewsDataService().query_news(params, include_total=True)
    assert page["total"] == 4
    assert [row["title"] for row in page["items"]] == ["d"]


async def test_news_job_and_stock_refresh_use_same_standard_write_path(isolated_mongo_db):
    """在本地走适配、市场任务写入和单股按内容哈希更新，再通过服务读取。"""
    from app.data.scheduler.jobs.cn import CNNewsJob
    from app.data.sources.cn.tushare.adapter import TushareCNAdapter

    rows = TushareCNAdapter().adapt_news([
        {"symbol": "600000", "title": "样本公告", "datetime": datetime(2026, 1, 2, 0, 5), "content": "首发"}
    ])
    doc = rows[0].to_db_doc()
    assert doc["publish_time"] == "2026-01-02 00:05:00"
    assert await CNNewsJob()._write_records([doc]) == 1
    service = DataInterface.get_instance().refresh_service
    assert await service._write_to_mongo([{**doc, "content": "补充"}], "news", "CN") == 1
    assert await isolated_mongo_db.stock_news.count_documents({}) == 1
    params = NewsQueryParams(symbol="600000", start_time=datetime(2026, 1, 1, 16, tzinfo=timezone.utc))
    assert await NewsDataService().query_news(params) == [{**doc, "content": "补充"}]
