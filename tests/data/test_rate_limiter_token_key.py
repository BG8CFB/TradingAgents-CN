"""用应用 Redis 验证跨源共享分钟配额、无 Token 独立分桶及日配额。"""

import hashlib
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from app.data.processor.rate_limiter import RateLimiter, _bucket_key
from app.data.storage.redis.counters import _memory_counters


@asynccontextmanager
async def _fresh_keys(redis, *keys):
    """Token 桶仅含八位摘要，写入前检查冲突，只清理由本用例占用的键。"""
    assert not await redis.exists(*keys)
    try:
        yield
    finally:
        await redis.delete(*keys)


class TestBucketKey:
    """_bucket_key 分桶键格式。"""

    def test_with_token_uses_hash_only(self):
        token = uuid4().hex
        digest = hashlib.sha256(token.encode()).hexdigest()[:8]
        assert _bucket_key("tushare", token) == f"ratelimit:{digest}"
        assert _bucket_key("tushare_hk", token) == f"ratelimit:{digest}"
        assert _bucket_key("tushare_us", token) == f"ratelimit:{digest}"

    def test_without_token_uses_source(self):
        assert _bucket_key("akshare", None) == "ratelimit:akshare"

    def test_empty_token_treated_as_absent(self):
        assert _bucket_key("akshare", "") == "ratelimit:akshare"


class TestTokenSharedBucket:
    """同一 Token 跨源共享分钟级配额。"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("separate_limiters", [False, True], ids=["same-instance", "two-instances"])
    async def test_same_token_two_sources_share_quota(self, real_app_redis, separate_limiters):
        source_a = f"tushare_test_a_{uuid4().hex}"
        source_b = f"tushare_test_b_{uuid4().hex}"
        token, other_token = uuid4().hex, uuid4().hex
        bucket = _bucket_key(source_a, token)
        other_bucket = _bucket_key(source_b, other_token)
        assert bucket != other_bucket
        limiter_a = RateLimiter()
        limiter_b = RateLimiter() if separate_limiters else limiter_a
        limiter_a.configure(source_a, rate_per_minute=3, polite_interval_ms=0)
        limiter_b.configure(source_b, rate_per_minute=3, polite_interval_ms=0)

        async with _fresh_keys(real_app_redis, bucket, other_bucket):
            for _ in range(3):
                ok, _ = await limiter_a.acquire(source_a, token=token)
                assert ok is True

            # 另一源共享同一桶，即使另建限流器也不能重复获得额度。
            ok, wait = await limiter_b.acquire(source_b, token=token)
            assert ok is False
            assert wait > 0
            assert await limiter_b.acquire(source_b, token=other_token) == (True, 0)
            assert await real_app_redis.zcard(bucket) == 3
            assert await real_app_redis.zcard(other_bucket) == 1
            assert bucket not in _memory_counters

    @pytest.mark.asyncio
    async def test_no_token_sources_keep_independent_buckets(self, real_app_redis):
        source_x = f"notoken_x_{uuid4().hex}"
        source_y = f"notoken_y_{uuid4().hex}"
        bucket_x, bucket_y = f"ratelimit:{source_x}", f"ratelimit:{source_y}"
        limiter = RateLimiter()
        limiter.configure(source_x, rate_per_minute=2, polite_interval_ms=0)
        limiter.configure(source_y, rate_per_minute=2, polite_interval_ms=0)

        async with _fresh_keys(real_app_redis, bucket_x, bucket_y):
            # 显式空值跳过外部数据源配置解析。
            ok1, _ = await limiter.acquire(source_x, token="")
            ok2, _ = await limiter.acquire(source_x, token="")
            assert ok1 and ok2
            ok3, wait = await limiter.acquire(source_x, token="")
            assert ok3 is False
            assert wait > 0

            ok_other, _ = await limiter.acquire(source_y, token="")
            assert ok_other is True
            assert await real_app_redis.zcard(bucket_x) == 2
            assert await real_app_redis.zcard(bucket_y) == 1


class TestRatePerDay:
    """日配额在分钟额度通过后按本地自然日累计。"""

    @pytest.mark.asyncio
    async def test_daily_quota_rejects_after_limit(self, real_app_redis):
        source = f"tushare_test_day_{uuid4().hex}"
        limiter = RateLimiter()
        limiter.configure(source, rate_per_minute=3, rate_per_day=2, polite_interval_ms=0)

        # 若恰好跨午夜，清理两天的独立计数并用新桶重新验证同日三次请求。
        for _ in range(2):
            token = uuid4().hex
            bucket = _bucket_key(source, token)
            today = datetime.now().date()
            daily_key = f"ratelimit_day:{bucket}:{today:%Y%m%d}"
            tomorrow_key = f"ratelimit_day:{bucket}:{today + timedelta(days=1):%Y%m%d}"

            async with _fresh_keys(real_app_redis, bucket, daily_key, tomorrow_key):
                ok1, _ = await limiter.acquire(source, token=token)
                ok2, _ = await limiter.acquire(source, token=token)
                ok3, wait = await limiter.acquire(source, token=token)
                if datetime.now().date() != today:
                    continue

                assert ok1 and ok2
                assert ok3 is False
                assert wait > 0
                # 日配额先 INCR 再判断，第三次已通过分钟检查，两个计数均为 3。
                assert int(await real_app_redis.get(daily_key)) == 3
                assert 0 < await real_app_redis.ttl(daily_key) <= 48 * 3600
                assert await real_app_redis.zcard(bucket) == 3
                # 第四次触发分钟限制，不再占用日配额。
                ok4, wait4 = await limiter.acquire(source, token=token)
                assert ok4 is False
                assert wait4 > 0
                assert await real_app_redis.zcard(bucket) == 3
                assert int(await real_app_redis.get(daily_key)) == 3
                return
        pytest.fail("两次配额验证均跨日，未能在同一自然日内完成三次请求")
