"""任务结果只能从有归属的存档或任务正文还原，不能按股票和日期串读。"""

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from app.core.config import settings
from app.utils.runtime_paths import get_analysis_results_dir

pytestmark = pytest.mark.requires_db


async def test_result_ignores_same_symbol_day_files(user_client, normal_user_data, isolated_mongo_db):
    base = get_analysis_results_dir(settings.RUNTIME_BASE_DIR)
    with TemporaryDirectory(dir=base, prefix="test-result-") as folder:
        symbol, day = Path(folder).name, "2026-12-17"
        directory = Path(folder) / day / "reports"
        directory.mkdir(parents=True)
        (directory / "market_report.md").write_text("同股同日的另一份报告", encoding="utf-8")
        await isolated_mongo_db.analysis_tasks.insert_one({
            "task_id": "state-only",
            "user_id": normal_user_data["id"],
            "symbol": symbol,
            "result": {
                "analysis_date": day,
                "state": {
                    "market_report": " 自己的市场分析 ",
                    "reports": {"custom_report": "动态分析", "market_report": "低优先级"},
                    "investment_debate_state": {"bull_history": "多方观点"},
                    "risk_debate_state": {"judge_decision": "风控判断"},
                },
            },
        })
        response = await user_client.get("/api/analysis/tasks/state-only/result")
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["stock_symbol"] == data["stock_code"] == symbol
        assert data["analysis_date"] == day
        assert data["reports"] == {
            "market_report": "自己的市场分析", "custom_report": "动态分析",
            "bull_researcher": "多方观点", "risk_management_decision": "风控判断",
        }


async def test_result_prefers_owned_archive_without_inventing_date(user_client, normal_user_data, isolated_mongo_db):
    task = {"task_id": "archive", "user_id": normal_user_data["id"]}
    await isolated_mongo_db.analysis_tasks.insert_one({
        **task, "result": {"reports": {"market_report": "任务正文"}, "workflow_snapshot": {"groups": []}}
    })
    await isolated_mongo_db.analysis_reports.insert_one({
        **task, "stock_code": "000001", "analysis_id": "stored-id",
        "reports": {"market_report": " 归档正文 ", "empty": "  ", "none": None},
        "structured_summary": {"analysis_summary": "存档摘要", "model_confidence": 0},
        "decision": {"action": "持有", "confidence": 0},
        "execution_time": "1.5", "tokens_used": "10",
    })
    response = await user_client.get("/api/analysis/tasks/archive/result")
    assert response.status_code == 200
    body = response.json()
    assert body["success"] and body["message"] == "分析结果获取成功"
    data = body["data"]
    assert set(data) == {
        "analysis_id", "stock_symbol", "stock_code", "analysis_date", "summary", "recommendation",
        "confidence_score", "risk_level", "key_points", "execution_time", "tokens_used", "analysts",
        "detailed_analysis", "state", "decision", "structured_summary", "reports", "report_titles",
    }
    assert data["analysis_id"] == "stored-id"
    assert data["stock_symbol"] == data["stock_code"] == "000001"
    assert data["reports"] == {"market_report": "归档正文"}
    assert data["analysis_date"] == ""
    assert data["summary"] == "存档摘要"
    assert data["confidence_score"] == 0 and data["risk_level"] is None
    assert "置信度: 0" in data["key_points"]
    assert data["execution_time"] == 1.5 and data["tokens_used"] == 10
    saved = await isolated_mongo_db.analysis_tasks.find_one(task)
    assert saved["result"]["workflow_snapshot"] == {"groups": []}


async def test_empty_archive_recovers_only_owned_result(user_client, normal_user_data, isolated_mongo_db):
    owner = normal_user_data["id"]
    for tid, task_owner in (("mine", owner), ("other", "someone-else")):
        await isolated_mongo_db.analysis_reports.insert_one({
            "task_id": tid, "user_id": owner, "reports": {"empty": " "}, "summary": "归档摘要",
        })
        await isolated_mongo_db.analysis_tasks.insert_one({
            "task_id": tid, "user_id": task_owner, "result": {"state": {"news_report": "任务正文"}},
        })
        response = await user_client.get(f"/api/analysis/tasks/{tid}/result")
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["summary"] == "归档摘要"
        assert data["reports"] == ({"news_report": "任务正文"} if task_owner == owner else {})
    await isolated_mongo_db.analysis_reports.delete_one({"task_id": "other"})
    assert (await user_client.get("/api/analysis/tasks/other/result")).status_code == 404


async def test_legacy_detailed_analysis_preserves_text_but_no_fallback_trade(
    user_client, normal_user_data, isolated_mongo_db
):
    detail = "详细分析中仍保留研究员的原始意见。投资建议：继续持有并观察后续变化。"
    await isolated_mongo_db.analysis_tasks.insert_one({
        "task_id": "legacy-text", "user_id": normal_user_data["id"],
        "result": {"detailed_analysis": detail, "decision": {"decision_fallback": True, "action": "持有"}},
    })
    response = await user_client.get("/api/analysis/tasks/legacy-text/result")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["reports"] == {"detailed_analysis": detail}
    assert data["summary"] == detail
    assert data["recommendation"] == "本次未生成交易决策"
    assert data["key_points"] == []
    assert data["confidence_score"] is None


async def test_linked_archive_replays_only_named_assistant_reports(user_client, normal_user_data, isolated_mongo_db):
    owner = normal_user_data["id"]
    await isolated_mongo_db.analysis_tasks.insert_one({
        "task_id": "legacy", "user_id": owner, "result": {"analysis_id": "linked-id"},
    })
    await isolated_mongo_db.analysis_reports.insert_one({
        "task_id": "old-name", "analysis_id": "linked-id", "user_id": owner,
        "decision": {"decision_fallback": True},
        "structured_summary": {"investment_recommendation": "总结明确给出的建议"},
        "state": {
            "risk_manager_decision": "历史风险记录",
            "messages": [
                {"name": "industry_report", "role": "assistant", "content": "旧稿"},
                {"name": "industry_report", "role": "assistant", "content": "最终稿"},
                {"name": "industry_report", "role": "user", "content": "用户补充"},
                {"name": "tool_report", "role": "tool", "content": "工具数据"},
            ],
        },
    })
    response = await user_client.get("/api/analysis/tasks/legacy/result")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["reports"] == {"industry_report": "最终稿", "risk_manager_decision": "历史风险记录"}
    assert data["recommendation"] == "总结明确给出的建议"
    assert data["key_points"] == []
