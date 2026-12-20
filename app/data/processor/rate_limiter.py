"""按数据源控制请求间隔，按来源或共用账户限制每分钟与每日请求数。

Redis 未启动时用进程内计数。运行中连续故障时退避再切本地，定期探测恢复。
连接池繁忙时只通知调用方稍后重试，防止同一窗口同时领取两份额度。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Dict, Optional, Tuple

from redis.exceptions import ConnectionError as RedisConnectionError, RedisError, TimeoutError as RedisTimeoutError

from app.data.storage.redis import client
from app.data.storage.redis.counters import SlidingWindowCounter

logger = logging.getLogger(__name__)

# 触发熔断的连续失败次数
_FAIL_OPEN_THRESHOLD = 3
# 熔断后探测 Redis 恢复的间隔（秒）
_PROBE_INTERVAL = 10.0
# Redis 故障期间短暂退避（秒），避免打爆重连
_REDIS_DOWN_BACKOFF = 5.0
# Token 解析缓存 TTL（秒）：Token 配置变更最迟 5 分钟生效
_TOKEN_CACHE_TTL = 300.0
# 日配额 Redis key 前缀（与分钟级滑动窗口 key 区分）
_DAILY_KEY_PREFIX = "ratelimit_day"


def _bucket_key(source: str, token: Optional[str]) -> str:
    """Token 感知分桶键。

    有 Token：``ratelimit:{sha256(token)[:8]}``（同 Token 跨市场/跨源共享桶，
    不回显 Token 明文）；无 Token：``ratelimit:{source}``。
    """
    if token:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:8]
        return f"ratelimit:{digest}"
    return f"ratelimit:{source}"


class RateLimiter:
    """限流器，按数据源配置不同的限流参数。"""

    def __init__(self):
        self._counters: Dict[str, SlidingWindowCounter] = {}
        self._hourly = SlidingWindowCounter(window_seconds=3600)
        self._limits: Dict[str, dict] = {}
        # 仅保护内存变量，同一限流器可能由不同事件循环驱动。锁内不等待 I/O。
        self._lock = threading.Lock()
        self._redis_fail_count = 0
        self._fail_open_mode = False
        self._last_probe_time = 0.0
        # 内存日配额兜底：bucket:date -> count
        self._memory_daily: Dict[str, int] = {}
        # Token 解析缓存：source -> (token, resolved_at)
        self._token_cache: Dict[str, Tuple[Optional[str], float]] = {}

    def configure(self, source: str, rate_per_minute: int = 60, **kwargs) -> None:
        """配置来源的分钟和每日上限，可按数据域额外限制滚动一小时的调用次数。"""
        self._limits[source] = {
            "hourly_limits": dict(kwargs.get("hourly_limits") or {}),
            "rate_per_minute": rate_per_minute,
            "rate_per_day": kwargs.get("rate_per_day"),
            "last_request_time": 0,
            "polite_interval_ms": kwargs.get("polite_interval_ms", 1000),
        }
        if source not in self._counters:
            self._counters[source] = SlidingWindowCounter(window_seconds=60)

    # ── Token 解析 ──────────────────────────────────────────

    async def _resolve_token(self, source: str, token: Optional[str]) -> Optional[str]:
        """解析源 Token：显式传入优先，其次 ds_key_utils（带 TTL 缓存）。"""
        if token is not None:
            return token or None
        cached = self._token_cache.get(source)
        now = time.time()
        if cached is not None and now - cached[1] < _TOKEN_CACHE_TTL:
            return cached[0]
        try:
            from app.utils.ds_key_utils import get_datasource_api_key

            resolved = await asyncio.to_thread(get_datasource_api_key, source)
        except Exception as exc:
            logger.debug(f"[ratelimit] 解析 {source} Token 失败: {exc}")
            resolved = None
        self._token_cache[source] = (resolved, now)
        return resolved

    async def _daily_quota_check(self, bucket: str, limit: int, *, local: bool) -> Tuple[bool, float]:
        """分钟配额通过后累计每日尝试次数，超额时返回距本地次日零点的秒数。"""
        now = datetime.now()
        key = f"{_DAILY_KEY_PREFIX}:{bucket}:{now:%Y%m%d}"
        redis = None if local else client.get_redis()
        if redis is not None:
            pipe = redis.pipeline()
            pipe.incr(key)
            pipe.expire(key, 48 * 3600)
            count = (await pipe.execute())[0]
        else:
            with self._lock:
                count = self._memory_daily.get(key, 0) + 1
                self._memory_daily[key] = count
        if count <= limit:
            return True, 0.0
        midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return False, max(1.0, (midnight - now).total_seconds())

    async def _local_mode(self) -> bool:
        """熔断时只放一个调用探测实际 Redis，内存读取不能当作恢复信号。"""
        with self._lock:
            if not self._fail_open_mode:
                return False
            now = time.monotonic()
            if now - self._last_probe_time < _PROBE_INTERVAL:
                return True
            self._last_probe_time = now
        try:
            redis = client.get_redis()
            if redis is None or not await redis.ping():
                return True
        except Exception:
            return True
        with self._lock:
            self._fail_open_mode = False
            self._redis_fail_count = 0
        logger.info("Redis 已恢复，恢复共享数据源配额")
        return False

    async def acquire(self, source: str, domain: str = "", token: Optional[str] = None) -> Tuple[bool, float]:
        """尝试获取请求配额，返回是否允许和需等待秒数。同一账户跨来源共用桶。"""
        limits = self._limits.get(source)
        if not limits:
            return True, 0.0

        hourly = limits["hourly_limits"].get(domain)
        if hourly is not None and hourly <= 0:
            return False, float(self._hourly.window_seconds)

        with self._lock:
            now = time.monotonic()
            wait = limits["polite_interval_ms"] / 1000 - (now - limits["last_request_time"])
            if limits["last_request_time"] and wait > 0:
                return False, wait
            limits["last_request_time"] = now

        bucket = _bucket_key(source, await self._resolve_token(source, token))
        async def consume(*, local: bool) -> Tuple[bool, float]:
            allowed, retry = await self._counters[source].try_increment(bucket, limits["rate_per_minute"], local=local)
            if not allowed:
                return False, retry
            if hourly is not None:
                allowed, retry = await self._hourly.try_increment(f"{bucket}:{domain}:hour", hourly, local=local)
                if not allowed:
                    # 该域的小时上限不能耗尽同一账户下其他域的分钟额度。
                    await self._counters[source].try_decrement(bucket, local=local)
                    return False, retry
            if limits["rate_per_day"]:
                return await self._daily_quota_check(bucket, int(limits["rate_per_day"]), local=local)
            return allowed, retry

        if await self._local_mode():
            return await consume(local=True)
        try:
            result = await consume(local=False)
            with self._lock:
                self._redis_fail_count = 0
            return result
        except (RedisError, OSError) as exc:
            # redis-py 5 用 ConnectionError，7 用它的子类 MaxConnectionsError。
            # 池满只表示本进程暂时繁忙，不是共享配额库失效。
            if isinstance(exc, RedisConnectionError) and str(exc) == "Too many connections":
                return False, 0.1
            if not isinstance(exc, (RedisConnectionError, RedisTimeoutError, OSError)):
                # 命令或键类型错误不能触发配额切换。
                logger.warning("数据源配额写入被拒绝 %s/%s，%s", source, domain, type(exc).__name__)
                return False, _REDIS_DOWN_BACKOFF
            with self._lock:
                self._redis_fail_count += 1
                failures = self._redis_fail_count
                if failures >= _FAIL_OPEN_THRESHOLD:
                    self._fail_open_mode = True
                    self._last_probe_time = time.monotonic()
            logger.warning("共享限流计数失败 %s/%s，连续 %d 次，%s", source, domain, failures, type(exc).__name__)
            if failures < _FAIL_OPEN_THRESHOLD:
                return False, _REDIS_DOWN_BACKOFF
            return await consume(local=True)

    async def wait_and_acquire(
        self, source: str, domain: str = "", max_wait: float = 30, token: Optional[str] = None
    ) -> bool:
        """等待后必须重新竞争额度，超过可等待时间立即向调用方返回拒绝。"""
        deadline = time.monotonic() + max_wait
        while time.monotonic() < deadline:
            allowed, wait = await self.acquire(source, domain, token=token)
            if allowed:
                return True
            if wait >= deadline - time.monotonic():
                return False
            await asyncio.sleep(wait)
        return False

    async def release(self, source: str, domain: str = "", token: Optional[str] = None) -> bool:
        """熔断或前置检查阻止实际请求时，归还最近一次分钟配额。失败时保守计数。"""
        if source not in self._counters:
            return False
        bucket = _bucket_key(source, await self._resolve_token(source, token))
        try:
            if domain in self._limits[source]["hourly_limits"]:
                await self._hourly.try_decrement(f"{bucket}:{domain}:hour", local=self._fail_open_mode)
            return await self._counters[source].try_decrement(bucket, local=self._fail_open_mode)
        except Exception as exc:
            logger.debug("归还数据源配额失败 %s/%s，%s", source, domain, type(exc).__name__)
            return False
