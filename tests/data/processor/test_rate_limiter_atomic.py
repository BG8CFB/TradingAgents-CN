"""滑动窗口并发扣减回归，分别验证应用 Redis 的 Lua 计数和未启动时的内存计数。"""

import asyncio
from contextlib import AsyncExitStack
from functools import partial
from uuid import uuid4

import pytest
from redis import VERSION as REDIS_VERSION

from app.data.processor.rate_limiter import RateLimiter
from app.data.storage.redis.client import get_redis
from app.data.storage.redis.counters import SlidingWindowCounter, _memory_counters

pytestmark = pytest.mark.asyncio


@pytest.fixture
def memory_source():
    """应用未启动时使用独立的内存桶，防止误用其他用例留下的 Redis 连接。"""
    assert get_redis() is None
    source = f"test_memory_{uuid4().hex}"
    try:
        yield source
    finally:
        _memory_counters.pop(f"ratelimit:{source}", None)


async def _check_concurrent_quota(source: str, instances: int = 1) -> None:
    """同源 100 次并发扣减，共用 10 次额度，其余请求必须返回等待时间。"""
    limiters = [RateLimiter() for _ in range(instances)]
    for limiter in limiters:
        limiter.configure(source, rate_per_minute=10, polite_interval_ms=0)
    # 显式传空 Token，确保只按来源分桶，不触发外部数据源配置查询。
    results = await asyncio.gather(
        *(limiters[i % instances].acquire(source, domain="test", token="") for i in range(100))
    )
    assert sum(ok for ok, _ in results) == 10
    assert all(wait == 0 if ok else wait > 0 for ok, wait in results)


async def _check_retry_contract(key: str) -> None:
    """前两次立即通过，第三次超限并返回正等待时间。"""
    counter = SlidingWindowCounter(window_seconds=60)
    for _ in range(2):
        allowed, retry = await counter.try_increment(key, 2)
        assert allowed is True
        assert retry == 0

    allowed, retry = await counter.try_increment(key, 2)
    assert allowed is False
    assert retry > 0
    assert await counter.get_count(key) == 2


class TestRateLimiterAtomicMemoryFallback:
    """应用未启动时，底层计数器由进程内锁保证原子性。"""

    async def test_concurrent_acquire_does_not_exceed_limit(self, memory_source):
        await _check_concurrent_quota(memory_source)
        assert len(_memory_counters[f"ratelimit:{memory_source}"]) == 10

    async def test_rejected_acquire_does_not_consume_quota(self, memory_source):
        limiter = RateLimiter()
        limiter.configure(memory_source, rate_per_minute=2, rate_per_day=3, polite_interval_ms=0)
        for _ in range(2):
            ok, _ = await limiter.acquire(memory_source, domain="test", token="")
            assert ok is True

        ok, wait = await limiter.acquire(memory_source, domain="test", token="")
        assert ok is False
        assert wait > 0
        counter = SlidingWindowCounter(window_seconds=60)
        assert await counter.get_count(f"ratelimit:{memory_source}") == 2
        # 拒绝发生在分钟检查时，不应再向进程内日配额计数。
        assert sum(limiter._memory_daily.values()) == 2

    async def test_try_increment_returns_allowed_and_retry(self, memory_source):
        key = f"ratelimit:{memory_source}"
        await _check_retry_contract(key)
        assert len(_memory_counters[key]) == 2


class TestRateLimiterAtomicRedisPath:
    """直接核实 Redis 有序集合，避免脚本异常降级后仍误判测试通过。"""

    @pytest.mark.parametrize("instances", [1, 2], ids=["single", "shared"])
    async def test_concurrent_acquire_with_real_redis(self, real_app_redis, instances):
        source = f"test_atomic_{uuid4().hex}"
        key = f"ratelimit:{source}"
        assert not await real_app_redis.exists(key)
        try:
            await _check_concurrent_quota(source, instances)
            assert await real_app_redis.zcard(key) == 10
            assert 0 < await real_app_redis.ttl(key) <= 120
            assert key not in _memory_counters
        finally:
            await real_app_redis.delete(key)

    async def test_try_increment_returns_allowed_and_retry(self, real_app_redis):
        key = f"ratelimit:test_contract_{uuid4().hex}"
        assert not await real_app_redis.exists(key)
        try:
            await _check_retry_contract(key)
            assert await real_app_redis.zcard(key) == 2
            assert key not in _memory_counters
        finally:
            await real_app_redis.delete(key)

    async def test_pool_exhaustion_never_grants_local_quota(self, real_app_redis):
        """占满真实池跨过熔断阈值，释放后两个限流器应立即共享同一份配额。"""
        source = f"test_pool_{uuid4().hex}"
        key = f"ratelimit:{source}"
        limiter, other = RateLimiter(), RateLimiter()
        for instance in (limiter, other):
            instance.configure(source, rate_per_minute=1, polite_interval_ms=0)

        pool = real_app_redis.connection_pool
        # redis-py 5.3 起无需提供命令名，早期 5.x 仍要求这个参数。
        args = ("EVAL",) if REDIS_VERSION[:2] < (5, 3) else ()
        assert not await real_app_redis.exists(key)
        try:
            async with AsyncExitStack() as held:
                async def hold_connection():
                    connection = await pool.get_connection(*args)
                    held.push_async_callback(pool.release, connection)

                # 等所有连接都取得或报错后再退出，确保部分失败也能逐一归还。
                results = await asyncio.gather(
                    *(hold_connection() for _ in range(pool.max_connections)), return_exceptions=True
                )
                for result in results:
                    if isinstance(result, BaseException):
                        raise result

                attempts = [await limiter.acquire(source, token="") for _ in range(4)]
                assert all(not ok and wait > 0 for ok, wait in attempts), attempts

            assert key not in _memory_counters
            assert limiter._fail_open_mode is False
            assert await real_app_redis.zcard(key) == 0
            assert await limiter.acquire(source, token="") == (True, 0)
            allowed, wait = await other.acquire(source, token="")
            assert allowed is False
            assert wait > 0
            assert await real_app_redis.zcard(key) == 1
        finally:
            await real_app_redis.delete(key)


async def test_hourly_snapshot_quota_is_shared_without_starving_history(real_app_redis):
    """同一来源的两个实例共用快照上限。拒绝的快照不能占用日线的分钟额度。"""
    source = f"quota_{uuid4().hex}"
    instances = [RateLimiter(), RateLimiter()]
    for limiter in instances:
        limiter.configure(source, rate_per_minute=12, polite_interval_ms=0, hourly_limits={"market_quotes": 2})
    try:
        attempts = await asyncio.gather(*(
            instances[i % 2].acquire(source, "market_quotes", token="") for i in range(10)
        ))
        assert sum(granted for granted, _ in attempts) == 2
        assert all(delay > 3500 for granted, delay in attempts if not granted)
        for _ in range(10):
            assert await instances[1].acquire(source, "daily_quotes", token="") == (True, 0.0)
        assert not (await instances[0].acquire(source, "daily_quotes", token=""))[0]
    finally:
        await real_app_redis.delete(f"ratelimit:{source}", f"ratelimit:{source}:market_quotes:hour")


async def test_router_skips_exhausted_source_within_budget(fallback_router, isolated_mongo_db):
    """已注册的真实源在分钟窗口耗尽时跳过，不能靠源缺席或网络失败通过。"""
    source = "akshare"
    provider, adapter = await fallback_router._get_provider_adapter("CN", source)
    assert provider is not None and adapter is not None
    limiter = fallback_router._rate_limiter
    limiter.configure(source, rate_per_minute=0, polite_interval_ms=0)
    fetch = partial(fallback_router._fetch_raw, domain="market_quotes", symbol="__all__",
                    start="2026-12-18", end="2026-12-18", market="CN")
    async with asyncio.timeout(2):
        outcome = await fallback_router.fetch_source("CN", "market_quotes", source, fetch, symbol="__all__")
    assert outcome == ("skip", [], None)
    assert limiter._limits[source]["last_request_time"] > 0


async def test_zero_hourly_quota_skips_only_affected_domain(memory_source):
    limiter = RateLimiter()
    limiter.configure(memory_source, rate_per_minute=1, polite_interval_ms=0, hourly_limits={"market_quotes": 0})
    assert not await limiter.wait_and_acquire(memory_source, "market_quotes", token="", max_wait=0.2)
    assert await limiter.acquire(memory_source, "daily_quotes", token="") == (True, 0)
