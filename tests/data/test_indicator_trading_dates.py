"""daily_indicators 交易日历过滤 — 真实 MongoDB 回归测试。

契约见 docs/design/01-indicator-trading-dates.md。固定日期，不依赖当前日期与外网。
覆盖：遗留日历布尔/数字闭市标记、开市缺行情与未知日期、写入过滤、
单股最新与区间、批量最新、批量投影与限量、非 CN、原查询不变。
"""

import copy

import pytest

from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories import DailyIndicatorsRepo

pytestmark = pytest.mark.requires_db

OPEN_A = "2026-11-06"
CLOSED_BOOL = "2026-11-07"
CLOSED_ZERO = "2026-11-08"
OPEN_NO_QUOTE = "2026-11-09"
UNKNOWN = "2026-11-10"


async def _seed_cn_calendar(db):
    await db[get_collection_name("trade_calendar", "CN")].insert_many([
        {"exchange": "SSE", "cal_date": OPEN_A, "is_open": True},
        {"exchange": "SSE", "cal_date": CLOSED_BOOL, "is_open": False},
        {"exchange": "SSE", "cal_date": CLOSED_ZERO, "is_open": 0},
        {"exchange": "SSE", "cal_date": OPEN_NO_QUOTE, "is_open": True},
        {"exchange": "SSE", "cal_date": "2026-11-20", "is_open": 0},
    ])


def _row(symbol, trade_date, pe=10.0, pb=1.0):
    return {
        "symbol": symbol, "trade_date": trade_date,
        "pe_ttm": pe, "pb": pb, "data_source": "test",
    }


async def _dates(coll, query):
    docs = await coll.find(query, {"_id": 0, "trade_date": 1}).to_list(length=None)
    return {d["trade_date"] for d in docs}


async def test_known_closed_dates_legacy_types_and_window(patrol_db):
    await _seed_cn_calendar(patrol_db)
    repo = DailyIndicatorsRepo()

    closed = await repo.known_closed_dates("CN", OPEN_A, UNKNOWN)
    assert closed == {CLOSED_BOOL, CLOSED_ZERO}
    assert OPEN_A not in closed and OPEN_NO_QUOTE not in closed
    assert UNKNOWN not in closed
    assert await repo.known_closed_dates("CN") == {
        CLOSED_BOOL, CLOSED_ZERO, "2026-11-20"}
    assert await repo.known_closed_dates(
        "CN", start="2026-11-20", end="2026-11-20") == {"2026-11-20"}
    assert await repo.known_closed_dates(
        "CN", "2026-12-01", "2026-12-31") == set()


async def test_trading_query_composes_and_keeps_original_and_non_cn(patrol_db):
    await _seed_cn_calendar(patrol_db)
    cn = patrol_db[get_collection_name("daily_indicators", "CN")]
    await cn.insert_many([
        _row("000001", "2026-11-05"),
        _row("000001", OPEN_A),
        _row("000001", CLOSED_BOOL),
        _row("000001", CLOSED_ZERO),
        _row("000001", OPEN_NO_QUOTE),
        _row("000001", UNKNOWN, pe=0.0, pb=0.0),
        _row("000002", OPEN_A),
    ])
    query = {
        "symbol": "000001",
        "trade_date": {"$gte": OPEN_A, "$lte": UNKNOWN},
        "$or": [{"pe_ttm": {"$gt": 0}}, {"pb": {"$gt": 0}}],
    }
    before = copy.deepcopy(query)
    composed = await DailyIndicatorsRepo.trading_query(
        "CN", query, start=OPEN_A, end=UNKNOWN)
    assert query == before
    assert await _dates(cn, composed) == {OPEN_A, OPEN_NO_QUOTE}

    await patrol_db[get_collection_name("trade_calendar", "HK")].insert_many([
        {"exchange": "HKEX", "cal_date": CLOSED_BOOL, "is_open": False},
        {"exchange": "HKEX", "cal_date": CLOSED_ZERO, "is_open": 0},
    ])
    hk = patrol_db[get_collection_name("daily_indicators", "HK")]
    await hk.insert_many([
        _row("00700", OPEN_A), _row("00700", CLOSED_BOOL),
        _row("00700", CLOSED_ZERO),
    ])
    hk_query = {
        "symbol": "00700", "trade_date": {"$gte": OPEN_A, "$lte": CLOSED_ZERO}}
    hk_before = copy.deepcopy(hk_query)
    hk_composed = await DailyIndicatorsRepo.trading_query(
        "HK", hk_query, start=OPEN_A, end=CLOSED_ZERO)
    assert hk_query == hk_before
    assert await _dates(hk, hk_composed) == {OPEN_A, CLOSED_BOOL, CLOSED_ZERO}


async def test_write_reads_single_latest_range_batch_and_non_cn(
        patrol_db, data_interface):
    await _seed_cn_calendar(patrol_db)
    repo = DailyIndicatorsRepo()
    await repo.upsert_many([
        _row("000001", OPEN_A), _row("000001", CLOSED_BOOL),
        _row("000001", CLOSED_ZERO), _row("000001", UNKNOWN),
        _row("000002", OPEN_A), _row("000002", CLOSED_BOOL),
        _row("000002", CLOSED_ZERO),
    ], "CN")
    coll = patrol_db[get_collection_name("daily_indicators", "CN")]
    assert await _dates(coll, {"symbol": "000001"}) == {OPEN_A, UNKNOWN}
    assert await _dates(coll, {"symbol": "000002"}) == {OPEN_A}

    await coll.insert_many([
        _row("000001", CLOSED_BOOL, pe=99.0),
        _row("000001", CLOSED_ZERO, pe=98.0),
        _row("000002", CLOSED_BOOL, pe=97.0),
        _row("000002", CLOSED_ZERO, pe=96.0),
    ])

    latest = await data_interface.read_latest(
        "CN", "daily_indicators", "000001")
    assert latest["trade_date"] == UNKNOWN
    latest_2 = await data_interface.read_latest(
        "CN", "daily_indicators", "000002")
    assert latest_2["trade_date"] == OPEN_A

    envelope = await data_interface.read(
        "CN", "daily_indicators", "000001",
        start_date=OPEN_A, end_date=UNKNOWN)
    assert {r["trade_date"] for r in envelope["data"]} == {OPEN_A, UNKNOWN}

    batch_latest = await data_interface.read_latest_batch(
        "CN", "daily_indicators", ["000001", "000002"])
    assert batch_latest["000001"]["trade_date"] == UNKNOWN
    assert batch_latest["000002"]["trade_date"] == OPEN_A

    limited = await data_interface.read_batch(
        "CN", "daily_indicators", ["000001", "000002"],
        projection={"trade_date": 1, "pe_ttm": 1},
        sort=[("trade_date", -1)], limit=2)
    assert len(limited) == 2
    assert all(set(d) <= {"trade_date", "pe_ttm"} for d in limited)
    dates = [d["trade_date"] for d in limited]
    assert UNKNOWN in dates
    assert not ({CLOSED_BOOL, CLOSED_ZERO} & set(dates))

    await patrol_db[get_collection_name("trade_calendar", "HK")].insert_many([
        {"exchange": "HKEX", "cal_date": CLOSED_BOOL, "is_open": False},
        {"exchange": "HKEX", "cal_date": CLOSED_ZERO, "is_open": 0},
    ])
    hk_coll = patrol_db[get_collection_name("daily_indicators", "HK")]
    await hk_coll.insert_many([
        _row("00700", OPEN_A), _row("00700", CLOSED_BOOL),
        _row("00700", CLOSED_ZERO),
    ])
    hk_latest = await data_interface.read_latest(
        "HK", "daily_indicators", "00700")
    assert hk_latest["trade_date"] == CLOSED_ZERO
    hk_rows = await data_interface.read(
        "HK", "daily_indicators", "00700",
        start_date=OPEN_A, end_date=CLOSED_ZERO)
    assert {r["trade_date"] for r in hk_rows["data"]} == {
        OPEN_A, CLOSED_BOOL, CLOSED_ZERO}
