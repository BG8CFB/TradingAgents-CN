"""CN 大宗交易逐笔分组写入与按笔读取的真实数据库回归（设计 v1.0/v1.1）。"""

import pytest

from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.block_trade_repo import BlockTradeRepo
from app.data.storage.mongo.revisions import list_revisions

pytestmark = pytest.mark.requires_db

SYMBOL, OTHER = "300750", "000001"
DAY, PREV = "2026-11-05", "2026-11-04"
KEY = {"symbol": SYMBOL, "trade_date": DAY, "buyer": "A", "seller": "X"}


def _trade(symbol=SYMBOL, trade_date=DAY, buyer="A", seller="X", price=10.0,
           volume=100.0, amount=1000.0, data_source="akshare"):
    return {
        "symbol": symbol, "trade_date": trade_date, "buyer": buyer,
        "seller": seller, "market": "CN", "name": "宁德时代", "price": price,
        "volume": volume, "amount": amount, "data_source": data_source,
    }


def _coll(db):
    return db[get_collection_name("block_trade", "CN")]


async def _seed(repo, records):
    return await repo.upsert_many(records, "CN")


async def test_three_trades_two_groups_expand_to_trades(patrol_db, data_interface):
    same = _trade(price=264.06, volume=191600.0, amount=50593900.0)
    empty = _trade(buyer="B", seller="Y", price=100.0, volume=1000.0, amount=None)
    assert await _seed(BlockTradeRepo(), [same, dict(same), empty]) == 2
    coll = _coll(patrol_db)
    leg = {"price": 264.06, "volume": 191600.0, "amount": 50593900.0}
    a = await coll.find_one(KEY, {"_id": 0})
    assert a["trades"] == [leg, leg]
    assert (a["trade_count"], a["price"], a["volume"], a["amount"]) == (
        2, 264.06, 383200.0, 101187800.0)
    b = await coll.find_one({**KEY, "buyer": "B", "seller": "Y"}, {"_id": 0})
    assert (b["trade_count"], b["price"], b["volume"], b["amount"]) == (
        1, 100.0, 1000.0, None)
    rows = (await data_interface.read(
        "CN", "block_trade", symbol=SYMBOL, auto_refresh=False))["data"]
    assert len(rows) == 3 and all("trades" not in row for row in rows)
    assert [(r["buyer"], r["trade_seq"], r["trade_count"]) for r in rows] == [
        ("A", 1, 2), ("A", 2, 2), ("B", 1, 1)]
    assert all(r["detail_status"] == "grouped" for r in rows)
    assert (rows[0]["price"], rows[0]["volume"], rows[0]["amount"]) == (
        264.06, 191600.0, 50593900.0)
    assert rows[2]["amount"] is None


async def test_reversed_duplicate_order_is_idempotent(patrol_db):
    first = [
        _trade(price=10.0, volume=100.0, amount=None),
        _trade(price=10.0, volume=100.0, amount=1000.0),
        _trade(price=8.0, volume=200.0, amount=1600.0),
    ]
    repo = BlockTradeRepo()
    assert await _seed(repo, first) == 1
    coll = _coll(patrol_db)
    before = await coll.find_one(KEY, {"_id": 0})
    assert before["trades"] == [
        {"price": 8.0, "volume": 200.0, "amount": 1600.0},
        {"price": 10.0, "volume": 100.0, "amount": 1000.0},
        {"price": 10.0, "volume": 100.0, "amount": None},
    ]
    assert await _seed(repo, list(reversed(first))) == 0
    assert await coll.find_one(KEY, {"_id": 0}) == before


async def test_mixed_sources_same_key_rejected_atomically(patrol_db):
    with pytest.raises(ValueError):
        await BlockTradeRepo().upsert_many(
            [_trade(data_source="akshare"), _trade(price=11.0, data_source="tushare")],
            "CN")
    assert await _coll(patrol_db).count_documents({}) == 0


async def test_correction_audit_records_old_and_new(patrol_db):
    repo = BlockTradeRepo()
    original = _trade(price=10.0, volume=100.0, amount=1000.0)
    assert await _seed(repo, [original, dict(original)]) == 1
    corrected = [
        _trade(price=10.0, volume=100.0, amount=1000.0),
        _trade(price=12.0, volume=100.0, amount=1200.0),
    ]
    assert await _seed(repo, corrected) == 1
    raw = await _coll(patrol_db).find_one(KEY, {"_id": 0})
    assert (raw["price"], raw["volume"], raw["amount"]) == (None, 200.0, 2200.0)
    revs = {
        r["field"]: r for r in await list_revisions(
            "block_trade", "CN", natural_key=KEY, limit=50)
    }
    assert revs["trades"]["old_value"][0]["price"] == 10.0
    assert [t["price"] for t in revs["trades"]["new_value"]] == [10.0, 12.0]
    assert (revs["price"]["old_value"], revs["price"]["new_value"]) == (10.0, None)
    assert (revs["amount"]["old_value"], revs["amount"]["new_value"]) == (2000.0, 2200.0)


async def test_legacy_tushare_units_masked_without_overwriting(
        patrol_db, data_interface):
    coll = _coll(patrol_db)
    await coll.insert_one({
        **KEY, "market": "CN", "name": "宁德时代", "data_source": "tushare",
        "price": 87.5, "volume": 9.49, "amount": 825.16})
    await coll.insert_one({
        "symbol": OTHER, "trade_date": DAY, "buyer": "A", "seller": "X",
        "market": "CN", "name": "平安银行", "data_source": "akshare",
        "price": 5.0, "volume": 10.0, "amount": 50.0})
    row = (await data_interface.read(
        "CN", "block_trade", symbol=SYMBOL, auto_refresh=False))["data"][0]
    assert (row["detail_status"], row["trade_count"], row["trade_seq"]) == (
        "legacy_tushare_units", 1, 1)
    assert (row["price"], row["volume"], row["amount"]) == (87.5, None, None)
    assert "trades" not in row
    stored = await coll.find_one(KEY, {"_id": 0})
    assert (stored["volume"], stored["amount"]) == (9.49, 825.16)
    legacy = (await data_interface.read(
        "CN", "block_trade", symbol=OTHER, auto_refresh=False))["data"][0]
    assert (legacy["detail_status"], legacy["trade_count"],
            legacy["trade_seq"], legacy["volume"]) == ("legacy", 1, 1, 10.0)


async def test_single_market_cutoff_and_limit_expand_first(patrol_db, data_interface):
    await _seed(BlockTradeRepo(), [
        _trade(), _trade(),
        _trade(buyer="B", seller="Y", price=20.0, volume=50.0, amount=500.0),
        _trade(trade_date=PREV, price=9.0), _trade(symbol=OTHER, price=7.0)])

    async def read(**kwargs):
        env = await data_interface.read(
            "CN", "block_trade", auto_refresh=False, **kwargs)
        return env["data"]

    single = await read(symbol=SYMBOL)
    assert [(r["trade_date"], r["buyer"], r["trade_seq"]) for r in single] == [
        (DAY, "A", 1), (DAY, "A", 2), (DAY, "B", 1), (PREV, "A", 1)]
    market = await read()
    assert [(r["symbol"], r["trade_date"], r["buyer"], r["trade_seq"])
            for r in market] == [
        (OTHER, DAY, "A", 1), (SYMBOL, DAY, "A", 1), (SYMBOL, DAY, "A", 2),
        (SYMBOL, DAY, "B", 1), (SYMBOL, PREV, "A", 1)]
    assert [(r["trade_date"], r["trade_seq"]) for r in await read(
        symbol=SYMBOL, as_of=PREV)] == [(PREV, 1)]
    assert [(r["symbol"], r["trade_date"]) for r in await read(
        end_date=PREV)] == [(SYMBOL, PREV)]
    assert [(r["trade_date"], r["buyer"], r["trade_seq"]) for r in await read(
        symbol=SYMBOL, filters={"limit": 2})] == [(DAY, "A", 1), (DAY, "A", 2)]
    assert [(r["symbol"], r["buyer"]) for r in await read(
        filters={"limit": 2})] == [(OTHER, "A"), (SYMBOL, "A")]


async def test_latest_batch_and_projection_stay_per_trade(patrol_db, data_interface):
    await _seed(BlockTradeRepo(), [
        _trade(), _trade(),
        _trade(buyer="B", seller="Y", price=20.0, volume=50.0, amount=500.0),
        _trade(trade_date=PREV, price=9.0), _trade(symbol=OTHER, price=7.0)])
    latest = await data_interface.read_latest("CN", "block_trade", SYMBOL)
    assert (latest["trade_date"], latest["buyer"], latest["trade_seq"]) == (DAY, "A", 1)
    assert latest["trade_count"] == 2 and "trades" not in latest
    batch = await data_interface.read_latest_batch(
        "CN", "block_trade", [SYMBOL, OTHER],
        projection={"price": 1, "trade_seq": 1, "detail_status": 1})
    assert set(batch) == {SYMBOL, OTHER}
    assert batch[SYMBOL] == {
        "symbol": SYMBOL, "price": 10.0, "trade_seq": 1, "detail_status": "grouped"}
    assert batch[OTHER]["price"] == 7.0
    rows = await data_interface.read_batch(
        "CN", "block_trade", [SYMBOL],
        projection={"symbol": 1, "price": 1, "trade_seq": 1},
        sort=[("trade_date", -1), ("buyer", 1), ("seller", 1)], limit=2)
    assert len(rows) == 2
    assert all(set(r) == {"symbol", "price", "trade_seq"} for r in rows)
    assert [(r["price"], r["trade_seq"]) for r in rows] == [(10.0, 1), (10.0, 2)]


async def test_filter_count_and_skip_after_expansion_without_internal_ids(patrol_db, data_interface):
    await _seed(BlockTradeRepo(), [
        _trade(), _trade(), _trade(buyer="B", amount=1900.0, volume=190.0),
    ])
    result = await data_interface.screen(
        "CN", "block_trade", {"symbol": SYMBOL, "amount": {"$lt": 1500}},
        skip=1, limit=1,
    )
    assert result["total"] == 2
    assert len(result["items"]) == 1
    assert result["items"][0]["trade_seq"] == 2
    latest = await data_interface.read_latest("CN", "block_trade", SYMBOL)
    batch = await data_interface.read_latest_batch("CN", "block_trade", [SYMBOL])
    rows = await data_interface.read_batch("CN", "block_trade", [SYMBOL])
    for row in [*result["items"], latest, batch[SYMBOL], *rows]:
        assert not {"trades", "_id"}.intersection(row)
        assert not any(key.startswith("_detail_") for key in row)


async def test_block_trade_batch_and_change_counters_are_separate(patrol_db, data_interface):
    from app.data.scheduler.checkpoint import CheckpointManager
    from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

    repo = BlockTradeRepo()
    records = [_trade(), _trade(), _trade(buyer="B")]
    metadata = MetadataRepo()
    for count in (2, 0):
        changed = await repo.upsert_many(records, "CN")
        assert changed == count
        await CheckpointManager().update_checkpoint(
            "CN", "block_trade", "scheduled", DAY, changed, trade_count=len(records),
        )
        await metadata.update_checkpoint(
            "CN", "block_trade", "akshare", DAY, changed,
            scope="single", symbol=SYMBOL, trade_count=len(records),
        )
        checkpoints = await data_interface.get_sync_status("CN", "block_trade")
        assert len(checkpoints) == 2
        assert all(c["record_count"] == count and c["trade_count"] == 3 for c in checkpoints)
