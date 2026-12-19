"""报告历史经验注入快照测试（真实 MongoDB I/O，无 mock 库）。

覆盖报告保存路径 `_save_analysis_result_web_style`：
- 注入台账的版本与摘要快照存入独立字段 `injected_experiences`，条目改版后仍保留注入时内容；
- 模型自填 `experience_refs` 保持原语义与顺序，同 ID 时注入事实仍记录，且回填不带 version；
- 未知来源条目只保留 entry_id，摘要为空、version 为 None；
- 无注入台账时 `structured_summary` 原样保存，不新增字段。
"""

import uuid

import pytest

from app.data.knowledge import entries as kb_entries
from app.data.storage.mongo.collections import get_collection_name
from app.services.analysis import AnalysisService
from app.services.knowledge_entry_service import KnowledgeEntryService

pytestmark = pytest.mark.requires_db

FAKE_SYMBOL = "999752"


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _summary(**overrides) -> dict:
    data = {
        "final_signal": "Buy",
        "model_confidence": 80.0,
        "key_indicators": {},
        "analysis_summary": "测试摘要",
        "analysis_reference": [],
        "data_cutoff": "2026-12-17",
        "freshness": {"daily_quotes": "fresh"},
        "uncertainty": "测试不确定性",
        "non_investment_advice": True,
        "experience_refs": [],
        "data_sources": [{"domain": "daily_quotes", "source": "test", "as_of": "2026-12-17"}],
    }
    data.update(overrides)
    return data


def _result(summary: dict) -> dict:
    return {
        "stock_symbol": FAKE_SYMBOL,
        "stock_code": FAKE_SYMBOL,
        "analysis_date": "2026-12-17",
        "market_type": "A股",
        "summary": "测试摘要",
        "recommendation": "Buy",
        "confidence_score": 80.0,
        "structured_summary": summary,
        "decision": {"action": "Buy", "confidence": 80.0},
        "reports": {"market_report": "测试报告正文"},
        "analysts": ["market-analyst"],
        "state": {},
    }


@pytest.fixture
async def snap_env(real_mongo_db):
    db = real_mongo_db
    task_ids: list = []
    entry_ids: list = []

    async def new_task() -> str:
        task_id = _uid("test-snap-task")
        task_ids.append(task_id)
        await db["analysis_tasks"].insert_one(
            {"task_id": task_id, "user_id": "u-snap", "status": "processing"}
        )
        return task_id

    svc = KnowledgeEntryService()

    async def new_entry(lesson: str) -> dict:
        entry = await svc.create_entry(
            {
                "source": {
                    "type": "review",
                    "symbol": FAKE_SYMBOL,
                    "market": "CN",
                    "as_of_date": "2026-12-17",
                },
                "scene": {"horizon": "short"},
                "attribution": {"category": "other"},
                "lesson": lesson,
                "tags": ["test-snap"],
                "origin": "human",
                "review_status": "approved",
            },
            actor="tester",
        )
        entry_ids.append(entry["entry_id"])
        return entry

    yield {"db": db, "svc": svc, "new_task": new_task, "new_entry": new_entry}

    if entry_ids:
        await db["knowledge_entry_revisions"].delete_many({"entry_id": {"$in": entry_ids}})
        await db["knowledge_entries"].delete_many({"entry_id": {"$in": entry_ids}})
    if task_ids:
        await db["analysis_tasks"].delete_many({"task_id": {"$in": task_ids}})
        await db["analysis_reports"].delete_many({"task_id": {"$in": task_ids}})
        await db["knowledge_injection_logs"].delete_many({"task_id": {"$in": task_ids}})
    await db["knowledge_injection_logs"].delete_many({"symbol": FAKE_SYMBOL})
    for domain in ("daily_quotes", "adj_factors", "financial_data", "news"):
        await db[get_collection_name(domain, "CN")].delete_many({"symbol": FAKE_SYMBOL})


class TestReportInjectionSnapshots:
    async def test_revision_keeps_frozen_version_and_records_model_same_id(self, snap_env):
        db = snap_env["db"]
        task_id = await snap_env["new_task"]()
        lesson_v1 = "经验一：注入时的原始正文，改版后仍应保留版本与摘要。"
        e1 = await snap_env["new_entry"](lesson_v1)
        eid = e1["entry_id"]

        log = kb_entries.record_injection(
            task_id=task_id,
            entry_ids=[eid],
            scores=[0.9],
            injected_chars=20,
            symbol=FAKE_SYMBOL,
            as_of="2026-12-17",
            agent_key="market-analyst",
            entry_versions=[1],
            entry_previews=[lesson_v1],
        )
        assert log is not None and log["entry_versions"] == [1]

        await snap_env["svc"].update_entry(
            eid, {"lesson": "经验一：改版后的新正文，不应覆盖注入快照。"}, actor="tester"
        )
        raw = await db["knowledge_entries"].find_one({"entry_id": eid})
        assert raw["version"] == 2

        model_refs = [{"entry_id": eid, "summary": "模型自填摘要"}]
        summary = _summary(experience_refs=model_refs)
        result = _result(summary)
        await AnalysisService()._save_analysis_result_web_style(task_id, "u-snap", result)

        report = await db["analysis_reports"].find_one({"task_id": task_id})
        assert report is not None
        ss = report["structured_summary"]
        # 模型同 ID 自填保持原样：不追加、不带 version
        assert ss["experience_refs"] == [{"entry_id": eid, "summary": "模型自填摘要"}]
        # 注入事实独立保存，版本与摘要冻结在注入时点
        assert ss["injected_experiences"] == [
            {"entry_id": eid, "summary": lesson_v1, "version": 1}
        ]
        assert "改版后的新正文" not in ss["injected_experiences"][0]["summary"]

        # 入参不被就地修改；任务瘦身拷贝与报告一致
        assert "injected_experiences" not in summary
        assert "injected_experiences" not in result["structured_summary"]
        adoc = await db["analysis_tasks"].find_one({"task_id": task_id})
        assert adoc["result"]["structured_summary"]["injected_experiences"] == ss["injected_experiences"]

    async def test_snapshot_covers_self_filled_backfilled_and_unknown_entries(self, snap_env):
        db = snap_env["db"]
        task_id = await snap_env["new_task"]()
        lesson_1 = "经验一：高估值叠加缩量需降低仓位。"
        lesson_2 = "经验二：业绩预告下修且跌破支撑位时回避。"
        e1 = await snap_env["new_entry"](lesson_1)
        e2 = await snap_env["new_entry"](lesson_2)
        ghost_id = _uid("ghost-entry")

        log = kb_entries.record_injection(
            task_id=task_id,
            entry_ids=[e1["entry_id"], ghost_id, e2["entry_id"]],
            scores=[0.9, 0.5, 0.8],
            injected_chars=60,
            symbol=FAKE_SYMBOL,
            as_of="2026-12-17",
            agent_key="market-analyst",
            entry_versions=[1, None, 1],
            entry_previews=[lesson_1, None, lesson_2],
        )
        assert log is not None

        summary = _summary(
            experience_refs=[
                {"entry_id": e1["entry_id"], "summary": "模型自填摘要"},
                {"entry_id": "llm-only", "summary": "模型自述的外部经验"},
            ]
        )
        result = _result(summary)
        await AnalysisService()._save_analysis_result_web_style(task_id, "u-snap", result)

        report = await db["analysis_reports"].find_one({"task_id": task_id})
        assert report is not None
        ss = report["structured_summary"]

        # experience_refs：模型条目在前且原样，缺失注入项按注入顺序回填，均不带 version
        refs = ss["experience_refs"]
        assert [item["entry_id"] for item in refs] == [
            e1["entry_id"],
            "llm-only",
            ghost_id,
            e2["entry_id"],
        ]
        assert refs[0] == {"entry_id": e1["entry_id"], "summary": "模型自填摘要"}
        assert refs[1] == {"entry_id": "llm-only", "summary": "模型自述的外部经验"}
        assert refs[2] == {"entry_id": ghost_id, "summary": ""}
        assert refs[3] == {"entry_id": e2["entry_id"], "summary": lesson_2}
        assert all("version" not in item for item in refs)

        # injected_experiences：同 ID 模型自填仍记录，未知来源保留 ID 与缺失证据标记
        assert ss["injected_experiences"] == [
            {"entry_id": e1["entry_id"], "summary": lesson_1, "version": 1},
            {"entry_id": ghost_id, "summary": "", "version": None},
            {"entry_id": e2["entry_id"], "summary": lesson_2, "version": 1},
        ]
        assert "injected_experiences" not in summary
        assert "injected_experiences" not in result["structured_summary"]

    async def test_no_injection_log_keeps_summary_and_drops_model_claimed_snapshot(self, snap_env):
        db = snap_env["db"]
        task_id = await snap_env["new_task"]()
        summary = _summary(
            final_signal="Hold",
            experience_refs=[{"entry_id": "llm-only", "summary": "模型自述的外部经验"}],
            injected_experiences=[{"entry_id": "fabricated", "summary": "模型自造注入", "version": 9}],
        )
        expected = {
            **summary,
            "experience_refs": [{"entry_id": "llm-only", "summary": "模型自述的外部经验"}],
        }
        expected.pop("injected_experiences")
        await AnalysisService()._save_analysis_result_web_style(
            task_id, "u-snap", _result(summary)
        )

        report = await db["analysis_reports"].find_one({"task_id": task_id})
        assert report is not None
        ss = report["structured_summary"]
        assert ss == expected
        assert "injected_experiences" not in ss
