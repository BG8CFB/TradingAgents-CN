"""用真实 MongoDB 验证历史评估的结果可知日与台账分组。"""

from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.data.knowledge.util import parse_publish_ts
from app.services.knowledge_entry_service import KnowledgeEntryService, KnowledgeValidationError

pytestmark = pytest.mark.requires_db


@pytest.mark.asyncio
async def test_evaluation_uses_only_matching_injection_snapshots(real_mongo_db):
    """旧成绩沿用注入时摘要。同一日志多条经验按原顺序配对，混合版本不归给任何一版。"""
    db = real_mongo_db
    svc = KnowledgeEntryService()
    first, second, task = [uuid4().hex for _ in range(3)]
    ts = parse_publish_ts("2024-01-02 09:00:00")
    try:
        await db.knowledge_entries.insert_many([
            {"entry_id": first, "version": 2, "lesson": "后续改写", "updated_ts": ts + 86400},
            {"entry_id": second, "version": 3, "lesson": "第二条", "updated_ts": ts},
        ])
        await db.knowledge_injection_logs.insert_many([
            {"task_id": task, "entry_ids": [first, second], "entry_versions": [1, 3],
             "entry_previews": ["当时可见", "第二条"], "created_ts": ts},
            {"task_id": task, "entry_ids": [second, first], "entry_versions": [3, 1],
             "entry_previews": ["第二条", "当时可见"], "created_ts": ts + 1},
            {"task_id": task, "entry_ids": [first], "entry_versions": [2],
             "entry_previews": ["后续改写"], "created_ts": ts + 2 * 86400},
        ])
        for day, expected, count in (("2024-01-03", "当时可见", 2), ("2024-01-04", "", 3), (None, "", 3)):
            rows = {row["entry_id"]: row for row in (await svc.get_eval(day))["entries"]}
            assert rows[first]["lesson_preview"] == expected
            assert rows[first]["injection_count"] == count
            assert rows[second]["lesson_preview"] == "第二条"
            assert rows[second]["injection_count"] == 2
    finally:
        await db.knowledge_injection_logs.delete_many({"task_id": task})
        await db.knowledge_entries.delete_many({"entry_id": {"$in": [first, second]}})


@pytest.mark.asyncio
@pytest.mark.parametrize(("versions", "previews"), [
    (None, None), ([1], ["同一摘要", "第二条"]), ([1, 1], ["同一摘要"]),
    ([1, 1], ["另一摘要", "第二条"]), ([2, 1], ["同一摘要", "第二条"]),
    ([True, 1], ["同一摘要", "第二条"]), ([1, 1], [" ", "第二条"]),
])
async def test_ambiguous_snapshot_keeps_counts_without_using_current_lesson(real_mongo_db, versions, previews):
    db = real_mongo_db
    first, second, task = [uuid4().hex for _ in range(3)]
    ambiguous = {"task_id": task, "entry_ids": [first, second]}
    if versions is not None:
        ambiguous.update(entry_versions=versions, entry_previews=previews)
    try:
        await db.knowledge_entries.insert_one({"entry_id": first, "lesson": "当前正文"})
        await db.knowledge_injection_logs.insert_many([
            ambiguous,
            {"task_id": task, "entry_ids": [first], "entry_versions": [1], "entry_previews": ["同一摘要"]},
        ])
        rows = {row["entry_id"]: row for row in (await KnowledgeEntryService().get_eval())["entries"]}
        assert rows[first]["lesson_preview"] == ""
        assert rows[first]["injection_count"] == 2
        assert rows[second]["injection_count"] == 1
    finally:
        await db.knowledge_injection_logs.delete_many({"task_id": task})
        await db.knowledge_entries.delete_one({"entry_id": first})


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


@pytest.mark.asyncio
async def test_injection_coverage_distinguishes_logs_ids_results_and_missing_directions(real_mongo_db):
    """同一报告向两个角色注入。同一验证与分析 ID 只能计作一个结果。"""
    db = real_mongo_db
    svc = KnowledgeEntryService()
    entry = "kb-" + uuid4().hex
    task, analysis, waiting, plain = [uuid4().hex for _ in range(4)]
    day = "2026-11-20"
    ts = parse_publish_ts("2026-11-19 19:00:00")
    resolved = datetime(2026, 11, 19, 11, tzinfo=timezone.utc)
    ids = [task, analysis, waiting, plain]
    try:
        baseline = await svc.get_eval(day)
        await db.verification_tasks.insert_one({
            "task_id": task, "analysis_task_id": analysis, "symbol": "000001",
            "status": "reviewed", "as_of_date": "2026-11-10", "scored_at": resolved,
            "decision": {"signal": "Hold"}, "outcome": {"exit_date": "2026-11-19", "return_pct": 1.78},
            "prelim_score": {"direction_hit": None},
        })
        await db.decision_settlements.insert_one({
            "task_id": plain, "status": "settled", "decision_date": "2026-11-09", "exit_date": "2026-11-18",
            "settled_at": resolved, "channel": "online", "symbol": "600519", "return_pct": 0.31,
        })
        before = await svc.get_eval(day)
        assert before["not_injected"]["n"] == baseline["not_injected"]["n"] + 2
        await db.knowledge_injection_logs.insert_many([
            {"task_id": task, "entry_ids": [entry, entry], "created_ts": ts},
            {"task_id": analysis, "entry_ids": [entry], "created_ts": ts},
            {"task_id": waiting, "entry_ids": [entry], "created_ts": ts},
            {"task_id": plain, "entry_ids": [], "created_ts": ts},
            {"task_id": plain, "entry_ids": [entry], "created_ts": ts + 86400 * 3},
        ])
        result = await svc.get_eval(day)
        assert result["injected_task_n"] == baseline["injected_task_n"] + 3
        assert result["unmatched_task_n"] == baseline["unmatched_task_n"] + 1
        assert result["log_count"] == baseline["log_count"] + 3
        assert result["not_injected"]["n"] == baseline["not_injected"]["n"] + 1
        assert result["injected"]["n"] == baseline["injected"]["n"] + 1
        item = next(row for row in result["entries"] if row["entry_id"] == entry)
        assert item["injection_count"] == 3
        assert item["task_n"] == item["return_n"] == 1
        assert item["hit_denominator"] == 0 and item["hit_rate"] is None
        assert item["avg_return_pct"] == 1.78
    finally:
        await db.knowledge_injection_logs.delete_many({"task_id": {"$in": ids}})
        await db.verification_tasks.delete_one({"task_id": task})
        await db.decision_settlements.delete_one({"task_id": plain})
