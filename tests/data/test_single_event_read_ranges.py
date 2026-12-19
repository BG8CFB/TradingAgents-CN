"""单股龙虎榜/大宗交易时间区间回读的真实 DataInterface 回归（设计 v1.4）。"""

import pytest

from app.data.core.interface import DataInterface
from app.data.storage.mongo.collections import get_collection_name

SYMBOL = "000520"
OTHER = "000001"
DATES = ["2026-11-05", "2026-11-06", "2026-11-08", "2026-11-09", "2026-11-10"]
DOMAINS = ("dragon_tiger", "block_trade")


@pytest.fixture
async def seeded_event_db(patrol_db):
    for domain in DOMAINS:
        coll = patrol_db[get_collection_name(domain, "CN")]
        await coll.insert_many(
            [
                {"symbol": SYMBOL, "trade_date": d, "market": "CN", "data_source": "test"}
                for d in DATES
            ]
            + [
                {"symbol": OTHER, "trade_date": d, "market": "CN", "data_source": "test"}
                for d in ("2026-11-07", "2026-11-11")
            ]
        )
    return patrol_db


async def _read_dates(domain, **kwargs):
    env = await DataInterface.get_instance().read(
        "CN", domain, symbol=SYMBOL, auto_refresh=False, **kwargs
    )
    return [row["trade_date"] for row in env["data"]]


@pytest.mark.parametrize("domain", DOMAINS)
class TestSingleEventReadRanges:
    async def test_end_only_stops_at_end(self, seeded_event_db, domain):
        assert await _read_dates(domain, end_date="2026-11-08") == [
            "2026-11-08", "2026-11-06", "2026-11-05",
        ]

    async def test_start_only_applies_lower_bound(self, seeded_event_db, domain):
        assert await _read_dates(domain, start_date="2026-11-08") == [
            "2026-11-10", "2026-11-09", "2026-11-08",
        ]

    async def test_as_of_and_end_take_earlier_cutoff(self, seeded_event_db, domain):
        early_as_of = await _read_dates(
            domain, start_date="2026-11-05", end_date="2026-11-10", as_of="2026-11-06"
        )
        assert early_as_of == ["2026-11-06", "2026-11-05"]

        early_end = await _read_dates(
            domain, start_date="2026-11-05", end_date="2026-11-06", as_of="2026-11-09"
        )
        assert early_end == ["2026-11-06", "2026-11-05"]

        assert await _read_dates(domain, as_of="2026-11-06") == [
            "2026-11-06", "2026-11-05",
        ]

    async def test_limit_is_applied_after_range_filter(self, seeded_event_db, domain):
        assert await _read_dates(
            domain,
            start_date="2026-11-05",
            end_date="2026-11-08",
            filters={"limit": 1},
        ) == ["2026-11-08"]

    async def test_reversed_range_is_empty(self, seeded_event_db, domain):
        assert await _read_dates(
            domain, start_date="2026-11-08", end_date="2026-11-06"
        ) == []

    async def test_same_day_is_closed_interval(self, seeded_event_db, domain):
        assert await _read_dates(
            domain, start_date="2026-11-06", end_date="2026-11-06"
        ) == ["2026-11-06"]

    async def test_compact_dates_match_iso_dates(self, seeded_event_db, domain):
        assert await _read_dates(
            domain, start_date="20261106", end_date="20261108"
        ) == ["2026-11-08", "2026-11-06"]

    async def test_no_bounds_returns_latest_own_rows_only(self, seeded_event_db, domain):
        assert await _read_dates(domain) == list(reversed(DATES))
