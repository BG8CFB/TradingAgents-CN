"""历史时点筛选（as-of）测试 — 真实 MongoDB，自造 TESTAS 数据，finally 清理。

覆盖：同股双时点行情/指标/因子隔离、基础资料投影、晚公告财务、
停牌与新股边界、嵌套表达式与字段比较、批量补值及无 date 回归。
"""

import asyncio
import csv
import io
from datetime import date, datetime, timedelta

import pytest

from app.data.query.screening_query import ScreeningQueryService
from app.models.screening_dsl import ScreeningDSLError

A = "TESTAS01"
B = "TESTAS02"
C = "TESTAS03"
D = "TESTAS04"
E = "TESTAS05"
F = "TESTAS06"
SYMS = [A, B, C, D, E, F]

_COLLS = (
    "stock_basic_info",
    "stock_daily_indicators",
    "market_quotes",
    "stock_financial_data",
    "stock_factor_scores",
    "stock_daily_quotes",
)


async def _cleanup(db):
    for name in _COLLS:
        await db[name].delete_many({"symbol": {"$in": SYMS}})
    await db["trade_calendar"].delete_many({"exchange": "TESTAS"})


async def _seed(db):
    await _cleanup(db)
    await db["stock_basic_info"].insert_many([
        {
            "symbol": A, "name": "历史银行", "industry": "银行", "area": "北京",
            "market": "主板", "exchange": "SSE", "list_date": "2020-01-01",
            "data_source": "tushare", "updated_at": "2026-01-10T00:00:00+00:00",
        },
        {
            "symbol": B, "name": "未来软件", "industry": "软件", "area": "上海",
            "market": "创业板", "exchange": "SZSE", "list_date": "2020-01-01",
            "data_source": "tushare", "updated_at": "2026-01-16T00:00:00+00:00",
        },
        {
            "symbol": C, "name": "未来上市", "industry": "银行", "area": "北京",
            "market": "主板", "exchange": "SSE", "list_date": "2026-02-01",
            "data_source": "tushare", "updated_at": "2026-01-10T00:00:00+00:00",
        },
        {
            "symbol": D, "name": "新股", "industry": "电子", "area": "深圳",
            "market": "创业板", "exchange": "SZSE", "list_date": "2026-01-12",
            "data_source": "tushare", "updated_at": "2026-01-12T00:00:00+00:00",
        },
        {
            "symbol": E, "name": "停牌股", "industry": "银行", "area": "北京",
            "market": "主板", "exchange": "SSE", "list_date": "2020-01-01",
            "data_source": "tushare", "updated_at": "2026-01-10T00:00:00+00:00",
        },
        {
            "symbol": F, "name": "缺公告", "industry": "医药", "area": "上海",
            "market": "主板", "exchange": "SSE", "list_date": "2020-01-01",
            "data_source": "tushare", "updated_at": "2026-01-10T00:00:00+00:00",
        },
    ])

    await db["stock_daily_indicators"].insert_many([
        {"symbol": A, "trade_date": "2026-01-15", "pe_ttm": 8.0, "pb": 1.0,
         "total_mv": 100e8, "circ_mv": 80e8, "turnover_rate": 1.0,
         "volume_ratio": 1.0, "roe": 1.0, "data_source": "tushare"},
        {"symbol": A, "trade_date": "2026-01-16", "pe_ttm": 20.0, "pb": 2.0,
         "total_mv": 120e8, "circ_mv": 90e8, "turnover_rate": 2.0,
         "volume_ratio": 2.0, "roe": 2.0, "data_source": "tushare"},
        {"symbol": B, "trade_date": "2026-01-15", "pe_ttm": 30.0, "pb": 3.0,
         "total_mv": 200e8, "circ_mv": 150e8, "turnover_rate": 3.0,
         "volume_ratio": 2.0, "roe": 1.0, "data_source": "tushare"},
        {"symbol": B, "trade_date": "2026-01-16", "pe_ttm": 35.0, "pb": 4.0,
         "total_mv": 220e8, "circ_mv": 160e8, "turnover_rate": 4.0,
         "volume_ratio": 2.5, "roe": 1.0, "data_source": "tushare"},
        {"symbol": D, "trade_date": "2026-01-12", "pe_ttm": 10.0, "pb": 1.0,
         "total_mv": 50e8, "circ_mv": 40e8, "turnover_rate": 2.0,
         "volume_ratio": 1.0, "roe": 5.0, "data_source": "tushare"},
        {"symbol": D, "trade_date": "2026-01-14", "pe_ttm": 12.0, "pb": 1.1,
         "total_mv": 55e8, "circ_mv": 44e8, "turnover_rate": 2.0,
         "volume_ratio": 1.0, "roe": 5.0, "data_source": "tushare"},
        {"symbol": E, "trade_date": "2026-01-15", "pe_ttm": 15.0, "pb": 1.5,
         "total_mv": 150e8, "circ_mv": 100e8, "turnover_rate": 0.0,
         "volume_ratio": 0.0, "roe": 1.0, "data_source": "tushare"},
    ])

    await db["stock_daily_quotes"].insert_many([
        {"symbol": A, "trade_date": "2026-01-15", "period": "daily",
         "close": 10.0, "pct_chg": 1.0, "amount": 1e8, "volume": 1_000_000,
         "data_source": "tushare"},
        {"symbol": A, "trade_date": "2026-01-16", "period": "daily",
         "close": 12.0, "pct_chg": 5.0, "amount": 2e8, "volume": 2_000_000,
         "data_source": "tushare"},
        {"symbol": B, "trade_date": "2026-01-15", "period": "daily",
         "close": 15.0, "pct_chg": 0.5, "amount": 0.5e8, "volume": 500_000,
         "data_source": "tushare"},
        {"symbol": B, "trade_date": "2026-01-16", "period": "daily",
         "close": 16.0, "pct_chg": 1.5, "amount": 0.6e8, "volume": 600_000,
         "data_source": "tushare"},
        {"symbol": D, "trade_date": "2026-01-12", "period": "daily",
         "close": 20.0, "pct_chg": 1.0, "amount": 1e8, "volume": 1_000_000,
         "data_source": "tushare"},
        {"symbol": D, "trade_date": "2026-01-14", "period": "daily",
         "close": 22.0, "pct_chg": 2.0, "amount": 1e8, "volume": 1_000_000,
         "data_source": "tushare"},
        {"symbol": E, "trade_date": "2026-01-14", "period": "daily",
         "close": 10.0, "pct_chg": 0.0, "amount": 1e7, "volume": 1000,
         "data_source": "tushare"},
        {"symbol": E, "trade_date": "2026-01-15", "period": "daily",
         "close": 10.0, "pct_chg": 0.0, "amount": 0, "volume": 0,
         "data_source": "tushare"},
        {"symbol": E, "trade_date": "2026-01-16", "period": "daily",
         "close": 11.0, "pct_chg": 10.0, "amount": 5e7, "volume": 2000,
         "data_source": "tushare"},
    ])

    await db["market_quotes"].insert_many([
        {"symbol": A, "close": 99.0, "pct_chg": 9.9, "amount": 9e8,
         "volume": 9_000_000, "trade_date": "2026-01-16",
         "data_source": "akshare_eastmoney"},
        {"symbol": B, "close": 88.0, "pct_chg": 8.8, "amount": 8e8,
         "volume": 8_000_000, "trade_date": "2026-01-16",
         "data_source": "akshare_eastmoney"},
    ])

    await db["stock_financial_data"].insert_many([
        {"symbol": A, "report_period": "2025Q3", "announce_date": "2025-10-25",
         "roe": 10.0, "gross_margin": 30.0, "debt_ratio": 40.0,
         "data_source": "tushare"},
        {"symbol": A, "report_period": "2025Q4", "announce_date": "2026-01-16",
         "roe": 99.0, "gross_margin": 60.0, "debt_ratio": 70.0,
         "data_source": "tushare"},
        {"symbol": F, "report_period": "2025Q4", "roe": 77.0,
         "gross_margin": 50.0, "debt_ratio": 50.0, "data_source": "tushare"},
    ])

    await db["stock_factor_scores"].insert_many([
        {"symbol": A, "trade_date": "2026-01-15", "ret_5d": 3.0,
         "data_source": "computed"},
        {"symbol": A, "trade_date": "2026-01-16", "ret_5d": 12.0,
         "data_source": "computed"},
        {"symbol": B, "trade_date": "2026-01-15", "ret_5d": 1.0,
         "data_source": "computed"},
        {"symbol": B, "trade_date": "2026-01-16", "ret_5d": 2.0,
         "data_source": "computed"},
    ])

    cal = []
    day = date(2025, 10, 1)
    end = date(2026, 1, 16)
    while day <= end:
        if day.weekday() < 5:
            cal.append({
                "exchange": "TESTAS", "cal_date": day.isoformat(),
                "is_open": True, "data_source": "test",
            })
        day += timedelta(days=1)
    await db["trade_calendar"].insert_many(cal)


@pytest.fixture
async def screening_db(real_mongo_db):
    db = real_mongo_db
    try:
        await _seed(db)
        yield db
    finally:
        await _cleanup(db)


def _base_flags():
    return {
        "source": "tushare",
        "exclude_st": False,
        "exclude_suspended": False,
        "exclude_new_days": 0,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("optimized", [True, False])
async def test_board_universe_uses_only_visible_basic_info(threaded_mongo_db, optimized):
    from app.services.screening_service import ScreeningParams, ScreeningService

    rows = [
        {"symbol": "300001", "board": "主板", "industry": "银行", "exchange": "SZSE"},
        {"symbol": "300002", "list_date": "2026-01-16"},
        {"symbol": "830001", "market": "北交所"},
        {"symbol": "830002", "board": "北交所"},
        {"symbol": "830003", "market": "北交所", "updated_at": "2026-01-14"},
    ]
    await threaded_mongo_db.stock_basic_info.insert_many(
        [{"market": "CN", "updated_at": "2026-01-16", **row} for row in rows]
    )

    async def select(market, industries=None):
        params = dict(date="2026-01-15", universe={"market": market, "industries": industries},
                      exclude_st=False, exclude_suspended=False, exclude_new_days=0)
        if optimized:
            result = await ScreeningQueryService().query_stocks(**params)
        else:
            result = await asyncio.to_thread(ScreeningService().run, None, ScreeningParams(**params))
        for item in result["items"]:
            assert item["board"] == market
            if item["symbol"] == "300001":
                assert item["exchange"] == "SZSE"
                assert item.get("industry") is None
        return {item["symbol"] for item in result["items"]}

    assert await select("创业板") == {"300001"}
    assert await select("创业板", ["银行"]) == set()
    assert await select("主板") == set()
    assert await select("北交所") == {"830003"}


@pytest.mark.asyncio
@pytest.mark.parametrize("optimized", [True, False])
async def test_daily_period_wins_without_mixing_or_counting_other_rows(threaded_mongo_db, optimized):
    """同日显式日线整行优先，未标周期可用，周月线不得改变最新日或涨跌幅。"""
    from app.services.screening_service import ScreeningParams, ScreeningService

    day, cutoff = "2026-01-15", "2026-01-16"
    await threaded_mongo_db.stock_basic_info.insert_many(
        [{"symbol": symbol, "market": "CN"} for symbol in ("300001", "300002", "300003")]
    )
    await threaded_mongo_db.stock_daily_quotes.insert_many([
        {"symbol": "300001", "trade_date": "2026-01-14", "close": 10},
        {"symbol": "300001", "trade_date": day, "period": None, "close": 30, "amount": 555},
        {"symbol": "300001", "trade_date": day, "period": "daily", "close": 11},
        {"symbol": "300001", "trade_date": day, "period": "weekly", "close": 40},
        {"symbol": "300001", "trade_date": cutoff, "period": "weekly", "close": 50},
        {"symbol": "300002", "trade_date": day, "close": 12},
        {"symbol": "300003", "trade_date": day, "period": "monthly", "close": 60},
    ])
    cond = {"field": "close", "operator": ">", "value": 0}
    params = dict(date=cutoff, exclude_st=False, exclude_suspended=False, exclude_new_days=60)
    if optimized:
        result = await ScreeningQueryService().query_stocks(conditions=cond, **params)
    else:
        result = await asyncio.to_thread(ScreeningService().run, cond, ScreeningParams(**params))
    items = {item["symbol"]: item for item in result["items"]}
    assert {k: (v["trade_date"], v["close"]) for k, v in items.items()} == {
        "300001": (day, 11), "300002": (day, 12),
    }
    assert items["300001"]["amount"] is None
    assert result["exclusions"]["new"] == 0
    if not optimized:
        assert items["300001"]["pct_chg"] == pytest.approx(10)


@pytest.mark.asyncio
@pytest.mark.parametrize("optimized", [True, False])
async def test_daily_period_volume_condition_without_price_filter(threaded_mongo_db, optimized):
    from app.services.screening_service import ScreeningParams, ScreeningService

    day = "2026-01-15"
    await threaded_mongo_db.stock_basic_info.insert_one({"symbol": "300001", "market": "CN"})
    await threaded_mongo_db.stock_daily_quotes.insert_many([
        {"symbol": "300001", "trade_date": day, "volume": 0},
        {"symbol": "300001", "trade_date": day, "period": "daily", "volume": 100},
        {"symbol": "300001", "trade_date": day, "period": "weekly", "volume": 500},
    ])
    cond = {"field": "volume", "operator": "==", "value": 100}
    params = dict(date=day, exclude_st=False, exclude_suspended=True, exclude_new_days=0)
    if optimized:
        result = await ScreeningQueryService().query_stocks(conditions=cond, **params)
    else:
        result = await asyncio.to_thread(ScreeningService().run, cond, ScreeningParams(**params))
    assert [(v["symbol"], v["volume"]) for v in result["items"]] == [("300001", 100)]


@pytest.mark.asyncio
async def test_daily_period_calendar_does_not_fall_back_to_weekly(isolated_mongo_db):
    await isolated_mongo_db.stock_daily_quotes.insert_one(
        {"symbol": "300001", "trade_date": "2026-01-16", "period": "weekly", "close": 15}
    )
    service = ScreeningQueryService()
    assert await service.get_latest_trade_date() is None
    assert await service.get_trade_dates() == []


@pytest.mark.asyncio
async def test_daily_period_empty_and_sparse_universe(isolated_mongo_db):
    """无行情、未来行情与上一个交易日不能挤走最近一条未标周期日线。"""
    day, prior = "2026-01-15", "2026-01-14"
    await isolated_mongo_db.stock_basic_info.insert_many([
        {"symbol": symbol, "market": "CN"} for symbol in ("300001", "300002", "300003")
    ])
    await isolated_mongo_db.stock_daily_quotes.insert_many([
        {"symbol": "300001", "trade_date": day, "close": 21},
        {"symbol": "300001", "trade_date": prior, "period": "daily", "close": 11},
        {"symbol": "300002", "trade_date": "2026-01-16", "period": "daily", "close": 100},
    ])
    service = ScreeningQueryService()
    empty = await service.query_stocks(date=day, universe={"symbols": ["600000"]})
    assert empty["total"] == 0 and empty["items"] == []
    result = await service.query_stocks(date=day, exclude_new_days=0)
    assert {item["symbol"]: item["close"] for item in result["items"]} == {
        "300001": 21, "300002": None, "300003": None,
    }


@pytest.mark.asyncio
async def test_as_of_two_dates_no_future_leak(screening_db):
    svc = ScreeningQueryService()
    q15 = await svc.query_stocks(
        conditions=None, universe={"symbols": [A]}, date="2026-01-15",
        order_by=[{"field": "ret_5d", "direction": "desc"}], **_base_flags(),
    )
    assert q15["total"] == 1
    it15 = q15["items"][0]
    assert (it15["close"], it15["pct_chg"], it15["pe"], it15["total_mv"]) == (
        10.0, 1.0, 8.0, 100.0)
    assert it15["ret_5d"] == 3.0
    assert it15["roe"] == 10.0

    q16 = await svc.query_stocks(
        conditions=None, universe={"symbols": [A]}, date="2026-01-16",
        order_by=[{"field": "ret_5d", "direction": "desc"}], **_base_flags(),
    )
    assert q16["total"] == 1
    it16 = q16["items"][0]
    assert (it16["close"], it16["pct_chg"], it16["pe"], it16["total_mv"]) == (
        12.0, 5.0, 20.0, 120.0)
    assert it16["ret_5d"] == 12.0
    assert it16["roe"] == 99.0

    future_only = {"logic": "OR", "children": [
        {"field": "close", "operator": ">", "value": 11},
        {"field": "ret_5d", "operator": ">", "value": 10},
        {"field": "roe", "operator": ">", "value": 50},
    ]}
    r15 = await svc.query_stocks(
        conditions=future_only, universe={"symbols": [A]},
        date="2026-01-15", **_base_flags(),
    )
    assert r15["total"] == 0
    r16 = await svc.query_stocks(
        conditions=future_only, universe={"symbols": [A]},
        date="2026-01-16", **_base_flags(),
    )
    assert r16["total"] == 1


@pytest.mark.asyncio
async def test_as_of_basic_projection_before_filter_and_no_pushdown(screening_db):
    svc = ScreeningQueryService()
    q15 = await svc.query_stocks(
        conditions=None, universe={"symbols": [B]}, date="2026-01-15",
        **_base_flags(),
    )
    assert q15["total"] == 1
    item = q15["items"][0]
    assert item["name"] == B
    assert item["industry"] is None
    assert item["area"] is None
    assert item["close"] == 15.0

    cond = [{"field": "industry", "operator": "==", "value": "软件"}]
    r15 = await svc.query_stocks(
        conditions=cond, universe={"symbols": [B]}, date="2026-01-15",
        **_base_flags(),
    )
    assert r15["total"] == 0
    assert r15["exclusions"]["missing"] == 1

    r16 = await svc.query_stocks(
        conditions=cond, universe={"symbols": [B]}, date="2026-01-16",
        **_base_flags(),
    )
    assert r16["total"] == 1
    assert r16["items"][0]["name"] == "未来软件"
    assert r16["items"][0]["industry"] == "软件"

    listed = await svc.query_stocks(
        conditions=None, universe={"symbols": [A, B, C]}, date="2026-01-16",
        **_base_flags(),
    )
    assert {it["symbol"] for it in listed["items"]} == {A, B}


@pytest.mark.asyncio
async def test_as_of_suspension_and_new_stock_boundary(screening_db):
    svc = ScreeningQueryService()
    e15 = await svc.query_stocks(
        conditions=None, universe={"symbols": [E]}, date="2026-01-15",
        source="tushare", exclude_st=False, exclude_suspended=True,
        exclude_new_days=0,
    )
    assert e15["total"] == 0
    assert e15["exclusions"]["suspended"] == 1

    e16 = await svc.query_stocks(
        conditions=None, universe={"symbols": [E]}, date="2026-01-16",
        source="tushare", exclude_st=False, exclude_suspended=True,
        exclude_new_days=0,
    )
    assert e16["total"] == 1
    assert e16["items"][0]["close"] == 11.0

    d12 = await svc.query_stocks(
        conditions=None, universe={"symbols": [D]}, date="2026-01-12",
        source="tushare", exclude_st=False, exclude_suspended=False,
        exclude_new_days=2,
    )
    assert d12["total"] == 0
    assert d12["exclusions"]["new"] == 1

    d14 = await svc.query_stocks(
        conditions=None, universe={"symbols": [D]}, date="2026-01-14",
        source="tushare", exclude_st=False, exclude_suspended=False,
        exclude_new_days=2,
    )
    assert d14["total"] == 1
    assert d14["items"][0]["close"] == 22.0


@pytest.mark.asyncio
async def test_as_of_expressions_and_screen_stocks_date(screening_db):
    svc = ScreeningQueryService()
    expr = {"logic": "AND", "children": [
        {"field": "industry", "operator": "==", "value": "银行"},
        {"logic": "OR", "children": [
            {"field": "close", "operator": ">", "value": 11},
            {"field": "ret_5d", "operator": ">=", "value": 3},
        ]},
        {"field": "total_mv", "operator": ">", "target_field": "circ_mv"},
    ]}
    r15 = await svc.query_stocks(
        conditions=expr, universe={"symbols": [A]}, date="2026-01-15",
        **_base_flags(),
    )
    assert r15["total"] == 1
    r16 = await svc.query_stocks(
        conditions=expr, universe={"symbols": [A]}, date="2026-01-16",
        **_base_flags(),
    )
    assert r16["total"] == 1

    not_expr = {"logic": "NOT", "children": [
        {"field": "pe_ttm", "operator": ">", "value": 10},
    ]}
    n15 = await svc.query_stocks(
        conditions=not_expr, universe={"symbols": [A]}, date="2026-01-15",
        **_base_flags(),
    )
    assert n15["total"] == 1
    n16 = await svc.query_stocks(
        conditions=not_expr, universe={"symbols": [A]}, date="2026-01-16",
        **_base_flags(),
    )
    assert n16["total"] == 0

    items, total = await svc.screen_stocks(
        conditions=[
            {"field": "pe_ttm", "operator": "==", "value": 8.0},
            {"field": "ret_5d", "operator": "==", "value": 3.0},
        ],
        source="tushare",
        date="2026-01-15",
    )
    assert total == 1
    assert items[0]["symbol"] == A
    assert items[0]["close"] == 10.0


@pytest.mark.asyncio
async def test_as_of_batch_fetch_and_no_date_regression(screening_db):
    svc = ScreeningQueryService()
    fields = ["close", "pe", "roe", "ret_5d", "industry", "name"]
    out15 = await svc.fetch_field_values_for_symbols(
        [A, B, F], fields, market="CN", source="tushare", date="2026-01-15",
    )
    assert out15[A] == {
        "close": 10.0, "pe": 8.0, "roe": 10.0, "ret_5d": 3.0,
        "industry": "银行", "name": "历史银行",
    }
    assert out15[B]["name"] == B
    assert out15[B]["industry"] is None
    assert out15[B]["close"] == 15.0
    assert out15[B]["pe"] == 30.0
    assert out15[F]["roe"] is None

    out16 = await svc.fetch_field_values_for_symbols(
        [A, B, F], fields, market="CN", source="tushare", date="2026-01-16",
    )
    assert out16[A] == {
        "close": 12.0, "pe": 20.0, "roe": 99.0, "ret_5d": 12.0,
        "industry": "银行", "name": "历史银行",
    }
    assert out16[B]["name"] == "未来软件"
    assert out16[B]["industry"] == "软件"
    assert out16[B]["close"] == 16.0
    assert out16[B]["pe"] == 35.0
    assert out16[F]["roe"] is None

    current = await svc.fetch_field_values_for_symbols(
        [A], ["close", "pe", "roe", "ret_5d"], market="CN", source="tushare",
    )
    assert current[A] == {
        "close": 99.0, "pe": 20.0, "roe": 99.0, "ret_5d": 12.0,
    }


@pytest.mark.asyncio
async def test_as_of_rejects_invalid_or_future_date(screening_db):
    svc = ScreeningQueryService()
    with pytest.raises(ScreeningDSLError):
        await svc.query_stocks(date="2026-02-30", source="tushare")
    with pytest.raises(ScreeningDSLError):
        await svc.query_stocks(date="2099-01-01", source="tushare")
    with pytest.raises(ScreeningDSLError):
        await svc.fetch_field_values_for_symbols(
            [A], ["close"], source="tushare", date="bad",
        )


@pytest.mark.parametrize("bad_date", ["", "2026-2-1", "20260201", "2026-02-29", "2099-01-01"])
def test_api_rejects_invalid_screening_dates(bad_date):
    from pydantic import ValidationError

    from app.routers.screening import ScreeningRequest

    with pytest.raises(ValidationError, match="筛选截止日"):
        ScreeningRequest(date=bad_date)


@pytest.mark.asyncio
async def test_historical_screen_applies_cutoff_to_ranking_and_provenance(screening_db):
    """同一股票旧日第一、次日落后，策略和自定义分页都按请求日排序。"""
    from app.data.storage.mongo.collections import get_collection_name
    from app.routers.screening import ScreeningRequest, run_screening
    from app.services.screening.run_service import export_run
    from app.services.workflow_service_nodes import screening_run_handler

    db = screening_db
    await db.stock_basic_info.update_one({"symbol": A}, {"$set": {"data_source": "akshare"}})
    await db.stock_daily_indicators.update_many({"symbol": A}, {"$set": {"data_source": "baostock"}})
    for symbol, scores in [(A, [95, 30]), (B, [88, 90])]:
        for day, score in zip(["2026-01-15", "2026-01-16"], scores):
            await db.stock_factor_scores.update_one(
                {"symbol": symbol, "trade_date": day},
                {"$set": {
                    "score_short_term": score, "bias_ma20": 3.0, "turnover_amp": 2.0,
                    "macd_golden_days": 3, "main_inflow_5d": 100000000,
                }},
            )
    actor = {"id": "TESTAS_SCREENING_OWNER"}
    runs = db[get_collection_name("screening_runs", "CN")]
    try:
        for strategy_id in [None, "volume_breakout"]:
            for day, expected, expected_score in [
                ("2026-01-15", A, 95), ("2026-01-16", B, 90),
            ]:
                req = ScreeningRequest(
                    date=day, universe={"symbols": [A, B]}, limit=1, exclude_new_days=0,
                    score_style="short_term", strategy_id=strategy_id,
                )
                result = (await run_screening(req, user=actor))["data"]
                assert result["date"] == day
                assert result["total"] == 2
                assert len(result["items"]) == 1
                item = result["items"][0]
                assert (item["symbol"], item["score"], item["factor_date"]) == (
                    expected, expected_score, day,
                )
                if strategy_id is not None:
                    assert result["as_of"] == day
                elif day == "2026-01-15":
                    assert item["close"] == 10 and item["pe"] == 8
                    assert item["data_source"] == "akshare"
                status = {s["domain"]: s["latest_date"] for s in result["data_status"]}
                assert status.keys() == {
                    "daily_quotes", "daily_indicators", "factor_scores", "financial_data",
                }
                assert all(not value or value <= day for value in status.values())
                stored = await runs.find_one({"run_id": result["run_id"], "user_id": actor["id"]})
                assert stored["date"] == day
                assert stored["items"][0]["factor_date"] == day
                exported = await export_run(result["run_id"], actor["id"])
                assert exported["date"] == day and exported["market"] == "CN"
                assert exported["as_of"] == stored["as_of"]
                assert exported["adj"] == stored["adj"]
                assert exported["score_style"] == stored["score_style"]
                tabular = await export_run(result["run_id"], actor["id"], fmt="csv")
                reader = csv.DictReader(io.StringIO(tabular["csv"]))
                assert reader.fieldnames[:5] == [
                    "run_id", "created_at", "conditions_summary", "strategy_id", "total",
                ]
                rows = list(reader)
                assert len(rows) == 1
                assert rows[0]["symbol"] == expected and rows[0]["date"] == day
                assert rows[0]["as_of"] == (stored["as_of"] or "")
                run = await screening_run_handler(
                    {"params": {**req.model_dump(), "user_id": actor["id"]}}
                )
                workflow = run["data"]
                assert workflow["date"] == day
                assert workflow.get("as_of") == result.get("as_of")
                assert workflow["total"] == result["total"]
                assert workflow["items"] == result["items"]
                assert workflow["score_style"] == result["score_style"]
                recorded = await export_run(workflow["run_id"], actor["id"])
                for key in ("items", "market", "date", "as_of", "score_style", "rule_flags", "kind"):
                    assert recorded[key] == exported[key], key
    finally:
        await runs.delete_many({"user_id": actor["id"]})


@pytest.mark.asyncio
async def test_no_financial_backfill_or_history_for_unlisted_symbols(screening_db):
    await screening_db.stock_factor_scores.insert_one({
        "symbol": F, "trade_date": "2026-01-15", "roe": 33, "gross_margin": 40, "debt_ratio": 10,
    })
    await screening_db.stock_daily_indicators.update_one(
        {"symbol": F, "trade_date": "2026-01-15"}, {"$set": {"roe": 99}}, upsert=True,
    )
    await screening_db.stock_daily_quotes.insert_one({
        "symbol": C, "trade_date": "2026-01-15", "period": "daily", "close": 11.1,
    })
    service = ScreeningQueryService()
    fields = ["close", "roe", "gross_margin", "debt_ratio"]
    batch = await service.fetch_field_values_for_symbols([C, F], fields, date="2026-01-15")
    assert all(value is None for value in batch[C].values())
    assert all(batch[F][key] is None for key in fields[1:])


@pytest.mark.asyncio
async def test_insight_context_uses_selected_snapshot_without_newer_factors(screening_db):
    from app.services.screening.insight_service import ScreeningInsightService

    service = ScreeningInsightService()
    rows, day = await service._fetch_factor_rows([A], "2026-01-15")
    assert day == "2026-01-15" and [r["ret_5d"] for r in rows] == [3.0]
    prompt = service._build_prompt(rows)
    assert day in prompt and "2026-01-16" not in prompt
    assert (await service._fetch_factor_rows([A], "2026-01-14"))[0] == []
    with pytest.raises(ValueError, match="同一指定交易日"):
        service._build_prompt([*rows, {"symbol": B, "trade_date": "2026-01-16"}])


@pytest.fixture
async def screening_with_data_loop(screening_db):
    """将技术指标工作线程桥接到当前测试的 Motor 主循环，结束后还原。"""
    from app.core.async_utils import get_main_loop, set_main_loop

    previous = get_main_loop()
    set_main_loop(asyncio.get_running_loop())
    try:
        yield screening_db
    finally:
        set_main_loop(previous)


@pytest.mark.asyncio
async def test_historical_technical_filter_reports_the_actual_quote_source(screening_with_data_loop):
    """技术筛选应保留最后一条可用日线来源，不能用更新的价格或基础资料来源。"""
    from app.services.screening.execution import ScreeningRequest, execute_screening

    await screening_with_data_loop.stock_daily_quotes.update_one(
        {"symbol": A, "trade_date": "2026-01-15"}, {"$set": {"data_source": "akshare"}}
    )
    request = ScreeningRequest(
        conditions=[{"field": "close", "operator": ">", "value": 0}],
        date="2026-01-15", universe={"symbols": [A]}, use_database_optimization=False,
        exclude_st=False, exclude_suspended=False, exclude_new_days=0,
    )
    result = await execute_screening(request, user_id=None)
    assert result["total"] == 1
    item = result["items"][0]
    assert (item["close"], item["trade_date"], item["data_source"]) == (10, request.date, "akshare")


@pytest.mark.parametrize("as_datetime", [False, True])
async def test_technical_cross_uses_adjusted_prices_even_when_last_factor_is_one(threaded_mongo_db, as_datetime):
    """旧因子 0.5 回到 1，末日从均线下方向上穿越；旧记录和周线不能覆盖同日日线。"""
    from app.services.screening_service import ScreeningParams, ScreeningService

    db = threaded_mongo_db
    symbol = "300001"
    cutoff = datetime(2026, 7, 21)

    def day(delta):
        dt = cutoff + timedelta(days=delta)
        return dt if as_datetime else dt.date().isoformat()

    await db.stock_basic_info.insert_one({"symbol": symbol, "market": "CN"})
    await db.stock_daily_quotes.insert_many([
        {"symbol": symbol, "period": "daily", "trade_date": day(i), "data_source": "history",
         "close": close, "volume": 100, "open": close, "high": close + 1, "low": close - 1}
        for i, close in enumerate([20] * 59 + [9, 11, 90], start=-60)
    ] + [
        {"symbol": symbol, "trade_date": day(0), "period": "weekly", "close": 100},
        {"symbol": symbol, "trade_date": day(0), "close": 99, "volume": 0},
    ])
    await db.stock_adj_factors.insert_many([
        {"symbol": symbol, "trade_date": day(i), "adj_factor": factor}
        for i, factor in [(-600, 0.5), (-1, 1.0), (1, 8.0)]
    ])
    tree = {"logic": "AND", "children": [
        {"field": "close", "operator": "cross_up", "target_field": "ma60"},
        {"field": "ma20", "operator": "==", "value": 10},
        {"field": "volume", "operator": "==", "value": 100},
    ]}
    params = ScreeningParams(date="2026-07-21", exclude_new_days=0)
    result = await asyncio.to_thread(ScreeningService().run, tree, params)
    assert result["total"] == 1
    item = result["items"][0]
    assert (item["trade_date"], item["data_source"], item["volume"]) == (params.date, "history", 100)
    assert (item["close"], item["ma20"], item["ma60"]) == (11, 10, 10)
    assert item["pct_chg"] == pytest.approx((11 / 9 - 1) * 100)
    assert item["hits"][0]["actual_target"] == 10
    assert all(item[field] is not None for field in ("rsi14", "dif", "dea", "macd_hist", "kdj_k", "kdj_d", "kdj_j"))


async def test_technical_exclusions_and_sparse_close_only_quotes(threaded_mongo_db):
    from app.services.screening_service import ScreeningParams, ScreeningService

    db = threaded_mongo_db
    cutoff = "2026-07-21"
    symbols = [f"{300001 + i:06}" for i in range(6)]
    await db.stock_basic_info.insert_many([
        {"symbol": symbol, "name": "ST名称" if i == 1 else "公司", "market": "CN",
         "updated_at": "2026-01-01", "list_date": cutoff if i == 2 else "2020-01-01"}
        for i, symbol in enumerate(symbols)
    ])
    await db.stock_daily_quotes.insert_many([
        {"symbol": symbols[0], "trade_date": cutoff, "close": 12.0, "volume": 100, "pct_chg": 0},
        {"symbol": symbols[2], "trade_date": cutoff, "close": 1, "volume": 100},
        {"symbol": symbols[3], "trade_date": cutoff, "close": 5, "volume": 0},
        {"symbol": symbols[4], "trade_date": cutoff, "close": 6, "period": "weekly"},
        {"symbol": symbols[5], "trade_date": "2026-07-22", "close": 7},
    ])
    await db.trade_calendar.insert_many([
        {"exchange": "SSE", "cal_date": day, "is_open": True} for day in ("2026-07-20", cutoff)
    ])
    params = ScreeningParams(date=cutoff, exclude_new_days=2)
    condition = {"field": "ma20", "operator": ">", "value": 0}
    result = await asyncio.to_thread(ScreeningService().run, condition, params)
    assert result["exclusions"] == {"st": 1, "suspended": 1, "new": 1, "missing": 2}
    assert result["total"] + sum(result["exclusions"].values()) == len(symbols)
    assert [(v["symbol"], v["ma20"], v["pct_chg"], v["kdj_k"]) for v in result["items"]] == [
        (symbols[0], 12, 0, None)
    ]


@pytest.mark.parametrize("with_calendar", [True, False])
async def test_technical_new_stock_counts_mixed_dates_once(threaded_mongo_db, with_calendar):
    """无日历时回退到日线。两种存储格式在截止日都算开市，重复日期不增加上市天数。"""
    from app.services.screening_service import ScreeningParams, ScreeningService

    db = threaded_mongo_db
    symbol, cutoff = "300003", "2026-03-20"
    dates = [datetime(2026, 3, 19), datetime(2026, 3, 20, 15), cutoff, "2026-03-23"]
    await db.stock_basic_info.insert_one({"symbol": symbol, "market": "CN", "list_date": "2026-03-19"})
    await db.stock_daily_quotes.insert_many([
        {"symbol": symbol, "trade_date": day, "close": 10, "volume": 100} for day in dates
    ] + [{"symbol": symbol, "period": "weekly", "trade_date": "2026-03-27", "close": 99}])
    if with_calendar:
        await db.trade_calendar.insert_many([{"cal_date": day, "is_open": True} for day in dates])

    service = ScreeningService()
    condition = {"field": "ma20", "operator": ">", "value": 0}
    for limit, expected in [(2, 1), (3, 0)]:
        params = ScreeningParams(date=cutoff, exclude_new_days=limit)
        result = await asyncio.to_thread(service.run, condition, params)
        assert (result["total"], result["exclusions"]["new"]) == (expected, 1 - expected)
    query = ScreeningQueryService()
    assert await query.get_trade_dates(start="2026-03-19", end=cutoff) == ["2026-03-19", cutoff]
    assert await query.get_trade_dates() == ["2026-03-19", cutoff, "2026-03-23"]
    assert await query.get_latest_trade_date() == "2026-03-23"


async def test_technical_crossing_boundaries_nested_conditions_and_order(threaded_mongo_db):
    """昨日相等可穿越，今日相等不算穿越。只缺昨收时不把可用的昨日均线也记为缺失。"""
    from app.models import screening_dsl as dsl
    from app.services.screening_service import ScreeningParams, ScreeningService

    db = threaded_mongo_db
    codes = ["300010", "300011", "300012", "300013"]
    await db.stock_basic_info.insert_many([{"symbol": symbol, "market": "CN"} for symbol in codes])
    days = ["2026-03-17", "2026-03-18", "2026-03-19"]
    await db.stock_daily_quotes.insert_many([
        {"symbol": code, "trade_date": day, "close": close, "volume": volume}
        for code, prices, volume in zip(codes, ([10, 10, 11], [10, 10, 9], [10, 10, 10], [10, None, 12]), (1, 2, 3, 4))
        for day, close in zip(days, prices)
    ])
    up = {"field": "close", "operator": "cross_up", "target_field": "ma20"}
    down = {**up, "operator": "cross_down"}
    tree = {"logic": "AND", "children": [
        {"field": "close", "operator": ">=", "value": 9},
        {"logic": "OR", "children": [up, down, {"field": "volume", "operator": "==", "value": 4}]},
    ]}
    params = ScreeningParams(
        date=days[-1], exclude_new_days=0, order_by=[{"field": "ma20", "direction": "desc"}]
    )
    result = await asyncio.to_thread(ScreeningService().run, tree, params)
    assert [it["symbol"] for it in result["items"]] == [codes[3], codes[0], codes[1]]
    for item, previous, operator in zip(result["items"], [None, 10, 10], ["==", "cross_up", "cross_down"]):
        assert item["hits"][-1]["operator"] == operator
        assert item["missing_fields"] == (["close"] if previous is None else [])
        prior = {"close": previous, "ma20": 10}
        detail = dsl.evaluate_detail(dsl.normalize_tree(tree), item.get, get_previous=prior.get)
        assert detail == {"matched": True, "hits": item["hits"], "missing_fields": item["missing_fields"]}
    assert not dsl.evaluate_detail(up, result["items"][1].get)["matched"]


@pytest.mark.asyncio
@pytest.mark.parametrize("params", [{"strategy_id": "volume_breakout"}, {"use_database_optimization": False}])
async def test_a_share_only_filters_reject_a_different_market(screening_with_data_loop, params):
    """不能用 A 股策略或 A 股技术指标响应其他市场的请求。"""
    from app.services.screening.execution import ScreeningRequest, execute_screening

    request = ScreeningRequest(
        market="HK", universe={"symbols": [A]}, date="2026-01-15",
        conditions=[{"field": "close", "operator": ">", "value": 0}], **params,
    )
    with pytest.raises(ScreeningDSLError, match="CN"):
        await execute_screening(request, user_id=None)
