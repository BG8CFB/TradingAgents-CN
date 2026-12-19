"""经验知识条目服务测试（真实 MongoDB + 临时目录真实 Chroma，无 mock 库）。

覆盖：生命周期（草稿→待审→通过/驳回/重开/过期/合并/冲突）、版本修订、
过滤查询、search_entries as-of 防前视（之后创建/之后生效/已过期排除）、
语义检索（真实 Chroma 向量 + where 过滤）、embedding 不可用降级关键词、
注入长度控制、注入日志记录与效果评估空数据集。
"""

import math
from datetime import datetime, timezone

import pytest

from app.data.knowledge import entries as kb_entries
from app.data.knowledge.util import parse_publish_ts
from app.models.verification import today_shanghai
from app.services.knowledge_entry_service import (
    KnowledgeEntryService,
    KnowledgeStateError,
    KnowledgeValidationError,
)

pytestmark = pytest.mark.requires_db

COLLECTIONS = (
    "knowledge_entries",
    "knowledge_entry_revisions",
    "knowledge_injection_logs",
)


def _iso_utc(date_str: str) -> str:
    """YYYY-MM-DD → UTC ISO 时间串（00:00:00+00:00）。"""
    return datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc).isoformat()


def _payload(**overrides) -> dict:
    data = {
        "source": {
            "type": "verification",
            "task_id": "task-1",
            "verification_id": "vt-1",
            "symbol": "000001",
            "market": "CN",
            "as_of_date": "2024-01-05",
        },
        "scene": {
            "market_regime": "震荡",
            "industry": "银行",
            "horizon": "short",
            "strategy": "趋势",
            "tags": ["银行", "复盘"],
        },
        "attribution": {"category": "data_missing", "sub_category": "财报缺失", "detail": "财报滞后"},
        "lesson": "复盘教训：数据缺失导致估值判断偏差，需先校验数据完整性",
        "applicability": {"markets": ["CN"], "industries": ["银行"], "horizons": ["short"], "strategies": []},
        "valid_from": "2024-01-06",
        "valid_until": None,
        "confidence": 0.7,
        "tags": ["复盘", "数据缺失"],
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
    for coll in COLLECTIONS:
        await db[coll].delete_many({})
    svc = KnowledgeEntryService()
    yield {"db": db, "svc": svc}
    try:
        kb_entries.clear_index()
    finally:
        kb_entries.reset_client()
    for coll in COLLECTIONS:
        await db[coll].delete_many({})


async def _create(svc: KnowledgeEntryService, **overrides):
    return await svc.create_entry(_payload(**overrides), actor="tester")


async def _create_approved(svc: KnowledgeEntryService, **overrides):
    payload = _payload(**overrides)
    payload["review_status"] = "approved"
    return await svc.create_entry(payload, actor="tester")


async def _set_created(db, entry_id: str, date_str: str) -> None:
    ts = parse_publish_ts(_iso_utc(date_str))
    await db["knowledge_entries"].update_one(
        {"entry_id": entry_id},
        {"$set": {"created_at": _iso_utc(date_str), "created_ts": ts}},
    )


# ============================================================================
# 生命周期与版本
# ============================================================================


class TestLifecycle:
    async def test_draft_submit_approve_and_revisions(self, kb_env):
        svc, db = kb_env["svc"], kb_env["db"]
        entry = await _create(svc)
        eid = entry["entry_id"]
        assert eid.startswith("kb-")
        assert entry["review_status"] == "draft"
        assert entry["version"] == 1
        assert entry["origin"] == "human"
        assert entry["citation_count"] == 0
        assert entry["conflict_with"] == []
        assert entry["superseded_by"] is None

        revisions = await svc.get_revisions(eid)
        assert len(revisions) == 1
        assert revisions[0]["version"] == 1
        assert revisions[0]["snapshot"]["lesson"] == entry["lesson"]

        # 草稿不可直接 approve
        with pytest.raises(KnowledgeStateError):
            await svc.approve_entry(eid, actor="admin")

        submitted = await svc.submit_entry(eid, actor="tester")
        assert submitted["review_status"] == "pending_review"
        # 幂等提交
        again = await svc.submit_entry(eid, actor="tester")
        assert again["review_status"] == "pending_review"

        approved = await svc.approve_entry(eid, actor="admin")
        assert approved["review_status"] == "approved"
        assert approved["reviewed_by"] == "admin"
        assert approved["reviewed_at"]
        # 已通过不可再 approve/reject/expire 之外的非法流转
        with pytest.raises(KnowledgeStateError):
            await svc.reject_entry(eid, actor="admin")
        with pytest.raises(KnowledgeStateError):
            await svc.reopen_entry(eid, actor="admin")

    async def test_reject_and_reopen_flow(self, kb_env):
        svc = kb_env["svc"]
        entry = await _create(svc)
        eid = entry["entry_id"]
        await svc.submit_entry(eid, actor="tester")
        rejected = await svc.reject_entry(eid, actor="admin", comment="证据不足")
        assert rejected["review_status"] == "rejected"
        assert rejected["reviewed_by"] == "admin"
        with pytest.raises(KnowledgeStateError):
            await svc.approve_entry(eid, actor="admin")

        reopened = await svc.reopen_entry(eid, actor="admin")
        assert reopened["review_status"] == "draft"
        assert reopened["reviewed_by"] is None

        updated = await svc.update_entry(eid, {"lesson": "补充证据后的复盘教训"}, actor="tester")
        assert updated["version"] == 2
        await svc.submit_entry(eid, actor="tester")
        approved = await svc.approve_entry(eid, actor="admin")
        assert approved["review_status"] == "approved"
        assert approved["version"] == 2

    async def test_update_increments_version_and_writes_snapshots(self, kb_env):
        svc = kb_env["svc"]
        entry = await _create(svc)
        eid = entry["entry_id"]
        # 空 patch 不递增版本
        same = await svc.update_entry(eid, {}, actor="u1")
        assert same["version"] == 1

        v2 = await svc.update_entry(
            eid, {"lesson": "新版教训：规则缺陷导致误判", "confidence": 0.9}, actor="u1"
        )
        assert v2["version"] == 2
        assert v2["confidence"] == 0.9
        assert v2["lesson"] == "新版教训：规则缺陷导致误判"

        v3 = await svc.update_entry(eid, {"tags": ["规则", "复盘"]}, actor="u2")
        assert v3["version"] == 3

        revisions = await svc.get_revisions(eid)
        assert [r["version"] for r in revisions] == [1, 2, 3]
        assert revisions[0]["snapshot"]["lesson"] == entry["lesson"]
        assert revisions[1]["snapshot"]["lesson"] == "新版教训：规则缺陷导致误判"
        assert revisions[1]["actor"] == "u1"
        assert revisions[2]["snapshot"]["tags"] == ["规则", "复盘"]
        assert revisions[2]["actor"] == "u2"

        # 有效期窗口校验
        with pytest.raises(KnowledgeValidationError):
            await svc.update_entry(
                eid, {"valid_from": "2024-05-01", "valid_until": "2024-04-01"}, actor="u1"
            )

    async def test_expire_manual_and_due(self, kb_env):
        svc = kb_env["svc"]
        e1 = await _create_approved(svc, lesson="手动失效测试")
        await svc.expire_entry(e1["entry_id"], actor="admin", reason="证据失效")
        got = await svc.get_entry(e1["entry_id"])
        assert got["review_status"] == "expired"
        # 幂等
        again = await svc.expire_entry(e1["entry_id"], actor="admin")
        assert again["review_status"] == "expired"

        e2 = await _create_approved(
            svc,
            lesson="到期失效测试",
            valid_from="2023-01-01",
            valid_until="2024-01-01",
            review_status="approved",
        )
        assert e2["review_status"] == "approved"
        n = await svc.expire_due(as_of="2024-06-01")
        assert n == 1
        got2 = await svc.get_entry(e2["entry_id"])
        assert got2["review_status"] == "expired"

    async def test_merge_transfers_citations_and_supersedes(self, kb_env):
        svc = kb_env["svc"]
        src = await _create_approved(svc, lesson="源条目：规则缺陷")
        tgt = await _create_approved(svc, lesson="目标条目：规则缺陷汇总")
        sid, tid = src["entry_id"], tgt["entry_id"]
        await svc.record_injection(task_id="t1", entry_ids=[sid], scores=[0.9], injected_chars=10)
        await svc.record_injection(task_id="t2", entry_ids=[sid], scores=[0.8], injected_chars=10)
        await svc.record_injection(task_id="t3", entry_ids=[tid], scores=[0.7], injected_chars=10)
        assert (await svc.get_entry(sid))["citation_count"] == 2
        assert (await svc.get_entry(tid))["citation_count"] == 1

        result = await svc.merge_entry(sid, tid, actor="admin")
        assert result["source"]["review_status"] == "merged"
        assert result["source"]["superseded_by"] == tid
        assert result["source"]["citation_count"] == 0
        assert result["target"]["citation_count"] == 3
        # citation 已转移，后续查询目标条目保持 3
        assert (await svc.get_entry(tid))["citation_count"] == 3
        # 已合并条目不可编辑/不可再合并到别处
        with pytest.raises(KnowledgeStateError):
            await svc.update_entry(sid, {"lesson": "改"}, actor="admin")
        tgt2 = await _create_approved(svc, lesson="另一个目标")
        with pytest.raises(KnowledgeStateError):
            await svc.merge_entry(sid, tgt2["entry_id"], actor="admin")
        # 自合并非法
        with pytest.raises(KnowledgeValidationError):
            await svc.merge_entry(tid, tid, actor="admin")

    async def test_conflict_marking_is_bidirectional(self, kb_env):
        svc = kb_env["svc"]
        a = await _create_approved(svc, lesson="冲突条目A")
        b = await _create_approved(svc, lesson="冲突条目B")
        aid, bid = a["entry_id"], b["entry_id"]
        res = await svc.mark_conflict(aid, bid, actor="admin")
        assert res["conflict_with"] == [bid]
        got_b = await svc.get_entry(bid)
        assert got_b["conflict_with"] == [aid]
        # 重复标记去重
        await svc.mark_conflict(aid, bid, actor="admin")
        assert (await svc.get_entry(aid))["conflict_with"] == [bid]
        assert (await svc.get_entry(bid))["conflict_with"] == [aid]
        with pytest.raises(KnowledgeValidationError):
            await svc.mark_conflict(aid, aid, actor="admin")


# ============================================================================
# 过滤查询
# ============================================================================


class TestListFilters:
    async def test_filters_and_pagination(self, kb_env):
        svc = kb_env["svc"]
        e1 = await _create_approved(
            svc,
            lesson="过滤条目一",
            source={
                "type": "verification", "task_id": "t-a", "verification_id": "v-a",
                "symbol": "000001", "market": "CN", "as_of_date": "2024-01-05",
            },
            scene={"industry": "银行", "horizon": "short", "tags": ["银行"]},
            attribution={"category": "data_missing"},
            tags=["复盘", "数据缺失"],
        )
        e2 = await _create_approved(
            svc,
            lesson="过滤条目二",
            source={
                "type": "analysis", "task_id": "t-b",
                "symbol": "600000", "market": "CN", "as_of_date": "2024-02-05",
            },
            scene={"industry": "券商", "horizon": "mid", "tags": ["券商"]},
            attribution={"category": "rule_defect"},
            tags=["复盘", "规则"],
        )
        await _create(
            svc,
            lesson="草稿条目三",
            source={"type": "review", "symbol": "000001", "market": "CN"},
            attribution={"category": "data_missing"},
            tags=["复盘"],
        )

        all_items = await svc.list_entries()
        assert all_items["total"] == 3
        assert all_items["page"] == 1

        page = await svc.list_entries(page=1, page_size=2)
        assert len(page["items"]) == 2 and page["total"] == 3
        page2 = await svc.list_entries(page=2, page_size=2)
        assert len(page2["items"]) == 1

        assert (await svc.list_entries(symbol="000001"))["total"] == 2
        assert (await svc.list_entries(status="approved"))["total"] == 2
        assert (await svc.list_entries(industry="券商"))["total"] == 1
        assert (await svc.list_entries(horizon="short"))["total"] == 2
        assert (await svc.list_entries(attribution_category="rule_defect"))["total"] == 1
        assert (await svc.list_entries(tag="规则"))["total"] == 1
        assert (await svc.list_entries(source_type="analysis"))["total"] == 1
        assert (await svc.list_entries(verification_id="v-a"))["total"] == 1
        assert (await svc.list_entries(task_id="t-b"))["total"] == 1
        assert (await svc.list_entries(date_from="2020-01-01", date_to="2099-12-31"))["total"] == 3
        assert (await svc.list_entries(date_to="2020-01-01"))["total"] == 0
        assert len(e1["entry_id"]) > 0 and len(e2["entry_id"]) > 0


# ============================================================================
# 检索：as-of 防前视 / 降级 / 注入控制
# ============================================================================


class TestSearchEntries:
    async def test_keyword_fallback_and_semantic_false(self, kb_env):
        svc = kb_env["svc"]
        await _create_approved(svc, lesson="复盘教训：数据缺失导致估值判断偏差，需先校验数据完整性")
        search_day = today_shanghai().isoformat()
        result = await svc.search_entries("数据缺失 估值 复盘", as_of=search_day)
        assert result["semantic"] is False
        assert result["count"] == 1
        hit = result["entries"][0]
        assert hit["entry_id"] and hit["score"] > 0
        assert hit["lesson"].startswith("复盘教训")
        assert hit["preview"]
        assert hit["source"]["symbol"] == "000001"
        assert result["injected_chars"] == len(result["injected_text"])
        assert hit["entry_id"] in result["injected_text"]
        # 经验文本不使用 [数字] 序号（避免与新闻引用校验冲突）
        import re

        assert re.search(r"\[\d+\]", result["injected_text"]) is None

        # 无匹配关键词 → 空结果
        empty = await svc.search_entries("完全无关的词汇 xyz", as_of=search_day)
        assert empty["semantic"] is False
        assert empty["entries"] == []
        assert empty["injected_chars"] == 0

    async def test_only_approved_entries_returned(self, kb_env):
        svc = kb_env["svc"]
        approved = await _create_approved(svc, lesson="数据缺失 复盘经验 已通过条目")
        draft = await _create(svc, lesson="数据缺失 复盘经验 草稿条目")
        pending = await _create(svc, lesson="数据缺失 复盘经验 待审条目")
        await svc.submit_entry(pending["entry_id"], actor="u")
        rejected = await _create(svc, lesson="数据缺失 复盘经验 驳回条目")
        await svc.submit_entry(rejected["entry_id"], actor="u")
        await svc.reject_entry(rejected["entry_id"], actor="admin")
        expired = await _create_approved(svc, lesson="数据缺失 复盘经验 过期条目")
        await svc.expire_entry(expired["entry_id"], actor="admin")

        result = await svc.search_entries("数据缺失 复盘经验", as_of=today_shanghai().isoformat())
        ids = [e["entry_id"] for e in result["entries"]]
        assert ids == [approved["entry_id"]]
        assert draft["entry_id"] not in ids

    async def test_as_of_prevents_lookahead(self, kb_env):
        db, svc = kb_env["db"], kb_env["svc"]
        lesson = "数据缺失 复盘 经验 教训"
        a = await _create_approved(svc, lesson=lesson, valid_from="2024-01-11")
        await _set_created(db, a["entry_id"], "2024-01-10")
        b = await _create_approved(svc, lesson=lesson, valid_from="2024-06-11")
        await _set_created(db, b["entry_id"], "2024-06-10")  # as_of 之后创建
        c = await _create_approved(svc, lesson=lesson, valid_from="2024-02-01")
        await _set_created(db, c["entry_id"], "2023-12-01")  # 创建早但 as_of 时尚未生效
        d = await _create_approved(
            svc, lesson=lesson, valid_from="2023-12-02", valid_until="2024-01-31"
        )
        await _set_created(db, d["entry_id"], "2023-12-01")  # 已过期

        r1 = await svc.search_entries("数据缺失 复盘 经验", as_of="2024-01-20")
        ids1 = {e["entry_id"] for e in r1["entries"]}
        assert a["entry_id"] in ids1
        assert d["entry_id"] in ids1
        assert c["entry_id"] not in ids1  # 之后生效
        assert b["entry_id"] not in ids1  # 之后创建

        r2 = await svc.search_entries("数据缺失 复盘 经验", as_of="2024-03-01")
        ids2 = {e["entry_id"] for e in r2["entries"]}
        assert a["entry_id"] in ids2
        assert c["entry_id"] in ids2
        assert d["entry_id"] not in ids2  # 已过期
        assert b["entry_id"] not in ids2

        r3 = await svc.search_entries("数据缺失 复盘 经验", as_of="2024-07-01")
        ids3 = {e["entry_id"] for e in r3["entries"]}
        assert {a["entry_id"], b["entry_id"], c["entry_id"]}.issubset(ids3)
        assert d["entry_id"] not in ids3

    async def test_filters_and_injection_limits(self, kb_env):
        svc = kb_env["svc"]
        long_lesson = "数据缺失 复盘 经验 " + ("很长的正文" * 80)
        e1 = await _create_approved(
            svc, lesson=long_lesson, confidence=0.99,
            source={"type": "verification", "symbol": "000001", "market": "CN", "as_of_date": "2024-01-05"},
            attribution={"category": "data_missing"},
            scene={"industry": "银行", "horizon": "short"},
            tags=["复盘"],
        )
        e2 = await _create_approved(
            svc, lesson="数据缺失 复盘 经验 另一条",
            source={"type": "analysis", "symbol": "600000", "market": "CN", "as_of_date": "2024-01-05"},
            attribution={"category": "rule_defect"},
            scene={"industry": "券商", "horizon": "mid"},
            tags=["复盘"],
        )
        e3 = await _create_approved(
            svc, lesson="数据缺失 复盘 经验 第三条",
            source={"type": "analysis", "symbol": "600000", "market": "CN", "as_of_date": "2024-01-05"},
            attribution={"category": "rule_defect"},
            scene={"industry": "券商", "horizon": "mid"},
            tags=["复盘"],
        )

        # top_k 控制
        search_day = today_shanghai().isoformat()
        r_top = await svc.search_entries("数据缺失 复盘 经验", as_of=search_day, top_k=2)
        assert len(r_top["entries"]) == 2
        # 过滤字段
        r_sym = await svc.search_entries("数据缺失 复盘 经验", as_of=search_day, symbol="000001")
        assert {e["entry_id"] for e in r_sym["entries"]} == {e1["entry_id"]}
        r_cat = await svc.search_entries(
            "数据缺失 复盘 经验", as_of=search_day, attribution_category="rule_defect"
        )
        assert {e["entry_id"] for e in r_cat["entries"]} == {e2["entry_id"], e3["entry_id"]}
        r_tag = await svc.search_entries("数据缺失 复盘 经验", as_of=search_day, tag="复盘")
        assert len(r_tag["entries"]) == 3
        r_mkt = await svc.search_entries("数据缺失 复盘 经验", as_of=search_day, market="US")
        assert r_mkt["entries"] == []
        r_ind = await svc.search_entries("数据缺失 复盘 经验", as_of=search_day, industry="券商")
        assert len(r_ind["entries"]) == 2

        # max_chars 注入长度控制：超长首条被截断且总长不超过 max_chars
        r_chars = await svc.search_entries(
            "数据缺失 复盘 经验", as_of=search_day, top_k=3, max_chars=100, min_score=0.1
        )
        assert r_chars["injected_chars"] <= 100
        assert len(r_chars["injected_text"]) == r_chars["injected_chars"]
        assert len(r_chars["entries"]) == 1
        assert r_chars["entries"][0]["lesson"].endswith("…") or "很长的正文" in r_chars["entries"][0]["lesson"]

        # min_score 提高 → 低匹配条目被过滤
        r_score = await svc.search_entries(
            "数据缺失 复盘 经验 估值 政策 宏观 流动性", as_of=search_day, min_score=0.9
        )
        assert r_score["entries"] == []

    async def test_semantic_search_with_real_chroma_vectors(self, kb_env):
        """真实 Chroma：手工向量（非 mock）写入 kb_entries 并验证 where 过滤与排序。"""
        db = kb_env["db"]
        kb_entries.reset_client()
        kb_entries.clear_index()
        # 三个向量与查询 [1,0] 的余弦相似度约 1.0 / 0.8 / 0.3
        theta_80 = math.radians(36.87)
        theta_30 = math.radians(72.54)
        entries = [
            {
                "entry_id": "sem-1", "lesson": "语义命中一", "review_status": "approved",
                "source": {"type": "review", "symbol": "000001", "market": "CN", "as_of_date": "2024-01-05"},
                "scene": {"industry": "银行", "horizon": "short"},
                "attribution": {"category": "rule_defect"},
                "tags": ["a"], "confidence": 0.8, "version": 1,
                "created_at": _iso_utc("2024-01-10"), "valid_from": "2024-01-11",
            },
            {
                "entry_id": "sem-2", "lesson": "语义命中二", "review_status": "approved",
                "source": {"type": "review", "symbol": "600000", "market": "CN", "as_of_date": "2024-01-05"},
                "scene": {"industry": "券商", "horizon": "short"},
                "attribution": {"category": "data_missing"},
                "tags": ["b"], "confidence": 0.6, "version": 1,
                "created_at": _iso_utc("2024-01-10"), "valid_from": "2024-01-11",
            },
            {
                "entry_id": "sem-3", "lesson": "语义低相似", "review_status": "approved",
                "source": {"type": "review", "symbol": "000001", "market": "CN", "as_of_date": "2024-01-05"},
                "scene": {"industry": "银行", "horizon": "short"},
                "attribution": {"category": "rule_defect"},
                "tags": ["a"], "confidence": 0.5, "version": 1,
                "created_at": _iso_utc("2024-01-10"), "valid_from": "2024-01-11",
            },
            {
                "entry_id": "sem-future", "lesson": "as_of 之后生效", "review_status": "approved",
                "source": {"type": "review", "symbol": "000001", "market": "CN", "as_of_date": "2024-01-05"},
                "scene": {"industry": "银行", "horizon": "short"},
                "attribution": {"category": "rule_defect"},
                "tags": ["a"], "confidence": 0.9, "version": 1,
                "created_at": _iso_utc("2024-01-10"), "valid_from": "2024-03-01",
            },
            {
                "entry_id": "sem-draft", "lesson": "草稿不可见", "review_status": "draft",
                "source": {"type": "review", "symbol": "000001", "market": "CN", "as_of_date": "2024-01-05"},
                "scene": {"industry": "银行", "horizon": "short"},
                "attribution": {"category": "rule_defect"},
                "tags": ["a"], "confidence": 0.9, "version": 1,
                "created_at": _iso_utc("2024-01-10"),
            },
        ]
        embeddings = [
            [1.0, 0.0],
            [math.cos(theta_80), math.sin(theta_80)],
            [math.cos(theta_30), math.sin(theta_30)],
            [1.0, 0.0],
            [1.0, 0.0],
        ]
        # Mongo 为权威：同批条目写入真实集合供版本核对；直建 approved v1 无 reviewed_at，按 created_at 定下限
        mongo_docs = [dict(e) for e in entries]
        inserted = await db["knowledge_entries"].insert_many(mongo_docs)
        inserted_ids = list(inserted.inserted_ids)
        try:
            assert await db["knowledge_entries"].count_documents(
                {"_id": {"$in": inserted_ids}}
            ) == 5
            sem_doc = await db["knowledge_entries"].find_one({"entry_id": "sem-1"})
            assert sem_doc is not None
            assert sem_doc["version"] == 1
            assert sem_doc.get("reviewed_at") is None
            assert sem_doc.get("published_at") is None

            n = kb_entries.index_entries(entries, embeddings=embeddings)
            assert n == 5
            assert kb_entries.index_count() == 5

            result = kb_entries.search_entries(
                "任意查询", as_of="2024-02-01",
                query_embedding=[1.0, 0.0], top_k=3, min_score=0.35,
            )
            assert result["semantic"] is True
            ids = [e["entry_id"] for e in result["entries"]]
            # sem-future 之后生效、sem-draft 未通过、sem-3 低于阈值 → 仅 sem-1 / sem-2
            assert ids == ["sem-1", "sem-2"]
            scores = [e["score"] for e in result["entries"]]
            assert scores == sorted(scores, reverse=True)
            assert scores[0] > 0.99
            assert 0.79 < scores[1] < 0.81
            assert result["entries"][0]["source"]["market"] == "CN"

            # where 过滤：symbol / attribution
            r_sym = kb_entries.search_entries(
                "任意查询", as_of="2024-02-01", query_embedding=[1.0, 0.0],
                symbol="600000", min_score=0.35,
            )
            assert [e["entry_id"] for e in r_sym["entries"]] == ["sem-2"]
            r_cat = kb_entries.search_entries(
                "任意查询", as_of="2024-02-01", query_embedding=[1.0, 0.0],
                attribution_category="data_missing", min_score=0.35,
            )
            assert [e["entry_id"] for e in r_cat["entries"]] == ["sem-2"]

            # as_of 早于 created_at → 全部排除
            r_before = kb_entries.search_entries(
                "任意查询", as_of="2024-01-05", query_embedding=[1.0, 0.0], min_score=0.0
            )
            assert r_before["entries"] == []
            assert r_before["semantic"] is True
        finally:
            await db["knowledge_entries"].delete_many({"_id": {"$in": inserted_ids}})


# ============================================================================
# 注入日志与评估空数据集
# ============================================================================


class TestInjectionLogsAndEval:
    async def test_record_and_query_injection_logs(self, kb_env):
        svc = kb_env["svc"]
        e1 = await _create_approved(svc, lesson="注入日志条目一")
        e2 = await _create_approved(svc, lesson="注入日志条目二")
        injection_day = today_shanghai().isoformat()
        log = await svc.record_injection(
            task_id="task-log-1",
            entry_ids=[e1["entry_id"], e2["entry_id"]],
            scores=[0.9, 0.6],
            injected_chars=120,
            symbol="000001",
            as_of=injection_day,
            agent_key="market-analyst",
        )
        assert log is not None
        assert log["task_id"] == "task-log-1"
        assert log["entry_ids"] == [e1["entry_id"], e2["entry_id"]]
        assert log["scores"] == [0.9, 0.6]
        assert log["injected_chars"] == 120
        assert log["symbol"] == "000001"
        assert log["as_of"] == injection_day
        assert log["agent_key"] == "market-analyst"
        assert log["created_at"]

        # citation_count 递增
        assert (await svc.get_entry(e1["entry_id"]))["citation_count"] == 1
        await svc.record_injection(
            task_id="task-log-2", entry_ids=[e1["entry_id"]], scores=[0.8], injected_chars=60
        )
        assert (await svc.get_entry(e1["entry_id"]))["citation_count"] == 2
        assert (await svc.get_entry(e2["entry_id"]))["citation_count"] == 1

        logs = await svc.list_injection_logs(task_id="task-log-1")
        assert len(logs) == 1
        assert logs[0]["entry_ids"] == [e1["entry_id"], e2["entry_id"]]
        all_logs = await svc.list_injection_logs(limit=10)
        assert len(all_logs) == 2
        assert all_logs[0]["created_ts"] >= all_logs[1]["created_ts"]
        sym_logs = await svc.list_injection_logs(symbol="000001")
        assert len(sym_logs) == 1

    async def test_reindex_entries_without_embedding_degrades(self, kb_env):
        svc = kb_env["svc"]
        await _create_approved(svc, lesson="重建索引用条目")
        result = await svc.reindex_entries()
        assert result["approved"] == 1
        assert result["indexed"] == 0
        assert result["error"]  # embedding 未配置：明确返回错误信息但不抛异常

    async def test_get_eval_without_logs_returns_empty_with_note(self, kb_env):
        svc = kb_env["svc"]
        result = await svc.get_eval()
        assert result["has_data"] is False
        assert result["note"]
        assert result["entries"] == []
        assert result["injected"]["n"] == 0
        assert result["not_injected"]["n"] == 0
        assert result["log_count"] == 0
