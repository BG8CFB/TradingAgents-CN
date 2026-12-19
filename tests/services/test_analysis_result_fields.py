"""任务结果读取契约：/result 的上游数据必须带 structured_summary（真实 Mongo I/O）。"""

import uuid

import pytest

pytestmark = pytest.mark.requires_db


@pytest.fixture
async def real_mongo_db():
    import app.core.database as db_module
    from app.data.core.interface import DataInterface
    from app.data.storage.mongo.client import reset_client

    reset_client()
    await db_module.db_manager.init_mongodb()
    db_module.mongo_client = db_module.db_manager.mongo_client
    db_module.mongo_db = db_module.db_manager.mongo_db
    await DataInterface.get_instance().ensure_indexes()
    yield db_module.get_mongo_db()
    await db_module.db_manager.close_connections()
    db_module.mongo_client = None
    db_module.mongo_db = None
    reset_client()


async def test_get_task_result_data_includes_structured_summary_from_report(real_mongo_db):
    from app.services.analysis import AnalysisService

    db = real_mongo_db
    task_id = f"test-result-{uuid.uuid4().hex[:8]}"
    summary = {
        "data_cutoff": "2026-12-17",
        "freshness": {"daily_quotes": "fresh"},
        "uncertainty": "测试不确定性",
        "non_investment_advice": True,
        "experience_refs": [],
        "data_sources": [{"domain": "daily_quotes", "source": "test", "as_of": "2026-12-16"}],
        "final_signal": "Hold",
        "model_confidence": 55,
    }
    await db.analysis_reports.insert_one(
        {
            "task_id": task_id,
            "analysis_id": f"000001_{task_id}",
            "stock_symbol": "000001",
            "analysis_date": "2026-12-17",
            "summary": "测试摘要",
            "reports": {"market_report": "content"},
            "decision": {"action": "持有"},
            "structured_summary": summary,
            "created_at": "2026-12-17",
        }
    )
    try:
        data = await AnalysisService().get_task_result_data(task_id, None)
        assert data is not None
        assert data["source"] == "mongodb"
        assert data["structured_summary"] == summary
        assert data["confidence_score"] == 55.0
        assert data["risk_level"] is None
    finally:
        await db.analysis_reports.delete_many({"task_id": task_id})
        await db.analysis_tasks.delete_many({"task_id": task_id})


def test_derive_confidence_and_risk_from_structured_summary():
    from app.services.analysis.executor import _derive_confidence_and_risk

    dec = {"action": "持有", "confidence": 0.72, "risk_score": 0.6}
    ss = {"model_confidence": 55.0, "risk_assessment": {"level": "Medium", "score": 6.5}}
    assert _derive_confidence_and_risk(dec, ss) == (55.0, "中等")
    assert _derive_confidence_and_risk({"confidence_score": 80, "risk_level": "高"}, ss) == (80.0, "高")
    assert _derive_confidence_and_risk(dec, {"model_confidence": 40, "risk_assessment": {"level": "High"}}) == (40.0, "高")
    assert _derive_confidence_and_risk(dec, {}) == (72.0, None)
    assert _derive_confidence_and_risk({"action": "持有"}, {}) == (None, None)
    assert _derive_confidence_and_risk(dec, {"final_signal": "Hold"}) == (None, None)
    assert _derive_confidence_and_risk(dec, {"final_signal": "Hold", "model_confidence": 0}) == (0, None)
    assert _derive_confidence_and_risk(dec, {"final_signal": "Hold", "model_confidence": 1}) == (1, None)


@pytest.mark.parametrize("value,expected", [(None, None), (0, 0), (1, 0.01), ("0.82", 0.0082), (82, 0.82),
                                            (False, None), ("nan", None), (float("inf"), None)])
def test_report_score_uses_only_explicit_summary_points(value, expected):
    from app.services.reports_service import _extract_structured_fields

    data = _extract_structured_fields({
        "structured_summary": {"final_signal": "Hold", "model_confidence": value, "risk_assessment": None},
        "confidence_score": 85, "risk_level": "高",
    })
    if expected is None:
        assert data["confidence_score"] is None
    else:
        assert data["confidence_score"] == pytest.approx(expected)
    assert data["risk_level"] is None


def test_unavailable_summary_and_old_archives_keep_separate_scores():
    from app.engine.agents.stage_4.summary_agent import _default_structured_data, _ensure_required_fields
    from app.services.reports_service import _extract_structured_fields

    failed = _default_structured_data()
    assert failed["summary_fallback"] and failed["model_confidence"] is None
    assert failed["risk_assessment"]["score"] is None
    for raw in ({}, {"model_confidence": False}, {"model_confidence": "NaN"}):
        summary = _ensure_required_fields({"final_signal": "Buy", **raw})
        assert summary["final_signal"] == "Buy" and not summary["summary_fallback"]
        assert summary["model_confidence"] is None
        assert summary["risk_assessment"]["level"] is None
    old = _extract_structured_fields({"confidence_score": 0.7, "risk_level": "高"})
    assert old["confidence_score"] == 0.7 and old["risk_level"] == "高"
    legacy = _extract_structured_fields({"structured_summary": {
        "summary_fallback": True, "model_confidence": 0, "risk_assessment": {"level": "High", "score": 10},
    }})
    assert legacy["confidence_score"] is None and legacy["risk_level"] is None


async def test_decision_export_preserves_missing_and_zero(real_mongo_db):
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from app.core.config import settings
    from app.services.analysis import AnalysisService
    from app.utils.runtime_paths import get_analysis_results_dir

    base = get_analysis_results_dir(settings.RUNTIME_BASE_DIR)
    with TemporaryDirectory(dir=base, prefix="test-score-") as directory:
        symbol = Path(directory).name
        files = await AnalysisService()._save_modular_reports_to_data_dir({
            "analysis_date": "2026-11-10",
            "decision": {"action": "持有", "confidence": None, "risk_score": 0, "target_price": None, "reasoning": "量能不足"},
        }, symbol)
        content = Path(files["final_trade_decision"]).read_text(encoding="utf-8")
        assert "**置信度**: 暂无" in content and "**风险评分**: 0.0%" in content
        assert "量能不足" in content and "None" not in content
        assert (Path(directory) / "2026-11-10" / "analysis_metadata.json").is_file()


def test_legacy_failure_is_marked_on_read_without_rewriting_or_matching_partial_reports():
    from app.services.reports_service import _extract_structured_fields

    summary = {"final_signal": "Hold", "model_confidence": 0, "analysis_summary": "数据获取失败，无法生成报告。"}
    result = _extract_structured_fields({"structured_summary": summary})
    assert result["confidence_score"] is None and result["structured_summary"]["summary_fallback"]
    assert "summary_fallback" not in summary
    summary["analysis_summary"] = "资金数据获取失败，仍可根据日线观察趋势。"
    result = _extract_structured_fields({"structured_summary": summary})
    assert result["confidence_score"] == 0
    assert not result["structured_summary"].get("summary_fallback")


def test_evidence_alone_does_not_hide_a_trader_score():
    from app.services.analysis.executor import _derive_confidence_and_risk
    from app.services.reports_service import _extract_structured_fields

    evidence = {"data_evidence": [{"symbol": "000001", "as_of": "2026-11-09"}]}
    decision = {"action": "持有", "confidence": 0.01}
    assert _derive_confidence_and_risk(decision, evidence) == (1.0, None)
    doc = {"structured_summary": evidence, "decision": decision, "confidence_score": 1.0}
    assert _extract_structured_fields(doc)["confidence_score"] == 0.01
    assert _extract_structured_fields({"structured_summary": evidence})["confidence_score"] is None


@pytest.mark.parametrize("fallback", [True, False])
async def test_result_never_promotes_placeholder_to_an_explicit_recommendation(real_mongo_db, fallback):
    from app.engine.runtime import _no_terminal_decision
    from app.routers.analysis import get_task_result

    tid = f"result-action-{uuid.uuid4().hex}"
    decision = _no_terminal_decision() if fallback else {"action": "观望", "confidence": 0}
    report = "只有市场技术分析师发布了这份日线观察记录，尚未确认突破。"
    await real_mongo_db.analysis_reports.insert_one({
        "task_id": tid, "analysis_id": f"000001_{tid}", "stock_symbol": "000001",
        "decision": decision, "reports": {"market_report": report},
        "structured_summary": {"data_evidence": [{"symbol": "000001"}]},
    })
    try:
        result = (await get_task_result(tid, {"is_admin": True}))["data"]
        assert result["reports"]["market_report"] == report
        if fallback:
            assert result["recommendation"] == "本次未生成交易决策"
            assert result["key_points"] == []
            assert result["decision"]["decision_fallback"] is True
        else:
            assert "操作: 观望" in result["recommendation"]
            assert "操作建议: 观望" in result["key_points"]
            assert result["confidence_score"] == 0
    finally:
        await real_mongo_db.analysis_reports.delete_one({"task_id": tid})


async def test_markdown_never_promotes_placeholder_or_overwrites_real_analyst_text(real_mongo_db):
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from app.core.config import settings
    from app.engine.runtime import _no_terminal_decision
    from app.services.analysis import AnalysisService
    from app.utils.runtime_paths import get_analysis_results_dir

    with TemporaryDirectory(dir=get_analysis_results_dir(settings.RUNTIME_BASE_DIR), prefix="test-score-") as folder:
        files = await AnalysisService()._save_modular_reports_to_data_dir({
            "analysis_date": "2026-11-10",
            "decision": _no_terminal_decision(),
            "reports": {"market_report": "日线观察记录"},
        }, Path(folder).name)
        assert Path(files["market_report"]).read_text(encoding="utf-8") == "日线观察记录"
        content = Path(files["final_trade_decision"]).read_text(encoding="utf-8")
        assert "本次未生成交易决策" in content
        assert "观望" not in content and "**置信度**" not in content
