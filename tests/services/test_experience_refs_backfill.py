"""报告 structured_summary.experience_refs 服务端回填测试（真实 MongoDB I/O，无 mock 库）。

覆盖报告保存路径 `_save_analysis_result_web_style`：
- 按 task_id 读取 knowledge_injection_logs，回填缺失的经验条目 {entry_id, summary}；
- 与 LLM 自填条目按 entry_id 去重合并，LLM 原条目保留且优先；
- 只合并本任务注入日志，其它任务日志不串入；
- 注入日志为空时不改动 structured_summary 原值，其它字段不变。
"""

import uuid

import pytest

from app.data.knowledge import entries as kb_entries
from app.data.storage.mongo.collections import get_collection_name
from app.services.analysis import AnalysisService
from app.services.knowledge_entry_service import KnowledgeEntryService

pytestmark = pytest.mark.requires_db

FAKE_SYMBOL = "999751"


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
async def exp_env(real_mongo_db):
    db = real_mongo_db
    task_ids: list = []
    entry_ids: list = []

    async def new_task() -> str:
        task_id = _uid("test-exp-task")
        task_ids.append(task_id)
        await db["analysis_tasks"].insert_one(
            {"task_id": task_id, "user_id": "u-exp", "status": "processing"}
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
                "tags": ["test-exp"],
                "origin": "human",
                "review_status": "approved",
            },
            actor="tester",
        )
        # 这组旧调用只传入条目 ID。样本在注入当天已发布，才允许从台账补摘要。
        await db["knowledge_entries"].update_one(
            {"entry_id": entry["entry_id"]},
            {"$set": {"created_at": "2026-12-17T09:30:00+08:00"}},
        )
        entry_ids.append(entry["entry_id"])
        return entry

    yield {
        "db": db,
        "new_task": new_task,
        "new_entry": new_entry,
        "task_ids": task_ids,
        "entry_ids": entry_ids,
    }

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


class TestExperienceRefsBackfill:
    async def test_injection_logs_backfilled_and_merged_with_llm_refs(self, exp_env):
        db = exp_env["db"]
        task_id = await exp_env["new_task"]()
        other_task_id = await exp_env["new_task"]()

        e1 = await exp_env["new_entry"]("经验一：数据缺失时先校验财报完整性，避免估值偏差。")
        e2 = await exp_env["new_entry"]("经验二：高估值叠加缩量需降低仓位，等待量能确认。")
        e3 = await exp_env["new_entry"]("经验三：行业景气见顶后避免追高。")
        e_other = await exp_env["new_entry"]("经验四：属于其它任务，不应串入本任务报告。")

        # 同一任务多次注入（不同 agent_key），且有重复 entry_id；另一任务也有注入日志
        kb_entries.record_injection(
            task_id=task_id, entry_ids=[e1["entry_id"], e2["entry_id"]],
            scores=[0.9, 0.8], injected_chars=100, symbol=FAKE_SYMBOL,
            as_of="2026-12-17", agent_key="market-analyst",
        )
        kb_entries.record_injection(
            task_id=task_id, entry_ids=[e2["entry_id"], e3["entry_id"]],
            scores=[0.85, 0.7], injected_chars=80, symbol=FAKE_SYMBOL,
            as_of="2026-12-17", agent_key="bull-researcher",
        )
        kb_entries.record_injection(
            task_id=other_task_id, entry_ids=[e_other["entry_id"]],
            scores=[0.99], injected_chars=50, symbol=FAKE_SYMBOL,
            as_of="2026-12-17", agent_key="market-analyst",
        )

        summary = _summary(
            experience_refs=[
                {"entry_id": e1["entry_id"], "summary": "模型自填摘要"},
                {"entry_id": "llm-only", "summary": "模型自身引用的外部经验"},
            ]
        )
        result = _result(summary)
        await AnalysisService()._save_analysis_result_web_style(task_id, "u-exp", result)

        report = await db["analysis_reports"].find_one({"task_id": task_id})
        assert report is not None
        ss = report["structured_summary"]
        refs = ss["experience_refs"]
        ids = [item["entry_id"] for item in refs]

        # LLM 自填原条目保留且在前，去重后追加注入条目
        assert ids == [
            e1["entry_id"], "llm-only", e2["entry_id"], e3["entry_id"],
        ]
        assert len(ids) == len(set(ids))
        assert refs[0] == {"entry_id": e1["entry_id"], "summary": "模型自填摘要"}
        assert refs[1] == {"entry_id": "llm-only", "summary": "模型自身引用的外部经验"}
        # 回填条目 summary 非空且来自条目 lesson
        assert refs[2]["summary"]
        assert "高估值叠加缩量" in refs[2]["summary"]
        assert refs[3]["summary"]
        assert "行业景气见顶" in refs[3]["summary"]
        # 其它任务的注入不串入
        assert e_other["entry_id"] not in ids

        # 其它字段保持原值
        assert ss["final_signal"] == "Buy"
        assert ss["uncertainty"] == "测试不确定性"
        assert ss["data_sources"] == [
            {"domain": "daily_quotes", "source": "test", "as_of": "2026-12-17"}
        ]
        assert ss["analysis_reference"] == []

        # 任务集合瘦身拷贝与报告一致
        adoc = await db["analysis_tasks"].find_one({"task_id": task_id})
        assert adoc["result"]["structured_summary"]["experience_refs"] == refs
        # 入参 result 不被就地修改
        assert len(result["structured_summary"]["experience_refs"]) == 2

    async def test_no_injection_logs_keeps_original_summary(self, exp_env):
        db = exp_env["db"]
        task_id = await exp_env["new_task"]()
        summary = _summary(final_signal="Hold", uncertainty="无日志时原值不变")
        summary.pop("experience_refs")
        original = dict(summary)
        await AnalysisService()._save_analysis_result_web_style(
            task_id, "u-exp", _result(summary)
        )
        report = await db["analysis_reports"].find_one({"task_id": task_id})
        assert report is not None
        assert report["structured_summary"] == original
        assert "experience_refs" not in report["structured_summary"]

    async def test_no_injection_logs_preserves_existing_refs(self, exp_env):
        db = exp_env["db"]
        task_id = await exp_env["new_task"]()
        existing = [
            {"entry_id": "exp-existing", "summary": "既有模型引用"},
        ]
        summary = _summary(experience_refs=existing)
        await AnalysisService()._save_analysis_result_web_style(
            task_id, "u-exp", _result(summary)
        )
        report = await db["analysis_reports"].find_one({"task_id": task_id})
        assert report is not None
        assert report["structured_summary"]["experience_refs"] == existing

    async def test_all_injected_already_present_keeps_original_refs(self, exp_env):
        db = exp_env["db"]
        task_id = await exp_env["new_task"]()
        e1 = await exp_env["new_entry"]("经验一：已由模型自行填写。")
        kb_entries.record_injection(
            task_id=task_id, entry_ids=[e1["entry_id"]], scores=[0.9],
            injected_chars=30, symbol=FAKE_SYMBOL, as_of="2026-12-17",
            agent_key="market-analyst",
        )
        existing = [{"entry_id": e1["entry_id"], "summary": "模型自填摘要"}]
        await AnalysisService()._save_analysis_result_web_style(
            task_id, "u-exp", _result(_summary(experience_refs=existing))
        )
        report = await db["analysis_reports"].find_one({"task_id": task_id})
        assert report is not None
        assert report["structured_summary"]["experience_refs"] == existing
