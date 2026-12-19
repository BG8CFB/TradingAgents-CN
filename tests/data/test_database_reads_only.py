"""database_reads_only 上下文测试（真实 MongoDB I/O，不 mock 底层）。

覆盖：
- 空库读取显式 auto_refresh=True 时被上下文禁止，不触发补数；
- 非空真实读取正常返回数据且 auto_refreshed 仍为 False；
- 上下文可嵌套，子上下文异常后外层仍生效，退出后恢复原值。
"""

import asyncio
import uuid

import pytest

from app.core.async_utils import get_main_loop, set_main_loop
from app.data.core.interface import _DATABASE_READS_ONLY, database_reads_only
from app.data.storage.mongo.collections import get_collection_name
from app.engine.tools.common.data_access import read_with_refresh

pytestmark = pytest.mark.requires_db


@pytest.fixture
async def empty_symbol(real_mongo_db):
    """只使用未被占用的测试代码，保留库内任何已有记录。"""
    coll = real_mongo_db[get_collection_name("basic_info", "CN")]
    for _ in range(10):
        symbol = f"98{uuid.uuid4().int % 10000:04d}"
        if await coll.find_one({"symbol": symbol}) is None:
            return symbol
    pytest.fail("未找到可用的空白测试代码")


async def test_empty_read_under_context_does_not_auto_refresh(empty_symbol, data_interface):
    with database_reads_only():
        result = await data_interface.read("CN", "basic_info", empty_symbol, auto_refresh=True)
    assert result["data"] is None
    assert result["auto_refreshed"] is False
    assert result["refresh"] is None


async def test_worker_thread_reads_database_without_refresh(real_mongo_db, empty_symbol):
    """走和预加载相同的工作线程及主循环桥接，既验证缺数也验证实际命中。"""
    coll = real_mongo_db[get_collection_name("basic_info", "CN")]
    previous = get_main_loop()
    inserted = None
    set_main_loop(asyncio.get_running_loop())
    try:
        with database_reads_only():
            assert await asyncio.to_thread(_DATABASE_READS_ONLY.get) is True
            assert await asyncio.to_thread(read_with_refresh, "CN", "basic_info", empty_symbol) is None
            inserted = await coll.insert_one({
                "symbol": empty_symbol, "name": "回放样本", "market": "CN",
                "list_status": "L", "data_source": "tests",
            })
            result = await asyncio.to_thread(read_with_refresh, "CN", "basic_info", empty_symbol)
            assert result["data"]["name"] == "回放样本"
            assert result["auto_refreshed"] is False
            assert result["refresh"] is None
    finally:
        set_main_loop(previous)
        if inserted is not None:
            await coll.delete_one({"_id": inserted.inserted_id})


async def test_nested_context_and_exception_restoration(empty_symbol, data_interface):
    assert _DATABASE_READS_ONLY.get() is False
    with database_reads_only():
        with pytest.raises(RuntimeError, match="inner failure"):
            with database_reads_only():
                raise RuntimeError("inner failure")
        assert _DATABASE_READS_ONLY.get() is True
        result = await data_interface.read("CN", "basic_info", empty_symbol, auto_refresh=True)
        assert result["auto_refreshed"] is False
        assert result["refresh"] is None
    assert _DATABASE_READS_ONLY.get() is False


async def test_stale_read_only_does_not_enqueue_refresh(isolated_mongo_db):
    """同一条过期数据只在正常读路径触发新鲜度通知。"""
    from app.data.core.interface import DataInterface
    from app.data.schema.base.enums import FreshnessState

    symbol = "980033"
    await isolated_mongo_db[get_collection_name("basic_info", "CN")].insert_one({
        "symbol": symbol, "name": "只读时点", "market": "CN", "updated_at": "2001-01-01T00:00:00Z",
    })
    di = DataInterface()
    with database_reads_only():
        result = await di.read("CN", "basic_info", symbol, auto_refresh=True)
    assert result["data"]["symbol"] == symbol
    assert result["freshness"] == FreshnessState.STALE
    assert di.reader._refresh_queue is None
