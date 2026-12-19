"""财报质量因子的时点可见性与 Tushare 实际公告日回归（真实 MongoDB）。"""

import math
from datetime import date, timedelta

import pandas as pd
import pytest

from app.data.core.as_of import as_of_day
from app.data.factors.engine import FactorScoreEngine
from app.data.sources.cn.tushare.adapter import TushareCNAdapter
from app.data.storage.mongo.collections import get_collection_name

pytestmark = pytest.mark.requires_db

QUALITY_COLS = ["roe", "gross_margin", "net_profit_yoy", "debt_ratio"]


def _fin(symbol, rp, ann, roe, np_, **extra):
    doc = {
        "symbol": symbol, "market": "CN", "data_source": "test",
        "report_period": rp, "statement_type": "indicator",
        "announce_date": ann, "roe": roe, "net_profit": np_,
        "gross_margin": 30.0, "debt_ratio": 40.0,
    }
    doc.update(extra)
    return doc


def _quality_row(df, symbol):
    return df.loc[symbol, QUALITY_COLS]


def _weekdays(end, n):
    days, d = [], end
    while len(days) < n:
        if d.weekday() < 5:
            days.append(f"{d:%Y-%m-%d}")
        d -= timedelta(days=1)
    return sorted(days)


async def test_quality_visibility_filters_invalid_rows(patrol_db):
    """缺失/空串/非法/晚公告/未来报告期不得参与；紧凑日、截止当日与同期比较可用。"""
    coll = patrol_db[get_collection_name("financial_data", "CN")]
    await coll.insert_many([
        # 000001：唯一合格最新期用紧凑公告日，上年同期用于同比
        _fin("000001", "2025-12-31", "20260420", 15.0, 120.0),
        _fin("000001", "2024-12-31", "2025-04-20", 9.0, 100.0),
        _fin("000001", "2026-06-30", None, 99.0, 990.0),
        _fin("000001", "2026-09-30", "", 98.0, 980.0),
        _fin("000001", "2026-09-30", "2026-02-30", 97.0, 970.0),
        _fin("000001", "2026-09-30", "2026-11-05", 96.0, 960.0),
        _fin("000001", "2026-12-31", "2026-10-15", 95.0, 950.0),
        # 000002：全部不合格 → 指标缺失，不得补零
        _fin("000002", "2026-06-30", None, 88.0, 880.0),
        _fin("000002", "2026-09-30", "", 87.0, 870.0),
        _fin("000002", "2026-09-30", "2026-02-30", 86.0, 860.0),
        _fin("000002", "2026-09-30", "2026-11-05", 85.0, 850.0),
        # 000003：截止当日公告有效，晚公告与未来报告期被排除
        _fin("000003", "2026-06-30", "2026-10-31", 21.0, 60.0),
        _fin("000003", "2026-09-30", "2026-11-01", 99.0, 990.0),
        _fin("000003", "2026-12-31", "2026-10-15", 88.0, 880.0),
    ])
    got = await FactorScoreEngine()._compute_quality("CN", as_of="2026-10-31")
    row1 = _quality_row(got, "000001")
    assert row1["roe"] == 15.0
    assert math.isclose(row1["net_profit_yoy"], 20.0)
    assert "000002" not in got.index
    row3 = _quality_row(got, "000003")
    assert row3["roe"] == 21.0
    assert pd.isna(row3["net_profit_yoy"])


async def test_quality_as_of_parses_timezone_and_compact_dates(patrol_db):
    assert as_of_day("2026-10-29T16:30:00+00:00") == "2026-10-30"
    coll = patrol_db[get_collection_name("financial_data", "CN")]
    await coll.insert_one(_fin("000004", "2026-06-30", "2026-10-30", 33.0, 70.0))
    engine = FactorScoreEngine()
    # UTC 16:30 = 上海次日 00:30，公告日已到
    got = await engine._compute_quality("CN", as_of="2026-10-29T16:30:00+00:00")
    assert _quality_row(got, "000004")["roe"] == 33.0
    # UTC 15:59:59 = 上海 23:59:59，公告日未到
    got = await engine._compute_quality("CN", as_of="2026-10-29T15:59:59+00:00")
    assert got.empty
    got = await engine._compute_quality("CN", as_of="20261030")
    assert _quality_row(got, "000004")["roe"] == 33.0


async def test_quality_backfill_uses_trade_date_cutoff(patrol_db):
    dates = _weekdays(date(2026, 10, 30), 75)
    await patrol_db[get_collection_name("basic_info", "CN")].insert_one(
        {"symbol": "000001", "market": "CN", "name": "样本", "industry": "银行"})
    await patrol_db[get_collection_name("daily_quotes", "CN")].insert_many([
        {"symbol": "000001", "trade_date": d, "period": "daily",
         "close": 10.0 + i * 0.01, "volume": 1_000_000.0,
         "amount": 10_000_000.0, "data_source": "test"}
        for i, d in enumerate(dates)])
    await patrol_db[get_collection_name("financial_data", "CN")].insert_many([
        _fin("000001", "2025-06-30", dates[15], 9.0, 100.0),
        _fin("000001", "2025-12-31", dates[40], 7.0, 100.0),
        _fin("000001", "2026-06-30", dates[70], 13.0, 130.0),
    ])
    engine = FactorScoreEngine()
    fs = patrol_db[get_collection_name("factor_scores", "CN")]
    # 前一计算日有足够的行情样本，但当期财报尚未公告。
    early, late = dates[65], dates[-1]
    res = await engine.compute_and_store("CN", as_of=early)
    assert res["status"] == "ok" and res["trade_date"] == early
    doc = await fs.find_one({"trade_date": early, "symbol": "000001"})
    assert doc["roe"] == 7.0 and doc["net_profit_yoy"] is None
    res = await engine.compute_and_store("CN", as_of=late.replace("-", ""))
    assert res["status"] == "ok" and res["trade_date"] == late
    doc = await fs.find_one({"trade_date": late, "symbol": "000001"})
    assert doc["roe"] == 13.0
    assert math.isclose(doc["net_profit_yoy"], 30.0)
    await fs.delete_one({"trade_date": late, "symbol": "000001"})
    res = await engine.backfill_missing("CN", lookback=1, max_dates=1)
    assert res["status"] == "ok" and res["filled"] == [late]
    doc = await fs.find_one({"trade_date": late, "symbol": "000001"})
    assert doc["roe"] == 13.0
    # 休市日 as_of 不得用前一交易日覆盖
    res = await engine.compute_and_store("CN", as_of="2026-10-31")
    assert res["status"] == "skipped" and res["reason"] == "as_of_not_available"
    assert await fs.count_documents({"trade_date": "2026-10-31"}) == 0


def test_tushare_adapter_prefers_actual_announce_date():
    adapter = TushareCNAdapter()
    rows = [
        {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20260820",
         "f_ann_date": "20260825"},
        {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20260820",
         "f_ann_date": "bad-date"},
        {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20260820"},
        {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20260820",
         "f_ann_date": ""},
        {"ts_code": "000001.SZ", "end_date": "20260630"},
    ]
    out = adapter.adapt_financial_data(rows)
    assert [x.announce_date for x in out] == [
        "2026-08-25", None, "2026-08-20", "2026-08-20", None]
    assert out[4].report_period == "2026-06-30"


async def test_quality_uses_same_quarter_and_revision_as_history(patrol_db, data_interface):
    """同股同季度优先合并行，同步规则不能让别的报表替补缺失的同比基数。"""
    coll = patrol_db[get_collection_name("financial_data", "CN")]
    await coll.insert_many([
        _fin("000001", "2026Q2", "20260826", 17, 120),
        _fin("000001", "2026-06-30", "2026-08-25", 14, 110),
        _fin("000001", "2026-06-30", "2026-08-27", 44, 130, statement_type="other"),
        _fin("000001", "2025Q2", "2025-08-25", 12, 100),
        _fin("000002", "2026Q2", "2026-08-25", 20, 200),
        _fin("000002", "2025Q2", "2025-08-25", 18, None),
        _fin("000002", "2025Q2", "2025-08-24", 16, 100, statement_type="income"),
    ])
    cutoff = "2026-08-27"
    latest = await data_interface.read_latest("CN", "financial_data", "000001", as_of_date=cutoff)
    result = await FactorScoreEngine()._compute_quality("CN", as_of=cutoff)
    assert result.loc["000001", "roe"] == latest["roe"] == 17
    assert math.isclose(result.loc["000001", "net_profit_yoy"], 20)
    assert math.isnan(result.loc["000002", "net_profit_yoy"])
