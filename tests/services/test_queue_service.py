"""用真实 Redis 与 MongoDB 检查领取公平性、投递幂等和租约恢复。"""

import asyncio
import time
import uuid

import pytest

from app.services.analysis import lifecycle
from app.services.queue import READY_LIST, SET_PROCESSING, VISIBILITY_TIMEOUT_PREFIX

pytestmark = pytest.mark.requires_db


async def _enqueue(env, owner=None, **parameters):
    _, _, queue, state = env
    owner = owner or str(uuid.uuid4())
    state["users"].add(owner)
    tid = await queue.enqueue_task(owner, "000001", parameters)
    state["tasks"].add(tid)
    return tid


async def test_success_returns_task_id(queue_env):
    tid = await _enqueue(queue_env, model="qwen")
    assert isinstance(tid, str) and tid
    assert uuid.UUID(tid).version == 4


async def test_saves_task_to_redis(queue_env):
    db, r, queue, _ = queue_env
    owner = str(uuid.uuid4())
    tid = await _enqueue(queue_env, owner, workflow_slug="default-4stage")
    task = await queue.get_task(tid)
    assert task["id"] == tid and task["user"] == owner
    assert task["parameters"]["workflow_slug"] == "default-4stage"
    assert (await db.analysis_tasks.find_one({"task_id": tid}))["status"] == "pending"
    ids = await asyncio.gather(*(queue.enqueue_task(owner, "000001", {}, task_id=tid) for _ in range(3)))
    assert ids == [tid] * 3
    assert await r.lrange(READY_LIST, 0, -1) == [tid]
    with pytest.raises(ValueError, match="归属不一致"):
        await queue.enqueue_task("other", "000001", {}, task_id=tid)


async def test_returns_none_for_empty_queue(queue_env):
    assert await queue_env[2].dequeue_task("idle") is None


async def test_other_users_can_run_but_never_exceed_global_limit(queue_env):
    _, r, queue, _ = queue_env
    queue.user_concurrent_limit = 1
    queue.global_concurrent_limit = 2
    first_owner = str(uuid.uuid4())
    first = await _enqueue(queue_env, first_owner)
    waiting = await _enqueue(queue_env, first_owner)
    other = await _enqueue(queue_env)
    extra = await _enqueue(queue_env)
    claimed = await asyncio.gather(*(queue.dequeue_task(str(i)) for i in range(5)))
    assert {row["id"] for row in claimed if row} == {first, other}
    assert await r.scard(SET_PROCESSING) == 2
    assert set(await r.lrange(READY_LIST, 0, -1)) == {waiting, extra}
    assert await queue.cancel_task(first)
    assert await queue.cancel_task(other)
    next_tasks = [await queue.dequeue_task(str(i)) for i in range(2)]
    assert {t["id"] for t in next_tasks} == {waiting, extra}


async def test_expired_lease_cannot_renew_or_ack_next_delivery(queue_env):
    db, r, queue, _ = queue_env
    tid = await _enqueue(queue_env)
    first = await queue.dequeue_task("same-worker")
    lease = first["lease_id"]
    assert await queue.prepare_execution(first)
    key = VISIBILITY_TIMEOUT_PREFIX + tid
    assert await r.ttl(key) == -1
    assert await queue.renew_lease(tid, lease)
    await r.hset(key, mapping={"timeout_at": str(int(time.time()) - 1)})
    assert not await queue.renew_lease(tid, lease)
    await queue.cleanup_expired_tasks()
    second = await queue.dequeue_task("same-worker")
    assert second["id"] == tid and second["lease_id"] != lease
    assert await queue.prepare_execution(second)
    assert not await lifecycle.claim(tid, lease)
    assert not await queue.ack_task(tid, True, lease_id=lease)
    assert not await queue.ack_task(tid, False)
    assert await r.sismember(SET_PROCESSING, tid)
    assert (await db.analysis_tasks.find_one({"task_id": tid}))["status"] == "pending"
    assert await lifecycle.claim(tid, second["lease_id"])
    assert await queue.cancel_task(tid)


async def test_disappeared_visibility_key_recovers_legacy_delivery(queue_env):
    _, r, queue, _ = queue_env
    tid = await _enqueue(queue_env)
    await queue.dequeue_task("old")
    await r.delete(VISIBILITY_TIMEOUT_PREFIX + tid)
    await queue.cleanup_expired_tasks()
    assert (await queue.get_task(tid))["status"] == "queued"
    assert await r.lrange(READY_LIST, 0, -1) == [tid]


async def test_expired_started_task_is_not_run_twice(queue_env):
    db, r, queue, _ = queue_env
    tid = await _enqueue(queue_env)
    task = await queue.dequeue_task("lost")
    assert await queue.prepare_execution(task)
    assert await lifecycle.claim(tid, task["lease_id"])
    await r.hset(VISIBILITY_TIMEOUT_PREFIX + tid, mapping={"timeout_at": "1"})
    await queue.cleanup_expired_tasks()
    assert (await queue.get_task(tid))["status"] == "failed"
    assert (await db.analysis_tasks.find_one({"task_id": tid}))["status"] == "failed"
    assert not await r.sismember(SET_PROCESSING, tid)
    assert await queue.dequeue_task("next") is None
