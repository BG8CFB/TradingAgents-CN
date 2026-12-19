"""时间窗口核验的纯函数用例：真实报告错句、合法起点、预测序号与证据边界。"""

import pytest

from app.engine.orchestrator.window_review import window_issue

SYMBOL = "300750"
AS_OF = "2026-11-09"
REF = "D62390bf9"
OTHER_REF = "Dd6e8cac6"
REAL_RSI_ERROR = (
    "| RSI(14) | 14日涨跌幅度累加，2026-10-27~11-09 | 45.4844 | [D62390bf9] + calc_batch | 中性区间 |"
)
REAL_DAY_ERROR = "- 观察窗口 2026-11-13（第 5 个交易日）：确认 243.34 支撑。"
RSI14 = {
    "method": "sma",
    "periods": 14,
    "base_date": "2026-10-20",
    "start_date": "2026-10-21",
    "end_date": AS_OF,
    "gain_sum": 52.58,
    "loss_sum": 63.02,
    "value": 45.4844,
}
CROSS_YEAR_RSI = {
    "method": "sma",
    "periods": 14,
    "base_date": "2023-12-25",
    "start_date": "2023-12-26",
    "end_date": "2024-01-08",
    "gain_sum": 20.0,
    "loss_sum": 18.0,
    "value": 52.6316,
}


def _evidence(**overrides):
    return {
        "ref": REF,
        "tool_id": "daily_quotes",
        "symbol": SYMBOL,
        "as_of": AS_OF,
        "rsi14": dict(RSI14),
        **overrides,
    }


def _cross_year_evidence():
    return {
        "ref": "Dabcdef12",
        "tool_id": "daily_quotes",
        "symbol": "000001.SZ",
        "as_of": "2024-01-08",
        "rsi14": dict(CROSS_YEAR_RSI),
    }


def _assert_rsi_correction(issue):
    assert issue
    assert REF in issue
    assert "2026-10-20" in issue
    assert "2026-10-21" in issue
    assert "2026-11-09" in issue


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(REAL_RSI_ERROR, id="real_table_row"),
        pytest.param("RSI(14) 45.4844，区间 2026-10-27 至 2026-11-09", id="comma_range"),
        pytest.param("**RSI(14)**（2026-10-27~11-09）为 45.4844", id="bold_parentheses"),
        pytest.param(
            "RSI（14）显示 45.4844，统计区间：2026年10月27日至11月9日",
            id="fullwidth_chinese_dates",
        ),
        pytest.param("RSI14 在 2026-11-09~10-27 的值为 45.4844", id="reversed_iso_dates"),
        pytest.param("从 2026-10-27 到 2026-11-09 的 RSI(14) 为 45.4844", id="range_before_rsi"),
        pytest.param("RSI(14) 区间 10-27~11-09 为 45.4844", id="omitted_year"),
        pytest.param(
            "300750：RSI(14) 的 45.4844 标成 2026-10-27 至 2026-11-09（[D62390bf9]）",
            id="same_symbol_with_citation",
        ),
        pytest.param("（RSI(14)）区间（2026-10-27~11-09）", id="wrapped_parentheses"),
        pytest.param(
            "RSI(14) [D62390bf9] 区间 2026-10-27~11-09",
            id="current_citation_between_rsi_and_range",
        ),
        pytest.param(
            "成交额 50000 元，RSI(14) 2026-10-27~11-09 为 45.4844",
            id="five_digit_amount_not_security",
        ),
        pytest.param(
            "持有 10000 天，RSI(14) 2026-10-27~11-09 为 45.4844",
            id="five_digit_days_not_security",
        ),
    ],
)
def test_impossible_short_rsi_window_is_rejected(content):
    _assert_rsi_correction(window_issue(content, [_evidence()]))


def test_duplicate_identical_evidence_is_allowed():
    _assert_rsi_correction(window_issue(REAL_RSI_ERROR, [_evidence(), _evidence()]))


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(
            "RSI(14) 45.4844（基日 2026-10-20 至 2026-11-09）",
            id="base_date_start_accepted",
        ),
        pytest.param(
            "RSI(14) 45.4844，变动区间 2026-10-21 至 2026-11-09",
            id="first_change_start_accepted",
        ),
        pytest.param("RSI(14) 2026-10-27 至 2026-11-05 为 45.48", id="other_end_date"),
        pytest.param("RSI(14) 2026-10-15 至 2026-11-09 为 45.48", id="earlier_start_longer"),
        pytest.param(
            "回顾：RSI(14) 2026-10-27 至 2026-11-09 为 45.48",
            id="historical_review",
        ),
        pytest.param(
            "若 RSI(14) 在 2026-10-27 至 2026-11-09 为 45.48，则超卖",
            id="conditional",
        ),
        pytest.param(
            "Wilder RSI(14) 2026-10-27 至 2026-11-09 为 45.48",
            id="different_algorithm",
        ),
        pytest.param("RSI(6) 2026-10-27 至 2026-11-09 为 45.48", id="other_period"),
        pytest.param(
            "RSI(14) 显示超买，短期量能区间 2026-10-27 至 2026-11-09 放大",
            id="unrelated_range",
        ),
        pytest.param(
            "RSI(14) 为 45.48。另一段区间 2026-10-27 至 2026-11-09 为无关统计",
            id="separate_sentence_range",
        ),
        pytest.param(
            "RSI(14) 大于 50 时，从 2026-10-27 至 2026-11-09 均已确认",
            id="unbound_value",
        ),
        pytest.param(
            "腾讯控股（00700）RSI(14) 2026-10-27~11-09",
            id="other_hk_stock_in_parens",
        ),
        pytest.param(
            "腾讯控股(00700.HK) RSI(14) 2026-10-27 至 2026-11-09",
            id="other_hk_stock_suffix",
        ),
        pytest.param(
            "RSI(14) [Dd6e8cac6] 区间 2026-10-27~11-09",
            id="foreign_citation_between",
        ),
    ],
)
def test_correct_or_unrelated_rsi_window_is_not_flagged(content):
    assert window_issue(content, [_evidence()]) == ""


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("贵州茅台（600519）RSI(14) 2026-10-27~11-09", id="other_stock_code"),
        pytest.param("创业板指 RSI(14) 2026-10-27~11-09", id="index"),
        pytest.param("RSI(14) 2026-10-27~11-09（[Dd6e8cac6]）", id="foreign_citation"),
        pytest.param("周线 RSI(14) 2026-10-27~11-09", id="non_daily"),
        pytest.param(
            "预计 RSI(14) 2026-10-27~11-09 将回落",
            id="prediction",
        ),
        pytest.param("RSI(14) " + "说明" * 300 + " 2026-10-27 至 2026-11-09", id="overlong_segment"),
    ],
)
def test_interference_and_out_of_scope_rsi_phrases_are_not_judged(content):
    assert window_issue(content, [_evidence()]) == ""


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(REAL_DAY_ERROR, id="real_observation_window"),
        pytest.param(
            "观察窗口 **2026-11-13**（第 **5** 个交易日）：确认 243.34 支撑。",
            id="markdown_bold",
        ),
        pytest.param("2026-11-13 是第 5 个交易日，确认 243.34 支撑。", id="date_before_ordinal"),
        pytest.param("第 5 个交易日（2026-11-13）确认 243.34 支撑。", id="ordinal_before_date"),
        pytest.param("观察窗口 2026年11月13日（第五个交易日）", id="chinese_date_and_ordinal"),
        pytest.param("观察窗口 11-13（第 5 个交易日）", id="omitted_year_future"),
        pytest.param("观察窗口 2026-11-11（第 3 个交易日）", id="two_natural_days_for_day_three"),
        pytest.param(
            "首日2026-11-10，第7个交易日按交易日历约为2026-11-13",
            id="too_early_second_clause",
        ),
        pytest.param(
            "首日 11-10（第 1 个交易日），11-13（第 5 个交易日）",
            id="too_early_second_parenthesis",
        ),
    ],
)
def test_impossible_observation_day_is_rejected(content):
    issue = window_issue(content, [_evidence()])
    assert issue
    assert REF in issue
    assert "2026-11-09" in issue
    if "首日" in content:
        assert "2026-11-13" in issue


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("观察窗口 2026-11-16（第 5 个交易日）", id="fifth_day_reachable"),
        pytest.param(
            "**分析日期：2026-11-09｜投资期限：7个交易日（首日2026-11-10，"
            "第7个交易日按交易日历约为2026-11-18，节假日以交易所公告为准）**",
            id="real_report_first_day_and_seventh_day",
        ),
        pytest.param("首日 11-10，第 7 个交易日观察收盘", id="separate_ordinal_with_no_date"),
        pytest.param("首日 11-10、第 7 个交易日观察收盘", id="separate_ordinal_enumeration"),
        pytest.param("观察窗口 2026-11-14（第 5 个交易日）", id="exact_natural_day_bound"),
        pytest.param("观察窗口 2026-11-13（第 4 个交易日）", id="fourth_day_reachable"),
        pytest.param("2026-11-05（第 5 个交易日）", id="past_date"),
        pytest.param("2026-11-09（第 1 个交易日）", id="baseline_date"),
        pytest.param("若 2026-11-13（第 5 个交易日）跌破支撑", id="conditional"),
        pytest.param(
            "自 2026-11-01 起第 5 个交易日为 2026-11-13",
            id="other_explicit_anchor",
        ),
        pytest.param("财报后第 5 个交易日（2026-11-13）", id="event_anchor"),
        pytest.param("第 5 个交易日将出现支撑", id="without_anchor_date"),
        pytest.param("2026-11-13 确认 243.34 支撑", id="without_ordinal"),
        pytest.param("观察窗口 2026-11-13；第 5 个交易日", id="separate_segments"),
        pytest.param("贵州茅台（600519）观察窗口 2026-11-13（第 5 个交易日）", id="other_stock"),
        pytest.param(
            "观察窗口 2026-11-13（第 5 个交易日）[Dd6e8cac6]",
            id="foreign_citation",
        ),
    ],
)
def test_unrelated_or_reachable_observation_day_is_not_flagged(content):
    assert window_issue(content, [_evidence()]) == ""


def test_unreachable_ordinal_range_observation_day_is_rejected():
    issue = window_issue(
        "观察窗口 2026-11-13（第 1–7 个交易日）：确认 243.34 支撑。",
        [_evidence()],
    )
    assert issue
    assert REF in issue
    assert "2026-11-09" in issue
    assert "2026-11-13" in issue
    assert "4 个自然日" in issue
    assert "第 7 个交易日" in issue


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(
            "观察窗口 2026-11-18（第 1–7 个交易日）：确认 243.34 支撑。",
            id="range_end_reachable",
        ),
        pytest.param(
            "首日 2026-11-10（第 1–7 个交易日）：确认 243.34 支撑。",
            id="range_start_endpoint_not_misjudged",
        ),
        pytest.param(
            "第 1 个交易日 2026-11-10（第 1–7 个交易日）：确认 243.34 支撑。",
            id="first_ordinal_marks_range_start",
        ),
        pytest.param(
            "第 1–7 个交易日（2026-11-10 至 2026-11-18）：确认 243.34 支撑。",
            id="date_range_endpoints_not_single_day",
        ),
        pytest.param(
            "自 2026-11-10 起第 1–7 个交易日：确认 243.34 支撑。",
            id="anchor_start_range",
        ),
    ],
)
def test_reachable_or_range_start_observation_window_is_not_flagged(content):
    assert window_issue(content, [_evidence()]) == ""


def test_cross_year_rsi_window_errors_and_valid_starts():
    evidence = [_cross_year_evidence()]
    issue = window_issue("RSI(14) 52.6316，2023-12-28~01-08", evidence)
    assert issue
    assert "2023-12-25" in issue
    assert "2023-12-26" in issue
    assert "2024-01-08" in issue
    assert window_issue("RSI(14) 52.6316，2023-12-25~01-08", evidence) == ""
    assert window_issue("RSI(14) 52.6316，2023-12-26~2024-01-08", evidence) == ""


@pytest.mark.parametrize(
    "evidence",
    [
        pytest.param([], id="empty"),
        pytest.param((), id="empty_tuple"),
        pytest.param([{"ref": OTHER_REF, "tool_id": "market_quotes", "symbol": "399006.SZ"}], id="non_daily"),
        pytest.param([_evidence(ref="D123")], id="bad_ref"),
        pytest.param([_evidence(symbol="")], id="empty_symbol"),
        pytest.param([_evidence(as_of=None)], id="missing_as_of"),
        pytest.param([_evidence(as_of="2026-13-40")], id="invalid_as_of"),
        pytest.param(["broken"], id="non_dict_item"),
        pytest.param(
            [_evidence(), _evidence(symbol="000001", ref="Dabcdef12")],
            id="mixed_symbols",
        ),
        pytest.param(
            [_evidence(), _evidence(as_of="2026-11-10", ref="Dabcdef12")],
            id="multiple_cutoffs",
        ),
    ],
)
def test_invalid_or_conflicting_evidence_is_not_judged(evidence):
    assert window_issue(REAL_RSI_ERROR, evidence) == ""
    assert window_issue(REAL_DAY_ERROR, evidence) == ""


@pytest.mark.parametrize(
    "override",
    [
        pytest.param({"method": "wilder"}, id="wrong_method"),
        pytest.param({"periods": 6}, id="wrong_periods"),
        pytest.param({"base_date": "2026-10-22"}, id="unordered_dates"),
        pytest.param({"end_date": "2026-11-10"}, id="end_after_as_of"),
        pytest.param({"value": 99.9999}, id="value_mismatch"),
    ],
)
def test_malformed_rsi_disables_rsi_check_only(override):
    evidence = [_evidence(rsi14={**RSI14, **override})]
    assert window_issue(REAL_RSI_ERROR, evidence) == ""
    assert window_issue(REAL_DAY_ERROR, evidence)


def test_missing_rsi_field_still_checks_observation_day():
    data = _evidence()
    data.pop("rsi14")
    assert window_issue(REAL_RSI_ERROR, [data]) == ""
    assert window_issue(REAL_DAY_ERROR, [data])


def test_conflicting_rsi_values_disable_rsi_check():
    alternative = _evidence(rsi14={**RSI14, "base_date": "2026-10-19"})
    assert window_issue(REAL_RSI_ERROR, [_evidence(), alternative]) == ""


def test_invalid_content_types_return_empty():
    assert window_issue(None, [_evidence()]) == ""
    assert window_issue("", [_evidence()]) == ""
    assert window_issue(b"RSI(14) 2026-10-27~11-09", [_evidence()]) == ""


@pytest.mark.parametrize("text", [
    "| RSI(14) | 45.4844 | 近十日股价区间 2026-10-27~11-09 |",
    "2026-11-13 观察披露情况，另在第 5 个交易日复核。",
])
def test_date_near_an_unrelated_measure_is_not_a_window_binding(text):
    assert not window_issue(text, [_evidence()])


def test_same_window_with_conflicting_values_is_not_used():
    other = _evidence(rsi14={**RSI14, "gain_sum": 20, "loss_sum": 20, "value": 50})
    assert not window_issue(REAL_RSI_ERROR, [_evidence(), other])


def _dec_evidence():
    return {
        "ref": REF,
        "tool_id": "daily_quotes",
        "symbol": SYMBOL,
        "as_of": "2026-12-30",
    }


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("观察窗口 01-01（第 3 个交易日）", id="next_year_omitted_year"),
        pytest.param("观察窗口 1月1日（第 3 个交易日）", id="next_year_chinese_date"),
        pytest.param("观察窗口 2027-01-01（第 3 个交易日）", id="next_year_explicit"),
    ],
)
def test_december_prediction_resolves_january_to_next_year(content):
    issue = window_issue(content, [_dec_evidence()])
    assert issue
    assert REF in issue
    assert "2026-12-30" in issue


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("观察窗口 01-03（第 3 个交易日）", id="next_year_reachable"),
        pytest.param("观察窗口 01-01（第 1 个交易日）", id="first_day_reachable"),
        pytest.param("回顾：观察窗口 01-01（第 3 个交易日）", id="historical_review_excluded"),
        pytest.param("观察窗口 2026-01-01（第 3 个交易日）", id="explicit_past_year"),
    ],
)
def test_december_observation_day_negatives(content):
    assert window_issue(content, [_dec_evidence()]) == ""


@pytest.mark.parametrize(
    "content, as_of, expected",
    [
        pytest.param(
            "7 个交易日窗口关键时间点（自 2026-11-10 起第 1–7 个交易日，"
            "未核实开市日，仅标序号）",
            "2026-11-09",
            ("2026-11-10",),
            id="real_window_sample",
        ),
        pytest.param(
            "7 个交易日窗口关键时间点（自 2026-12-01 起第 1–7 个交易日，"
            "未来开市日未核实，仅标交易日序号）",
            "2026-11-28",
            ("2026-12-01",),
            id="different_date_december",
        ),
        pytest.param(
            "7 个交易日窗口关键时间点（自 2027-01-05 起第 1–7 个交易日，"
            "未核实开市日，仅标序号）",
            "2026-12-31",
            ("2027-01-05",),
            id="different_date_next_year",
        ),
        pytest.param(
            "投资期限：7 个交易日，自 2026-08-04 起计第 1 个至第 7 个交易日"
            "（未来开市日未核实，仅标交易日序号）。",
            "2026-08-03",
            ("2026-08-04",),
            id="real_horizon_sample",
        ),
        pytest.param(
            "第 1 个交易日按常规日历为 2026-08-04，第 7 个交易日约 2026-08-12，"
            "此为推断，以交易所日历为准。",
            "2026-08-03",
            ("2026-08-04", "2026-08-12"),
            id="inferred_calendar_dates",
        ),
        pytest.param(
            "第 1 个交易日按常规日历为 2026-12-02，第 5 个交易日约 2026-12-06，"
            "此为推断，以交易所日历为准。",
            "2026-12-01",
            ("2026-12-02", "2026-12-06"),
            id="inferred_calendar_different_dates",
        ),
    ],
)
def test_marked_future_dates_in_outlook_are_rejected(content, as_of, expected):
    issue = window_issue(content, [_evidence(as_of=as_of, rsi14=None)])
    assert issue
    assert REF in issue
    assert "相对交易日序号" in issue
    assert "已查" not in issue
    for day in expected:
        assert day in issue


def test_same_line_marker_conflicts_with_reachable_date():
    content = "观察窗口 2026-11-16（第 5 个交易日）。未核实开市日，仅标序号。"
    issue = window_issue(content, [_evidence()])
    assert issue
    assert REF in issue
    assert "2026-11-16" in issue


def test_marker_on_separate_line_does_not_conflict():
    content = "观察窗口 2026-11-16（第 5 个交易日）。\n未核实开市日，仅标序号。"
    assert window_issue(content, [_evidence()]) == ""


@pytest.mark.parametrize(
    "content, as_of",
    [
        pytest.param("观察窗口 2026-11-16（第 5 个交易日）", "2026-11-09", id="reachable"),
        pytest.param("观察窗口 2026-12-07（第 5 个交易日）", "2026-12-01", id="reachable_december"),
        pytest.param("观察窗口 2027-01-08（第 5 个交易日）", "2027-01-01", id="reachable_next_year"),
        pytest.param("自 2026-11-10 起第 1–7 个交易日", "2026-11-09", id="range_without_marker"),
        pytest.param(
            "投资期限：7 个交易日，自 2026-08-04 起计第 1 个至第 7 个交易日"
            "（以交易所日历为准）。",
            "2026-08-03",
            id="horizon_without_marker",
        ),
        pytest.param(
            "第 1 个交易日按交易日历约为 2026-08-04",
            "2026-08-03",
            id="calendar_estimate_without_marker",
        ),
    ],
)
def test_reachable_dates_without_conflict_markers_keep_old_behavior(content, as_of):
    assert window_issue(content, [_evidence(as_of=as_of, rsi14=None)]) == ""


@pytest.mark.parametrize(
    "content, as_of",
    [
        pytest.param(
            "回顾：观察窗口 2026-11-16（第 5 个交易日，未核实开市日，仅标序号）",
            "2026-11-09",
            id="historical_review",
        ),
        pytest.param(
            "若 2026-11-16（第 5 个交易日，未核实开市日，仅标序号）突破",
            "2026-11-09",
            id="conditional",
        ),
        pytest.param(
            "自 2026-11-01 起第 5 个交易日为 2026-11-16，未核实开市日，仅标序号",
            "2026-11-09",
            id="other_past_anchor",
        ),
        pytest.param(
            "财报后第 5 个交易日（2026-11-16，未核实开市日，仅标序号）",
            "2026-11-09",
            id="event_anchor",
        ),
        pytest.param(
            "通知日期为 2026-11-16（第 5 个交易日，未核实开市日，仅标序号）",
            "2026-11-09",
            id="notification_date",
        ),
        pytest.param(
            "财报预计日 2026-11-16（第 5 个交易日，未核实开市日，仅标序号）",
            "2026-11-09",
            id="earnings_forecast_date",
        ),
        pytest.param(
            "观察窗口 2026-11-05（第 5 个交易日，未核实开市日，仅标序号）",
            "2026-11-09",
            id="past_individual_date",
        ),
        pytest.param(
            "自 2026-11-05 起第 1–7 个交易日（未核实开市日，仅标序号）",
            "2026-11-09",
            id="past_start_anchor",
        ),
    ],
)
def test_non_outlook_or_past_marked_dates_keep_old_behavior(content, as_of):
    assert window_issue(content, [_evidence(as_of=as_of, rsi14=None)]) == ""
