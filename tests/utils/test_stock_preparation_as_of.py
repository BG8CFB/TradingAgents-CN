"""A 股数据准备按分析日期与 as_of 读取的真实 MongoDB 测试。

覆盖：截止日前行情可见、截止日后行情不被当作可用数据且不被改动；
空库且关闭补数时返回区间无可用记录；历史快照缺基本资料时可用股票代码；
同步入口非历史调用仍要求股票名称。测试仅写入并清理自身唯一测试股票代码。
"""

import asyncio
import uuid
from datetime import datetime, timedelta

import pytest

from app.core.async_utils import get_main_loop, set_main_loop
from app.data.core.interface import DataInterface
from app.data.storage.mongo.collections import get_collection_name
from app.utils.stock_validator import StockDataPreparer, prepare_stock_data_async
from app.utils.time_utils import get_current_date

pytestmark = pytest.mark.requires_db


def _today():
    return datetime.strptime(get_current_date(), "%Y-%m-%d").date()


@pytest.fixture
async def mongo_env():
    """连接真实 MongoDB，并让 DataInterface 使用当前测试事件循环。"""
    import app.core.database as db_module
    from app.data.storage.mongo.client import reset_client

    reset_client()
    await db_module.db_manager.init_mongodb()
    db_module.mongo_client = db_module.db_manager.mongo_client
    db_module.mongo_db = db_module.db_manager.mongo_db
    DataInterface.reset_instance()
    di = DataInterface.get_instance()
    await di.ensure_indexes()
    try:
        yield db_module.get_mongo_db()
    finally:
        await db_module.db_manager.close_connections()
        db_module.mongo_client = None
        db_module.mongo_db = None
        DataInterface.reset_instance()
        reset_client()


def _quote(symbol: str, trade_date, close: float) -> dict:
    day = trade_date.strftime("%Y-%m-%d")
    return {
        "symbol": symbol,
        "trade_date": day,
        "period": "daily",
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "volume": 1000.0,
        "data_source": "tests",
    }


async def _unused_symbol(db) -> str:
    """选择一个两个相关集合中都不存在的合法 A 股代码。"""
    quotes = db[get_collection_name("daily_quotes", "CN")]
    basics = db[get_collection_name("basic_info", "CN")]
    for _ in range(20):
        symbol = f"83{uuid.uuid4().int % 10000:04d}"
        if (
            await quotes.find_one({"symbol": symbol}) is None
            and await basics.find_one({"symbol": symbol}) is None
        ):
            return symbol
    pytest.fail("未找到可用的空白测试股票代码")


async def _cleanup(db, *symbols: str) -> None:
    for domain in ("daily_quotes", "basic_info"):
        await db[get_collection_name(domain, "CN")].delete_many({"symbol": {"$in": list(symbols)}})


async def test_historical_preparation_uses_visible_quotes_and_keeps_future_rows(mongo_env):
    db = mongo_env
    symbol = await _unused_symbol(db)
    today = _today()
    cutoff = today - timedelta(days=30)
    future_day = cutoff + timedelta(days=2)
    quotes = db[get_collection_name("daily_quotes", "CN")]
    try:
        await quotes.insert_many([
            _quote(symbol, cutoff - timedelta(days=2), 10.0),
            _quote(symbol, cutoff - timedelta(days=1), 10.5),
            _quote(symbol, future_day, 99.0),
        ])

        result = await prepare_stock_data_async(
            symbol,
            market_type="A股",
            period_days=30,
            analysis_date=cutoff.strftime("%Y-%m-%d"),
            auto_refresh=False,
        )

        assert result.is_valid, result.error_message
        assert result.has_historical_data is True
        future_doc = await quotes.find_one(
            {"symbol": symbol, "trade_date": future_day.strftime("%Y-%m-%d")}
        )
        assert future_doc is not None
        assert future_doc["close"] == 99.0
    finally:
        await _cleanup(db, symbol)


async def test_future_only_rows_do_not_pass_historical_validation(mongo_env):
    db = mongo_env
    symbol = await _unused_symbol(db)
    today = _today()
    cutoff = today - timedelta(days=30)
    quotes = db[get_collection_name("daily_quotes", "CN")]
    try:
        await quotes.insert_one(_quote(symbol, cutoff + timedelta(days=2), 99.0))

        result = await prepare_stock_data_async(
            symbol,
            market_type="A股",
            period_days=30,
            analysis_date=cutoff.strftime("%Y-%m-%d"),
            auto_refresh=False,
        )

        assert not result.is_valid
        assert "没有可用" in result.error_message
    finally:
        await _cleanup(db, symbol)


async def test_empty_db_with_refresh_disabled_reports_no_usable_records(mongo_env):
    db = mongo_env
    symbol = await _unused_symbol(db)
    cutoff = _today() - timedelta(days=30)
    quotes = db[get_collection_name("daily_quotes", "CN")]
    try:
        result = await prepare_stock_data_async(
            symbol,
            market_type="A股",
            period_days=30,
            analysis_date=cutoff.strftime("%Y-%m-%d"),
            auto_refresh=False,
        )

        assert not result.is_valid
        assert "没有可用" in result.error_message
        assert await quotes.count_documents({"symbol": symbol}) == 0
    finally:
        await _cleanup(db, symbol)


async def test_historical_snapshot_accepts_missing_name(mongo_env):
    db = mongo_env
    symbol = await _unused_symbol(db)
    cutoff = _today() - timedelta(days=30)
    quotes = db[get_collection_name("daily_quotes", "CN")]
    try:
        await quotes.insert_many([
            _quote(symbol, cutoff - timedelta(days=1), 12.0),
            _quote(symbol, cutoff, 12.5),
        ])

        result = await prepare_stock_data_async(
            symbol,
            market_type="A股",
            period_days=30,
            analysis_date=cutoff.strftime("%Y-%m-%d"),
            auto_refresh=False,
        )

        assert result.is_valid, result.error_message
        assert result.stock_name == symbol
        assert result.has_basic_info is False
        assert result.has_historical_data is True
    finally:
        await _cleanup(db, symbol)


async def test_sync_non_historical_still_requires_stock_name(mongo_env):
    db = mongo_env
    symbol = await _unused_symbol(db)
    today = _today()
    quotes = db[get_collection_name("daily_quotes", "CN")]
    previous_loop = get_main_loop()
    set_main_loop(asyncio.get_running_loop())
    try:
        await quotes.insert_one(_quote(symbol, today, 15.0))

        result = await asyncio.to_thread(
            StockDataPreparer().prepare_stock_data,
            symbol,
            "A股",
            30,
            today.strftime("%Y-%m-%d"),
        )

        assert not result.is_valid
        assert "基本信息" in result.error_message
    finally:
        set_main_loop(previous_loop)
        await _cleanup(db, symbol)
