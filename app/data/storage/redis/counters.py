"""滑动窗口配额。Redis 客户端存在时，失败交给调用者裁定，不能再扣一份本地额度。"""

import threading
import time
import uuid
from collections import defaultdict
from typing import Dict, Tuple

from app.data.storage.redis import client

_memory_counters: Dict[str, list] = defaultdict(list)
_memory_counters_lock = threading.Lock()


# Lua 脚本：原子地"清理过期 + 检查配额 + 写入 + 设置 TTL"
# 返回 [allowed(0/1), retry_after_seconds]
# allowed=1 表示本次请求占用配额成功；allowed=0 表示配额已满
# 注意：脚本接受 ZSET key、当前时间戳 now、cutoff 时间戳、唯一 member（避免覆盖）、
# 上限 limit、TTL expire_seconds
_LUA_TRY_INCREMENT = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local cutoff = tonumber(ARGV[2])
local member = ARGV[3]
local limit = tonumber(ARGV[4])
local expire = tonumber(ARGV[5])

redis.call('ZREMRANGEBYSCORE', key, 0, cutoff)
local count = redis.call('ZCARD', key)
if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local wait = oldest[2] and tonumber(oldest[2]) - cutoff or now - cutoff
    return {0, math.max(1, math.ceil(wait))}
end
redis.call('ZADD', key, now, member)
redis.call('EXPIRE', key, expire)
return {1, 0}
"""


class SlidingWindowCounter:
    """滑动窗口计数器。"""

    def __init__(self, window_seconds: int = 60):
        self.window_seconds = window_seconds

    async def _count(self, key: str, *, append: bool) -> int:
        now = time.time()
        cutoff = now - self.window_seconds
        redis = client.get_redis()
        if redis is not None:
            pipe = redis.pipeline()
            if append:
                pipe.zadd(key, {uuid.uuid4().hex: now})
            pipe.zremrangebyscore(key, 0, cutoff)
            pipe.zcard(key)
            pipe.expire(key, self.window_seconds * 2)
            return (await pipe.execute())[-2]

        with _memory_counters_lock:
            entries = _memory_counters[key] = [t for t in _memory_counters[key] if t > cutoff]
            if append:
                entries.append(now)
            return len(entries)

    async def increment(self, key: str) -> int:
        """增加一次并返回当前窗口计数。限流决策须用 try_increment 一次完成。"""
        return await self._count(key, append=True)

    async def get_count(self, key: str) -> int:
        """读取窗口内有效次数，不消耗额度。"""
        return await self._count(key, append=False)

    async def try_increment(self, key: str, limit: int, *, local: bool = False) -> Tuple[bool, float]:
        """原子占用一次额度，返回是否成功及需等待秒数。仅未启动或熔断时走本地。"""
        now = time.time()
        cutoff = now - self.window_seconds
        redis = None if local else client.get_redis()
        if redis is not None:
            # 一次脚本完成清理、判定、递增与续期。成员独立于时间戳，防并发覆盖。
            allowed, retry = await redis.eval(
                _LUA_TRY_INCREMENT, 1, key, now, cutoff, uuid.uuid4().hex, int(limit), self.window_seconds * 2,
            )
            return bool(int(allowed)), float(retry)

        with _memory_counters_lock:
            entries = _memory_counters[key] = [t for t in _memory_counters[key] if t > cutoff]
            if len(entries) >= limit:
                return False, max(0.1, entries[0] - cutoff if entries else self.window_seconds)
            entries.append(now)
            return True, 0.0

    async def try_decrement(self, key: str, *, local: bool = False) -> bool:
        """请求未发出时，归还窗口内最近一份配额。没有有效记录则返回 False。"""
        cutoff = time.time() - self.window_seconds
        redis = None if local else client.get_redis()
        if redis is not None:
            pipe = redis.pipeline()
            pipe.zremrangebyscore(key, 0, cutoff)
            pipe.zpopmax(key, count=1)
            return bool((await pipe.execute())[-1])

        with _memory_counters_lock:
            entries = _memory_counters[key] = [t for t in _memory_counters[key] if t > cutoff]
            if not entries:
                return False
            entries.pop()
            return True
