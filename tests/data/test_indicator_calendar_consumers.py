"""每日指标日历消费测试：休市指标不得进入筛选、统计与因子分位。

真实 MongoDB（patrol_db 独立库）+ 真实筛选/因子入口，无 mock。
唯一标的 TESTCAL01：61 个交易日 + 1 个周中休市日（2026-10-01）
+ 2 个周末休市日（2026-11-07/08）；休市行指标值与前一交易日方向相反，
分别检验普通筛选下推、历史筛选、字段统计与估值因子分位。
"""

import math
from datetime import date, timedelta

import pytest

from app.data.factors.engine import FactorScoreEngine
from app.data.query.screening_query import ScreeningQueryService
from app.data.storage.mongo.collections import get_collection_name

pytestmark = pytest.mark.requires_db

SYM = "TESTCAL01"
_END = date(2026, 11, 6)
_CLOSED_INTERIOR = "2026-10-01"
_CLOSED_WEEKEND = ["2026-11-07", "2026-11-08"]
# 61 个交易日：30 天 pe=10/pb=1，30 天 pe=30/pb=3，末日 pe=20/pb=2
# 分位 = (30 个 10 + 1 个 20) / 61；休市行 pe=5/pb=0.1 不得计入分母或成为末日
_EXPECTED_PCT = 31 / 61 * 100.0


def _trading_dates() -> list:
    days, cur = [], _END
    while len(days) < 61:
        text = cur.isoformat()
        if cur.weekday() < 5 and text != _CLOSED_INTERIOR:
            days.append(text)
        cur -= timedelta(days=1)
    return sorted(days)


async def _seed(db):
    trading = _trading_dates()
    open_dates = set(trading)
    await db[get_collection_name("basic_info", "CN")].insert_one({
        "symbol": SYM, "name": "日历测试", "industry": "银行", "area": "北京",
        "market": "主板", "exchange": "SSE", "list_date": "2020-01-01",
        "data_source": "test", "updated_at": "2026-01-01T00:00:00+00:00",
    })

    indicators, quotes = [], []
    for i, day in enumerate(trading):
        pe, pb = ((10.0, 1.0) if i < 30
                  else (30.0, 3.0) if i < 60 else (20.0, 2.0))
        indicators.append({
            "symbol": SYM, "trade_date": day, "pe_ttm": pe, "pb": pb,
            "dividend_yield": 3.0, "volume_ratio": 1.2,
            "total_mv": 100e8, "circ_mv": 80e8, "turnover_rate": 1.0,
            "roe": 10.0, "data_source": "test",
        })
        quotes.append({
            "symbol": SYM, "trade_date": day, "period": "daily",
            "close": 10.0, "volume": 1_000_000, "amount": 1e7,
            "turnover_rate": 1.0, "pct_chg": 0.0, "data_source": "test",
        })
    for day in [_CLOSED_INTERIOR, *_CLOSED_WEEKEND]:
        indicators.append({
            "symbol": SYM, "trade_date": day, "pe_ttm": 5.0, "pb": 0.1,
            "dividend_yield": 30.0, "volume_ratio": 12.0,
            "total_mv": 100e8, "circ_mv": 80e8, "turnover_rate": 1.0,
            "roe": 10.0, "data_source": "test",
        })
    await db[get_collection_name("daily_indicators", "CN")].insert_many(indicators)
    await db[get_collection_name("daily_quotes", "CN")].insert_many(quotes)

    calendar, cur = [], date.fromisoformat(trading[0])
    end = date.fromisoformat(_CLOSED_WEEKEND[-1])
    while cur <= end:
        day = cur.isoformat()
        calendar.append({
            "exchange": "SSE", "cal_date": day,
            "is_open": day in open_dates, "data_source": "test",
        })
        cur += timedelta(days=1)
    await db[get_collection_name("trade_calendar", "CN")].insert_many(calendar)


@pytest.mark.asyncio
async def test_ordinary_screening_pushdown_ignores_closed_indicator(patrol_db):
    await _seed(patrol_db)
    svc = ScreeningQueryService()
    hit = await svc.query_stocks(
        conditions=[{"field": "pe", "operator": ">=", "value": 15}],
    )
    assert hit["total"] == 1
    assert hit["items"][0]["symbol"] == SYM
    assert hit["items"][0]["pe"] == 20.0
    assert hit["items"][0]["pb"] == 2.0

    miss = await svc.query_stocks(
        conditions=[{"field": "pe", "operator": "<", "value": 10}],
    )
    assert miss["total"] == 0


@pytest.mark.asyncio
async def test_historical_screening_on_closed_cutoff_falls_back(patrol_db):
    await _seed(patrol_db)
    svc = ScreeningQueryService()
    result = await svc.query_stocks(
        conditions=[{"field": "pe", "operator": ">=", "value": 15}],
        date="2026-11-08",
    )
    assert result["total"] == 1
    item = result["items"][0]
    assert item["symbol"] == SYM
    assert item["pe"] == 20.0
    assert item["trade_date"] == _END.isoformat()


@pytest.mark.asyncio
async def test_field_statistics_ignores_closed_latest_row(patrol_db):
    await _seed(patrol_db)
    stats = await ScreeningQueryService().get_field_statistics("pe")
    assert stats["count"] == 1
    assert stats["min"] == 20.0
    assert stats["max"] == 20.0
    assert stats["avg"] == 20.0


@pytest.mark.asyncio
async def test_factor_valuation_percentile_excludes_closed_rows(patrol_db):
    await _seed(patrol_db)
    df = await FactorScoreEngine().compute_factors("CN")
    row = df.set_index("symbol").loc[SYM]
    assert math.isclose(row["pe_ttm_percentile"], _EXPECTED_PCT, rel_tol=1e-9)
    assert math.isclose(row["pb_percentile"], _EXPECTED_PCT, rel_tol=1e-9)
    assert row["dividend_yield"] == 3.0
    assert row["volume_ratio"] == 1.2
