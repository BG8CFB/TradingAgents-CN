"""公司名称解析：分析工作线程（独立事件循环）经主循环桥读取 basic_info。"""

import asyncio

import pytest

from app.data.storage.mongo.collections import get_collection_name

SYM = "900311"


@pytest.fixture
async def tool_db(mongodb_available):
    from app.core.async_utils import set_main_loop
    from app.core.database import close_database, init_database
    from app.data.storage.mongo.client import reset_client

    reset_client()
    await init_database()
    set_main_loop(asyncio.get_running_loop())
    from app.data.storage.mongo.client import get_motor_db

    db = get_motor_db()
    coll = db[get_collection_name("basic_info", "CN")]
    await coll.delete_many({"symbol": SYM})
    await coll.insert_one({"symbol": SYM, "market": "CN", "name": "跨循环测试股", "data_source": "test"})
    try:
        yield db
    finally:
        await coll.delete_many({"symbol": SYM})
        set_main_loop(None)
        await close_database()
        reset_client()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_resolve_company_in_worker_loop_reads_name(tool_db):
    from app.engine.agents.utils.agent_config import resolve_company_name
    from app.engine.orchestrator.agents import _resolve_company

    def worker():
        return asyncio.run(_resolve_company(SYM))

    name = await asyncio.to_thread(worker)
    assert name == "跨循环测试股"

    def worker_legacy():
        return asyncio.run(resolve_company_name(SYM, {"is_china": True, "is_hk": False, "is_us": False}))

    legacy_name = await asyncio.to_thread(worker_legacy)
    assert legacy_name == "跨循环测试股"
