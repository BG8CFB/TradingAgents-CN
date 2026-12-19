"""串行处理 Reader 的过期数据通知，通过 DataInterface 复用刷新锁和冷却规则。"""

import asyncio
import logging

from app.data.core.market import is_market_sync_enabled
from app.data.storage.redis.pubsub import RefreshQueue

logger = logging.getLogger(__name__)

_consumer_started = False


async def consume_refresh_batch(queue: RefreshQueue) -> int:
    """串行消费一轮，每市场最多出队 10 条，返回本轮出队数。"""
    processed = 0
    for market in ("CN", "HK", "US"):
        for _ in range(10):
            # 单次刷新可能耗时数十秒，开关在批次中途关闭后也要保留未取出的消息。
            if not is_market_sync_enabled(market):
                break
            msg = await queue.pop_refresh(market)
            if not msg:
                break
            await _handle_refresh_message(market, msg)
            processed += 1
    return processed


async def refresh_queue_consumer_loop() -> None:
    """常驻消费协程。无消息或当轮异常时退避，取消后允许再次启动。"""
    global _consumer_started
    if _consumer_started:
        return
    _consumer_started = True

    queue = RefreshQueue()
    logger.info("按需刷新队列消费器已启动")

    try:
        while True:
            try:
                processed = await consume_refresh_batch(queue)
            except Exception as e:
                logger.warning("刷新队列消费异常（本轮跳过）: %s", e)
                processed = 0
            # 无消息时休眠，避免空转烧 CPU
            await asyncio.sleep(5 if processed == 0 else 1)
    finally:
        _consumer_started = False


async def _handle_refresh_message(market: str, msg: dict) -> None:
    """执行单条刷新消息（失败只记日志，不阻断消费循环）。"""
    symbol = msg.get("symbol")
    domain = msg.get("domain")
    if not symbol or not domain:
        return
    try:
        from app.data.core.interface import DataInterface

        di = DataInterface.get_instance()
        await di.refresh(market, symbol, domains=[domain], timeout=30)
        logger.debug("按需刷新完成 %s/%s/%s", market, symbol, domain)
    except Exception as e:
        logger.warning("按需刷新失败 %s/%s/%s: %s", market, symbol, domain, e)


def start_refresh_consumer():
    """注册消费协程到 task_registry（幂等：已启动则跳过）。"""
    if _consumer_started:
        return
    from app.core.task_registry import task_registry

    task_registry.register(
        refresh_queue_consumer_loop(),
        name="data_refresh_queue_consumer",
        critical=False,
    )
