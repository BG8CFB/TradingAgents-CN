import json

import pytest

from app.engine.orchestrator.block_trade_review import (
    block_amount_issue,
    build_block_facts,
    format_block_review,
)

SYMBOL = "300750"
AS_OF = "2026-11-09"
REF = "D94749be6"


def _trade(trade_date, amount, symbol=SYMBOL):
    return {
        "symbol": symbol,
        "trade_date": trade_date,
        "price": "100.00",
        "volume": "100",
        "amount": amount,
        "detail_status": "grouped",
    }


def _envelope(trades, *, shown=None, **overrides):
    scope = {
        "shown": len(trades) if shown is None else shown,
        "truncated": False,
        "legacy": False,
        "incomplete_amounts": False,
    }
    scope.update(overrides)
    return {"status": "success", "data": json.dumps(trades, ensure_ascii=False), "block_trade_scope": scope}


def _evidence(facts=None):
    return [{"tool_id": "block_trade", "ref": REF, "symbol": SYMBOL, "as_of": AS_OF, "block_trade_facts": facts or {}}]


def test_build_block_facts_three_trades_and_duplicates():
    three = [
        _trade("2026-11-05", "64985200.00"),
        _trade("2026-11-05", "50593900.00"),
        _trade("2026-11-05", "78399400.00"),
    ]
    assert build_block_facts(_envelope(three), symbol=SYMBOL, as_of=AS_OF) == {
        "2026-11-05": ["64985200.00", "50593900.00", "78399400.00"]
    }
    dup = [_trade("2026-11-05", "100.00"), _trade("2026-11-05", "100.00")]
    assert build_block_facts(_envelope(dup), symbol=SYMBOL, as_of=AS_OF) == {"2026-11-05": ["100.00", "100.00"]}


def test_build_block_facts_orders_days_descending():
    trades = [_trade("2026-11-05", "100.00"), _trade("2026-11-06", "200.00")]
    facts = build_block_facts(_envelope(trades), symbol=SYMBOL, as_of=AS_OF)
    assert list(facts) == ["2026-11-06", "2026-11-05"]
    assert facts["2026-11-06"] == ["200.00"]


@pytest.mark.parametrize(
    "envelope",
    [
        _envelope([_trade("2026-11-05", "not-a-number")]),
        _envelope([_trade("2026-11-05", "-1.00")]),
        _envelope([_trade("2026-11-05", "0.001")]),
        _envelope([{**_trade("2026-11-05", "100.00"), "detail_status": "legacy"}]),
        {**_envelope([_trade("2026-11-05", "100.00")]), "status": "error"},
        _envelope([_trade("2026-11-10", "100.00")]),
        _envelope([_trade("2026-11-05", "100.00", symbol="000001")]),
        _envelope([_trade("2026/11/05", "100.00")]),
        _envelope([_trade("2026-11-05", "100.00")], truncated=True),
        _envelope([_trade("2026-11-05", "100.00")], legacy=True),
        _envelope([_trade("2026-11-05", "100.00")], incomplete_amounts=True),
        _envelope([_trade("2026-11-05", "100.00")], shown=2),
        {"data": json.dumps([_trade("2026-11-05", "100.00")])},
        {"data": "{", "block_trade_scope": {}},
        _envelope([_trade("2026-11-05", "100.00")] * 51),
    ],
)
def test_build_block_facts_rejects_invalid_input(envelope):
    assert build_block_facts(envelope, symbol=SYMBOL, as_of=AS_OF) == {}


def test_format_block_review_lists_source_data_and_total():
    facts = {"2026-11-05": ["64985200.00", "50593900.00", "78399400.00"]}
    output = format_block_review(_evidence(facts))
    compact = output.replace(",", "")
    assert REF in output and "2026-11-05" in output
    assert "笔" in output and "元" in output
    assert all(v in compact for v in ("64985200", "50593900", "78399400", "193978500"))


@pytest.mark.parametrize("evidence", [[], _evidence()])
def test_format_block_review_returns_empty_when_data_missing(evidence):
    assert format_block_review(evidence) == ""


def test_block_amount_issue_rejects_j4_original():
    content = "11月5日大宗交易共两笔，成交金额分别为 65,985,200 元和 50,593,900 元，合计 115,579,100 元。"
    assert block_amount_issue(content).strip()


@pytest.mark.parametrize(
    "content",
    [
        "大宗交易两笔：65,985,200 元、50,593,900 元，合计 115,579,100 元。",
        "机构专用卖单两笔，65,985,200 元 + 50,593,900 元 = 115,579,100 元。",
        "当日大宗交易2笔，金额 65,985,200 元与 50,593,900 元，合计 115,579,100 元。",
        "当日大宗两笔，金额 65,985,200 元加 50,593,900 元，合计 115,579,100 元。",
    ],
)
def test_block_amount_issue_rejects_arithmetic_variants(content):
    assert block_amount_issue(content).strip()


def test_block_amount_issue_accepts_correct_and_unordered_match():
    assert block_amount_issue("大宗交易两笔，64,985,200 元和 50,593,900 元，合计 115,579,100 元。") == ""
    content = "2026-11-05 [D94749be6] 大宗交易两笔，50,593,900 元和 64,985,200 元，合计 115,579,100 元。"
    evidence = _evidence({"2026-11-05": ["64985200.00", "50593900.00"]})
    assert block_amount_issue(content, evidence=evidence) == ""


def test_review_replays_sentence_in_large_markdown_report():
    claim = (
        "11-05 出现两笔以 264.06 元成交的机构专用卖单（65,985,200 与 "
        "50,593,900 元，合计 115,579,100 元）后，11-06 收盘 254.22 跌 3.7264%。"
    )
    report = ("历史数据说明。\n" * 3200) + claim
    assert block_amount_issue(report)
    assert not block_amount_issue(report.replace("65,985,200", "64,985,200"))


@pytest.mark.parametrize(
    "statement",
    [
        "大宗交易两笔，成交价 100 元和 200 元，合计 310 元。",
        "大宗交易两笔，100 至 110 元和 200 元，合计 300 元。",
        "大宗交易两笔，100 元和 200 元，合计 310 元左右。",
        "大宗交易2笔，100 元和 200 元，合计 310 美元。",
        "其他股票有大宗交易。两笔普通转账100元和200元合计310元。",
    ],
)
def test_non_comparable_amounts_are_not_blocked(statement):
    assert block_amount_issue(statement) == ""


@pytest.mark.parametrize(
    "content,amounts",
    [
        (
            "2026-11-05 [D94749be6] 大宗交易共两笔，金额 66,000,000 元和 49,579,100 元，合计 115,579,100 元。",
            ["64985200.00", "50593900.00"],
        ),
        ("2026-11-05 [D94749be6] 大宗交易两笔，100 元和 200 元，合计 300 元。", ["100.00", "100.00"]),
    ],
)
def test_block_amount_issue_rejects_evidence_conflicts(content, amounts):
    evidence = _evidence({"2026-11-05": amounts})
    assert block_amount_issue(content, evidence=evidence).strip()


@pytest.mark.parametrize(
    "content,evidence",
    [
        ("报告仅统计大宗交易样本，合计 115,579,100 元，不代表全市场成交。", ()),
        ("大宗交易两笔，约 65,985,200 元和 50,593,900 元，合计 115,579,100 元。", ()),
        ("大宗交易两笔，64,985,200 元和 5,059.39 万元，合计 116,579,100 元。", ()),
        ("普通交易两笔，65,985,200 元和 50,593,900 元，合计 115,579,100 元。", ()),
        (
            "2026-11-05 [D94749be6] 仅统计部分大宗样本，合计 200,000,000 元，不含其他成交。",
            _evidence({"2026-11-05": ["64985200.00", "50593900.00"]}),
        ),
    ],
)
def test_block_amount_issue_ignores_out_of_contract_wording(content, evidence):
    assert block_amount_issue(content, evidence=evidence) == ""


@pytest.mark.parametrize(
    "statement",
    [
        "大宗交易或不止两笔，已知两笔金额100元和200元，合计310元。",
        "大宗交易超过两笔，已知两笔金额100元和200元，合计310元。",
        "大宗交易不超过两笔，金额100元和200元，合计310元。",
        "大宗交易至少两笔，金额100元和200元，合计310元。",
        "大宗交易未满两笔，金额100元和200元，合计310元。",
        "大宗交易两笔以上，金额100元和200元，合计310元。",
    ],
)
def test_range_uncertain_count_is_not_blocked(statement):
    assert block_amount_issue(statement) == ""


@pytest.mark.parametrize(
    "statement",
    [
        "大宗交易两笔，金额100元和200元，合计310元，其中10元为佣金。",
        "大宗交易两笔，金额100元和200元，合计310元，含税费10元。",
        "大宗交易两笔，金额100元和200元，合计310元，另含手续费。",
        "大宗交易两笔，金额100元和200元，合计310元（另计佣金）。",
        "大宗交易两笔，金额100元和200元，合计310元，佣金10元。",
    ],
)
def test_total_with_fees_or_inclusions_is_not_blocked(statement):
    assert block_amount_issue(statement) == ""


def test_mixed_full_and_short_dates_are_not_compared_to_one_day():
    content = "2026-11-05 [D94749be6] 大宗交易两笔，11-05与11-06成交金额100元和200元，合计300元。"
    evidence = _evidence({"2026-11-05": ["100.00", "300.00"]})
    assert block_amount_issue(content, evidence=evidence) == ""


def test_same_short_date_with_full_date_is_still_checked():
    content = "2026-11-05 [D94749be6] 大宗交易两笔，11-05成交金额100元和200元，合计300元。"
    evidence = _evidence({"2026-11-05": ["100.00", "300.00"]})
    assert block_amount_issue(content, evidence=evidence).strip()


@pytest.mark.parametrize(
    "statement",
    [
        "大宗交易两笔，成交价分别为100元和200元，合计310元。",
        "大宗交易两笔，价格分别为100元和200元，合计310元。",
        "大宗交易两笔，成交价各为100元和200元，合计310元。",
        "大宗交易两笔，成交价均为100元和200元，合计310元。",
    ],
)
def test_per_unit_prices_are_not_blocked(statement):
    assert block_amount_issue(statement) == ""


@pytest.mark.parametrize(
    "content",
    [
        "大宗交易两笔，金额100元和200元，合计310元。",
        ("2026-11-05 [D94749be6] 大宗交易两笔，金额100元和200元，合计300元，后市有望涨至280元。"),
    ],
)
def test_simple_arithmetic_conflicts_still_blocked(content):
    evidence = _evidence({"2026-11-05": ["100.00", "300.00"]})
    assert block_amount_issue(content, evidence=evidence).strip()


@pytest.mark.parametrize(
    "statement",
    [
        "大宗交易两笔，金额100万元和200万元，合计310万元。",
        "大宗交易两笔，金额1.0亿元和2.0亿元，合计3.1亿元。",
    ],
)
def test_scaled_units_are_not_blocked(statement):
    assert block_amount_issue(statement) == ""


@pytest.mark.parametrize("word", ["可能", "预计", "或将"])
def test_prediction_after_arithmetic_does_not_turn_it_into_a_hypothesis(word):
    claim = "大宗交易两笔，金额100元和200元，合计310元"
    assert block_amount_issue(f"{claim}，后市{word}缩量。")
    assert not block_amount_issue(f"{word}{claim}。")
    assert not block_amount_issue(f"若{claim}，则资金回笼。")


def test_repeated_sources_keep_one_reference_and_conflicts_disable_comparison():
    text = "2026-11-05 [D94749be6] 大宗交易两笔，金额100元和200元，合计300元。"
    first = _evidence({"2026-11-05": ["100.00", "300.00"]})
    repeated = [*first, {**first[0], "report_key": "other_report", "cited": True}]
    assert block_amount_issue(text, repeated)
    assert format_block_review(repeated).count("[D94749be6]") == 1
    for rival in (["100.00", "200.00"], ["100.00", "400.00"], ["bad"]):
        ambiguous = [*repeated, *_evidence({"2026-11-05": rival})]
        assert not block_amount_issue(text, ambiguous)
        assert not format_block_review(ambiguous)
