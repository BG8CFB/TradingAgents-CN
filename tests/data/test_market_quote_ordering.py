"""真实 Mongo 行情快照的时序、并发与整行替换契约。"""

import asyncio
from datetime import datetime, timezone

import pytest

from app.data.core.interface import DataInterface, database_reads_only
from app.data.scheduler.jobs.cn import CNMarketQuotesJob
from app.data.schema.domains.market_quotes import MarketQuotesSchema
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.index_definitions import INDEX_DEFINITIONS, get_unique_key
from app.data.storage.mongo.repositories import MarketQuotesRepo

pytestmark = pytest.mark.asyncio
_DAY = "2026-12-18"
_EARLY = "2026-12-18T05:00:00Z"
_LATE = "2026-12-18T07:00:00Z"
_BSON = datetime(2026, 12, 18, 7, tzinfo=timezone.utc)


async def test_sync_and_refresh_cannot_mix_two_quotes(isolated_mongo_db):
    di = DataInterface.get_instance()
    job = CNMarketQuotesJob()
    first = MarketQuotesSchema(
        "000001", "CN", "tushare", trade_date=_DAY, last_updated=_LATE,
        close=15.5, last_price=15.5, volume=123, amount=1906.5, updated_at=_LATE,
    ).to_db_doc()
    assert await job._write_records([first]) == 1
    coll = isolated_mongo_db[get_collection_name("market_quotes", "CN")]
    extension = {"note": "$close", "tags": ["tracked"]}
    await coll.update_one({"symbol": "000001"}, {"$set": {"user_fields": extension}})
    before = await coll.find_one({"symbol": "000001"})
    late = dict(first, last_updated=_EARLY, close=11, last_price=11, updated_at="2026-12-18T07:10:00Z")
    assert await di.refresh_service._write_to_mongo([late], job.domain, "CN") == 0
    assert await coll.find_one({"symbol": "000001"}) == before

    next_day = MarketQuotesSchema(
        "000001", "CN", "akshare", trade_date="2026-12-21", close=16, last_price=16,
        volume=0, updated_at="2026-12-21T02:00:00Z",
    ).to_db_doc()
    assert await di.refresh_service._write_to_mongo([next_day], job.domain, "CN") == 1
    assert await job._write_records([first]) == 0
    assert await job._write_records([next_day]) == 0
    with database_reads_only():
        old = await di.read("CN", job.domain, "000001", as_of=_DAY)
        current = await di.read("CN", job.domain, "000001", as_of="2026-12-21")
    assert old["data"] == []
    assert current["data"] == {**next_day, "user_fields": extension}
    assert await coll.find_one({"symbol": "000001"}) == {"_id": before["_id"], **current["data"]}


@pytest.mark.parametrize(("existing", "incoming", "replace"), [
    ({"trade_date": _DAY}, {"updated_at": _LATE}, False),
    ({"updated_at": _LATE}, {"trade_date": _DAY}, True),
    ({"last_updated": _LATE}, {"trade_date": _DAY, "updated_at": _LATE}, False),
    ({"trade_date": _DAY}, {"last_updated": _EARLY}, True),
    ({"trade_date": _DAY}, {"trade_date": _DAY}, False),
    ({"trade_date": _DAY, "updated_at": _EARLY}, {"trade_date": _DAY, "updated_at": _LATE}, True),
    ({"last_updated": _BSON}, {"last_updated": _EARLY}, False),
    ({"last_updated": _EARLY}, {"last_updated": _BSON}, True),
    ({"last_updated": _LATE}, {"last_updated": "2026-12-18T14:59:59+08:00"}, False),
    ({"last_updated": _LATE, "updated_at": _EARLY}, {"last_updated": _BSON, "updated_at": _LATE}, True),
    ({"last_updated": "2026-12-18T07:00:00.777222Z"},
     {"last_updated": "2026-12-18T15:00:00.777111+08:00", "updated_at": _LATE}, False),
    ({"updated_at": "2026-12-18T07:00:00.001001Z"}, {"updated_at": "2026-12-18T07:00:00.001002Z"}, True),
    ({"last_updated": "2026-12-18T07:00:00.000000Z"}, {"last_updated": _BSON}, False),
    ({"last_updated": "2026-12-17T17:30:00Z"}, {"trade_date": _DAY}, False),
    ({"trade_date": _DAY}, {"trade_date": "2026-02-30", "last_updated": "15:00:00"}, False),
    ({"updated_at": _BSON}, {"updated_at": _EARLY}, False),
    ({"updated_at": _EARLY}, {"updated_at": _LATE}, True),
    ({}, {}, False),
])
async def test_ordering_requires_stronger_evidence(isolated_mongo_db, existing, incoming, replace):
    repo = MarketQuotesRepo()
    first = dict(symbol="000001", last_price=12, **existing)
    second = dict(symbol="000001", last_price=13, **incoming)
    assert await repo.upsert_many([first], "CN") == 1
    assert await repo.upsert_many([second], "CN") == int(replace)
    assert await repo.get_by_symbol("000001", "CN") == (second if replace else first)


async def test_concurrent_snapshots_keep_one_whole_latest_row(isolated_mongo_db):
    coll = isolated_mongo_db[get_collection_name("market_quotes", "CN")]
    assert get_unique_key("market_quotes") == ["symbol"]
    for fields, unique in INDEX_DEFINITIONS["market_quotes"]:
        await coll.create_index(fields, unique=unique)
    rows = [
        {"symbol": "600519", "last_price": 100 + minute, "trade_date": _DAY,
         "last_updated": f"2026-12-18T06:{minute:02}:00Z",
         "updated_at": f"2026-12-18T07:{59-minute:02}:00Z"}
        for minute in range(60)
    ]
    repo = MarketQuotesRepo()
    await asyncio.gather(*(repo.upsert_many([row], "CN") for row in rows[1::2] + rows[::2]))
    assert await repo.upsert_many(list(reversed(rows)), "CN") == 0
    assert await repo.get_all("CN") == [rows[-1]]


@pytest.mark.parametrize(("market", "symbol"), [("HK", "00700"), ("US", "AAPL")])
async def test_other_markets_keep_incremental_updates(isolated_mongo_db, market, symbol):
    repo = MarketQuotesRepo()
    first = {"symbol": symbol, "last_price": 12, "last_updated": _LATE, "bid_volume": 5}
    assert await repo.upsert_many([first], market) == 1
    assert await repo.upsert_many([{"symbol": symbol, "bid_volume": 0}], market) == 1
    assert await repo.get_by_symbol(symbol, market) == dict(first, bid_volume=0)
