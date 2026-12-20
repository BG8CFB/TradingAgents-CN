"""以 AKShare 行情原始列验证全市场、指定代码与入库单位，不触发外采。"""

import pandas as pd
import pytest

from app.data.core.interface import DataInterface, database_reads_only
from app.data.processor.normalizer import Normalizer
from app.data.scheduler.jobs.cn import CNMarketQuotesJob
from app.data.sources.base.exceptions import DataFormatError
from app.data.sources.cn.akshare.adapter import AKShareCNAdapter
from app.data.sources.cn.akshare.api.quotes_batch import _quote_request, _spot_rows
from app.data.sources.cn.akshare.provider import AKShareCNProvider


def test_only_small_known_shanghai_shenzhen_batches_use_tencent():
    snapshots = ("eastmoney", "sina")
    targeted = ("tencent_batch", *snapshots)
    assert _quote_request(None) == _quote_request([]) == ([], snapshots)
    assert _quote_request("sz000001") == (["000001"], targeted)
    assert _quote_request(["1", "000001.SZ", "sh600519"]) == (["000001", "600519"], targeted)
    for symbol in ("430047", "830799", "920001", "123456"):
        assert _quote_request(["600519", symbol]) == (["600519", symbol], snapshots)
    batch = [f"{n:06d}" for n in range(1, 51)]
    assert _quote_request(batch) == (batch, targeted)
    assert _quote_request(batch + ["600519"])[1] == snapshots


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["", "bad000001", "000000", "1000001", "00700.HK", "AAPL", None])
async def test_provider_rejects_invalid_filter_before_dispatch(invalid):
    with pytest.raises(DataFormatError):
        _quote_request([invalid])
    with pytest.raises(DataFormatError) as exc:
        await AKShareCNProvider().get_market_quotes([invalid])
    assert (exc.value.source, exc.value.domain) == ("akshare", "market_quotes")


def test_eastmoney_empty_codes_keeps_market_and_normalizes_lots():
    frame = pd.DataFrame([
        {"代码": "000001", "最新价": 11.85, "成交量": 1143263, "成交额": 1359370000.0},
        {"代码": "600519", "成交量": 0, "成交额": 0},
        {"代码": "920001"},
        {"代码": pd.NA},
    ])
    raw = _spot_rows(frame, [], "stock_zh_a_spot_em")
    assert list(raw) == ["000001", "600519", "920001"]
    assert raw["000001"]["original_source"] == "stock_zh_a_spot_em"
    first, zero, missing = AKShareCNAdapter().adapt_market_quotes(raw)
    assert first.data_source == "akshare"
    assert (first.volume, first.last_volume, first.amount) == (114326300, 114326300, 1359370000)
    assert (zero.volume, zero.amount) == (0, 0)
    assert (missing.volume, missing.amount) == (None, None)
    assert first.trade_date is first.last_updated is None


@pytest.mark.parametrize("interface", ["stock_zh_a_spot", "stock_zh_a_spot_sina"])
def test_sina_clock_only_kept_in_source_and_volume_already_in_shares(interface):
    frame = pd.DataFrame([
        {"代码": "sz000001", "成交量": 114326261.0, "成交额": 1359371000.0, "时间戳": "15:30:01"},
        {"代码": "sh600519"},
    ])
    raw = _spot_rows(frame, ["000001"], interface)
    assert list(raw) == ["000001"]
    assert raw["000001"]["时间戳"] == "15:30:01"
    assert raw["000001"]["original_source"] == interface
    (row,) = AKShareCNAdapter().adapt_market_quotes(raw)
    assert (row.volume, row.amount) == (114326261, 1359371000)
    assert row.trade_date is row.last_updated is None


@pytest.mark.parametrize(
    ("column", "value", "expected"),
    [
        ("trade_date", "20261216", "2026-12-16"),
        ("date", 20261216.0, "2026-12-16"),
        ("date", 20261216.5, None),
        ("交易日期", "2026-12-16", "2026-12-16"),
        ("日期", pd.Timestamp("2026-12-16"), "2026-12-16"),
        ("日期", "2026-02-30", None),
        ("trade_date", "15:30:01", None),
    ],
)
def test_quote_accepts_only_calendar_dates(column, value, expected):
    frame = pd.DataFrame([{"代码": "000001", column: value}])
    (row,) = AKShareCNAdapter().adapt_market_quotes(frame)
    assert row.trade_date == expected
    assert row.last_updated is None


def test_quote_converts_observed_clock_but_does_not_guess_day():
    quote, conflict = AKShareCNAdapter().adapt_market_quotes(pd.DataFrame([
        {"代码": "000001", "交易日期": "2026-12-18", "时间戳": "15:30:01"},
        {"代码": "000002", "交易日期": "2026-12-18", "时间戳": "2026-12-19 13:00:00"},
    ]))
    assert (quote.trade_date, quote.last_updated) == ("2026-12-18", "2026-12-18T07:30:01+00:00")
    assert (conflict.trade_date, conflict.last_updated) == ("2026-12-18", None)


@pytest.mark.asyncio
async def test_market_quotes_round_trip_keeps_source_date_and_units(isolated_mongo_db):
    frame = pd.DataFrame([
        {"代码": 1.0, "最新价": 11.85, "成交量": 1143263, "成交额": 1359370000, "日期": "20261216"},
        {"代码": 600519.0, "成交量": 0, "成交额": 0},
    ])
    job = CNMarketQuotesJob()
    assert not job._needs_symbol_list()
    raw = _spot_rows(frame, [], "stock_zh_a_spot_em")
    records = Normalizer().normalize(raw, job.domain, AKShareCNAdapter())
    assert await job._write_records(records) == 2
    with database_reads_only():
        result = await DataInterface.get_instance().read("CN", "market_quotes")
    saved = {row["symbol"]: row for row in result["data"]}
    assert set(saved) == {"000001", "600519"}
    assert saved["000001"]["data_source"] == "akshare"
    assert saved["000001"]["trade_date"] == "2026-12-16"
    assert saved["000001"]["volume"] == 114326300
    assert saved["000001"]["amount"] == 1359370000
    assert saved["600519"]["volume"] == saved["600519"]["amount"] == 0
    assert "trade_date" not in saved["600519"]
    assert "last_updated" not in saved["600519"]
