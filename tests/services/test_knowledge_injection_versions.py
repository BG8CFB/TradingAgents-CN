"""知识注入版本冻结测试（真实 MongoDB I/O，无 mock 库）。

覆盖：
- 注入时记录 entry_versions / entry_previews，条目改版后 build_experience_refs 仍返回注入时内容；
- 兼容旧调用（仅传 entry_ids/scores）时由数据层补全并冻结版本与 160 字预览；
- 多条条目顺序对齐、多任务互不串入、长 lesson 预览按 160 字截断；
- 旧日志缺快照时按 as_of 回放历史修订，取不到历史则不展示后来正文。
"""

import time
import uuid
from datetime import datetime, timezone

import pytest

from app.data.knowledge import entries as kb_entries
from app.services.knowledge_entry_service import KnowledgeEntryService

pytestmark = pytest.mark.requires_db

FAKE_SYMBOL = "999752"


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _payload(lesson: str) -> dict:
    return {
        "source": {
            "type": "verification",
            "task_id": "task-inj-ver",
            "symbol": FAKE_SYMBOL,
            "market": "CN",
        },
        "scene": {"industry": "银行", "horizon": "short", "tags": ["注入版本"]},
        "attribution": {"category": "data_missing"},
        "lesson": lesson,
        "applicability": {"markets": ["CN"], "industries": ["银行"]},
        "valid_from": "2024-01-01",
        "valid_until": None,
        "confidence": 0.7,
        "tags": ["注入版本"],
        "origin": "human",
    }


@pytest.fixture
async def inj_env(real_mongo_db):
    db = real_mongo_db
    svc = KnowledgeEntryService()
    created: list = []
    task_ids: list = []

    async def new_task() -> str:
        task_id = _uid("test-inj")
        task_ids.append(task_id)
        return task_id

    async def new_entry(lesson: str) -> dict:
        entry = await svc.create_entry(
            _payload(lesson), actor="tester", review_status="approved"
        )
        # 固定场景中的直接发布条目在 12 月 17 日已可见，避免依赖运行测试的日期。
        await db["knowledge_entries"].update_one(
            {"entry_id": entry["entry_id"]},
            {"$set": {"created_at": "2026-12-17T09:30:00+08:00"}},
        )
        created.append(entry["entry_id"])
        return entry

    yield {
        "db": db,
        "svc": svc,
        "new_task": new_task,
        "new_entry": new_entry,
    }

    if task_ids:
        await db["knowledge_injection_logs"].delete_many({"task_id": {"$in": task_ids}})
    if created:
        await db["knowledge_entry_revisions"].delete_many(
            {"entry_id": {"$in": created}}
        )
        await db["knowledge_entries"].delete_many({"entry_id": {"$in": created}})


class TestKnowledgeInjectionVersions:
    async def test_incomplete_snapshot_uses_injection_cutoff(self, inj_env):
        """旧调用只传部分字段时，不能把后来版本正文配给旧版本号。"""
        svc = inj_env["svc"]
        entry = await inj_env["new_entry"]("历史版A")
        eid = entry["entry_id"]
        cutoff = datetime.now(timezone.utc).isoformat()
        await svc.update_entry(eid, {"lesson": "修订版B"}, actor="tester")
        for versions in (None, [1]):
            task = await inj_env["new_task"]()
            record = await svc.record_injection(
                task_id=task, entry_ids=[eid], as_of=cutoff, entry_versions=versions
            )
            assert record["entry_versions"] == [1]
            assert record["entry_previews"] == ["历史版A"]
            assert kb_entries.build_experience_refs(task) == [
                {"entry_id": eid, "summary": "历史版A", "version": 1}
            ]

        for bad_date in ("2000-01-01", "invalid"):
            task = await inj_env["new_task"]()
            record = await svc.record_injection(task_id=task, entry_ids=[eid], as_of=bad_date)
            assert record["entry_previews"] == [""]
            assert record["entry_versions"] == [0]
            assert not kb_entries.build_experience_refs(task)[0]["summary"]

    async def test_injected_version_and_preview_frozen_after_edit(self, inj_env):
        db = inj_env["db"]
        svc = inj_env["svc"]
        task_id = await inj_env["new_task"]()
        entry = await inj_env["new_entry"]("经验A：原始正文")
        eid = entry["entry_id"]

        log = kb_entries.record_injection(
            task_id=task_id,
            entry_ids=[eid],
            scores=[0.9],
            injected_chars=20,
            symbol=FAKE_SYMBOL,
            as_of="2026-12-17",
            agent_key="market-analyst",
            entry_versions=[1],
            entry_previews=["经验A：原始正文"],
        )
        assert log is not None
        assert log["entry_versions"] == [1]
        assert log["entry_previews"] == ["经验A：原始正文"]

        await svc.update_entry(eid, {"lesson": "经验B：改版后的正文"}, actor="u1")
        raw = await db["knowledge_entries"].find_one({"entry_id": eid})
        assert raw["lesson"] == "经验B：改版后的正文"
        assert raw["version"] == 2

        logged = await db["knowledge_injection_logs"].find_one(
            {"task_id": task_id}, {"_id": 0}
        )
        assert logged["entry_versions"] == [1]
        assert logged["entry_previews"] == ["经验A：原始正文"]

        refs = kb_entries.build_experience_refs(task_id)
        assert refs == [
            {"entry_id": eid, "summary": "经验A：原始正文", "version": 1}
        ]

    async def test_service_backward_compatible_and_long_preview_truncated(
        self, inj_env
    ):
        db = inj_env["db"]
        svc = inj_env["svc"]
        task_id = await inj_env["new_task"]()
        long_lesson = "长" * 200
        entry = await inj_env["new_entry"](long_lesson)
        eid = entry["entry_id"]

        # 旧调用方式：只传 entry_ids/scores，数据层自动补全并冻结
        doc = await svc.record_injection(
            task_id=task_id,
            entry_ids=[eid],
            scores=[0.8],
            injected_chars=10,
            symbol=FAKE_SYMBOL,
            as_of="2026-12-17",
        )
        assert doc is not None
        assert doc["entry_versions"] == [1]
        assert doc["entry_previews"] == [long_lesson[:160]]
        assert len(doc["entry_previews"][0]) == 160

        # 显式传入超过 160 字的预览同样截断
        task_id2 = await inj_env["new_task"]()
        entry2 = await inj_env["new_entry"]("甲乙丙" * 100)
        doc2 = await svc.record_injection(
            task_id=task_id2,
            entry_ids=[entry2["entry_id"]],
            scores=[0.7],
            injected_chars=10,
            symbol=FAKE_SYMBOL,
            as_of="2026-12-17",
            entry_versions=[1],
            entry_previews=["甲乙丙" * 100],
        )
        assert doc2 is not None
        assert len(doc2["entry_previews"][0]) == 160
        assert doc2["entry_previews"][0] == ("甲乙丙" * 100)[:160]

        await svc.update_entry(eid, {"lesson": "改版正文"}, actor="u1")
        refs = kb_entries.build_experience_refs(task_id)
        assert refs == [
            {"entry_id": eid, "summary": long_lesson[:160], "version": 1}
        ]
        assert len(refs[0]["summary"]) == 160

    async def test_multi_entry_alignment_and_task_isolation(self, inj_env):
        svc = inj_env["svc"]
        task1 = await inj_env["new_task"]()
        task2 = await inj_env["new_task"]()
        e1 = await inj_env["new_entry"]("第一条经验")
        e2 = await inj_env["new_entry"]("第二条经验")
        e3 = await inj_env["new_entry"]("第三条经验")

        await svc.update_entry(e2["entry_id"], {"lesson": "第二条经验已改"}, actor="u1")

        doc = await svc.record_injection(
            task_id=task1,
            entry_ids=[e1["entry_id"], e2["entry_id"]],
            scores=[0.9, 0.8],
            injected_chars=30,
            symbol=FAKE_SYMBOL,
            as_of="2026-12-17",
            entry_versions=[1, 2],
            entry_previews=["第一条经验", "第二条经验已改"],
        )
        assert doc is not None
        assert doc["entry_versions"] == [1, 2]
        assert doc["entry_previews"] == ["第一条经验", "第二条经验已改"]

        await svc.record_injection(
            task_id=task2,
            entry_ids=[e3["entry_id"]],
            scores=[0.6],
            injected_chars=10,
            symbol=FAKE_SYMBOL,
            as_of="2026-12-17",
        )

        await svc.update_entry(e1["entry_id"], {"lesson": "第一条经验已改"}, actor="u2")

        refs1 = kb_entries.build_experience_refs(task1)
        assert refs1 == [
            {"entry_id": e1["entry_id"], "summary": "第一条经验", "version": 1},
            {"entry_id": e2["entry_id"], "summary": "第二条经验已改", "version": 2},
        ]
        refs2 = kb_entries.build_experience_refs(task2)
        assert refs2 == [
            {"entry_id": e3["entry_id"], "summary": "第三条经验", "version": 1}
        ]

    async def test_legacy_log_replays_as_of_and_hides_unresolvable_future(
        self, inj_env
    ):
        db = inj_env["db"]
        svc = inj_env["svc"]

        task_replay = await inj_env["new_task"]()
        entry = await inj_env["new_entry"]("旧版内容A")
        eid = entry["entry_id"]
        legacy_as_of = datetime.now(timezone.utc).isoformat()
        await svc.update_entry(eid, {"lesson": "新版内容B"}, actor="u1")
        await db["knowledge_injection_logs"].insert_one(
            {
                "task_id": task_replay,
                "agent_key": "legacy",
                "symbol": FAKE_SYMBOL,
                "as_of": legacy_as_of,
                "entry_ids": [eid],
                "scores": [0.9],
                "injected_chars": 10,
                "created_at": legacy_as_of,
                "created_ts": time.time(),
            }
        )
        refs = kb_entries.build_experience_refs(task_replay)
        assert refs == [{"entry_id": eid, "summary": "旧版内容A", "version": 1}]

        task_missing = await inj_env["new_task"]()
        later = await inj_env["new_entry"]("后来才有的内容C")
        await db["knowledge_injection_logs"].insert_one(
            {
                "task_id": task_missing,
                "agent_key": "legacy",
                "symbol": FAKE_SYMBOL,
                "as_of": "2000-01-01",
                "entry_ids": [later["entry_id"]],
                "scores": [0.5],
                "injected_chars": 5,
                "created_at": "2000-01-01T00:00:00+00:00",
                "created_ts": time.time(),
            }
        )
        refs_missing = kb_entries.build_experience_refs(task_missing)
        assert refs_missing == [
            {"entry_id": later["entry_id"], "summary": "", "version": None}
        ]

    async def test_report_hides_misaligned_and_conflicting_snapshots(self, inj_env):
        """同一任务的多次注入仍按首次顺序去重，快照冲突不能当作首次版本的成绩。"""
        task = await inj_env["new_task"]()
        await inj_env["db"].knowledge_injection_logs.insert_many([
            {"task_id": task, "created_ts": 1, "entry_ids": ["a", "b"],
             "entry_versions": [1, 1], "entry_previews": ["旧版", "稳定"]},
            {"task_id": task, "created_ts": 2, "entry_ids": ["a", "b"],
             "entry_versions": [2, 1], "entry_previews": ["新版", "稳定"]},
            {"task_id": task, "created_ts": 3, "entry_ids": ["c", "d"],
             "entry_versions": [1, 1], "entry_previews": ["不能确定是哪一条"]},
        ])
        assert kb_entries.build_experience_refs(task) == [
            {"entry_id": "a", "summary": "", "version": None},
            {"entry_id": "b", "summary": "稳定", "version": 1},
            {"entry_id": "c", "summary": "", "version": None},
            {"entry_id": "d", "summary": "", "version": None},
        ]
