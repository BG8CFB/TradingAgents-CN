"""历史财报多入口查询的真实隔离库回归（DataInterface.read / read_latest / 筛选）。"""

from datetime import datetime

import pytest

from app.data.query.screening_query import ScreeningQueryService
from app.data.storage.mongo.collections import get_collection_name

pytestmark = pytest.mark.requires_db

_MISSING = object()


def _fin(symbol, rp, ann, **extra):
    doc = {
        "symbol": symbol, "market": "CN", "data_source": "test",
        "statement_type": "indicator", "report_period": rp, "announce_date": ann,
        "roe": 1.0, "gross_margin": 10.0, "debt_ratio": 20.0,
    }
    doc.update(extra)
    return {key: value for key, value in doc.items() if value is not _MISSING}


def _fin_coll(db):
    return db[get_collection_name("financial_data", "CN")]


async def test_read_as_of_formats_and_invalid_rows(patrol_db, data_interface):
    """紧凑日、斜杠日、BSON 日期、ISO 时间与季度编码兼容；无效/未来/缺日期排除。"""
    coll = _fin_coll(patrol_db)
    await coll.insert_many([
        _fin("000001", "2025-12-31", "20260420", roe=120.0),
        _fin("000001", "2025Q3", "2025/10/25", roe=90.0),
        _fin("000001", "2025-06-30", datetime(2025, 8, 20), roe=80.0),
        _fin("000001", "2025-03-31", "2025-04-20T09:30:00+08:00", roe=70.0),
        # 未来报告期、未来公告日、缺公告日、缺报告期、无效日期均不可见
        _fin("000001", "2026-06-30", "2026-01-01", roe=999.0),
        _fin("000001", "2026-03-31", "2026-04-21", roe=998.0),
        _fin("000001", "2025-12-31", _MISSING, roe=997.0),
        _fin("000001", _MISSING, "2026-01-10", roe=996.0),
        _fin("000001", "2025-12-31", "2026-02-30", roe=995.0),
        _fin("000001", "2025-02-30", "2025-04-20", roe=994.0),
        _fin("000001", "", "", roe=993.0),
        _fin("000002", "2026-06-30", "2026-01-01", roe=1.0),
        _fin("000002", "2025-12-31", None, roe=2.0),
    ])

    env = await data_interface.read(
        "CN", "financial_data", symbol="000001", as_of="2026-04-20")
    rows = env["data"]
    assert [r["report_period"] for r in rows] == [
        "2025-12-31", "2025Q3", "2025-06-30", "2025-03-31"]
    assert rows[0]["announce_date"] == "20260420"  # 保留原始表示
    assert rows[0]["roe"] == 120.0
    assert env["data_cutoff"] == "2026-04-20"  # 截止日为标准化公告日

    empty = await data_interface.read(
        "CN", "financial_data", symbol="000002", as_of="2026-04-20")
    assert empty["data"] == [] and empty["data_cutoff"] is None


async def test_read_as_of_range_limit_and_statement_type(patrol_db, data_interface):
    """报告期区间含两端、在 limit 前过滤，兼容季度，statement_type 过滤生效。"""
    coll = _fin_coll(patrol_db)
    await coll.insert_many([
        _fin("000003", "2025-12-31", "2026-04-20", roe=4.0),
        _fin("000003", "2025Q3", "2025-10-25", roe=3.0),
        _fin("000003", "2025-06-30", "2025-08-20", roe=2.0),
        _fin("000003", "2025-03-31", "2025-04-20", roe=1.0,
             statement_type="income"),
        _fin("000003", "2026-06-30", "2026-04-20", roe=9.0),
    ])

    ranged = await data_interface.read(
        "CN", "financial_data", symbol="000003", as_of="2026-04-20",
        start_date="2025-06-30", end_date="2025-09-30")
    assert [r["report_period"] for r in ranged["data"]] == [
        "2025Q3", "2025-06-30"]

    limited = await data_interface.read(
        "CN", "financial_data", symbol="000003", as_of="2026-04-20",
        start_date="2025-06-30", end_date="2025-09-30",
        filters={"limit": 1})
    assert [r["report_period"] for r in limited["data"]] == ["2025Q3"]

    income = await data_interface.read(
        "CN", "financial_data", symbol="000003", as_of="2026-04-20",
        filters={"statement_type": "income"})
    assert [(r["report_period"], r["roe"]) for r in income["data"]] == [
        ("2025-03-31", 1.0)]


async def test_read_latest_as_of_preference_projection_and_timezone(
        patrol_db, data_interface):
    """as_of_date 同规则过滤；同期优先 indicator；投影只影响输出；时区按北京时间。"""
    coll = _fin_coll(patrol_db)
    await coll.insert_many([
        _fin("000004", "2025-12-31", "2026-04-20", roe=1.0,
             statement_type="income"),
        _fin("000004", "2025-12-31", "2026-04-20", roe=2.0),
        _fin("000004", "2026-06-30", "2026-08-20", roe=3.0),
        _fin("000004", "2026-03-31", None, roe=4.0),
        _fin("000004", "2026-09-30", "2026-01-01", roe=5.0),
        _fin("000004", "2025-12-31", "2026-02-30", roe=999.0),
    ])

    latest = await data_interface.read_latest(
        "CN", "financial_data", "000004", as_of_date="2026-04-20")
    assert latest["roe"] == 2.0 and latest["report_period"] == "2025-12-31"

    only_roe = await data_interface.read_latest(
        "CN", "financial_data", "000004", projection={"roe": 1},
        as_of_date="2026-04-20")
    assert only_roe == {"roe": 2.0}
    picked = await data_interface.read_latest(
        "CN", "financial_data", "000004",
        projection={"report_period": 1, "announce_date": 1},
        as_of_date="2026-04-20")
    assert picked == {
        "report_period": "2025-12-31", "announce_date": "2026-04-20"}

    assert await data_interface.read_latest(
        "CN", "financial_data", "000004", as_of_date="2025-01-01") is None
    await coll.insert_one(
        _fin("000005", "2026-06-30", "2026-10-30", roe=6.0))
    assert await data_interface.read_latest(
        "CN", "financial_data", "000005",
        as_of_date="2026-10-29T16:30:00+00:00") is not None
    assert await data_interface.read_latest(
        "CN", "financial_data", "000005",
        as_of_date="2026-10-29T15:59:59+00:00") is None

    env = await data_interface.read(
        "CN", "financial_data", symbol="000005",
        as_of="2026-10-29T15:59:59+00:00")
    assert env["data"] == []
    env = await data_interface.read(
        "CN", "financial_data", symbol="000005",
        as_of="2026-10-29T16:30:00+00:00")
    assert [r["roe"] for r in env["data"]] == [6.0]
    assert env["data_cutoff"] == "2026-10-30"


async def test_screening_latest_financial_real_db(patrol_db):
    """筛选真实库：股票与来源过滤、可见性先于分组、同期 indicator 优先且不跨期拼接。"""
    coll = _fin_coll(patrol_db)
    await coll.insert_many([
        _fin("600001", "2025-12-31", "20260420", roe=20.0,
             gross_margin=11.0, debt_ratio=12.0, data_source="s1"),
        _fin("600001", "2025-12-31", "2026-04-20", roe=10.0,
             gross_margin=91.0, debt_ratio=92.0, data_source="s1",
             statement_type="income"),
        _fin("600001", "2026-06-30", "2026-08-20", roe=99.0,
             gross_margin=99.0, debt_ratio=99.0, data_source="s1"),
        _fin("600001", "2026-03-31", None, roe=98.0, data_source="s1"),
        _fin("600001", "2026-09-30", "2026-04-01", roe=97.0, data_source="s1"),
        _fin("600001", "2026-02-30", "2026-04-01", roe=96.0, data_source="s1"),
        _fin("600001", "2025-12-31", "2026-04-20", roe=777.0,
             data_source="s2"),
        _fin("600002", "2026-06-30", "2026-08-20", roe=88.0, data_source="s1"),
        _fin("600003", "2025Q3", "2025/10/25", roe=30.0,
             gross_margin=31.0, debt_ratio=32.0, data_source="s1"),
    ])
    svc = ScreeningQueryService()

    got = await svc._fetch_latest_financial(
        coll, ["600001", "600002"], "s1", as_of="2026-04-20")
    assert set(got) == {"600001"}
    assert got["600001"] == {
        "roe": 20.0, "gross_margin": 11.0, "debt_ratio": 12.0,
        "report_period": "2025-12-31"}

    s2 = await svc._fetch_latest_financial(
        coll, ["600001"], "s2", as_of="2026-04-20")
    assert s2["600001"]["roe"] == 777.0

    all_syms = await svc._fetch_latest_financial(
        coll, None, "s1", as_of="2026-04-20")
    assert set(all_syms) == {"600001", "600003"}
    assert all_syms["600003"]["roe"] == 30.0

    assert await svc._fetch_latest_financial(
        coll, ["600001"], "s1", as_of="2025-01-01") == {}

    await coll.insert_one(_fin(
        "600004", "2026-09-30", "2026-10-30", roe=40.0, data_source="s1"))
    before = await svc._fetch_latest_financial(
        coll, ["600004"], "s1", as_of="2026-10-29T15:59:59+00:00")
    after = await svc._fetch_latest_financial(
        coll, ["600004"], "s1", as_of="2026-10-29T16:30:00+00:00")
    assert before == {}
    assert after["600004"]["roe"] == 40.0
