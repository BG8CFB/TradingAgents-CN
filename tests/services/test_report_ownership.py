"""报告归属的保存与按 task_id 查找口径（真实 Mongo I/O）。

- _save_analysis_result_web_style：executor 透传的 user_id 直接落报告归属；
  未提供时按 task_id 回查任务文档兜底。
- _find_report_by_task_id：user_id 非 None 时严格等于（无主记录默认拒绝，
  与报告接口口径一致），None 为管理员直通。
"""
import uuid

import pytest
from bson import ObjectId

from app.services.analysis import AnalysisService
from app.services.reports_service import ReportsService

pytestmark = pytest.mark.requires_db


def _minimal_result(stock_symbol: str = "000001") -> dict:
    return {
        "stock_symbol": stock_symbol,
        "analysis_date": "2026-12-04",
        "reports": {"market_report": "内容"},
        "decision": {"action": "观望"},
        "summary": "摘要",
    }


@pytest.fixture
async def ownership_env(real_mongo_db):
    db = real_mongo_db
    suffix = uuid.uuid4().hex[:8]
    yield {"db": db, "suffix": suffix}
    await db.analysis_reports.delete_many({"task_id": {"$regex": f"-{suffix}$"}})
    await db.analysis_tasks.delete_many({"task_id": {"$regex": f"-{suffix}$"}})


async def test_save_writes_passed_user_id_as_owner(ownership_env):
    """executor 持有的 user_id 直接落库，不依赖回查（回查失败不再产生无主报告）。"""
    db = ownership_env["db"]
    task_id = f"t-owner-direct-{ownership_env['suffix']}"
    await db.analysis_tasks.insert_one({"task_id": task_id, "user_id": "u-task-owner"})

    service = AnalysisService()
    await service._save_analysis_result_web_style(task_id, "u-explicit", _minimal_result())

    doc = await db.analysis_reports.find_one({"task_id": task_id})
    assert doc is not None
    assert doc["user_id"] == "u-explicit"


async def test_save_falls_back_to_task_owner_when_user_id_missing(ownership_env):
    """调用方未携带 user_id（旧入口）时，按 task_id 回查任务归属兜底。"""
    db = ownership_env["db"]
    task_id = f"t-owner-fallback-{ownership_env['suffix']}"
    await db.analysis_tasks.insert_one({"task_id": task_id, "user_id": "u-task-owner"})

    service = AnalysisService()
    await service._save_analysis_result_web_style(task_id, None, _minimal_result())

    doc = await db.analysis_reports.find_one({"task_id": task_id})
    assert doc is not None
    assert doc["user_id"] == "u-task-owner"


async def test_task_side_lookups_strict_owner(ownership_env):
    """任务侧的状态 / 结果查询与报告侧同口径：本人可查，他人查不到；无主存量
    任务对普通用户默认拒绝，管理员（None）直通。"""
    db = ownership_env["db"]
    suffix = ownership_env["suffix"]
    owned = f"t-side-owned-{suffix}"
    legacy = f"t-side-legacy-{suffix}"
    result = {"reports": {"market_report": "内容"}}
    await db.analysis_tasks.insert_many([
        {"task_id": owned, "user_id": "u1", "status": "completed", "progress": 100,
         "symbol": "000001", "result": result},
        {"task_id": legacy, "status": "completed", "progress": 100, "symbol": "000001",
         "result": result},  # 无主存量
    ])

    service = AnalysisService()
    assert await service.get_task_with_status_fallback(owned, "u1") is not None
    assert await service.get_task_with_status_fallback(owned, "u2") is None
    assert await service.get_task_with_status_fallback(legacy, "u1") is None
    assert await service.get_task_with_status_fallback(legacy, None) is not None

    assert await service.get_task_result_data(owned, "u1") is not None
    assert await service.get_task_result_data(owned, "u2") is None
    assert await service.get_task_result_data(legacy, "u1") is None
    assert await service.get_task_result_data(legacy, None) is not None

    assert await service.get_task_overview(owned, "u1") is not None
    assert await service.get_task_overview(owned, "u2") is None
    assert await service.get_task_overview(legacy, "u1") is None


async def test_memory_task_lookups_strict_owner(ownership_env):
    """内存态任务同样严格匹配归属：他人与无主任务对普通用户不可见，管理员直通。"""
    suffix = ownership_env["suffix"]
    owned = f"t-mem-owned-{suffix}"
    legacy = f"t-mem-legacy-{suffix}"
    service = AnalysisService()
    await service.memory_manager.create_task(owned, "u1", "000001")
    await service.memory_manager.create_task(legacy, None, "000001")  # 无主存量
    try:
        assert await service.get_task_with_status_fallback(owned, "u1") is not None
        assert await service.get_task_with_status_fallback(owned, "u2") is None
        assert await service.get_task_with_status_fallback(legacy, "u1") is None
        assert await service.get_task_with_status_fallback(legacy, None) is not None
    finally:
        await service.memory_manager.remove_task(owned)
        await service.memory_manager.remove_task(legacy)


async def test_save_admin_run_task_lands_ownerless(ownership_env):
    """调用方未携带归属（user_id 为 None，如不经 Web 入口的调用）：报告保持无主，
    仅管理员可见。"""
    db = ownership_env["db"]
    task_id = f"t-owner-admin-{ownership_env['suffix']}"
    await db.analysis_tasks.insert_one({"task_id": task_id, "user_id": None})

    service = AnalysisService()
    await service._save_analysis_result_web_style(task_id, None, _minimal_result())

    doc = await db.analysis_reports.find_one({"task_id": task_id})
    assert doc is not None
    assert doc.get("user_id") is None


async def test_find_report_by_task_id_strict_owner(ownership_env):
    """按 task_id 查报告：本人可查，他人查不到；无主记录对普通用户默认拒绝。"""
    db = ownership_env["db"]
    suffix = ownership_env["suffix"]
    task_owned = f"t-find-owned-{suffix}"
    task_legacy = f"t-find-legacy-{suffix}"
    await db.analysis_reports.insert_many([
        {"task_id": task_owned, "analysis_id": f"aid-owned-{suffix}",
         "user_id": "u1", "reports": {}, "created_at": None},
        {"task_id": task_legacy, "analysis_id": f"aid-legacy-{suffix}",
         "reports": {}, "created_at": None},  # 无主存量
    ])

    service = AnalysisService()
    assert await service._find_report_by_task_id(task_owned, "u1") is not None
    assert await service._find_report_by_task_id(task_owned, "u2") is None
    # 无主记录：普通用户默认拒绝，管理员（None）直通
    assert await service._find_report_by_task_id(task_legacy, "u1") is None
    assert await service._find_report_by_task_id(task_legacy, None) is not None


async def test_find_report_via_task_analysis_id_keeps_owner_filter(ownership_env):
    """analysis_reports 直接查不到时经 analysis_tasks.result.analysis_id 兜底，
    归属过滤必须一路带到最终查询（他人借 analysis_id 兜底也拿不到）。"""
    db = ownership_env["db"]
    suffix = ownership_env["suffix"]
    task_id = f"t-find-indirect-{suffix}"
    analysis_id = f"aid-indirect-{suffix}"
    await db.analysis_tasks.insert_one({
        "task_id": task_id,
        "user_id": "u1",
        "result": {"analysis_id": analysis_id},
    })
    await db.analysis_reports.insert_one({
        "task_id": f"t-other-{suffix}",  # 与 task_id 不同，逼走 analysis_id 兜底
        "analysis_id": analysis_id,
        "user_id": "u1",
        "reports": {},
    })

    service = AnalysisService()
    assert await service._find_report_by_task_id(task_id, "u1") is not None
    assert await service._find_report_by_task_id(task_id, "u2") is None

    # 终段查询同样带归属：u2 的任务经 result.analysis_id 指向 u1 的报告时，
    # 不能把 u1 的报告返回给 u2（修复前终段查询无归属过滤）
    task_u2 = f"t-find-indirect-u2-{suffix}"
    await db.analysis_tasks.insert_one({
        "task_id": task_u2,
        "user_id": "u2",
        "result": {"analysis_id": analysis_id},
    })
    assert await service._find_report_by_task_id(task_u2, "u2") is None
    # 管理员能直接看两份文档，也不能把他人的报告自动拼成该任务的结果。
    assert await service._find_report_by_task_id(task_u2, None) is None


@pytest.mark.parametrize("task_owner", ["u1", "other", None])
async def test_report_body_recovery_requires_matching_owner(isolated_mongo_db, task_owner):
    await isolated_mongo_db.analysis_reports.insert_one({
        "task_id": "old-task", "user_id": "u1", "stock_name": "测试名称", "reports": {},
    })
    await isolated_mongo_db.analysis_tasks.insert_one({
        "task_id": "old-task", "user_id": task_owner,
        "result": {"state": {"market_report": "原始正文", "risk_debate_state": {"safe_history": "保守观点"}}},
    })
    service = ReportsService(isolated_mongo_db)
    for viewer in ("u1", None):
        report = await service.get_report_by_task_id("old-task", user_id=viewer)
        expected = {"market_report": "原始正文", "safe_analyst": "保守观点"} if task_owner == "u1" else {}
        assert report["reports"] == expected


async def test_archive_body_uses_same_run_and_legacy_account_id(isolated_mongo_db):
    owner = ObjectId()
    task = {"task_id": "same-task", "user_id": owner}
    await isolated_mongo_db.analysis_tasks.insert_one({
        **task, "result": {"analysis_id": "current", "reports": {"market_report": "新一轮正文"}},
    })
    await isolated_mongo_db.analysis_reports.insert_one({
        "task_id": "same-task", "user_id": str(owner), "stock_name": "测试名称", "analysis_id": "previous",
    })
    service = ReportsService(isolated_mongo_db)
    detail = await service.get_report_by_task_id("same-task", user_id=str(owner))
    assert detail["reports"] == {}
    await isolated_mongo_db.analysis_reports.update_one(
        {"task_id": "same-task"}, {"$set": {"analysis_id": "current"}}
    )
    detail = await service.get_report_by_task_id("same-task", user_id=str(owner))
    assert detail["reports"] == {"market_report": "新一轮正文"}


async def test_task_model_docs_store_string_owner(ownership_env):
    """当前批量任务使用 model_dump 落库为字符串，旧 ObjectId 的读取兼容不能掩盖写入类型变化。"""
    from app.models.analysis import AnalysisTask
    from app.services.analysis.tasks import _task_owner_filter

    owner = "6a139dca4bbb1e26a37ce6fb"
    task_id = f"t-model-owner-{ownership_env['suffix']}"
    task = AnalysisTask(task_id=task_id, user_id=owner, symbol="000001")

    db = ownership_env["db"]
    await db.analysis_tasks.insert_one(task.model_dump(by_alias=True))

    stored = await db.analysis_tasks.find_one({"task_id": task_id})
    assert isinstance(stored["user_id"], str) and stored["user_id"] == owner
    assert await db.analysis_tasks.find_one(_task_owner_filter(task_id, owner)) is not None
