"""测试进度追踪器"""

import asyncio
import logging
import threading
from contextlib import AsyncExitStack
from uuid import uuid4

import pytest
import pytest_asyncio

from app.core.env import get_env
from app.services.analysis import AnalysisService, lifecycle
from app.services.analysis_events import create_event_sink, release_event_sink
from app.services.progress import RedisProgressTracker, get_progress_by_id
from app.services.progress.tracker import AnalysisStep, safe_serialize
from app.utils.runtime_paths import get_data_dir


class TestAnalysisStep:
    def test_defaults(self):
        step = AnalysisStep(name="test", description="desc")
        assert step.status == "pending"
        assert step.weight == 0.1
        assert step.start_time is None
        assert step.end_time is None

    def test_custom_values(self):
        step = AnalysisStep(name="test", description="desc", status="completed", weight=0.5)
        assert step.status == "completed"
        assert step.weight == 0.5


class TestSafeSerialize:
    def test_dict(self):
        data = {"a": 1, "b": "text"}
        assert safe_serialize(data) == data

    def test_list(self):
        data = [1, "two", None]
        assert safe_serialize(data) == data

    def test_primitives(self):
        assert safe_serialize("hello") == "hello"
        assert safe_serialize(42) == 42
        assert safe_serialize(3.14) == 3.14
        assert safe_serialize(True) is True
        assert safe_serialize(None) is None

    def test_nested(self):
        data = {"a": [1, {"b": 2}]}
        assert safe_serialize(data) == {"a": [1, {"b": 2}]}

    def test_object_with_dict(self):
        class Obj:
            def __init__(self):
                self.x = 1
        result = safe_serialize(Obj())
        assert result == {"x": 1}

    def test_fallback_to_str(self):
        class Unusual:
            pass
        obj = Unusual()
        result = safe_serialize(obj)
        assert isinstance(result, (str, dict))


@pytest_asyncio.fixture
async def create_tracker(real_app_redis):
    """真实初始化并确认实际存储介质，只释放本例创建的连接、文件和键。"""
    async with AsyncExitStack() as cleanup:
        async def create(phase_config=None):
            task_id = uuid4().hex
            key = f"progress:{task_id}"
            path = get_data_dir() / "progress" / f"{task_id}.json"
            assert not path.exists() and not await real_app_redis.exists(key)
            cleanup.callback(path.unlink, missing_ok=True)
            cleanup.push_async_callback(real_app_redis.delete, key)
            tracker = await asyncio.to_thread(RedisProgressTracker, task_id, [], phase_config or {}, "test")
            if tracker.redis_client is not None:
                cleanup.callback(tracker.redis_client.close)
            assert tracker.use_redis == (str(get_env("REDIS_ENABLED", "false")).lower() == "true")
            if tracker.use_redis:
                assert 0 < await real_app_redis.ttl(key) <= 3600
            else:
                assert path.is_file()
            return tracker

        yield create


class TestRedisProgressTrackerInit:
    @pytest.mark.asyncio
    async def test_phase_config_parsing(self, create_tracker):
        tracker = await create_tracker({
            "phase2_enabled": True,
            "phase2_debate_rounds": 3,
            "phase3_enabled": False,
            "phase3_debate_rounds": 2,
            "phase4_enabled": True,
        })
        assert tracker.phase2_enabled is True
        assert tracker.phase2_rounds == 3
        assert tracker.phase3_enabled is False
        assert tracker.phase3_rounds == 2
        assert tracker.phase4_enabled is True
        assert tracker.phase4_rounds == 1
        saved = await asyncio.to_thread(get_progress_by_id, tracker.task_id)
        assert saved["phase_config"] == tracker.phase_config


def _progress_sink(service, tracker, run_id):
    """将结构化事件送入执行器的真实归属检查与进度写入路径。"""
    halted = threading.Event()

    async def publish(payload):
        await asyncio.to_thread(
            service._update_progress_owned_sync, tracker.task_id, run_id, payload["percent"],
            payload["step_text"], "agent_analysis", tracker, halted,
        )

    return create_event_sink(tracker.task_id, server_loop=asyncio.get_running_loop(), on_progress=publish)


@pytest.mark.asyncio
async def test_parallel_progress_and_failure_are_bound_to_task_and_run(real_mongo_db, create_tracker):
    """两个运行任务各自推进，普通日志、交叉执行编号和失败后的迟到事件均不应写入。"""
    service = AnalysisService()
    db = real_mongo_db
    owner = uuid4().hex
    first, second = await asyncio.gather(create_tracker(), create_tracker())
    run_a, run_b = uuid4().hex, uuid4().hex
    async with AsyncExitStack() as cleanup:
        cleanup.callback(service._shutdown_pool, wait=True)
        assert service._get_sync_mongo_db().name == db.name
        for tracker, run in ((first, run_a), (second, run_b)):
            task_id = tracker.task_id
            doc = await db.analysis_tasks.insert_one({"task_id": task_id, "user_id": owner, "status": "pending"})
            cleanup.push_async_callback(db.analysis_tasks.delete_one, {"_id": doc.inserted_id})
            await service.memory_manager.create_task(task_id, owner, "000001")
            cleanup.push_async_callback(service.memory_manager.remove_task, task_id)
            assert await lifecycle.claim(task_id, run)
            cleanup.push_async_callback(asyncio.to_thread, release_event_sink, task_id, asyncio.get_running_loop())
        sink_a = _progress_sink(service, first, run_a)
        sink_b = _progress_sink(service, second, run_b)
        await asyncio.gather(
            sink_a.emit("progress", completed=1, total=4, percent=25, step_text="市场分析"),
            sink_b.emit("progress", completed=3, total=4, percent=75, step_text="风险评估"),
        )
        logging.getLogger("agents").warning("任务 %s 生成报告", second.task_id)
        assert not await asyncio.to_thread(
            service._update_progress_owned_sync, first.task_id, run_b, 95, "不属于当前执行", "saving",
            first, threading.Event(),
        )
        for tracker, percent, message in ((first, 25, "市场分析"), (second, 75, "风险评估")):
            assert tracker.progress_data["last_message"] == message
            saved = await db.analysis_tasks.find_one({"task_id": tracker.task_id})
            memory = await service.memory_manager.get_task_dict(tracker.task_id)
            assert saved["progress"] == memory["progress"] == percent

        await service._close_failed_run(first.task_id, run_a, lifecycle.NO_ANALYSIS_OUTPUT, first)
        await sink_a.emit("progress", completed=4, total=4, percent=99, step_text="迟到事件")
        await sink_b.emit("progress", completed=4, total=4, percent=92, step_text="生成报告")
        failed, active = await asyncio.gather(
            asyncio.to_thread(get_progress_by_id, first.task_id),
            asyncio.to_thread(get_progress_by_id, second.task_id),
        )
        assert (failed["status"], failed["progress_percentage"]) == ("failed", 25)
        assert (active["status"], active["progress_percentage"]) == ("running", 92)
        assert (await db.analysis_tasks.find_one({"task_id": first.task_id}))["status"] == "failed"
        assert (await db.analysis_tasks.find_one({"task_id": second.task_id}))["progress"] == 92
