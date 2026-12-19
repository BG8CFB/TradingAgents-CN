"""报告事件完整性回归（真实 EventSink + 真实 MongoDB，无 mock/假发射器/假 DB）。

覆盖契约（docs/design/03-report-events.md）：
- pipeline._emit_report_ready 与 submission.commit_submission 共用统一判定
- 有效稿沿用 report_ready 字段与顺序；正常长篇局部失败不误判
- 空白内容仅发 report_failed/empty_report；占位/失败说明/伪工具控制标签仅发
  report_failed/invalid_report，携带原字段与固定 reason、不含原文
- 未变化稿件不产生新事件；落库与回放可读
"""

import json
import uuid

import pytest

from app.engine.agents.stage_4.summary_agent import _process_summary_result
from app.engine.orchestrator.block_trade_review import build_block_facts
from app.engine.orchestrator.data_evidence import build_data_evidence, finalize_data_evidence
from app.engine.orchestrator.pipeline import _emit_report_ready
from app.engine.orchestrator.registry import report_title
from app.engine.orchestrator.workflow.submission import (
    BLOCK_AMOUNT_FAILURE,
    INDEX_CUTOFF_FAILURE,
    PRICE_MOVE_FAILURE,
    MA_COMPARISON_FAILURE,
    WINDOW_FAILURE,
    SUBMISSION_FALLBACK,
    SUBMISSION_STRUCTURED,
    Submission,
    SubmissionBox,
    SubmissionError,
    commit_submission,
    finalize_submission,
    make_submit_report_tool,
)
from app.llm.events import EventSink
from app.services.analysis_events import EVENTS_COLLECTION, load_events, persist_events
from tests.data import conftest as data_fixtures

real_mongo_db = data_fixtures.real_mongo_db

NORMAL = "市场分析正文：均线多头排列，成交量温和放大。"
LONG_WITH_LOCAL_FAILURE = "正常分析内容" * 50 + "\n| 政策监管类 | 0条 | 无相关新闻（数据获取失败）|"
PLACEHOLDER = "⚠️ 分析师未生成有效报告（工具调用轮数达到上限）。"
TOOL_BOUNDARY = '<｜tool▁calls▁begin｜>\n<｜tool▁call▁begin｜>\n<｜tool▁call▁end｜>'
TOOL_MARKUP = "".join(
    [
        "<",
        "|dsml",
        "|function_calls",
        ">",
        "<",
        "|dsml",
        "|invoke",
        ' name="calc_batch"',
        ">",
        "</",
        "|dsml",
        "|invoke",
        ">",
        "</",
        "|dsml",
        "|function_calls",
        ">",
    ]
)
SHORT_FAILURE = "数据获取失败"

SYMBOL, AS_OF = "300750", "2026-11-09"
TRADES = [
    {"symbol": SYMBOL, "trade_date": "2026-11-05", "price": "100.00", "volume": "100",
     "amount": "64985200.00", "detail_status": "grouped"},
    {"symbol": SYMBOL, "trade_date": "2026-11-05", "price": "100.00", "volume": "100",
     "amount": "50593900.00", "detail_status": "grouped"},
]
BAD_ARITH = ("2026-11-05 大宗交易共两笔，成交金额分别为 65,985,200 元和 "
             "50,593,900 元，合计 115,579,100 元。")
GOOD_REPORT_FILLER = (
    "市场环境与量价结构保持稳定，本报告仅依据已核实的同源数据证据进行客观梳理，"
    "不引用未经核验的传闻或推测。后续将持续跟踪成交活跃度、资金结构与风险控制指标，"
    "并在数据更新后复核结论。本报告不构成投资建议，所有数值均来自所列证据编号对应的原始工具结果，"
    "本报告仅用于研究与信息整理，不对任何个体投资决策承担责任。"
    "请结合自身风险承受能力独立判断。"
)


def _block_trade_entry():
    """真实 ToolResult 经 build_data_evidence 生成同源证据（含 block_trade_facts）。"""
    scope = {"shown": len(TRADES), "truncated": False, "legacy": False, "incomplete_amounts": False}
    payload = json.dumps({"status": "success", "data": json.dumps(TRADES, ensure_ascii=False),
                          "block_trade_scope": scope}, ensure_ascii=False)
    entry = build_data_evidence(
        tool_id="block_trade", display_name="大宗交易", symbol=SYMBOL, as_of=AS_OF, payload=payload
    )
    assert entry is not None
    assert entry["block_trade_facts"] == build_block_facts(
        json.loads(payload), symbol=SYMBOL, as_of=AS_OF
    )
    return entry


def _evidence_match(ref: str) -> str:
    return (f"2026-11-05 [{ref}] 大宗交易两笔，50,593,900 元和 "
            "64,985,200 元，合计 115,579,100 元。")


def _make_sink(task_id: str) -> EventSink:
    """真实 EventSink：实时回调省略，落库经生产 persist_events 写入真实 MongoDB。"""

    async def _persist(batch):
        await persist_events([ev.to_dict() for ev in batch])

    return EventSink(task_id=task_id, on_persist=_persist, persist_batch=1)


@pytest.fixture
async def event_task_id(real_mongo_db):
    task_id = f"report-event-{uuid.uuid4().hex[:8]}"
    yield task_id
    await real_mongo_db[EVENTS_COLLECTION].delete_many({"task_id": task_id})


def test_summary_agent_keeps_legacy_imports_and_classification():
    from app.engine import report_integrity
    from app.engine.agents.stage_4 import summary_agent

    assert summary_agent.classify_summary_input is report_integrity.classify_summary_input
    assert summary_agent.assess_summary_inputs is report_integrity.assess_summary_inputs
    assert summary_agent._is_invalid_report is report_integrity._is_invalid_report
    assert report_integrity.classify_report_content(NORMAL) == "valid"
    assert report_integrity.classify_report_content(LONG_WITH_LOCAL_FAILURE) == "valid"
    assert report_integrity.classify_report_content("⚠️ 风险提示\n" + LONG_WITH_LOCAL_FAILURE) == "valid"
    assert report_integrity.classify_report_content(PLACEHOLDER) == "invalid"
    for value in (TOOL_MARKUP, TOOL_BOUNDARY, '<tool_call name="submit_report">', '＜／ＴＯＯＬ＿ＣＡＬＬＳ＞'):
        assert report_integrity.classify_report_content(value) == "invalid"
    assert report_integrity.classify_report_content("<tool_callback>正常分析</tool_callback>") == "valid"
    assert report_integrity.classify_report_content("  ") == "empty"
    assert report_integrity.classify_report_content(None) == "empty"


@pytest.mark.requires_db
async def test_pipeline_emit_classification_and_diff(event_task_id):
    sink = _make_sink(event_task_id)
    before = {"unchanged_report": "同一份正文", "changed_report": "旧正文"}
    update = {
        "reports": {
            "unchanged_report": "同一份正文",
            "changed_report": "新正文",
            "market_report": NORMAL,
            "news_report": "   ",
            "fundamentals_report": PLACEHOLDER,
            "sentiment_report": TOOL_MARKUP,
            "short_failure_report": SHORT_FAILURE,
            "long_report": LONG_WITH_LOCAL_FAILURE,
        }
    }
    await _emit_report_ready(
        sink, update, agent_key="market", phase="analysts", before_reports=before
    )
    events = await load_events(event_task_id)
    expected = [
        ("changed_report", "report_ready", ""),
        ("market_report", "report_ready", ""),
        ("news_report", "report_failed", "empty_report"),
        ("fundamentals_report", "report_failed", "invalid_report"),
        ("sentiment_report", "report_failed", "invalid_report"),
        ("short_failure_report", "report_failed", "invalid_report"),
        ("long_report", "report_ready", ""),
    ]
    assert [e["seq"] for e in events] == list(range(1, len(expected) + 1))
    assert len(events) == len(expected)
    for ev, (key, event_type, reason) in zip(events, expected):
        assert ev["event_type"] == event_type
        assert ev["agent_key"] == "market"
        assert ev["phase"] == "analysts"
        payload = ev["payload"]
        assert payload["report_key"] == key
        assert payload["title"]
        if event_type == "report_ready":
            assert set(payload) == {"report_key", "title", "content"}
        else:
            assert set(payload) == {"report_key", "title", "reason"}
            assert payload["reason"] == reason
            assert "content" not in payload
    assert events[0]["payload"]["content"] == "新正文"
    assert events[1]["payload"]["content"] == NORMAL
    assert events[6]["payload"]["content"] == LONG_WITH_LOCAL_FAILURE
    for ev in events:
        if ev["event_type"] == "report_failed":
            dumped = str(ev["payload"])
            for raw in (PLACEHOLDER, TOOL_MARKUP, SHORT_FAILURE):
                assert raw not in dumped
    assert all(e["payload"]["report_key"] != "unchanged_report" for e in events)


@pytest.mark.requires_db
async def test_commit_submission_matches_contract_and_skips_unchanged(event_task_id):
    sink = _make_sink(event_task_id)
    state = {"reports": {}}
    await commit_submission(
        Submission(content=NORMAL, source=SUBMISSION_STRUCTURED),
        state=state,
        report_key="market_report",
        event_sink=sink,
        agent_key="market",
        phase="analysts",
    )
    await commit_submission(
        Submission(content=PLACEHOLDER, source=SUBMISSION_FALLBACK),
        state=state,
        report_key="fundamentals_report",
        event_sink=sink,
        agent_key="fundamentals",
        phase="analysts",
    )
    await commit_submission(
        Submission(content="  ", source=SUBMISSION_FALLBACK),
        state=state,
        report_key="news_report",
        event_sink=sink,
        agent_key="news",
        phase="analysts",
    )
    # 未变化稿件不产生新事件；原始失败说明仍留存在黑板供追溯
    await commit_submission(
        Submission(content=NORMAL, source=SUBMISSION_STRUCTURED),
        state=state,
        report_key="market_report",
        event_sink=sink,
        agent_key="market",
        phase="analysts",
    )
    await commit_submission(
        Submission(content="更新后的市场正文。", source=SUBMISSION_STRUCTURED),
        state=state,
        report_key="market_report",
        event_sink=sink,
        agent_key="market",
        phase="analysts",
    )
    events = await load_events(event_task_id)
    assert [e["event_type"] for e in events] == [
        "report_ready",
        "report_failed",
        "report_failed",
        "report_ready",
    ]
    assert [e["seq"] for e in events] == [1, 2, 3, 4]
    first = events[0]["payload"]
    assert first == {
        "report_key": "market_report",
        "title": report_title("market_report", ""),
        "content": NORMAL,
        "submission": SUBMISSION_STRUCTURED,
    }
    failed_invalid = events[1]["payload"]
    assert failed_invalid == {
        "report_key": "fundamentals_report",
        "title": report_title("fundamentals_report", ""),
        "reason": "invalid_report",
    }
    failed_empty = events[2]["payload"]
    assert failed_empty == {
        "report_key": "news_report",
        "title": report_title("news_report", ""),
        "reason": "empty_report",
    }
    last = events[3]["payload"]
    assert last["content"] == "更新后的市场正文。"
    assert last["submission"] == SUBMISSION_STRUCTURED
    assert state["reports"]["fundamentals_report"] == PLACEHOLDER
    assert state["reports"]["news_report"] == "  "


@pytest.mark.requires_db
async def test_both_emit_points_share_identical_failure_contract(event_task_id):
    sink = _make_sink(event_task_id)
    await _emit_report_ready(
        sink,
        {"reports": {"market_report": TOOL_MARKUP}},
        agent_key="market",
        phase="analysts",
        before_reports={},
    )
    await commit_submission(
        Submission(content=TOOL_MARKUP, source=SUBMISSION_FALLBACK),
        state={"reports": {}},
        report_key="market_report",
        event_sink=sink,
        agent_key="market",
        phase="analysts",
    )
    events = await load_events(event_task_id)
    assert [e["event_type"] for e in events] == ["report_failed", "report_failed"]
    assert events[0]["agent_key"] == events[1]["agent_key"] == "market"
    assert events[0]["phase"] == events[1]["phase"] == "analysts"
    assert events[0]["payload"] == events[1]["payload"]
    assert events[0]["payload"]["reason"] == "invalid_report"


@pytest.mark.requires_db
async def test_conflict_rejected_then_fallback_failed_then_retry_ready_once(event_task_id):
    entry = _block_trade_entry()
    ref = entry["ref"]
    good = _evidence_match(ref) + GOOD_REPORT_FILLER
    assert len(good) > 200
    sink = _make_sink(event_task_id)
    state = {"reports": {}}
    box = SubmissionBox(evidence=(entry,))
    tool = make_submit_report_tool(
        box,
        node_type="analyst",
        report_key="market_analysis",
        state=state,
        event_sink=sink,
        agent_key="market",
        phase="analysts",
    )

    # 确定冲突被拒绝：不污染 box / 黑板，不产生 report_ready 或 report_failed，保留修正机会
    with pytest.raises(SubmissionError, match="两笔分项之和"):
        await tool.handler(content=BAD_ARITH)
    assert box.value is None
    assert state == {"reports": {}}
    assert await load_events(event_task_id) == []

    # 未修正降级：固定失败占位、清空结构化字段，只发 report_failed 且不含错误金额
    failed = finalize_submission(
        box, final_text=BAD_ARITH, fallback_fields={"final_signal": "Buy"}
    )
    assert failed.source == SUBMISSION_FALLBACK
    assert failed.content.startswith("❌ 分析失败")
    assert failed.fields == {}
    assert box.value is None
    wrong_numbers = ("65,985,200", "50,593,900", "115,579,100")
    for wrong in wrong_numbers:
        assert wrong not in failed.content
    await commit_submission(
        failed,
        state=state,
        report_key="market_analysis",
        event_sink=sink,
        agent_key="market",
        phase="analysts",
    )
    failed_events = await load_events(event_task_id)
    assert [e["event_type"] for e in failed_events] == ["report_failed"]
    assert failed_events[0]["seq"] == 1
    assert failed_events[0]["agent_key"] == "market"
    assert failed_events[0]["phase"] == "analysts"
    assert failed_events[0]["payload"] == {
        "report_key": "market_analysis",
        "title": report_title("market_analysis", ""),
        "reason": "invalid_report",
    }
    for wrong in wrong_numbers:
        assert wrong not in str(failed_events[0])
        assert wrong not in state["reports"]["market_analysis"]

    # 错误后重提正确报告：经 commit_submission 落库一条 report_ready，内容等于正确报告
    assert (await tool.handler(content=good)).startswith("✅")
    assert box.value is not None
    assert box.value.content == good
    assert box.value.source == SUBMISSION_STRUCTURED
    assert state["reports"]["market_analysis"] == good

    events = await load_events(event_task_id)
    assert [e["event_type"] for e in events] == ["report_failed", "report_ready"]
    assert [e["seq"] for e in events] == [1, 2]
    assert events[0]["payload"] == failed_events[0]["payload"]
    assert events[1]["agent_key"] == "market"
    assert events[1]["phase"] == "analysts"
    assert events[1]["payload"] == {
        "report_key": "market_analysis",
        "title": report_title("market_analysis", ""),
        "content": good,
        "submission": SUBMISSION_STRUCTURED,
    }


def _summary_long_json(risk_text: str) -> str:
    return json.dumps(
        {
            "key_indicators": {"entry_price": "10"},
            "model_confidence": 50,
            "risk_assessment": {"level": "High", "score": 8.0, "description": risk_text},
            "analysis_summary": GOOD_REPORT_FILLER * 3,
            "investment_recommendation": "持有",
            "final_signal": "Hold",
            "data_cutoff": AS_OF,
            "freshness": {"block_trade": "fresh"},
            "uncertainty": "无",
            "non_investment_advice": True,
        },
        ensure_ascii=False,
    )


@pytest.mark.requires_db
async def test_summary_amount_failure_emits_single_event_and_clean_json_succeeds(
    event_task_id,
):
    entry = _block_trade_entry()
    ref = entry["ref"]
    sink = _make_sink(event_task_id)
    state = {
        "_data_evidence": {"market_analysis": [entry]},
        "_event_sink": sink,
        "trade_date": AS_OF,
    }
    box = SubmissionBox()
    make_submit_report_tool(box, node_type="summarizer", state=state)
    assert box.evidence == (entry,)

    # 同日同源错配但算术自洽（66,000,000 + 49,579,100 = 115,579,100）
    conflict = (
        f"2026-11-05 [{ref}] 大宗交易共两笔，金额 66,000,000 元和 "
        "49,579,100 元，合计 115,579,100 元。"
    )
    failed_text = _summary_long_json(conflict)
    assert len(failed_text) > 500
    failed = finalize_submission(box, final_text=failed_text)
    assert failed.source == SUBMISSION_FALLBACK
    assert failed.content == BLOCK_AMOUNT_FAILURE
    assert failed.fields == {}
    assert box.value is None

    failed_summary = await _process_summary_result(failed, state)
    assert failed_summary["degraded"] is True
    assert failed_summary["summary_fallback"] is True
    assert failed_summary["analysis_summary"] == BLOCK_AMOUNT_FAILURE
    assert failed_summary["risk_assessment"]["description"] == BLOCK_AMOUNT_FAILURE
    assert "reports" not in state
    for raw in (conflict, "66,000,000", "49,579,100", "115,579,100"):
        assert raw not in str(failed_summary)

    events = await load_events(event_task_id)
    assert len(events) == 1
    assert events[0]["seq"] == 1
    assert events[0]["event_type"] == "report_failed"
    assert events[0]["agent_key"] == "summary"
    assert events[0]["phase"] == "summary"
    assert events[0]["payload"] == {
        "report_key": "structured_summary",
        "title": report_title("structured_summary", ""),
        "reason": "invalid_report",
    }
    assert conflict not in str(events[0])
    for raw in ("66,000,000", "49,579,100", "115,579,100"):
        assert raw not in str(events[0])

    clean_risk = _evidence_match(ref)
    clean_text = _summary_long_json(clean_risk)
    assert len(clean_text) > 500
    for content in (clean_text, f"```json\n{clean_text}\n```"):
        clean_box = SubmissionBox()
        make_submit_report_tool(clean_box, node_type="summarizer", state=state)
        clean = finalize_submission(clean_box, final_text=content)
        assert clean.source == SUBMISSION_FALLBACK
        assert clean.fields == {}
        clean_summary = await _process_summary_result(clean, state)
        assert clean_summary["degraded"] is False
        assert clean_summary["summary_fallback"] is False
        assert clean_summary["risk_assessment"]["description"] == clean_risk
        assert clean_summary["analysis_summary"] == GOOD_REPORT_FILLER * 3
    assert "reports" not in state
    assert len(await load_events(event_task_id)) == 1

    no_sink_summary = await _process_summary_result(failed, {"trade_date": AS_OF})
    assert no_sink_summary["degraded"] is True
    assert no_sink_summary["analysis_summary"] == BLOCK_AMOUNT_FAILURE


def _ma_entry():
    """300750 截至 2026-11-09 的 60 日均线日线证据（真实 ref）。"""
    return {
        "tool_id": "daily_quotes",
        "ref": "D62390bf9",
        "symbol": SYMBOL,
        "as_of": AS_OF,
        "daily_stats": [
            {
                "days": 60,
                "mean_close": 313.281,
                "end_date": AS_OF,
                "price_change": {"end_close": 248.64},
            }
        ],
    }


@pytest.mark.requires_db
async def test_ma_comparison_conflict_rejected_then_corrected(event_task_id):
    entry = _ma_entry()
    sink = _make_sink(event_task_id)
    state = {"reports": {}, "_data_evidence": {"market": [entry]}}
    box = SubmissionBox(evidence=(entry,))
    tool = make_submit_report_tool(
        box, node_type="analyst", report_key="market_report", state=state,
        event_sink=sink, agent_key="market", phase="analysts",
    )
    wrong = "MA60 313.2810 高于收盘 20.6336%（计算）。"
    with pytest.raises(SubmissionError, match="分母"):
        await tool.handler(content=wrong)
    assert box.value is None and state["reports"] == {}
    assert await load_events(event_task_id) == []
    right = "MA60 313.2810 高于收盘 25.9978%（计算）。"
    assert (await tool.handler(content=right)).startswith("✅")
    assert box.value.content == right and box.value.source == SUBMISSION_STRUCTURED
    events = await load_events(event_task_id)
    assert [e["event_type"] for e in events] == ["report_ready"]
    assert events[0]["payload"]["content"] == right
    assert state["reports"] == {"market_report": right}


@pytest.mark.requires_db
async def test_summary_ma_nested_json_failure_and_fallback_emit_once(event_task_id):
    entry = _ma_entry()
    sink = _make_sink(event_task_id)
    state = {"_data_evidence": {"market": [entry]}, "_event_sink": sink, "trade_date": AS_OF}
    box = SubmissionBox()
    tool = make_submit_report_tool(box, node_type="summarizer", state=state)
    assert box.evidence == (entry,)
    wrong_text = _summary_long_json("结论：MA60 313.2810 高于收盘 20.6336%（计算）。")
    with pytest.raises(SubmissionError, match="分母"):
        await tool.handler(content=f"```json\n{wrong_text}\n```")
    assert box.value is None and "reports" not in state
    assert await load_events(event_task_id) == []
    failed = finalize_submission(box, final_text=wrong_text)
    assert failed.content == MA_COMPARISON_FAILURE and failed.fields == {}
    summary = await _process_summary_result(failed, state)
    assert summary["degraded"] and summary["analysis_summary"] == MA_COMPARISON_FAILURE
    assert summary["risk_assessment"]["description"] == MA_COMPARISON_FAILURE
    assert "reports" not in state
    events = await load_events(event_task_id)
    assert [(e["seq"], e["event_type"], e["payload"]["reason"]) for e in events] == [
        (1, "report_failed", "invalid_report")
    ]
    assert "20.6336%" not in str(summary) and "20.6336%" not in str(events)


@pytest.mark.requires_db
async def test_window_evidence_checks_analyst_and_nested_summary_before_publish(event_task_id):
    """真实报告的数字正确但窗口错写。修正前不能发布，也不能借降级保留错误文字。"""
    entry = _ma_entry()
    entry["rsi14"] = {
        "method": "sma", "periods": 14,
        "base_date": "2026-10-20", "start_date": "2026-10-21", "end_date": AS_OF,
        "gain_sum": 52.58, "loss_sum": 63.02, "value": 45.4844,
    }
    state = {"reports": {}, "_data_evidence": {"market": [entry]}, "trade_date": AS_OF}
    sink = _make_sink(event_task_id)
    box = SubmissionBox(evidence=(entry,))
    tool = make_submit_report_tool(
        box, node_type="analyst", report_key="market_report", state=state,
        event_sink=sink, agent_key="market", phase="analysts",
    )
    wrong = "| RSI(14) | 14日涨跌幅度累加，2026-10-27~11-09 | 45.4844 | [D62390bf9] |"
    with pytest.raises(SubmissionError, match="2026-10-21"):
        await tool.handler(content=wrong)
    assert box.value is None and not state["reports"]
    assert await load_events(event_task_id) == []
    corrected = wrong.replace("10-27", "10-21")
    await tool.handler(content=corrected)
    assert state["reports"]["market_report"] == corrected

    summary_box = SubmissionBox()
    submit = make_submit_report_tool(summary_box, node_type="summarizer", state=state)
    bad = _summary_long_json("观察窗口 2026-11-13（第 5 个交易日）：确认 243.34 支撑。")
    with pytest.raises(SubmissionError, match="交易日"):
        await submit.handler(content=bad)
    assert summary_box.value is None
    fallback = finalize_submission(summary_box, final_text=bad)
    assert fallback.content == WINDOW_FAILURE and not fallback.fields
    result = await _process_summary_result(fallback, state)
    assert result["degraded"] and result["analysis_summary"] == WINDOW_FAILURE
    assert "2026-11-13" not in str(result)
    assert [row["event_type"] for row in await load_events(event_task_id)] == ["report_ready"]


@pytest.mark.requires_db
async def test_price_and_index_rejection_precede_report_events_and_summary(event_task_id):
    """复现同一报告的两个错句。拒交不能先发事件，下游也不能直接发布错误原文。"""
    rows = [
        ("2026-10-22", 222.11, 225.19, 218.45, 220.41, 91935721),
        ("2026-10-23", 220, 238, 216.51, 237.6, 111479879),
        ("2026-10-26", 234.95, 241.6, 229.6, 238, 61920704),
        ("2026-10-27", 238.8, 238.8, 232.67, 233, 37504953),
        ("2026-10-28", 233.34, 234, 228.6, 229.14, 44387920),
        ("2026-10-29", 226.86, 232.11, 225.45, 229.07, 37482175),
        ("2026-10-30", 230.85, 237.57, 228.02, 232.92, 44152616),
        ("2026-11-02", 235, 244.4, 233.39, 240.19, 52279321),
        ("2026-11-03", 240.95, 253.8, 240.2, 249.32, 62350283),
        ("2026-11-04", 249.32, 255, 245.5, 252.88, 56244087),
        ("2026-11-05", 257.4, 272.19, 255.93, 264.06, 69351191),
        ("2026-11-06", 258.78, 269.89, 251.88, 254.22, 57164793),
        ("2026-11-09", 258.79, 258.79, 247.68, 248.64, 43512749),
    ]
    keys = ("trade_date", "open", "high", "low", "close", "volume")
    daily = build_data_evidence(
        tool_id="daily_quotes", display_name="日线", symbol=SYMBOL, as_of=AS_OF,
        payload=json.dumps({"status": "success", "data": [dict(zip(keys, row, strict=True)) for row in rows]}),
    )
    assert daily and len(daily["_daily_bars"]) == len(rows)
    benchmark = {
        "ref": "Dd6e8cac6", "tool_id": "market_quotes", "symbol": "399006.SZ", "as_of": AS_OF,
        "index_stats": [
            {"days": 3, "start_date": "2026-11-05", "end_date": AS_OF},
            {"days": 5, "start_date": "2026-11-03", "end_date": AS_OF},
        ],
    }
    evidence = [daily, benchmark]
    state = {"reports": {}, "_data_evidence": {"market": evidence}, "trade_date": AS_OF}
    box = SubmissionBox(evidence=tuple(evidence))
    submit = make_submit_report_tool(
        box, node_type="analyst", report_key="market_report", state=state,
        event_sink=_make_sink(event_task_id), agent_key="market", phase="analysts",
    )
    wrong = "10-23 最低 216.51 至 11-05 最高 272.19 为 +24.6006%。"
    mismatch = "[Dd6e8cac6] 基准指数 399006.SZ 日线（截止 2026-09-09 收盘，即 2026-11-09 收盘）"
    with pytest.raises(SubmissionError, match="25.7171"):
        await submit.handler(content=wrong)
    assert box.value is None and not state["reports"]
    assert await load_events(event_task_id) == []
    corrected = wrong.replace("24.6006", "25.7171")
    await submit.handler(content=corrected)
    assert state["reports"]["market_report"] == corrected
    for sentence, message, failure in (
        (wrong, "25.7171", PRICE_MOVE_FAILURE),
        (mismatch, "2026-09-09", INDEX_CUTOFF_FAILURE),
    ):
        downstream = SubmissionBox()
        summarize = make_submit_report_tool(downstream, node_type="summarizer", state=state)
        bad = _summary_long_json(sentence)
        with pytest.raises(SubmissionError, match=message):
            await summarize.handler(content=bad)
        assert downstream.value is None
        fallback = finalize_submission(downstream, final_text=bad)
        assert fallback.content == failure and not fallback.fields
        result = await _process_summary_result(fallback, state)
        assert result["degraded"] and result["analysis_summary"] == failure
        assert sentence not in str(result)

    finalize_data_evidence(state)
    events = await load_events(event_task_id)
    assert [event["event_type"] for event in events] == ["report_ready"]
    assert "_daily_bars" not in str(events) and "_daily_bars" not in str(state)
    assert state["structured_summary"]["data_evidence"][0]["ref"] == daily["ref"]
