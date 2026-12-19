"""批量提交清单与详情查询（真实 MongoDB / Redis I/O，无 mock）。"""

import uuid

import pytest
import pytest_asyncio
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from app.models.analysis import AnalysisParameters, BatchAnalysisRequest
from app.services.queue import BATCH_PREFIX, BATCH_TASKS_PREFIX, TASK_PREFIX


pytestmark = [pytest.mark.requires_db]


@pytest_asyncio.fixture
async def real_services(real_app_redis, mongodb_available):
    """连接真实测试库与真实 Redis（复用 conftest 的 real_app_redis 生命周期）。"""
    import app.core.database as db_module
    from app.data.storage.mongo.client import reset_client

    reset_client()
    await db_module.db_manager.init_mongodb()
    db_module.mongo_client = db_module.db_manager.mongo_client
    db_module.mongo_db = db_module.db_manager.mongo_db
    reset_client()
    try:
        yield db_module.get_mongo_db(), real_app_redis
    finally:
        try:
            if db_module.db_manager.mongo_client is not None:
                db_module.db_manager.mongo_client.close()
        finally:
            db_module.db_manager.mongo_client = None
            db_module.db_manager.mongo_db = None
            db_module.mongo_client = None
            db_module.mongo_db = None
            reset_client()


def _batch_request(symbols, title="测试批次"):
    return BatchAnalysisRequest(
        title=title,
        description="批量清单回归",
        symbols=symbols,
        workflow_slug="default-4stage",
        parameters=AnalysisParameters(horizon="mid"),
    )


async def _cleanup(db, redis, service, batch_ids, task_ids, redis_batch_ids=()):
    if task_ids:
        await db.analysis_tasks.delete_many({"task_id": {"$in": list(task_ids)}})
        for task_id in task_ids:
            try:
                await service.memory_manager.remove_task(task_id)
            except Exception:
                pass
    if batch_ids:
        await db.analysis_batches.delete_many({"_id": {"$in": list(batch_ids)}})
    for batch_id in redis_batch_ids:
        await redis.delete(BATCH_PREFIX + batch_id, BATCH_TASKS_PREFIX + batch_id)


async def test_direct_batch_persists_ordered_manifest_and_get_returns_it(real_services):
    db, redis = real_services
    from app.routers.analysis import get_batch
    from app.services.analysis import get_analysis_service

    service = get_analysis_service()
    user_id = f"test-batch-owner-{uuid.uuid4().hex}"
    other_user_id = f"test-batch-other-{uuid.uuid4().hex}"
    symbols = ["000001", "600000", "300750"]
    batch_ids = []
    task_ids = []
    try:
        created = await service.create_direct_batch(user_id, _batch_request(symbols))
        batch_id = created["batch_id"]
        batch_ids.append(batch_id)
        task_ids = created["task_ids"]

        assert len(task_ids) == len(symbols)
        assert [m["symbol"] for m in created["mapping"]] == symbols

        # 清单落库字段与顺序
        manifest_doc = await db.analysis_batches.find_one({"_id": batch_id})
        assert manifest_doc is not None
        assert manifest_doc["batch_id"] == batch_id
        assert manifest_doc["user_id"] == user_id
        assert manifest_doc["title"] == "测试批次"
        assert manifest_doc["description"] == "批量清单回归"
        assert manifest_doc["task_ids"] == task_ids

        # 子任务在启动前已持久化 batch_id，且保持原顺序
        docs = []
        for task_id in task_ids:
            doc = await db.analysis_tasks.find_one({"task_id": task_id})
            assert doc is not None
            docs.append(doc)
            assert doc["batch_id"] == batch_id
            assert doc["user_id"] == user_id
            assert doc["status"] == "pending"
            assert doc["parameters"]["workflow_slug"] == "default-4stage"
            assert doc["parameters"]["horizon"] == "mid"
        assert [d["stock_code"] for d in docs] == symbols

        # 直提路径不向旧队列投递
        assert await redis.exists(BATCH_PREFIX + batch_id) == 0
        assert await redis.exists(BATCH_TASKS_PREFIX + batch_id) == 0
        for task_id in task_ids:
            assert await redis.exists(TASK_PREFIX + task_id) == 0


        first = await get_batch(batch_id, {"id": user_id})
        assert first["id"] == batch_id
        assert first["user"] == user_id
        assert first["submitted"] == len(symbols)
        assert first["tasks"] == task_ids
        assert isinstance(first["created_at"], int)
        assert first["status"]
        assert first["title"] == "测试批次"
        assert first["description"] == "批量清单回归"

        # 刷新/重查保持同一份有序清单
        second = await get_batch(batch_id, {"id": user_id})
        assert second == first

        for probe_user in (other_user_id, "unknown-user"):
            with pytest.raises(HTTPException) as exc_info:
                await get_batch(batch_id, {"id": probe_user})
            assert exc_info.value.status_code == 404

        with pytest.raises(HTTPException) as exc_info:
            await get_batch(f"missing-{uuid.uuid4().hex}", {"id": user_id})
        assert exc_info.value.status_code == 404
    finally:
        await _cleanup(db, redis, service, batch_ids, task_ids)


async def test_get_batch_falls_back_to_legacy_redis_record(real_services):
    db, redis = real_services
    from app.routers.analysis import get_batch
    from app.services.analysis import get_analysis_service

    service = get_analysis_service()
    batch_id = f"redis-batch-{uuid.uuid4().hex}"
    user_id = f"test-batch-redis-{uuid.uuid4().hex}"
    legacy_tasks = [f"legacy-{uuid.uuid4().hex}", f"legacy-{uuid.uuid4().hex}"]

    try:
        await redis.hset(
            BATCH_PREFIX + batch_id,
            mapping={
                "id": batch_id,
                "user": user_id,
                "status": "queued",
                "submitted": str(len(legacy_tasks)),
                "created_at": "1700000000",
            },
        )
        await redis.sadd(BATCH_TASKS_PREFIX + batch_id, *legacy_tasks)

        result = await get_batch(batch_id, {"id": user_id})
        assert result["id"] == batch_id
        assert result["user"] == user_id
        assert result["submitted"] == len(legacy_tasks)
        assert result["created_at"] == 1700000000
        assert set(result["tasks"]) == set(legacy_tasks)

        with pytest.raises(HTTPException) as exc_info:
            await get_batch(batch_id, {"id": f"other-{uuid.uuid4().hex}"})
        assert exc_info.value.status_code == 404

        with pytest.raises(HTTPException) as exc_info:
            await get_batch(f"missing-{uuid.uuid4().hex}", {"id": user_id})
        assert exc_info.value.status_code == 404
    finally:
        await _cleanup(db, redis, service, [], [], redis_batch_ids=[batch_id])


async def test_manifest_persist_failure_marks_created_tasks_failed(real_services):
    db, redis = real_services
    from app.services.analysis import get_analysis_service

    service = get_analysis_service()
    user_id = f"test-batch-fail-{uuid.uuid4().hex}"
    batch_id = f"dup-batch-{uuid.uuid4().hex}"
    task_ids = []
    try:
        await db.analysis_batches.insert_one(
            {
                "_id": batch_id,
                "batch_id": batch_id,
                "user_id": user_id,
                "title": "已存在的清单",
                "description": None,
                "created_at": None,
                "task_ids": [],
            }
        )
        with pytest.raises(DuplicateKeyError):
            await service.create_direct_batch(
                user_id, _batch_request(["000001", "600000"]), batch_id=batch_id
            )

        created_docs = await db.analysis_tasks.find({"batch_id": batch_id}).to_list(length=10)
        assert len(created_docs) == 2
        task_ids = [d["task_id"] for d in created_docs]
        for doc in created_docs:
            assert doc["status"] == "failed"
            assert doc["last_error"].startswith("批量提交中断:")
            memory_task = await service.memory_manager.get_task_dict(doc["task_id"])
            assert memory_task is not None
            assert memory_task["status"] == "failed"
    finally:
        await _cleanup(db, redis, service, [batch_id], task_ids)


async def test_invalid_batch_request_creates_no_tasks_or_manifest(real_services):
    db, redis = real_services
    from app.services.analysis import get_analysis_service

    service = get_analysis_service()
    user_id = f"test-batch-invalid-{uuid.uuid4().hex}"
    batch_id = f"invalid-batch-{uuid.uuid4().hex}"
    try:
        request = BatchAnalysisRequest(title="空列表")
        with pytest.raises(ValueError):
            await service.create_direct_batch(user_id, request, batch_id=batch_id)
        assert await db.analysis_batches.find_one({"_id": batch_id}) is None
        assert await db.analysis_tasks.count_documents({"batch_id": batch_id}) == 0
    finally:
        await _cleanup(db, redis, service, [batch_id], [])
