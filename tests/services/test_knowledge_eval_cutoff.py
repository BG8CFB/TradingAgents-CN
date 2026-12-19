"""用真实 MongoDB 验证历史评估的结果可知日与台账分组。"""

from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.data.knowledge.util import parse_publish_ts
from app.services.knowledge_entry_service import KnowledgeEntryService, KnowledgeValidationError

pytestmark = pytest.mark.requires_db


@pytest.mark.asyncio
async def test_evaluation_uses_resolution_date_and_complete_log(real_mongo_db):
    db = real_mongo_db
    svc = KnowledgeEntryService()
    prefix = uuid4().hex
    entry = f"{prefix}-entry"
    ids = [f"{prefix}-{i}" for i in range(12)]
    ts = parse_publish_ts("2024-01-02 09:00:00")
    settled = datetime(2024, 1, 3, 15, tzinfo=timezone.utc)
    try:
        for i, exit_day in enumerate(("2024-01-03", "2024-01-04", None, "2023-02-29", "", "2023-12-01")):
            await db.verification_tasks.insert_one(
                {
                    "task_id": ids[i],
                    "status": "reviewed",
                    "scored_at": settled,
                    "as_of_date": "2024-01-02",
                    "outcome": {"exit_date": exit_day, "return_pct": 2.0},
                }
            )
            await db.decision_settlements.insert_one(
                {
                    "task_id": ids[i + 6],
                    "status": "settled",
                    "settled_at": settled,
                    "decision_date": "2024-01-02",
                    "exit_date": exit_day,
                    "return_pct": -1.0,
                }
            )
        await db.knowledge_injection_logs.insert_many(
            [{"task_id": ids[0] if i == 0 else ids[1], "entry_ids": [entry], "created_ts": ts + i} for i in range(1001)]
        )
        await db.knowledge_entries.insert_one(
            {
                "entry_id": entry,
                "lesson": "未来修订",
                "updated_ts": ts + 86400 * 4,
                "citation_count": 1002,
            }
        )

        def matched(rows):
            return {key for row in rows for key in row["task_ids"] if key in ids}

        assert matched(await svc._load_outcomes("2024-01-03")) == {ids[0], ids[6]}
        assert not matched(await svc._load_outcomes("2024-01-03T15:00:00+08:00"))
        assert matched(await svc._load_outcomes("2024-01-03T16:00:00Z")) == {ids[0], ids[6]}
        assert matched(await svc._load_outcomes(None)) == set(ids)
        result = await svc.get_eval("2024-01-03")
        stats = next(item for item in result["entries"] if item["entry_id"] == entry)
        assert stats["task_n"] == 1
        assert stats["injection_count"] == stats["cited_count"] == 1001
        assert not stats["lesson_preview"]
        assert stats["avg_return_pct"] == 2.0

        # 迟到的评分不能在出场日回看时出现。后续人工审核不应改变首次可见时间。
        late = datetime(2024, 1, 3, 16, 1, tzinfo=timezone.utc)
        await db.verification_tasks.update_one({"task_id": ids[0]}, {"$set": {"updated_at": late}})
        assert ids[0] in matched(await svc._load_outcomes("2024-01-03"))
        await db.verification_tasks.update_one({"task_id": ids[0]}, {"$unset": {"scored_at": ""}})
        await db.decision_settlements.update_one({"task_id": ids[6]}, {"$set": {"settled_at": late}})
        assert not matched(await svc._load_outcomes("2024-01-03"))
        assert {ids[0], ids[6]} <= matched(await svc._load_outcomes("2024-01-04"))
        await db.decision_settlements.update_one({"task_id": ids[6]}, {"$unset": {"settled_at": ""}})
        assert ids[6] not in matched(await svc._load_outcomes("2024-01-04"))
    finally:
        for coll in (db.verification_tasks, db.decision_settlements, db.knowledge_injection_logs):
            await coll.delete_many({"task_id": {"$in": ids}})
        await db.knowledge_entries.delete_one({"entry_id": entry})


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["2024-02-30", "wrong", ""])
async def test_invalid_cutoff_never_opens_unbounded_query(real_mongo_db, invalid):
    with pytest.raises(KnowledgeValidationError):
        await KnowledgeEntryService().get_eval(invalid)


@pytest.mark.asyncio
async def test_learning_needs_a_real_decision_when_summary_failed(real_mongo_db):
    db = real_mongo_db
    ids = [uuid4().hex for _ in range(3)]
    try:
        for task_id, decision in zip(ids, [
            {"summary_fallback": True, "signal": "Hold", "signal_source": "summary"},
            {"summary_fallback": True, "signal_source": "decision", "signal": "Buy"},
            {"summary_fallback": False, "degraded": True, "signal": "Sell", "signal_source": "summary"},
        ]):
            await db["verification_tasks"].insert_one({
                "task_id": task_id, "status": "scored", "decision": decision,
                "outcome": {"return_pct": 2.1}, "prelim_score": {"direction_hit": True},
            })
        outcomes = await KnowledgeEntryService()._load_outcomes(None)
        seen = {alias for row in outcomes for alias in row["task_ids"]}
        assert ids[0] not in seen
        assert set(ids[1:]) <= seen
    finally:
        await db["verification_tasks"].delete_many({"task_id": {"$in": ids}})
