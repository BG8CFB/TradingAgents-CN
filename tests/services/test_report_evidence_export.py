"""Markdown 导出中真实数据证据附录的验收测试。"""
import io
import json
import re
import zipfile
from datetime import date, timedelta
from xml.etree import ElementTree as ET

import pytest

from app.engine.orchestrator.data_evidence import build_data_evidence
from app.engine.tools.common.tool_result import format_tool_result, success_result
from app.utils.report_evidence import parse_macd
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


_RSI_AS_OF = "2024-01-08"
_RSI_SYMBOL = "000001.SZ"
_EXACT_CLOSES = [
    100.0, 103.0, 102.0, 104.0, 100.0, 105.0, 103.0, 104.0,
    103.0, 107.0, 104.0, 106.0, 104.0, 107.0, 102.0,
]
_RSI_LINE = (
    "- RSI(14)（原始收盘，简单平均法）：基日 2023-12-25；"
    "变动区间 2023-12-26 至 2024-01-08；涨跌额合计 涨 20 / 跌 18；结果 52.6316"
)


def _rsi_rows(closes=_EXACT_CLOSES, *, start=date(2023, 12, 25)):
    return [
        {
            "symbol": _RSI_SYMBOL,
            "trade_date": (start + timedelta(days=idx)).isoformat(),
            "close": float(close),
            "volume": 100.0,
        }
        for idx, close in enumerate(closes)
    ]


def _rsi_evidence(rows=None):
    payload = format_tool_result(success_result(json.dumps(rows or _rsi_rows())))
    item = build_data_evidence(
        tool_id="daily_quotes", display_name="日线行情",
        symbol=_RSI_SYMBOL, as_of=_RSI_AS_OF, payload=payload,
    )
    assert item is not None
    return item


def _without_rsi(ev):
    return {key: value for key, value in ev.items() if key != "rsi14"}


def _rsi_markdown(evidence):
    return report_exporter.generate_markdown_report(_doc(evidence))


def test_export_rsi14_shows_raw_close_sma_dates_sums_and_value():
    ev = _rsi_evidence()
    assert ev["rsi14"]["gain_sum"] == 20.0 and ev["rsi14"]["loss_sum"] == 18.0
    md = _rsi_markdown([{**ev, "report_key": "market_report", "cited": True}])
    assert _RSI_LINE in md
    assert ev["ref"] in md and ev["sha256"] in md and "market_report" in md
    for token in ("gain_sum", "loss_sum", "base_date", "start_date", "end_date", "rsi14"):
        assert token not in md
    assert re.search(r"^### \[D[0-9a-f]{8}\]", md, re.MULTILINE)


def test_rsi_html_preserves_the_markdown_evidence():
    md = _rsi_markdown([{**_rsi_evidence(), "report_key": "market_report", "cited": True}])
    html = report_exporter._markdown_to_html(md)
    assert "RSI(14)" in html and "52.6316" in html and "原始收盘" in html


def test_export_rsi14_remains_optional_for_old_and_missing_evidence():
    old = _evidence()
    md_old = _rsi_markdown([{**old, "report_key": "market_report", "cited": True}])
    assert "RSI(14)" not in md_old and "复算窗口" not in md_old
    assert "数据证据附录" in md_old and old["ref"] in md_old

    short = _rsi_evidence(_rsi_rows(_EXACT_CLOSES[:14]))
    assert "rsi14" not in short
    flat = _rsi_evidence(_rsi_rows([10.0] * 15))
    assert "rsi14" not in flat
    for ev in (short, flat):
        md = _rsi_markdown([{**ev, "report_key": "market_report", "cited": True}])
        assert "RSI(14)" not in md and "复算窗口" in md


def test_export_rsi14_skips_wrong_values_and_malformed_windows():
    ev = _rsi_evidence()
    rsi = ev["rsi14"]
    invalid = [
        None, "bad", 7, {}, [],
        {**rsi, "value": 52.6317},
        {**rsi, "gain_sum": 20.0001},
        {**rsi, "gain_sum": True},
        {**rsi, "loss_sum": -18.0},
        {**rsi, "gain_sum": float("nan")},
        {**rsi, "method": "wilder"},
        {**rsi, "periods": 6},
        {**rsi, "base_date": "2023-12-25T00:00:00"},
        {**rsi, "base_date": "2023-12-26"},
        {**rsi, "start_date": "2024-01-08"},
        {**rsi, "end_date": "2024-01-06"},
        {**rsi, "end_date": "2024-01-09"},
        {**rsi, "end_date": "2024-02-30"},
        {k: v for k, v in rsi.items() if k != "loss_sum"},
    ]
    for bad in invalid:
        md = _rsi_markdown([{**ev, "rsi14": bad, "report_key": "market_report", "cited": True}])
        assert "RSI(14)" not in md and ev["ref"] in md


def test_export_rsi14_only_from_daily_quotes_with_symbol_and_own_cutoff():
    ev = _rsi_evidence()
    index_entry = {**ev, "tool_id": "market_quotes", "report_key": "market_report", "cited": True}
    md = _rsi_markdown([index_entry])
    assert "RSI(14)" not in md and ev["ref"] in md

    no_symbol = {**ev, "symbol": "", "report_key": "market_report", "cited": True}
    md = _rsi_markdown([no_symbol])
    assert "RSI(14)" not in md and ev["ref"] in md

    merged = _rsi_markdown([
        {**_without_rsi(ev), "report_key": "market_report", "cited": True},
        {**ev, "as_of": "", "report_key": "capital_report", "cited": False},
    ])
    assert "RSI(14)" not in merged and "capital_report" in merged

    merged = _rsi_markdown([
        {**_without_rsi(ev), "report_key": "market_report", "cited": True},
        {**ev, "symbol": "", "report_key": "capital_report", "cited": False},
    ])
    assert "RSI(14)" not in merged and "capital_report" in merged


def test_export_rsi14_merges_per_fingerprint_and_formats_precision():
    ev = _rsi_evidence()
    md = _rsi_markdown([
        {**_without_rsi(ev), "report_key": "market_report", "cited": True},
        {**ev, "report_key": "capital_report", "cited": False},
    ])
    assert md.count(ev["ref"]) == 1 and md.count(_RSI_LINE) == 1
    assert "market_report" in md and "capital_report" in md

    closes = [100.0]
    for idx in range(14):
        closes.append(closes[-1] + (0.123456784 if idx % 2 == 0 else -0.123456784))
    precise = _rsi_evidence(_rsi_rows(closes))
    assert precise["rsi14"]["gain_sum"] == 0.86419749
    md_precise = _rsi_markdown([{**precise, "report_key": "market_report", "cited": True}])
    assert "涨 0.86419749 / 跌 0.86419749；结果 50.0000" in md_precise

def test_rsi_midpoint_cannot_be_rounded_down_or_given_extra_precision():
    ev = _rsi_evidence(_rsi_rows([200, 201] + [74] * 13))
    assert ev["rsi14"]["value"] == 0.7813
    assert "0.7813" in _rsi_markdown([ev])
    for changes in ({"value": 0.7812}, {"value": 0.78125}, {"gain_sum": 1.000000001}):
        damaged = {**ev, "rsi14": {**ev["rsi14"], **changes}}
        assert "RSI(14)" not in _rsi_markdown([damaged])


_MACD_AS_OF = "2026-11-09"
_MACD_SYMBOL = "300750"
_MACD = {
    "method": "ema_sma_seed_12_26_9_double",
    "samples": 60,
    "start_date": "2026-08-10",
    "dif_start_date": "2026-09-14",
    "signal_start_date": "2026-09-24",
    "previous": {"date": "2026-11-06", "dif": -15.1070, "dea": -20.7772, "histogram": 11.3404},
    "latest": {"date": "2026-11-09", "dif": -14.0755, "dea": -19.4369, "histogram": 10.7227},
    "last_cross": {
        "direction": "up", "previous_date": "2026-10-30", "date": "2026-11-02",
        "previous_histogram": -0.3762, "histogram": 2.1388,
    },
}
# 300750 截至 2026-11-09 的已发布日线快照，复算口径见 docs/design/03-macd-evidence.md。
_MACD_EVIDENCE = {
    "ref": "D62390bf9", "tool_id": "daily_quotes", "label": "日线行情",
    "sha256": "ceb9033ba381f174e76d19a1aabc941f971d07680c6270c08e96a8f38c9038f0",
    "symbol": _MACD_SYMBOL, "as_of": _MACD_AS_OF,
    "report_key": "market_report", "cited": True,
}
_MACD_TOKENS = (
    "MACD 指标", "2026-08-10", "60 根原始日线收盘价", "EMA 12/26/9", "首段均值",
    "DIF 自 2026-09-14 起共 35 个", "DEA 自 2026-09-24 起", "双倍柱 = 2 × (DIF − DEA)",
    "前一交易日 2026-11-06，DIF -15.1070，DEA -20.7772，双倍柱 11.3404",
    "末日 2026-11-09，DIF -14.0755，DEA -19.4369，双倍柱 10.7227",
    "最近一次 DIF 上穿 DEA，2026-10-30（柱 -0.3762） → 2026-11-02（柱 2.1388）",
)


def _macd_doc(*entries):
    return {
        **_doc(
            list(entries) or [{
                **_MACD_EVIDENCE,
                "macd": _MACD,
                "rsi14": {
                    "method": "sma", "periods": 14, "base_date": "2026-10-20",
                    "start_date": "2026-10-21", "end_date": "2026-11-09",
                    "gain_sum": 52.58, "loss_sum": 63.02, "value": 45.4844,
                },
            }],
            analysis_date=_MACD_AS_OF,
        ),
        "stock_symbol": _MACD_SYMBOL,
    }


def test_macd_whitelists_snapshot_and_formats_four_decimals_in_markdown_and_html():
    raw = {
        **_MACD, "raw_note": "不得透传",
        "previous": {**_MACD["previous"], "note": "不得透传"},
        "last_cross": {**_MACD["last_cross"], "note": "不得透传"},
    }
    assert parse_macd(raw, _MACD_AS_OF) == _MACD
    md = report_exporter.generate_markdown_report(_macd_doc({**_MACD_EVIDENCE, "macd": raw}))
    html = report_exporter._markdown_to_html(md)
    for text in (md, html):
        for token in (*_MACD_TOKENS, _MACD_EVIDENCE["ref"], _MACD_EVIDENCE["sha256"], "market_report"):
            assert token in text
        assert "不得透传" not in text and _MACD["method"] not in text


@pytest.mark.parametrize("bad", [
    None, "bad", 7, [], {},
    {**_MACD, "method": "ema_sma_seed_12_26_9"},
    *[{**_MACD, "samples": value} for value in (59, 60.5, "60", True)],
    {**_MACD, "start_date": "0000-08-10"},
    {**_MACD, "start_date": " 2026-08-10"},
    {**_MACD, "start_date": "2026-09-14"},
    {**_MACD, "dif_start_date": "2026-09-14T00:00:00"},
    {**_MACD, "dif_start_date": "2026-09-25"},
    {**_MACD, "signal_start_date": "2026-11-06"},
    {**_MACD, "previous": {**_MACD["previous"], "date": "2026-11-09"}},
    {**_MACD, "latest": {**_MACD["latest"], "date": "2026-11-10"}},
    {**_MACD, "latest": {**_MACD["latest"], "date": "2026-02-30"}},
    {**_MACD, "previous": {**_MACD["previous"], "histogram": 11.3407}},
    {**_MACD, "latest": {**_MACD["latest"], "histogram": 10.7231}},
    {**_MACD, "latest": {k: v for k, v in _MACD["latest"].items() if k != "histogram"}},
    *[
        {**_MACD, "latest": {**_MACD["latest"], "dif": value}}
        for value in (-14.07551, True, "1", float("nan"), float("inf"), 10**400)
    ],
    {**_MACD, "last_cross": None},
    *[
        {**_MACD, "last_cross": {**_MACD["last_cross"], **changes}}
        for changes in (
            {"direction": "sideways"}, {"direction": "down"}, {"previous_date": "2026-09-23"},
            {"date": "2026-11-10"}, {"date": "2026-10-30"}, {"previous_histogram": 0.5},
            {"histogram": -2.1388}, {"histogram": 2.13881}, {"previous_histogram": False},
            {"date": "2026-11-06"}, {"date": "2026-11-07"},
            {"date": "2026-11-09", "histogram": 10.7227},
            {"direction": "down", "previous_histogram": 0.2965, "histogram": -4.2559},
        )
    ],
])
def test_damaged_macd_hides_only_this_indicator(bad):
    assert parse_macd(bad, _MACD_AS_OF) is None
    ev = _rsi_evidence()
    md = _rsi_markdown([{**ev, "macd": bad, "report_key": "market_report", "cited": True}])
    assert "MACD 指标" not in md and "RSI(14)" in md and ev["ref"] in md


def test_macd_distinguishes_price_rounding_zero_and_missing_cross():
    plain = {k: v for k, v in _MACD.items() if k != "last_cross"}
    flat = {**plain, "previous": {"date": "2026-11-06", "dif": -0.0, "dea": 0, "histogram": -0.0}}
    assert parse_macd(flat, _MACD_AS_OF) == flat
    md = report_exporter.generate_markdown_report(_macd_doc({**_MACD_EVIDENCE, "macd": flat}))
    assert "DIF 0.0000，DEA 0.0000，双倍柱 0.0000" in md and "最近一次" not in md
    # 末日按显示值复算为 10.7228，允许第 4 位差两格。
    boundary = {**plain, "latest": {**plain["latest"], "histogram": 10.7230}}
    assert parse_macd(boundary, _MACD_AS_OF) == boundary

    crossed = {
        **plain,
        "previous": {"date": "2026-10-30", "dif": -25.6332, "dea": -25.4451, "histogram": -0.3762},
        "latest": {"date": "2026-11-02", "dif": -24.1083, "dea": -25.1777, "histogram": 2.1388},
    }
    assert parse_macd(crossed, _MACD_AS_OF) is None
    for changes in ({"previous_histogram": -0.3761}, {"histogram": 2.1387}, {"previous_date": "2026-10-29"}):
        damaged = {**crossed, "last_cross": {**_MACD["last_cross"], **changes}}
        assert parse_macd(damaged, _MACD_AS_OF) is None
    complete = {**crossed, "last_cross": _MACD["last_cross"]}
    assert parse_macd(complete, _MACD_AS_OF) == complete
    down = {
        **flat,
        "latest": {"date": "2026-11-09", "dif": -1, "dea": 0, "histogram": -2},
        "last_cross": {
            "direction": "down", "previous_date": "2026-11-06", "date": "2026-11-09",
            "previous_histogram": 0, "histogram": -2,
        },
    }
    assert parse_macd(down, _MACD_AS_OF) == down
    md = report_exporter.generate_markdown_report(_macd_doc({**_MACD_EVIDENCE, "macd": down}))
    assert "DIF 下穿 DEA" in md and "柱 -2.0000" in md


def test_macd_merges_only_matching_daily_evidence_with_own_symbol_and_cutoff():
    first = _MACD_EVIDENCE
    second = {**first, "macd": _MACD, "report_key": "capital_report", "cited": False}
    merged = report_exporter.generate_markdown_report(_macd_doc(first, second))
    assert merged.count(first["ref"]) == 1 and merged.count("MACD 指标") == 1
    assert "market_report" in merged and "capital_report" in merged
    for changes in ({"tool_id": "market_quotes"}, {"symbol": ""}, {"as_of": ""}, {"as_of": "2026-11-08"}):
        damaged = {**second, **changes}
        md = report_exporter.generate_markdown_report(_macd_doc(damaged))
        assert "MACD 指标" not in md and first["ref"] in md
        md = report_exporter.generate_markdown_report(_macd_doc(first, damaged))
        assert "MACD 指标" not in md and "market_report" in md
        # 缺字段的旧条目仍可记录归属，元信息冲突的条目直接忽略。
        assert ("capital_report" in md) == ("" in changes.values())


def test_word_document_contains_macd_values_and_dates():
    if not report_exporter.pandoc_available:
        pytest.skip("未安装 pandoc，无法检查 Word 正文")
    content = report_exporter.generate_docx_report(_macd_doc())
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        assert archive.testzip() is None
        root = ET.fromstring(archive.read("word/document.xml"))
    text = "".join(node.text or "" for node in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"))
    for token in (*_MACD_TOKENS, "RSI(14)", "45.4844", "2026-10-21", "52.58", "63.02"):
        assert token in text


def test_pdf_contains_macd_values_and_dates():
    if not report_exporter.pdfkit_available:
        pytest.skip("未安装 wkhtmltopdf 或其 Python 依赖，无法检查 PDF 正文")
    pypdf = pytest.importorskip("pypdf", reason="PDF 文本回读需要 pypdf")
    content = report_exporter.generate_pdf_report(_macd_doc())
    reader = pypdf.PdfReader(io.BytesIO(content))
    text = "".join("".join(page.extract_text().split()) for page in reader.pages)
    for token in (
        "MACD", "2026-09-14", "2026-09-24", "-15.1070", "10.7227", "2026-10-30", "2.1388",
        "RSI(14)", "45.4844", "2026-10-21", "52.58", "63.02",
    ):
        assert token in text
