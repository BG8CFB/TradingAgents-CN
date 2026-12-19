"""指数工具路由：真实主循环桥 + 隔离 MongoDB 验收。"""

import asyncio
import json
from uuid import uuid4

import pytest

from app.data.core.index_universe import infer_board, resolve_index_target
from app.data.core.interface import database_reads_only
from app.data.storage.mongo.collections import get_collection_name
from app.engine.agents.utils.toolkit_market import get_china_market_overview as legacy_overview
from app.engine.orchestrator.data_evidence import build_data_evidence
from app.engine.tools.datasources.china_market import get_china_market_overview
from app.engine.tools.datasources.market import get_index_data

AS_OF = "2026-01-15"
INDEX_COLL = get_collection_name("index_quotes", "CN")
SNAP_COLL = get_collection_name("market_quotes", "CN")


@pytest.fixture
async def iso_db(mongodb_available):
    """隔离真实 MongoDB 库 + 主循环桥。"""
    import app.core.database as database
    from app.core.async_utils import get_main_loop, set_main_loop
    from app.data.storage.mongo import client as mongo_client

    mongo_client.reset_client()
    await database.init_database()
    name = f"tradingagents_test_index_{uuid4().hex}"
    db = database.get_mongo_db().client[name]
    previous_db, previous_loop = mongo_client._motor_db, get_main_loop()
    mongo_client._motor_db = db
    set_main_loop(asyncio.get_running_loop())
    try:
        yield db
    finally:
        set_main_loop(previous_loop)
        mongo_client._motor_db = previous_db
        await db.client.drop_database(name)
        await database.close_database()
        mongo_client.reset_client()


def _parse(out):
    parsed = json.loads(out)
    assert isinstance(parsed, dict) and "status" in parsed, out[:300]
    return parsed


def _idx(symbol, items, **extra):
    return [{"symbol": symbol, "trade_date": d, "close": c, "data_source": "test", **extra} for d, c in items]


async def _call(fn, *args, **kwargs):
    return await asyncio.to_thread(fn, *args, **kwargs)


@pytest.mark.parametrize(
    ("raw", "board", "benchmark"),
    [
        ("000001", "主板", "000300.SH"),
        ("300750", "创业板", "399006.SZ"),
        ("sz300750", "创业板", "399006.SZ"),
        ("SH600519", "主板", "000300.SH"),
        ("bj920001", "北交所", "899050.BJ"),
        ("688981", "科创板", "000688.SH"),
        ("830799", "北交所", "899050.BJ"),
        ("920001", "北交所", "899050.BJ"),
    ],
)
def test_board_mapping(raw, board, benchmark):
    assert infer_board(raw) == board
    assert resolve_index_target(raw) == ("CN", benchmark)


def test_collision_targets_and_invalid_inputs():
    assert resolve_index_target("000001.SH") == ("CN", "000001.SH")
    assert resolve_index_target("000001") == ("CN", "000300.SH")
    assert resolve_index_target("HSI") == ("HK", "HSI")
    assert resolve_index_target("SPX") == ("US", "SPX")
    assert all(resolve_index_target(b) is None for b in ("", "   ", "000001.XX", "上证指数", "AAPL1"))


@pytest.mark.integration
async def test_index_tool_routing_cutoff_and_validation(iso_db):
    docs = (
        _idx("000300.SH", [("2025-01-01", 1111.0), ("2026-01-15", 4050.0), ("2026-01-16", 9999.0)])
        + _idx("000300.SH", [("2026-01-14", 4000.0)], open=3990.0, high=4010.0, low=3980.0, volume=1000.0, amount=2e8)
        + _idx("000001.SH", [(AS_OF, 3000.0)])
        + _idx("399006.SZ", [("2010-05-31", 1.0), ("2010-06-01", 2001.0), ("2010-06-02", 2500.0)])
    )
    await iso_db[INDEX_COLL].insert_many(docs)
    await iso_db[SNAP_COLL].insert_one(
        {"symbol": "000001", "trade_date": AS_OF, "last_price": 11.85, "data_source": "test"}
    )
    with database_reads_only():
        stock = _parse(await _call(get_index_data, "000001", current_date=AS_OF))
        index = _parse(await _call(get_index_data, "000001.SH", current_date=AS_OF))
        clipped = _parse(await _call(get_index_data, "399006.SZ", "2010-01-01", "2010-06-30", "2010-06-01"))
        early = _parse(await _call(get_index_data, "399006.SZ", current_date="2010-05-31"))
        bad_symbol = _parse(await _call(get_index_data, "", current_date=AS_OF))
        unknown = _parse(await _call(get_index_data, "000001.XX", current_date=AS_OF))
        bad_window = _parse(await _call(get_index_data, "399006.SZ", "20100630", "20100601", "2010-06-30"))
        for invalid in ("2026-01-15x", "2026-1-5", "20260230", "2026-01-15T00:00:00"):
            result = _parse(await _call(get_index_data, "000001", current_date=invalid))
            assert result["status"] == "error"
    assert stock["status"] == "success" and stock["index_symbol"] == "000300.SH"
    rows = stock["data"]
    assert isinstance(rows, list) and [r["trade_date"] for r in rows] == ["2026-01-14", "2026-01-15"]
    assert all(r["symbol"] == "000300.SH" and "_id" not in r for r in rows)
    assert rows[0]["close"] == 4000.0 and rows[0]["data_source"] == "test"
    assert {"open", "high", "low", "volume", "amount"} <= rows[0].keys()
    assert all(t not in json.dumps(stock, ensure_ascii=False) for t in ("11.85", "9999.0", "1111.0"))
    assert index["index_symbol"] == "000001.SH" and [r["trade_date"] for r in index["data"]] == [AS_OF]
    assert index["data"][0]["close"] == 3000.0 and "4050.0" not in json.dumps(index)
    assert clipped["status"] == "success" and clipped["index_symbol"] == "399006.SZ"
    assert [r["trade_date"] for r in clipped["data"]] == ["2010-06-01"]
    assert clipped["data"][0]["close"] == 2001.0
    assert early["status"] == "no_data" and "399006.SZ" in early["data"]
    assert bad_symbol["status"] == "error" and unknown["status"] == "error" and bad_window["status"] == "error"


@pytest.mark.integration
async def test_evidence_binds_canonical_index_and_rejects_mixed_missing_future(iso_db):
    await iso_db[INDEX_COLL].insert_many(
        _idx(
            "000001.SH",
            [("2026-01-14", 2999.0), (AS_OF, 3000.0), ("2026-01-16", 9999.0)],
        )
    )
    await iso_db[SNAP_COLL].insert_one(
        {"symbol": "000001", "trade_date": AS_OF, "last_price": 11.85, "data_source": "test"}
    )

    def evidence(payload, day=AS_OF, requested="000001.SH"):
        return build_data_evidence(
            tool_id="market_quotes",
            display_name="指数行情",
            symbol=requested,
            as_of=day,
            payload=payload,
        )

    with database_reads_only():
        payload = await _call(get_index_data, "000001.SH", "20260114", "20260115", AS_OF)
        future_payload = await _call(get_index_data, "000001.SH", "20260115", "20260116", "2026-01-16")
        missing = await _call(get_index_data, "399001.SZ", current_date=AS_OF)
        bad_symbol = await _call(get_index_data, "000001.XX", current_date=AS_OF)
    # 同号股票的自动基准是沪深300，不能把上证指数证据借给该请求。
    assert evidence(payload, requested="000001") is None
    entry = evidence(payload)
    assert entry is not None and entry["symbol"] == "000001.SH" and entry["as_of"] == AS_OF
    assert "3000.0" in entry["excerpt"] and all(t not in entry["excerpt"] for t in ("11.85", "9999"))
    mixed = json.loads(payload)
    mixed["data"][0]["symbol"] = "000001"
    assert evidence(future_payload, day="2026-01-14") is None
    assert evidence(json.dumps(mixed)) is None
    assert evidence(missing) is None and evidence(bad_symbol) is None


@pytest.mark.integration
async def test_legacy_overview_matches_new_three_index_view(iso_db):
    docs = (
        _idx("000001.SH", [(AS_OF, 3000.0), ("2026-03-10", 9999.0)])
        + _idx("399001.SZ", [(AS_OF, 10000.0), ("2026-03-10", 8888.0)])
        + _idx("399006.SZ", [(AS_OF, 2001.0)])
    )
    await iso_db[INDEX_COLL].insert_many(docs)
    await iso_db[SNAP_COLL].insert_many(
        [
            {"symbol": "000001", "trade_date": AS_OF, "last_price": 11.85, "data_source": "test"},
            {"symbol": "399006", "trade_date": AS_OF, "last_price": 2222.0, "data_source": "test"},
        ]
    )
    with database_reads_only():
        new = _parse(await _call(get_china_market_overview, AS_OF, True, False))
        old = await _call(legacy_overview, AS_OF)
    assert new["status"] == "success"
    assert sorted(r["symbol"] for r in new["index_snapshot"]) == ["000001.SH", "399001.SZ", "399006.SZ"]
    old_text = old if isinstance(old, str) else json.dumps(old, ensure_ascii=False)
    for text in (new["data"], old_text):
        assert all(token in text for token in ("3000.0", "10000.0", "2001.0", AS_OF))
        assert all(token not in text for token in ("9999", "8888", "11.85", "2222"))
