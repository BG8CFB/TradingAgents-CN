"""夜间批量日期窗口 `_recent_sync_trade_dates`：交易日历优先（含当天）。

背景（存量缺陷）：旧实现的补日循环在「库内已有 n 个行情日期」时恒不成立，
当天永远进不了窗口——当天行情要等下一个交易日才入库；循环体按自然日回退
不判开市，周末/节假日日期会混进批量窗口（开发库 stock_daily_indicators
存在周日行是旁证）。

修复语义：窗口 = 交易日历上最近的 n 个开市日；日历不可用时回退库内
daily_quotes distinct。
"""

from datetime import date, timedelta

import pytest

from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig
from app.data.processor.fallback_router import FallbackRouter
from app.data.storage.mongo.collections import get_collection_name

EXCHANGE = "SSE"
PROBE_SYMBOL = "PROBECALQ1"


def _make_router() -> FallbackRouter:
    return FallbackRouter(CapabilityRegistry(), PriorityConfig())


async def _seed_calendar(db, days, is_open):
    coll = db[get_collection_name("trade_calendar", "CN")]
    lo = min(days).isoformat()
    await coll.delete_many({"exchange": EXCHANGE, "cal_date": {"$gte": lo}})
    await coll.insert_many([
        {"exchange": EXCHANGE, "cal_date": d.isoformat(), "is_open": is_open(d)}
        for d in days
    ])


async def _cleanup_calendar(db, days):
    coll = db[get_collection_name("trade_calendar", "CN")]
    await coll.delete_many({
        "exchange": EXCHANGE, "cal_date": {"$gte": min(days).isoformat()}
    })


async def _seed_quotes(db, dates):
    coll = db[get_collection_name("daily_quotes", "CN")]
    await coll.delete_many({"symbol": PROBE_SYMBOL})
    await coll.insert_many([
        {"symbol": PROBE_SYMBOL, "trade_date": d, "period": "daily",
         "close": 1.0, "volume": 1, "data_source": "test"}
        for d in dates
    ])


@pytest.mark.asyncio
async def test_window_is_calendar_open_days_and_includes_today(real_mongo_db):
    """窗口 = 日历开市日；库内已有满额旧日期时当天也必须进窗口。"""
    db = real_mongo_db
    today = date.today()
    days = [today - timedelta(days=i) for i in range(14)]
    await _seed_calendar(db, days, is_open=lambda d: d.weekday() < 5)
    # 库内行情：最旧 6 个自然日中的开市日（不含最近的开市日）——
    # 旧实现里 distinct 已满 6 个，当天（及最近几日）进不了窗口
    db_open_dates = sorted(
        (d.isoformat() for d in days if d.weekday() < 5))[:6]
    await _seed_quotes(db, db_open_dates)
    try:
        router = _make_router()
        window = await router._recent_sync_trade_dates("CN", 6)
        expected = sorted(
            (d.isoformat() for d in days if d.weekday() < 5), reverse=True)[:6]
        assert window == expected
        if today.weekday() < 5:
            assert window[0] == today.isoformat()
        for d in window:
            assert date.fromisoformat(d).weekday() < 5, "非开市日不得混入窗口"
    finally:
        await db[get_collection_name("daily_quotes", "CN")].delete_many(
            {"symbol": PROBE_SYMBOL})
        await _cleanup_calendar(db, days)


@pytest.mark.asyncio
async def test_window_excludes_weekend_even_if_db_has_it(real_mongo_db):
    """库内混入的非开市日不得进窗口（窗口只认日历开市日）。"""
    db = real_mongo_db
    today = date.today()
    days = [today - timedelta(days=i) for i in range(14)]
    await _seed_calendar(db, days, is_open=lambda d: d.weekday() < 5)
    # 库内行情故意含周末日期
    db_dates = [d.isoformat() for d in days]
    await _seed_quotes(db, db_dates)
    try:
        router = _make_router()
        window = await router._recent_sync_trade_dates("CN", 6)
        assert len(window) == 6
        for d in window:
            assert date.fromisoformat(d).weekday() < 5
    finally:
        await db[get_collection_name("daily_quotes", "CN")].delete_many(
            {"symbol": PROBE_SYMBOL})
        await _cleanup_calendar(db, days)


@pytest.mark.asyncio
async def test_falls_back_to_db_dates_when_calendar_closed(real_mongo_db):
    """回看窗口内日历全关（无可用开市日）→ 回退库内 distinct（降序前 n）。"""
    db = real_mongo_db
    today = date.today()
    # 必须覆盖实现的整个回看窗口（30 天）：只关最近两周的话，共享测试库里更早的
    # 残留开市日会被日历路径命中，回退路径根本走不到
    days = [today - timedelta(days=i) for i in range(31)]
    await _seed_calendar(db, days, is_open=lambda d: False)
    db_dates = sorted((d.isoformat() for d in days), reverse=True)[:4]
    await _seed_quotes(db, db_dates)
    try:
        router = _make_router()
        window = await router._recent_sync_trade_dates("CN", 6)
        assert window == db_dates  # 库内只有 4 个，全部返回
    finally:
        await db[get_collection_name("daily_quotes", "CN")].delete_many(
            {"symbol": PROBE_SYMBOL})
        await _cleanup_calendar(db, days)


@pytest.mark.asyncio
async def test_stale_calendar_falls_back_to_db_dates(real_mongo_db):
    """日历停在最长连休之外（同步中断）→ 视为过期，回退库内行情日期。

    日历最新开市日在 15 天前（> 12 天阈值）但非空——直接用它会让批量窗口
    永远停在过期的开市日；库内行情日期更新时必须回退库内。
    """
    db = real_mongo_db
    today = date.today()
    # 日历只写到 15 天前（此后同步中断），此前每周开市 5 天
    cal_days = [today - timedelta(days=i) for i in range(15, 31)]
    await _seed_calendar(db, cal_days, is_open=lambda d: d.weekday() < 5)
    # 库内行情反而更新（最近 4 个自然日）
    db_dates = sorted(
        (d.isoformat() for d in [today - timedelta(days=i) for i in range(4)]),
        reverse=True)
    await _seed_quotes(db, db_dates)
    try:
        router = _make_router()
        window = await router._recent_sync_trade_dates("CN", 6)
        assert window == db_dates  # 回退库内 distinct，不含 15 天前的日历日
    finally:
        await db[get_collection_name("daily_quotes", "CN")].delete_many(
            {"symbol": PROBE_SYMBOL})
        await _cleanup_calendar(db, cal_days)


# ---------------------------------------------------------------------------
# 龙虎榜 / 大宗交易批量分支：带 trade_date 形参的源按日调用合并
# ---------------------------------------------------------------------------

import pandas as pd


class _ByDateProvider:
    """模拟 tushare 形态：get_dragon_tiger 带 trade_date 形参（按日全市场）。"""

    market = "CN"
    name = "probebydate"
    by_date_calls: list = []

    async def get_dragon_tiger(self, symbol=None, trade_date=None,
                               start_date=None, end_date=None):
        if trade_date:
            _ByDateProvider.by_date_calls.append((symbol, trade_date))
            return pd.DataFrame([{"symbol": "000001", "trade_date": trade_date,
                                  "data_source": self.name}])
        return pd.DataFrame([{"symbol": "000001", "trade_date": "via-range",
                              "data_source": self.name}])

    async def get_block_trade(self, symbol=None, trade_date=None,
                              start_date=None, end_date=None):
        if trade_date:
            _ByDateProvider.by_date_calls.append((symbol, trade_date))
            return pd.DataFrame([{"symbol": "000001", "trade_date": trade_date,
                                  "data_source": self.name}])
        return pd.DataFrame([{"symbol": "000001", "trade_date": "via-range",
                              "data_source": self.name}])


class _ByRangeProvider:
    """模拟 akshare 形态：签名无 trade_date（区间语义）。"""

    market = "CN"
    name = "probebyrange"
    range_calls: list = []

    async def get_dragon_tiger(self, symbol=None, start_date=None, end_date=None):
        _ByRangeProvider.range_calls.append((symbol, start_date, end_date))
        return pd.DataFrame([{"symbol": "000001", "trade_date": "via-range",
                              "data_source": self.name}])


@pytest.mark.asyncio
async def test_dragon_tiger_batch_by_date_merges_window(real_mongo_db):
    """全市场请求对带 trade_date 形参的源逐日调用并合并（top_list 按日语义）。"""
    db = real_mongo_db
    today = date.today()
    days = [today - timedelta(days=i) for i in range(14)]
    await _seed_calendar(db, days, is_open=lambda d: d.weekday() < 5)
    _ByDateProvider.by_date_calls = []
    try:
        router = _make_router()
        df = await router._fetch_dragon_tiger_batch(
            _ByDateProvider(), "__all__", "1970-01-01", "2099-12-31")
        expected = sorted(
            (d.isoformat() for d in days if d.weekday() < 5), reverse=True)[:6]
        # 每个窗口日都被以 symbol=None + trade_date 调用
        assert [c[1] for c in _ByDateProvider.by_date_calls] == expected
        assert all(c[0] is None for c in _ByDateProvider.by_date_calls)
        # 结果按日合并
        assert sorted(df["trade_date"].tolist()) == sorted(expected)
    finally:
        await _cleanup_calendar(db, days)


@pytest.mark.asyncio
async def test_dragon_tiger_batch_range_provider_keeps_interval(real_mongo_db):
    """签名无 trade_date 的源（akshare）保持 symbol=None + 区间透传。"""
    db = real_mongo_db
    today = date.today()
    days = [today - timedelta(days=i) for i in range(14)]
    await _seed_calendar(db, days, is_open=lambda d: d.weekday() < 5)
    _ByRangeProvider.range_calls = []
    try:
        router = _make_router()
        df = await router._fetch_dragon_tiger_batch(
            _ByRangeProvider(), "__all__", "2026-01-01", "2026-06-30")
        assert _ByRangeProvider.range_calls == [(None, "2026-01-01", "2026-06-30")]
        assert df["trade_date"].iloc[0] == "via-range"
    finally:
        await _cleanup_calendar(db, days)


@pytest.mark.asyncio
async def test_dragon_tiger_batch_per_symbol_unchanged(real_mongo_db):
    """逐标的请求：按 symbol + 区间直连（不进批量分支）。"""
    _ByDateProvider.by_date_calls = []
    router = _make_router()
    df = await router._fetch_dragon_tiger_batch(
        _ByDateProvider(), "000001", "2026-01-01", "2026-06-30")
    # 按日 provider 收到的是 symbol + 区间（走区间参数，不按日）
    assert _ByDateProvider.by_date_calls == []
    assert df is not None and not df.empty


@pytest.mark.asyncio
async def test_block_trade_batch_by_date(real_mongo_db):
    """大宗交易与龙虎榜同构：带 trade_date 形参的源按窗口逐日合并。"""
    db = real_mongo_db
    today = date.today()
    days = [today - timedelta(days=i) for i in range(14)]
    await _seed_calendar(db, days, is_open=lambda d: d.weekday() < 5)
    _ByDateProvider.by_date_calls = []
    try:
        router = _make_router()
        df = await router._fetch_block_trade_batch(
            _ByDateProvider(), "__all__", "1970-01-01", "2099-12-31")
        expected = sorted(
            (d.isoformat() for d in days if d.weekday() < 5), reverse=True)[:6]
        assert [c[1] for c in _ByDateProvider.by_date_calls] == expected
        assert len(df) == len(expected)
    finally:
        await _cleanup_calendar(db, days)
