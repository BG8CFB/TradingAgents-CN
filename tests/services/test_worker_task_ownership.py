"""分析 Worker 在真实 Redis/Mongo 下的任务所有权与终态投影验收。"""

import uuid

import pytest

from app.services.analysis import lifecycle
from app.services.queue import (
    READY_LIST,
    SET_COMPLETED,
    SET_FAILED,
    SET_PROCESSING,
    USER_PROCESSING_PREFIX,
    VISIBILITY_TIMEOUT_PREFIX,
)
from app.worker.analysis_worker import AnalysisWorker

pytestmark = pytest.mark.requires_db


async def _enqueue(env, **parameters):
    _, _, queue, state = env
    owner = str(uuid.uuid4())
    state["users"].add(owner)
    task_id = await queue.enqueue_task(owner, "000001", parameters)
    state["tasks"].add(task_id)
    return task_id, owner


def _worker(queue, name):
    worker = AnalysisWorker(worker_id=name)
    worker.queue_service = queue
    return worker


async def test_invalid_horizon_fails_persistently_and_releases_lease(queue_env):
    db, r, queue, _ = queue_env
    task_id, owner = await _enqueue(queue_env, horizon="fortnight")
    worker = _worker(queue, "worker-param-error")
    task_data = await queue.dequeue_task(worker.worker_id)
    assert task_data["id"] == task_id
    assert await r.sismember(SET_PROCESSING, task_id)

    await worker._process_task(task_data)

    doc = await db.analysis_tasks.find_one({"task_id": task_id})
    assert doc["status"] == "failed"
    assert doc["current_step"] == "failed"
    assert doc["last_error"] == "任务未能启动，请重新提交"
    assert doc["completed_at"] is not None and doc["updated_at"] is not None
    assert doc.get("run_id") is None and doc.get("started_at") is None
    assert (await queue.get_task(task_id))["status"] == "failed"
    assert await r.sismember(SET_FAILED, task_id)
    assert not await r.sismember(SET_PROCESSING, task_id)
    assert await r.exists(VISIBILITY_TIMEOUT_PREFIX + task_id) == 0
    assert not await r.sismember(USER_PROCESSING_PREFIX + owner, task_id)
    assert await r.scard(SET_PROCESSING) == 0
    assert await r.lrange(READY_LIST, 0, -1) == []
    assert not await queue.renew_lease(task_id, task_data["lease_id"])
    assert worker.current_task is None


async def test_cancelled_mongo_task_is_not_started_by_worker(queue_env):
    db, r, queue, _ = queue_env
    task_id, _ = await _enqueue(queue_env, horizon="short")
    worker = _worker(queue, "worker-cancel")
    task_data = await queue.dequeue_task(worker.worker_id)
    assert await queue.prepare_execution(task_data)
    assert await lifecycle.cancel(task_id)

    await worker._process_task(task_data)

    doc = await db.analysis_tasks.find_one({"task_id": task_id})
    assert doc["status"] == "cancelled"
    assert doc["current_step"] == "cancelled"
    assert doc["message"] == "任务已取消"
    assert doc["progress"] == 0
    assert doc.get("run_id") is None and doc.get("started_at") is None
    assert doc.get("result") is None
    assert (await queue.get_task(task_id))["status"] == "cancelled"
    assert not await r.sismember(SET_PROCESSING, task_id)
    assert not await r.sismember(USER_PROCESSING_PREFIX + task_data["user"], task_id)
    assert not await r.exists(VISIBILITY_TIMEOUT_PREFIX + task_id)
    assert not await r.sismember(SET_COMPLETED, task_id)
    assert not await r.sismember(SET_FAILED, task_id)
    assert worker.current_task is None


async def test_stale_lease_cannot_release_newer_delivery(queue_env):
    db, r, queue, _ = queue_env
    task_id, owner = await _enqueue(queue_env, horizon="short")
    stale_worker = _worker(queue, "worker-stale")
    stale = await queue.dequeue_task(stale_worker.worker_id)
    assert await queue.prepare_execution(stale)

    await r.hset(VISIBILITY_TIMEOUT_PREFIX + task_id, mapping={"timeout_at": "1"})
    await queue.cleanup_expired_tasks()
    fresh = await queue.dequeue_task("worker-fresh")
    assert fresh["id"] == task_id and fresh["lease_id"] != stale["lease_id"]
    assert await queue.prepare_execution(fresh)
    doc = await db.analysis_tasks.find_one({"task_id": task_id})
    assert doc["queue_lease_id"] == fresh["lease_id"]

    await stale_worker._process_task(stale)
    assert not await queue.ack_task(task_id, False, lease_id=stale["lease_id"])
    assert not await queue.ack_task(task_id, True, lease_id=stale["lease_id"])

    doc = await db.analysis_tasks.find_one({"task_id": task_id})
    projection = await queue.get_task(task_id)
    assert doc["status"] == "pending"
    assert doc["queue_lease_id"] == fresh["lease_id"]
    assert projection["status"] == "processing"
    assert projection["lease_id"] == fresh["lease_id"]
    assert await r.hget(VISIBILITY_TIMEOUT_PREFIX + task_id, "lease_id") == fresh["lease_id"]
    assert await r.sismember(SET_PROCESSING, task_id)
    assert await r.sismember(USER_PROCESSING_PREFIX + owner, task_id)
    assert not await r.sismember(SET_COMPLETED, task_id)
    assert not await r.sismember(SET_FAILED, task_id)
    assert await queue.renew_lease(task_id, fresh["lease_id"])
