"""用隔离 MongoDB 验证指数首发日前的回填行情不能用于当时的决策。"""

from datetime import date, timedelta

import pytest

from app.data.core.index_universe import resolve_benchmark
from app.data.core.interface import DataInterface
from app.data.storage.mongo.collections import get_collection_name
from app.services.settlement_service import SettlementService

pytestmark = pytest.mark.requires_db


@pytest.mark.parametrize(
    ("symbol", "published"),
    [
        ("000300.SH", "2005-04-08"),
        ("000001.SH", "1991-07-15"),
        ("399001.SZ", "1995-01-23"),
        ("399006.SZ", "2010-06-01"),
        ("000688.SH", "2020-07-22"),
        ("899050.BJ", "2022-11-21"),
    ],
)
async def test_physical_history_is_distinct_from_data_visible_on_the_day(patrol_db, symbol, published):
    day = date.fromisoformat(published)
    before = (day - timedelta(days=1)).isoformat()
    after = (day + timedelta(days=1)).isoformat()
    coll = patrol_db[get_collection_name("index_quotes", "CN")]
    await coll.insert_many(
        [
            {"symbol": symbol, "trade_date": d, "close": price}
            for d, price in [(before, 91), (published, 100), (after, 106)]
        ]
    )
    di = DataInterface.get_instance()
    audit = await di.read("CN", "index_quotes", symbol, start_date=before, end_date=after, auto_refresh=False)
    assert len(audit["data"]) == 3

    for cutoff in (before, published + "T01:30:00Z"):
        early = await di.read("CN", "index_quotes", symbol, as_of=cutoff, auto_refresh=True)
        assert early["data"] == [] and early["data_cutoff"] is None
        assert not early["auto_refreshed"]
        assert await di.read_latest("CN", "index_quotes", symbol, as_of_date=cutoff) is None

    on_release = await di.read("CN", "index_quotes", symbol, as_of=published, end_date=after)
    assert [r["trade_date"] for r in on_release["data"]] == [published]
    assert on_release["data_cutoff"] == published
    latest = await di.read_latest("CN", "index_quotes", symbol, as_of_date=after + "T01:00:00Z")
    assert latest["trade_date"] == published
    old_interval = await di.read("CN", "index_quotes", symbol, as_of=after, end_date=before, auto_refresh=True)
    assert old_interval["data"] == [] and not old_interval["auto_refreshed"]


def test_after_close_launch_is_not_an_opening_price_for_the_same_day():
    assert resolve_benchmark("CN", "科创板", entry_day="2020-07-22") is None
    assert resolve_benchmark("CN", "科创板", entry_day="2020-07-23") == "000688.SH"
    assert resolve_benchmark("CN", "北交所", entry_day="2022-11-18") is None
    assert resolve_benchmark("CN", "主板", entry_day="2026-12-18") == "000300.SH"


async def test_benchmark_does_not_price_an_entry_before_first_publication(patrol_db):
    coll = patrol_db[get_collection_name("index_quotes", "CN")]
    await coll.insert_many(
        [
            {"symbol": "899050.BJ", "trade_date": d, "open": price, "close": price}
            for d, price in [("2022-11-18", 95), ("2022-11-21", 100), ("2022-11-22", 104)]
        ]
    )
    service = SettlementService()
    invalid = await service._compute_benchmark("CN", "北交所", "BUY", "2022-11-18", "2022-11-22", 5, {})
    assert invalid["benchmark_return_pct"] is None and invalid["alpha_pct"] is None
    eligible = await service._compute_benchmark("CN", "北交所", "BUY", "2022-11-21", "2022-11-22", 5, {})
    assert eligible["benchmark_symbol"] == "899050.BJ"
    assert eligible["benchmark_return_pct"] == 4 and eligible["alpha_pct"] == 1
