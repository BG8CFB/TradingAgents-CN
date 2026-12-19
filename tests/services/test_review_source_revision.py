"""复盘生成只接受已确认的审核，同一来源版本并发复用，改判后保留历史。"""

import asyncio
import uuid

import pytest

from app.services.review_service import ReviewService, ReviewStateError
from app.services.verification_service import VerificationService
from app.utils.time_utils import now_utc

pytestmark = pytest.mark.requires_db


@pytest.fixture
async def scored_verification(real_mongo_db):
    """使用 000001 的已结算价格窗口，在测试库独立走人工审核与草稿写入。"""
    db = real_mongo_db
    tid = "vt-review-" + uuid.uuid4().hex
    await db.verification_tasks.insert_one({
        "task_id": tid,
        "user_id": tid,
        "analysis_task_id": "at-" + tid,
        "market": "CN",
        "symbol": "000001",
        "horizon": "short",
        "horizon_days": 7,
        "as_of_date": "2026-11-10",
        "status": "scored",
        "decision": {"signal": "Hold", "confidence": 45, "summary": "缩量微跌，紧邻阻力区"},
        "outcome": {
            "settlement_status": "settled",
            "entry_date": "2026-11-11",
            "exit_date": "2026-11-19",
            "return_pct": 1.78,
            "benchmark_return_pct": -1.60,
            "alpha_pct": 3.38,
            "actual_direction": "up",
        },
        "prelim_score": {"direction_hit": None},
        "created_at": now_utc(),
        "updated_at": now_utc(),
    })
    try:
        yield db, tid
    finally:
        await db.review_records.delete_many({"verification_id": tid})
        await db.verification_tasks.delete_one({"task_id": tid})


async def _confirm(tid, verdict="partial", reason="观望规避波动，但未把握区间上涨"):
    """实际写入并确认当前验证判定。"""
    return await VerificationService().review_task(
        tid, {"verdict": verdict, "reason": reason, "review_status": "reviewed"}, owner_id=tid, reviewer=tid,
    )


async def test_neither_ingress_uses_provisional_or_withdrawn_verdict(scored_verification):
    db, tid = scored_verification
    service = ReviewService()
    with pytest.raises(ReviewStateError, match="确认"):
        await service.create_from_verification(tid)
    await VerificationService().review_task(
        tid, {"verdict": "accurate", "reason": "等待复核", "review_status": "pending"}, owner_id=tid,
    )
    with pytest.raises(ReviewStateError, match="确认"):
        await service.create_review_record({"verification_id": tid, "verdict": "inaccurate"})
    await db.verification_tasks.update_one(
        {"task_id": tid}, {"$set": {"review.review_status": "reviewed"}, "$unset": {"review.verdict": ""}},
    )
    with pytest.raises(ReviewStateError, match="确认"):
        await service.create_from_verification(tid)
    assert await db.review_records.count_documents({"verification_id": tid}) == 0


async def test_parallel_generation_preserves_human_edits_and_distinguishes_reconfirmation(scored_verification):
    db, tid = scored_verification
    confirmed = await _confirm(tid)
    drafts = await asyncio.gather(*(ReviewService().create_from_verification(tid) for _ in range(8)))
    assert len({draft["record_id"] for draft in drafts}) == 1
    first = drafts[0]
    assert first["source_reviewed_at"] == confirmed["review"]["reviewed_at"]
    assert first["verdict"] == "partial" and len(first["source_review_version"]) == 64
    service = ReviewService()
    rid = first["record_id"]
    await service.update_review_record(rid, {"summary": "复核后补充的事实"})
    assert (await service.create_from_verification(tid))["summary"] == "复核后补充的事实"
    await _confirm(tid, "inaccurate", "未把握目标期内上涨，重新评价")
    revised = await service.create_from_verification(tid)
    assert revised["verdict"] == "inaccurate" and revised["record_id"] != rid
    assert revised["source_review_version"] != first["source_review_version"]
    assert await db.review_records.count_documents({"verification_id": tid}) == 2
    assert (await db.review_records.find_one({"record_id": rid}))["summary"] == "复核后补充的事实"
    with pytest.raises(ReviewStateError, match="重新生成"):
        await service.submit_review_record(rid)
    await service.submit_review_record(revised["record_id"])
    await _confirm(tid, "inaccurate", "结论相同，更新归因与改进措施")
    with pytest.raises(ReviewStateError, match="重新生成"):
        await service.approve_review_record(revised["record_id"])
    with pytest.raises(ReviewStateError, match="重新生成"):
        await service.promote(revised["record_id"])


async def test_unversioned_record_remains_readable_without_absorbing_new_review(scored_verification):
    db, tid = scored_verification
    await _confirm(tid)
    legacy_id = "rr-previous-" + tid
    await db.review_records.insert_one({
        "record_id": legacy_id, "verification_id": tid, "status": "draft", "summary": "旧版复盘",
    })
    service = ReviewService()
    assert (await service.create_from_verification(tid))["record_id"] != legacy_id
    with pytest.raises(ReviewStateError, match="重新生成"):
        await service.submit_review_record(legacy_id)
    assert (await service.get_review_record(legacy_id))["summary"] == "旧版复盘"
