"""报告保存合规：逐篇报告缺少投资建议免责声明时自动追加，已有时不重复（真实 MongoDB）。"""

import uuid

import pytest

from app.services.analysis import AnalysisService

pytestmark = pytest.mark.requires_db

_SYMBOL = "999761"


@pytest.mark.asyncio
async def test_saved_reports_get_disclaimer_footer_once(real_mongo_db):
    db = real_mongo_db
    task_id = f"test-disclaimer-{uuid.uuid4().hex[:10]}"
    await db["analysis_tasks"].insert_one({"task_id": task_id, "user_id": "u-disc", "status": "processing"})
    svc = AnalysisService()
    result = {
        "stock_symbol": _SYMBOL,
        "analysis_date": "2026-12-17",
        "market_type": "A股",
        "summary": "测试",
        "recommendation": "Hold",
        "structured_summary": {"final_signal": "Hold", "non_investment_advice": True},
        "decision": {"action": "Hold"},
        "reports": {
            "market_report": "技术面分析正文",
            "already_disclaimed": "正文…… 不构成投资建议。",
        },
        "state": {},
    }
    try:
        await svc._save_analysis_result_web_style(task_id, "u-disc", result)
        saved = await db["analysis_reports"].find_one({"task_id": task_id})
        assert saved is not None
        market = saved["reports"]["market_report"]
        assert market.startswith("技术面分析正文")
        assert market.count("不构成任何投资建议") == 1
        assert saved["reports"]["already_disclaimed"].count("不构成投资建议") == 1
        assert "不构成任何投资建议" not in saved["reports"]["already_disclaimed"]
    finally:
        await db["analysis_tasks"].delete_many({"task_id": task_id})
        await db["analysis_reports"].delete_many({"task_id": task_id})
