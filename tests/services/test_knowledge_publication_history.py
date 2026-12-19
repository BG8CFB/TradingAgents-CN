"""知识条目版本可见区间（publication_history）测试。

真实 MongoDB、真实服务调用，无 mock；清理只按本轮创建的 entry_id 定向删除。
覆盖：直发 approved、待审后人工通过、批准后多次编辑、手动失效、自动到期、
合并源、未批准失效不复活、旧 v>1 无 published_at 的起点回退与修订快照保留。
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.data.knowledge import entries as kb_entries
from app.services.knowledge_entry_service import (
    KnowledgeEntryService,
    KnowledgeStateError,
    KnowledgeValidationError,
    _today_str,
)

pytestmark = pytest.mark.requires_db


def _payload(**overrides) -> dict:
    data = {
        "source": {
            "type": "verification",
            "task_id": "task-history",
            "symbol": "000001",
            "market": "CN",
        },
        "scene": {"industry": "银行", "horizon": "short", "tags": ["历史"]},
        "attribution": {"category": "data_missing"},
        "lesson": "历史可见区间测试条目",
        "applicability": {"markets": ["CN"], "industries": ["银行"]},
        "valid_from": "2024-01-01",
        "valid_until": None,
        "confidence": 0.7,
        "tags": ["历史"],
        "origin": "human",
    }
    data.update(overrides)
    return data


@pytest.fixture
async def kb_env(real_mongo_db, tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "KB_CHROMA_DIR", str(tmp_path / "kb_chroma"))
    kb_entries.reset_client()
    db = real_mongo_db
    created: list[str] = []
    svc = KnowledgeEntryService()
    yield {"db": db, "svc": svc, "created": created}
    try:
        kb_entries.reset_client()
    finally:
        if created:
            await db["knowledge_injection_logs"].delete_many(
                {"entry_ids": {"$in": created}}
            )
            await db["knowledge_entry_revisions"].delete_many(
                {"entry_id": {"$in": created}}
            )
            await db["knowledge_entries"].delete_many({"entry_id": {"$in": created}})


async def _create(env, **overrides) -> dict:
    entry = await env["svc"].create_entry(_payload(**overrides), actor="tester")
    env["created"].append(entry["entry_id"])
    return entry


async def _raw(env, entry_id: str) -> dict:
    doc = await env["db"]["knowledge_entries"].find_one({"entry_id": entry_id})
    assert doc is not None
    return doc


def _assert_shanghai_iso(value: str) -> None:
    assert datetime.fromisoformat(value).utcoffset() == timedelta(hours=8)


class TestPublicationHistory:
    async def test_direct_approved_edit_uses_created_at_start(self, kb_env):
        svc = kb_env["svc"]
        entry = await _create(kb_env, review_status="approved", lesson="直发v1")
        eid = entry["entry_id"]
        raw1 = await _raw(kb_env, eid)
        assert raw1.get("published_at") is None
        assert raw1["publication_history"] == []
        created_at = raw1["created_at"]

        updated = await svc.update_entry(eid, {"lesson": "直发改v2"}, actor="u1")
        assert "publication_history" not in updated
        raw2 = await _raw(kb_env, eid)
        published_at = raw2["published_at"]
        assert updated["published_at"] == published_at
        _assert_shanghai_iso(published_at)
        assert raw2["publication_history"] == [
            {"version": 1, "from_at": created_at, "until_at": published_at}
        ]

        revisions = await svc.get_revisions(eid)
        assert [r["version"] for r in revisions] == [1, 2]
        assert revisions[0]["snapshot"]["lesson"] == "直发v1"
        assert revisions[1]["snapshot"]["lesson"] == "直发改v2"
        assert all("publication_history" not in r["snapshot"] for r in revisions)

    async def test_manual_approval_starts_at_reviewed_at(self, kb_env):
        svc = kb_env["svc"]
        entry = await _create(kb_env, lesson="待审条目")
        eid = entry["entry_id"]
        await svc.submit_entry(eid, actor="tester")
        approved = await svc.approve_entry(eid, actor="admin")
        assert approved["review_status"] == "approved"
        raw1 = await _raw(kb_env, eid)
        assert "published_at" not in raw1
        reviewed_at = raw1["reviewed_at"]
        assert reviewed_at
        _assert_shanghai_iso(reviewed_at)

        updated = await svc.update_entry(eid, {"lesson": "审核后编辑"}, actor="u2")
        raw2 = await _raw(kb_env, eid)
        published_at = raw2["published_at"]
        assert published_at == updated["updated_at"]
        assert raw2["publication_history"] == [
            {"version": 1, "from_at": reviewed_at, "until_at": published_at}
        ]

    async def test_multiple_edits_after_approval_are_adjacent(self, kb_env):
        svc = kb_env["svc"]
        entry = await _create(kb_env, lesson="多次编辑v1")
        eid = entry["entry_id"]
        await svc.submit_entry(eid, actor="tester")
        await svc.approve_entry(eid, actor="admin")
        reviewed_at = (await _raw(kb_env, eid))["reviewed_at"]

        await svc.update_entry(eid, {"lesson": "多次编辑v2"}, actor="u1")
        p1 = (await _raw(kb_env, eid))["published_at"]
        await svc.update_entry(eid, {"lesson": "多次编辑v3"}, actor="u2")
        raw3 = await _raw(kb_env, eid)
        p2 = raw3["published_at"]

        history = raw3["publication_history"]
        assert history == [
            {"version": 1, "from_at": reviewed_at, "until_at": p1},
            {"version": 2, "from_at": p1, "until_at": p2},
        ]
        assert history[0]["until_at"] == history[1]["from_at"] == p1
        assert history[1]["until_at"] == p2 == raw3["published_at"]
        assert raw3["version"] == 3

        revisions = await svc.get_revisions(eid)
        assert [r["version"] for r in revisions] == [1, 2, 3]
        assert [r["snapshot"]["lesson"] for r in revisions] == [
            "多次编辑v1",
            "多次编辑v2",
            "多次编辑v3",
        ]
        assert all("publication_history" not in r["snapshot"] for r in revisions)

    async def test_manual_expire_archives_approved_only(self, kb_env):
        svc = kb_env["svc"]
        entry = await _create(kb_env, review_status="approved", lesson="批准后失效")
        eid = entry["entry_id"]
        created_at = (await _raw(kb_env, eid))["created_at"]
        expired = await svc.expire_entry(eid, actor="admin", reason="证据失效")
        assert expired["review_status"] == "expired"
        assert "publication_history" not in expired
        raw = await _raw(kb_env, eid)
        assert raw["publication_history"] == [
            {"version": 1, "from_at": created_at, "until_at": raw["updated_at"]}
        ]

        again = await svc.expire_entry(eid, actor="admin")
        assert again["review_status"] == "expired"
        assert len((await _raw(kb_env, eid))["publication_history"]) == 1

        draft = await _create(kb_env, lesson="草稿失效")
        did = draft["entry_id"]
        d_expired = await svc.expire_entry(did, actor="admin")
        assert d_expired["review_status"] == "expired"
        raw_d = await _raw(kb_env, did)
        assert raw_d["publication_history"] == []
        assert "published_at" not in raw_d

    async def test_pending_expire_does_not_resurrect_or_archive(self, kb_env):
        svc = kb_env["svc"]
        entry = await _create(kb_env, lesson="待审失效")
        eid = entry["entry_id"]
        await svc.submit_entry(eid, actor="tester")
        expired = await svc.expire_entry(eid, actor="admin")
        assert expired["review_status"] == "expired"
        with pytest.raises(KnowledgeStateError):
            await svc.approve_entry(eid, actor="admin")
        raw = await _raw(kb_env, eid)
        assert raw["review_status"] == "expired"
        assert raw["publication_history"] == []
        revisions = await svc.get_revisions(eid)
        assert [r["version"] for r in revisions] == [1]
        assert "publication_history" not in revisions[0]["snapshot"]

    async def test_merge_archives_approved_source_and_increments_target(self, kb_env):
        svc = kb_env["svc"]
        source = await _create(kb_env, review_status="approved", lesson="合并源")
        target = await _create(kb_env, review_status="approved", lesson="合并目标")
        sid, tid = source["entry_id"], target["entry_id"]
        source_created = (await _raw(kb_env, sid))["created_at"]
        await kb_env["db"]["knowledge_entries"].update_one(
            {"entry_id": tid}, {"$set": {"citation_count": 5}}
        )
        await svc.record_injection(
            task_id="hist-t1", entry_ids=[sid], scores=[0.9], injected_chars=10
        )
        await svc.record_injection(
            task_id="hist-t2", entry_ids=[sid], scores=[0.8], injected_chars=10
        )
        result = await svc.merge_entry(sid, tid, actor="admin")
        assert result["source"]["review_status"] == "merged"
        raw_s = await _raw(kb_env, sid)
        raw_t = await _raw(kb_env, tid)
        assert raw_s["publication_history"] == [
            {
                "version": 1,
                "from_at": source_created,
                "until_at": raw_s["updated_at"],
            }
        ]
        assert raw_t["citation_count"] == 7
        assert raw_t["publication_history"] == []

        again = await svc.merge_entry(sid, tid, actor="admin")
        assert again["source"]["review_status"] == "merged"
        assert len((await _raw(kb_env, sid))["publication_history"]) == 1

    async def test_merge_non_approved_source_not_archived(self, kb_env):
        svc = kb_env["svc"]
        source = await _create(kb_env, lesson="未批准源")
        target = await _create(kb_env, review_status="approved", lesson="合并目标")
        sid, tid = source["entry_id"], target["entry_id"]
        result = await svc.merge_entry(sid, tid, actor="admin")
        assert result["source"]["review_status"] == "merged"
        raw_s = await _raw(kb_env, sid)
        raw_t = await _raw(kb_env, tid)
        assert raw_s["publication_history"] == []
        assert raw_t["publication_history"] == []
        assert raw_t["citation_count"] == 0

    async def test_expire_due_archives_only_approved(self, kb_env):
        svc = kb_env["svc"]
        approved = await _create(
            kb_env,
            review_status="approved",
            lesson="到期批准",
            valid_from="1989-12-31",
            valid_until="1990-01-01",
        )
        unapproved = await _create(
            kb_env,
            lesson="到期未批准",
            valid_from="1989-12-31",
            valid_until="1990-01-01",
        )
        aid, uid = approved["entry_id"], unapproved["entry_id"]
        created_at = (await _raw(kb_env, aid))["created_at"]
        n = await svc.expire_due(as_of="1990-01-02")
        assert n >= 1
        raw_a = await _raw(kb_env, aid)
        assert raw_a["review_status"] == "expired"
        assert raw_a["publication_history"] == [
            {"version": 1, "from_at": created_at, "until_at": raw_a["updated_at"]}
        ]
        raw_u = await _raw(kb_env, uid)
        assert raw_u["review_status"] == "draft"
        assert raw_u["publication_history"] == []

    async def test_legacy_v_gt_1_without_published_at_uses_max_updated_at(
        self, kb_env
    ):
        svc = kb_env["svc"]
        entry = await _create(kb_env, review_status="approved", lesson="旧版v2")
        eid = entry["entry_id"]
        await kb_env["db"]["knowledge_entries"].update_one(
            {"entry_id": eid},
            {
                "$set": {
                    "version": 2,
                    "created_at": "2024-01-01T00:00:00+08:00",
                    "reviewed_at": "2025-01-01T00:00:00+08:00",
                    "updated_at": "2025-06-01T00:00:00+08:00",
                }
            },
        )
        await svc.update_entry(eid, {"lesson": "旧版后编辑"}, actor="u1")
        raw = await _raw(kb_env, eid)
        history = raw["publication_history"]
        assert history[0]["version"] == 2
        assert history[0]["from_at"] == "2025-06-01T00:00:00+08:00"
        assert history[0]["until_at"] == raw["published_at"]

        second = await _create(kb_env, review_status="approved", lesson="旧版审核较晚")
        sid = second["entry_id"]
        await kb_env["db"]["knowledge_entries"].update_one(
            {"entry_id": sid},
            {
                "$set": {
                    "version": 2,
                    "created_at": "2024-01-01T00:00:00+08:00",
                    "reviewed_at": "2025-07-01T00:00:00+08:00",
                    "updated_at": "2025-06-01T00:00:00+08:00",
                }
            },
        )
        await svc.expire_entry(sid, actor="admin")
        raw_s = await _raw(kb_env, sid)
        assert raw_s["publication_history"] == [
            {
                "version": 2,
                "from_at": "2025-07-01T00:00:00+08:00",
                "until_at": raw_s["updated_at"],
            }
        ]


class TestPublicationFixes:
    async def test_legacy_metadata_updates_freeze_lower_bound_and_replay(self, kb_env):
        svc, db = kb_env["svc"], kb_env["db"]
        legacy = await _create(
            kb_env, review_status="approved", lesson="旧版v2 正文 止损 纪律"
        )
        eid = legacy["entry_id"]
        other = await _create(kb_env, review_status="approved", lesson="冲突对手")
        oid = other["entry_id"]
        await db["knowledge_entries"].update_one(
            {"entry_id": eid},
            {
                "$set": {
                    "version": 2,
                    "created_at": "2024-01-01T00:00:00+08:00",
                    "reviewed_at": "2025-01-01T00:00:00+08:00",
                    "updated_at": "2025-06-01T00:00:00+08:00",
                }
            },
        )
        await db["knowledge_entry_revisions"].update_one(
            {"entry_id": eid, "version": 1},
            {
                "$set": {
                    "version": 2,
                    "snapshot.created_at": "2024-01-01T00:00:00+08:00",
                }
            },
        )
        before = await svc.search_entries("旧版v2 正文 止损 纪律", as_of="2025-07-01")
        assert [e["entry_id"] for e in before["entries"]] == [eid]

        await svc.mark_conflict(eid, oid, actor="admin")
        raw = await _raw(kb_env, eid)
        assert raw["published_at"] == "2025-06-01T00:00:00+08:00"
        assert raw["updated_at"] != "2025-06-01T00:00:00+08:00"
        after_conflict = await svc.search_entries(
            "旧版v2 正文 止损 纪律", as_of="2025-07-01"
        )
        assert [e["entry_id"] for e in after_conflict["entries"]] == [eid]
        assert after_conflict["entries"][0]["version"] == 2

        updated = await svc.update_entry(
            eid, {"lesson": "旧版v3 正文 加仓 止盈"}, actor="u1"
        )
        assert updated["version"] == 3
        raw2 = await _raw(kb_env, eid)
        assert raw2["publication_history"] == [
            {
                "version": 2,
                "from_at": "2025-06-01T00:00:00+08:00",
                "until_at": raw2["published_at"],
            }
        ]
        replay = await svc.search_entries("旧版v2 正文 止损 纪律", as_of="2025-07-01")
        assert len(replay["entries"]) == 1
        assert replay["entries"][0]["version"] == 2
        assert replay["entries"][0]["lesson"] == "旧版v2 正文 止损 纪律"
        current = await svc.search_entries("旧版v3 正文 加仓 止盈")
        assert [e["entry_id"] for e in current["entries"]] == [eid]
        assert current["entries"][0]["version"] == 3

    async def test_legacy_merge_target_freezes_lower_bound_and_keeps_citations(
        self, kb_env
    ):
        svc, db = kb_env["svc"], kb_env["db"]
        source = await _create(kb_env, review_status="approved", lesson="合并源条目 引用")
        target = await _create(
            kb_env, review_status="approved", lesson="旧版合并目标 回放"
        )
        sid, tid = source["entry_id"], target["entry_id"]
        await db["knowledge_entries"].update_one(
            {"entry_id": tid},
            {
                "$set": {
                    "version": 2,
                    "created_at": "2024-01-01T00:00:00+08:00",
                    "reviewed_at": "2025-01-01T00:00:00+08:00",
                    "updated_at": "2025-06-01T00:00:00+08:00",
                    "citation_count": 5,
                }
            },
        )
        await svc.record_injection(
            task_id="hist-m1", entry_ids=[sid], scores=[0.9], injected_chars=10
        )
        result = await svc.merge_entry(sid, tid, actor="admin")
        assert result["target"]["citation_count"] == 6
        raw_t = await _raw(kb_env, tid)
        assert raw_t["citation_count"] == 6
        assert raw_t["published_at"] == "2025-06-01T00:00:00+08:00"
        found = await svc.search_entries("旧版合并目标 回放", as_of="2025-07-01")
        assert [e["entry_id"] for e in found["entries"]] == [tid]
        assert found["entries"][0]["version"] == 2

    async def test_approve_updates_revision_snapshot_without_new_version(self, kb_env):
        svc = kb_env["svc"]
        entry = await _create(kb_env, lesson="批准快照 待审条目")
        eid = entry["entry_id"]
        assert (await svc.search_entries("批准快照 待审条目"))["entries"] == []
        await svc.submit_entry(eid, actor="tester")
        assert (await svc.search_entries("批准快照 待审条目"))["entries"] == []

        approved = await svc.approve_entry(eid, actor="admin")
        raw = await _raw(kb_env, eid)
        revisions = await svc.get_revisions(eid)
        assert [r["version"] for r in revisions] == [1]
        assert revisions[0]["actor"] == "tester"
        revision_created_at = revisions[0]["created_at"]
        assert revision_created_at
        snap = revisions[0]["snapshot"]
        assert snap["review_status"] == "approved"
        assert snap["reviewed_by"] == "admin"
        assert snap["reviewed_at"] == raw["reviewed_at"] == approved["reviewed_at"]
        assert snap["updated_at"] == raw["updated_at"]
        after = await svc.search_entries("批准快照 待审条目")
        assert [e["entry_id"] for e in after["entries"]] == [eid]
        assert after["entries"][0]["version"] == 1

        await svc.update_entry(eid, {"lesson": "批准快照 编辑后"}, actor="u1")
        revisions2 = await svc.get_revisions(eid)
        assert [r["version"] for r in revisions2] == [1, 2]
        assert revisions2[0]["created_at"] == revision_created_at
        assert revisions2[0]["snapshot"]["review_status"] == "approved"
        assert revisions2[0]["snapshot"]["reviewed_at"] == raw["reviewed_at"]

    async def test_search_invalid_as_of_raises_validation_error(self, kb_env):
        with pytest.raises(KnowledgeValidationError):
            await kb_env["svc"].search_entries("任意", as_of="not-a-date")


def test_today_str_uses_shanghai_date():
    assert _today_str() == datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
