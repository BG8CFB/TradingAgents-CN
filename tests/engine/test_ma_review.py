"""均线比较核验的纯函数用例：真实报告错句、正确口径与证据边界。"""

import pytest

from app.engine.orchestrator.ma_review import ma_comparison_issue

SYMBOL = "300750"
AS_OF = "2026-11-09"
REF = "D62390bf9"
OTHER_SOURCE_REF = "Dd6e8cac6"
REAL_ERROR_1 = "MA60（313.2810）高悬于收盘价上方 20.6336%（计算）"
REAL_ERROR_2 = "MA60 313.2810 高于收盘 20.6336%（计算）"


def _evidence(**overrides):
    """取真实 300750 样本中与算法相关的日线复核字段。"""
    means = {3: 255.64, 5: 253.824, 10: 243.344, 20: 250.4085, 60: 313.281}
    return {
        "ref": REF,
        "tool_id": "daily_quotes",
        "symbol": SYMBOL,
        "as_of": AS_OF,
        "daily_stats": [
            {
                "days": days,
                "mean_close": mean,
                "end_date": AS_OF,
                "price_change": {"end_close": 248.64},
            }
            for days, mean in means.items()
        ],
        **overrides,
    }


def _index_evidence():
    return {"ref": OTHER_SOURCE_REF, "tool_id": "market_quotes", "symbol": "399006.SZ"}


def _assert_correction(issue):
    assert issue
    assert REF in issue
    assert "20.6336" in issue
    assert "25.9978" in issue


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(REAL_ERROR_1, id="market_report_ma_above_close_phrase"),
        pytest.param(REAL_ERROR_2, id="market_report_ma_above_close"),
        pytest.param(
            "**MA60**（313.2810） 高于收盘价约 20.6336%",
            id="bold_whitespace_approx",
        ),
        pytest.param(
            "MA60 313.2810 高于收盘 20.63%",
            id="two_decimal_opposite_denominator",
        ),
        pytest.param(
            "300750：MA60 313.2810 高于收盘 20.6336%（[D62390bf9]）",
            id="same_symbol_with_citation",
        ),
    ],
)
def test_wrong_denominator_for_ma_above_close_is_rejected(content):
    issue = ma_comparison_issue(content, [_evidence()])
    _assert_correction(issue)


def test_duplicate_identical_evidence_is_allowed():
    issue = ma_comparison_issue(REAL_ERROR_2, [_evidence(), _evidence()])
    _assert_correction(issue)


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(
            "MA60=313.2810，收盘 248.64 低于 MA60 约 20.6336%（计算自 [D62390bf9]）",
            id="trader_correct_sentence",
        ),
        pytest.param("MA60 313.2810 高于收盘 25.9978%", id="ma_above_close"),
        pytest.param("收盘价在 MA60 下方 20.6336%", id="close_below_ma"),
        pytest.param("MA60 在收盘价上方约 25.9978%（[D62390bf9]）", id="ma_above_close_approx"),
        pytest.param("MA60 较收盘价高 25.9978%", id="ma_higher_than_close"),
        pytest.param("**MA60** 313.2810 高于收盘 **25.9978%**", id="formatted_correct"),
    ],
)
def test_correct_direction_and_denominator_is_not_flagged(content):
    assert ma_comparison_issue(content, [_evidence()]) == ""


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(
            "MA60 313.2810 低于收盘价 20.6336%（[D62390bf9]）",
            id="ma_below_close_claims_exact_ratio",
        ),
        pytest.param(
            "收盘 248.64 高于 MA60 25.9978%（[D62390bf9]）",
            id="close_above_ma_claims_exact_ratio",
        ),
        pytest.param("MA60 在收盘价下方 20.6336%", id="reversed_relation_phrase"),
    ],
)
def test_reversed_direction_with_exact_ratio_is_rejected(content):
    issue = ma_comparison_issue(content, [_evidence()])
    _assert_correction(issue)


def test_rounding_indistinguishable_ratios_are_not_flagged():
    evidence = _evidence()
    for stat in evidence["daily_stats"]:
        stat["price_change"]["end_close"] = 100.0
    stat = next(item for item in evidence["daily_stats"] if item["days"] == 5)
    stat["mean_close"] = 100.5
    assert ma_comparison_issue("MA5 100.50 高于收盘价 0.50%", [evidence]) == ""


@pytest.mark.parametrize(
    "override",
    [
        {"tool_id": "daily_indicators"},
        {"ref": "D123"},
        {"daily_stats": {"days": 60}},
        {"daily_stats": ["broken"]},
        {"daily_stats": _evidence()["daily_stats"][:-1]},
    ],
)
def test_malformed_evidence_is_not_judged(override):
    assert ma_comparison_issue(REAL_ERROR_2, [_evidence(**override)]) == ""


@pytest.mark.parametrize("key", ["symbol", "as_of", "daily_stats", "mean_close", "price_change", "end_close"])
def test_missing_fields_are_not_judged(key):
    data = _evidence()
    stat = data["daily_stats"][-1]
    parent = next(obj for obj in (data, stat, stat["price_change"]) if key in obj)
    parent.pop(key)
    assert ma_comparison_issue(REAL_ERROR_2, [data]) == ""


@pytest.mark.parametrize("key", ["mean_close", "end_close"])
@pytest.mark.parametrize("bad", [0, -1, True, "313.281", float("nan"), float("inf")])
def test_invalid_values_are_not_judged(key, bad):
    data = _evidence()
    stat = data["daily_stats"][-1]
    (stat if key == "mean_close" else stat["price_change"])[key] = bad
    assert ma_comparison_issue(REAL_ERROR_2, [data]) == ""


def test_future_window_is_not_judged():
    data = _evidence()
    data["daily_stats"][-1]["end_date"] = "2026-11-10"
    assert ma_comparison_issue(REAL_ERROR_2, [data]) == ""


def test_conflicting_daily_evidence_is_not_judged():
    conflicting = _evidence(ref="Dabcdef12")
    conflicting["daily_stats"][-1]["mean_close"] = 320.0
    assert ma_comparison_issue(REAL_ERROR_2, [_evidence(), conflicting]) == ""


def test_no_evidence_or_non_daily_evidence_is_not_judged():
    assert ma_comparison_issue(REAL_ERROR_2) == ""
    assert ma_comparison_issue(REAL_ERROR_2, ()) == ""
    assert ma_comparison_issue(REAL_ERROR_2, [_index_evidence()]) == ""


@pytest.mark.parametrize(
    ("content", "evidence_symbol"),
    [
        pytest.param("300750：MA60 313.2810 高于收盘 20.6336%", "000001", id="target_other_than_evidence"),
        pytest.param("贵州茅台（600519）MA60 313.2810 高于收盘 20.6336%", SYMBOL, id="other_stock_named"),
    ],
)
def test_different_symbol_is_not_judged(content, evidence_symbol):
    assert ma_comparison_issue(content, [_evidence(symbol=evidence_symbol)]) == ""


@pytest.mark.parametrize(
    ("content", "with_index"),
    [
        pytest.param("创业板指 MA60 高于收盘 20.6336%", False, id="index"),
        pytest.param(
            "MA60 313.2810 高于收盘 20.6336%（[Dd6e8cac6]）",
            True,
            id="foreign_citation",
        ),
        pytest.param("周线 MA60 313.2810 高于收盘 20.6336%", False, id="non_daily"),
        pytest.param("若 MA60 313.2810 高于收盘 20.6336%，则应减仓。", False, id="condition"),
        pytest.param("2026-08-07 MA60 313.2810 高于收盘 20.6336%", False, id="historical_date"),
        pytest.param("预计 MA60 将高于收盘 20.6336%", False, id="prediction"),
        pytest.param("MA60 高于收盘 20.6336%~25.9978%", False, id="range"),
        pytest.param("距 MA60 -20.6336%", False, id="distance_only"),
        pytest.param("MA60回落，昨日该均线高于收盘20.6336%", False, id="yesterday"),
        pytest.param("MA60和MA5都高于收盘20.6336%", False, id="ambiguous_subject"),
        pytest.param("MA60未高于收盘20.6336%", False, id="negation"),
        pytest.param("MA60目标线高于收盘20.6336%", False, id="target_not_current"),
        pytest.param("昨日MA60高于收盘20.6336%", False, id="yesterday_close"),
        pytest.param("MA60高于收盘20.6336%以上", False, id="threshold"),
        pytest.param("MA60回落后阻力位高于收盘20.6336%", False, id="other_subject"),
        pytest.param("MA60高于收盘20.6336%（[DFA112233]）", False, id="foreign_ref_upper"),
        pytest.param("MA60 高于收盘 30.12%", False, id="unrelated_percentage"),
    ],
)
def test_interference_and_out_of_scope_phrases_are_not_judged(content, with_index):
    evidence = [_evidence()] + ([_index_evidence()] if with_index else [])
    assert ma_comparison_issue(content, evidence) == ""
