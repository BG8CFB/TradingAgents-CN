"""大宗交易工具层真实数据库回归（设计 v1.0 第 1 项）。"""

import asyncio
import json

import pytest

from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.block_trade_repo import BlockTradeRepo

pytestmark = pytest.mark.requires_db

SYMBOL = "900601"
ZERO_SYMBOL = "900602"
MISSING_SYMBOL = "900603"
DAY = "2026-01-10"
FUTURE_DAY = "2026-02-05"
AS_OF = "2026-01-15"
SCOPE_KEYS = {"shown", "truncated", "legacy", "incomplete_amounts"}


def _trade(
    symbol=SYMBOL,
    trade_date=DAY,
    buyer="A",
    seller="X",
    *,
    price=10.0,
    volume=100.0,
    amount=1000.0,
    data_source="akshare",
):
    return {
        "symbol": symbol,
        "trade_date": trade_date,
        "buyer": buyer,
        "seller": seller,
        "market": "CN",
        "name": "大宗测试股",
        "price": price,
        "volume": volume,
        "amount": amount,
        "data_source": data_source,
    }


@pytest.fixture
async def tool_db(patrol_db):
    """真实隔离库 + 主循环桥接，复现同步工具经 asyncio.to_thread 的取数链路。"""
    from app.core.async_utils import get_main_loop, set_main_loop
    from app.data.core.interface import DataInterface

    previous_loop = get_main_loop()
    DataInterface.reset_instance()
    set_main_loop(asyncio.get_running_loop())
    try:
        yield patrol_db
    finally:
        set_main_loop(previous_loop)
        DataInterface.reset_instance()


async def _seed_grouped_trades(db, symbol, count, trade_date=DAY):
    """按真实仓储写入同键逐笔，形成 grouped 文档并核验只落一组。"""
    records = [
        _trade(
            symbol=symbol,
            trade_date=trade_date,
            volume=float(idx),
            amount=10.0 * idx,
        )
        for idx in range(1, count + 1)
    ]
    assert await BlockTradeRepo().upsert_many(records, "CN") == 1
    coll = db[get_collection_name("block_trade", "CN")]
    assert await coll.count_documents({"symbol": symbol, "trade_date": trade_date}) == 1


async def _call_tool(**kwargs):
    from app.engine.tools.datasources.china_market import get_block_trade

    raw = await asyncio.to_thread(get_block_trade, **kwargs)
    return json.loads(raw)


@pytest.mark.parametrize("symbol", [SYMBOL, None], ids=["stock", "market"])
@pytest.mark.parametrize(("count", "truncated"), [(50, False), (51, True)])
async def test_limit_boundary_shows_at_most_50_for_stock_and_market(tool_db, symbol, count, truncated):
    await _seed_grouped_trades(tool_db, SYMBOL, count)
    parsed = await _call_tool(
        symbol=symbol,
        start_date="20260101",
        end_date="20260115",
        current_date=AS_OF,
    )

    assert parsed["status"] == "success"
    assert parsed["error_code"] is None
    assert isinstance(parsed["data"], str)
    rows = json.loads(parsed["data"])
    assert len(rows) == 50
    assert [row["trade_seq"] for row in rows] == list(range(1, 51))
    assert set(parsed["block_trade_scope"]) == SCOPE_KEYS
    assert parsed["block_trade_scope"] == {
        "shown": 50,
        "truncated": truncated,
        "legacy": False,
        "incomplete_amounts": False,
    }
    assert "成交额单位为元" in parsed["suggestion"]
    assert "文中合计仅限所列样本，不能代表全市场或全天成交额" in parsed["suggestion"]
    assert ("结果已截断，仅展示前 50 条" in parsed["suggestion"]) is truncated


async def test_legacy_rows_and_grouped_expansion_set_scope_flags(tool_db):
    repo = BlockTradeRepo()
    grouped = [
        _trade(buyer="G", seller="X", price=10.0, volume=100.0, amount=1000.0),
        _trade(buyer="G", seller="X", price=10.0, volume=200.0, amount=2000.0),
    ]
    assert await repo.upsert_many(grouped, "CN") == 1
    coll = tool_db[get_collection_name("block_trade", "CN")]
    await coll.insert_one(
        {
            "symbol": SYMBOL,
            "trade_date": DAY,
            "buyer": "L",
            "seller": "Y",
            "market": "CN",
            "name": "旧版股",
            "price": 5.0,
            "volume": 10.0,
            "amount": 50.0,
            "data_source": "akshare",
        }
    )
    await coll.insert_one(
        {
            "symbol": SYMBOL,
            "trade_date": DAY,
            "buyer": "T",
            "seller": "Z",
            "market": "CN",
            "name": "旧版股",
            "price": 87.5,
            "volume": 9.49,
            "amount": 825.16,
            "data_source": "tushare",
        }
    )

    parsed = await _call_tool(
        symbol=SYMBOL,
        start_date="20260101",
        end_date="20260115",
        current_date=AS_OF,
    )

    assert parsed["status"] == "success"
    rows = json.loads(parsed["data"])
    assert len(rows) == 4
    assert [row["detail_status"] for row in rows] == [
        "grouped",
        "grouped",
        "legacy",
        "legacy_tushare_units",
    ]
    assert [row["amount"] for row in rows] == [1000.0, 2000.0, 50.0, None]
    assert [row["volume"] for row in rows] == [100.0, 200.0, 10.0, None]
    assert [row["trade_seq"] for row in rows] == [1, 2, 1, 1]
    assert parsed["block_trade_scope"] == {
        "shown": 4,
        "truncated": False,
        "legacy": True,
        "incomplete_amounts": True,
    }
    assert "旧版明细" in parsed["suggestion"]
    assert "存在缺失" in parsed["suggestion"] and "合计不可用" in parsed["suggestion"]
    assert "不能代表全市场或全天成交额" in parsed["suggestion"]


async def test_zero_amount_is_complete_and_missing_amount_is_incomplete(tool_db):
    repo = BlockTradeRepo()
    assert (
        await repo.upsert_many(
            [
                _trade(
                    symbol=ZERO_SYMBOL,
                    buyer="Z",
                    seller="Z",
                    price=10.0,
                    volume=10.0,
                    amount=0.0,
                )
            ],
            "CN",
        )
        == 1
    )
    assert (
        await repo.upsert_many(
            [
                _trade(
                    symbol=MISSING_SYMBOL,
                    buyer="M",
                    seller="M",
                    price=10.0,
                    volume=100.0,
                    amount=None,
                )
            ],
            "CN",
        )
        == 1
    )

    zero = await _call_tool(
        symbol=ZERO_SYMBOL,
        start_date="20260101",
        end_date="20260115",
        current_date=AS_OF,
    )
    missing = await _call_tool(
        symbol=MISSING_SYMBOL,
        start_date="20260101",
        end_date="20260115",
        current_date=AS_OF,
    )

    assert zero["status"] == "success"
    zero_rows = json.loads(zero["data"])
    assert len(zero_rows) == 1 and zero_rows[0]["amount"] == 0
    assert zero["block_trade_scope"] == {
        "shown": 1,
        "truncated": False,
        "legacy": False,
        "incomplete_amounts": False,
    }
    assert "存在缺失" not in zero["suggestion"]

    assert missing["status"] == "success"
    missing_rows = json.loads(missing["data"])
    assert len(missing_rows) == 1 and missing_rows[0]["amount"] is None
    assert missing["block_trade_scope"] == {
        "shown": 1,
        "truncated": False,
        "legacy": False,
        "incomplete_amounts": True,
    }
    assert "存在缺失" in missing["suggestion"] and "合计不可用" in missing["suggestion"]


@pytest.mark.parametrize("symbol", [SYMBOL, None], ids=["stock", "market"])
async def test_cutoff_excludes_future_rows_before_limit_and_scope(tool_db, symbol):
    await _seed_grouped_trades(tool_db, SYMBOL, 3, DAY)
    await _seed_grouped_trades(tool_db, SYMBOL, 55, FUTURE_DAY)

    parsed = await _call_tool(
        symbol=symbol,
        start_date="20260101",
        end_date="20260301",
        current_date=AS_OF,
    )

    assert parsed["status"] == "success"
    rows = json.loads(parsed["data"])
    assert len(rows) == 3
    assert {row["trade_date"] for row in rows} == {DAY}
    assert [row["trade_seq"] for row in rows] == [1, 2, 3]
    assert FUTURE_DAY not in parsed["data"]
    assert parsed["block_trade_scope"] == {
        "shown": 3,
        "truncated": False,
        "legacy": False,
        "incomplete_amounts": False,
    }
    assert "结果已截断" not in parsed["suggestion"]


async def test_empty_market_returns_no_data_without_scope(tool_db):
    coll = tool_db[get_collection_name("block_trade", "CN")]
    assert await coll.count_documents({}) == 0

    parsed = await _call_tool(
        start_date="20260101",
        end_date="20260115",
        current_date=AS_OF,
    )

    assert parsed["status"] == "no_data"
    assert parsed["error_code"] is None
    assert "block_trade_scope" not in parsed
    assert "全市场大宗交易库中无记录" in parsed["data"]
