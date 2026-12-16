"""筛选→知识库打通：GET /api/screening/knowledge 返回已审核经验条目（真实 Mongo）。"""

import pytest

pytestmark = pytest.mark.requires_db

from app.data.knowledge import entries as kb_entries
from app.services.knowledge_entry_service import KnowledgeEntryService


async def test_screening_knowledge_endpoint_returns_approved_entries(real_mongo_db, authed_client, tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "KB_CHROMA_DIR", str(tmp_path / "kb_chroma"))
    kb_entries.reset_client()
    await real_mongo_db.knowledge_entries.delete_many({"tags": "screening-knowledge-test"})
    svc = KnowledgeEntryService()
    entry = await svc.create_entry(
        {
            "source": {
                "type": "verification",
                "symbol": "000001",
                "market": "CN",
                "as_of_date": "2026-09-30",
            },
            "lesson": "筛选高 ROE 低估值策略时先核对财报公告日，避免使用未披露数据。",
            "tags": ["screening-knowledge-test", "筛选"],
            "origin": "human",
        },
        actor="test",
        review_status="approved",
    )
    try:
        resp = await authed_client.get(
            "/api/screening/knowledge",
            params={"market": "CN", "limit": 5},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["count"] >= 1
        ids = [e["entry_id"] for e in data["entries"]]
        assert entry["entry_id"] in ids
        hit = next(e for e in data["entries"] if e["entry_id"] == entry["entry_id"])
        assert "财报公告日" in hit["lesson"]

        # 指定策略：无关键词命中时回退同市场已审核条目并标记 fallback
        resp2 = await authed_client.get(
            "/api/screening/knowledge",
            params={"strategy_id": "high_roe_low_val", "market": "CN", "limit": 5},
        )
        assert resp2.status_code == 200, resp2.text
        data2 = resp2.json()["data"]
        assert data2["count"] >= 1
    finally:
        await real_mongo_db.knowledge_entries.delete_many({"entry_id": entry["entry_id"]})
        kb_entries.reset_client()
        await real_mongo_db.knowledge_entry_revisions.delete_many({"entry_id": entry["entry_id"]})
