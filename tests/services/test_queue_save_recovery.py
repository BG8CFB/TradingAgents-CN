"""真实 Redis/Mongo 验证保存中丢失心跳后的报告引用恢复与终态收尾。"""

from datetime import timedelta
import uuid

import pytest
import pytest_asyncio

from app.services.analysis import lifecycle
from app.services.queue import (
    SET_COMPLETED,
    SET_FAILED,
    SET_PROCESSING,
    USER_PROCESSING_PREFIX,
    VISIBILITY_TIMEOUT_PREFIX,
)
from app.utils.timezone import now_utc

pytestmark = pytest.mark.requires_db


@pytest_asyncio.fixture
async def report_ids(queue_env):
    db, ids = queue_env[0], []
    try:
        yield ids
    finally:
        if ids:
            await db.analysis_reports.delete_many({"_id": {"$in": ids}})


async def _enqueue(env, owner=None, **parameters):
    _, _, queue, state = env
    owner = owner or f"recover-{uuid.uuid4()}"
    state["users"].add(owner)
    tid = await queue.enqueue_task(owner, "000001", parameters)
    state["tasks"].add(tid)
    return tid, owner


async def _start_saving(env, owner=None):
    _, _, queue, _ = env
    tid, owner = await _enqueue(env, owner)
    task = await queue.dequeue_task("worker-recover")
    assert task and task["id"] == tid
    assert await queue.prepare_execution(task)
    assert await lifecycle.claim(tid, task["lease_id"])
    assert await lifecycle.begin_save(tid, task["lease_id"])
    return tid, owner, task["lease_id"]


def _report(tid, owner, analysis_id, status="completed"):
    return {
        "task_id": tid,
        "user_id": owner,
        "status": status,
        "analysis_id": analysis_id,
        "summary": "摘要",
        "reports": {"market_report": "原始市场报告"},
        "state": {"kept": True},
        "created_at": now_utc(),
        "updated_at": now_utc(),
    }


async def _insert_report(db, ids, doc):
    ids.append((await db.analysis_reports.insert_one(doc)).inserted_id)
    return ids[-1]


async def _expire_and_cleanup(env, tid):
    _, r, queue, _ = env
    await r.hset(VISIBILITY_TIMEOUT_PREFIX + tid, mapping={"timeout_at": "1"})
    await queue.cleanup_expired_tasks()


async def _age_two_days(db, tid):
    aged = now_utc() - timedelta(days=2)
    await db.analysis_tasks.update_one({"task_id": tid}, {"$set": {"updated_at": aged}})


async def _assert_released(r, queue, tid, owner, outcome):
    assert (await queue.get_task(tid))["status"] == outcome
    assert await r.sismember(SET_PROCESSING, tid) == 0 and await r.exists(VISIBILITY_TIMEOUT_PREFIX + tid) == 0
    assert await r.sismember(USER_PROCESSING_PREFIX + owner, tid) == 0
    assert (await queue.stats())["processing"] == 0


async def test_waiting_then_link_reference_keeps_report_and_releases_slots(queue_env, report_ids):
    db, r, queue, _ = queue_env
    queue.user_concurrent_limit = queue.global_concurrent_limit = 1
    tid, owner, _lease = await _start_saving(queue_env)
    report = _report(tid, owner, f"ana-{tid}")
    report_id = await _insert_report(db, report_ids, report)
    await _expire_and_cleanup(queue_env, tid)
    waiting = await db.analysis_tasks.find_one({"task_id": tid})
    assert waiting["status"] == "processing" and waiting["current_step"] == "saving"
    assert await r.sismember(SET_PROCESSING, tid) == 1
    await _age_two_days(db, tid)
    await _expire_and_cleanup(queue_env, tid)
    doc = await db.analysis_tasks.find_one({"task_id": tid})
    assert doc["status"] == "completed" and doc["current_step"] == "completed"
    result, stored = doc["result"], await db.analysis_reports.find_one({"task_id": tid})
    assert result["analysis_id"] == report["analysis_id"] and result["_id"] == report_id
    assert "reports" not in result and "state" not in result
    assert stored["reports"] == report["reports"] and stored["state"] == {"kept": True}
    assert await db.analysis_reports.count_documents({"task_id": tid}) == 1
    assert await r.sismember(SET_COMPLETED, tid) == 1
    assert not await r.sismember(SET_FAILED, tid)
    await _assert_released(r, queue, tid, owner, "completed")
    next_tid, _ = await _enqueue(queue_env, owner)
    assert (await queue.dequeue_task("worker-next"))["id"] == next_tid


async def test_missing_foreign_or_unfinished_report_fails_without_overwrite(queue_env, report_ids):
    db, r, queue, _ = queue_env
    cases = [
        ("missing", None),
        ("foreign", lambda tid, owner: _report(tid, "another-user", f"ana-{tid}")),
        ("unfinished", lambda tid, owner: _report(tid, owner, f"ana-{tid}", status="processing")),
    ]
    for kind, make_report in cases:
        tid, owner, _ = await _start_saving(queue_env)
        if make_report:
            await _insert_report(db, report_ids, make_report(tid, owner))
        await _age_two_days(db, tid)
        await _expire_and_cleanup(queue_env, tid)
        doc = await db.analysis_tasks.find_one({"task_id": tid})
        assert doc["status"] == "failed" and doc["last_error"] == "分析报告保存失败", kind
        assert doc["current_step"] == "failed" and "result" not in doc
        assert await r.sismember(SET_FAILED, tid) == 1
        await _assert_released(r, queue, tid, owner, "failed")
        await queue.cleanup_expired_tasks()
        assert await db.analysis_tasks.find_one({"task_id": tid}) == doc


async def test_existing_analysis_reference_finishes_and_old_calls_cannot_resurrect(queue_env):
    db, r, queue, _ = queue_env
    tid, owner, lease = await _start_saving(queue_env)
    reference = {"analysis_id": f"ana-{tid}", "summary": "已有引用"}
    await db.analysis_tasks.update_one({"task_id": tid}, {"$set": {"result": reference}})
    await _expire_and_cleanup(queue_env, tid)
    doc = await db.analysis_tasks.find_one({"task_id": tid})
    assert doc["status"] == "completed" and doc["result"] == reference
    await _assert_released(r, queue, tid, owner, "completed")
    assert not await lifecycle.begin_save(tid, lease)
    assert not await lifecycle.finish(tid, lease, success=False)
    assert not await queue.ack_task(tid, True, lease_id=lease)
    assert not await queue.renew_lease(tid, lease)
    await queue.cleanup_expired_tasks()
    assert await db.analysis_tasks.find_one({"task_id": tid}) == doc
    assert await r.sismember(SET_COMPLETED, tid) and not await r.sismember(SET_FAILED, tid)
