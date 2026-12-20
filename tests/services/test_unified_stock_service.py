"""A 股详情读取标准日指标，覆盖跨交易日、单位、零值与旧基础资料。"""

import pytest

from app.data.processor.normalizer import Normalizer
from app.data.scheduler.jobs.cn import CNDailyIndicatorsJob
from app.data.sources.cn.tushare.adapter import TushareCNAdapter
from app.services.unified_stock_service import UnifiedStockService

pytestmark = pytest.mark.requires_db


@pytest.fixture
async def stock_db(isolated_mongo_db):
    """旧基础资料中市值单位为亿元，且并不带估值交易日。"""
    await isolated_mongo_db.stock_basic_info.insert_one({
        "symbol": "000001", "market": "CN", "name": "平安银行", "data_source": "akshare",
        "pe": 11, "pe_ttm": 12, "pb": 3, "pb_mrq": 4, "total_mv": 100, "circ_mv": 80,
        "turnover_rate": 7, "volume_ratio": 8, "updated_at": "2024-01-02T12:00:00Z",
    })
    return isolated_mongo_db


async def test_fundamentals_use_one_daily_snapshot_and_keep_zero(stock_db):
    """标准源输入万元，正式任务写元，详情只转换一次为亿元。"""
    records = Normalizer().normalize([
        {"ts_code": "000001.SZ", "trade_date": "20240103", "pe_ttm": 15, "pb_mrq": 9},
        {"ts_code": "000001.SZ", "trade_date": "20240104", "pe_ttm": 0, "pb": 0,
         "ps": 2, "ps_ttm": 0, "turnover_rate": 0, "volume_ratio": 0, "total_mv": 345600, "circ_mv": 123400},
    ], "daily_indicators", TushareCNAdapter())
    assert await CNDailyIndicatorsJob()._write_records(records) == 2
    assert records[-1]["total_mv"] == 3456000000
    await stock_db.stock_financial_data.insert_one({
        "symbol": "000001", "report_period": "2023-09-30", "revenue_ttm": 100000000,
        "financial_indicators": {"roe": 0, "debt_to_assets": 0, "debt_ratio": 8},
    })
    result = await UnifiedStockService().get_cn_fundamentals("000001")
    assert result["total_mv"] == 34.56 and result["circ_mv"] == 12.34
    for field in ("pe", "pe_ttm", "pb", "ps", "ps_ttm", "turnover_rate", "volume_ratio", "roe", "debt_ratio"):
        assert result[field] == 0, field
    assert result["pb_mrq"] is None
    assert result["indicator_trade_date"] == "2024-01-04"
    assert result["indicator_data_source"] == "tushare"
    assert result["pe_source"] == "daily_indicators"
    assert result["mv_is_realtime"] is result["pe_is_realtime"] is False


async def test_fundamentals_exclude_future_and_known_closed_days(stock_db):
    await stock_db.trade_calendar.insert_one({"exchange": "SSE", "cal_date": "2024-01-06", "is_open": False})
    await stock_db.stock_daily_indicators.insert_many([
        {"symbol": "000001", "trade_date": "2024-01-05", "total_mv": 0, "circ_mv": 0,
         "pb_mrq": 1.5, "volume_ratio": 1.2, "updated_at": "2024-01-05T10:00:00Z"},
        {"symbol": "000001", "trade_date": "2024-01-06", "total_mv": 100000000},
        {"symbol": "000001", "trade_date": "2099-01-01", "total_mv": 900000000},
    ])
    result = await UnifiedStockService().get_cn_fundamentals("000001")
    assert result["total_mv"] == result["circ_mv"] == 0
    assert result["pb_mrq"] == 1.5 and result["volume_ratio"] == 1.2
    assert result["indicator_trade_date"] == "2024-01-05"
    assert result["pe_updated_at"] == "2024-01-05T10:00:00Z"
    assert result["pe"] is result["pe_ttm"] is result["turnover_rate"] is None


async def test_legacy_fundamentals_keep_original_units_without_claiming_trade_day(stock_db):
    result = await UnifiedStockService().get_cn_fundamentals("000001")
    assert result["total_mv"] == 100 and result["circ_mv"] == 80
    assert result["pe"] == 11 and result["pe_ttm"] == 12
    assert result["pe_source"] == "basic_info" and result["indicator_data_source"] == "akshare"
    assert result["indicator_trade_date"] is None
    assert result["mv_is_realtime"] is result["pe_is_realtime"] is False


async def test_estimated_ps_uses_unrounded_market_value(stock_db):
    await stock_db.stock_daily_indicators.insert_one({
        "symbol": "000001", "trade_date": "2024-01-05", "total_mv": 12345678900,
    })
    await stock_db.stock_financial_data.insert_one({
        "symbol": "000001", "report_period": "2023-09-30", "revenue_ttm": 10000000,
    })
    result = await UnifiedStockService().get_cn_fundamentals("000001")
    assert result["total_mv"] == 123.46
    assert result["ps"] == result["ps_ttm"] == 1234.57


@pytest.mark.parametrize("indicator_day,expected", [("2024-01-03", None), ("2024-01-04", 0)])
async def test_quote_only_uses_same_day_indicator(stock_db, indicator_day, expected):
    await stock_db.stock_daily_quotes.insert_one({
        "symbol": "000001", "trade_date": "2024-01-04", "period": "daily", "close": 10, "pct_chg": 0,
        "data_source": "baostock",
    })
    await stock_db.stock_daily_indicators.insert_many([
        {"symbol": "000001", "trade_date": indicator_day, "turnover_rate": 0, "data_source": "tushare"},
        {"symbol": "000001", "trade_date": "2024-01-05", "turnover_rate": 9},
    ])
    quote = await UnifiedStockService().get_cn_quote_with_basic_info("000001")
    assert quote["turnover_rate"] == expected
    assert quote["change_percent"] == 0
    assert quote["trade_date"] == "2024-01-04"
    assert quote["data_source"] == "baostock"
    assert quote["turnover_rate_source"] == ("daily_indicators" if expected is not None else None)
    assert quote["turnover_rate_data_source"] == ("tushare" if expected is not None else None)


async def test_newer_market_snapshot_does_not_mix_prior_day_values(stock_db):
    await stock_db.stock_daily_quotes.insert_one({
        "symbol": "000001", "trade_date": "2024-01-03", "period": "daily", "close": 10,
        "turnover_rate": 1, "volume": 200, "pct_chg": 5,
    })
    await stock_db.market_quotes.insert_one({
        "symbol": "000001", "trade_date": "20240104", "last_price": 11,
        "turnover_rate": 0, "volume": 0, "pct_chg": 0,
    })
    quote = await UnifiedStockService().get_cn_quote_with_basic_info("000001")
    assert quote["trade_date"] == "2024-01-04" and quote["price"] == 11
    assert quote["turnover_rate"] == quote["volume"] == quote["change_percent"] == 0


async def test_undated_snapshot_does_not_borrow_a_day_or_turnover(stock_db):
    await stock_db.stock_daily_quotes.insert_one({
        "symbol": "000001", "trade_date": "2024-01-04", "turnover_rate": 9, "close": 10,
    })
    await stock_db.market_quotes.insert_one({"symbol": "000001", "last_price": 11})
    quote = await UnifiedStockService().get_cn_quote_with_basic_info("000001")
    assert quote["price"] == 11
    assert quote["trade_date"] is quote["turnover_rate"] is None


async def test_daily_quote_precedes_legacy_weekly_and_older_snapshot(stock_db):
    await stock_db.stock_daily_quotes.insert_many([
        {"symbol": "000001", "trade_date": "2024-01-04", "close": 15},
        {"symbol": "000001", "trade_date": "2024-01-04", "period": "daily", "close": 10,
         "turnover_rate": 0, "pct_chg": 0, "high": 11, "low": 9, "data_source": "tushare"},
        {"symbol": "000001", "trade_date": "2024-01-05", "period": "weekly", "close": 16},
    ])
    await stock_db.market_quotes.insert_one({
        "symbol": "000001", "trade_date": "2024-01-03", "last_price": 14, "data_source": "akshare",
    })
    quote = await UnifiedStockService().get_cn_quote_with_basic_info("000001")
    assert quote["price"] == quote["prev_close"] == 10
    assert quote["amplitude"] == 20 and quote["turnover_rate"] == 0
    assert quote["trade_date"] == "2024-01-04" and quote["data_source"] == "tushare"


async def test_quote_legacy_numeric_fields_do_not_break_derived_values(stock_db):
    await stock_db.market_quotes.insert_one({
        "symbol": "000001", "trade_date": "2024-01-04", "last_price": "10.00",
        "pct_chg": "0", "high": "11", "low": "9", "turnover_rate": "--",
    })
    quote = await UnifiedStockService().get_cn_quote_with_basic_info("000001")
    assert quote["price"] == quote["prev_close"] == 10
    assert quote["change_percent"] == 0 and quote["amplitude"] == 20
    assert quote["turnover_rate"] is None
