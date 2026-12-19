"""报告事件完整性回归（真实 EventSink + 真实 MongoDB，无 mock/假发射器/假 DB）。

覆盖契约（docs/design/03-report-events.md）：
- pipeline._emit_report_ready 与 submission.commit_submission 共用统一判定
- 有效稿沿用 report_ready 字段与顺序；正常长篇局部失败不误判
- 空白内容仅发 report_failed/empty_report；占位/失败说明/伪工具控制标签仅发
  report_failed/invalid_report，携带原字段与固定 reason、不含原文
- 未变化稿件不产生新事件；落库与回放可读
"""

import uuid

import pytest

from app.engine.orchestrator.pipeline import _emit_report_ready
from app.engine.orchestrator.registry import report_title
from app.engine.orchestrator.workflow.submission import (
    SUBMISSION_FALLBACK,
    SUBMISSION_STRUCTURED,
    Submission,
    commit_submission,
)
from app.llm.events import EventSink
from app.services.analysis_events import EVENTS_COLLECTION, load_events, persist_events
from tests.data import conftest as data_fixtures

real_mongo_db = data_fixtures.real_mongo_db

NORMAL = "市场分析正文：均线多头排列，成交量温和放大。"
LONG_WITH_LOCAL_FAILURE = "正常分析内容" * 50 + "\n| 政策监管类 | 0条 | 无相关新闻（数据获取失败）|"
PLACEHOLDER = "⚠️ 分析师未生成有效报告（工具调用轮数达到上限）。"
TOOL_MARKUP = '<｜tool▁calls▁begin｜>\n<｜tool▁call▁begin｜>\n<｜tool▁call▁end｜>'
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
    assert report_integrity.classify_report_content(TOOL_MARKUP) == "invalid"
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
