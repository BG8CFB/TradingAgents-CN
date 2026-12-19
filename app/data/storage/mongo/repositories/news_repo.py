"""新闻公告仓储。"""

from datetime import timedelta
from typing import Dict, List, Optional

from pymongo import UpdateOne

from app.data.core.market import get_market_timezone
from app.data.storage.mongo.client import get_motor_db
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.bulk_utils import batched_bulk_write
from app.utils.time_utils import ensure_tz


def _publication_candidates(bounds: dict, tz) -> dict:
    """先按原始字段圈定可走索引的日期范围。带时区的旧字符串可能与本地日期相差一天。"""
    days = {}
    if "$gte" in bounds:
        days["$gte"] = (bounds["$gte"].astimezone(tz).date() - timedelta(days=1)).isoformat()
    if "$lte" in bounds:
        days["$lt"] = (bounds["$lte"].astimezone(tz).date() + timedelta(days=2)).isoformat()
    return {"$or": [
        {"publish_time": bounds},
        {"publish_time": days},
        {"publish_time": {"$in": [None, ""]}, "publish_ts": {op: dt.timestamp() for op, dt in bounds.items()}},
    ]}


def _publication_date(tz: str) -> dict:
    """统一为 BSON 时间。无时区的来源字符串为交易所钟面，有偏移的 ISO 直接按偏移解析。"""
    raw = "$publish_time"
    return {"$switch": {
        "branches": [
            {"case": {"$eq": [{"$type": raw}, "date"]}, "then": raw},
            {
                "case": {"$in": [{"$ifNull": [raw, ""]}, [""]]},
                "then": {"$cond": [
                    {"$isNumber": "$publish_ts"},
                    {"$convert": {"input": {"$multiply": ["$publish_ts", 1000]}, "to": "date", "onError": None}},
                    None,
                ]},
            },
            {
                "case": {"$eq": [{"$type": raw}, "string"]},
                "then": {"$dateFromString": {
                    "dateString": raw, "timezone": tz,
                    "onError": {"$convert": {"input": raw, "to": "date", "onError": None}},
                }},
            },
        ],
        "default": None,
    }}


class NewsRepo:

    async def read_page(
        self, market: str, filters: dict, *, projection: dict, sort: list | None,
        skip: int, limit: int, include_total: bool,
    ) -> dict:
        """按发布时间闭区间查询。先限制候选集，再按同一时刻排序和计数，跨页同秒用 _id 稳定排序。"""
        coll = get_motor_db()[get_collection_name("news", market)]
        tz = get_market_timezone(market)
        query = dict(filters)
        bounds = {op: ensure_tz(value, default_to_utc=True) for op, value in query.pop("publish_time").items()}
        pipeline = [
            {"$match": {"$and": [query, _publication_candidates(bounds, tz)]}},
            {"$set": {"publish_time": _publication_date(tz.key)}},
            {"$match": {"publish_time": bounds}},
        ]
        order = dict(sort or [("publish_time", -1)])
        order.setdefault("_id", order.get("publish_time", -1))
        page = [{"$sort": order}]
        if skip > 0:
            page.append({"$skip": skip})
        if limit > 0:
            page.append({"$limit": limit})
        page.extend([
            {"$set": {"publish_time": {"$dateToString": {
                "date": "$publish_time", "format": "%Y-%m-%d %H:%M:%S", "timezone": tz.key,
            }}}},
            {"$project": projection},
        ])
        if not include_total:
            items = await coll.aggregate(pipeline + page).to_list(length=None)
            return {"items": items, "total": None}
        pipeline.append({"$facet": {"items": page, "counts": [{"$count": "total"}]}})
        result = (await coll.aggregate(pipeline).to_list(length=1))[0]
        return {"items": result["items"], "total": result["counts"][0]["total"] if result["counts"] else 0}

    async def upsert_many(self, records: List[Dict], market: str) -> int:
        if not records:
            return 0
        db = get_motor_db()
        coll = db[get_collection_name("news", market)]
        ops = []
        for rec in records:
            ch = rec.get("content_hash")
            if not ch:
                continue
            ops.append(UpdateOne(
                {"content_hash": ch}, {"$set": rec}, upsert=True
            ))
        if not ops:
            return 0
        return await batched_bulk_write(coll, ops)

    async def get_by_symbol(
        self, symbol: str, market: str, limit: int = 20
    ) -> List[Dict]:
        db = get_motor_db()
        coll = db[get_collection_name("news", market)]
        cursor = coll.find(
            {"symbol": symbol}, {"_id": 0}
        ).sort("publish_time", -1).limit(limit)
        return await cursor.to_list(length=None)

    async def get_by_symbol_and_range(
        self, symbol: str, market: str,
        start_date: str, end_date: str, limit: int = 100,
    ) -> List[Dict]:
        """按发布时间区间读取个股新闻（publish_time 字符串同格式下字典序即时间序）。"""
        db = get_motor_db()
        coll = db[get_collection_name("news", market)]
        query: Dict = {"symbol": symbol}
        if start_date:
            query["publish_time"] = {"$gte": start_date}
        if end_date:
            query.setdefault("publish_time", {})
            query["publish_time"]["$lte"] = end_date
        cursor = coll.find(query, {"_id": 0}).sort("publish_time", -1)
        if limit:
            cursor = cursor.limit(limit)
        return await cursor.to_list(length=None)

    async def get_all(self, market: str, limit: int = 100) -> List[Dict]:
        db = get_motor_db()
        coll = db[get_collection_name("news", market)]
        # H6 修复：coll.find({"_id": 0}) 中 {"_id": 0} 是 filter 而非 projection。
        # _id 是 ObjectId，永远不等于 0，查询实际上返回空结果。
        cursor = coll.find({}, {"_id": 0}).sort("publish_time", -1)
        if limit:
            cursor = cursor.limit(limit)
        return await cursor.to_list(length=None)

    async def count_by_market(self, market: str) -> int:
        db = get_motor_db()
        coll = db[get_collection_name("news", market)]
        return await coll.count_documents({})

    async def get_updated_since(
        self, market: str, since: Optional[str], limit: int = 200,
        projection: Optional[Dict] = None,
    ) -> List[Dict]:
        """按 updated_at 升序读取增量新闻（知识库索引扫描用，数据层内部消费）。

        since 为空返回全量（按 updated_at 升序），供全量重建。
        """
        db = get_motor_db()
        coll = db[get_collection_name("news", market)]
        query: Dict = {}
        if since:
            query["updated_at"] = {"$gt": since}
        cursor = coll.find(query, projection or {"_id": 0}).sort("updated_at", 1).limit(limit)
        return await cursor.to_list(length=None)

    async def latest_publish_time(self, market: str) -> Optional[str]:
        """市场内最新一条新闻的发布时间（语料概览用）。"""
        db = get_motor_db()
        coll = db[get_collection_name("news", market)]
        doc = await coll.find_one(
            {"publish_time": {"$ne": None}},
            {"_id": 0, "publish_time": 1},
            sort=[("publish_time", -1)],
        )
        return (doc or {}).get("publish_time")
