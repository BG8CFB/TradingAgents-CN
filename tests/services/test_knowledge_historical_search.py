"""知识条目历史可见版本检索测试（真实 MongoDB + 临时目录真实 Chroma，无 mock）。

覆盖：先创建后审核不泄漏未来审批、审核后改版回放旧快照、
历史失效/有效期窗口与离开发布区间、非法 as_of 拒绝、
语义检索按 Mongo 可见 id/version 核对并采用快照正文、缺历史向量走历史关键词。
"""

import asyncio
from uuid import uuid4

import pytest

from app.data.knowledge import entries as kb_entries

pytestmark = pytest.mark.requires_db


def _entry(entry_id: str, lesson: str, **overrides) -> dict:
    doc = {
        "entry_id": entry_id,
        "source": {"type": "analysis", "symbol": "000001", "market": "CN"},
        "scene": {
            "industry": "银行",
            "horizon": "short",
            "strategy": "趋势",
            "market_regime": "震荡",
            "tags": ["历史"],
        },
        "attribution": {"category": "rule_defect"},
        "lesson": lesson,
        "applicability": {"markets": ["CN"], "industries": [], "horizons": [], "strategies": []},
        "valid_from": "2024-01-01",
        "valid_until": None,
        "confidence": 0.8,
        "tags": ["历史"],
        "version": 1,
        "review_status": "approved",
        "superseded_by": None,
        "conflict_with": [],
        "origin": "human",
        "citation_count": 0,
        "created_at": "2024-01-05T00:00:00+08:00",
        "updated_at": "2024-02-01T00:00:00+08:00",
        "reviewed_by": "admin",
        "reviewed_at": "2024-02-01T00:00:00+08:00",
    }
    doc.update(overrides)
    return doc


async def _insert(db, doc: dict, snapshots: dict) -> None:
    await db["knowledge_entries"].insert_one(dict(doc))
    for version, snapshot in snapshots.items():
        await db["knowledge_entry_revisions"].insert_one(
            {
                "entry_id": doc["entry_id"],
                "version": int(version),
                "snapshot": dict(snapshot),
                "actor": "tester",
                "created_at": "2024-03-01T00:00:00+08:00",
            }
        )


@pytest.fixture
async def kb_env(real_mongo_db, tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "KB_CHROMA_DIR", str(tmp_path / "kb_chroma"))
    kb_entries.reset_client()
    prefix = f"hist-{uuid4().hex[:10]}"
    yield {"db": real_mongo_db, "prefix": prefix}
    try:
        kb_entries.clear_index()
    finally:
        kb_entries.reset_client()
    await real_mongo_db["knowledge_entries"].delete_many(
        {"entry_id": {"$regex": f"^{prefix}"}}
    )
    await real_mongo_db["knowledge_entry_revisions"].delete_many(
        {"entry_id": {"$regex": f"^{prefix}"}}
    )


async def _search(**kwargs):
    return await asyncio.to_thread(kb_entries.search_entries, **kwargs)


@pytest.mark.asyncio
async def test_created_then_approved_does_not_leak_future_approval(kb_env):
    db, prefix = kb_env["db"], kb_env["prefix"]
    eid = f"{prefix}-approval"
    await _insert(
        db,
        _entry(
            eid,
            "未来审批 估值 教训",
            created_at="2024-01-05T00:00:00+08:00",
            reviewed_at="2024-02-01T10:00:00+08:00",
            updated_at="2024-02-01T10:00:00+08:00",
        ),
        {1: _entry(eid, "未来审批 估值 教训")},
    )

    before = await _search(query="未来审批 估值 教训", as_of="2024-01-20")
    assert before["entries"] == []

    # 上海日期当日结束：同日 10:00 审批在当日日期查询中可见
    same_day = await _search(query="未来审批 估值 教训", as_of="2024-02-01")
    assert [e["entry_id"] for e in same_day["entries"]] == [eid]
    assert same_day["entries"][0]["version"] == 1

    exact_before = await _search(
        query="未来审批 估值 教训", as_of="2024-02-01T09:00:00+08:00"
    )
    assert exact_before["entries"] == []
    exact_after = await _search(
        query="未来审批 估值 教训", as_of="2024-02-01T11:00:00+08:00"
    )
    assert [e["entry_id"] for e in exact_after["entries"]] == [eid]


@pytest.mark.asyncio
async def test_legacy_v2_without_published_at_uses_updated_at_lower_bound(kb_env):
    db, prefix = kb_env["db"], kb_env["prefix"]
    eid = f"{prefix}-legacy-v2"
    await _insert(
        db,
        _entry(
            eid,
            "旧版条目 v2 正文 止盈",
            version=2,
            reviewed_at="2024-02-01T00:00:00+08:00",
            created_at="2024-01-05T00:00:00+08:00",
            updated_at="2024-03-10T00:00:00+08:00",
        ),
        {2: _entry(eid, "旧版条目 v2 正文 止盈", version=2)},
    )

    before_update = await _search(query="旧版条目 v2 正文 止盈", as_of="2024-02-15")
    assert before_update["entries"] == []
    after_update = await _search(query="旧版条目 v2 正文 止盈", as_of="2024-03-11")
    assert [e["entry_id"] for e in after_update["entries"]] == [eid]


@pytest.mark.asyncio
async def test_revision_replay_keeps_old_lesson_and_version(kb_env):
    db, prefix = kb_env["db"], kb_env["prefix"]
    eid = f"{prefix}-replay"
    v1_snapshot = _entry(
        eid,
        "旧版教训 止损 纪律",
        version=1,
        review_status="draft",
        created_at="2024-01-05T00:00:00+08:00",
    )
    v2_snapshot = _entry(
        eid,
        "新版说明 加仓 止盈",
        version=2,
        review_status="approved",
        created_at="2024-01-05T00:00:00+08:00",
    )
    await _insert(
        db,
        _entry(
            eid,
            "新版说明 加仓 止盈",
            version=2,
            created_at="2024-01-05T00:00:00+08:00",
            updated_at="2024-03-01T00:00:00+08:00",
            publication_history=[
                {
                    "version": 1,
                    "from_at": "2024-02-01T00:00:00+08:00",
                    "until_at": "2024-03-01T00:00:00+08:00",
                },
                {
                    "version": 2,
                    "from_at": "2024-03-01T00:00:00+08:00",
                    "until_at": None,
                },
            ],
        ),
        {1: v1_snapshot, 2: v2_snapshot},
    )

    early = await _search(query="旧版 教训", as_of="2024-01-15")
    assert early["entries"] == []

    mid = await _search(query="旧版教训 止损 纪律", as_of="2024-02-15")
    assert len(mid["entries"]) == 1
    hit = mid["entries"][0]
    assert hit["entry_id"] == eid
    assert hit["version"] == 1
    assert hit["lesson"] == "旧版教训 止损 纪律"
    assert "新版" not in mid["injected_text"]

    late = await _search(query="新版说明 加仓 止盈", as_of="2024-03-15")
    assert len(late["entries"]) == 1
    assert late["entries"][0]["version"] == 2
    assert late["entries"][0]["lesson"] == "新版说明 加仓 止盈"


@pytest.mark.asyncio
async def test_expired_history_and_validity_window(kb_env):
    db, prefix = kb_env["db"], kb_env["prefix"]
    eid = f"{prefix}-expired"
    snapshot = _entry(
        eid,
        "历史有效教训 止损 纪律",
        version=1,
        created_at="2024-01-05T00:00:00+08:00",
        valid_from="2024-01-01",
        valid_until="2024-03-15",
    )
    await _insert(
        db,
        _entry(
            eid,
            "现行已失效正文",
            version=1,
            review_status="expired",
            created_at="2024-01-05T00:00:00+08:00",
            updated_at="2024-04-01T00:00:00+08:00",
            publication_history=[
                {
                    "version": 1,
                    "from_at": "2024-02-01T00:00:00+08:00",
                    "until_at": "2024-04-01T00:00:00+08:00",
                }
            ],
        ),
        {1: snapshot},
    )

    valid = await _search(query="历史有效教训 止损 纪律", as_of="2024-03-01")
    assert len(valid["entries"]) == 1
    assert valid["entries"][0]["lesson"] == "历史有效教训 止损 纪律"
    assert valid["entries"][0]["version"] == 1

    expired = await _search(query="历史有效教训 止损 纪律", as_of="2024-03-20")
    assert expired["entries"] == []

    outside = await _search(query="历史有效教训 止损 纪律", as_of="2024-04-02")
    assert outside["entries"] == []

    now = await _search(query="现行已失效正文")
    assert now["entries"] == []


@pytest.mark.asyncio
async def test_invalid_as_of_rejected(kb_env):
    for bad in ("2024-02-30", "not-a-date", "2024/01/01"):
        with pytest.raises(ValueError):
            await _search(query="任意", as_of=bad)


@pytest.mark.asyncio
async def test_semantic_verifies_mongo_version_and_uses_snapshot_body(kb_env):
    db, prefix = kb_env["db"], kb_env["prefix"]
    hist_id = f"{prefix}-sem-hist"
    guard_id = f"{prefix}-sem-guard"
    orphan_id = f"{prefix}-sem-orphan"

    v1_snapshot = _entry(
        hist_id,
        "历史止损纪律 旧版正文",
        version=1,
        review_status="draft",
        created_at="2024-01-05T00:00:00+08:00",
    )
    v2_snapshot = _entry(
        hist_id,
        "新版正文 加仓 止盈",
        version=2,
        review_status="approved",
        created_at="2024-01-05T00:00:00+08:00",
    )
    await _insert(
        db,
        _entry(
            hist_id,
            "新版正文 加仓 止盈",
            version=2,
            created_at="2024-01-05T00:00:00+08:00",
            updated_at="2024-03-01T00:00:00+08:00",
            publication_history=[
                {
                    "version": 1,
                    "from_at": "2024-02-01T00:00:00+08:00",
                    "until_at": "2024-03-01T00:00:00+08:00",
                },
                {
                    "version": 2,
                    "from_at": "2024-03-01T00:00:00+08:00",
                    "until_at": None,
                },
            ],
        ),
        {1: v1_snapshot, 2: v2_snapshot},
    )
    await _insert(
        db,
        _entry(
            guard_id,
            "Mongo官方正文 止损",
            version=1,
            created_at="2024-01-05T00:00:00+08:00",
            reviewed_at="2024-02-01T00:00:00+08:00",
            updated_at="2024-02-01T00:00:00+08:00",
        ),
        {1: _entry(guard_id, "Mongo官方正文 止损")},
    )

    # Chroma 只索引当前/篡改版本：hist 索引 v2、guard 索引 version=1 但正文被替换、orphan 无 Mongo 文档
    chroma_entries = [
        _entry(hist_id, "新版正文 加仓 止盈", version=2),
        _entry(guard_id, "Chroma里的替换正文 止损", version=1),
        _entry(orphan_id, "孤儿向量 不应返回", version=1),
    ]
    n = kb_entries.index_entries(
        chroma_entries, embeddings=[[1.0, 0.0], [1.0, 0.0], [1.0, 0.0]]
    )
    assert n == 3

    old = await _search(
        query="历史止损纪律",
        as_of="2024-02-15",
        query_embedding=[1.0, 0.0],
        top_k=5,
        min_score=0.35,
    )
    assert old["semantic"] is True
    by_id = {e["entry_id"]: e for e in old["entries"]}
    assert orphan_id not in by_id
    assert hist_id in by_id
    assert by_id[hist_id]["version"] == 1
    assert by_id[hist_id]["lesson"] == "历史止损纪律 旧版正文"
    assert "新版正文" not in old["injected_text"]
    assert by_id[guard_id]["lesson"] == "Mongo官方正文 止损"
    assert "Chroma里的替换正文" not in old["injected_text"]

    # 历史版本缺向量且关键词不命中旧正文时，不能把新正文/新向量结果给旧版本
    leak = await _search(
        query="新版正文 加仓 止盈",
        as_of="2024-02-15",
        query_embedding=[1.0, 0.0],
        top_k=5,
        min_score=0.35,
    )
    assert hist_id not in {e["entry_id"] for e in leak["entries"]}

    current = await _search(
        query="新版正文 加仓 止盈",
        as_of="2024-03-15",
        query_embedding=[1.0, 0.0],
        top_k=5,
        min_score=0.35,
    )
    cur_by_id = {e["entry_id"]: e for e in current["entries"]}
    assert cur_by_id[hist_id]["version"] == 2
    assert cur_by_id[hist_id]["lesson"] == "新版正文 加仓 止盈"


@pytest.mark.asyncio
async def test_future_vectors_do_not_crowd_out_visible_entry(kb_env):
    db, prefix = kb_env["db"], kb_env["prefix"]
    visible_id = f"{prefix}-visible"
    mismatch_id = f"{prefix}-mismatch"
    for eid, lesson in ((visible_id, "历史止损纪律 旧版正文"), (mismatch_id, "无关正文 止盈")):
        await _insert(
            db,
            _entry(
                eid,
                lesson,
                created_at="2024-01-05T00:00:00+08:00",
                reviewed_at="2024-02-01T00:00:00+08:00",
                updated_at="2024-02-01T00:00:00+08:00",
            ),
            {1: _entry(eid, lesson)},
        )
    future_entries = [
        _entry(
            f"{prefix}-future-{i}",
            f"未来样本 策略 加仓 {i}",
            created_at="2024-03-01T00:00:00+08:00",
            reviewed_at="2024-03-01T00:00:00+08:00",
            updated_at="2024-03-01T00:00:00+08:00",
        )
        for i in range(25)
    ]
    for doc in future_entries:
        await _insert(db, doc, {})
    chroma_entries = [
        _entry(visible_id, "历史止损纪律 旧版正文", version=1),
        _entry(mismatch_id, "新版正文 加仓 止盈", version=2),
        *future_entries,
    ]
    embeddings = [[0.99, 0.05]] + [[1.0, 0.0]] * (1 + len(future_entries))
    assert kb_entries.index_entries(chroma_entries, embeddings=embeddings) == len(chroma_entries)

    result = await _search(
        query="历史 止损 纪律",
        as_of="2024-02-15",
        query_embedding=[1.0, 0.0],
        top_k=5,
        min_score=0.35,
    )
    assert result["semantic"] is True
    assert [e["entry_id"] for e in result["entries"]] == [visible_id]
    assert result["entries"][0]["lesson"] == "历史止损纪律 旧版正文"


@pytest.mark.asyncio
async def test_historical_old_version_keyword_fallback_under_vector_crowding(kb_env):
    db, prefix = kb_env["db"], kb_env["prefix"]
    hist_id = f"{prefix}-hist-old"
    v1_snapshot = _entry(
        hist_id,
        "旧版历史教训 止损 纪律",
        version=1,
        review_status="draft",
        created_at="2024-01-05T00:00:00+08:00",
    )
    v2_snapshot = _entry(
        hist_id,
        "新版正文 加仓 止盈",
        version=2,
        review_status="approved",
        created_at="2024-01-05T00:00:00+08:00",
    )
    await _insert(
        db,
        _entry(
            hist_id,
            "新版正文 加仓 止盈",
            version=2,
            created_at="2024-01-05T00:00:00+08:00",
            updated_at="2024-03-01T00:00:00+08:00",
            publication_history=[
                {
                    "version": 1,
                    "from_at": "2024-02-01T00:00:00+08:00",
                    "until_at": "2024-03-01T00:00:00+08:00",
                },
                {
                    "version": 2,
                    "from_at": "2024-03-01T00:00:00+08:00",
                    "until_at": None,
                },
            ],
        ),
        {1: v1_snapshot, 2: v2_snapshot},
    )
    future_entries = [
        _entry(
            f"{prefix}-fut-{i}",
            f"未来样本 策略 加仓 {i}",
            created_at="2024-03-01T00:00:00+08:00",
            reviewed_at="2024-03-01T00:00:00+08:00",
            updated_at="2024-03-01T00:00:00+08:00",
        )
        for i in range(25)
    ]
    for doc in future_entries:
        await _insert(db, doc, {})
    chroma_entries = [
        _entry(hist_id, "新版正文 加仓 止盈", version=2),
        *future_entries,
    ]
    assert kb_entries.index_entries(
        chroma_entries, embeddings=[[1.0, 0.0]] * len(chroma_entries)
    ) == len(chroma_entries)

    result = await _search(
        query="旧版历史教训 止损 纪律",
        as_of="2024-02-15",
        query_embedding=[1.0, 0.0],
        top_k=5,
        min_score=0.35,
    )
    assert result["semantic"] is True
    assert [e["entry_id"] for e in result["entries"]] == [hist_id]
    assert result["entries"][0]["version"] == 1
    assert result["entries"][0]["lesson"] == "旧版历史教训 止损 纪律"
    assert "新版正文" not in result["injected_text"]


@pytest.mark.asyncio
async def test_keyword_fallback_when_no_matching_vector(kb_env):
    db, prefix = kb_env["db"], kb_env["prefix"]
    eid = f"{prefix}-orthogonal"
    doc = _entry(
        eid,
        "数据缺失 规则缺陷 复盘经验",
        created_at="2024-01-05T00:00:00+08:00",
        reviewed_at="2024-02-01T00:00:00+08:00",
        updated_at="2024-02-01T00:00:00+08:00",
    )
    await _insert(db, doc, {1: doc})
    assert kb_entries.index_entries([doc], embeddings=[[0.0, 1.0]]) == 1

    result = await _search(
        query="数据缺失 规则缺陷 复盘经验",
        as_of="2024-02-15",
        query_embedding=[1.0, 0.0],
        top_k=3,
        min_score=0.35,
    )
    assert result["semantic"] is False
    assert [e["entry_id"] for e in result["entries"]] == [eid]


@pytest.mark.asyncio
async def test_unknown_creation_or_invalid_approval_never_exposes_content(kb_env):
    """损坏的时间戳不能被当成先于任何日期，旧版可退回已验证的数值时间。"""
    db, prefix = kb_env["db"], kb_env["prefix"]
    start = "2024-01-05T08:00:00+08:00"
    for label, fields in (
        ("missing", {"created_at": None, "created_ts": None}),
        ("corrupt", {"reviewed_at": "not-a-date"}),
        ("undated-edit", {"version": 2, "updated_at": None, "updated_ts": None}),
        ("published", {"published_at": "bad"}),
        ("good", {"created_at": start, "reviewed_at": start}),
    ):
        await _insert(db, _entry(f"{prefix}-{label}", "边界时刻核验", **fields), {})
    result = await _search(query="边界时刻核验", as_of="2024-03-07", top_k=20)
    assert [row["entry_id"] for row in result["entries"] if row["entry_id"].startswith(prefix)] == [
        f"{prefix}-good"
    ]
