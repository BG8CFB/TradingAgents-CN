"""check_domain_quality 计数口径：exact 精确 / 全量巡检窗口化。

背景：/quality/check 不带 domain 时逐域调 check_domain_quality，全集的
count_documents（total + 每个必填字段一次无索引条件计数）在大集合上是
多次全表扫描。修复后 total 恒用元数据估算，全量巡检（exact=False）对
时序域的缺失检查限定在近 30 天窗口（走 trade_date 索引）。
"""

import pytest

from app.data.core.interface import DataInterface
from app.data.storage.mongo.collections import get_collection_name

from datetime import date, timedelta

SYMS = ["TESTQC1", "TESTQC2"]


async def _seed(db):
    coll = db[get_collection_name("daily_quotes", "CN")]
    recent = (date.today() - timedelta(days=3)).isoformat()
    old = "2020-01-06"
    docs = [
        # 窗口内：完整行 + 缺 close 行（不同 symbol，主键不冲突）+ 缺 symbol 行
        {"symbol": SYMS[0], "trade_date": recent, "close": 10.0,
         "period": "daily", "data_source": "test"},
        {"symbol": SYMS[1], "trade_date": recent, "period": "daily",
         "data_source": "test"},  # 缺 close
        {"trade_date": recent, "close": 5.0, "data_source": "test"},  # 缺 symbol
        # 窗口外（2020 年）：缺 close / 缺 symbol 各一行
        {"symbol": SYMS[0], "trade_date": old, "period": "daily",
         "data_source": "test"},  # 缺 close
        {"trade_date": old, "close": 5.0, "data_source": "test"},
    ]
    await coll.delete_many({"symbol": {"$in": SYMS}})
    await coll.delete_many({"symbol": {"$exists": False}, "data_source": "test"})
    await coll.insert_many(docs)

    b_coll = db[get_collection_name("basic_info", "CN")]
    await b_coll.delete_many({"symbol": {"$in": SYMS}})
    await b_coll.insert_one({"symbol": SYMS[0], "name": "qc测试",
                             "data_source": "test"})


async def _cleanup(db):
    coll = db[get_collection_name("daily_quotes", "CN")]
    await coll.delete_many({"symbol": {"$in": SYMS}})
    await coll.delete_many({"symbol": {"$exists": False}, "data_source": "test"})
    await db[get_collection_name("basic_info", "CN")].delete_many(
        {"symbol": {"$in": SYMS}})


def _issue(stats, field):
    return next((i for i in stats["issues"]
                 if i["type"] == "missing_field" and i["field"] == field), None)


@pytest.mark.asyncio
async def test_exact_counts_all_rows(real_mongo_db):
    """exact=True：全集精确计数（窗口外的缺失也计入）。"""
    db = real_mongo_db
    await _seed(db)
    try:
        di = DataInterface.get_instance()
        stats = await di.check_domain_quality("CN", "daily_quotes", exact=True)
        assert stats["total_records"] >= 5
        assert "scope" not in stats
        close_issue = _issue(stats, "close")
        sym_issue = _issue(stats, "symbol")
        assert close_issue["count"] == 2  # 窗口内 1 + 窗口外 1
        assert sym_issue["count"] == 2
        assert stats["status"] == "warning"
    finally:
        await _cleanup(db)


@pytest.mark.asyncio
async def test_windowed_counts_recent_30d_only(real_mongo_db):
    """exact=False：时序域缺失检查限定近 30 天窗口，标记 scope。"""
    db = real_mongo_db
    await _seed(db)
    try:
        di = DataInterface.get_instance()
        stats = await di.check_domain_quality("CN", "daily_quotes", exact=False)
        assert stats["scope"] == "recent_30d"
        close_issue = _issue(stats, "close")
        sym_issue = _issue(stats, "symbol")
        assert close_issue["count"] == 1  # 窗口外那行不计
        assert sym_issue["count"] == 1
    finally:
        await _cleanup(db)


@pytest.mark.asyncio
async def test_non_timeseries_domain_stays_exact(real_mongo_db):
    """非时序域（basic_info）在 exact=False 下仍为精确口径（无 scope）。"""
    db = real_mongo_db
    await _seed(db)
    try:
        di = DataInterface.get_instance()
        stats = await di.check_domain_quality("CN", "basic_info", exact=False)
        assert "scope" not in stats
        assert stats["status"] == "ok"
    finally:
        await _cleanup(db)
