"""从分析工作线程验证市场快照和自动补采开关。"""

import asyncio
import json
from datetime import timedelta

import pytest

from app.core.async_utils import get_main_loop, set_main_loop
from app.data.core.index_universe import get_index_symbols
from app.data.core.interface import database_reads_only
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.redis.client import reset_client
from app.data.storage.redis.locks import DistributedLock
from app.engine.tools.common.index_snapshot import MARKET_INDICES
from app.engine.tools.datasources.china_market import get_china_market_overview
from app.utils.time_utils import now_config_tz

pytestmark = pytest.mark.requires_db


async def test_partial_coverage_keeps_real_snapshot_and_names_missing_indices(patrol_db):
    assert set(MARKET_INDICES) == {"000001.SH", "399001.SZ", "399006.SZ"}
    assert set(MARKET_INDICES) <= set(get_index_symbols("CN"))
    await patrol_db[get_collection_name("index_quotes", "CN")].insert_one(
        {"symbol": "399006.SZ", "trade_date": "2026-11-09", "close": 2458.562, "data_source": "akshare"}
    )
    previous = get_main_loop()
    set_main_loop(asyncio.get_running_loop())
    try:
        result = json.loads(await asyncio.to_thread(get_china_market_overview, "2026-11-09", True, False))
    finally:
        set_main_loop(previous)
    assert result["status"] == "success"
    assert [r["symbol"] for r in result["index_snapshot"]] == ["399006.SZ"]
    assert "2458.562" in result["data"]
    assert "000001.SH" in result["data"] and "399001.SZ" in result["data"]
    assert result["data"].count("库内未查到") == 2 and "读取失败" not in result["data"]


async def test_readonly_does_not_attempt_sector_refresh_but_normal_read_observes_lock(patrol_db, real_app_redis):
    today = now_config_tz().date()
    old = (today - timedelta(days=2)).isoformat()
    coll = patrol_db[get_collection_name("sector_quotes", "CN")]
    await coll.insert_one({"sector_code": "BK0001", "trade_date": old, "sector_name": "食品饮料", "pct_chg": 1.5})
    previous = get_main_loop()
    reset_client()
    set_main_loop(asyncio.get_running_loop())
    lock = DistributedLock("lock:CN:sector_quotes:__all__", ttl=45)
    try:
        assert await lock.acquire()
        try:
            with database_reads_only():
                cached = json.loads(await asyncio.to_thread(get_china_market_overview, today.isoformat(), False, True))[
                    "data"
                ]
            regular = json.loads(await asyncio.to_thread(get_china_market_overview, today.isoformat(), False, True))[
                "data"
            ]
            assert "本轮未执行刷新" not in cached and "本轮未执行刷新" in regular
            for body in (cached, regular):
                assert "食品饮料" in body and old in body and "库内最近交易日" in body
            assert await coll.count_documents({}) == 1
            assert await real_app_redis.exists("lock:CN:sector_quotes:__all__")
        finally:
            await lock.release()
    finally:
        set_main_loop(previous)
        reset_client()
