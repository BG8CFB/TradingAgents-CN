"""队列任务取消与状态单调迁移（真实 MongoDB + 真实 Redis，无 mock/替身）。"""

import time
import uuid

import pytest

from app.core.config import settings
from app.services.analysis import lifecycle
from app.services.queue import (
    READY_LIST,
    SET_COMPLETED,
    SET_DEAD_LETTER,
    SET_FAILED,
    SET_PROCESSING,
    TASK_PREFIX,
    USER_PROCESSING_PREFIX,
    VISIBILITY_TIMEOUT_PREFIX,
)
from app.utils.timezone import now_utc

pytestmark = [pytest.mark.requires_db]

_TERMINAL_STATUSES = ("cancelled", "completed", "failed", "dead_letter")


def _new_task(state, task_id=None):
    resolved = task_id or str(uuid.uuid4())
    state["tasks"].add(resolved)
    return resolved


def _new_user(state):
    user_id = f"qtest-user-{uuid.uuid4()}"
    state["users"].add(user_id)
    return user_id


async def _insert_mongo_task(db, state, status="pending", task_id=None, **fields):
    resolved = _new_task(state, task_id)
    doc = {
        "task_id": resolved,
        "symbol": "000001",
        "status": status,
        "progress": 0,
        "created_at": now_utc(),
        "updated_at": now_utc(),
    }
    doc.update(fields)
    await db.analysis_tasks.insert_one(doc)
    return resolved


async def _seed_redis_task(
    r,
    state,
    *,
    task_id=None,
    user_id=None,
    status="queued",
    worker_id=None,
    retry_count=None,
    in_ready=False,
    processing_membership=False,
    visibility_timeout_at=None,
):
    resolved = _new_task(state, task_id)
    uid = user_id or _new_user(state)
    now = int(time.time())
    mapping = {
        "id": resolved,
        "user": uid,
        "symbol": "000001",
        "status": status,
        "created_at": str(now),
        "params": "{}",
        "enqueued_at": str(now),
    }
    if worker_id is not None:
        mapping["worker_id"] = worker_id
    if retry_count is not None:
        mapping["retry_count"] = str(retry_count)
    await r.hset(TASK_PREFIX + resolved, mapping=mapping)
    if in_ready:
        await r.lpush(READY_LIST, resolved)
    if processing_membership:
        await r.sadd(USER_PROCESSING_PREFIX + uid, resolved)
        await r.sadd(SET_PROCESSING, resolved)
    if visibility_timeout_at is not None:
        await r.hset(
            VISIBILITY_TIMEOUT_PREFIX + resolved,
            mapping={
                "task_id": resolved,
                "worker_id": worker_id or "",
                "timeout_at": str(int(visibility_timeout_at)),
            },
        )
        await r.expire(VISIBILITY_TIMEOUT_PREFIX + resolved, 300)
    return resolved, uid


async def _ready_contains(r, task_id):
    return task_id in await r.lrange(READY_LIST, 0, -1)


async def _assert_membership_cleaned(r, task_id, user_id):
    assert await r.sismember(SET_PROCESSING, task_id) == 0
    assert await r.sismember(USER_PROCESSING_PREFIX + user_id, task_id) == 0
    assert await r.exists(VISIBILITY_TIMEOUT_PREFIX + task_id) == 0


async def _assert_processing_projection_cleaned(r, task_id, user_id):
    await _assert_membership_cleaned(r, task_id, user_id)
    assert not await _ready_contains(r, task_id)


async def test_cancel_queued_task_uses_lifecycle_and_cleans_queue(queue_env):
    db, r, service, state = queue_env
    user_id = _new_user(state)
    task_id = await _insert_mongo_task(db, state, user_id=user_id)

    returned = await service.enqueue_task(user_id, "000001", {"model": "qwen"}, task_id=task_id)
    assert returned == task_id
    assert (await service.get_task(task_id))["status"] == "queued"
    assert await _ready_contains(r, task_id)

    assert await service.cancel_task(task_id) is True

    doc = await db.analysis_tasks.find_one({"task_id": task_id})
    assert doc["status"] == "cancelled"
    assert doc["current_step"] == "cancelled"
    assert isinstance(doc["cancel_requested_at"], int)
    assert doc["completed_at"] is not None

    task = await service.get_task(task_id)
    assert task["status"] == "cancelled"
    assert task["cancelled_at"]
    await _assert_processing_projection_cleaned(r, task_id, user_id)
    assert await service.dequeue_task("worker-after-cancel") is None


async def test_dequeued_task_cancel_then_late_ack_cannot_resurrect(queue_env):
    db, r, service, state = queue_env
    user_id = _new_user(state)
    task_id = await _insert_mongo_task(db, state, user_id=user_id)
    await service.enqueue_task(user_id, "000001", {}, task_id=task_id)

    task_data = await service.dequeue_task("worker-1")
    assert task_data is not None
    assert task_data["id"] == task_id
    assert task_data["status"] == "processing"
    assert await service.prepare_execution(task_data)
    assert await lifecycle.claim(task_id, task_data["lease_id"]) is True
    assert await r.sismember(SET_PROCESSING, task_id) == 1
    assert await r.sismember(USER_PROCESSING_PREFIX + user_id, task_id) == 1
    assert await r.exists(VISIBILITY_TIMEOUT_PREFIX + task_id) == 1

    assert await service.cancel_task(task_id) is True
    await _assert_processing_projection_cleaned(r, task_id, user_id)
    assert (await service.get_task(task_id))["status"] == "cancelled"

    assert await service.ack_task(task_id, success=True, lease_id=task_data["lease_id"]) is False
    task = await service.get_task(task_id)
    assert task["status"] == "cancelled"
    assert await r.sismember(SET_COMPLETED, task_id) == 0
    assert await r.sismember(SET_FAILED, task_id) == 0
    doc = await db.analysis_tasks.find_one({"task_id": task_id})
    assert doc["status"] == "cancelled"


async def test_expired_processing_requeues_and_terminal_states_do_not_resurrect(queue_env):
    db, r, service, state = queue_env
    expired_at = int(time.time()) - 10

    user_id = _new_user(state)
    task_id = await _insert_mongo_task(db, state, user_id=user_id)
    await service.enqueue_task(user_id, "000001", {}, task_id=task_id)
    first = await service.dequeue_task("worker-exp")
    assert first is not None and first["id"] == task_id
    await r.hset(
        VISIBILITY_TIMEOUT_PREFIX + task_id,
        mapping={
            "task_id": task_id,
            "worker_id": "worker-exp",
            "timeout_at": str(expired_at),
        },
    )
    await r.expire(VISIBILITY_TIMEOUT_PREFIX + task_id, 300)

    await service.cleanup_expired_tasks()

    requeued = await service.get_task(task_id)
    assert requeued["status"] == "queued"
    assert requeued["worker_id"] == ""
    assert requeued["retry_count"] == "1"
    assert requeued["requeued_at"]
    await _assert_membership_cleaned(r, task_id, user_id)
    assert await _ready_contains(r, task_id)

    second = await service.dequeue_task("worker-2")
    assert second is not None and second["id"] == task_id
    assert (await service.get_task(task_id))["status"] == "processing"

    max_retries = int(getattr(settings, "QUEUE_MAX_RETRIES", 3))
    dead_id, dead_user = await _seed_redis_task(
        r,
        state,
        status="processing",
        worker_id="worker-max",
        retry_count=max_retries,
        processing_membership=True,
        visibility_timeout_at=expired_at,
    )
    await service._handle_expired_task(dead_id)
    dead_task = await service.get_task(dead_id)
    assert dead_task["status"] == "dead_letter"
    assert await r.sismember(SET_DEAD_LETTER, dead_id) == 1
    await _assert_processing_projection_cleaned(r, dead_id, dead_user)

    for terminal in _TERMINAL_STATUSES:
        terminal_id, terminal_user = await _seed_redis_task(
            r,
            state,
            status=terminal,
            worker_id="worker-old",
            in_ready=True,
            processing_membership=True,
            visibility_timeout_at=expired_at,
        )
        await service._handle_expired_task(terminal_id)
        assert (await service.get_task(terminal_id))["status"] == terminal
        await _assert_processing_projection_cleaned(r, terminal_id, terminal_user)


async def test_cancel_rejected_during_saving_and_for_mongo_terminal(queue_env):
    db, r, service, state = queue_env
    saving_id, _ = await _seed_redis_task(r, state, in_ready=True)
    await _insert_mongo_task(
        db, state, task_id=saving_id, status="processing", current_step="saving", run_id="run-saving", progress=95
    )

    assert await service.cancel_task(saving_id) is False
    saving_doc = await db.analysis_tasks.find_one({"task_id": saving_id})
    assert saving_doc["status"] == "processing"
    assert saving_doc["current_step"] == "saving"
    assert saving_doc["run_id"] == "run-saving"
    assert (await service.get_task(saving_id))["status"] == "queued"
    assert await _ready_contains(r, saving_id)

    completed_id, completed_user = await _seed_redis_task(r, state, in_ready=True)
    await _insert_mongo_task(
        db,
        state,
        task_id=completed_id,
        user_id=completed_user,
        status="completed",
        current_step="completed",
        progress=100,
    )
    with pytest.raises(ValueError, match="不能重复投递"):
        await service.enqueue_task(completed_user, "000001", {}, task_id=completed_id)

    assert await service.cancel_task(completed_id) is False
    completed_doc = await db.analysis_tasks.find_one({"task_id": completed_id})
    assert completed_doc["status"] == "completed"
    completed_task = await service.get_task(completed_id)
    assert completed_task["status"] == "queued"
    assert "cancelled_at" not in completed_task


async def test_double_cancel_and_missing_task_does_not_create_keys(queue_env):
    db, r, service, state = queue_env
    user_id = _new_user(state)
    task_id = await _insert_mongo_task(db, state, user_id=user_id)
    await service.enqueue_task(user_id, "000001", {}, task_id=task_id)

    assert await service.cancel_task(task_id) is True
    first_doc = await db.analysis_tasks.find_one({"task_id": task_id})
    assert await service.cancel_task(task_id) is False
    second_doc = await db.analysis_tasks.find_one({"task_id": task_id})
    assert second_doc["status"] == "cancelled"
    assert second_doc["cancel_requested_at"] == first_doc["cancel_requested_at"]
    assert (await service.get_task(task_id))["status"] == "cancelled"

    missing_id = _new_task(state)
    assert await service.cancel_task(missing_id) is False
    assert await r.exists(TASK_PREFIX + missing_id) == 0
    assert await r.exists(VISIBILITY_TIMEOUT_PREFIX + missing_id) == 0
    assert not await _ready_contains(r, missing_id)
    assert await r.sismember(SET_PROCESSING, missing_id) == 0
    assert await db.analysis_tasks.count_documents({"task_id": missing_id}) == 0


async def test_redis_only_legacy_cancel_is_atomic_and_active_only(queue_env):
    db, r, service, state = queue_env

    queued_id, queued_user = await _seed_redis_task(r, state, status="queued", in_ready=True)
    assert await db.analysis_tasks.count_documents({"task_id": queued_id}) == 0
    assert await service.cancel_task(queued_id) is True
    queued_task = await service.get_task(queued_id)
    assert queued_task["status"] == "cancelled"
    assert queued_task["cancelled_at"]
    await _assert_processing_projection_cleaned(r, queued_id, queued_user)

    await r.sadd(USER_PROCESSING_PREFIX + queued_user, queued_id)
    await r.sadd(SET_PROCESSING, queued_id)
    await r.lpush(READY_LIST, queued_id)
    await r.hset(
        VISIBILITY_TIMEOUT_PREFIX + queued_id,
        mapping={"task_id": queued_id, "worker_id": "stale", "timeout_at": str(int(time.time()) + 60)},
    )
    assert await service.cancel_task(queued_id) is False
    assert (await service.get_task(queued_id))["status"] == "cancelled"
    await _assert_processing_projection_cleaned(r, queued_id, queued_user)

    processing_id, processing_user = await _seed_redis_task(
        r,
        state,
        status="processing",
        worker_id="worker-legacy",
        processing_membership=True,
        visibility_timeout_at=int(time.time()) + 60,
    )
    assert await service.cancel_task(processing_id) is True
    assert (await service.get_task(processing_id))["status"] == "cancelled"
    await _assert_processing_projection_cleaned(r, processing_id, processing_user)

    completed_id, completed_user = await _seed_redis_task(
        r,
        state,
        status="completed",
        in_ready=True,
        processing_membership=True,
        visibility_timeout_at=int(time.time()) + 60,
    )
    assert await service.cancel_task(completed_id) is False
    assert (await service.get_task(completed_id))["status"] == "completed"
    await _assert_processing_projection_cleaned(r, completed_id, completed_user)


async def test_dequeue_and_ack_ignore_terminal_tasks(queue_env):
    db, r, service, state = queue_env

    cancelled_id, cancelled_user = await _seed_redis_task(
        r,
        state,
        status="cancelled",
        worker_id="worker-old",
        in_ready=True,
        processing_membership=True,
        visibility_timeout_at=int(time.time()) + 60,
    )
    active_id, active_user = await _seed_redis_task(r, state, status="queued")
    await r.lpush(READY_LIST, active_id)

    claimed = await service.dequeue_task("worker-claim")
    assert claimed is not None and claimed["id"] == active_id
    assert (await service.get_task(active_id))["status"] == "processing"
    assert (await service.get_task(cancelled_id))["status"] == "cancelled"
    await _assert_processing_projection_cleaned(r, cancelled_id, cancelled_user)

    assert await service.ack_task(cancelled_id, success=True) is False
    assert (await service.get_task(cancelled_id))["status"] == "cancelled"
    assert await r.sismember(SET_COMPLETED, cancelled_id) == 0
    assert await r.sismember(SET_FAILED, cancelled_id) == 0

    assert await service.ack_task(active_id, success=True, lease_id=claimed["lease_id"]) is True
    active_task = await service.get_task(active_id)
    assert active_task["status"] == "completed"
    assert await r.sismember(SET_COMPLETED, active_id) == 1
    await _assert_processing_projection_cleaned(r, active_id, active_user)
    assert await service.ack_task(active_id, success=True, lease_id=claimed["lease_id"]) is False
    assert (await service.get_task(active_id))["status"] == "completed"

    await r.lpush(READY_LIST, cancelled_id)
    assert await service.dequeue_task("worker-claim-2") is None
    assert (await service.get_task(cancelled_id))["status"] == "cancelled"
    assert not await _ready_contains(r, cancelled_id)


async def test_enqueue_explicit_id_backfills_without_overwrite_and_ignores_params(queue_env):
    db, r, service, state = queue_env
    user_id = _new_user(state)
    existing_id = await _insert_mongo_task(db, state, user_id=user_id, custom_marker="keep-me")
    ignored_id = _new_task(state)

    returned = await service.enqueue_task(
        user_id,
        "000001",
        {"task_id": ignored_id, "model": "qwen"},
        task_id=existing_id,
    )
    assert returned == existing_id
    existing_doc = await db.analysis_tasks.find_one({"task_id": existing_id})
    assert existing_doc["custom_marker"] == "keep-me"
    assert existing_doc["status"] == "pending"
    assert await r.exists(TASK_PREFIX + ignored_id) == 0
    existing_task = await service.get_task(existing_id)
    assert existing_task["id"] == existing_id
    assert existing_task["status"] == "queued"

    default_user = _new_user(state)
    assert await r.exists(TASK_PREFIX + existing_id) == 1
    generated_id = await service.enqueue_task(default_user, "000002", {"task_id": ignored_id, "model": "qwen"})
    state["tasks"].add(generated_id)
    assert generated_id != ignored_id
    assert await r.exists(TASK_PREFIX + ignored_id) == 0
    assert await db.analysis_tasks.count_documents({"task_id": ignored_id}) == 0
    backfilled = await db.analysis_tasks.find_one({"task_id": generated_id})
    assert backfilled["status"] == "pending"
    assert backfilled["symbol"] == "000002"
    assert await r.exists(TASK_PREFIX + generated_id) == 1
    assert (await service.get_task(existing_id))["user"] == user_id

    claimed = await service.dequeue_task("worker-normal")
    assert claimed is not None and claimed["id"] == existing_id
    assert await service.prepare_execution(claimed)
    lease = claimed["lease_id"]
    assert await lifecycle.claim(existing_id, lease)
    assert await lifecycle.begin_save(existing_id, lease)
    assert await lifecycle.finish(existing_id, lease, success=True)
    assert await service.ack_task(existing_id, success=True, lease_id=lease) is True
    assert (await service.get_task(existing_id))["status"] == "completed"
    assert await r.sismember(SET_COMPLETED, existing_id) == 1
    await _assert_processing_projection_cleaned(r, existing_id, user_id)
