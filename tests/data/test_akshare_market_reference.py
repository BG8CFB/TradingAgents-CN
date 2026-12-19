"""AKShare 交易日历与指数日线适配（真实 DataFrame + 真实 MongoDB I/O，无 mock）。"""

import numpy as np
import pandas as pd
import pytest

from app.data.core.interface import DataInterface
from app.data.processor.normalizer import Normalizer
from app.data.sources.base.exceptions import DataFormatError, EmptyResultError
from app.data.sources.cn.akshare.adapter import (
    AKShareCNAdapter,
    _normalize_index_symbol as _normalize_adapter_index_symbol,
)
from app.data.sources.cn.akshare.api.market_reference import (
    _build_calendar,
    _normalize_index_symbol,
    _prepare_index_frame,
    _trade_days_from_frame,
    fetch_index_quotes,
    fetch_trade_calendar,
)
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.index_quotes_repo import IndexQuotesRepo
from app.data.storage.mongo.repositories.trade_calendar_repo import TradeCalendarRepo


def test_calendar_bounds_do_not_invent_closed_dates():
    raw = pd.DataFrame({"trade_date": ["2026-12-14", "2026-12-11", "2026-12-11"]})
    days = _trade_days_from_frame(raw)
    frame = _build_calendar(days, "2026-12-01", "2026-12-31")
    assert list(frame.cal_date) == ["2026-12-11", "2026-12-12", "2026-12-13", "2026-12-14"]
    assert list(frame.is_open) == [True, False, False, True]
    assert pd.isna(frame.pretrade_date.iloc[0])
    calendar = AKShareCNAdapter().adapt_trade_calendar(frame)
    assert [row.pretrade_date for row in calendar] == [None, "2026-12-11", "2026-12-11", "2026-12-11"]
    with pytest.raises(EmptyResultError):
        _build_calendar(days, "2027-01-01", "2027-01-31")


@pytest.mark.asyncio
async def test_calendar_rejects_uncovered_exchange_and_invalid_window():
    with pytest.raises(DataFormatError):
        await fetch_trade_calendar("SZSE")
    with pytest.raises(DataFormatError):
        await fetch_trade_calendar("SSE", "2026-02-30", "2026-03-01")
    with pytest.raises(DataFormatError):
        await fetch_trade_calendar("SSE", "2026-03-01", "2026-02-28")


def test_index_quotes_keep_previous_close_before_window():
    assert _normalize_index_symbol("000300.sh") == ("000300.SH", "sh000300")
    assert _normalize_index_symbol("399001.SZ") == ("399001.SZ", "sz399001")
    with pytest.raises(DataFormatError):
        _normalize_index_symbol("000300")
    raw = pd.DataFrame(
        {
            "date": ["2026-05-06", "2026-04-30", "2026-04-30"],
            "open": [4857.654, 4800.0, 4800.0],
            "high": [4892.796, 4810.0, 4810.0],
            "low": [4834.281, 4790.0, 4790.0],
            "close": [4877.093, 4807.0, 4807.307],
        }
    )
    frame = _prepare_index_frame(raw, "000300.SH", "2026-05-06", "2026-05-06")
    assert list(frame.trade_date) == ["2026-05-06"]
    assert list(frame.pre_close) == [4807.307]


def test_request_index_symbol_accepts_registered_bj_and_rejects_conflicts():
    assert _normalize_index_symbol("899050.BJ") == ("899050.BJ", "bj899050")
    assert _normalize_index_symbol("899050.bj") == ("899050.BJ", "bj899050")
    for bad in ("899050.SH", "899050.SZ", "000300.BJ", "899999.BJ", "bj899050"):
        with pytest.raises(DataFormatError):
            _normalize_index_symbol(bad)


@pytest.mark.asyncio
async def test_fetch_index_quotes_rejects_invalid_bj_without_request():
    for bad in ("000300.BJ", "899050.SH", "899050.SZ"):
        with pytest.raises(DataFormatError):
            await fetch_index_quotes(bad, "2026-02-27", "2026-02-27")


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("899050.BJ", "899050.BJ"),
        ("899050.bj", "899050.BJ"),
        ("BJ899050", "899050.BJ"),
        ("bj899050", "899050.BJ"),
        ("BJ.899050", "899050.BJ"),
        ("000300.SS", "000300.SH"),
        ("899050.SH", ""),
        ("899050.SS", ""),
        ("sh899050", ""),
        ("BJ899050.SH", ""),
        ("SH899050.BJ", ""),
        ("000300.BJ", ""),
        ("bj000300", ""),
        ("899050", ""),
    ],
)
def test_adapter_index_symbol_bj_prefix_suffix_and_rejections(raw, expected):
    assert _normalize_adapter_index_symbol(raw) == expected


def test_adapt_index_quotes_bj_dataframe_and_rejections():
    df = pd.DataFrame(
        [
            {
                "symbol": "899050.BJ",
                "trade_date": "2026-02-27",
                "open": 1530.0,
                "high": 1540.0,
                "low": 1520.0,
                "close": 1537.132,
                "pre_close": 1530.0,
            },
            {
                "symbol": "bj899050",
                "trade_date": "2026-02-26",
                "open": 1520.0,
                "high": 1532.0,
                "low": 1518.0,
                "close": 1530.0,
                "pre_close": 1520.0,
            },
            {"symbol": "000300.BJ", "trade_date": "2026-02-26", "close": 1.0, "pre_close": 1.0},
            {"symbol": "899050.SH", "trade_date": "2026-02-26", "close": 1.0, "pre_close": 1.0},
        ]
    )

    out = AKShareCNAdapter().adapt_index_quotes(df)

    assert [r.symbol for r in out] == ["899050.BJ", "899050.BJ"]
    first, second = out
    assert first.trade_date == "2026-02-27"
    assert first.close == 1537.132
    assert first.pre_close == 1530.0
    assert first.change == 7.132
    assert first.pct_chg == 0.4661
    assert first.volume is None and first.amount is None
    assert second.symbol == "899050.BJ"
    assert second.trade_date == "2026-02-26"


def test_adapt_trade_calendar_accepts_only_explicit_flags():
    df = pd.DataFrame(
        [
            {"exchange": "SSE", "cal_date": "1974-01-01", "is_open": True, "pretrade_date": None},
            {"exchange": "SSE", "cal_date": "1974-01-02", "is_open": 0, "pretrade_date": "1974-01-01"},
            {"exchange": "SSE", "cal_date": "1974-01-03", "is_open": "1", "pretrade_date": "1974-01-02"},
            {"exchange": "SSE", "cal_date": "1974-12-31", "is_open": False, "pretrade_date": "1974-12-30"},
            {"exchange": "SSE", "cal_date": "1974-02-30", "is_open": True, "pretrade_date": "1974-02-28"},
            {"exchange": "SSE", "cal_date": "1974-01-04", "is_open": 2, "pretrade_date": "1974-01-03"},
            {"exchange": "SSE", "cal_date": "1974-01-05", "is_open": "true", "pretrade_date": "1974-01-04"},
            {"exchange": "SSE", "cal_date": "1974-01-06", "is_open": "是", "pretrade_date": "1974-01-05"},
            {"exchange": "SSE", "cal_date": "1974-01-07", "is_open": 0.5, "pretrade_date": "1974-01-06"},
            {"exchange": "SSE", "cal_date": "1974-01-08", "is_open": np.nan, "pretrade_date": "1974-01-07"},
            {"exchange": "SSE", "cal_date": None, "is_open": True, "pretrade_date": None},
            {"exchange": None, "cal_date": "1974-01-09", "is_open": True, "pretrade_date": None},
        ]
    )

    out = AKShareCNAdapter().adapt_trade_calendar(df)

    assert [r.cal_date for r in out] == [
        "1974-01-01",
        "1974-01-02",
        "1974-01-03",
        "1974-12-31",
    ]
    assert [r.is_open for r in out] == [True, False, True, False]
    assert out[0].pretrade_date is None
    assert out[1].pretrade_date == "1974-01-01"
    assert all(
        r.symbol == "__calendar__" and r.market == "CN" and r.data_source == "akshare" and r.exchange == "SSE"
        for r in out
    )
    assert AKShareCNAdapter().adapt_trade_calendar(pd.DataFrame()) == []


def test_adapt_trade_calendar_accepts_numpy_bool():
    df = pd.DataFrame(
        {
            "exchange": ["SSE"],
            "cal_date": ["1974-12-31"],
            "is_open": [True],
            "pretrade_date": ["1974-12-30"],
        }
    )

    out = AKShareCNAdapter().adapt_trade_calendar(df)

    assert len(out) == 1
    assert out[0].is_open is True
    assert out[0].cal_date == "1974-12-31"


def test_adapt_index_quotes_suffix_change_and_no_pre_close():
    df = pd.DataFrame(
        [
            {
                "symbol": "000300.sh",
                "trade_date": "1974-01-02",
                "open": 99.0,
                "high": 106.0,
                "low": 98.0,
                "close": 105.0,
                "pre_close": 100.0,
                "volume": 123.0,
                "amount": 456.0,
            },
            {
                "symbol": "sz399001",
                "trade_date": "1974-12-31",
                "open": 200.0,
                "high": 201.0,
                "low": 199.0,
                "close": 200.0,
                "pre_close": np.nan,
            },
            {
                "symbol": "000300.SH",
                "trade_date": "1974-01-03",
                "open": 9.0,
                "high": 11.0,
                "low": 8.0,
                "close": 10.0,
                "pre_close": 0.0,
            },
            {"symbol": "000001", "trade_date": "1974-01-04", "close": 1.0, "pre_close": 1.0},
            {"symbol": "000300.BJ", "trade_date": "1974-01-04", "close": 1.0, "pre_close": 1.0},
            {"symbol": None, "trade_date": "1974-01-04", "close": 1.0, "pre_close": 1.0},
            {"symbol": "000300.SH", "trade_date": "1974-02-30", "close": 1.0, "pre_close": 1.0},
            {"symbol": "000300.SH", "trade_date": None, "close": 1.0, "pre_close": 1.0},
        ]
    )

    out = AKShareCNAdapter().adapt_index_quotes(df)

    assert len(out) == 3
    first, no_pre_close, zero_pre_close = out
    assert first.symbol == "000300.SH"
    assert first.trade_date == "1974-01-02"
    assert (first.open, first.high, first.low, first.close) == (99.0, 106.0, 98.0, 105.0)
    assert first.pre_close == 100.0
    assert first.change == 5.0
    assert first.pct_chg == 5.0
    assert first.volume is None
    assert first.amount is None
    assert first.market == "CN"
    assert first.data_source == "akshare"

    assert no_pre_close.symbol == "399001.SZ"
    assert no_pre_close.trade_date == "1974-12-31"
    assert no_pre_close.pre_close is None
    assert no_pre_close.change is None
    assert no_pre_close.pct_chg is None

    assert zero_pre_close.symbol == "000300.SH"
    assert zero_pre_close.pre_close == 0.0
    assert zero_pre_close.change == 10.0
    assert zero_pre_close.pct_chg is None
    assert AKShareCNAdapter().adapt_index_quotes(pd.DataFrame()) == []


@pytest.mark.requires_db
async def test_trade_calendar_dedup_and_data_interface_readback(real_mongo_db):
    db = real_mongo_db
    coll = db[get_collection_name("trade_calendar", "CN")]
    dates = ["1974-03-18", "1974-03-19"]
    query = {"exchange": "SSE", "cal_date": {"$in": dates}}
    assert await coll.find_one(query) is None, "1974 隔离日期已有残留数据"
    inserted_ids = []
    try:
        df = pd.DataFrame(
            [
                {"exchange": "SSE", "cal_date": dates[0], "is_open": True, "pretrade_date": "1974-03-15"},
                {"exchange": "SSE", "cal_date": dates[1], "is_open": False, "pretrade_date": dates[0]},
            ]
        )
        docs = Normalizer().normalize(df, "trade_calendar", AKShareCNAdapter())
        assert len(docs) == len(dates)
        repo = TradeCalendarRepo()
        await repo.upsert_many(docs, "CN")
        await repo.upsert_many(docs, "CN")

        stored = await coll.find(query, {"_id": 1}).to_list(length=None)
        inserted_ids = [doc["_id"] for doc in stored]
        assert len(inserted_ids) == 2

        env = await DataInterface.get_instance().read(
            "CN",
            "trade_calendar",
            start_date=dates[0],
            end_date=dates[1],
            filters={"exchange": "SSE"},
            auto_refresh=False,
        )
        rows = env["data"]
        assert [(row["exchange"], row["cal_date"], row["is_open"], row["pretrade_date"]) for row in rows] == [
            ("SSE", dates[0], True, "1974-03-15"),
            ("SSE", dates[1], False, dates[0]),
        ]
        assert all(row["symbol"] == "__calendar__" and row["data_source"] == "akshare" for row in rows)
    finally:
        if inserted_ids:
            await coll.delete_many({"_id": {"$in": inserted_ids}})


@pytest.mark.requires_db
async def test_index_quotes_dedup_and_data_interface_readback(real_mongo_db):
    db = real_mongo_db
    coll = db[get_collection_name("index_quotes", "CN")]
    symbol = "000300.SH"
    dates = ["1974-07-01", "1974-07-02"]
    query = {"symbol": symbol, "trade_date": {"$in": dates}}
    assert await coll.find_one(query) is None, "1974 隔离日期已有残留数据"
    inserted_ids = []
    try:
        df = pd.DataFrame(
            [
                {
                    "symbol": "000300.sh",
                    "trade_date": dates[0],
                    "open": 100.0,
                    "high": 103.0,
                    "low": 99.0,
                    "close": 102.0,
                    "pre_close": 100.0,
                    "volume": 111.0,
                    "amount": 222.0,
                },
                {
                    "symbol": "000300.SH",
                    "trade_date": dates[1],
                    "open": 102.0,
                    "high": 103.0,
                    "low": 101.0,
                    "close": 102.5,
                    "pre_close": 102.0,
                },
            ]
        )
        docs = Normalizer().normalize(df, "index_quotes", AKShareCNAdapter())
        assert len(docs) == len(dates)
        repo = IndexQuotesRepo()
        await repo.upsert_many(docs, "CN")
        await repo.upsert_many(docs, "CN")

        stored = await coll.find(query, {"_id": 1}).to_list(length=None)
        inserted_ids = [doc["_id"] for doc in stored]
        assert len(inserted_ids) == 2

        env = await DataInterface.get_instance().read(
            "CN",
            "index_quotes",
            symbol=symbol,
            start_date=dates[0],
            end_date=dates[1],
            auto_refresh=False,
        )
        rows = env["data"]
        assert [row["trade_date"] for row in rows] == dates
        first, second = rows
        assert first["symbol"] == symbol
        assert first["pre_close"] == 100.0
        assert first["change"] == 2.0
        assert first["pct_chg"] == 2.0
        assert "volume" not in first and "amount" not in first
        assert second["symbol"] == symbol
        assert second["close"] == 102.5
        assert second["pre_close"] == 102.0
        assert second["change"] == 0.5
        assert second["pct_chg"] == round(0.5 / 102.0 * 100, 4)
    finally:
        if inserted_ids:
            await coll.delete_many({"_id": {"$in": inserted_ids}})
