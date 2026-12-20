"""市场快照仓储。"""

from dataclasses import fields
from typing import Dict, List, Optional

from pymongo import UpdateOne

from app.data.core.market import get_market_timezone
from app.data.schema.domains.market_quotes import MarketQuotesSchema
from app.data.storage.mongo.client import get_motor_db
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.bulk_utils import batched_bulk_write

_SNAPSHOT_FIELDS = [field.name for field in fields(MarketQuotesSchema)]
_CN_TIMEZONE = get_market_timezone("CN").key


def _date_value(value: str, *, require_time: bool = True) -> dict:
    """日期转 BSON Date，完整时刻额外保留毫秒以下精度。非法输入返回空值。"""
    pattern = r"^([0-9]{8}$|[0-9]{4}-[0-9]{2}-[0-9]{2}($|[T ]))"
    parsed = {"$convert": {"input": "$$text", "to": "date", "onError": None}}
    if require_time:
        pattern = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
        # BSON Date 只到毫秒。对齐 ISO 小数秒第 4–9 位，防止后到的旧报价与新报价判为同刻。
        fraction = {"$concat": [{"$ifNull": ["$$part.match", ".000"]}, "000000"]}
        parsed = {"$let": {
            "vars": {
                "ms": parsed,
                "part": {"$regexFind": {"input": "$$text", "regex": r"\.[0-9]{4,9}"}},
            },
            "in": {"$cond": [
                {"$ne": ["$$ms", None]},
                {"ms": "$$ms", "tail": {"$substrBytes": [fraction, 4, 6]}},
                None,
            ]},
        }}
    return {"$let": {
        "vars": {"text": {"$convert": {"input": value, "to": "string", "onError": "", "onNull": ""}}},
        "in": {"$cond": [
            {"$regexMatch": {"input": "$$text", "regex": pattern}},
            parsed,
            None,
        ]},
    }}


def _is_newer() -> dict:
    """依次比较上海交易日、报价时刻、采集时刻。空值低于有效值，采集时间不推导交易日。"""
    key = {"$let": {
        "vars": {
            "day": _date_value("$$quote.trade_date", require_time=False),
            "stamp": _date_value("$$quote.last_updated"),
            "collected": _date_value("$$quote.updated_at"),
        },
        "in": [
            {"$dateToString": {
                "date": {"$ifNull": ["$$day", "$$stamp.ms"]}, "format": "%Y-%m-%d", "timezone": _CN_TIMEZONE,
            }},
            "$$stamp.ms", "$$stamp.tail", "$$collected.ms", "$$collected.tail",
        ],
    }}
    keys = {"$map": {"input": ["$$incoming", "$$ROOT"], "as": "quote", "in": key}}
    return {"$let": {
        "vars": {"keys": keys},
        "in": {"$gt": [{"$first": "$$keys"}, {"$last": "$$keys"}]},
    }}


def _replacement_expr() -> dict:
    """保留原 _id 和扩展字段，缺失的快照列不沿用旧值。"""
    extensions = {"$filter": {
        "input": {"$objectToArray": "$$ROOT"},
        "cond": {"$not": [{"$in": ["$$this.k", _SNAPSHOT_FIELDS]}]},
    }}
    # upsert 首写时仅有匹配键，没有 _id。已存在且无法证明更晚时保留原文档。
    accept = {"$or": [
        {"$eq": [{"$type": "$_id"}, "missing"]},
        _is_newer(),
    ]}
    return {"$cond": [
        accept,
        {"$mergeObjects": [{"$arrayToObject": extensions}, "$$incoming"]},
        "$$ROOT",
    ]}


# 只构造一次固定的比较表达式，避免全市场批量更新时为每只股票分配重复的嵌套对象。
_CN_REPLACEMENT = _replacement_expr()


def _cn_update(record: Dict) -> list[dict]:
    """在 symbol 唯一键上原子择新。传入文档仅作为数据，不能覆盖原 _id。"""
    incoming = {k: v for k, v in record.items() if k != "_id"}
    return [{"$replaceWith": {"$let": {
        "vars": {"incoming": {"$literal": incoming}},
        "in": _CN_REPLACEMENT,
    }}}]


class MarketQuotesRepo:
    """按市场和股票代码存取当前快照。"""

    async def upsert_many(self, records: List[Dict], market: str) -> int:
        """返回新增或实际变更数。CN 整行择新，港美沿用增量更新。"""
        if not records:
            return 0
        db = get_motor_db()
        coll = db[get_collection_name("market_quotes", market)]
        ops = []
        for rec in records:
            sym = rec.get("symbol")
            if not sym:
                continue
            filter_doc = {"symbol": sym}
            if market == "CN":
                ops.append(UpdateOne(filter_doc, _cn_update(rec), upsert=True))
                continue
            update_doc = {"$set": rec}
            new_updated = rec.get("last_updated")
            if new_updated:
                update_doc = {
                    "$set": {k: v for k, v in rec.items() if k != "last_updated"},
                    "$max": {"last_updated": new_updated},
                }
            ops.append(UpdateOne(filter_doc, update_doc, upsert=True))
        if not ops:
            return 0
        return await batched_bulk_write(coll, ops)

    async def get_by_symbol(self, symbol: str, market: str) -> Optional[Dict]:
        db = get_motor_db()
        coll = db[get_collection_name("market_quotes", market)]
        return await coll.find_one({"symbol": symbol}, {"_id": 0})

    async def get_all(self, market: str, limit: int = 100) -> List[Dict]:
        db = get_motor_db()
        coll = db[get_collection_name("market_quotes", market)]
        cursor = coll.find({}, {"_id": 0}).limit(limit)
        return await cursor.to_list(length=None)
