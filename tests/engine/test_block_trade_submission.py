"""大宗交易金额提交链路回归：真实 handler / SubmissionBox / finalize_submission，无 mock。"""

import asyncio
import json

import pytest

from app.engine.orchestrator.data_evidence import build_data_evidence
from app.engine.orchestrator.workflow.submission import (
    SUBMISSION_FALLBACK,
    SUBMISSION_STRUCTURED,
    SubmissionBox,
    SubmissionError,
    finalize_submission,
    make_submit_report_tool,
)

SYMBOL, AS_OF = "300750", "2026-11-09"
TRADES = [
    {
        "symbol": SYMBOL,
        "trade_date": "2026-11-05",
        "price": "100.00",
        "volume": "100",
        "amount": "64985200.00",
        "detail_status": "grouped",
    },
    {
        "symbol": SYMBOL,
        "trade_date": "2026-11-05",
        "price": "100.00",
        "volume": "100",
        "amount": "50593900.00",
        "detail_status": "grouped",
    },
]
BAD_ARITH = "2026-11-05 大宗交易共两笔，成交金额分别为 65,985,200 元和 50,593,900 元，合计 115,579,100 元。"
GOOD_PLAIN = "2026-11-05 大宗交易两笔，64,985,200 元和 50,593,900 元，合计 115,579,100 元。"
BAD_NUMBERS = ("66,000,000", "49,579,100", "115,579,100")


def _evidence_entry():
    """按主控契约：真实 ToolResult 经 build_data_evidence 实际生成金额事实。"""
    scope = {"shown": len(TRADES), "truncated": False, "legacy": False, "incomplete_amounts": False}
    payload = json.dumps(
        {"status": "success", "data": json.dumps(TRADES, ensure_ascii=False), "block_trade_scope": scope},
        ensure_ascii=False,
    )
    entry = build_data_evidence(
        tool_id="block_trade", display_name="大宗交易", symbol=SYMBOL, as_of=AS_OF, payload=payload
    )
    assert entry is not None
    assert entry["block_trade_facts"] == {"2026-11-05": ["64985200.00", "50593900.00"]}
    return entry


def _summary_fields(**overrides):
    fields = {
        "key_indicators": {"entry_price": "10"},
        "model_confidence": 50,
        "risk_assessment": {"level": "Low", "score": 2.0, "description": "低风险"},
        "analysis_summary": "摘要无冲突",
        "investment_recommendation": "持有",
        "final_signal": "Hold",
        "data_cutoff": AS_OF,
        "freshness": {"block_trade": "fresh"},
        "uncertainty": "无",
        "non_investment_advice": True,
    }
    fields.update(overrides)
    return fields


def _run(tool, **payload):
    return asyncio.run(tool.handler(**payload))


def _evidence_conflict(ref):
    return f"2026-11-05 [{ref}] 大宗交易共两笔，金额 66,000,000 元和 49,579,100 元，合计 115,579,100 元。"


def _evidence_match(ref):
    return f"2026-11-05 [{ref}] 大宗交易两笔，50,593,900 元和 64,985,200 元，合计 115,579,100 元。"


def test_analyst_conflicts_rejected_without_polluting_state_then_retry():
    entry = _evidence_entry()
    state = {"reports": {}}
    box = SubmissionBox(evidence=(entry,))
    tool = make_submit_report_tool(box, node_type="analyst", report_key="market_analysis", state=state)
    with pytest.raises(SubmissionError, match="两笔分项之和"):
        _run(tool, content=BAD_ARITH)
    with pytest.raises(SubmissionError, match="同源证据"):
        _run(tool, content=_evidence_conflict(entry["ref"]))
    assert box.value is None and state == {"reports": {}}
    good = _evidence_match(entry["ref"])
    assert _run(tool, content=good).startswith("✅")
    assert box.value.content == good and box.value.source == SUBMISSION_STRUCTURED
    assert state["reports"]["market_analysis"] == good
    assert finalize_submission(box, final_text=BAD_ARITH) is box.value


def test_analyst_explicit_empty_evidence_is_not_filled_from_state():
    entry = _evidence_entry()
    state = {"_data_evidence": {"market_analysis": [entry]}, "reports": {}}
    box = SubmissionBox(evidence=[])
    tool = make_submit_report_tool(box, node_type="analyst", report_key="market_analysis", state=state)
    assert box.evidence == []
    conflict = _evidence_conflict(entry["ref"])
    assert _run(tool, content=conflict).startswith("✅")
    assert box.value.content == conflict and box.value.source == SUBMISSION_STRUCTURED


def test_grouped_state_evidence_checks_summarizer_text_fields():
    entry = _evidence_entry()
    state = {"_data_evidence": {"market_analysis": [entry]}}
    box = SubmissionBox()
    tool = make_submit_report_tool(box, node_type="summarizer", report_key="structured_summary", state=state)
    bad_summary = _evidence_conflict(entry["ref"])
    with pytest.raises(SubmissionError, match="同源证据"):
        _run(tool, content="报告正文无冲突。", **_summary_fields(analysis_summary=bad_summary))
    assert box.value is None and "reports" not in state and len(box.evidence) == 1
    assert _run(tool, content="报告正文无冲突。", **_summary_fields(analysis_summary=GOOD_PLAIN)).startswith("✅")
    assert box.value.fields["analysis_summary"] == GOOD_PLAIN
    assert state["reports"]["structured_summary"] == "报告正文无冲突。"


def test_summarizer_rejects_nested_risk_description_and_nested_list():
    entry = _evidence_entry()
    conflict = _evidence_conflict(entry["ref"])
    state = {"_data_evidence": {"market_analysis": [entry]}}
    box = SubmissionBox()
    tool = make_submit_report_tool(box, node_type="summarizer", report_key="structured_summary", state=state)
    risk = {"level": "High", "score": 8.0, "description": conflict}
    with pytest.raises(SubmissionError, match="同源证据"):
        _run(tool, content="正文无冲突。", **_summary_fields(risk_assessment=risk))
    nested = {"level": "Low", "score": 2.0, "description": "低风险", "notes": [conflict]}
    with pytest.raises(SubmissionError, match="同源证据"):
        _run(tool, content="正文无冲突。", **_summary_fields(risk_assessment=nested))
    refs = [{"title": "来源", "url": "", "summary": conflict}]
    with pytest.raises(SubmissionError, match="同源证据"):
        _run(tool, content="正文无冲突。", **_summary_fields(analysis_reference=refs))
    assert box.value is None and "reports" not in state


def test_trader_reasoning_checked_and_unrelated_numbers_pass():
    entry = _evidence_entry()
    state = {"reports": {}}
    box = SubmissionBox(evidence=(entry,))
    tool = make_submit_report_tool(box, node_type="trader", report_key="trader_decision", state=state)
    with pytest.raises(SubmissionError, match="同源证据"):
        _run(tool, content="正文无冲突。", action="持有", reasoning=_evidence_conflict(entry["ref"]))
    assert box.value is None and state == {"reports": {}}
    unrelated = "当日成交额 65,985,200 元与 50,593,900 元合计 115,579,100 元，目标价 88.80 元。"
    assert _run(tool, content="正文无冲突。", action="持有", reasoning=unrelated).startswith("✅")
    assert box.value.fields["reasoning"] == unrelated


def test_state_evidence_only_block_trade_and_assembled_once():
    entry = _evidence_entry()
    other = {"tool_id": "daily_quotes", "ref": "Ddeadbeef"}
    state = {"_data_evidence": {"market": [entry, other, "invalid"]}}
    box = SubmissionBox()
    tool = make_submit_report_tool(box, node_type="trader", report_key="trader_decision", state=state)
    assert box.evidence == (entry,)
    state["_data_evidence"] = {}
    with pytest.raises(SubmissionError, match="同源证据"):
        _run(tool, content="正文无冲突。", action="持有", reasoning=_evidence_conflict(entry["ref"]))

    late_state = {}
    late_box = SubmissionBox()
    late_tool = make_submit_report_tool(late_box, node_type="trader", report_key="trader_decision", state=late_state)
    late_state["_data_evidence"] = {"market": [entry]}
    conflict = _evidence_conflict(entry["ref"])
    assert _run(late_tool, content="正文无冲突。", action="持有", reasoning=conflict).startswith("✅")
    assert late_box.evidence == ()


def test_finalize_rejects_conflict_in_long_json_direct_and_fenced():
    entry = _evidence_entry()
    conflict = _evidence_conflict(entry["ref"])
    payload = {
        "analysis_summary": "正常摘要",
        "risk_assessment": {"level": "High", "score": 8, "description": conflict},
        "meta": {"notes": ["无关说明" * 120, "非相关 12345"]},
    }
    raw = json.dumps(payload, ensure_ascii=False)
    assert len(raw) > 500
    for text in (raw, "```json\n" + raw + "\n```"):
        box = SubmissionBox(evidence=(entry,))
        sub = finalize_submission(box, final_text=text, fallback_fields={"final_signal": "Hold"})
        assert sub.source == SUBMISSION_FALLBACK
        assert sub.content.startswith("❌ 分析失败")
        assert all(n not in sub.content for n in BAD_NUMBERS)
        assert sub.fields == {} and box.value is None


def test_finalize_json_text_values_checked_independently_and_clean_passes():
    entry = _evidence_entry()
    payload = {
        "context": f"2026-11-05 [{entry['ref']}] 大宗交易",
        "detail": "两笔 66,000,000 元和 49,579,100 元，合计 115,579,100 元。",
        "meta": "无关说明" * 200,
    }
    raw = json.dumps(payload, ensure_ascii=False)
    for text in (raw, "```json\n" + raw + "\n```"):
        box = SubmissionBox(evidence=(entry,))
        sub = finalize_submission(box, final_text=text)
        assert sub.source == SUBMISSION_FALLBACK
        assert sub.content == text and sub.fields == {}


def test_finalize_nested_fields_conflict_clears_fields_and_success_wins():
    entry = _evidence_entry()
    conflict = _evidence_conflict(entry["ref"])
    box = SubmissionBox(evidence=(entry,))
    sub = finalize_submission(
        box,
        final_text="正文无冲突。",
        fallback_fields={
            "risk_assessment": {"description": conflict},
            "final_signal": "Hold",
            "analysis_reference": [{"title": "来源", "summary": conflict}],
        },
    )
    assert sub.source == SUBMISSION_FALLBACK
    assert sub.content.startswith("❌ 分析失败")
    assert all(n not in sub.content for n in BAD_NUMBERS)
    assert sub.fields == {} and box.value is None

    ok_box = SubmissionBox(evidence=(entry,))
    ok_tool = make_submit_report_tool(ok_box, node_type="trader", report_key="trader_decision", state={"reports": {}})
    good = _evidence_match(entry["ref"])
    assert _run(ok_tool, content=good, action="持有", reasoning="理由正常").startswith("✅")
    assert (
        finalize_submission(ok_box, final_text=BAD_ARITH, fallback_fields={"analysis_summary": BAD_ARITH})
        is ok_box.value
    )


def test_finalize_unsubmitted_conflict_placeholder_clears_fields():
    entry = _evidence_entry()
    box = SubmissionBox(evidence=(entry,))
    sub = finalize_submission(
        box,
        final_text=BAD_ARITH,
        fallback_fields={"analysis_summary": BAD_ARITH, "final_signal": "Buy"},
    )
    assert sub.source == SUBMISSION_FALLBACK
    assert sub.content.startswith("❌ 分析失败")
    assert all(n not in sub.content for n in ("65,985,200", "50,593,900", "115,579,100"))
    assert sub.fields == {} and box.value is None
    clean = finalize_submission(box, final_text=GOOD_PLAIN, fallback_fields={"final_signal": "Buy"})
    assert clean.source == SUBMISSION_FALLBACK and clean.content == GOOD_PLAIN
    assert clean.fields == {"final_signal": "Buy"}
