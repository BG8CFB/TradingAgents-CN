"""调度引擎 monitor 成功判定测试（真实 SchedulerEngine + 真实 SchedulerMonitor，无 mock）。

覆盖：
- job.execute() 返回 {"status": "failed"} → monitor 记失败
- job.execute() 返回 {"status": "success"} / {"status": "skipped"} → monitor 记成功
- job.execute() 抛异常 → monitor 记失败（既有路径）
"""

import pytest


class _FailedResultJob:
    async def execute(self):
        return {"status": "failed", "error": "all sources failed"}


class _SuccessJob:
    async def execute(self):
        return {"status": "success", "count": 1}


class _SkippedJob:
    async def execute(self):
        return {"status": "skipped", "reason": "locked"}


class _RaisingJob:
    async def execute(self):
        raise RuntimeError("boom")


def _stats_map(monitor, market: str) -> dict:
    return {s["task_id"]: s for s in monitor.get_task_stats(market=market)}


@pytest.mark.asyncio
async def test_failed_result_marks_monitor_failure(scheduler_engine):
    from app.data.scheduler.monitors import SchedulerMonitor

    monitor = SchedulerMonitor()
    original_running = monitor._running
    monitor._running = True
    try:
        scheduler_engine._registry.register("engine_failed_result", "CN", _FailedResultJob)
        await scheduler_engine._run_job_with_dependencies(
            "CN", "engine_failed_result", set(), force=True
        )
        stats = _stats_map(monitor, "CN")["CN:engine_failed_result"]
        assert stats["last_status"] == "failure"
        assert stats["failure_count"] == 1
        assert stats["success_count"] == 0
    finally:
        monitor._running = original_running


@pytest.mark.asyncio
async def test_success_and_skipped_results_mark_monitor_success(scheduler_engine):
    from app.data.scheduler.monitors import SchedulerMonitor

    monitor = SchedulerMonitor()
    original_running = monitor._running
    monitor._running = True
    try:
        scheduler_engine._registry.register("engine_success_result", "CN", _SuccessJob)
        scheduler_engine._registry.register("engine_skipped_result", "CN", _SkippedJob)
        await scheduler_engine._run_job_with_dependencies(
            "CN", "engine_success_result", set(), force=True
        )
        await scheduler_engine._run_job_with_dependencies(
            "CN", "engine_skipped_result", set(), force=True
        )
        smap = _stats_map(monitor, "CN")
        assert smap["CN:engine_success_result"]["last_status"] == "success"
        assert smap["CN:engine_success_result"]["success_count"] == 1
        assert smap["CN:engine_skipped_result"]["last_status"] == "success"
        assert smap["CN:engine_skipped_result"]["success_count"] == 1
    finally:
        monitor._running = original_running


@pytest.mark.asyncio
async def test_raised_exception_still_marks_monitor_failure(scheduler_engine):
    from app.data.scheduler.monitors import SchedulerMonitor

    monitor = SchedulerMonitor()
    original_running = monitor._running
    monitor._running = True
    try:
        scheduler_engine._registry.register("engine_raising_result", "CN", _RaisingJob)
        await scheduler_engine._run_job_with_dependencies(
            "CN", "engine_raising_result", set(), force=True
        )
        stats = _stats_map(monitor, "CN")["CN:engine_raising_result"]
        assert stats["last_status"] == "failure"
        assert stats["failure_count"] == 1
    finally:
        monitor._running = original_running
