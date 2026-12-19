"""Markdown 导出中真实数据证据附录的验收测试。"""
import json
import re

from app.engine.orchestrator.data_evidence import build_data_evidence
from app.engine.tools.common.tool_result import format_tool_result, success_result
from app.utils.report_exporter import report_exporter

_ROWS = [
    {"trade_date": "2024-12-30", "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2, "volume": 100000},
    {"trade_date": "2024-12-31", "open": 10.2, "high": 11.0, "low": 10.1, "close": 10.8, "volume": 120000},
]
_EXCERPT_A = "| trade_date | close |\n| --- | --- |\n| 2024-12-31 | 10.8 |"
_EXCERPT_B = "| trade_date | close |\n| --- | --- |\n| 2024-12-31 | 11.1 |"


def _evidence(rows=_ROWS, *, as_of="2024-12-31", symbol="000001", label="日线行情"):
    payload = format_tool_result(success_result(json.dumps(rows, ensure_ascii=False)))
    item = build_data_evidence(tool_id="daily_quotes", display_name=label, symbol=symbol, as_of=as_of, payload=payload)
    assert item is not None
    return item


def _doc(evidence=None, *, cutoff=None, prefetch=None, analysis_date="2025-01-05"):
    summary = {"data_evidence": evidence} if evidence is not None else {}
    if cutoff is not None:
        summary["data_cutoff"] = cutoff
    return {
        "stock_symbol": "000001",
        "analysis_date": analysis_date,
        "analysts": ["market_analyst"],
        "analysts_basis": "executed",
        "summary": "测试摘要",
        "reports": {"market_report": "市场分析正文"},
        "structured_summary": summary,
        **({"prefetch_status": prefetch} if prefetch is not None else {}),
    }


def test_report_without_recorded_snapshot_marks_status_and_omits_appendix():
    doc = _doc()
    doc.pop("structured_summary")
    md = report_exporter.generate_markdown_report(doc)
    assert "000001" in md and "2025-01-05" in md
    assert re.search(r"数据截止[^\n]*未记录", md)
    assert re.search(r"刷新[^\n]*未记录", md)
    assert "完整指纹" not in md and "摘录" not in md


def test_same_ref_and_sha_merges_usage_and_separates_distinct_excerpts():
    base = _evidence()
    evidence = [
        {**base, "excerpt": _EXCERPT_A, "report_key": "market_report", "cited": True},
        {**base, "excerpt": _EXCERPT_B, "report_key": "capital_report", "cited": False},
        {**base, "excerpt": _EXCERPT_A, "report_key": "market_report", "cited": False},
        {**base, "excerpt": _EXCERPT_B, "report_key": "news_report", "cited": True},
    ]
    md = report_exporter.generate_markdown_report(_doc(evidence))
    assert md.count(base["ref"]) == 1 and md.count(base["sha256"]) == 1
    assert md.count(_EXCERPT_A) == 1 and md.count(_EXCERPT_B) == 1
    assert md.index(_EXCERPT_A) < md.index(_EXCERPT_B)
    assert re.search(r"正文引用[^\n；;]*market_report[^\n；;]*news_report", md)
    assert re.search(r"仅提供未引用[^\n；;]*capital_report", md)
    assert not re.search(r"正文引用[^\n；;]*capital_report", md)


def test_same_ref_with_different_sha_is_not_merged():
    first = _evidence()
    changed_rows = [dict(row) for row in _ROWS]
    changed_rows[-1]["close"] = 11.1
    second = _evidence(changed_rows)
    assert first["ref"] != second["ref"] and first["sha256"] != second["sha256"]
    evidence = [
        {**first, "excerpt": _EXCERPT_A, "report_key": "market_report", "cited": True},
        {**second, "ref": first["ref"], "excerpt": _EXCERPT_B, "report_key": "capital_report", "cited": False},
    ]
    md = report_exporter.generate_markdown_report(_doc(evidence))
    assert md.count(first["ref"]) == 2
    assert md.count(first["sha256"]) == 1 and md.count(second["sha256"]) == 1
    assert _EXCERPT_A in md and _EXCERPT_B in md
    assert "market_report" in md and "capital_report" in md


def test_invalid_entries_are_skipped_without_hiding_valid_snapshot():
    base = _evidence()
    invalid = [
        None, "bad", 7, [], {},
        {"ref": "D1234", "sha256": base["sha256"], "excerpt": "非法短编号"},
        {"ref": "D1234ABCD", "sha256": base["sha256"], "excerpt": "非法大写编号"},
        {"ref": base["ref"], "sha256": "A" * 64, "excerpt": "非法大写散列"},
        {"ref": base["ref"], "sha256": base["sha256"][:-1], "excerpt": "非法短散列"},
    ]
    invalid.extend([
        {**base, "ref": base["ref"] + "x", "excerpt": "非法长编号"},
        {**base, "sha256": base["sha256"] + "x", "excerpt": "非法长散列"},
        {**base, "sha256": [base["sha256"]], "excerpt": "非法嵌套散列"},
    ])
    valid = {**base, "report_key": "market_report", "cited": True}
    md = report_exporter.generate_markdown_report(_doc([*invalid, valid]))
    assert base["ref"] in md and base["sha256"] in md
    for marker in ("非法短编号", "非法大写编号", "非法大写散列", "非法短散列", "非法长编号", "非法长散列", "非法嵌套散列"):
        assert marker not in md


def test_unsafe_metadata_and_excerpt_never_appear_in_appendix():
    safe = _evidence()
    changed_rows = [dict(row) for row in _ROWS]
    changed_rows[-1]["close"] = 11.1
    unsafe_base = _evidence(changed_rows)
    unsafe = {
        **unsafe_base,
        "label": "<b>危险工具</b> https://evil.example/label",
        "symbol": '<img src=x onerror="alert(1)">',
        "excerpt": (
            "Traceback (most recent call last):\n"
            '  File "/srv/app/secret.py", line 1\n'
            "RuntimeError: internal boom\n<script>alert(1)</script>\n"
            "https://evil.example/leak"
        ),
        "report_key": '<a href="https://evil.example/report">report</a>',
        "cited": True,
    }
    md = report_exporter.generate_markdown_report(
        _doc([{**safe, "report_key": "market_report", "cited": True}, unsafe])
    )
    assert safe["ref"] in md and safe["sha256"] in md
    forbidden = (
        "Traceback (most recent call last)", 'File "/srv/app/secret.py"',
        "RuntimeError: internal boom", "<script>alert(1)</script>",
        "<img src=x onerror=", "<b>危险工具</b>", "<a href=",
        "https://evil.example",
    )
    for marker in forbidden:
        assert marker not in md


def test_cutoff_declaration_analysis_date_and_evidence_as_of_are_distinct():
    rows = [
        {"trade_date": "2026-12-09", "close": 10.1, "volume": 1000},
        {"trade_date": "2026-12-10", "close": 10.2, "volume": 1100},
    ]
    evidence = _evidence(rows, as_of="2026-12-10")
    prefetch = {
        "enabled": True, "status": "completed", "error": None,
        "checked_at": "2026-12-15T09:30:00+00:00",
        "domains": {"daily_quotes": {"status": "refreshed", "record_count": 5, "error": None}},
        "degraded_domains": [],
    }
    md = report_exporter.generate_markdown_report(_doc(
        [{**evidence, "report_key": "market_report", "cited": True}],
        cutoff="2026-12-12", prefetch=prefetch, analysis_date="2026-12-15",
    ))
    lines = md.splitlines()
    analysis_line = next(line for line in lines if "分析日期" in line)
    cutoff_line = next(line for line in lines if line.startswith("- **报告声明的数据截止**"))
    as_of_line = next(line for line in lines if "截止日" in line and "数据截止" not in line)
    assert "2026-12-15" in analysis_line and "2026-12-12" not in analysis_line and "2026-12-10" not in analysis_line
    assert "2026-12-12" in cutoff_line and "2026-12-15" not in cutoff_line and "2026-12-10" not in cutoff_line
    assert "2026-12-10" in as_of_line and "2026-12-15" not in as_of_line and "2026-12-12" not in as_of_line
    assert re.search(r"刷新[^\n]*已完成", md)
    assert "2026-12-15T09:30:00+00:00" in md


def _daily_window_evidence():
    rows = [
        {"trade_date": d, "close": c, "volume": v}
        for d, c, v in (("2024-12-26", 10.0, 100.0), ("2024-12-27", 11.0, 110.0),
                        ("2024-12-30", 12.0, 120.0), ("2024-12-31", 13.0, 130.0))
    ]
    return _evidence(rows)


def _index_window_evidence():
    return {
        **_evidence(),
        "tool_id": "market_quotes",
        "label": "基准指数日线",
        "symbol": "000300.SH",
        "index_stats": [{
            "days": 5,
            "start_date": "2024-12-25",
            "end_date": "2024-12-31",
            "price_change": {"base_date": "2024-12-24", "base_close": 100.0, "end_close": 110.0, "pct": 10.0},
        }],
    }


def test_export_daily_recomputed_window_keeps_original_evidence():
    ev = _daily_window_evidence()
    assert ev["daily_stats"][0]["price_change"]["pct"] == 30.0
    md = report_exporter.generate_markdown_report(_doc([{**ev, "report_key": "market_report", "cited": True}]))
    assert "- 3期：基期 2024-12-26（10.0）；末期 2024-12-31（13.0）；涨跌幅 30.0000%" in md
    for token in (ev["ref"], ev["sha256"], ev["excerpt"].splitlines()[0], "market_report"):
        assert token in md
    assert "mean_volume" not in md and "price_change" not in md


def test_export_index_window_and_tool_isolation():
    ev = _index_window_evidence()
    md = report_exporter.generate_markdown_report(_doc([{**ev, "report_key": "market_report", "cited": True}]))
    assert "- 5期：基期 2024-12-24（100.0）；末期 2024-12-31（110.0）；涨跌幅 10.0000%" in md
    daily = _daily_window_evidence()
    swapped = [
        {**daily, "tool_id": "market_quotes", "report_key": "market_report", "cited": True},
        {**ev, "tool_id": "daily_quotes", "report_key": "market_report", "cited": True},
    ]
    md_swapped = report_exporter.generate_markdown_report(_doc(swapped))
    assert daily["ref"] in md_swapped and ev["ref"] in md_swapped
    assert "复算窗口" not in md_swapped
    old = _evidence()
    assert "复算窗口" not in report_exporter.generate_markdown_report(
        _doc([{**old, "report_key": "market_report", "cited": True}])
    )


def test_malformed_windows_ignored_and_merged_by_fingerprint():
    daily = _daily_window_evidence()
    valid = daily["daily_stats"][0]
    change = valid["price_change"]
    rows = [
        None, "bad", 7, {},
        {**valid, "days": True},
        {**valid, "days": 10, "price_change": {**change, "pct": float("inf")}},
        {**valid, "days": 20, "end_date": "2024-02-30"},
        {**valid, "days": 20, "price_change": {**change, "base_close": True}},
        {**valid, "days": 60, "price_change": {**change, "base_close": 10**400, "end_close": 10**400, "pct": 0.0}},
        {**valid, "days": 5, "start_date": "2024-12-26"},
        valid,
        {**valid, "days": 5},
        {**valid, "price_change": {**change, "end_close": 15.0, "pct": 50.0}},
    ]
    merged = [
        {**daily, "daily_stats": None, "report_key": "market_report", "cited": True},
        {**daily, "daily_stats": rows, "report_key": "capital_report", "cited": False},
    ]
    md = report_exporter.generate_markdown_report(_doc(merged))
    assert md.count(daily["ref"]) == 1 and md.count(daily["sha256"]) == 1
    assert md.count("3期：") == 1 and md.count("5期：") == 1
    assert "30.0000%" in md and "50.0000%" not in md and "60期" not in md
    assert "price_change" not in md and "2024-02-30" not in md and "inf" not in md.lower()
    assert "True" not in md and "capital_report" in md


def test_conflicting_metadata_entries_are_ignored_without_merging_payload():
    base = _evidence()
    first = {**base, "excerpt": _EXCERPT_A, "report_key": "market_report", "cited": True}
    daily = _daily_window_evidence()
    index = _index_window_evidence()
    evidence = [
        first,
        {
            **base, "symbol": "600000.SH", "excerpt": _EXCERPT_B,
            "report_key": "capital_report", "cited": True, "daily_stats": daily["daily_stats"],
        },
        {
            **base, "tool_id": "market_quotes", "excerpt": "冲突工具摘录",
            "report_key": "news_report", "cited": True, "index_stats": index["index_stats"],
        },
        {
            **base, "as_of": "2025-01-05", "excerpt": "冲突截止日摘录",
            "report_key": "money_report", "cited": False,
        },
    ]
    md = report_exporter.generate_markdown_report(_doc(evidence))
    assert md.count(base["ref"]) == 1 and md.count(base["sha256"]) == 1
    assert _EXCERPT_A in md and "market_report" in md
    for marker in (
        _EXCERPT_B, "冲突工具摘录", "冲突截止日摘录",
        "capital_report", "news_report", "money_report", "复算窗口", "3期：",
    ):
        assert marker not in md
    assert re.search(r"- \*\*标的\*\*：000001", md)
    assert re.search(r"- \*\*截止日\*\*：2024-12-31", md)


def test_export_windows_use_each_records_own_cutoff_and_compatible_fill():
    base = _evidence()
    daily = _daily_window_evidence()
    md = report_exporter.generate_markdown_report(_doc([
        {**base, "excerpt": _EXCERPT_A, "report_key": "market_report", "cited": True},
        {
            **base, "as_of": "", "excerpt": "",
            "daily_stats": daily["daily_stats"], "report_key": "capital_report", "cited": False,
        },
        {**base, "symbol": "", "daily_stats": daily["daily_stats"], "report_key": "capital_report"},
    ]))
    assert _EXCERPT_A in md and "market_report" in md and "capital_report" in md
    assert "复算窗口" not in md and "3期：" not in md

    completed = report_exporter.generate_markdown_report(_doc([
        {
            **daily, "as_of": "", "label": "", "excerpt": "",
            "report_key": "market_report", "cited": True,
        },
        {**daily, "report_key": "capital_report", "cited": False},
    ]))
    assert daily["ref"] in completed and daily["sha256"] in completed
    assert "日线行情" in completed and "3期：" in completed and "复算窗口" in completed


def test_export_applies_shared_percentage_tolerance_to_daily_and_index_windows():
    daily = _daily_window_evidence()
    daily_stat = daily["daily_stats"][0]
    daily["daily_stats"] = [
        {
            **daily_stat, "days": 3,
            "price_change": {"base_date": "2024-12-26", "base_close": 100.0, "end_close": 110.0, "pct": 10.0000505},
        },
        {
            **daily_stat, "days": 10, "start_date": "2024-12-18",
            "price_change": {"base_date": "2024-12-17", "base_close": 100.0, "end_close": 110.0, "pct": 10.0000511},
        },
    ]
    index = _index_window_evidence()
    index["index_stats"] = [
        {
            "days": 5, "start_date": "2024-12-25", "end_date": "2024-12-31",
            "price_change": {"base_date": "2024-12-24", "base_close": 100.0, "end_close": 110.0, "pct": 10.0000505},
        },
        {
            "days": 20, "start_date": "2024-12-12", "end_date": "2024-12-31",
            "price_change": {"base_date": "2024-12-11", "base_close": 100.0, "end_close": 110.0, "pct": 10.0000511},
        },
    ]
    md = report_exporter.generate_markdown_report(_doc([
        {**daily, "report_key": "market_report", "cited": True},
        {**index, "report_key": "market_report", "cited": True},
    ]))
    assert "3期：" in md and "5期：" in md
    assert "10期：" not in md and "20期：" not in md
    assert md.count("涨跌幅 10.0001%") == 2
