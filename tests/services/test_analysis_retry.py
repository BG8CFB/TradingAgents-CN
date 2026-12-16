"""分析任务失败重试：从持久化任务档案重建原始请求（真实 MongoDB I/O，无 mock）。"""

import uuid

import pytest

pytestmark = pytest.mark.requires_db


@pytest.fixture
async def real_mongo_db():
    """连接真实测试库（与 tests/data/conftest.py 同实现）。"""
    import app.core.database as db_module
    from app.data.core.interface import DataInterface
    from app.data.storage.mongo.client import reset_client

    reset_client()
    await db_module.db_manager.init_mongodb()
    db_module.mongo_client = db_module.db_manager.mongo_client
    db_module.mongo_db = db_module.db_manager.mongo_db
    await DataInterface.get_instance().ensure_indexes()
    yield db_module.get_mongo_db()
    await db_module.db_manager.close_connections()
    db_module.mongo_client = None
    db_module.mongo_db = None
    reset_client()


async def test_build_retry_request_rebuilds_failed_task(real_mongo_db):
    from app.services.analysis.retry import RetryNotAllowedError, build_retry_request

    db = real_mongo_db
    task_id = f"test-retry-{uuid.uuid4().hex[:8]}"
    await db.analysis_tasks.insert_one(
        {
            "task_id": task_id,
            "user_id": "u-retry",
            "stock_code": "000001",
            "stock_symbol": "000001",
            "status": "failed",
            "parameters": {
                "market_type": "A股",
                "horizon": "mid",
                "workflow_slug": "default-4stage",
                "selected_nodes": ["market-analyst"],
            },
        }
    )
    try:
        request = await build_retry_request(task_id, {"id": "u-retry"})
        assert request.get_symbol() == "000001"
        assert request.workflow_slug == "default-4stage"
        assert request.parameters is not None
        assert request.parameters.horizon == "mid"
        assert request.parameters.selected_nodes == ["market-analyst"]

        # 非失败/取消状态不可重试
        await db.analysis_tasks.update_one({"task_id": task_id}, {"$set": {"status": "completed"}})
        with pytest.raises(RetryNotAllowedError):
            await build_retry_request(task_id, {"id": "u-retry"})

        # 越权用户看不到任务
        with pytest.raises(LookupError):
            await build_retry_request(task_id, {"id": "other-user"})
    finally:
        await db.analysis_tasks.delete_many({"task_id": task_id})
