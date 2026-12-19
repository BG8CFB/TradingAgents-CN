"""分析任务生命周期原子更新（真实 MongoDB 并发，无 mock/替身）。"""

import asyncio
import time
import uuid

import pytest
import pytest_asyncio

from app.services.analysis import lifecycle
from app.services.queue import VISIBILITY_TIMEOUT_PREFIX
from app.utils.timezone import now_utc

pytestmark = [pytest.mark.requires_db]

_SAFE_FAILURE_MESSAGE = "任务执行失败"
_SAFE_FAILURE_DETAIL = "分析任务执行失败，请稍后重试"


@pytest_asyncio.fixture
async def tasks_db(mongodb_available):
    """连接真实测试库，结束后关闭连接。"""
    import app.core.database as db_module
    from app.data.storage.mongo.client import reset_client

    reset_client()
    await db_module.db_manager.init_mongodb()
    db_module.mongo_client = db_module.db_manager.mongo_client
    db_module.mongo_db = db_module.db_manager.mongo_db
    reset_client()
    try:
        yield db_module.get_mongo_db()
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


async def _insert_task(db, status="pending", **fields):
    task_id = str(uuid.uuid4())
    doc = {"task_id": task_id, "status": status, "progress": 0, "created_at": now_utc()}
    doc.update(fields)
    await db.analysis_tasks.insert_one(doc)
    return task_id


async def _cleanup(db, task_ids):
    if task_ids:
        await db.analysis_tasks.delete_many({"task_id": {"$in": list(task_ids)}})


async def test_concurrent_claim_only_one_executor_wins(tasks_db):
    task_id = await _insert_task(tasks_db)
    try:
        wins = await asyncio.gather(
            lifecycle.claim(task_id, "run-a"),
            lifecycle.claim(task_id, "run-b"),
        )
        assert sum(wins) == 1
        assert await lifecycle.claim(task_id, "run-c") is False

        doc = await tasks_db.analysis_tasks.find_one({"task_id": task_id})
        assert doc["status"] == "processing"
        assert doc["run_id"] == ("run-a" if wins[0] else "run-b")
        assert doc["current_step"] == "initialization"
        assert doc["progress"] == 5
        assert doc["message"]
        assert doc["started_at"] is not None
        assert doc["updated_at"] is not None
    finally:
        await _cleanup(tasks_db, [task_id])


async def test_claim_accepts_queued_and_rejects_non_claimable_status(tasks_db):
    queued_id = await _insert_task(tasks_db, status="queued")
    running_id = await _insert_task(tasks_db, status="running")
    try:
        assert await lifecycle.claim(queued_id, "run-queued") is True
        assert await lifecycle.claim(running_id, "run-running") is False
        running_doc = await tasks_db.analysis_tasks.find_one({"task_id": running_id})
        assert running_doc["status"] == "running"
        assert "run_id" not in running_doc
    finally:
        await _cleanup(tasks_db, [queued_id, running_id])


async def test_pending_cancelled_first_prevents_claim_and_keeps_terminal(tasks_db):
    task_id = await _insert_task(tasks_db)
    try:
        assert await lifecycle.begin_save(task_id, "early-run") is False
        assert await lifecycle.finish(task_id, "early-run", success=True) is False

        assert await lifecycle.cancel(task_id) is True
        doc = await tasks_db.analysis_tasks.find_one({"task_id": task_id})
        assert doc["status"] == "cancelled"
        assert doc["current_step"] == "cancelled"
        assert doc["completed_at"] is not None
        assert doc["updated_at"] is not None
        assert isinstance(doc["cancel_requested_at"], int)
        assert doc["message"]

        assert await lifecycle.claim(task_id, "late-run") is False
        assert await lifecycle.cancel(task_id) is False
        assert await lifecycle.begin_save(task_id, "late-run") is False
        assert await lifecycle.finish(task_id, "late-run", success=False) is False
        final_doc = await tasks_db.analysis_tasks.find_one({"task_id": task_id})
        assert final_doc["status"] == "cancelled"
        assert "run_id" not in final_doc
    finally:
        await _cleanup(tasks_db, [task_id])


async def test_running_task_cancel_blocks_old_executor_writes(tasks_db):
    claimed_id = await _insert_task(tasks_db)
    literal_running_id = await _insert_task(tasks_db, status="running")
    try:
        assert await lifecycle.claim(claimed_id, "run-1") is True
        assert await lifecycle.cancel(claimed_id) is True
        claimed_doc = await tasks_db.analysis_tasks.find_one({"task_id": claimed_id})
        assert claimed_doc["status"] == "cancelled"
        assert claimed_doc["current_step"] == "cancelled"
        assert await lifecycle.begin_save(claimed_id, "run-1") is False
        assert await lifecycle.finish(claimed_id, "run-1", success=False) is False
        assert await lifecycle.finish(claimed_id, "run-1", success=True) is False
        assert await lifecycle.claim(claimed_id, "run-2") is False
        after_cancel = await tasks_db.analysis_tasks.find_one({"task_id": claimed_id})
        assert after_cancel["status"] == "cancelled"

        assert await lifecycle.cancel(literal_running_id) is True
        literal_doc = await tasks_db.analysis_tasks.find_one({"task_id": literal_running_id})
        assert literal_doc["status"] == "cancelled"
        assert await lifecycle.cancel(literal_running_id) is False
    finally:
        await _cleanup(tasks_db, [claimed_id, literal_running_id])


async def test_concurrent_cancel_and_begin_save_at_most_one_wins(tasks_db):
    task_ids = []
    try:
        for index in range(5):
            task_id = await _insert_task(tasks_db)
            task_ids.append(task_id)
            assert await lifecycle.claim(task_id, f"run-{index}") is True

            cancel_won, save_won = await asyncio.gather(
                lifecycle.cancel(task_id),
                lifecycle.begin_save(task_id, f"run-{index}"),
            )
            assert int(cancel_won) + int(save_won) == 1

            doc = await tasks_db.analysis_tasks.find_one({"task_id": task_id})
            if cancel_won:
                assert doc["status"] == "cancelled"
                assert doc["current_step"] == "cancelled"
            else:
                assert doc["status"] == "processing"
                assert doc["current_step"] == "saving"
    finally:
        await _cleanup(tasks_db, task_ids)


async def test_saving_blocks_cancel_and_only_owner_finishes_once(tasks_db):
    task_id = await _insert_task(tasks_db)
    try:
        assert await lifecycle.claim(task_id, "run-1") is True
        assert await lifecycle.begin_save(task_id, "run-1") is True
        saving_doc = await tasks_db.analysis_tasks.find_one({"task_id": task_id})
        assert saving_doc["status"] == "processing"
        assert saving_doc["current_step"] == "saving"
        assert saving_doc["progress"] == 95
        assert saving_doc["updated_at"] is not None
        assert saving_doc["message"]

        assert await lifecycle.begin_save(task_id, "run-1") is False
        assert await lifecycle.cancel(task_id) is False
        still_saving = await tasks_db.analysis_tasks.find_one({"task_id": task_id})
        assert still_saving["status"] == "processing"

        assert await lifecycle.begin_save(task_id, "run-2") is False
        assert await lifecycle.finish(task_id, "run-2", success=True) is False
        assert await lifecycle.finish(task_id, "run-1", success=True) is True
        completed_doc = await tasks_db.analysis_tasks.find_one({"task_id": task_id})
        assert completed_doc["status"] == "completed"
        assert completed_doc["progress"] == 100
        assert completed_doc["current_step"] == "completed"
        assert completed_doc["completed_at"] is not None
        assert completed_doc["updated_at"] is not None

        assert await lifecycle.finish(task_id, "run-1", success=True) is False
        assert await lifecycle.finish(task_id, "run-1", success=False) is False
        assert await lifecycle.cancel(task_id) is False
        assert await lifecycle.claim(task_id, "run-3") is False
        assert await lifecycle.begin_save(task_id, "run-1") is False
        final_doc = await tasks_db.analysis_tasks.find_one({"task_id": task_id})
        assert final_doc["status"] == "completed"
    finally:
        await _cleanup(tasks_db, [task_id])


async def test_finish_failure_allowed_before_and_after_save_with_safe_text(tasks_db):
    before_id = await _insert_task(tasks_db)
    after_id = await _insert_task(tasks_db)
    try:
        raw_error = "RuntimeError: secret_token=/private/path failed"
        assert await lifecycle.claim(before_id, "run-before") is True
        assert await lifecycle.finish(before_id, "run-before", success=False) is True
        before_doc = await tasks_db.analysis_tasks.find_one({"task_id": before_id})
        assert before_doc["status"] == "failed"
        assert before_doc["progress"] == 0
        assert before_doc["current_step"] == "failed"
        assert before_doc["completed_at"] is not None
        assert before_doc["message"] == _SAFE_FAILURE_MESSAGE
        assert before_doc["last_error"] == _SAFE_FAILURE_DETAIL
        assert await lifecycle.finish(before_id, "run-before", success=True) is False
        assert await lifecycle.finish(before_id, "run-before", success=False) is False
        assert await lifecycle.cancel(before_id) is False
        assert await lifecycle.begin_save(before_id, "run-before") is False

        assert await lifecycle.claim(after_id, "run-after") is True
        assert await lifecycle.begin_save(after_id, "run-after") is True
        assert await lifecycle.finish(after_id, "run-after", success=False, error=raw_error) is True
        after_doc = await tasks_db.analysis_tasks.find_one({"task_id": after_id})
        assert after_doc["status"] == "failed"
        assert after_doc["current_step"] == "failed"
        assert after_doc["message"] == _SAFE_FAILURE_MESSAGE
        assert after_doc["last_error"] == _SAFE_FAILURE_DETAIL
        assert raw_error not in str(after_doc)
        assert "secret_token" not in str(after_doc)
        assert await lifecycle.finish(after_id, "run-after", success=True) is False
        assert await lifecycle.finish(after_id, "run-after", success=False) is False
    finally:
        await _cleanup(tasks_db, [before_id, after_id])


async def test_only_current_run_can_record_failed_plan_and_public_reason(queue_env):
    db, redis, queue, state = queue_env
    owner = str(uuid.uuid4())
    state["users"].add(owner)
    task_id = await queue.enqueue_task(owner, "000001", {})
    state["tasks"].add(task_id)
    plan = {"workflow_slug": "default-4stage", "stages": [{"key": "analysts"}]}
    old = await queue.dequeue_task("worker")
    assert await queue.prepare_execution(old)
    await redis.hset(VISIBILITY_TIMEOUT_PREFIX + task_id, mapping={"timeout_at": str(int(time.time()) - 1)})
    await queue.cleanup_expired_tasks()
    fresh = await queue.dequeue_task("worker")
    run_id = fresh["lease_id"]
    assert fresh["id"] == task_id and run_id != old["lease_id"]
    assert await queue.prepare_execution(fresh)
    assert await lifecycle.claim(task_id, run_id)
    assert await lifecycle.begin_save(task_id, run_id)
    assert not await lifecycle.finish(
        task_id, old["lease_id"], success=False, workflow_snapshot={"workflow_slug": "old"}
    )
    current = await db.analysis_tasks.find_one({"task_id": task_id})
    assert current["status"] == "processing"
    assert "workflow_snapshot" not in current

    assert await lifecycle.finish(
        task_id, run_id, success=False, error=lifecycle.NO_ANALYSIS_OUTPUT, workflow_snapshot=plan
    )
    assert not await lifecycle.finish(task_id, run_id, success=False, workflow_snapshot={"workflow_slug": "retry"})
    assert await queue.ack_task(task_id, False, lease_id=run_id)
    assert (await queue.get_task(task_id))["status"] == "failed"
    failed = await db.analysis_tasks.find_one({"task_id": task_id})
    assert failed["status"] == "failed"
    assert failed["progress"] == 0
    assert failed["last_error"] == "未生成有效分析内容"
    assert failed["workflow_snapshot"] == plan
    assert "result" not in failed


async def test_failure_snapshot_does_not_pollute_cancelled_or_successful_tasks(tasks_db):
    plan = {"workflow_slug": "selected"}
    cancelled = await _insert_task(tasks_db)
    completed = await _insert_task(tasks_db, result={"workflow_snapshot": plan})
    try:
        assert await lifecycle.claim(cancelled, "run-a")
        assert await lifecycle.cancel(cancelled)
        assert not await lifecycle.finish(cancelled, "run-a", success=False, workflow_snapshot=plan)
        doc = await tasks_db.analysis_tasks.find_one({"task_id": cancelled})
        assert doc["status"] == "cancelled"
        assert "workflow_snapshot" not in doc

        assert await lifecycle.claim(completed, "run-b")
        assert await lifecycle.begin_save(completed, "run-b")
        assert await lifecycle.finish(completed, "run-b", success=True, workflow_snapshot={"workflow_slug": "ignored"})
        doc = await tasks_db.analysis_tasks.find_one({"task_id": completed})
        assert doc["status"] == "completed"
        assert "workflow_snapshot" not in doc
        assert doc["result"]["workflow_snapshot"] == plan
    finally:
        await _cleanup(tasks_db, [cancelled, completed])


async def test_empty_failure_snapshot_and_unknown_error_detail_are_not_recorded(tasks_db):
    task_id = await _insert_task(tasks_db)
    try:
        assert await lifecycle.claim(task_id, "run-a")
        assert await lifecycle.finish(
            task_id, "run-a", success=False, error="未生成有效分析内容：内部错误详情", workflow_snapshot={}
        )
        doc = await tasks_db.analysis_tasks.find_one({"task_id": task_id})
        assert doc["last_error"] == _SAFE_FAILURE_DETAIL
        assert "workflow_snapshot" not in doc
    finally:
        await _cleanup(tasks_db, [task_id])


async def test_missing_task_returns_false_for_all_transitions(tasks_db):
    missing_id = f"missing-{uuid.uuid4()}"
    assert await lifecycle.claim(missing_id, "run-x") is False
    assert await lifecycle.begin_save(missing_id, "run-x") is False
    assert await lifecycle.finish(missing_id, "run-x", success=False) is False
    assert await lifecycle.finish(missing_id, "run-x", success=True) is False
    assert await lifecycle.cancel(missing_id) is False
    assert await tasks_db.analysis_tasks.count_documents({"task_id": missing_id}) == 0
