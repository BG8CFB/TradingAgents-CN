"""复盘晋升知识条目幂等测试（真实 MongoDB + 临时目录真实 Chroma，无 mock 库）。

覆盖：同复盘同一归一化载荷重复/并发晋升复用首个条目且只写一份版本；
后续已批准的条目再次晋升不降级、不改审核状态；不同实质内容可晋升多条。
"""

import asyncio
import uuid

import pytest

from app.data.knowledge import entries as kb_entries
from app.models.review import ReviewRecordCreate
from app.services.knowledge_entry_service import KnowledgeEntryService
from app.services.review_service import ReviewService

pytestmark = pytest.mark.requires_db

PAYLOAD = {
    "lesson": "复盘经验：规则缺陷导致方向误判，应在提交前校验规则覆盖",
    "tags": ["规则", "风控"],
    "confidence": 0.7,
}


@pytest.fixture
async def promo_env(real_mongo_db, tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "KB_CHROMA_DIR", str(tmp_path / "kb_chroma"))
    kb_entries.reset_client()
    db = real_mongo_db
    symbol = f"ZZ{uuid.uuid4().hex[:6]}"
    entry_svc = KnowledgeEntryService()
    review_svc = ReviewService(entry_service=entry_svc)
    yield {
        "db": db,
        "entry_svc": entry_svc,
        "review_svc": review_svc,
        "symbol": symbol,
    }
    try:
        kb_entries.clear_index()
    finally:
        kb_entries.reset_client()
    entries = await db["knowledge_entries"].find(
        {"source.symbol": symbol}, {"entry_id": 1}
    ).to_list(length=None)
    entry_ids = [d["entry_id"] for d in entries if d.get("entry_id")]
    if entry_ids:
        await db["knowledge_entry_revisions"].delete_many({"entry_id": {"$in": entry_ids}})
    await db["knowledge_entries"].delete_many({"source.symbol": symbol})
    records = await db["review_records"].find(
        {"symbol": symbol}, {"record_id": 1}
    ).to_list(length=None)
    record_ids = [d["record_id"] for d in records if d.get("record_id")]
    if record_ids:
        await db["improvement_actions"].delete_many({"review_record_id": {"$in": record_ids}})
        await db["review_records"].delete_many({"record_id": {"$in": record_ids}})


async def test_concurrent_actions_are_retained_and_loaded_per_review(promo_env):
    svc = promo_env["review_svc"]
    rid = await _create_record(svc, promo_env["symbol"])
    other = await _create_record(svc, promo_env["symbol"])
    created = await asyncio.gather(*[
        svc.create_improvement_action(rid, {"description": f"核查第 {i} 项", "type": "flow"})
        for i in range(4)
    ])
    await svc.create_improvement_action(other, {"description": "独立复盘"})
    first = created[0]["action_id"]
    await svc.update_improvement_action(first, {"status": "done", "linked_file": "app/services/review_service.py"})
    record = await svc.get_review_record(rid)
    expected = {item["action_id"] for item in created}
    assert set(record["improvement_action_ids"]) == expected
    actions = {item["action_id"]: item for item in record["actions"]}
    assert len(record["actions"]) == 4 and set(actions) == expected
    assert actions[first]["linked_file"] == "app/services/review_service.py"
    assert actions[first]["status"] == "done"


async def _create_record(review_svc: ReviewService, symbol: str) -> str:
    record = await review_svc.create_review_record(
        ReviewRecordCreate(
            symbol=symbol,
            market="CN",
            as_of_date="2024-05-01",
            horizon="short",
            verdict="inaccurate",
            why_wrong="规则缺陷导致方向误判",
            summary="复盘摘要：规则缺陷导致方向误判",
            controllable_factors=["rule"],
            uncontrollable_factors=["market_regime"],
        ),
        actor="analyst-a",
    )
    return record["record_id"]


class TestReviewPromotionIdempotency:
    async def test_duplicate_promotion_returns_first_entry(self, promo_env):
        db = promo_env["db"]
        review_svc: ReviewService = promo_env["review_svc"]
        rid = await _create_record(review_svc, promo_env["symbol"])

        first = await review_svc.promote(rid, dict(PAYLOAD), actor="analyst-a")
        eid = first["entry"]["entry_id"]
        assert first["review_record"]["knowledge_entry_ids"] == [eid]
        assert first["review_record"]["status"] == "draft"

        # 键序与标签顺序不同但归一化后相同的载荷
        reordered = {
            "confidence": 0.7,
            "tags": ["风控", "规则"],
            "lesson": PAYLOAD["lesson"],
        }
        second = await review_svc.promote(rid, reordered, actor="analyst-b")
        assert second["entry"]["entry_id"] == eid
        assert second["entry"]["version"] == 1
        assert second["review_record"]["knowledge_entry_ids"] == [eid]
        assert second["review_record"]["status"] == "draft"

        assert await db["knowledge_entries"].count_documents(
            {"source.review_record_id": rid}
        ) == 1
        assert await db["knowledge_entry_revisions"].count_documents(
            {"entry_id": eid}
        ) == 1

    async def test_concurrent_promotion_creates_single_entry(self, promo_env):
        db = promo_env["db"]
        review_svc: ReviewService = promo_env["review_svc"]
        rid = await _create_record(review_svc, promo_env["symbol"])

        results = await asyncio.gather(
            *[
                review_svc.promote(rid, dict(PAYLOAD), actor=f"analyst-{i}")
                for i in range(4)
            ]
        )
        entry_ids = {r["entry"]["entry_id"] for r in results}
        assert len(entry_ids) == 1
        eid = entry_ids.pop()

        assert await db["knowledge_entries"].count_documents(
            {"source.review_record_id": rid}
        ) == 1
        assert await db["knowledge_entry_revisions"].count_documents(
            {"entry_id": eid}
        ) == 1
        record = await review_svc.get_review_record(rid)
        assert record["knowledge_entry_ids"] == [eid]
        assert record["status"] == "draft"
        entry = await promo_env["entry_svc"].get_entry(eid)
        assert entry["version"] == 1
        assert entry["review_status"] == "pending_review"

    async def test_repeat_promotion_does_not_downgrade_approved_entry(self, promo_env):
        db = promo_env["db"]
        review_svc: ReviewService = promo_env["review_svc"]
        entry_svc: KnowledgeEntryService = promo_env["entry_svc"]
        rid = await _create_record(review_svc, promo_env["symbol"])

        first = await review_svc.promote(rid, dict(PAYLOAD), actor="analyst-a")
        eid = first["entry"]["entry_id"]
        await review_svc.submit_review_record(rid, actor="analyst-a")
        await review_svc.approve_review_record(rid, actor="admin")
        approved = await entry_svc.approve_entry(eid, actor="admin")
        assert approved["review_status"] == "approved"

        again = await review_svc.promote(rid, dict(PAYLOAD), actor="analyst-b")
        assert again["entry"]["entry_id"] == eid
        assert again["entry"]["review_status"] == "approved"
        assert again["entry"]["version"] == 1
        assert again["review_record"]["status"] == "approved"
        assert again["review_record"]["knowledge_entry_ids"] == [eid]

        stored = await entry_svc.get_entry(eid)
        assert stored["review_status"] == "approved"
        assert stored["version"] == 1
        assert await db["knowledge_entry_revisions"].count_documents(
            {"entry_id": eid}
        ) == 1

    async def test_different_content_promotes_additional_entry(self, promo_env):
        db = promo_env["db"]
        review_svc: ReviewService = promo_env["review_svc"]
        rid = await _create_record(review_svc, promo_env["symbol"])

        first = await review_svc.promote(rid, dict(PAYLOAD), actor="analyst-a")
        eid1 = first["entry"]["entry_id"]
        other_payload = {
            **PAYLOAD,
            "lesson": "复盘经验：数据缺失导致判断偏差，应先补齐行情数据再下结论",
        }
        second = await review_svc.promote(rid, other_payload, actor="analyst-a")
        eid2 = second["entry"]["entry_id"]
        assert eid2 != eid1
        assert second["review_record"]["knowledge_entry_ids"] == [eid1, eid2]
        assert second["review_record"]["status"] == "draft"

        repeated = await review_svc.promote(rid, dict(PAYLOAD), actor="analyst-b")
        assert repeated["entry"]["entry_id"] == eid1
        assert repeated["review_record"]["knowledge_entry_ids"] == [eid1, eid2]

        assert await db["knowledge_entries"].count_documents(
            {"source.review_record_id": rid}
        ) == 2
        assert await db["knowledge_entry_revisions"].count_documents(
            {"entry_id": eid1}
        ) == 1
        assert await db["knowledge_entry_revisions"].count_documents(
            {"entry_id": eid2}
        ) == 1
