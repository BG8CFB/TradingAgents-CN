"""本地结构化数据证据与引用核验纯函数测试。"""

import hashlib
import json
import re
from datetime import date, timedelta

import pytest

from app.engine.orchestrator.data_evidence import (
    ALLOWED_TOOL_IDS,
    MAX_EXCERPT_CHARS,
    build_data_evidence,
    validate_data_citations,
)
from app.engine.tools.common.format import format_result
from app.engine.tools.common.tool_result import (
    error_result,
    format_tool_result,
    no_data_result,
    success_result,
)

_ROWS = [
    {
        "trade_date": "2024-12-30",
        "open": 10.0,
        "high": 10.5,
        "low": 9.8,
        "close": 10.2,
        "volume": 100000,
    },
    {
        "trade_date": "2024-12-31",
        "open": 10.2,
        "high": 11.0,
        "low": 10.1,
        "close": 10.8,
        "volume": 120000,
    },
]


def _quotes_payload(rows=None) -> str:
    return format_tool_result(success_result(json.dumps(rows if rows is not None else _ROWS)))


def _build(
    *,
    tool_id: str = "daily_quotes",
    display_name: str = "日线行情",
    symbol: str = "000001.SZ",
    as_of: str = "2024-12-31",
    payload: str,
):
    return build_data_evidence(
        tool_id=tool_id,
        display_name=display_name,
        symbol=symbol,
        as_of=as_of,
        payload=payload,
    )


class TestBuildDataEvidence:
    def test_whitelist_accepts_all_six_tool_ids(self):
        payload = format_tool_result(success_result(format_result(_ROWS, "Daily Quotes")))
        for tool_id in ALLOWED_TOOL_IDS:
            ev = _build(tool_id=tool_id, payload=payload)
            assert ev is not None, tool_id
            assert ev["tool_id"] == tool_id

    @pytest.mark.parametrize(
        "tool_id",
        ["news", "knowledge_base", "basic_info", "sentiment", "intraday_quotes", "unknown"],
    )
    def test_rejects_non_whitelisted_tools(self, tool_id):
        assert _build(tool_id=tool_id, payload=_quotes_payload()) is None

    def test_success_json_records_builds_standardized_evidence(self):
        ev = _build(payload=_quotes_payload())
        assert ev is not None
        assert re.fullmatch(r"D[0-9a-f]{8}", ev["ref"])
        assert ev["tool_id"] == "daily_quotes"
        assert ev["label"] == "日线行情"
        assert ev["symbol"] == "000001.SZ"
        assert ev["as_of"] == "2024-12-31"
        assert re.fullmatch(r"[0-9a-f]{64}", ev["sha256"])
        assert "trade_date" in ev["excerpt"]
        assert "| open |" in ev["excerpt"]
        assert "2024-12-30" in ev["excerpt"]
        assert "2024-12-31" in ev["excerpt"]
        assert "10.8" in ev["excerpt"]

    def test_success_markdown_table_keeps_header_and_rows(self):
        data = format_result(_ROWS, "Valuation Indicators")
        payload = format_tool_result(success_result(data))
        ev = _build(tool_id="daily_indicators", display_name="估值指标", payload=payload)
        assert ev is not None
        assert "trade_date" in ev["excerpt"]
        assert "close" in ev["excerpt"]
        assert "2024-12-31" in ev["excerpt"]

    def test_rejects_error_no_data_and_empty_success(self):
        payloads = [
            format_tool_result(error_result("DATA_FETCH_ERROR", "boom")),
            format_tool_result(no_data_result(message="暂无记录")),
            format_tool_result(success_result("")),
            format_tool_result(success_result("[]")),
            format_tool_result(success_result("{}")),
            format_tool_result(success_result("null")),
            format_tool_result(success_result(json.dumps([]))),
            format_tool_result(success_result(json.dumps({}))),
        ]
        for payload in payloads:
            assert _build(payload=payload) is None

    def test_rejects_non_json_and_malformed_payload(self):
        for payload in ["not json", '{"status": "success",}', "", "[]"]:
            assert _build(payload=payload) is None

    def test_rejects_success_without_data(self):
        payload = json.dumps({"status": "success", "error_code": None, "suggestion": None})
        assert _build(payload=payload) is None

    def test_same_input_is_deterministic(self):
        payload = _quotes_payload()
        first = _build(payload=payload)
        second = _build(payload=payload)
        assert first is not None
        assert first == second

    def test_as_of_change_produces_different_ref(self):
        # 只改变截止日，两次都能合法看见同一批输入。
        payload = _quotes_payload(_ROWS[:1])
        ev_a = _build(as_of="2024-12-30", payload=payload)
        ev_b = _build(as_of="2024-12-31", payload=payload)
        assert ev_a is not None and ev_b is not None
        assert ev_a["sha256"] == ev_b["sha256"]
        assert ev_a["ref"] != ev_b["ref"]

    def test_symbol_change_produces_different_ref(self):
        payload = _quotes_payload()
        ev_a = _build(symbol="000001.SZ", payload=payload)
        ev_b = _build(symbol="600000.SH", payload=payload)
        assert ev_a is not None and ev_b is not None
        assert ev_a["ref"] != ev_b["ref"]

    def test_data_change_produces_different_ref_and_sha256(self):
        changed = json.loads(json.dumps(_ROWS))
        changed[-1]["close"] = 12.34
        ev_a = _build(payload=_quotes_payload())
        ev_b = _build(payload=_quotes_payload(changed))
        assert ev_a is not None and ev_b is not None
        assert ev_a["ref"] != ev_b["ref"]
        assert ev_a["sha256"] != ev_b["sha256"]

    def test_oversized_body_is_bounded_and_keeps_latest_rows(self):
        rows = [
            {
                "trade_date": (date(2023, 1, 1) + timedelta(days=idx)).isoformat(),
                "close": float(idx),
                "volume": 1000 + idx,
            }
            for idx in range(400)
        ]
        rows[-1]["trade_date"] = "2024-12-31"
        rows[-1]["close"] = 99.99
        ev = _build(payload=_quotes_payload(rows))
        assert ev is not None
        assert len(ev["excerpt"]) <= MAX_EXCERPT_CHARS
        assert "trade_date" in ev["excerpt"]
        assert "| close |" in ev["excerpt"]
        assert "2024-12-31" in ev["excerpt"]
        assert "99.99" in ev["excerpt"]
        assert "2023-01-01" not in ev["excerpt"]

    def test_unsafe_rows_and_lines_are_skipped(self):
        rows = [
            {
                "trade_date": "2024-12-30",
                "close": 10.0,
                "password": "redacted-test-marker",
            },
            {
                "trade_date": "2024-12-31",
                "close": 11.0,
                "url": "https://example.com/internal",
            },
            {
                "trade_date": "2025-01-02",
                "close": 12.0,
                "note": "Traceback (most recent call last)",
            },
        ]
        ev = _build(payload=_quotes_payload(rows))
        assert ev is not None
        assert "2024-12-30" in ev["excerpt"]
        assert "redacted-test-marker" not in ev["excerpt"]
        assert "password" not in ev["excerpt"]
        assert "https://" not in ev["excerpt"]
        assert "Traceback" not in ev["excerpt"]
        assert "2024-12-31" not in ev["excerpt"]
        assert "2025-01-02" not in ev["excerpt"]

        text_data = (
            "# 日线行情\n"
            "| trade_date | close |\n"
            "| --- | --- |\n"
            "| 2024-12-30 | 10.0 |\n"
            "| 2024-12-31 | 11.0 |\n"
            "https://example.com/leak\n"
            "获取失败: internal detail\n"
            'File "/srv/app/secret.py", line 1\n'
        )
        ev_text = _build(payload=format_tool_result(success_result(text_data)))
        assert ev_text is not None
        assert "trade_date" in ev_text["excerpt"]
        assert "2024-12-31" in ev_text["excerpt"]
        assert "https://" not in ev_text["excerpt"]
        assert "获取失败" not in ev_text["excerpt"]
        assert "secret.py" not in ev_text["excerpt"]

    def test_descending_titled_markdown_excerpt_keeps_latest_rows(self):
        latest = date(2024, 11, 9)
        lines = [
            "# 300750 Indicators",
            "",
            "| trade_date | pb | pe_ttm | total_mv |",
            "| --- | --- | --- | --- |",
        ]
        for offset in range(31):
            day = (latest - timedelta(days=offset)).isoformat()
            pb = "2.97" if offset == 0 else f"{3.0 + offset / 100:.2f}"
            pe = "13.12" if offset == 0 else f"{14.0 + offset / 100:.2f}"
            lines.append(f"| {day} | {pb} | {pe} | {100000 + offset} |")
        payload = format_tool_result(success_result("\n".join(lines)))
        ev = _build(
            tool_id="daily_indicators",
            display_name="估值指标",
            symbol="300750.SZ",
            as_of="2024-11-10",
            payload=payload,
        )
        assert ev is not None
        assert len(ev["excerpt"]) <= MAX_EXCERPT_CHARS
        assert "# 300750 Indicators" in ev["excerpt"]
        assert "| trade_date | pb | pe_ttm | total_mv |" in ev["excerpt"]
        assert "| --- | --- | --- | --- |" in ev["excerpt"]
        assert "2024-11-09" in ev["excerpt"]
        assert "2.97" in ev["excerpt"] and "13.12" in ev["excerpt"]
        assert "2024-10-10" not in ev["excerpt"]

    def test_unordered_json_selects_rows_by_trade_date_within_cutoff(self):
        rows = [
            {"trade_date": "2024-01-05", "close": 15.0, "volume": 500},
            {"trade_date": "2024-01-12", "close": 22.0, "volume": 900},
            {"trade_date": "2024-01-03", "close": 13.0, "volume": 300},
            {"trade_date": "bad-date", "close": 99.0, "volume": 1},
            {"trade_date": "2024-01-20", "close": 77.0, "volume": 1},
            {"trade_date": "2024-01-12", "close": 23.0, "volume": 950},
            {"trade_date": "2024-01-08", "close": 18.0, "volume": 800},
        ]
        ev = _build(as_of="2024-01-12", payload=_quotes_payload(rows))
        assert ev is not None
        excerpt = ev["excerpt"]
        assert "2024-01-20" not in excerpt and "77.0" not in excerpt
        assert "bad-date" not in excerpt and "99.0" not in excerpt
        assert (
            excerpt.index("2024-01-03")
            < excerpt.index("2024-01-05")
            < excerpt.index("2024-01-08")
            < excerpt.index("2024-01-12")
        )
        assert excerpt.count("2024-01-12") == 2
        assert excerpt.index("22.0") < excerpt.index("23.0")

    def test_unordered_rows_keep_latest_under_char_limit(self):
        rows = [
            {
                "trade_date": (date(2024, 1, 1) + timedelta(days=offset)).isoformat(),
                "close": float(offset + 1),
                "volume": 100 + offset,
            }
            for offset in range(40)
        ]
        ev = _build(payload=_quotes_payload(list(reversed(rows))))
        assert ev is not None
        assert len(ev["excerpt"]) <= MAX_EXCERPT_CHARS
        assert "2024-02-09" in ev["excerpt"]
        assert "2024-01-01" not in ev["excerpt"]

    def test_date_filtering_keeps_compliant_fingerprint_and_ref(self):
        rows = [
            {"trade_date": "2024-12-30", "close": 10.2, "volume": 100},
            {"trade_date": "2024-12-31", "close": 10.8, "volume": 120},
        ]
        ev = _build(payload=_quotes_payload(rows))
        assert ev is not None
        lines = [
            "| trade_date | close | volume |",
            "| --- | --- | --- |",
            "| 2024-12-30 | 10.2 | 100 |",
            "| 2024-12-31 | 10.8 | 120 |",
        ]
        digest = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
        binding = "\x00".join(("daily_quotes", "000001.SZ", "2024-12-31", digest)).encode("utf-8")
        assert ev["sha256"] == digest
        assert ev["ref"] == "D" + hashlib.sha256(binding).hexdigest()[:8]

        markdown = (
            "# 300750 Indicators\n\n"
            "| trade_date | pb | pe_ttm |\n"
            "| --- | --- | --- |\n"
            "| 2024-11-08 | 3.01 | 13.50 |\n"
            "| 2024-11-09 | 2.97 | 13.12 |\n"
        )
        md_ev = _build(
            tool_id="daily_indicators",
            display_name="估值指标",
            symbol="300750.SZ",
            as_of="2024-11-09",
            payload=format_tool_result(success_result(markdown)),
        )
        assert md_ev is not None
        md_lines = [
            "# 300750 Indicators",
            "| trade_date | pb | pe_ttm |",
            "| --- | --- | --- |",
            "| 2024-11-08 | 3.01 | 13.50 |",
            "| 2024-11-09 | 2.97 | 13.12 |",
        ]
        md_digest = hashlib.sha256("\n".join(md_lines).encode("utf-8")).hexdigest()
        md_binding = "\x00".join(("daily_indicators", "300750.SZ", "2024-11-09", md_digest)).encode("utf-8")
        assert md_ev["sha256"] == md_digest
        assert md_ev["ref"] == "D" + hashlib.sha256(md_binding).hexdigest()[:8]

    def test_dated_table_without_rows_within_cutoff_has_no_evidence(self):
        rows = [
            {"trade_date": "2025-01-02", "close": 1.0},
            {"trade_date": "bad-date", "close": 2.0},
        ]
        assert _build(as_of="2024-12-31", payload=_quotes_payload(rows)) is None

    def test_after_cutoff_record_cannot_change_header_or_fingerprint(self):
        row = {"trade_date": "2024-12-31", "close": 10.8}
        future = {"trade_date": "2025-01-01", "close": 10.9, "future_only": "not public"}
        baseline = _build(payload=_quotes_payload([row]))
        assert baseline is not None
        assert _build(payload=_quotes_payload([future, row])) == baseline
        assert _build(as_of="invalid", payload=_quotes_payload([row])) is None

    def test_non_date_table_keeps_existing_tail_excerpt(self):
        lines = ["# Notes", "| name | value |", "| --- | --- |"]
        lines.extend(f"| row{i:02d} | {i} |" for i in range(120))
        payload = format_tool_result(success_result("\n".join(lines)))
        ev = _build(payload=payload)
        assert ev is not None
        assert len(ev["excerpt"]) <= MAX_EXCERPT_CHARS
        assert "row119" in ev["excerpt"]
        assert "row00" not in ev["excerpt"]


def test_structured_excerpt_ignores_nested_metadata_and_nonpublic_columns():
    rows = [
        {"trade_date": "2024-12-31", "close": 10.8, "metadata": {"token": "suppressed-field"},
         "https://example.org/": "unrelated"},
        {"trade_date": "2025-01-01", "close": 10.9, "metadata": [{"key": "non-scalar"}]},
    ]
    ev = _build(as_of="2025-01-01", payload=_quotes_payload(rows))
    assert ev is not None
    assert "10.8" in ev["excerpt"] and "10.9" in ev["excerpt"]
    assert "suppressed-field" not in ev["excerpt"] and "non-scalar" not in ev["excerpt"]
    assert "https://" not in ev["excerpt"] and "unrelated" not in ev["excerpt"]
    assert _build(payload=_quotes_payload([{"metadata": [{"symbol": "hidden"}]}])) is None


def test_parallel_sources_are_merged_after_nodes_and_not_taken_from_model():
    from app.engine.orchestrator.data_evidence import finalize_data_evidence
    from app.engine.orchestrator.pipeline import _merge_state_update

    entry = _build(payload=_quotes_payload())
    ref = entry["ref"]
    state = {"structured_summary": {
        "data_evidence": [{"ref": "Ddeadbeef"}],
        "analysis_summary": f"行情 [{ref}] [Ddeadbeef] [1]",
    }}
    for report, text in [("market_report", f"收盘 [{ref}]"), ("capital_report", "未使用日线")]:
        cleaned, refs = validate_data_citations(text, [entry])
        _merge_state_update(state, {
            "reports": {report: cleaned},
            "_data_evidence": [{**entry, "report_key": report, "cited": ref in refs}],
        })
    finalize_data_evidence(state)
    summary = state["structured_summary"]
    assert "_data_evidence" not in state
    assert f"[{ref}]" in summary["analysis_summary"] and "[1]" in summary["analysis_summary"]
    assert "Ddeadbeef" not in str(summary)
    assert [(x["report_key"], x["cited"]) for x in summary["data_evidence"]] == [
        ("market_report", True), ("capital_report", False)
    ]


def test_replaced_report_cannot_keep_earlier_snapshots():
    from app.engine.orchestrator.data_evidence import finalize_data_evidence
    from app.engine.orchestrator.pipeline import _merge_state_update

    entry = _build(payload=_quotes_payload())
    state = {}
    _merge_state_update(state, {
        "reports": {"market_report": f"收盘 [{entry['ref']}]"},
        "_data_evidence": [{**entry, "report_key": "market_report", "cited": True}],
    })
    _merge_state_update(state, {"reports": {"market_report": "❌ 分析失败"}})
    finalize_data_evidence(state)
    assert "structured_summary" not in state
    assert "_data_evidence" not in state


def test_no_evidence_removes_model_claim_and_preserves_absent_summary():
    from app.engine.orchestrator.data_evidence import finalize_data_evidence

    empty = {}
    finalize_data_evidence(empty)
    assert empty == {}
    state = {"structured_summary": {"data_evidence": [{"ref": "Ddeadbeef"}]}}
    finalize_data_evidence(state)
    assert state["structured_summary"] == {}


class TestValidateDataCitations:
    def test_keeps_valid_in_order_deduped_and_strips_unknown(self):
        ev = _build(payload=_quotes_payload())
        assert ev is not None
        ref = ev["ref"]
        fake = "Ddeadbeef"
        text = (
            f"结论 [{ref}] 与 [1] 和 [链接](https://example.com)，"
            f"未知 [{fake}]，再次 [{ref}]，无空格 [2024]。"
        )
        cleaned, cited = validate_data_citations(text, [ev])
        assert cited == [ref]
        assert f"[{ref}]" in cleaned
        assert cleaned.count(f"[{ref}]") == 2
        assert f"[{fake}]" not in cleaned
        assert "[1]" in cleaned
        assert "[2024]" in cleaned
        assert "[链接](https://example.com)" in cleaned

    def test_does_not_touch_numeric_or_markdown_link_citations(self):
        ev = _build(payload=_quotes_payload())
        assert ev is not None
        text = (
            "数值引用 [1] [12] [2024] 与 Markdown [D1234abcd](https://example.com) "
            "以及 [参考](https://example.com/a)。"
        )
        cleaned, cited = validate_data_citations(text, [ev])
        assert cleaned == text
        assert cited == []

    def test_no_citations_stays_unchanged(self):
        ev = _build(payload=_quotes_payload())
        assert ev is not None
        text = "纯文本结论，没有引用。"
        cleaned, cited = validate_data_citations(text, [ev])
        assert cleaned == text
        assert cited == []

    def test_empty_evidence_removes_all_data_refs(self):
        text = "结论 [Daaaaaaaa] 与 [Dbbbbbbbb] 和 [3]"
        cleaned, cited = validate_data_citations(text, [])
        assert "[Daaaaaaaa]" not in cleaned
        assert "[Dbbbbbbbb]" not in cleaned
        assert "[3]" in cleaned
        assert cited == []

    def test_malformed_evidence_entries_are_ignored(self):
        text = "结论 [Daaaaaaaa] 与 [2]"
        cleaned, cited = validate_data_citations(
            text, [{"ref": "Daaaaaaaa"}, {"tool_id": "daily_quotes"}, "bad", None]
        )
        assert "[Daaaaaaaa]" in cleaned
        assert "[2]" in cleaned
        assert cited == ["Daaaaaaaa"]

    def test_multiple_refs_deduped_in_appearance_order(self):
        ev_a = _build(payload=_quotes_payload(), as_of="2024-12-30")
        ev_b = _build(payload=_quotes_payload(), as_of="2024-12-31")
        assert ev_a is not None and ev_b is not None
        text = f"[{ev_b['ref']}] [{ev_a['ref']}] [{ev_b['ref']}]"
        cleaned, cited = validate_data_citations(text, [ev_a, ev_b])
        assert cleaned == text
        assert cited == [ev_b["ref"], ev_a["ref"]]


def _index_row(
    symbol: str = "000001.SH",
    trade_date: str = "2026-01-05",
    close=3000.0,
    data_source: str = "test",
    **extra,
):
    row = {
        "symbol": symbol,
        "trade_date": trade_date,
        "close": close,
        "data_source": data_source,
    }
    row.update(extra)
    return row


def _index_result(rows, data: str = "# 中国A股市场概览\n**执行时间**: 1.23秒\n") -> str:
    result = dict(success_result(data))
    result["index_snapshot"] = rows
    return format_tool_result(result)


def _build_index(
    payload: str,
    *,
    symbol: str = "000001.SZ",
    as_of: str = "2026-01-15",
    display_name: str = "市场概览",
):
    return build_data_evidence(
        tool_id="china_market",
        display_name=display_name,
        symbol=symbol,
        as_of=as_of,
        payload=payload,
    )


class TestChinaMarketIndexEvidence:
    def test_builds_fixed_columns_sorted_and_labeled_from_snapshot_only(self):
        rows = [
            _index_row("399006.SZ", "2026-01-14", 2458.562, "akshare"),
            _index_row("000001.SH", "2026-01-14", 3000.0, "tushare"),
            _index_row("399001.SZ", "2026-01-14", 10000.0, "test"),
        ]
        payload = _index_result(
            rows,
            data="# 中国A股市场概览\nWORK-DATA-MARKER\n**执行时间**: 9.99秒\n",
        )
        ev = _build_index(payload)
        assert ev is not None
        assert ev["tool_id"] == "china_market"
        assert ev["label"] == "市场概览·指数行情"
        assert re.fullmatch(r"D[0-9a-f]{8}", ev["ref"])
        assert re.fullmatch(r"[0-9a-f]{64}", ev["sha256"])
        assert "| symbol | trade_date | close | data_source |" in ev["excerpt"]
        assert (
            ev["excerpt"].index("000001.SH")
            < ev["excerpt"].index("399001.SZ")
            < ev["excerpt"].index("399006.SZ")
        )
        assert "2458.562" in ev["excerpt"]
        assert "WORK-DATA-MARKER" not in ev["excerpt"]
        assert "执行时间" not in ev["excerpt"] and "9.99" not in ev["excerpt"]

    def test_fingerprint_ignores_duration_data_order_extra_fields_and_stock(self):
        base = [_index_row("000001.SH"), _index_row("399006.SZ", close=2458.562)]
        varied = [
            _index_row("399006.SZ", close=2458.562, password="secret-marker", extra="x"),
            _index_row("000001.SH", password="secret-marker"),
        ]
        ev_a = _build_index(_index_result(base, data="**执行时间**: 1.00秒\nMARK-A"))
        ev_b = _build_index(_index_result(varied, data="**执行时间**: 8.88秒\nMARK-B"))
        ev_other_stock = _build_index(
            _index_result(base, data="**执行时间**: 2.00秒\n"), symbol="600000.SH",
        )
        assert ev_a is not None and ev_b is not None and ev_other_stock is not None
        assert ev_a["sha256"] == ev_b["sha256"] == ev_other_stock["sha256"]
        assert ev_a["ref"] == ev_b["ref"]
        assert "secret-marker" not in ev_b["excerpt"] and "MARK-A" not in ev_a["excerpt"]

    def test_filters_future_invalid_prices_dates_sources_and_non_index_symbols(self):
        good = _index_row("399006.SZ", "2026-01-14", 2458.562, "test-source_1")
        rows = [
            _index_row("000001.SH", "2026-01-16", 3000.0, "test"),
            _index_row("000001.SH", "not-a-date", 3000.0, "test"),
            _index_row("000001.SH", "2026-01-14", 0.0, "test"),
            _index_row("399001.SZ", "2026-01-14", float("nan"), "test"),
            _index_row("399001.SZ", "2026-01-15", float("inf"), "test"),
            _index_row("399001.SZ", "2026-01-15", True, "test"),
            _index_row("399006.SZ", "2026-01-15", 2458.562, "bad source"),
            _index_row("399006.SZ", "2026-01-15", 2458.562, "x" * 65),
            _index_row("399006.SZ", "2026-01-15", 2458.562, "bad/source"),
            _index_row("000001", "2026-01-15", 11.85, "test"),
            _index_row("000300.SH", "2026-01-15", 4000.0, "test"),
            good,
        ]
        ev = _build_index(_index_result(rows))
        ev_clean = _build_index(_index_result([good]))
        assert ev is not None and ev_clean is not None
        assert ev["sha256"] == ev_clean["sha256"]
        assert "2458.562" in ev["excerpt"] and "2026-01-14" in ev["excerpt"]
        assert "3000.0" not in ev["excerpt"] and "11.85" not in ev["excerpt"]
        assert _build_index(_index_result(rows[:-1])) is None

    @pytest.mark.parametrize(
        "payload",
        [
            format_tool_result(error_result("DATA_FETCH_ERROR", "boom")),
            format_tool_result(no_data_result(message="无指数")),
            format_tool_result(
                success_result("| symbol | close |\n| --- | --- |\n| 000001.SH | 3000 |")
            ),
            _index_result([]),
            _index_result("not-a-list"),
            json.dumps({
                "status": "success",
                "data": "x",
                "index_snapshot": [{"symbol": "000001.SH"}],
            }),
            "",
            "not-json",
        ],
    )
    def test_rejects_empty_error_or_non_snapshot_payloads(self, payload):
        assert _build_index(payload) is None

    def test_rejects_duplicate_symbols_and_unparseable_as_of(self):
        row = _index_row("000001.SH")
        assert _build_index(_index_result([row, dict(row)])) is None
        assert _build_index(_index_result([row]), as_of="bad-date") is None

    def test_generic_whitelist_and_daily_path_remain_unchanged(self):
        assert "china_market" not in ALLOWED_TOOL_IDS
        assert len(ALLOWED_TOOL_IDS) == 6
        assert _build(tool_id="china_market", payload=_quotes_payload()) is None


def _daily_rows(closes, *, start=date(2024, 1, 1), symbol="000001.SZ"):
    rows = []
    for idx, close in enumerate(closes):
        value = float(close)
        rows.append(
            {
                "symbol": symbol,
                "trade_date": (start + timedelta(days=idx)).isoformat(),
                "close": value,
                "volume": 100.0 + idx,
                "open": round(value - 0.1, 4),
                "high": round(value + 0.2, 4),
                "low": round(value - 0.2, 4),
            }
        )
    return rows


class TestDailyBarsEvidence:
    def test_attaches_tail_without_changing_legacy_fingerprint_or_ref(self):
        ev = _build(payload=_quotes_payload())
        assert ev is not None
        assert ev["_daily_bars"] == [
            {
                "trade_date": "2024-12-30",
                "close": 10.2,
                "open": 10.0,
                "high": 10.5,
                "low": 9.8,
            },
            {
                "trade_date": "2024-12-31",
                "close": 10.8,
                "open": 10.2,
                "high": 11.0,
                "low": 10.1,
            },
        ]
        lines = [
            "| trade_date | open | high | low | close | volume |",
            "| --- | --- | --- | --- | --- | --- |",
            "| 2024-12-30 | 10.0 | 10.5 | 9.8 | 10.2 | 100000 |",
            "| 2024-12-31 | 10.2 | 11.0 | 10.1 | 10.8 | 120000 |",
        ]
        digest = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
        binding = "\x00".join(("daily_quotes", "000001.SZ", "2024-12-31", digest)).encode("utf-8")
        assert ev["sha256"] == digest
        assert ev["ref"] == "D" + hashlib.sha256(binding).hexdigest()[:8]
        assert ev["excerpt"] == "\n".join(lines[:2] + lines[2:])

    def test_caps_at_61_ascending_bars_and_keeps_old_stats_and_rsi(self):
        from app.engine.orchestrator.data_evidence import compute_daily_stats, compute_rsi14

        rows = _daily_rows([10.0 + idx * 0.1 for idx in range(70)])
        as_of = rows[-1]["trade_date"]
        ev = _build(as_of=as_of, payload=_quotes_payload(rows))
        assert ev is not None
        bars = ev["_daily_bars"]
        assert len(bars) == 61
        assert [bar["trade_date"] for bar in bars] == [row["trade_date"] for row in rows[-61:]]
        assert all(a["trade_date"] < b["trade_date"] for a, b in zip(bars, bars[1:]))
        assert all(bar["trade_date"] <= as_of for bar in bars)
        data = json.dumps(rows)
        assert ev["daily_stats"] == compute_daily_stats(data, tool_id="daily_quotes", as_of=as_of)
        assert ev["rsi14"] == compute_rsi14(data, tool_id="daily_quotes", as_of=as_of)

    def test_descending_payload_is_normalized_to_ascending_bars(self):
        rows = _daily_rows([10.0 + idx % 4 for idx in range(16)])
        as_of = rows[-1]["trade_date"]
        asc = _build(as_of=as_of, payload=_quotes_payload(rows))
        desc = _build(as_of=as_of, payload=_quotes_payload(list(reversed(rows))))
        assert asc is not None and desc is not None
        assert desc["_daily_bars"] == asc["_daily_bars"]
        assert [bar["trade_date"] for bar in desc["_daily_bars"]] == [
            row["trade_date"] for row in rows
        ]
        assert asc["daily_stats"] == desc["daily_stats"]
        assert asc["rsi14"] == desc["rsi14"]

    def test_rejects_future_duplicate_unordered_and_multi_symbol_records(self):
        base = _daily_rows([10.0, 11.0, 12.0, 13.0], start=date(2024, 12, 28))
        as_of = base[-1]["trade_date"]
        future = [*base, {"trade_date": "2025-01-05", "close": 14.0, "volume": 100.0}]
        duplicate = [*base, {**base[-1], "close": 13.5}]
        unordered = [base[0], base[2], base[1], base[3]]
        multi = [dict(row) for row in base]
        multi[1]["symbol"] = "600000.SH"
        for rows in (future, duplicate, unordered, multi):
            ev = _build(as_of=as_of, payload=_quotes_payload(rows))
            assert ev is not None
            assert "_daily_bars" not in ev
            assert "daily_stats" not in ev
        future_ev = _build(as_of=as_of, payload=_quotes_payload(future))
        assert "2025-01-05" not in future_ev["excerpt"]
        multi_ev = _build(as_of=as_of, payload=_quotes_payload(multi))
        assert "_daily_bars" not in multi_ev and "daily_stats" not in multi_ev

    def test_explicit_symbol_mismatch_only_drops_bars(self):
        closes = [10.0 + (idx % 4) * 0.5 for idx in range(16)]
        matched = _daily_rows(closes, symbol="000001.SZ")
        as_of = matched[-1]["trade_date"]
        matched_ev = _build(as_of=as_of, payload=_quotes_payload(matched))
        mismatch = [{**row, "symbol": "600000.SH"} for row in matched]
        suffix_conflict = [{**row, "symbol": "000001.SH"} for row in matched]
        code_only = [{**row, "symbol": "000001"} for row in matched]
        mismatch_ev = _build(as_of=as_of, payload=_quotes_payload(mismatch))
        suffix_ev = _build(as_of=as_of, payload=_quotes_payload(suffix_conflict))
        code_ev = _build(as_of=as_of, payload=_quotes_payload(code_only))
        assert matched_ev is not None and "_daily_bars" in matched_ev
        assert mismatch_ev is not None and suffix_ev is not None and code_ev is not None
        assert "_daily_bars" not in mismatch_ev and "_daily_bars" not in suffix_ev
        assert mismatch_ev["daily_stats"] == matched_ev["daily_stats"]
        assert mismatch_ev["rsi14"] == matched_ev["rsi14"]
        assert code_ev["_daily_bars"] == matched_ev["_daily_bars"]

    def test_missing_ohlc_does_not_change_stats_or_rsi_and_conflicts_drop_only_bad_ohlc(self):
        from app.engine.orchestrator.price_review import _parse_bars

        closes = [10.0 + (idx % 3) for idx in range(15)]
        full_rows = _daily_rows(closes)
        bare_rows = [
            {key: row[key] for key in ("trade_date", "close", "volume")} for row in full_rows
        ]
        full = _build(as_of=full_rows[-1]["trade_date"], payload=_quotes_payload(full_rows))
        bare = _build(as_of=bare_rows[-1]["trade_date"], payload=_quotes_payload(bare_rows))
        assert full is not None and bare is not None
        assert full["daily_stats"] == bare["daily_stats"]
        assert full["rsi14"] == bare["rsi14"]
        assert all(set(bar) == {"trade_date", "close"} for bar in bare["_daily_bars"])
        assert all(
            {"trade_date", "close", "open", "high", "low"} <= set(bar)
            for bar in full["_daily_bars"]
        )

        conflict_rows = [
            {"trade_date": "2024-12-20", "close": 10.0, "volume": 100, "open": 9.8,
             "high": 9.5, "low": 9.5},
            {"trade_date": "2024-12-23", "close": 10.0, "volume": 100, "open": 11.0,
             "high": 10.5, "low": 10.2},
            {"trade_date": "2024-12-24", "close": 10.0, "volume": 100, "open": 9.2,
             "high": 10.5, "low": 9.5},
            {"trade_date": "2024-12-25", "close": 10.0, "volume": 100, "open": 10.5,
             "high": 10.2, "low": 9.8},
            {"trade_date": "2024-12-26", "close": 10.0, "volume": 100, "open": 0,
             "high": -1, "low": float("nan")},
            {"trade_date": "2024-12-27", "close": 10.0, "volume": 100, "open": True,
             "high": "10.5", "low": None},
            {"trade_date": "2024-12-30", "close": 10.0, "volume": 100,
             "high": 9.0, "low": 11.0},
        ]
        ev = _build(as_of="2024-12-30", payload=_quotes_payload(conflict_rows))
        assert ev is not None
        by_date = {bar["trade_date"]: bar for bar in ev["_daily_bars"]}
        assert set(by_date["2024-12-20"]) == {"trade_date", "close", "open", "low"}
        assert by_date["2024-12-20"]["open"] == 9.8
        assert by_date["2024-12-20"]["low"] == 9.5
        assert set(by_date["2024-12-23"]) == {"trade_date", "close", "high"}
        assert set(by_date["2024-12-24"]) == {"trade_date", "close", "high", "low"}
        assert set(by_date["2024-12-25"]) == {"trade_date", "close", "high", "low"}
        assert set(by_date["2024-12-26"]) == {"trade_date", "close"}
        assert set(by_date["2024-12-27"]) == {"trade_date", "close"}
        assert set(by_date["2024-12-30"]) == {"trade_date", "close"}
        parsed = _parse_bars(date(2024, 12, 30), ev["_daily_bars"])
        assert parsed is not None and len(parsed) == len(conflict_rows)
        for bar in ev["_daily_bars"]:
            assert bar["close"] == 10.0
            if "high" in bar:
                assert bar["high"] >= bar["close"]
            if "low" in bar:
                assert bar["low"] <= bar["close"]
            if "open" in bar and "high" in bar:
                assert bar["open"] <= bar["high"]
            if "open" in bar and "low" in bar:
                assert bar["open"] >= bar["low"]

    def test_real_sample_compatible_with_price_move_issue(self):
        from app.engine.orchestrator.price_review import price_move_issue

        samples = [
            ("2026-10-22", 220.41, 221.80, 218.45),
            ("2026-10-23", 219.20, 221.10, 216.51),
            ("2026-11-05", 264.06, 272.19, 260.10),
            ("2026-11-06", 258.50, 266.00, 256.00),
            ("2026-11-09", 255.10, 259.80, 253.70),
        ]
        rows = [
            {
                "symbol": "300750.SZ",
                "trade_date": day,
                "close": close,
                "high": high,
                "low": low,
                "volume": 100000,
            }
            for day, close, high, low in samples
        ]
        ev = _build(symbol="300750.SZ", as_of="2026-11-09", payload=_quotes_payload(rows))
        assert ev is not None
        assert [bar["trade_date"] for bar in ev["_daily_bars"]] == [
            day for day, *_ in samples
        ]
        wrong = "10-23 最低 216.51 至 11-05 最高 272.19 上涨 24.6006%。"
        right = "10-23 最低 216.51 至 11-05 最高 272.19 上涨 25.7171%。"
        issue = price_move_issue(wrong, [ev])
        assert "25.7171" in issue
        assert price_move_issue(right, [ev]) == ""

    def test_finalize_strips_daily_bars_without_mutating_runtime_evidence(self):
        from app.engine.orchestrator.data_evidence import finalize_data_evidence
        from app.engine.orchestrator.pipeline import _merge_state_update

        rows = _daily_rows([10.0 + idx % 4 for idx in range(16)])
        entry = _build(as_of=rows[-1]["trade_date"], payload=_quotes_payload(rows))
        assert entry is not None
        original_bars = json.loads(json.dumps(entry["_daily_bars"]))
        runtime_entry = {**entry, "report_key": "market_report", "cited": True}
        before_runtime = json.loads(json.dumps(runtime_entry))
        state = {
            "structured_summary": {
                "data_evidence": [
                    {"ref": "Ddeadbeef", "_daily_bars": original_bars}
                ],
                "analysis_summary": f"行情 [{entry['ref']}] [Ddeadbeef]",
            }
        }
        _merge_state_update(
            state,
            {
                "reports": {"market_report": f"收盘 [{entry['ref']}]"},
                "_data_evidence": [runtime_entry],
            },
        )
        finalize_data_evidence(state)
        summary = state["structured_summary"]
        assert "_data_evidence" not in state
        persisted = summary["data_evidence"][0]
        assert "_daily_bars" not in persisted
        assert "_daily_bars" not in json.dumps(summary, ensure_ascii=False)
        assert persisted["ref"] == entry["ref"]
        assert persisted["sha256"] == entry["sha256"]
        assert persisted["excerpt"] == entry["excerpt"]
        assert persisted["daily_stats"] == entry["daily_stats"]
        assert persisted["rsi14"] == entry["rsi14"]
        assert persisted["report_key"] == "market_report" and persisted["cited"] is True
        assert "Ddeadbeef" not in str(summary)
        assert f"[{entry['ref']}]" in summary["analysis_summary"]
        assert runtime_entry == before_runtime
        assert entry["_daily_bars"] == original_bars

        no_summary = {"_data_evidence": {"market_report": [runtime_entry]}}
        finalize_data_evidence(no_summary)
        assert "_daily_bars" not in json.dumps(no_summary, ensure_ascii=False)
        assert runtime_entry["_daily_bars"] == original_bars
        model_only = {
            "structured_summary": {
                "data_evidence": [{"ref": "Ddeadbeef", "_daily_bars": original_bars}]
            }
        }
        finalize_data_evidence(model_only)
        assert model_only["structured_summary"] == {}
