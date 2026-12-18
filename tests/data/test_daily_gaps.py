"""A 股日线缺口检查与补采回归（真实 MongoDB I/O，无 mock）。"""

import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.data.core.interface import DataInterface
from app.data.storage.mongo.repositories.daily_quotes_repo import DailyQuotesRepo

pytestmark = pytest.mark.requires_db

TRADE_CALENDAR = "trade_calendar"
DAILY_QUOTES = "stock_daily_quotes"
EXCHANGE = "SSE"


def _symbol() -> str:
    return f"9{uuid.uuid4().int % 100000:05d}"


def _calendar_doc(day: str, is_open: object) -> dict:
    return {"exchange": EXCHANGE, "cal_date": day, "is_open": is_open}


def _quote_doc(symbol: str, day: str, close: float = 10.0, source: str = "test") -> dict:
    return {
        "symbol": symbol,
        "trade_date": day,
        "period": "daily",
        "close": close,
        "data_source": source,
    }


async def _cleanup_quotes(db, ids):
    if ids:
        await db[DAILY_QUOTES].delete_many({"_id": {"$in": list(ids)}})


async def _cleanup_calendar(db, ids):
    if ids:
        await db[TRADE_CALENDAR].delete_many({"_id": {"$in": list(ids)}})


async def test_middle_gap_reports_only_missing_open_days(real_mongo_db):
    db = real_mongo_db
    symbol = _symbol()
    cal_ids = []
    quote_ids = []
    try:
        cal_ids = (
            await db[TRADE_CALENDAR].insert_many(
                [
                    _calendar_doc("1975-01-02", True),
                    _calendar_doc("1975-01-03", True),
                    _calendar_doc("1975-01-04", False),
                    _calendar_doc("1975-01-05", False),
                    _calendar_doc("1975-01-06", True),
                ]
            )
        ).inserted_ids
        quote_ids = (
            await db[DAILY_QUOTES].insert_many(
                [
                    _quote_doc(symbol, "1975-01-02"),
                    _quote_doc(symbol, "1975-01-06"),
                ]
            )
        ).inserted_ids

        result = await DataInterface.get_instance().daily_gaps(
            symbol, "1975-01-02", "1975-01-06"
        )

        assert result["status"] == "gaps"
        assert result["open_days"] == 3
        assert result["missing_dates"] == ["1975-01-03"]
        assert result["unknown_dates"] == []
        assert result["inserted"] == 0
        assert result["data_source"] is None
    finally:
        await _cleanup_quotes(db, quote_ids)
        await _cleanup_calendar(db, cal_ids)


async def test_closed_days_without_quotes_are_complete(real_mongo_db):
    db = real_mongo_db
    symbol = _symbol()
    cal_ids = []
    quote_ids = []
    try:
        cal_ids = (
            await db[TRADE_CALENDAR].insert_many(
                [
                    _calendar_doc("1975-02-03", True),
                    _calendar_doc("1975-02-04", False),
                    _calendar_doc("1975-02-05", True),
                    _calendar_doc("1975-02-06", False),
                    _calendar_doc("1975-02-07", True),
                ]
            )
        ).inserted_ids
        quote_ids = (
            await db[DAILY_QUOTES].insert_many(
                [
                    _quote_doc(symbol, "1975-02-03"),
                    _quote_doc(symbol, "1975-02-05"),
                    _quote_doc(symbol, "1975-02-07"),
                ]
            )
        ).inserted_ids

        result = await DataInterface.get_instance().daily_gaps(
            symbol, "1975-02-03", "1975-02-07"
        )

        assert result["status"] == "complete"
        assert result["open_days"] == 3
        assert result["missing_dates"] == []
        assert result["unknown_dates"] == []
        assert result["inserted"] == 0
    finally:
        await _cleanup_quotes(db, quote_ids)
        await _cleanup_calendar(db, cal_ids)


async def test_unknown_calendar_days_block_repair(real_mongo_db):
    db = real_mongo_db
    symbol = _symbol()
    cal_ids = []
    quote_ids = []
    try:
        cal_ids = (
            await db[TRADE_CALENDAR].insert_many(
                [
                    _calendar_doc("1975-03-03", True),
                    _calendar_doc("1975-03-04", False),
                    _calendar_doc("1975-03-05", True),
                ]
            )
        ).inserted_ids
        quote_ids = (
            await db[DAILY_QUOTES].insert_many(
                [_quote_doc(symbol, "1975-03-03")]
            )
        ).inserted_ids

        result = await DataInterface.get_instance().daily_gaps(
            symbol, "1975-03-03", "1975-03-06", repair=True
        )

        assert result["status"] == "calendar_incomplete"
        assert result["open_days"] == 2
        assert result["missing_dates"] == ["1975-03-05"]
        assert result["unknown_dates"] == ["1975-03-06"]
        assert result["inserted"] == 0
        assert result["data_source"] is None
        assert await db[DAILY_QUOTES].count_documents({"symbol": symbol}) == 1
    finally:
        await _cleanup_quotes(db, quote_ids)
        await _cleanup_calendar(db, cal_ids)


async def test_calendar_missing_rows_blocks_repair(real_mongo_db):
    db = real_mongo_db
    symbol = _symbol()

    result = await DataInterface.get_instance().daily_gaps(
        symbol, "1975-04-01", "1975-04-03", repair=True
    )

    assert result["status"] == "calendar_incomplete"
    assert result["open_days"] == 0
    assert result["missing_dates"] == []
    assert result["unknown_dates"] == ["1975-04-01", "1975-04-02", "1975-04-03"]
    assert result["inserted"] == 0
    assert result["data_source"] is None
    assert await db[DAILY_QUOTES].count_documents({"symbol": symbol}) == 0


async def test_complete_range_check_is_idempotent(real_mongo_db):
    db = real_mongo_db
    symbol = _symbol()
    cal_ids = []
    quote_ids = []
    try:
        cal_ids = (
            await db[TRADE_CALENDAR].insert_many(
                [
                    _calendar_doc("1975-05-05", True),
                    _calendar_doc("1975-05-06", True),
                    _calendar_doc("1975-05-07", True),
                    _calendar_doc("1975-05-08", True),
                ]
            )
        ).inserted_ids
        quote_ids = (
            await db[DAILY_QUOTES].insert_many(
                [
                    _quote_doc(symbol, "1975-05-05"),
                    _quote_doc(symbol, "1975-05-06"),
                    _quote_doc(symbol, "1975-05-07"),
                    _quote_doc(symbol, "1975-05-08"),
                ]
            )
        ).inserted_ids

        first = await DataInterface.get_instance().daily_gaps(
            symbol, "1975-05-05", "1975-05-08"
        )
        second = await DataInterface.get_instance().daily_gaps(
            symbol, "1975-05-05", "1975-05-08"
        )

        for result in (first, second):
            assert result["status"] == "complete"
            assert result["open_days"] == 4
            assert result["missing_dates"] == []
            assert result["unknown_dates"] == []
            assert result["inserted"] == 0
            assert result["data_source"] is None
        assert await db[DAILY_QUOTES].count_documents({"symbol": symbol}) == 4
    finally:
        await _cleanup_quotes(db, quote_ids)
        await _cleanup_calendar(db, cal_ids)


async def test_insert_missing_does_not_overwrite_existing_key(real_mongo_db):
    db = real_mongo_db
    symbol = _symbol()
    quote_ids = []
    try:
        inserted = await db[DAILY_QUOTES].insert_one(
            _quote_doc(symbol, "1975-06-02", close=11.0, source="test-origin")
        )
        quote_ids = [inserted.inserted_id]

        count = await DailyQuotesRepo().insert_missing(
            [
                _quote_doc(
                    symbol, "1975-06-02", close=99.0, source="test-attempt"
                )
            ],
            "CN",
        )

        assert count == 0
        row = await db[DAILY_QUOTES].find_one({"_id": inserted.inserted_id})
        assert row["close"] == 11.0
        assert row["data_source"] == "test-origin"
        assert await db[DAILY_QUOTES].count_documents({"symbol": symbol}) == 1
    finally:
        await _cleanup_quotes(db, quote_ids)


@pytest.mark.parametrize(
    "symbol,start_date,end_date",
    [
        ("12345", "1975-07-01", "1975-07-02"),
        ("ABCDEF", "1975-07-01", "1975-07-02"),
        ("900001", "1975-7-1", "1975-07-02"),
        ("900001", "1975-02-30", "1975-03-01"),
        ("900001", "1975-07-03", "1975-07-01"),
        ("900001", "1974-01-01", "1975-01-02"),
    ],
)
async def test_invalid_arguments_are_rejected(
    real_mongo_db, symbol, start_date, end_date
):
    with pytest.raises(ValueError):
        await DataInterface.get_instance().daily_gaps(
            symbol, start_date, end_date
        )


@pytest.mark.parametrize(
    "is_open,expected_open",
    [(True, 1), (False, 0), (1, 1), (0, 0)],
)
async def test_calendar_is_open_accepts_bool_and_binary_int(
    real_mongo_db, is_open, expected_open
):
    db = real_mongo_db
    symbol = _symbol()
    cal_ids = []
    try:
        cal_ids = (
            await db[TRADE_CALENDAR].insert_many(
                [_calendar_doc("1975-08-01", is_open)]
            )
        ).inserted_ids

        result = await DataInterface.get_instance().daily_gaps(
            symbol, "1975-08-01", "1975-08-01"
        )

        assert result["open_days"] == expected_open
        assert result["unknown_dates"] == []
        assert result["missing_dates"] == (["1975-08-01"] if expected_open else [])
        assert result["status"] == ("gaps" if expected_open else "complete")
    finally:
        await _cleanup_calendar(db, cal_ids)


@pytest.mark.parametrize("is_open", ["1", "0", 2, 1.0, None])
async def test_calendar_is_open_treats_other_values_as_unknown(
    real_mongo_db, is_open
):
    db = real_mongo_db
    symbol = _symbol()
    cal_ids = []
    try:
        cal_ids = (
            await db[TRADE_CALENDAR].insert_many(
                [_calendar_doc("1975-08-04", is_open)]
            )
        ).inserted_ids

        result = await DataInterface.get_instance().daily_gaps(
            symbol, "1975-08-04", "1975-08-04"
        )

        assert result["open_days"] == 0
        assert result["missing_dates"] == []
        assert result["unknown_dates"] == ["1975-08-04"]
        assert result["status"] == "calendar_incomplete"
    finally:
        await _cleanup_calendar(db, cal_ids)


async def test_today_end_date_is_rejected(real_mongo_db):
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    with pytest.raises(ValueError, match="截至昨天"):
        await DataInterface.get_instance().daily_gaps("900001", today, today)
