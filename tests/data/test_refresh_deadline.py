"""多域刷新总预算与冷却键隔离测试（真实 MongoDB / Redis I/O）。

覆盖：
- 总预算到点时保留已完成域，未完成域记 timeout 并取消收尾，分域锁正常释放
- 外层取消向上传播且不遗留子任务
- 空域集合不再触发 asyncio.wait 空集合错误
- 正常请求在预算内完成，历史 basic_info 按既有规则跳过
- 冷却键区分 as_of 与 history_days，旧无参数键不再命中
"""

import asyncio
import time
from uuid import uuid4

import pytest

from app.data.core.interface import DataInterface
from app.data.core.refresh_service import _cooldown_cache
from app.data.schema.base.enums import RefreshStatus
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.redis.locks import DistributedLock

pytestmark = pytest.mark.requires_db

AS_OF = "2025-06-30"
SYMBOLS = tuple(f"TSTDLY{uuid4().hex}" for _ in range(5))


async def _seed_covered_quotes(db, symbol: str) -> None:
    coll = db[get_collection_name("daily_quotes", "CN")]
    await coll.insert_one(
        {
            "symbol": symbol,
            "trade_date": AS_OF,
            "period": "daily",
            "close": 10.0,
            "volume": 1000,
            "data_source": "test",
        }
    )


def _cooldown_key(symbol: str, as_of: str | None, history_days: int | None) -> str:
    return (
        f"cooldown:CN:{symbol}:daily_quotes:as_of={as_of or ''}"
        f":history_days={history_days if history_days is not None else ''}"
    )


@pytest.fixture
async def refresh_env(real_mongo_db, real_app_redis):
    from app.data.storage.redis.client import reset_client

    reset_client()
    DataInterface.reset_instance()
    try:
        yield real_mongo_db, real_app_redis
    finally:
        await real_mongo_db[get_collection_name("daily_quotes", "CN")].delete_many(
            {"symbol": {"$in": list(SYMBOLS)}, "trade_date": AS_OF, "data_source": "test"}
        )
        for symbol in SYMBOLS:
            _cooldown_cache.invalidate_pattern(f"cooldown:CN:{symbol}:")
        DataInterface.reset_instance()
        reset_client()


class TestOverallTimeout:
    @pytest.mark.asyncio
    async def test_timeout_keeps_completed_and_marks_timed_out(self, refresh_env):
        db, redis = refresh_env
        symbol = SYMBOLS[0]
        await _seed_covered_quotes(db, symbol)
        di = DataInterface.get_instance()

        held_key = f"lock:CN:news:{symbol}"
        held = DistributedLock(held_key, ttl=30)
        assert await held.acquire()
        try:
            started = time.monotonic()
            result = await di.refresh(
                "CN",
                symbol,
                domains=["daily_quotes", "news"],
                force=True,
                timeout=10,
                as_of=AS_OF,
                overall_timeout=0.5,
            )
            elapsed = time.monotonic() - started

            assert elapsed < 4.0
            assert result.domains["daily_quotes"].status == "fresh"
            timed_out = result.domains["news"]
            assert timed_out.status == "timeout"
            assert timed_out.error
            # 外部持锁未被误释放；已完成域的分域锁已获取并释放
            assert await redis.get(held_key) is not None
            assert await redis.get(f"lock:CN:daily_quotes:{symbol}") is None
        finally:
            await held.release()

    @pytest.mark.asyncio
    async def test_outer_cancel_propagates_without_leftover_tasks(self, refresh_env):
        _, redis = refresh_env
        symbol = SYMBOLS[3]
        di = DataInterface.get_instance()

        held_key = f"lock:CN:daily_quotes:{symbol}"
        held = DistributedLock(held_key, ttl=30)
        assert await held.acquire()
        baseline = {
            task for task in asyncio.all_tasks()
            if task is not asyncio.current_task()
        }
        try:
            outer = asyncio.create_task(
                di.refresh(
                    "CN",
                    symbol,
                    domains=["daily_quotes"],
                    force=True,
                    timeout=10,
                    overall_timeout=30,
                )
            )
            await asyncio.sleep(0.4)
            assert not outer.done()
            outer.cancel()
            with pytest.raises(asyncio.CancelledError):
                await outer
            await asyncio.sleep(0)
            remaining = {
                task for task in asyncio.all_tasks()
                if task is not asyncio.current_task()
            } - baseline
            assert not remaining
            assert await redis.get(held_key) is not None
        finally:
            await held.release()
            assert await redis.get(held_key) is None

    @pytest.mark.asyncio
    async def test_empty_domains_with_budget(self, refresh_env):
        di = DataInterface.get_instance()
        result = await di.refresh(
            "CN",
            SYMBOLS[2],
            domains=[],
            force=True,
            overall_timeout=1,
        )
        assert result.domains == {}
        assert result.status == RefreshStatus.FAILED

    @pytest.mark.asyncio
    async def test_normal_request_with_budget(self, refresh_env):
        db, redis = refresh_env
        symbol = SYMBOLS[1]
        await _seed_covered_quotes(db, symbol)
        di = DataInterface.get_instance()

        result = await di.refresh(
            "CN",
            symbol,
            domains=["daily_quotes", "basic_info"],
            force=True,
            timeout=10,
            as_of=AS_OF,
            overall_timeout=5,
        )

        assert result.domains["daily_quotes"].status == "fresh"
        basic_info = result.domains["basic_info"]
        assert basic_info.status == RefreshStatus.SKIPPED.value
        assert "as_of" in (basic_info.error or "")
        assert result.status == RefreshStatus.FRESH
        assert await redis.get(f"lock:CN:daily_quotes:{symbol}") is None


class TestCooldownKeyIsolation:
    @pytest.mark.asyncio
    async def test_cooldown_key_includes_as_of_and_history_days(self, refresh_env):
        _, redis = refresh_env
        symbol = SYMBOLS[4]
        di = DataInterface.get_instance()

        held_key = f"lock:CN:daily_quotes:{symbol}"
        held = DistributedLock(held_key, ttl=30)
        assert await held.acquire()
        try:
            # 旧的无参数键不再命中：持锁下进入等待并触发预算超时
            _cooldown_cache.set(
                f"cooldown:CN:{symbol}:daily_quotes", True, ttl=300
            )
            legacy = await di.refresh(
                "CN",
                symbol,
                domains=["daily_quotes"],
                force=False,
                timeout=10,
                as_of=AS_OF,
                overall_timeout=0.4,
            )
            assert legacy.domains["daily_quotes"].status == "timeout"

            # 完全匹配的键直接命中冷却，不等待持锁域
            _cooldown_cache.set(
                _cooldown_key(symbol, AS_OF, None), True, ttl=300
            )
            started = time.monotonic()
            hit = await di.refresh(
                "CN",
                symbol,
                domains=["daily_quotes"],
                force=False,
                timeout=10,
                as_of=AS_OF,
                overall_timeout=2,
            )
            assert hit.domains["daily_quotes"].status == "fresh"
            assert time.monotonic() - started < 1.0

            # 同一 as_of 不同 history_days 不共用冷却
            different_history = await di.refresh(
                "CN",
                symbol,
                domains=["daily_quotes"],
                force=False,
                timeout=10,
                as_of=AS_OF,
                history_days=30,
                overall_timeout=0.4,
            )
            assert different_history.domains["daily_quotes"].status == "timeout"

            # 同一 history_days 不同 as_of 也不共用冷却
            different_as_of = await di.refresh(
                "CN",
                symbol,
                domains=["daily_quotes"],
                force=False,
                timeout=10,
                as_of="2025-06-29",
                overall_timeout=0.4,
            )
            assert different_as_of.domains["daily_quotes"].status == "timeout"
        finally:
            await held.release()
            assert await redis.get(held_key) is None
