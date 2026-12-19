"""services 层测试共享 fixtures。

real_mongo_db 复用 tests/data/conftest.py 的实现（连接真实 MongoDB 容器 +
双向 reset_client 防 SimulatedMongoDB 泄漏），这里仅做包内导入注册。
"""

import pytest_asyncio

from tests.data import conftest as data_fixtures

real_mongo_db = data_fixtures.real_mongo_db
seed_factor_inputs = data_fixtures.seed_factor_inputs


@pytest_asyncio.fixture
async def queue_env(real_mongo_db, real_app_redis):
    """队列集成使用独立测试库，清理仅按本用例生成的任务编号进行。"""
    from app.services.queue import (
        READY_LIST, SET_COMPLETED, SET_DEAD_LETTER, SET_FAILED, SET_PROCESSING,
        TASK_PREFIX, USER_PROCESSING_PREFIX, VISIBILITY_TIMEOUT_PREFIX,
    )
    from app.services.queue_service import QueueService

    r = real_app_redis
    # 全局 ready 队列存在其它任务时不能让测试 Worker 取走该任务。
    if await r.llen(READY_LIST) or await r.scard(SET_PROCESSING):
        raise RuntimeError("队列用例需要独立且空闲的测试 Redis 数据库")
    state = {"tasks": set(), "users": set()}
    try:
        yield real_mongo_db, r, QueueService(r), state
    finally:
        for task_id in state["tasks"]:
            await r.delete(TASK_PREFIX + task_id, VISIBILITY_TIMEOUT_PREFIX + task_id)
            await r.lrem(READY_LIST, 0, task_id)
            for name in (SET_PROCESSING, SET_COMPLETED, SET_FAILED, SET_DEAD_LETTER):
                await r.srem(name, task_id)
        for user_id in state["users"]:
            await r.delete(USER_PROCESSING_PREFIX + user_id)
        if state["tasks"]:
            await real_mongo_db.analysis_tasks.delete_many({"task_id": {"$in": list(state["tasks"])}})
