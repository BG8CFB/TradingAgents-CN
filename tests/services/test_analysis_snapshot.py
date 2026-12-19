"""analysis_service 执行计划快照落库测试（真实 Mongo I/O）。

契约：_save_analysis_result_web_style 从 result["state"] 提取 _plan_snapshot →
任务/报告文档存 workflow_snapshot 字段，且对外 state 剥离该键。
"""

import pytest

from app.services.analysis import AnalysisService

pytestmark = pytest.mark.requires_db


@pytest.mark.asyncio
async def test_save_extracts_workflow_snapshot(real_mongo_db):
    db = real_mongo_db
    task_id = "t-snap-test"
    snap = {
        "workflow_slug": "default-4stage",
        "spec_version": 1,
        "spec_hash": "sha256:test",
        "params": {"selected_nodes": ["market-analyst"], "stage_overrides": {}},
        "compiled_at": "2026-09-14T00:00:00+00:00",
    }
    result = {
        "stock_symbol": "000001",
        "analysis_date": "2026-09-14",
        "state": {"final_trade_decision": "hold", "_plan_snapshot": snap},
        "decision": {"action": "观望"},
        "reports": {"market_report": "content"},
    }
    try:
        # 任务文档由任务创建流程预写（update_one 非 upsert），此处模拟该前置
        await db.analysis_tasks.insert_one({"task_id": task_id, "status": "running"})
        service = AnalysisService()
        await service._save_analysis_result_web_style(task_id, None, result)

        # 对外 state 已剥离快照（内部执行元数据不外泄）
        assert "_plan_snapshot" not in result["state"]

        report_doc = await db.analysis_reports.find_one({"task_id": task_id})
        task_doc = await db.analysis_tasks.find_one({"task_id": task_id})
        assert report_doc is not None and task_doc is not None
        assert report_doc["workflow_snapshot"] == snap
        assert task_doc["result"]["workflow_snapshot"] == snap
        overview = await service.get_task_overview(task_id)
        assert overview["workflow_snapshot"] == snap

        # 归档后只剩报告时，仍应展示本次运行冻结的计划。
        await db.analysis_tasks.delete_one({"task_id": task_id})
        archived = await service.get_task_overview(task_id)
        assert archived["workflow_snapshot"] == snap
        assert archived["progress_percentage"] == 100
    finally:
        await db.analysis_reports.delete_many({"task_id": task_id})
        await db.analysis_tasks.delete_many({"task_id": task_id})


@pytest.mark.asyncio
async def test_overview_prefers_top_level_snapshot(real_mongo_db):
    """旧任务顶层快照优先，兼容非对象的历史 result。"""
    db = real_mongo_db
    snap = {"workflow_slug": "archived", "spec_version": 2}
    task_id = "t-snap-priority"
    inserted = await db.analysis_tasks.insert_one(
        {"task_id": task_id, "workflow_snapshot": snap, "result": {"workflow_snapshot": {"spec_version": 1}}}
    )
    try:
        service = AnalysisService()
        assert (await service.get_task_overview(task_id))["workflow_snapshot"] == snap
        await db.analysis_tasks.update_one(
            {"_id": inserted.inserted_id}, {"$unset": {"workflow_snapshot": ""}, "$set": {"result": "legacy"}}
        )
        assert (await service.get_task_overview(task_id))["workflow_snapshot"] is None
    finally:
        await db.analysis_tasks.delete_one({"_id": inserted.inserted_id})


@pytest.mark.asyncio
async def test_overview_exposes_status_progress_fields(real_mongo_db):
    """真实任务文档的进度随概览返回：0 是真实进度，权限校验仍按任务归属。"""
    from datetime import datetime, timedelta, timezone

    db = real_mongo_db
    task_id = "t-overview-progress"
    started = datetime.now(timezone.utc) - timedelta(seconds=15)
    await db.analysis_tasks.insert_one(
        {
            "task_id": task_id,
            "user_id": "u-overview",
            "status": "running",
            "progress": 0,
            "run_id": "run-1",
            "current_step": "analysts",
            "message": "正在分析",
            "started_at": started,
            "created_at": started,
            "symbol": "000001",
        }
    )
    try:
        service = AnalysisService()
        overview = await service.get_task_overview(task_id, "u-overview")
        assert overview is not None
        assert overview["progress_percentage"] == 0
        assert overview["current_step"] == "analysts"
        assert overview["message"] == "正在分析"
        assert overview["elapsed_time"] >= 14
        assert overview.get("error_message") is None
        assert await service.get_task_overview(task_id, "u-other") is None
    finally:
        await db.analysis_tasks.delete_one({"task_id": task_id})


@pytest.mark.asyncio
async def test_overview_keeps_legacy_task_fallback(real_mongo_db):
    """旧任务缺省进度字段仍返回状态；无主旧任务仅管理员可读。"""
    db = real_mongo_db
    task_id = "t-overview-legacy"
    await db.analysis_tasks.insert_one(
        {"task_id": task_id, "status": "completed", "symbol": "000001", "result": "legacy"}
    )
    try:
        service = AnalysisService()
        overview = await service.get_task_overview(task_id)
        assert overview is not None
        assert overview["status"] == "completed"
        assert overview["progress_percentage"] == 0
        assert await service.get_task_overview(task_id, "u-other") is None
    finally:
        await db.analysis_tasks.delete_one({"task_id": task_id})


async def test_empty_snapshot_only_recovers_matching_completed_report(isolated_mongo_db):
    db = isolated_mongo_db
    service = AnalysisService()
    tid = "archived-task"
    plan = {"workflow_slug": "old-plan"}
    await db.analysis_tasks.insert_one({
        "user_id": "owner", "task_id": tid, "status": "completed", "workflow_snapshot": {},
        "result": {"workflow_snapshot": plan, "analysis_id": "collision"},
    })
    assert (await service.get_task_overview(tid, "owner"))["workflow_snapshot"] == plan
    await db.analysis_tasks.update_one({"task_id": tid}, {"$unset": {"result.workflow_snapshot": 1}})
    await db.analysis_reports.insert_many([
        {"user_id": "other", "task_id": tid, "analysis_id": "foreign", "workflow_snapshot": plan},
        {"user_id": "owner", "task_id": "other", "analysis_id": "collision", "workflow_snapshot": plan},
    ])
    assert (await service.get_task_overview(tid, "owner"))["workflow_snapshot"] is None
    assert (await service.get_task_overview(tid))["workflow_snapshot"] is None
    await db.analysis_reports.insert_one({
        "user_id": "owner", "task_id": tid, "analysis_id": "correct", "workflow_snapshot": plan,
    })
    assert (await service.get_task_overview(tid, "owner"))["workflow_snapshot"] == plan
    assert await service.get_task_overview(tid, "other") is None
    await db.analysis_tasks.update_one({"task_id": tid}, {"$set": {"status": "failed"}})
    assert (await service.get_task_overview(tid, "owner"))["workflow_snapshot"] is None
