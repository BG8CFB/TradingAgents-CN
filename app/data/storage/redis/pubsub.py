"""异步刷新队列 — Redis list 实现。"""

import json
import logging

from app.data.storage.redis.client import get_redis

logger = logging.getLogger(__name__)

# Reader 与消费器分别创建实例，降级时仍须共享同一进程、同一键的消息。
_memory_queues: dict[str, list[str]] = {}


class RefreshQueue:
    """按市场分流的 FIFO 队列。连接缺失或操作失败时降级到进程内存。"""

    def __init__(self, *, key_prefix: str = "queue:refresh"):
        self.key_prefix = key_prefix

    def key_for(self, market: str) -> str:
        """返回生产与消费共用的市场队列键，默认兼容存量 Redis 列表。"""
        return f"{self.key_prefix}:{market}"

    async def publish_refresh(self, market: str, symbol: str, domain: str) -> None:
        """发布刷新任务到队列。"""
        message = json.dumps({
            "market": market,
            "symbol": symbol,
            "domain": domain,
        })
        key = self.key_for(market)

        try:
            redis = get_redis()
            if redis is not None:
                await redis.rpush(key, message)
                return
        except Exception as exc:
            logger.warning("Redis 刷新队列写入失败，降级内存 key=%s: %s", key, exc)
        _memory_queues.setdefault(key, []).append(message)

    async def pop_refresh(self, market: str) -> dict | None:
        """从队列弹出一个刷新任务。"""
        key = self.key_for(market)
        try:
            redis = get_redis()
            if redis is not None:
                message = await redis.lpop(key)
                if message:
                    return json.loads(message)
        except Exception as exc:
            logger.warning("Redis 刷新队列读取失败，降级内存 key=%s: %s", key, exc)
        # Redis 恢复后列表可能为空，仍需消费中断期间本进程接收的请求。
        pending = _memory_queues.get(key)
        if not pending:
            return None
        message = pending.pop(0)
        if not pending:
            _memory_queues.pop(key, None)
        return json.loads(message)
