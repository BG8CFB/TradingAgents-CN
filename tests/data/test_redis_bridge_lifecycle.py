"""数据层 Redis 桥接随应用全局连接切换的生命周期回归测试（真实 Redis I/O）。"""

import pytest

from app.core import database
from app.core.database import DatabaseManager
from app.data.storage.redis.client import get_redis, reset_client


@pytest.mark.asyncio
async def test_redis_bridge_follows_app_connection(real_app_redis):
    first = real_app_redis
    first_pool = database.redis_pool
    reset_client()
    assert get_redis() is first
    assert await get_redis().ping()

    second_manager = DatabaseManager()
    try:
        await second_manager.init_redis()
        second = second_manager.redis_client
        assert await second.ping()

        database.redis_client, database.redis_pool = second, second_manager.redis_pool
        assert get_redis() is second
        assert await get_redis().ping()

        database.redis_client, database.redis_pool = None, None
        assert get_redis() is None

        database.redis_client, database.redis_pool = first, first_pool
        assert get_redis() is first
        assert await get_redis().ping()
    finally:
        await second_manager.close_connections()
        database.redis_client, database.redis_pool = first, first_pool
        reset_client()
