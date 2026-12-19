"""筛选字段一致性回归：市值单位、pb_mrq 独立来源/零值、量比优先与回退。

真实 MongoDB 独立库，走真实筛选与输出路径；适配器用例使用真实 DataFrame。
"""

import pandas as pd
import pytest

from app.data.query.screening_query import ScreeningQueryService
from app.data.sources.cn.akshare.adapter import AKShareCNAdapter
from app.data.sources.cn.tushare.adapter import TushareCNAdapter
from app.data.sources.cn.tushare.api.daily_indicators import _DAILY_BASIC_FIELDS
from app.data.storage.mongo.collections import get_collection_name

pytestmark = pytest.mark.requires_db

P1, P2, P3, P4 = "TESTP01", "TESTP02", "TESTP03", "TESTP04"
SYMS = [P1, P2, P3, P4]
DAY = "2026-01-15"
BASE = {
    "source": "tushare",
    "exclude_st": False,
    "exclude_suspended": False,
    "exclude_new_days": 0,
}
EXPECTED_MV = {
    P1: (200.0, 50.0),
    P2: (150.0, 100.0),
    P3: (300.0, 49.99),
    P4: (100.01, 100.01),
}


@pytest.fixture
async def screening_db(patrol_db):
    """P1/P2 卡流通市值 50/100 亿端点，P3/P4 在区间外；普通 pb 与 pb_mrq 分开造。"""
    db = patrol_db
    await db[get_collection_name("basic_info", "CN")].insert_many(
        [
            {
                "symbol": s,
                "name": f"一致性{s[-1]}",
                "industry": "银行",
                "area": "北京",
                "market": "主板",
                "exchange": "SSE",
                "list_date": "2020-01-01",
                "data_source": "tushare",
                "updated_at": "2026-01-10T00:00:00+00:00",
            }
            for s in SYMS
        ]
    )
    indicators = [
        {"symbol": P1, "total_mv": 200e8, "circ_mv": 50e8, "pb": 1.0, "pb_mrq": 0.0, "volume_ratio": 0.0},
        {"symbol": P2, "total_mv": 150e8, "circ_mv": 100e8, "pb": 2.0},
        {"symbol": P3, "total_mv": 300e8, "circ_mv": 49.99e8, "pb": 3.0, "pb_mrq": 1.5, "volume_ratio": 1.2},
        {"symbol": P4, "total_mv": 100.01e8, "circ_mv": 100.01e8, "pb": 4.0, "volume_ratio": None},
    ]
    for idx, doc in enumerate(indicators, start=1):
        doc.update({"trade_date": DAY, "pe_ttm": float(idx * 10), "data_source": "tushare"})
    await db[get_collection_name("daily_indicators", "CN")].insert_many(indicators)
    await db[get_collection_name("factor_scores", "CN")].insert_many(
        [
            {"symbol": P1, "trade_date": DAY, "volume_ratio": 9.0, "data_source": "computed"},
            {"symbol": P2, "trade_date": DAY, "volume_ratio": 2.5, "data_source": "computed"},
            {"symbol": P3, "trade_date": DAY, "volume_ratio": 8.0, "data_source": "computed"},
            {"symbol": P4, "trade_date": DAY, "volume_ratio": None, "data_source": "computed"},
        ]
    )
    return db


async def _query(conditions, date, **extra):
    return await ScreeningQueryService().query_stocks(conditions=conditions, date=date, **BASE, **extra)


@pytest.mark.asyncio
@pytest.mark.parametrize("date", [DAY, None], ids=["historical", "realtime"])
@pytest.mark.parametrize(
    "condition,expected",
    [
        ({"field": "circ_mv", "operator": "between", "value": [50, 100]}, {P1, P2}),
        ({"field": "circ_mv", "operator": "in", "value": [50, 100]}, {P1, P2}),
        ({"field": "circ_mv", "operator": "==", "value": 50}, {P1}),
        ({"field": "circ_mv", "operator": "==", "value": 100}, {P2}),
        ({"field": "circ_mv", "operator": "<", "value": 50}, {P3}),
        ({"field": "circ_mv", "operator": ">", "value": 100}, {P4}),
        ({"field": "total_mv", "operator": "between", "value": [150, 200]}, {P1, P2}),
        ({"field": "total_mv", "operator": ">", "target_field": "circ_mv"}, {P1, P2, P3}),
    ],
    ids=[
        "circ_between",
        "circ_in",
        "circ_eq_lo",
        "circ_eq_hi",
        "circ_below",
        "circ_above",
        "total_between",
        "field_compare",
    ],
)
async def test_market_cap_input_bounds_and_output_units(screening_db, date, condition, expected):
    res = await _query([condition], date)
    assert {item["symbol"] for item in res["items"]} == expected
    for item in res["items"]:
        assert (item["total_mv"], item["circ_mv"]) == EXPECTED_MV[item["symbol"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("date", [DAY, None], ids=["historical", "realtime"])
async def test_pb_mrq_explicit_field_zero_and_output(screening_db, date):
    zero = await _query([{"field": "pb_mrq", "operator": "==", "value": 0}], date)
    assert [i["symbol"] for i in zero["items"]] == [P1]
    assert zero["items"][0]["pb_mrq"] == 0.0

    positive = await _query([{"field": "pb_mrq", "operator": ">", "value": 0}], date)
    assert [i["symbol"] for i in positive["items"]] == [P3]

    ranged = await _query([{"field": "pb_mrq", "operator": "<", "value": 10}], date)
    assert {i["symbol"] for i in ranged["items"]} == {P1, P3}
    assert ranged["exclusions"]["missing"] == 2

    all_rows = await _query([{"field": "pe_ttm", "operator": ">", "value": 0}], date)
    by_sym = {i["symbol"]: i for i in all_rows["items"]}
    assert set(by_sym) == set(SYMS)
    assert by_sym[P1]["pb_mrq"] == 0.0
    assert by_sym[P3]["pb_mrq"] == 1.5
    assert by_sym[P2]["pb"] == 2.0 and by_sym[P2]["pb_mrq"] is None
    assert by_sym[P4]["pb_mrq"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("date", [DAY, None], ids=["historical", "realtime"])
async def test_volume_ratio_priority_fallback_sort_and_output(screening_db, date):
    res = await _query(
        [{"field": "volume_ratio", "operator": "<", "value": 3}],
        date,
        order_by=[{"field": "volume_ratio", "direction": "asc"}],
    )
    assert [i["symbol"] for i in res["items"]] == [P1, P3, P2]
    assert [i["volume_ratio"] for i in res["items"]] == [0.0, 1.2, 2.5]
    assert res["total"] == 3

    zero = await _query([{"field": "volume_ratio", "operator": "<=", "value": 0}], date)
    assert [i["symbol"] for i in zero["items"]] == [P1]
    assert zero["items"][0]["volume_ratio"] == 0.0

    ordered = await _query(
        [{"field": "pe_ttm", "operator": ">", "value": 0}],
        date,
        order_by=[{"field": "volume_ratio", "direction": "asc"}],
    )
    by_sym = {i["symbol"]: i["volume_ratio"] for i in ordered["items"]}
    assert by_sym == {P1: 0.0, P2: 2.5, P3: 1.2, P4: None}


def test_tushare_adapter_daily_indicators_contract():
    df = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "trade_date": 20260115,
                "total_mv": 100000.0,
                "circ_mv": 50000.0,
                "pb": 1.2,
                "pb_mrq": 0.0,
                "volume_ratio": 0.0,
            },
            {"ts_code": "000002.SZ", "trade_date": 20260115, "total_mv": 200000.0, "circ_mv": 100000.0, "pb": 2.5},
        ]
    )
    rows = TushareCNAdapter().adapt_daily_indicators(df)
    assert [(r.symbol, r.total_mv, r.circ_mv) for r in rows] == [
        ("000001", 100000.0 * 10000, 50000.0 * 10000),
        ("000002", 200000.0 * 10000, 100000.0 * 10000),
    ]
    assert (rows[0].pb_mrq, rows[0].volume_ratio) == (0.0, 0.0)
    assert rows[1].pb == 2.5 and rows[1].pb_mrq is None
    assert rows[1].volume_ratio is None
    assert "pb_mrq" not in _DAILY_BASIC_FIELDS


def test_akshare_adapter_daily_indicators_contract():
    df = pd.DataFrame(
        [
            {
                "代码": "000001",
                "日期": "2026-01-15",
                "总市值": 120.0,
                "流通市值": 90.0,
                "市净率": 1.8,
                "pb_mrq": 0.0,
                "量比": 0.0,
            },
            {"代码": "000002", "日期": "2026-01-15", "总市值": 80.0, "流通市值": 50.0, "市净率": 2.2},
        ]
    )
    rows = AKShareCNAdapter().adapt_daily_indicators(df)
    assert [(r.symbol, r.total_mv, r.circ_mv) for r in rows] == [
        ("000001", 120.0 * 1e8, 90.0 * 1e8),
        ("000002", 80.0 * 1e8, 50.0 * 1e8),
    ]
    assert (rows[0].pb_mrq, rows[0].volume_ratio) == (0.0, 0.0)
    assert rows[1].pb == 2.2 and rows[1].pb_mrq is None
    assert rows[1].volume_ratio is None


# ── EnhancedScreeningService 真实服务：数据库优化路径与传统路径一致 ──

_TRADITIONAL_FIELDS = ("volume_ratio", "pb_mrq", "circ_mv")
_THREE_FIELDS_EXPECTED = {
    P1: (0.0, 0.0, 50.0),
    P3: (1.2, 1.5, 49.99),
    P2: (2.5, None, 100.0),
    P4: (None, None, 100.01),
}


@pytest.fixture
async def screening_with_main_loop(screening_db):
    """传统路径的取数线程经 run_async 桥回当前测试事件循环，结束后还原。"""
    import asyncio

    from app.core.async_utils import get_main_loop, set_main_loop

    previous = get_main_loop()
    set_main_loop(asyncio.get_running_loop())
    try:
        yield screening_db
    finally:
        set_main_loop(previous)


def _assert_three_fields(item):
    for field, expected in zip(_TRADITIONAL_FIELDS, _THREE_FIELDS_EXPECTED[item["symbol"]]):
        actual = item[field]
        if expected is None:
            assert actual is None, f"{item['symbol']} {field} 应为 None，实际 {actual!r}"
        else:
            assert actual == pytest.approx(expected), f"{item['symbol']} {field}: {actual!r} != {expected!r}"


@pytest.mark.asyncio
@pytest.mark.parametrize("date", [DAY, None], ids=["historical", "realtime"])
async def test_enhanced_screen_stocks_traditional_matches_database_path(screening_with_main_loop, date):
    """真实 EnhancedScreeningService 传统路径与数据库路径三字段同值且排序一致。"""
    from app.services.enhanced_screening_service import EnhancedScreeningService

    order_by = [
        {"field": "volume_ratio", "direction": "asc"},
        {"field": "pb_mrq", "direction": "desc"},
        {"field": "circ_mv", "direction": "desc"},
    ]
    common = dict(
        conditions=[{"field": "pe_ttm", "operator": ">", "value": 0}],
        date=date,
        order_by=order_by,
        exclude_st=False,
        exclude_suspended=False,
        exclude_new_days=0,
    )
    service = EnhancedScreeningService()
    traditional = await service.screen_stocks(use_database_optimization=False, **common)
    database = await service.screen_stocks(use_database_optimization=True, **common)

    assert traditional["optimization_used"] == "traditional"
    assert traditional["total"] == database["total"] == 4
    assert [i["symbol"] for i in traditional["items"]] == [P1, P3, P2, P4]
    assert [i["symbol"] for i in database["items"]] == [P1, P3, P2, P4]

    trad_by = {i["symbol"]: i for i in traditional["items"]}
    db_by = {i["symbol"]: i for i in database["items"]}
    assert set(trad_by) == set(db_by) == set(SYMS)
    for sym in SYMS:
        _assert_three_fields(trad_by[sym])
        _assert_three_fields(db_by[sym])
        for field in _TRADITIONAL_FIELDS:
            t_val, d_val = trad_by[sym][field], db_by[sym][field]
            if t_val is None or d_val is None:
                assert t_val is None and d_val is None, f"{sym} {field} 缺失态不一致"
            else:
                assert t_val == pytest.approx(d_val), f"{sym} {field}: {t_val!r} != {d_val!r}"


@pytest.mark.asyncio
@pytest.mark.parametrize("date", [DAY, None], ids=["historical", "realtime"])
async def test_enhanced_screen_stocks_routes_volume_ratio_to_traditional(screening_with_main_loop, date):
    """量比字段路由到传统路径：0 优先于因子、缺失回退因子、排序 None 最后。"""
    from app.services.enhanced_screening_service import EnhancedScreeningService

    service = EnhancedScreeningService()
    common = dict(
        date=date,
        exclude_st=False,
        exclude_suspended=False,
        exclude_new_days=0,
    )
    ranged = await service.screen_stocks(
        conditions=[{"field": "volume_ratio", "operator": "<", "value": 3}],
        order_by=[{"field": "volume_ratio", "direction": "asc"}],
        **common,
    )
    assert ranged["optimization_used"] == "traditional"
    assert ranged["analysis"]["needs_technical_indicators"] is True
    assert ranged["total"] == 3
    assert [i["symbol"] for i in ranged["items"]] == [P1, P3, P2]
    assert [i["volume_ratio"] for i in ranged["items"]] == [0.0, 1.2, 2.5]

    zero = await service.screen_stocks(
        conditions=[{"field": "volume_ratio", "operator": "<=", "value": 0}],
        **common,
    )
    assert zero["total"] == 1
    assert [i["symbol"] for i in zero["items"]] == [P1]
    assert zero["items"][0]["volume_ratio"] == 0.0
