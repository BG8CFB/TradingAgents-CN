"""发布前按真实报告、摘要和决策的独立可用性判定是否存在分析内容。"""

import pytest

from app.engine import report_integrity
from app.engine.orchestrator.state import investment_report_content
from app.engine.runtime import _no_terminal_decision, _structured_decision

_FAILURE = "❌ 分析失败：拒绝非模型输出"
_MARKUP = "<｜DSML｜function_calls>"


def test_only_failed_analyst_and_no_terminal_decision():
    result = {
        "reports": {"market_report": _FAILURE},
        "decision": _no_terminal_decision(),
        "structured_summary": {"data_evidence": [{"symbol": "000001"}]},
        "summary": "分析任务执行完成",
    }
    assert not report_integrity.has_analysis_output(result)
    result["reports"]["market_report"] = "短期成交量回落，价格仍在前期区间内。"
    assert report_integrity.has_analysis_output(result)
    result["reports"]["news_report"] = _FAILURE
    assert report_integrity.has_analysis_output(result)


@pytest.mark.parametrize(
    "result",
    [
        {},
        {"reports": {"market_report": None, "news_report": " ", "other": {"code": "error"}}},
        {"reports": {"market_report": _MARKUP}},
        {"reports": {"market_report": _FAILURE}, "summary": "分析任务执行完成"},
        {"reports": {"summary_report": "系统错误：无法生成分析摘要"}},
        {"reports": {"trader": "⚠️ 交易员未能生成有效投资计划（已达到轮次上限）。"}},
        {"reports": {"risk": "⚠️ 首席风控官节点执行异常，未能生成有效裁决报告。"}},
        {"structured_summary": {"analysis_summary": " ", "final_signal": "Buy"}},
        {"structured_summary": {"analysis_summary": _MARKUP}},
        {"structured_summary": {"analysis_summary": "系统错误：无法生成分析摘要。"}},
        {"structured_summary": {"analysis_summary": "分析失败"}},
        {"structured_summary": {"analysis_summary": "分析失败：未收到有效内容"}},
        {"structured_summary": {"analysis_summary": "市场数据获取失败"}},
        {"structured_summary": {"analysis_summary": "无建议", "final_signal": "Hold"}},
        {"structured_summary": {"data_evidence": [{"symbol": "000001"}]}},
        {"structured_summary": {"investment_recommendation": "买入", "final_signal": "Buy"}},
        {"structured_summary": {"summary_fallback": True, "analysis_summary": "行情回暖"}},
        {"structured_summary": {"summary_fallback": True}, "summary": "无建议"},
        {"summary": "JSON解析失败，无法生成分析摘要"},
        {"decision": {"action": "持有", "reasoning": "输入信号无效，默认持有建议"}},
        {"decision": {"action": "持有", "reasoning": _FAILURE}},
        {"decision": {"action": "买入", "reasoning": _MARKUP}},
        {"decision": {"action": "Hold", "reasoning": "系统错误：无法生成分析摘要"}},
        {"decision": {"action": "无建议"}},
        {"decision": _no_terminal_decision(), "summary": "观望"},
    ],
)
def test_placeholders_and_metadata_are_not_analysis(result):
    assert not report_integrity.has_analysis_output(result)


def test_node_placeholders_are_invalid_but_introductory_risk_warnings_are_valid():
    classify = report_integrity.classify_report_content
    assert classify("⚠️ 交易员节点执行异常，未能生成有效投资计划。") == "invalid"
    assert classify("⚠️ 研究经理未能生成有效裁决报告（模型输出为空）。") == "invalid"
    assert classify("⚠️ 市场波动较大，注意回撤风险。\n短期量能温和放大。") == "valid"


def test_all_failed_debate_rounds_are_not_a_report_but_a_real_round_is():
    debate = {"rounds": [{"bull": "❌ 多方研究员节点执行失败：未取得模型响应"}]}
    reports = {"bull_report": investment_report_content(debate, "bull")}
    assert not report_integrity.has_analysis_output({"reports": reports})
    debate["rounds"].append({"bull": "成交量回升，突破前高仍需观察。"})
    reports["bull_report"] = investment_report_content(debate, "bull")
    assert report_integrity.has_analysis_output({"reports": reports})


@pytest.mark.parametrize(
    "result",
    [
        {"reports": {}, "summary": "本期量能温和放大。"},
        {"summary": "此次分析"},
        {"structured_summary": {"analysis_summary": "成交量回升，趋势改善。"}},
        {"structured_summary": {"analysis_summary": "新闻数据获取失败，行情仍支持买入", "final_signal": "Buy"}},
        {"decision": {"action": "买入", "reasoning": "新闻数据获取失败，行情仍支持买入"}},
        {"decision": {"action": "Sell", "reasoning": "成交量连续回落。"}},
        {"decision": _structured_decision({"trader_decision_signal": {"action": "持有"}})},
    ],
)
def test_independent_analysis_and_legacy_outputs_are_deliverable(result):
    assert report_integrity.has_analysis_output(result)
    if not result.get("summary"):
        assert report_integrity.has_analysis_output({**result, "reports": {"news_report": _FAILURE}})
