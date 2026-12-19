"""价格变动核验的纯函数用例：真实报告错句、改正、回撤、无关表述与证据边界。"""

import pytest

from app.engine.orchestrator.price_review import index_cutoff_issue, price_move_issue

SYMBOL = "300750"
AS_OF = "2026-11-09"
REF = "D62390bf9"
OTHER_REF = "Dd6e8cac6"

REAL_HIGH_ERROR = (
    "10-22 收盘 220.41（最低 218.45）起反弹至 11-05 收盘 264.06（+19.8040%）、"
    "最高 272.19（自 10-23 最低 216.51 起 +24.6006%）；11-05 后连续两日回落。"
)
REAL_HIGH_FIXED = REAL_HIGH_ERROR.replace("+24.6006%", "+25.7171%")
REAL_CITE_ERROR = (
    "10-22 收盘 220.41 至 11-05 收盘 264.06 反弹 +19.8040%"
    "（10-23 最低 216.51 至 11-05 最高 272.19 为 +24.6006%）；"
    "5 日/10 日涨跌幅 +3.5180%/+4.4706% 强于创业板指同期 -0.0055%/-6.8102%"
    "（[D62390bf9]、[Dd6e8cac6]，计算）。"
)
REAL_CITE_FIXED = REAL_CITE_ERROR.replace("24.6006%", "25.7171%")

# 300750 标准库不复权日线，取真实报告的反弹起点到分析截止日。
_BARS = [
    {"trade_date": "2026-10-22", "close": 220.41, "high": 225.19, "low": 218.45},
    {"trade_date": "2026-10-23", "close": 237.60, "high": 238.00, "low": 216.51},
    {"trade_date": "2026-10-26", "close": 238.00, "high": 241.60, "low": 229.60},
    {"trade_date": "2026-10-27", "close": 233.00, "high": 238.80, "low": 232.67},
    {"trade_date": "2026-10-28", "close": 229.14, "high": 234.00, "low": 228.60},
    {"trade_date": "2026-10-29", "close": 229.07, "high": 232.11, "low": 225.45},
    {"trade_date": "2026-10-30", "close": 232.92, "high": 237.57, "low": 228.02},
    {"trade_date": "2026-11-02", "close": 240.19, "high": 244.40, "low": 233.39},
    {"trade_date": "2026-11-03", "close": 249.32, "high": 253.80, "low": 240.20},
    {"trade_date": "2026-11-04", "close": 252.88, "high": 255.00, "low": 245.50},
    {"trade_date": "2026-11-05", "close": 264.06, "high": 272.19, "low": 255.93},
    {"trade_date": "2026-11-06", "close": 254.22, "high": 269.89, "low": 251.88},
    {"trade_date": "2026-11-09", "close": 248.64, "high": 258.79, "low": 247.68},
]


def _evidence(**overrides):
    item = {
        "ref": REF,
        "tool_id": "daily_quotes",
        "symbol": SYMBOL,
        "as_of": AS_OF,
        "_daily_bars": [dict(bar) for bar in _BARS],
    }
    item.update(overrides)
    return item


def _evidence_pair():
    return [_evidence(), _evidence(ref=OTHER_REF)]


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(REAL_HIGH_ERROR, id="real_low_binding"),
        pytest.param(REAL_CITE_ERROR, id="real_citation_binding"),
    ],
)
def test_misbound_gain_reports_correct_value(content):
    issue = price_move_issue(content, _evidence_pair())
    assert issue
    assert "25.7171" in issue


def test_corrected_sentences_are_accepted():
    assert price_move_issue(REAL_HIGH_FIXED, _evidence_pair()) == ""
    assert price_move_issue(REAL_CITE_FIXED, _evidence_pair()) == ""


def test_unsigned_drawdown_may_use_absolute_magnitude():
    content = "自 11-05 最高 272.19 回落至 11-09 收盘 248.64，回撤 8.65%。"
    assert price_move_issue(content, _evidence_pair()) == ""


def test_wrong_drawdown_is_reported():
    content = "自 11-05 最高 272.19 回落至 11-09 收盘 248.64，回撤 10.00%。"
    assert price_move_issue(content, _evidence_pair())


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("目标价上看 280 元，较 11-05 收盘 264.06 仍有空间。", id="target_price"),
        pytest.param("合理估值区间 250-280 元，对应 11-05 收盘 264.06。", id="valuation_range"),
        pytest.param("5 日均线 248.20 低于 11-05 收盘 264.06，差 15.86。", id="moving_average"),
        pytest.param("创业板指 10-22 至 11-05 涨跌 -6.8102%。", id="index"),
        pytest.param(
            "贵州茅台（600519）10-22 收盘 220.41 至 11-05 收盘 264.06 上涨 19.8040%。",
            id="other_symbol",
        ),
        pytest.param(
            "若 11-09 收盘跌破 250 元，则按 11-05 收盘 264.06 回撤 5% 测算。",
            id="conditional",
        ),
        pytest.param("11-05 后连续两日回落，短期走势偏弱。", id="qualitative"),
    ],
)
def test_unrelated_or_out_of_scope_phrases_are_not_flagged(content):
    assert price_move_issue(content, _evidence_pair()) == ""


@pytest.mark.parametrize(
    "evidence",
    [
        pytest.param([], id="empty"),
        pytest.param((), id="empty_tuple"),
        pytest.param(["broken"], id="non_dict_item"),
        pytest.param([_evidence(_daily_bars=[])], id="empty_bars"),
        pytest.param([_evidence(symbol="")], id="empty_symbol"),
        pytest.param([_evidence(as_of=None)], id="missing_as_of"),
        pytest.param([_evidence(as_of="2026-13-40")], id="invalid_as_of"),
        pytest.param([_evidence(ref="D123")], id="bad_ref"),
    ],
)
def test_invalid_evidence_is_not_judged(evidence):
    assert price_move_issue(REAL_HIGH_ERROR, evidence) == ""


def test_replay_does_not_pair_separate_levels_or_an_intraday_move():
    """真实历史表格中，独立阻力位、当日跌幅和日内回落各有自己的基价。"""
    assert not price_move_issue(
        "| 11-04 最高 255.00、11-09 最高 258.79 [D62390bf9] | 距收盘 2.5579%、4.0822% |",
        [_evidence()],
    )
    bars = [
        {"trade_date": "2026-11-03", "open": 1450.0, "high": 1480.0, "low": 1435.1, "close": 1480.0},
        {"trade_date": "2026-11-04", "open": 1470.0, "high": 1480.6, "low": 1439.0, "close": 1446.44},
        {"trade_date": "2026-12-11", "open": 1538.68, "high": 1550.0, "low": 1510.6, "close": 1542.0},
        {"trade_date": "2026-12-15", "open": 1535.8, "high": 1558.73, "low": 1520.9, "close": 1525.0},
    ]
    evidence = [_evidence(symbol="600519", as_of="2026-12-19", _daily_bars=bars)]
    for sentence in (
        "| 11-03 收盘 1480.00（当日最高 1480.00）、11-04 最高 1480.60，形成双顶式高点 |"
        " 连续两日冲高受阻并于 11-04 收出 −2.2676% 阴线，阻力已验证 |",
        "12-15 盘中最高 1558.73 高于 12-11 收盘 1542.00，但收 1525.00，自高点回落 2.16%。",
    ):
        assert not price_move_issue(sentence, evidence)


@pytest.mark.parametrize("metric", ["期间换手率", "成交量增加", "，最大回撤", "，同期指数上涨", "，日均振幅"])
def test_unrelated_metric_is_not_price_return(metric):
    assert not price_move_issue(f"10-22 收盘 220.41 至 11-05 收盘 264.06 {metric} 12.34%。", [_evidence()])


def test_invalid_content_types_return_empty():
    evidence = _evidence_pair()
    assert price_move_issue(None, evidence) == ""
    assert price_move_issue("", evidence) == ""
    assert price_move_issue(b"10-23 low gain", evidence) == ""


INDEX_REF = "Dd6e8cac6"
INDEX_SYMBOL = "399006.SZ"
INDEX_AS_OF = "2026-11-09"
BLOCK_REF = "D664cfd2a"
REAL_INDEX_ERROR = (
    "[Dd6e8cac6] 基准指数 399006.SZ 日线（截止 2026-09-09 收盘，即 2026-11-09 收盘）"
)


def _index_stats(end_date="2026-11-09"):
    return [
        {
            "days": days,
            "start_date": "2026-10-30",
            "end_date": end_date,
            "price_change": {"base_date": "2026-10-29", "pct": -1.0},
        }
        for days in (3, 5, 10, 20)
    ]


def _index_evidence(**overrides):
    item = {
        "ref": INDEX_REF,
        "tool_id": "market_quotes",
        "symbol": INDEX_SYMBOL,
        "as_of": INDEX_AS_OF,
        "index_stats": _index_stats(),
    }
    item.update(overrides)
    return item


def _real_evidence():
    return [
        _evidence(),
        _index_evidence(),
        {"ref": BLOCK_REF, "tool_id": "block_trade", "symbol": SYMBOL, "as_of": INDEX_AS_OF},
    ]


def test_real_index_cutoff_conflict_is_reported():
    issue = index_cutoff_issue(REAL_INDEX_ERROR, _real_evidence())
    assert issue
    assert INDEX_REF in issue
    assert "2026-09-09" in issue and "2026-11-09" in issue


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("[Dd6e8cac6] 基准指数 399006.SZ 日线（截至 2026-11-09 收盘）", id="correct"),
        pytest.param(
            "[Dd6e8cac6] 基准指数 399006.SZ 日线（截止 2026-11-09 收盘，即 2026-11-09 收盘）",
            id="correct_with_equiv",
        ),
        pytest.param("[Dd6e8cac6] 基准指数 399006.SZ 日线（截止 2026-11-09）", id="analysis_point_no_close"),
    ],
)
def test_correct_index_cutoff_sentences_are_accepted(content):
    assert index_cutoff_issue(content, _real_evidence()) == ""


def test_reversed_equiv_date_conflict_is_reported():
    content = "[Dd6e8cac6] 基准指数 399006.SZ 日线（截止 2026-11-09 收盘，即 2026-09-09 收盘）"
    issue = index_cutoff_issue(content, _real_evidence())
    assert issue and "2026-09-09" in issue and "2026-11-09" in issue


def test_only_cited_index_evidence_is_checked_in_mixed_report():
    content = (
        "[D62390bf9] 预加载日线行情与量价复核（截止 2026-11-09）；"
        "[Dd6e8cac6] 基准指数 399006.SZ 日线（截止 2026-09-09 收盘，即 2026-11-09 收盘）；"
        "[D664cfd2a] 大宗交易样本。"
    )
    issue = index_cutoff_issue(content, _real_evidence())
    assert issue and "2026-09-09" in issue


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("[D62390bf9] 预加载日线行情与量价复核（截止 2026-11-09）", id="daily_heading"),
        pytest.param("[D664cfd2a] 大宗交易样本", id="block_trade"),
        pytest.param("[D62390bf9] 个股 300750 截至 2026-09-09 收盘。", id="daily_ref_directed"),
        pytest.param("[Dd6e8cac6] 基准指数 399006.SZ 日线（截至 2026-09-09 收盘后跟踪）。", id="after_close"),
        pytest.param("[Dd6e8cac6] 基准指数 399006.SZ 作为历史对照，截至 2026-09-09 收盘。", id="historical"),
        pytest.param("[Dd6e8cac6] 基准指数 399006.SZ 样本起点截至 2026-09-09 收盘。", id="sample_start"),
        pytest.param("[Dd6e8cac6] 自 2026-09-09 收盘起，基准指数累计上涨。", id="range_start"),
        pytest.param("[Dd6e8cac6] 若截至 2026-09-09 收盘跌破区间，则调整判断。", id="conditional"),
    ],
)
def test_index_cutoff_interference_not_flagged(content):
    assert index_cutoff_issue(content, _real_evidence()) == ""


def test_closed_day_analysis_timepoint_is_not_flagged():
    ev = _index_evidence(as_of="2026-11-08", index_stats=_index_stats(end_date="2026-11-06"))
    assert index_cutoff_issue("[Dd6e8cac6] 基准指数 399006.SZ 日线（截至 2026-11-08 收盘）", [ev]) == ""
    assert index_cutoff_issue("[Dd6e8cac6] 基准指数 399006.SZ 日线（截至 2026-11-06 收盘）", [ev]) == ""


def test_earlier_than_actual_last_day_reported_on_closed_day():
    ev = _index_evidence(as_of="2026-11-08", index_stats=_index_stats(end_date="2026-11-06"))
    issue = index_cutoff_issue("[Dd6e8cac6] 基准指数 399006.SZ 日线（截至 2026-11-05 收盘）", [ev])
    assert issue and "2026-11-06" in issue


@pytest.mark.parametrize(
    "evidence",
    [
        pytest.param([], id="empty"),
        pytest.param(["broken"], id="non_dict"),
        pytest.param([_index_evidence(index_stats=[])], id="missing_stats"),
        pytest.param(
            [
                _index_evidence(
                    index_stats=[
                        {"days": 3, "end_date": "2026-11-09"},
                        {"days": 5, "end_date": "2026-11-06"},
                    ]
                )
            ],
            id="conflicting_end_dates",
        ),
        pytest.param([_index_evidence(index_stats=[{"days": 3}])], id="missing_end_date"),
        pytest.param([_index_evidence(as_of="2026-11-08")], id="end_after_as_of"),
        pytest.param([_index_evidence(symbol="")], id="empty_symbol"),
        pytest.param([_index_evidence(ref="D123")], id="bad_ref"),
        pytest.param(
            [_index_evidence(), _index_evidence(index_stats=_index_stats(end_date="2026-11-06"))],
            id="duplicate_conflict",
        ),
        pytest.param([_index_evidence(symbol="000300.SH")], id="symbol_conflict"),
    ],
)
def test_unclear_or_conflicting_index_evidence_not_judged(evidence):
    assert index_cutoff_issue(REAL_INDEX_ERROR, evidence) == ""


def test_adjacent_multiple_citations_are_ambiguous():
    other = _index_evidence(ref="D12345678", symbol="000300.SH", index_stats=_index_stats(end_date="2026-11-06"))
    content = "[Dd6e8cac6][D12345678] 基准指数（截至 2026-09-09 收盘）"
    assert index_cutoff_issue(content, [_index_evidence(), other]) == ""


def test_index_cutoff_invalid_content_types_return_empty():
    evidence = _real_evidence()
    assert index_cutoff_issue(None, evidence) == ""
    assert index_cutoff_issue("", evidence) == ""
    assert index_cutoff_issue(b"until 2026-09-09 close", evidence) == ""
