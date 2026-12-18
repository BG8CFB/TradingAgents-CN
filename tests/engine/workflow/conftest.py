"""workflow 测试共享夹具。

种子 builtin 升级对齐（与生产 lifespan 的 seeder 语义一致）：种子 JSON 变化后
测试 DB 中的 builtin 条目按 hash 覆盖升级，避免「DB 旧条目 + 新种子代码」错配
（用户自建 builtin=false 条目不受影响）。agents 与 workflows 两个集合都同步——
否则集合一旦非空（如用例插入自定义条目），「空集合→种子降级」路径关闭，
内置条目将查不到。夹具后清缓存，防跨用例串味。

真实库回放夹具 workflow_replay_db（仅对显式标记的编排结构回归用例启用）：
- 复用 tests/data/conftest.py 的 real_mongo_db 连接真实 MongoDB，并把当前测试
  事件循环临时注册为 app.core.async_utils 主循环，供同步工具桥接读库；
- 用例期间进入 database_reads_only()：命中缺失数据时不自动补采，已有数据按
  真实库回放返回。
"""

import asyncio

import pytest

from tests.data import conftest as data_fixtures

real_mongo_db = data_fixtures.real_mongo_db


@pytest.fixture(autouse=True)
def _sync_workflow_seeds():
    from app.engine.orchestrator.workflow import store
    from app.engine.orchestrator.workflow.loader import clear_workflow_cache
    from app.engine.orchestrator.workflow.seeder import sync_agent_specs, sync_workflow_specs

    sync_agent_specs()
    sync_workflow_specs()
    store.invalidate_store_cache()
    clear_workflow_cache()
    yield
    store.invalidate_store_cache()
    clear_workflow_cache()


@pytest.fixture
async def workflow_replay_db(real_mongo_db):
    """启用真实库只读回放：不自动补采缺失数据，用例结束后还原主循环注册。"""
    from app.core.async_utils import get_main_loop, set_main_loop
    from app.data.core.interface import database_reads_only

    old_loop = get_main_loop()
    set_main_loop(asyncio.get_running_loop())
    try:
        with database_reads_only():
            yield real_mongo_db
    finally:
        set_main_loop(old_loop)
