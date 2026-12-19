"""真实 MongoDB 中验证关联任务的取消、重复领取、归属与终态保护。"""

import asyncio
import uuid

import pytest

from app.models.verification import CreateVerificationRequest
from app.services.analysis import AnalysisService, lifecycle
from app.services.verification_service import VerificationService

pytestmark = pytest.mark.requires_db


@pytest.fixture
async def linked_task(real_mongo_db):
    """创建单独归属的历史验证及关联分析，只清理本次提交产生的任务。"""
    db = real_mongo_db
    analysis = AnalysisService()
    service = VerificationService(analysis_service=analysis)
    owner = "verify-life-" + uuid.uuid4().hex
    request = CreateVerificationRequest.model_validate(
        {"symbol": "300750", "market": "CN", "as_of_date": "2026-01-15", "horizon": "short"}
    )
    task = await service.create_task(request, owner)
    vid, aid = task["task_id"], task["analysis_task_id"]
    try:
        yield db, service, owner, vid, aid
    finally:
        await analysis.memory_manager.remove_task(aid)
        analysis._shutdown_pool(wait=True)
        await db.verification_tasks.delete_one({"task_id": vid, "user_id": owner})
        await db.analysis_tasks.delete_one({"task_id": aid, "user_id": owner})
        await db.analysis_reports.delete_many({"task_id": aid, "user_id": owner})
        await db.decision_settlements.delete_many({"task_id": vid, "user_id": owner})


async def test_concurrent_start_of_cancelled_analysis_is_never_published(linked_task):
    db, service, owner, vid, aid = linked_task
    assert await lifecycle.cancel(aid)
    outputs = await asyncio.gather(*(service.run_analysis_task(vid, owner) for _ in range(3)))
    assert {out["status"] for out in outputs} <= {"running", "failed"}
    task = await service.get_task(vid, owner)
    assert task["status"] == "failed"
    assert task["error"] == "分析任务已取消"
    assert (await db.analysis_tasks.find_one({"task_id": aid}))["status"] == "cancelled"
    assert await db.analysis_reports.count_documents({"task_id": aid}) == 0
    assert await db.decision_settlements.count_documents({"task_id": vid}) == 0
    assert (await service.run_analysis_task(vid, owner))["analysis_task_id"] == aid


async def test_existing_validation_run_is_read_only_on_reentry(linked_task):
    db, service, owner, vid, aid = linked_task
    assert await lifecycle.claim(aid, "original")
    assert await lifecycle.begin_save(aid, "original")
    await db.verification_tasks.update_one({"task_id": vid}, {"$set": {"status": "running"}})
    before = await db.analysis_tasks.find_one({"task_id": aid})
    assert (await service.run_analysis_task(vid, owner))["status"] == "running"
    assert await db.analysis_tasks.find_one({"task_id": aid}) == before
    assert not await lifecycle.cancel(aid)
    assert await db.decision_settlements.count_documents({"task_id": vid}) == 0


async def test_busy_link_cannot_be_recaptured_or_failed_by_validation(linked_task):
    db, service, owner, vid, aid = linked_task
    assert await lifecycle.claim(aid, "another-owner")
    before = await db.analysis_tasks.find_one({"task_id": aid})
    result = await service.run_analysis_task(vid, owner)
    assert result["status"] == "failed"
    assert await db.analysis_tasks.find_one({"task_id": aid}) == before
    assert await db.analysis_reports.count_documents({"task_id": aid}) == 0
    assert await db.decision_settlements.count_documents({"task_id": vid}) == 0


@pytest.mark.parametrize("has_body", [True, False])
async def test_empty_publication_does_not_queue_verification_or_mask_valid_text(linked_task, has_body):
    from app.engine.runtime import _no_terminal_decision

    db, service, owner, vid, aid = linked_task
    run = uuid.uuid4().hex
    assert await lifecycle.claim(aid, run) and await lifecycle.begin_save(aid, run)
    await db.verification_tasks.update_one(
        {"task_id": vid}, {"$set": {"status": "running", "analysis_run_id": run}}
    )
    doc = await db.verification_tasks.find_one({"task_id": vid})
    plan = {"workflow_slug": "quick", "executed_analysts": ["market-analyst"]}
    reports = {"market_report": "❌ 分析失败：无有效结果"}
    if has_body:
        reports["news_report"] = "已披露公告未提供更正前版本，本次仅列出可确认的事项。"
    result = {
        "stock_symbol": doc["symbol"], "analysis_date": doc["as_of_date"],
        "decision": _no_terminal_decision(), "reports": reports, "state": {"_plan_snapshot": plan},
    }
    published = await service._publish_analysis(doc, result, run, owner, service._get_analysis_service())
    stored = await db.verification_tasks.find_one({"task_id": vid})
    task = await db.analysis_tasks.find_one({"task_id": aid})
    assert not await db.decision_settlements.count_documents({"task_id": vid})
    if has_body:
        assert task["status"] == "completed"
        assert published["status"] == "analyzed" and stored["report_id"]
        assert not stored["decision"].get("signal")
        assert "auto_score_queue_at" not in stored
        manual = await service.score_task(vid, owner)
        assert not manual["scored"] and manual["reason"] == "no_signal"
        assert manual["task"]["report_id"] == stored["report_id"]
        for _ in range(2):
            assert await service.score_due_tasks(limit=1) == {"checked": 0, "scored": 0, "skipped": 0, "failed": 0}
        assert await db.verification_tasks.find_one({"task_id": vid}) == stored
        assert not await db.decision_settlements.count_documents({"task_id": vid})
        stats = await service.get_statistics(user_id=owner)
        assert stats.total == stats.no_signal_count == 1
        assert stats.not_due_count == stats.hold_count == stats.settled_count == 0
    else:
        assert task["status"] == published["status"] == "failed"
        assert stored["error"] == task["last_error"] == lifecycle.NO_ANALYSIS_OUTPUT
        assert task["workflow_snapshot"] == plan
        assert not stored.get("auto_score_queue_at") and not stored.get("report_id")
        assert not await db.analysis_reports.count_documents({"task_id": aid})
