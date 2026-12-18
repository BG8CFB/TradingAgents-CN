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
