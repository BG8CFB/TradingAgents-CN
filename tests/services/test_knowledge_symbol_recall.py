"""知识经验同股召回测试（真实 MongoDB + 临时目录真实 Chroma，无 mock）。

覆盖：同股低分/零分仍召回且保留真实分值与 match_reason；异市场与缺失市场不误判；
未审核、未来创建与未来修订不越过历史可见性；同股优先且按 entry_id 去重；
分析工具只把预算内实际注入行写入台账并输出引用规则；普通搜索阈值与结果不变。
"""

import asyncio
import json
import uuid

import pytest

from app.data.knowledge import entries as kb_entries
from app.engine.orchestrator.agents import build_tool_data
from app.engine.tools.datasources.knowledge import get_knowledge_base_brief
from app.engine.tools.datasources.registry import get_spec_by_id
from app.models.verification import today_shanghai
from app.services.knowledge_entry_service import KnowledgeEntryService

pytestmark = pytest.mark.requires_db

LOW_QUERY = "alpha bravo charlie delta echo foxtrot golf hotel india juliet"
TOOL_SYMBOL = "996519"


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _payload(symbol, market, lesson, **overrides) -> dict:
    source = {
        "type": "verification",
        "task_id": "task-recall",
        "symbol": symbol,
    }
    if market is not None:
        source["market"] = market
    data = {
        "source": source,
        "scene": {"industry": "白酒", "horizon": "short", "tags": ["同股召回"]},
        "attribution": {"category": "data_missing"},
        "lesson": lesson,
        "applicability": {"markets": ["CN"]},
        "valid_from": "2024-01-01",
        "valid_until": None,
        "confidence": 0.7,
        "tags": ["同股召回"],
        "origin": "human",
    }
    data.update(overrides)
    return data


@pytest.fixture
async def recall_env(real_mongo_db, tmp_path):
    from app.core.config import settings

    original_dir = settings.KB_CHROMA_DIR
    settings.KB_CHROMA_DIR = str(tmp_path / "kb_chroma")
    kb_entries.reset_client()
    db = real_mongo_db
    svc = KnowledgeEntryService()
    created: list = []
    task_ids: list = []

    async def new_entry(
        symbol,
        market,
        lesson,
        *,
        status: str = "approved",
        backdate: bool = True,
        **overrides,
    ) -> dict:
        entry = await svc.create_entry(
            _payload(symbol, market, lesson, **overrides),
            actor="tester",
            review_status=status,
        )
        created.append(entry["entry_id"])
        if backdate:
            # 旧版本按修订快照回放，创建时间必须与同一时点的主文档相符。
            created_at = "2024-01-01T09:00:00+08:00"
            await db["knowledge_entries"].update_one(
                {"entry_id": entry["entry_id"]},
                {"$set": {"created_at": created_at}},
            )
            seeded = await db["knowledge_entry_revisions"].update_one(
                {"entry_id": entry["entry_id"], "version": 1},
                {"$set": {"snapshot.created_at": created_at, "created_at": created_at}},
            )
            assert seeded.matched_count == 1
        return entry

    def new_task(prefix: str = "test-recall") -> str:
        task_id = _uid(prefix)
        task_ids.append(task_id)
        return task_id

    yield {
        "db": db,
        "svc": svc,
        "new_entry": new_entry,
        "new_task": new_task,
    }
    try:
        kb_entries.clear_index()
    finally:
        kb_entries.reset_client()
        settings.KB_CHROMA_DIR = original_dir
    if task_ids:
        await db["knowledge_injection_logs"].delete_many({"task_id": {"$in": task_ids}})
    if created:
        await db["knowledge_injection_logs"].delete_many(
            {"entry_ids": {"$in": created}}
        )
        await db["knowledge_entry_revisions"].delete_many(
            {"entry_id": {"$in": created}}
        )
        await db["knowledge_entries"].delete_many({"entry_id": {"$in": created}})


class TestKnowledgeSymbolRecall:
    async def test_same_symbol_low_and_zero_scores_are_recalled(self, recall_env):
        low = await recall_env["new_entry"](
            "600519", "CN", "alpha 渠道库存复盘", confidence=0.8
        )
        zero = await recall_env["new_entry"](
            "600519", "CN", "完全无关正文", confidence=0.9
        )

        result = kb_entries.search_entries(
            LOW_QUERY,
            as_of=today_shanghai().isoformat(),
            prioritize_source=("CN", "sh600519"),
            min_score=0.35,
            top_k=3,
        )

        assert result["semantic"] is False
        assert [e["entry_id"] for e in result["entries"]] == [
            low["entry_id"],
            zero["entry_id"],
        ]
        by_id = {e["entry_id"]: e for e in result["entries"]}
        assert by_id[low["entry_id"]]["score"] == 0.1
        assert by_id[zero["entry_id"]]["score"] == 0.0
        assert all(e["match_reason"] == "same_symbol" for e in result["entries"])

    async def test_other_market_and_missing_market_not_recalled(self, recall_env):
        same = await recall_env["new_entry"]("000001.SZ", "CN", "完全无关正文")
        await recall_env["new_entry"]("000001", "HK", "完全无关正文")
        await recall_env["new_entry"]("000001", None, "完全无关正文")

        result = kb_entries.search_entries(
            LOW_QUERY,
            as_of=today_shanghai().isoformat(),
            prioritize_source=("cn", "sz000001"),
            top_k=3,
        )

        assert [e["entry_id"] for e in result["entries"]] == [same["entry_id"]]
        assert result["entries"][0]["match_reason"] == "same_symbol"

    async def test_unapproved_future_and_revised_versions_excluded(self, recall_env):
        svc = recall_env["svc"]
        approved = await recall_env["new_entry"]("600519", "CN", "旧版同股正文")
        await svc.update_entry(
            approved["entry_id"], {"lesson": "新版同股正文"}, actor="tester"
        )
        await recall_env["new_entry"](
            "600519", "CN", "草稿同股正文", status="draft"
        )
        await recall_env["new_entry"](
            "600519", "CN", "未来同股正文", backdate=False
        )

        result = kb_entries.search_entries(
            LOW_QUERY,
            as_of="2024-06-01",
            prioritize_source=("CN", "600519"),
            top_k=3,
        )

        assert [e["entry_id"] for e in result["entries"]] == [approved["entry_id"]]
        hit = result["entries"][0]
        assert hit["lesson"] == "旧版同股正文"
        assert hit["version"] == 1
        assert hit["match_reason"] == "same_symbol"
        assert "新版同股正文" not in result["injected_text"]

    async def test_same_symbol_priority_dedup_and_order(self, recall_env):
        query = "alpha bravo charlie delta echo"
        same = await recall_env["new_entry"](
            "600519", "CN", "alpha bravo charlie", confidence=0.9
        )
        other = await recall_env["new_entry"](
            "000001", "CN", "alpha bravo charlie delta echo", confidence=0.5
        )

        result = kb_entries.search_entries(
            query,
            as_of=today_shanghai().isoformat(),
            prioritize_source=("CN", "600519"),
            top_k=2,
        )

        assert [e["entry_id"] for e in result["entries"]] == [
            same["entry_id"],
            other["entry_id"],
        ]
        assert result["entries"][0]["score"] == 0.6
        assert result["entries"][0]["match_reason"] == "same_symbol"
        assert result["entries"][1]["score"] == 1.0
        assert "match_reason" not in result["entries"][1]

    async def test_tool_ledger_only_records_budgeted_experiences(self, recall_env):
        first = await recall_env["new_entry"](
            TOOL_SYMBOL, "CN", "甲" * 900, confidence=0.9
        )
        second = await recall_env["new_entry"](
            TOOL_SYMBOL, "CN", "乙" * 900, confidence=0.8
        )
        task_id = recall_env["new_task"]("test-recall-tool")
        key = f"{task_id}::market"

        tool_day = today_shanghai().isoformat()
        raw = await asyncio.to_thread(
            get_knowledge_base_brief, TOOL_SYMBOL, tool_day, None, key
        )
        outer = json.loads(raw)
        assert outer["status"] == "success", outer
        payload = json.loads(outer["data"])
        experiences = payload["experiences"]

        assert [e["entry_id"] for e in experiences] == [first["entry_id"]]
        assert second["entry_id"] not in payload["experience_injected_text"]
        assert payload["experience_injected_chars"] <= 1500
        assert raw.count("甲") == 900
        assert "乙" not in raw
        assert experiences[0]["match_reason"] == "same_symbol"
        rule = payload["experience_rule"]
        assert "不强制采用" in rule
        assert "实际采用" in rule and "entry_id" in rule

        logs = await recall_env["db"]["knowledge_injection_logs"].find(
            {"task_id": task_id}, {"_id": 0}
        ).to_list(length=None)
        assert len(logs) == 1
        assert logs[0]["entry_ids"] == [first["entry_id"]]
        assert logs[0]["as_of"] == tool_day

        await recall_env["svc"].update_entry(first["entry_id"], {"lesson": "改版后正文"})
        for day in (today_shanghai().isoformat(), None):
            result = await recall_env["svc"].get_eval(day)
            row = next(r for r in result["entries"] if r["entry_id"] == first["entry_id"])
            assert row["lesson_preview"] == "甲" * 160

    @pytest.mark.parametrize("length", [250, 2000])
    async def test_analyst_receives_only_logged_budgeted_text(self, recall_env, length):
        """检查最终模型输入，包含元信息，不能通过另一字段重复注入或泄漏裁剪后的内容。"""
        rows = [
            await recall_env["new_entry"](
                TOOL_SYMBOL, "CN", char * length, confidence=0.9 - i / 10,
                source={"type": "verification", "market": "CN", "symbol": TOOL_SYMBOL, "task_id": "长来源" * 600},
            )
            for i, char in enumerate("甲乙丙丁")
        ]
        task_id = recall_env["new_task"]()
        spec = get_spec_by_id("knowledge_base")
        content = await build_tool_data(
            "市场分析师", [spec], [], {
                "ticker": TOOL_SYMBOL, "trade_date": today_shanghai().isoformat(),
                "task_id": task_id, "agent_key": "market",
            },
        )
        outer = json.loads(content.split(f"### {spec.display_name}\n", 1)[1].split("\n\n</tool_data>", 1)[0])
        assert outer["status"] == "success", outer
        payload = json.loads(outer["data"])
        text = payload["experience_injected_text"]
        expected = rows[:3] if length == 250 else rows[:1]
        ids = [row["entry_id"] for row in expected]
        assert [e["entry_id"] for e in payload["experiences"]] == ids
        assert all(e["match_reason"] == "same_symbol" for e in payload["experiences"])
        assert all(e["source"] == {"type": "verification", "market": "CN", "symbol": TOOL_SYMBOL}
                   for e in payload["experiences"])
        assert "长来源" not in content
        assert payload["experience_injected_chars"] == len(text) <= 1500
        if length == 2000:
            assert len(text) == 1500
        for char, row in zip("甲乙丙丁", rows):
            assert content.count(char) == text.count(char)
            if row in expected:
                assert row["entry_id"] in text and char in text
            else:
                assert row["entry_id"] not in content and char not in text
        log, = await recall_env["svc"].list_injection_logs(task_id=task_id)
        assert log["entry_ids"] == ids
        assert log["entry_versions"] == [row["version"] for row in expected]
        assert log["entry_versions"] == [e["version"] for e in payload["experiences"]]
        assert log["scores"] == [e["score"] for e in payload["experiences"]]
        assert log["entry_previews"] == [row["lesson"][:160] for row in expected]
        assert log["injected_chars"] == len(text)

    async def test_truncated_lesson_summary_respects_the_same_budget(self, recall_env):
        entry = await recall_env["new_entry"]("600519", "CN", "甲" * 100 + "预算外")
        result = kb_entries.search_entries(
            LOW_QUERY, as_of=today_shanghai().isoformat(), prioritize_source=("CN", "600519"), max_chars=65
        )
        hit, = result["entries"]
        assert hit["entry_id"] == entry["entry_id"]
        assert len(result["injected_text"]) == 65
        assert hit["summary"] == hit["lesson"]
        assert hit["preview"] == hit["lesson"]
        assert "预算外" not in hit["summary"]

    async def test_ordinary_search_threshold_and_results_unchanged(self, recall_env):
        low = await recall_env["new_entry"]("600519", "CN", "alpha")
        high = await recall_env["new_entry"](
            "600519", "CN", "alpha bravo charlie delta echo foxtrot golf hotel india juliet"
        )

        search_day = today_shanghai().isoformat()
        base = kb_entries.search_entries(
            LOW_QUERY, as_of=search_day, min_score=0.35, top_k=3
        )
        explicit_none = kb_entries.search_entries(
            LOW_QUERY,
            as_of=search_day,
            min_score=0.35,
            top_k=3,
            prioritize_source=None,
        )

        assert [e["entry_id"] for e in base["entries"]] == [high["entry_id"]]
        assert base["entries"][0]["score"] == 1.0
        assert "match_reason" not in base["entries"][0]
        assert explicit_none["entries"] == base["entries"]
        assert low["entry_id"] not in [e["entry_id"] for e in base["entries"]]
