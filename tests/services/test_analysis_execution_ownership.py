"""分析服务跨进程状态与取消回归（真实 MongoDB + Redis，无 mock/替身）。

覆盖执行名额排队取消、保存期互斥、历史 UTC 进度展示与路由取消归属校验。
"""

import asyncio
import threading
import uuid
from contextlib import AsyncExitStack
from datetime import datetime, timedelta, timezone
from functools import partial

import pytest
from bson import ObjectId
from fastapi import HTTPException

from app.core.config import settings
from app.models.analysis import AnalysisParameters, BatchAnalysisRequest, SingleAnalysisRequest
from app.services.analysis import AnalysisService, lifecycle
from app.services.analysis.executor import _OwnershipLostError
from app.services.analysis.tasks import ActiveTaskError
from app.services.config_provider import provider
from app.services.queue import BATCH_TASKS_PREFIX, READY_LIST, SET_PROCESSING, VISIBILITY_TIMEOUT_PREFIX
from tests.utils.environment import env_vars

pytestmark = [pytest.mark.requires_db]


def _new_user(state):
    user_id = f"exec-owner-{uuid.uuid4().hex}"
    state["users"].add(user_id)
    return user_id


def _request(symbol="000001"):
    return SingleAnalysisRequest(
        symbol=symbol,
        parameters=AnalysisParameters(
            selected_analysts=["market_analyst"],
            prefetch_data=False,
        ),
    )


@pytest.mark.parametrize(
    ("configs", "models", "reason"),
    [
        ([], (None, None), "未配置可用的分析或辩论聊天模型"),
        ([{"model_name": "qwen-plus", "suitable_roles": ["analyst"]}], ("qwen-plus", None), "未配置可用的分析或辩论聊天模型"),
        ([{"model_name": "qwen-plus"}], ("qwen-plus", "qwen-plus"), "分析模型缺少可用的凭据"),
    ],
)
async def test_execution_requires_configured_models_before_prefetch(
    threaded_mongo_db, real_app_redis, configs, models, reason,
):
    """无模型与无凭据是两种失败。独立库无行情时仍须优先报告模型问题。"""
    db = threaded_mongo_db
    await db.system_configs.insert_one({"is_active": True, "version": 1, "llm_configs": configs})
    owner, req = uuid.uuid4().hex, _request()
    service = AnalysisService()
    task_id = None
    provider.invalidate()
    try:
        # 显式留空，不允许测试进程读取开发机的模型回退设置。
        with env_vars({"ARK_API_KEY": " ", "ANALYST_MODEL": " ", "DEBATE_MODEL": " "}):
            task_id = (await service.create_analysis_task(owner, req))["task_id"]
            stored = await db.analysis_tasks.find_one({"task_id": task_id})
            assert tuple(stored["parameters"][key] for key in ("analyst_model", "debate_model")) == models
            assert not await service.execute_analysis_background(task_id, owner, req)
            result = await db.analysis_tasks.find_one({"task_id": task_id})
            assert result["status"] == "failed" and result["last_error"] == reason
            assert await db.analysis_events.count_documents({"task_id": task_id}) == 0
            assert await db.sync_events.count_documents({}) == 0
    finally:
        provider.invalidate()
        if task_id:
            await service.memory_manager.remove_task(task_id)
        service._shutdown_pool(wait=True)


async def test_stale_memory_pending_cannot_override_cancelled_task_or_leak_lease(queue_env):
    db, r, queue, state = queue_env
    service = AnalysisService()
    owner = _new_user(state)
    other = _new_user(state)
    request = _request()
    task_ids = []
    try:
        created = await service.create_analysis_task(owner, request)
        task_id = created["task_id"]
        task_ids.append(task_id)
        state["tasks"].add(task_id)

        await queue.enqueue_task(
            user_id=owner,
            symbol=request.get_symbol(),
            params={},
            task_id=task_id,
        )
        leased = await queue.dequeue_task("ownership-worker")
        assert leased is not None and leased["id"] == task_id
        lease_id = leased["lease_id"]
        assert await queue.prepare_execution(leased) is True
        assert await lifecycle.claim(task_id, lease_id) is True

        # 跨进程取消只改持久库与队列，不接触本进程内存中的 pending 状态。
        assert await queue.cancel_task(task_id) is True

        memory = await service.memory_manager.get_task_dict(task_id)
        assert memory["status"] == "pending"
        stored = await db.analysis_tasks.find_one({"task_id": task_id})
        assert stored["status"] == "cancelled"
        assert stored["run_id"] == lease_id
        assert stored["queue_lease_id"] == lease_id
        assert isinstance(stored["cancel_requested_at"], int)

        queue_task = await queue.get_task(task_id)
        assert queue_task["status"] == "cancelled"
        assert task_id not in await r.lrange(READY_LIST, 0, -1)
        assert await r.sismember(SET_PROCESSING, task_id) == 0
        assert await r.exists(VISIBILITY_TIMEOUT_PREFIX + task_id) == 0

        status = await service.get_task_with_status_fallback(task_id, owner)
        assert status["status"] == "cancelled"
        assert status["current_step"] == "cancelled"
        assert status["progress"] == 5
        assert status["message"] == "任务已取消"
        assert "run_id" not in status
        assert "queue_lease_id" not in status
        assert lease_id not in str(status)

        listed = await service.list_user_tasks(owner)
        row = next(item for item in listed if item["task_id"] == task_id)
        assert row["status"] == "cancelled"
        assert "run_id" not in row and "queue_lease_id" not in row
        assert lease_id not in str(listed)

        page1 = await service.query_user_tasks(owner, page=1, page_size=1)
        assert page1["total"] == 1
        assert [item["task_id"] for item in page1["tasks"]] == [task_id]
        paged_row = page1["tasks"][0]
        assert paged_row["status"] == "cancelled"
        assert "run_id" not in paged_row and "queue_lease_id" not in paged_row
        assert lease_id not in str(page1)
        page2 = await service.query_user_tasks(owner, page=2, page_size=1)
        assert page2["total"] == 1
        assert page2["tasks"] == []
        assert lease_id not in str(page2)

        assert await service.get_task_with_status_fallback(task_id, other) is None
        assert await service.list_user_tasks(other) == []
        other_page = await service.query_user_tasks(other, page=1, page_size=10)
        assert other_page["total"] == 0
        assert other_page["tasks"] == []
    finally:
        for task_id in task_ids:
            await service.memory_manager.remove_task(task_id)
        service._shutdown_pool(wait=True)


async def test_explicit_report_id_collision_is_never_published(queue_env):
    """触发真实的唯一索引冲突，不能覆盖已有报告或发布本次预测。"""
    db, _, _, state = queue_env
    service = AnalysisService()
    owner = _new_user(state)
    old_id, report_id, run_id = (uuid.uuid4().hex for _ in range(3))
    await db.analysis_reports.create_index([("analysis_id", 1)], unique=True)
    original = {"analysis_id": report_id, "task_id": old_id, "user_id": owner, "summary": "原报告"}
    await db.analysis_reports.insert_one(original)
    task_id = None
    try:
        task_id = (await service.create_analysis_task(owner, _request()))["task_id"]
        state["tasks"].add(task_id)
        assert await lifecycle.claim(task_id, run_id)
        assert await lifecycle.begin_save(task_id, run_id)
        result = {"stock_symbol": "000001", "analysis_id": report_id, "summary": "此次分析"}
        assert not await service._persist_and_publish(task_id, owner, run_id, "000001", result, None)
        task = await db.analysis_tasks.find_one({"task_id": task_id})
        assert task["status"] == "failed" and task["last_error"] == "分析报告保存失败"
        assert not task.get("result")
        assert await db.analysis_reports.find_one({"analysis_id": report_id}) == original
        assert not await db.analysis_reports.count_documents({"task_id": task_id})
        assert not await db.decision_settlements.count_documents({"task_id": task_id})
    finally:
        if task_id:
            await service.memory_manager.remove_task(task_id)
            await db.analysis_reports.delete_many({"task_id": task_id})
        await db.analysis_reports.delete_one({"_id": original["_id"]})
        service._shutdown_pool(wait=True)


async def test_queued_batch_round_trips_workflow_owner_and_calendar_day(queue_env):
    """批量请求实际写入 Mongo 和 Redis，在 Worker 认领前允许手动关闭并清理名额。"""
    db, redis, queue, state = queue_env
    owner = str(ObjectId())
    state["users"].add(owner)
    service = AnalysisService()
    request = BatchAnalysisRequest(
        title="历史日期批次",
        symbols=["000001"],
        workflow_slug="quick-2stage",
        parameters=AnalysisParameters(
            analyst_model="deepseek-flash",
            debate_model="deepseek-flash",
            horizon="short",
            analysis_date=datetime(2024, 12, 31),
        ),
    )
    try:
        response = await service.submit_batch_analysis(owner, request)
        batch_id = response["batch_id"]
        record = await db.analysis_tasks.find_one({"batch_id": batch_id})
        tid = record["task_id"]
        state["tasks"].add(tid)
        queued = await queue.dequeue_task("batch-worker")
        assert queued["id"] == tid and queued["user"] == owner
        assert queued["parameters"]["workflow_slug"] == "quick-2stage"
        assert "task_id" not in queued["parameters"] and "user_id" not in queued["parameters"]
        assert AnalysisParameters(**queued["parameters"]).analysis_date.date().isoformat() == "2024-12-31"
        assert await service.validate_task_ownership(tid, owner)
        await db.analysis_tasks.update_one({"task_id": tid}, {"$set": {"status": "queued"}})
        listing = await service.query_user_tasks(owner, status="processing")
        assert listing["total"] == 1
        assert listing["tasks"][0]["task_id"] == tid
        assert listing["tasks"][0]["start_time"] is None and listing["tasks"][0]["elapsed_time"] == 0
        assert await queue.prepare_execution(queued)
        assert await service.mark_task_failed(tid)
        assert (await queue.get_task(tid))["status"] == "failed"
        assert not await redis.sismember(SET_PROCESSING, tid)
        assert not await lifecycle.claim(tid, queued["lease_id"])
        assert not await service.delete_task_by_id(tid, str(ObjectId()))
        assert await service.delete_task_by_id(tid, owner)
    finally:
        batch = await db.analysis_batches.find_one({"user_id": {"$in": [owner, ObjectId(owner)]}})
        if batch:
            rows = await db.analysis_tasks.find({"batch_id": batch["batch_id"]}).to_list(length=10)
            state["tasks"].update(row["task_id"] for row in rows)
            await redis.delete(BATCH_TASKS_PREFIX + batch["batch_id"])
            await db.analysis_batches.delete_one({"_id": batch["_id"]})
        service._shutdown_pool(wait=True)


async def test_cancel_stops_inflight_work_and_rejects_late_prefetch(queue_env):
    """真实 Redis 锁等待中取消任务，主循环不得继续等待整个超时，也不得启动迟到的预取。"""
    from app.core.async_utils import get_main_loop, set_main_loop
    from app.data.storage.redis.client import reset_client
    from app.data.storage.redis.locks import DistributedLock

    db, redis, _, state = queue_env
    reset_client()
    previous = get_main_loop()
    set_main_loop(asyncio.get_running_loop())
    service = AnalysisService()
    owner = _new_user(state)
    tid = (await service.create_analysis_task(owner, _request()))["task_id"]
    state["tasks"].add(tid)
    run_id = uuid.uuid4().hex
    key = f"analysis:test:wait:{tid}"
    first, second = DistributedLock(key, ttl=25), DistributedLock(key, ttl=25)
    guard = partial(service._while_owned, tid, run_id, threading.Event())
    started = asyncio.Event()

    async def wait_for_lock():
        started.set()
        return await second.acquire_with_wait(max_wait=15)

    try:
        assert await first.acquire()
        assert await lifecycle.claim(tid, run_id)
        async with service.execution_slot():
            work = asyncio.create_task(guard(wait_for_lock))
            await asyncio.wait_for(started.wait(), 5)
            assert not work.done()
            assert await lifecycle.cancel(tid)
            with pytest.raises(_OwnershipLostError):
                await asyncio.wait_for(work, 7)
        assert await redis.get(key) is not None
        with pytest.raises(_OwnershipLostError):
            await asyncio.to_thread(
                service._prefetch_stock_data, "CN", "000001", as_of="2024-12-31", guard=guard,
            )
        assert (await db.analysis_tasks.find_one({"task_id": tid}))["status"] == "cancelled"
        assert not await db.analysis_events.count_documents({"task_id": tid})
    finally:
        await first.release()
        await service.memory_manager.remove_task(tid)
        service._shutdown_pool(wait=True)
        set_main_loop(previous)
        reset_client()


async def test_queued_task_cancelled_while_waiting_never_executes_after_slot_released(queue_env):
    db, _redis, _queue, state = queue_env
    service = AnalysisService()
    owner = _new_user(state)
    request = _request("600000")
    task_ids = []
    bg_task = None
    stack = AsyncExitStack()
    try:
        created = await service.create_analysis_task(owner, request)
        task_id = created["task_id"]
        task_ids.append(task_id)
        state["tasks"].add(task_id)

        await stack.__aenter__()
        for _ in range(settings.ANALYSIS_THREAD_POOL_SIZE):
            await stack.enter_async_context(service.execution_slot())

        bg_task = asyncio.create_task(service.execute_analysis_background(task_id, owner, request))
        for _ in range(5):
            await asyncio.sleep(0)

        assert not bg_task.done()
        waiting = await service.get_task_with_status_fallback(task_id, owner)
        assert waiting["status"] == "pending"
        assert waiting["progress"] == 0
        assert waiting["elapsed_time"] == 0.0
        stored = await db.analysis_tasks.find_one({"task_id": task_id})
        assert "run_id" not in stored
        assert "started_at" not in stored

        assert await lifecycle.cancel(task_id) is True
        cancelled = await db.analysis_tasks.find_one({"task_id": task_id})
        assert cancelled["status"] == "cancelled"
        assert not bg_task.done()

        await stack.aclose()
        result = await asyncio.wait_for(bg_task, timeout=10)
        assert result is False

        final = await db.analysis_tasks.find_one({"task_id": task_id})
        assert final["status"] == "cancelled"
        assert "run_id" not in final
        assert "result" not in final
        assert await db.analysis_reports.count_documents({"task_id": task_id}) == 0
        assert await db.analysis_reports.count_documents({"user_id": owner}) == 0
        assert await db.decision_settlements.count_documents({"task_id": task_id}) == 0
        assert await db.decision_settlements.count_documents({"user_id": owner}) == 0
    finally:
        await stack.aclose()
        if bg_task is not None and not bg_task.done():
            bg_task.cancel()
            await asyncio.gather(bg_task, return_exceptions=True)
        for task_id in task_ids:
            await db.analysis_reports.delete_many({"task_id": task_id})
            await db.decision_settlements.delete_many({"task_id": task_id})
            await service.memory_manager.remove_task(task_id)
        service._shutdown_pool(wait=True)


async def test_saving_rejects_manual_failure_and_cancel_and_status_normalizes_clock(queue_env):
    db, _redis, queue, state = queue_env
    service = AnalysisService()
    owner = _new_user(state)
    request = _request("300750")
    busy_task_id = None
    try:
        created = await service.create_analysis_task(owner, request)
        busy_task_id = created["task_id"]
        state["tasks"].add(busy_task_id)
        run_id = f"save-run-{uuid.uuid4().hex}"
        assert await lifecycle.claim(busy_task_id, run_id) is True
        assert await lifecycle.begin_save(busy_task_id, run_id) is True

        saving = await db.analysis_tasks.find_one({"task_id": busy_task_id})
        assert saving["status"] == "processing"
        assert saving["current_step"] == "saving"
        assert saving["progress"] == 95
        assert saving["run_id"] == run_id

        assert await service.mark_task_failed(busy_task_id) is False
        with pytest.raises(ActiveTaskError):
            await service.delete_task_by_id(busy_task_id, owner)
        assert await lifecycle.cancel(busy_task_id) is False
        assert await service.cancel_task(busy_task_id, queue=queue) is False

        after = await db.analysis_tasks.find_one({"task_id": busy_task_id})
        assert after["status"] == "processing"
        assert after["current_step"] == "saving"
        assert after["progress"] == 95
        assert after["run_id"] == run_id
        assert "completed_at" not in after

        # 历史记录：Mongo 返回无时区 UTC 时间，状态计算按 UTC 解释。
        history_id = str(uuid.uuid4())
        state["tasks"].add(history_id)
        started = datetime(2025, 1, 2, 3, 4, 5)
        completed = started + timedelta(seconds=7)
        await db.analysis_tasks.insert_one(
            {
                "task_id": history_id,
                "user_id": owner,
                "symbol": "000001",
                "stock_code": "000001",
                "status": "completed",
                "progress": 100,
                "created_at": started - timedelta(minutes=1),
                "started_at": started,
                "completed_at": completed,
                "current_step": "completed",
            }
        )
        history = await service.get_task_with_status_fallback(history_id, owner)
        assert history["status"] == "completed"
        assert history["progress"] == 100
        assert history["start_time"] == started.replace(tzinfo=timezone.utc)
        assert history["end_time"] == completed.replace(tzinfo=timezone.utc)
        assert history["elapsed_time"] == pytest.approx(7.0)

        # 跨时钟格式：库内历史 UTC 无时区开始时间与当前 aware UTC 时钟相减。
        active_id = str(uuid.uuid4())
        state["tasks"].add(active_id)
        active_started = (datetime.now(timezone.utc) - timedelta(seconds=90)).replace(tzinfo=None)
        await db.analysis_tasks.insert_one(
            {
                "task_id": active_id,
                "user_id": owner,
                "symbol": "000002",
                "stock_code": "000002",
                "status": "processing",
                "progress": 95,
                "created_at": active_started,
                "started_at": active_started,
                "current_step": "saving",
                "run_id": "historical-run",
                "message": "正在保存分析报告…",
            }
        )
        active = await service.get_task_with_status_fallback(active_id, owner)
        assert active["status"] == "processing"
        assert active["current_step"] == "saving"
        assert active["progress"] == 95
        assert active["message"] == "正在保存分析报告…"
        assert active["start_time"].tzinfo == timezone.utc
        assert 90.0 <= active["elapsed_time"] < 180.0
    finally:
        if busy_task_id:
            await service.memory_manager.remove_task(busy_task_id)
        service._shutdown_pool(wait=True)


async def test_cancel_route_enforces_owner_conflict_and_preserves_terminal(queue_env):
    db, r, queue, state = queue_env
    import app.services.analysis as analysis_pkg
    import app.services.analysis.service as analysis_service_module
    from app.routers.analysis import cancel_task as cancel_task_route
    from app.routers.analysis import delete_task, mark_task_as_failed

    owner = _new_user(state)
    other = _new_user(state)
    service = AnalysisService()
    previous_pkg = analysis_pkg.analysis_service
    previous_mod = analysis_service_module.analysis_service
    analysis_pkg.analysis_service = service
    analysis_service_module.analysis_service = service
    task_id = None
    try:
        request = _request("000001")
        created = await service.create_analysis_task(owner, request)
        task_id = created["task_id"]
        state["tasks"].add(task_id)
        await queue.enqueue_task(
            user_id=owner,
            symbol=request.get_symbol(),
            params={},
            task_id=task_id,
        )

        with pytest.raises(HTTPException) as forbidden:
            await cancel_task_route(task_id, user={"id": other}, svc=queue)
        assert forbidden.value.status_code == 404
        pending = await db.analysis_tasks.find_one({"task_id": task_id})
        assert pending["status"] == "pending"
        assert (await queue.get_task(task_id))["status"] == "queued"
        assert task_id in await r.lrange(READY_LIST, 0, -1)

        with pytest.raises(HTTPException) as not_owner:
            await mark_task_as_failed(task_id, user={"id": other})
        assert not_owner.value.status_code == 404
        with pytest.raises(HTTPException) as in_progress:
            await delete_task(task_id, user={"id": owner})
        assert in_progress.value.status_code == 409
        response = await cancel_task_route(task_id, user={"id": owner}, svc=queue)
        assert response == {"success": True, "message": "任务已取消"}
        terminal = await db.analysis_tasks.find_one({"task_id": task_id})
        assert terminal["status"] == "cancelled"
        assert terminal["current_step"] == "cancelled"
        assert terminal["message"] == "任务已取消"
        assert isinstance(terminal["cancel_requested_at"], int)
        assert terminal["completed_at"] is not None
        assert (await queue.get_task(task_id))["status"] == "cancelled"
        assert task_id not in await r.lrange(READY_LIST, 0, -1)
        memory = await service.memory_manager.get_task_dict(task_id)
        assert memory["status"] == "cancelled"

        with pytest.raises(HTTPException) as repeated:
            await cancel_task_route(task_id, user={"id": owner}, svc=queue)
        assert repeated.value.status_code == 409
        assert await db.analysis_tasks.find_one({"task_id": task_id}) == terminal

        with pytest.raises(HTTPException) as other_after:
            await cancel_task_route(task_id, user={"id": other}, svc=queue)
        assert other_after.value.status_code == 404
        assert await db.analysis_tasks.find_one({"task_id": task_id}) == terminal
        assert (await queue.get_task(task_id))["status"] == "cancelled"
    finally:
        analysis_service_module.analysis_service = previous_mod
        analysis_pkg.analysis_service = previous_pkg
        if task_id:
            await service.memory_manager.remove_task(task_id)
        service._shutdown_pool(wait=True)


async def test_empty_publication_keeps_plan_without_report_or_settlement(queue_env):
    """真实领取和保存权下，失败占位不得生成报告、成功引用或结算。"""
    from app.engine.runtime import _no_terminal_decision

    db, _, _, state = queue_env
    service = AnalysisService()
    owner = _new_user(state)
    tid = (await service.create_analysis_task(owner, _request()))["task_id"]
    state["tasks"].add(tid)
    plan = {"workflow_slug": "check-rapid-1219", "executed_analysts": ["market-analyst"]}
    result = {
        "stock_symbol": "000001",
        "reports": {"market_report": "❌ 分析失败：拒绝非模型输出"},
        "structured_summary": {"data_evidence": [{"symbol": "000001"}]},
        "decision": _no_terminal_decision(),
        "state": {"_plan_snapshot": plan},
    }
    try:
        assert await lifecycle.claim(tid, "current")
        assert await lifecycle.begin_save(tid, "current")
        assert not await service._persist_and_publish(tid, owner, "current", "000001", result, None)
        stored = await db.analysis_tasks.find_one({"task_id": tid})
        assert stored["status"] == "failed" and not stored.get("result")
        overview = await service.get_task_overview(tid, owner)
        assert overview["workflow_snapshot"] == plan
        assert overview["error_message"] == lifecycle.NO_ANALYSIS_OUTPUT
        assert not await db.analysis_reports.count_documents({"task_id": tid})
        assert not await db.decision_settlements.count_documents({"task_id": tid})
    finally:
        await service.memory_manager.remove_task(tid)
        await db.analysis_reports.delete_many({"task_id": tid})
        service._shutdown_pool(wait=True)
