"""复权日线读取与三个消费方的跨除权日口径测试（真实 MongoDB I/O，无 mock）。

种子数据：编造标的 609201（日线里有一个除权日：前收 20.0、除权日收盘 10.5，
复权因子在该日由 1.0 阶跃到 2.0）。不复权口径跨除权日算出的收益是 -47.5%，
复权口径应为 +5%——所有断言围绕这一差异展开。清理只按假标的过滤。
"""

import asyncio
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from app.data.core.adjusted import apply_adj_factors, read_daily_quotes_adjusted, read_factor_rows
from app.data.core.interface import DataInterface
from app.data.storage.mongo.collections import get_collection_name

pytestmark = pytest.mark.requires_db

SYMBOL = "609201"        # 除权股
SYMBOL_NOF = "609202"    # 无因子行对照股
SYMBOL_HK = "TESTHK1"    # 港股降级对照
ALL_FAKES = [SYMBOL, SYMBOL_NOF, SYMBOL_HK]

Q_COLL = get_collection_name("daily_quotes", "CN")
F_COLL = get_collection_name("adj_factors", "CN")
Q_COLL_HK = get_collection_name("daily_quotes", "HK")


async def _seed_quote(db, symbol, trade_date, open_, high, low, close, pre_close, coll=None):
    await db[coll or Q_COLL].update_one(
        {"symbol": symbol, "trade_date": trade_date},
        {"$set": {
            "symbol": symbol, "trade_date": trade_date, "period": "daily",
            "open": open_, "high": high, "low": low, "close": close,
            "pre_close": pre_close, "volume": 1_000_000.0, "amount": 10_000_000.0,
            "data_source": "test",
        }},
        upsert=True,
    )


async def _seed_factor(db, symbol, trade_date, factor):
    await db[F_COLL].update_one(
        {"symbol": symbol, "trade_date": trade_date},
        {"$set": {"symbol": symbol, "trade_date": trade_date,
                  "adj_factor": factor, "data_source": "test"}},
        upsert=True,
    )


async def _clear_symbol(db, symbol):
    await db[Q_COLL].delete_many({"symbol": symbol})
    await db[F_COLL].delete_many({"symbol": symbol})
    await db[Q_COLL_HK].delete_many({"symbol": symbol})


@pytest.fixture(autouse=True)
async def _cleanup(real_mongo_db):
    yield
    db = real_mongo_db
    for s in ALL_FAKES:
        await _clear_symbol(db, s)
    await db["decision_settlements"].delete_many({"symbol": {"$in": ALL_FAKES}})
    await db[get_collection_name("basic_info", "CN")].delete_many(
        {"symbol": {"$in": [SYMBOL, SYMBOL_NOF]}}
    )


# ── apply_adj_factors 纯函数 ──


def test_apply_adj_factors_step_semantics():
    """阶跃语义：因子只在除权日变动，之前的日子取 ≤该日最近一行；首行前为 1.0。"""
    quotes = [
        {"trade_date": "2026-01-01", "close": 20.0},
        {"trade_date": "2026-01-02", "close": 20.0},
        {"trade_date": "2026-01-03", "close": 10.5},
        {"trade_date": "2026-01-04", "close": 10.6},
    ]
    factors = [{"trade_date": "2026-01-03", "adj_factor": 2.0}]
    out = apply_adj_factors(quotes, factors)
    assert [r["adj_factor"] for r in out] == [1.0, 1.0, 2.0, 2.0]
    assert out[0]["close_adj"] == 20.0
    assert out[2]["close_adj"] == pytest.approx(21.0)


def test_apply_adj_factors_no_factor_rows():
    """没有任何因子行时全为 1.0（复权价 = 不复权价）。"""
    out = apply_adj_factors([{"trade_date": "2026-01-01", "close": 3.3}], [])
    assert out[0]["adj_factor"] == 1.0
    assert out[0]["close_adj"] == pytest.approx(3.3)
    out_none = apply_adj_factors([{"trade_date": "2026-01-01", "close": 3.3}], None)
    assert out_none[0]["adj_factor"] == 1.0


def test_apply_adj_factors_empty_price_fields():
    """原价格字段为空时对应 _adj 为 None，非空字段正常换算。"""
    out = apply_adj_factors(
        [{"trade_date": "2026-01-02", "open": None, "close": 10.0}],
        [{"trade_date": "2026-01-01", "adj_factor": 2.0}],
    )
    assert out[0]["open_adj"] is None
    assert out[0]["close_adj"] == pytest.approx(20.0)
    # 全字段缺失的行（如只有成交量的记录）
    out2 = apply_adj_factors(
        [{"trade_date": "2026-01-02", "volume": 100.0}],
        [{"trade_date": "2026-01-01", "adj_factor": 2.0}],
    )
    for f in ("open_adj", "high_adj", "low_adj", "close_adj", "pre_close_adj"):
        assert out2[0][f] is None


def test_apply_adj_factors_does_not_mutate_input():
    """纯函数：入参行不被追加字段。"""
    quotes = [{"trade_date": "2026-01-01", "close": 1.0}]
    apply_adj_factors(quotes, [{"trade_date": "2026-01-01", "adj_factor": 3.0}])
    assert "adj_factor" not in quotes[0]
    assert "close_adj" not in quotes[0]


# ── read_daily_quotes_adjusted（真实 Mongo）──


async def test_read_daily_quotes_adjusted_series(real_mongo_db):
    """升序返回 + 追加字段：窗口内含除权日时，除权日起因子阶跃为 2.0。"""
    db = real_mongo_db
    await _clear_symbol(db, SYMBOL)
    for i, d in enumerate(["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"]):
        await _seed_quote(db, SYMBOL, d, 19.9, 20.1, 19.8, 20.0, 19.9)
    await _seed_factor(db, SYMBOL, "2026-01-03", 2.0)

    rows = await read_daily_quotes_adjusted("CN", SYMBOL, start_date="2026-01-01")
    assert [r["trade_date"] for r in rows] == sorted(r["trade_date"] for r in rows)
    assert [r["adj_factor"] for r in rows] == [1.0, 1.0, 2.0, 2.0]
    assert rows[0]["close_adj"] == pytest.approx(20.0)
    assert rows[2]["close_adj"] == pytest.approx(40.0)


async def test_read_daily_quotes_adjusted_carries_prior_factor(real_mongo_db):
    """因子是稀疏的除权日行：窗口起点在因子行之后时，该行仍被带入窗口。"""
    db = real_mongo_db
    await _clear_symbol(db, SYMBOL)
    await _seed_quote(db, SYMBOL, "2026-01-03", 10.2, 10.6, 10.1, 10.5, 10.0)
    await _seed_quote(db, SYMBOL, "2026-01-04", 10.5, 10.6, 10.4, 10.5, 10.5)
    await _seed_factor(db, SYMBOL, "2026-01-03", 2.0)  # 在读取窗口之外

    rows = await read_daily_quotes_adjusted("CN", SYMBOL, start_date="2026-01-04")
    assert len(rows) == 1
    assert rows[0]["adj_factor"] == 2.0
    assert rows[0]["close_adj"] == pytest.approx(21.0)


async def test_read_daily_quotes_adjusted_without_factors(real_mongo_db):
    """库里完全没有因子行：全 1.0；空字段对应 _adj 为 None。"""
    db = real_mongo_db
    await _clear_symbol(db, SYMBOL_NOF)
    await _seed_quote(db, SYMBOL_NOF, "2026-01-02", None, 5.1, 5.0, 5.0, 5.0)

    rows = await read_daily_quotes_adjusted("CN", SYMBOL_NOF, start_date="2026-01-01")
    assert len(rows) == 1
    assert rows[0]["adj_factor"] == 1.0
    assert rows[0]["open_adj"] is None
    assert rows[0]["close_adj"] == pytest.approx(5.0)


async def test_read_daily_quotes_adjusted_with_mixed_updated_at_types(real_mongo_db):
    """因子行的 updated_at 两种类型并存：ISO 字符串（schema 写入路径）与
    datetime 对象（早期写入路径），开发库同一只股票的历史行里两种都有。

    新鲜度判定要跨行比较 updated_at；修复前混合类型让整次因子读取抛
    DataUnavailableError，再被降级成 1.0——复权价悄悄等于不复权价。
    """
    db = real_mongo_db
    await _clear_symbol(db, SYMBOL)
    for d in ("2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"):
        await _seed_quote(db, SYMBOL, d, 19.9, 20.1, 19.8, 20.0, 19.9)
    await _seed_factor(db, SYMBOL, "2026-01-01", 1.0)
    await _seed_factor(db, SYMBOL, "2026-01-03", 2.0)
    await db[F_COLL].update_one(
        {"symbol": SYMBOL, "trade_date": "2026-01-01"},
        {"$set": {"updated_at": datetime(2026, 1, 1, tzinfo=timezone.utc)}},
    )
    await db[F_COLL].update_one(
        {"symbol": SYMBOL, "trade_date": "2026-01-03"},
        {"$set": {"updated_at": "2026-12-04T15:39:05.770805+00:00"}},
    )

    rows = await read_daily_quotes_adjusted("CN", SYMBOL, start_date="2026-01-01")
    assert [r["adj_factor"] for r in rows] == [1.0, 1.0, 2.0, 2.0]
    assert rows[2]["close_adj"] == pytest.approx(40.0)


async def test_read_latest_as_of_returns_latest_row_not_after_date(real_mongo_db):
    """read_latest(as_of_date=…)：取业务日期不晚于该日的最近一行（主键点查）。

    read_factor_rows 用它带出窗口首日的期初因子；该日之前没有行时返回 None，
    不传 as_of_date 时仍是全量最新一条。
    """
    db = real_mongo_db
    await _clear_symbol(db, SYMBOL)
    await _seed_factor(db, SYMBOL, "2026-01-01", 1.0)
    await _seed_factor(db, SYMBOL, "2026-01-03", 2.0)
    await _seed_factor(db, SYMBOL, "2026-01-05", 3.0)
    di = DataInterface.get_instance()

    as_of_0103 = await di.read_latest("CN", "adj_factors", SYMBOL, as_of_date="2026-01-03")
    as_of_0102 = await di.read_latest("CN", "adj_factors", SYMBOL, as_of_date="2026-01-02")
    as_of_none = await di.read_latest("CN", "adj_factors", SYMBOL, as_of_date="2025-12-31")
    latest = await di.read_latest("CN", "adj_factors", SYMBOL)
    assert as_of_0103["adj_factor"] == 2.0
    assert as_of_0102["adj_factor"] == 1.0
    assert as_of_none is None
    assert latest["adj_factor"] == 3.0


@pytest.fixture
async def observed_quotes(isolated_mongo_db):
    """只读监听本例临时库的实际查询范围，避免把读全历史误判成有界查询。"""
    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo.monitoring import CommandListener

    from app.core.config import settings
    from app.data.storage.mongo import client as storage

    queries = []

    class Reads(CommandListener):
        def started(self, event):
            if event.database_name == isolated_mongo_db.name and event.command_name in ("find", "aggregate"):
                queries.append(event.command)

        def succeeded(self, event):
            pass

        def failed(self, event):
            pass

    client = AsyncIOMotorClient(settings.MONGO_URI, event_listeners=[Reads()])
    previous = storage._motor_db
    try:
        storage._motor_db = client[isolated_mongo_db.name]
        yield isolated_mongo_db, queries
    finally:
        storage._motor_db = previous
        client.close()


async def test_read_factor_rows_reads_window_plus_prior_row_only(observed_quotes):
    """读取范围 = [窗口首日, end_date] 的因子行 + 窗口首日之前最近的一行（点查）。

    逐日因子序列的长历史股有数千行，逐股调用的消费方（选股）不能每只都读全历史。
    日线入参乱序时窗口首日仍取最早的一天；期初行与窗口内的行同一天时不重复带。
    """
    db, queries = observed_quotes
    await db[F_COLL].insert_many([
        {"symbol": SYMBOL, "trade_date": d, "adj_factor": float(i + 1)}
        for i, d in enumerate(["2001-01-01", "2010-06-01", "2026-01-01", "2026-01-03", "2026-01-05"])
    ])
    di = DataInterface.get_instance()
    quotes = [{"trade_date": "2026-01-05"}, {"trade_date": "2026-01-02"}]

    rows = await read_factor_rows(di, "CN", SYMBOL, quotes, end_date="2026-01-06")

    assert [r["trade_date"] for r in rows] == ["2026-01-01", "2026-01-03", "2026-01-05"]
    window, previous = [q for q in queries if q.get("find") == F_COLL]
    assert window["filter"] == {"symbol": SYMBOL, "trade_date": {"$gte": "2026-01-02", "$lte": "2026-01-06"}}
    assert previous["filter"] == {"symbol": SYMBOL, "trade_date": {"$lte": "2026-01-02"}}
    assert previous["sort"]["trade_date"] == -1 and previous["limit"] == 1


async def test_read_factor_rows_skips_factor_read_without_quotes(observed_quotes):
    """窗口里没有日线就不读因子（选股时大量标的无行情，省掉两次查询）。"""
    db, queries = observed_quotes
    await _seed_factor(db, SYMBOL, "2026-01-01", 1.0)
    di = DataInterface.get_instance()
    assert await read_factor_rows(di, "CN", SYMBOL, [], end_date="2026-01-06") == []
    assert queries == []


async def test_technical_batch_matches_single_symbol_and_limits_queries(observed_quotes):
    from app.data.query.screening_query import ScreeningQueryService

    db, queries = observed_quotes
    start, end = "2026-03-01", "2026-03-20"
    symbols = [f"{600001 + i:06}" for i in range(100)]
    for symbol in symbols[:3]:
        for day in ("2026-03-20", "2026-03-02", "2026-03-01", "2026-03-21", "2026-02-28"):
            await _seed_quote(db, symbol, day, 11, 12, 9, 10, 11)
    await db[Q_COLL].insert_many([
        {"symbol": symbols[0], "trade_date": end, "period": "weekly", "close": 88},
        {"symbol": symbols[0], "trade_date": end, "close": 99},
    ])
    for day, value in (
        ("2018-01-01", 0.5), ("2025-05-01", "invalid"), ("2026-02-01", 0), ("2026-03-02", 1),
        ("2026-03-03", -1), ("2026-03-04", float("inf")), ("2026-03-05", True), ("2026-03-21", 4),
    ):
        await _seed_factor(db, symbols[0], day, value)
    await _seed_factor(db, symbols[1], "2026-03-02", 2)
    await _seed_factor(db, symbols[2], "2026-03-21", 3)
    actual = await ScreeningQueryService().fetch_technical_windows(symbols, start, end)
    assert len([q for q in queries if q.get("find") == Q_COLL]) == 1
    assert len(queries) <= 3
    assert set(actual) == set(symbols[:3])
    assert [row["adj_factor"] for row in actual[symbols[0]]] == [0.5, 1, 1]
    for symbol in symbols[:3]:
        expected = await read_daily_quotes_adjusted("CN", symbol, start, end)
        fields = ("trade_date", "close", "close_adj", "adj_factor", "volume", "data_source")
        assert [tuple(row[f] for f in fields) for row in actual[symbol]] == [
            tuple(row[f] for f in fields) for row in expected
        ]
    queries.clear()
    assert await ScreeningQueryService().fetch_technical_windows(symbols[3:], start, end) == {}
    assert len(queries) == 1 and queries[0]["find"] == Q_COLL


async def test_technical_indicator_filter_only_reads_needed_domains(observed_quotes, threaded_mongo_db):
    from app.services.screening_service import ScreeningParams, ScreeningService

    db, queries = observed_quotes
    day = "2026-03-20"
    await db.stock_basic_info.insert_one({"symbol": SYMBOL, "market": "CN"})
    await db.stock_daily_indicators.insert_one({"symbol": SYMBOL, "trade_date": day, "pe_ttm": 8})
    await _seed_quote(db, SYMBOL, day, 9, 11, 8, 10, 9)
    conditions = [
        {"field": "pe_ttm", "operator": "<", "value": 10},
        {"field": "ma20", "operator": ">", "value": 9},
    ]
    result = await asyncio.to_thread(ScreeningService().run, conditions, ScreeningParams(date=day, exclude_new_days=0))
    assert [(it["symbol"], it["ma20"], it["pe_ttm"]) for it in result["items"]] == [(SYMBOL, 10, 8)]
    assert len([q for q in queries if q.get("find") == "stock_basic_info"]) == 1
    assert not any(q.get("aggregate") == "stock_financial_data" for q in queries)
    assert not any(
        stage.get("$lookup", {}).get("from") == Q_COLL for q in queries for stage in q.get("pipeline", [])
    )


async def test_read_daily_quotes_adjusted_carries_prior_factor_across_long_gap(real_mongo_db):
    """窗口首日之前最近的一行在多年前（稀疏的除权日行）：期初因子照样带入。"""
    db = real_mongo_db
    await _clear_symbol(db, SYMBOL)
    await _seed_quote(db, SYMBOL, "2026-01-02", 10.0, 10.0, 10.0, 10.0, 10.0)
    await _seed_factor(db, SYMBOL, "2001-01-01", 1.0)
    await _seed_factor(db, SYMBOL, "2020-06-01", 1.5)
    await _seed_factor(db, SYMBOL, "2026-01-03", 2.0)

    rows = await read_daily_quotes_adjusted("CN", SYMBOL, start_date="2026-01-02")
    assert rows[0]["adj_factor"] == 1.5
    assert rows[0]["close_adj"] == pytest.approx(15.0)


async def test_read_daily_quotes_adjusted_falls_back_when_prior_row_invalid(real_mongo_db):
    """期初行的因子不是数值：退回全历史读取，用更早的最近一行有效因子。"""
    db = real_mongo_db
    await _clear_symbol(db, SYMBOL)
    await _seed_quote(db, SYMBOL, "2026-01-05", 10.0, 10.0, 10.0, 10.0, 10.0)
    await _seed_factor(db, SYMBOL, "2026-01-01", 1.5)
    await db[F_COLL].update_one(
        {"symbol": SYMBOL, "trade_date": "2026-01-03"},
        {"$set": {"symbol": SYMBOL, "trade_date": "2026-01-03",
                  "adj_factor": "n/a", "data_source": "test"}},
        upsert=True,
    )

    rows = await read_daily_quotes_adjusted("CN", SYMBOL, start_date="2026-01-05")
    assert rows[0]["adj_factor"] == 1.5
    assert rows[0]["close_adj"] == pytest.approx(15.0)


async def test_read_daily_quotes_adjusted_hk_degrades_to_one(real_mongo_db):
    """港股未接入复权因子域：按 1.0 处理，读取不因缺因子域数据而失败。"""
    db = real_mongo_db
    await _seed_quote(db, SYMBOL_HK, "2026-01-02", 300.0, 310.0, 299.0, 305.0, 300.0,
                      coll=Q_COLL_HK)
    rows = await read_daily_quotes_adjusted("HK", SYMBOL_HK, start_date="2026-01-01")
    assert len(rows) == 1
    assert rows[0]["adj_factor"] == 1.0
    assert rows[0]["close_adj"] == pytest.approx(305.0)


# ── 消费方 1：结算收益跨除权日 ──


@pytest.fixture
async def trade_days(real_mongo_db):
    """近 60 自然日的合成 SSE 工作日（只补缺失日期，不覆盖已有行）。"""
    db = real_mongo_db
    cal_coll = db[get_collection_name("trade_calendar", "CN")]
    end = date.today()
    start = end - timedelta(days=60)
    existing = {
        r["cal_date"]
        async for r in cal_coll.find(
            {"exchange": "SSE", "cal_date": {"$gte": start.isoformat(), "$lte": end.isoformat()}},
            {"cal_date": 1},
        )
    }
    missing = [
        {"exchange": "SSE", "cal_date": d.isoformat(), "is_open": True}
        for d in (start + timedelta(days=i) for i in range((end - start).days + 1))
        if d.weekday() < 5 and d.isoformat() not in existing
    ]
    if missing:
        await cal_coll.insert_many(missing)
    open_days = [
        r["cal_date"]
        async for r in cal_coll.find(
            {"exchange": "SSE", "cal_date": {"$gte": start.isoformat(), "$lte": end.isoformat()}}
        )
        if r.get("is_open")
    ]
    days = sorted(open_days)
    assert len(days) >= 15, "trade_calendar 近 60 日数据不足"
    return days


async def test_settlement_return_across_ex_dividend(real_mongo_db, trade_days):
    """结算收益跨除权日：不复权口径 -47.5%，复权口径 +5%。"""
    from app.services.settlement_service import get_settlement_service

    db = real_mongo_db
    await _clear_symbol(db, SYMBOL)
    after = trade_days[-14:]
    decision_date = trade_days[-15]
    # 入场日与次日：除权前，价格 20 元一线（因子 1.0）
    await _seed_quote(db, SYMBOL, after[0], 20.0, 20.3, 19.8, 20.2, 20.0)
    await _seed_quote(db, SYMBOL, after[1], 20.1, 20.4, 20.0, 20.3, 20.2)
    # 第 3 个交易日除权：前收 20.0、收盘 10.5，因子阶跃到 2.0
    await _seed_quote(db, SYMBOL, after[2], 10.2, 10.7, 10.1, 10.5, 20.0)
    await _seed_factor(db, SYMBOL, after[2], 2.0)
    # 持有期剩余交易日：10.5 元一线
    for d in after[3:7]:
        await _seed_quote(db, SYMBOL, d, 10.4, 10.6, 10.3, 10.5, 10.5)

    task_id = f"test-adj-{uuid.uuid4().hex[:8]}"
    svc = get_settlement_service()
    await svc.register_from_result(task_id, "u1", {
        "stock_symbol": SYMBOL,
        "market_type": "A股",
        "analysis_date": decision_date,
        "structured_summary": {
            "final_signal": "Buy",
            "model_confidence": 75.0,
            "key_indicators": {},
            "analysis_summary": "跨除权日结算口径验证。",
        },
    })
    stats = await svc.settle_due()
    assert stats["settled"] >= 1

    doc = await db["decision_settlements"].find_one({"task_id": task_id})
    assert doc["status"] == "settled"
    assert doc["entry_date"] == after[0]
    assert doc["exit_date"] == after[6]
    # 落库价格仍为不复权原值（展示口径）
    assert doc["entry_price"] == 20.0
    assert doc["exit_price"] == 10.5
    # 收益率是复权口径：20.0 → 10.5×2.0 = 21.0，+5%（不复权会算出 -47.5）
    assert doc["return_pct"] == 5.0
    assert doc["actual_direction"] == "up"
    assert doc["direction_hit"] is True


# ── 消费方 2：聊天工具的区间涨跌幅 ──


async def test_chat_query_stock_quotes_interval_change(real_mongo_db):
    """区间涨跌幅用复权价，括号里展示的价格仍为不复权原值。"""
    from app.services.chat import tools as chat_tools

    db = real_mongo_db
    await _clear_symbol(db, SYMBOL)
    today = date.today()
    dates = [(today - timedelta(days=9 - i)).isoformat() for i in range(10)]
    for i, d in enumerate(dates):
        if i < 2:            # 除权前：20 元一线
            await _seed_quote(db, SYMBOL, d, 19.9, 20.1, 19.8, 20.0, 19.9)
        elif i == 2:         # 除权日：前收 20.0、收盘 10.5，因子 2.0
            await _seed_quote(db, SYMBOL, d, 10.2, 10.7, 10.1, 10.5, 20.0)
            await _seed_factor(db, SYMBOL, d, 2.0)
        else:                # 除权后：10.5 起每日 +0.1
            close = round(10.5 + (i - 2) * 0.1, 2)
            await _seed_quote(db, SYMBOL, d, close - 0.1, close + 0.1, close - 0.2,
                              close, close - 0.1)

    text = await chat_tools.query_stock_quotes(SYMBOL, days=10)
    # 复权口径：close_adj 20.0 → 11.2×2.0 = 22.4，+12.00%（不复权是 -44.00%）
    assert "区间涨跌幅: 12.00%" in text
    assert "-44" not in text
    # 展示价格为不复权原值
    assert "（20.0 → 11.2）" in text


# ── 消费方 3：选股的 pct_chg 与技术指标 ──


async def test_screening_pct_chg_and_indicators_adjusted(real_mongo_db):
    """选股：除权日 pct_chg 为复权口径（+5% 而非 -47.5%），MA5 无假跳空，
    价格区间类条件继续用不复权原值。"""
    from app.core.async_utils import run_in_thread, set_main_loop
    from app.services.screening_service import ScreeningParams, ScreeningService

    db = real_mongo_db
    await _clear_symbol(db, SYMBOL)
    # 40 个连续自然日；第 21 天（idx=20）为除权日
    base = date(2026, 1, 1)
    dates = [(base + timedelta(days=i)).isoformat() for i in range(40)]
    ex_date = dates[20]
    for i, d in enumerate(dates):
        if i <= 19:
            await _seed_quote(db, SYMBOL, d, 19.9, 20.1, 19.8, 20.0, 19.9)
        elif i == 20:
            await _seed_quote(db, SYMBOL, d, 10.2, 10.6, 10.1, 10.5, 10.0)
            await _seed_factor(db, SYMBOL, d, 2.0)
        else:
            await _seed_quote(db, SYMBOL, d, 10.4, 10.6, 10.3, 10.5, 10.5)
    await db[get_collection_name("basic_info", "CN")].update_one(
        {"symbol": SYMBOL},
        {"$set": {"symbol": SYMBOL, "market": "CN", "name": "复权测试股",
                  "data_source": "test"}},
        upsert=True,
    )

    conditions = {
        "op": "group", "logic": "AND",
        "children": [
            # 复权口径 +5%（不复权 pct_change 是 -47.5%，不命中）
            {"field": "pct_chg", "op": ">", "value": 0},
            # 前复权 MA5 = mean(10.0×4, 10.5) = 10.1（不复权口径 18.1，不命中）
            {"field": "ma5", "op": "between", "value": [9.0, 11.0]},
            # 价格区间条件用不复权原值：除权日收盘 10.5 < 15 命中
            {"field": "close", "op": "<", "value": 15},
        ],
    }
    params = ScreeningParams(market="CN", date=ex_date, order_by=[
        {"field": field, "direction": "desc"}
        for field in ("ma10", "ema12", "ema26", "boll_mid", "boll_upper", "boll_lower", "atr14")
    ])

    loop = asyncio.get_running_loop()
    set_main_loop(loop)
    try:
        result = await run_in_thread(ScreeningService().run, conditions, params)
    finally:
        set_main_loop(None)

    items = [it for it in result["items"] if it["symbol"] == SYMBOL]
    assert len(items) == 1, f"复权口径条件应命中 {SYMBOL}: {result['items']}"
    assert items[0]["pct_chg"] == pytest.approx(5.0, abs=1e-6)
    assert items[0]["close"] == 10.5
    # 内部旧字段在条件或排序引用时按需返回，与展示字段共用前复权价格。
    assert items[0]["ma5"] == pytest.approx(10.1)
    assert items[0]["ma10"] == pytest.approx(10.05)
    assert items[0]["ema12"] == pytest.approx(10 + 1 / 13)
    assert items[0]["ema26"] == pytest.approx(10 + 1 / 27)
    assert items[0]["boll_lower"] < items[0]["boll_mid"] < items[0]["boll_upper"]
    assert items[0]["atr14"] == pytest.approx((13 * 0.15 + 0.6) / 14)
    assert items[0]["ma20"] is not None  # 指标列已计算


async def test_daily_quote_reader_counts_each_day_once_and_keeps_explicit_weekly(isolated_mongo_db):
    """周线和同日旧版不能改变原价及复权对照的日期、价格和缺失字段。"""
    from app.data.core.interface import DataInterface, database_reads_only

    stock = "601118"
    await isolated_mongo_db[Q_COLL].insert_many([
        {"symbol": stock, "trade_date": "2026-01-05", "close": 10},
        {"symbol": stock, "trade_date": "2026-01-06", "period": "daily", "close": 11},
        {"symbol": stock, "trade_date": "2026-01-06", "close": 78, "volume": 600},
        {"symbol": stock, "trade_date": "2026-01-06", "period": "weekly", "close": 88},
        {"symbol": stock, "trade_date": "2026-01-07", "period": "monthly", "close": 89},
        {"symbol": stock, "trade_date": "2026-01-08", "period": "", "close": 90},
        {"symbol": stock, "trade_date": "2026-01-09", "period": None, "close": 12},
    ])
    with database_reads_only():
        di = DataInterface.get_instance()
        adjusted = await read_daily_quotes_adjusted("CN", stock)
        assert [r["close"] for r in adjusted] == [10, 11, 12]
        assert adjusted[1].get("volume") is None
        for filters in (None, {"period": "daily"}):
            response = await di.read("CN", "daily_quotes", stock, filters=filters, as_of="2026-01-08")
            assert sorted(r["close"] for r in response["data"]) == [10, 11]
            assert response["data_cutoff"] == "2026-01-06"
        weekly = await di.read("CN", "daily_quotes", stock, filters={"period": "weekly"})
        assert [r["close"] for r in weekly["data"]] == [88]
