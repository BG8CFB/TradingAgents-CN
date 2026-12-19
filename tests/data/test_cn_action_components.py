"""A 股公司行动分项聚合纯函数测试（设计 v1 冻结契约）。

单位为已完成换算的每股口径：现金分红为每股税前人民币元，送股与转增为每股新增股数。
"""

from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from app.data.schema.domains.corporate_actions import CorporateActionsSchema
from app.data.sources.base.exceptions import DataFormatError
from app.data.sources.cn.corporate_actions import ActionComponent, combine_cn_actions

SOURCE = "akshare"
SYMBOL = "300750"
EX_DATE = "2024-04-30"


def _component(
    *,
    symbol=SYMBOL,
    ex_date=EX_DATE,
    action_type="cash_dividend",
    announce_date="2024-04-23",
    per_share=Decimal("2.011"),
    report_period="2023-12-31",
    distribution="年度分红",
    record_date=None,
    pay_date=None,
):
    return ActionComponent(
        symbol=symbol,
        ex_date=ex_date,
        action_type=action_type,
        announce_date=announce_date,
        per_share=per_share,
        report_period=report_period,
        distribution=distribution,
        record_date=record_date,
        pay_date=pay_date,
    )


def _combine(*components, data_source=SOURCE):
    return combine_cn_actions(components, data_source=data_source)


def test_action_component_is_frozen():
    item = _component()
    with pytest.raises(FrozenInstanceError):
        item.per_share = Decimal("1")


def test_300750_2023_annual_and_special_summed():
    annual = _component(per_share=Decimal("2.011"), distribution="年度分红")
    special = _component(per_share=Decimal("3.017"), distribution="特别分红")
    records = _combine(special, annual)
    assert len(records) == 1
    record = records[0]
    assert (record.symbol, record.market, record.data_source) == (SYMBOL, "CN", SOURCE)
    assert (record.ex_date, record.action_type, record.currency) == (
        EX_DATE,
        "cash_dividend",
        "CNY",
    )
    assert record.amount == 5.028
    assert isinstance(record.amount, float)
    assert record.ratio_from is None and record.ratio_to is None
    assert record.announce_date == "2024-04-23"
    by_dist = {c["distribution"]: c for c in record.components}
    assert by_dist["年度分红"]["per_share"] == 2.011
    assert by_dist["特别分红"]["per_share"] == 3.017
    assert all(type(c["per_share"]) is float for c in record.components)
    keys = [(c["report_period"], c["distribution"]) for c in record.components]
    assert keys == sorted(keys)


def test_300750_2025_amounts_with_duplicates_deduped():
    annual = _component(
        ex_date="2025-05-06",
        per_share=Decimal("2.178"),
        distribution="年度分红",
        report_period="2024-12-31",
    )
    special = _component(
        ex_date="2025-05-06",
        per_share=Decimal("4.779"),
        distribution="特别分红",
        report_period="2024-12-31",
    )
    records = _combine(annual, special, annual, special, annual)
    assert len(records) == 1
    assert records[0].amount == 6.957
    assert len(records[0].components) == 2


def test_sum_is_exact_before_float_conversion():
    records = _combine(
        _component(per_share=Decimal("0.1"), distribution="annual"),
        _component(per_share=Decimal("0.2"), distribution="special"),
    )
    assert records[0].amount == 0.3
    assert records[0].amount != 0.30000000000000004


def test_same_day_multiple_types_produce_separate_records():
    records = _combine(
        _component(
            action_type="cash_dividend",
            per_share=Decimal("0.5"),
            distribution="cash",
        ),
        _component(
            action_type="bonus_issue",
            per_share=Decimal("0.3"),
            distribution="bonus",
        ),
        _component(
            action_type="capital_transfer",
            per_share=Decimal("0.4"),
            distribution="transfer",
        ),
    )
    assert [r.action_type for r in records] == [
        "bonus_issue",
        "capital_transfer",
        "cash_dividend",
    ]
    bonus, transfer, cash = records
    assert (bonus.ratio_from, bonus.ratio_to) == (1.0, 1.3)
    assert bonus.amount is None and bonus.currency is None
    assert (transfer.ratio_from, transfer.ratio_to) == (1.0, 1.4)
    assert transfer.amount is None and transfer.currency is None
    assert cash.amount == 0.5 and cash.currency == "CNY"
    assert cash.ratio_from is None and cash.ratio_to is None


def test_bonus_and_transfer_components_sum_per_type():
    records = _combine(
        _component(
            action_type="bonus_issue",
            per_share=Decimal("0.2"),
            distribution="annual",
        ),
        _component(
            action_type="bonus_issue",
            per_share=Decimal("0.1"),
            distribution="special",
        ),
        _component(
            action_type="capital_transfer",
            per_share=Decimal("0.25"),
            distribution="annual",
        ),
    )
    by_type = {r.action_type: r for r in records}
    assert by_type["bonus_issue"].ratio_to == 1.3
    assert by_type["capital_transfer"].ratio_to == 1.25


def test_different_report_period_same_distribution_are_distinct_components():
    records = _combine(
        _component(report_period="2023-12-31", per_share=Decimal("0.1")),
        _component(report_period="2024-06-30", per_share=Decimal("0.2")),
    )
    assert records[0].amount == 0.3
    assert len(records[0].components) == 2


def test_duplicate_and_reversed_input_is_idempotent():
    items = [
        _component(per_share=Decimal("0.1"), distribution="a"),
        _component(per_share=Decimal("0.2"), distribution="b"),
        _component(per_share=Decimal("0.1"), distribution="a"),
    ]
    first = _combine(*items)
    second = _combine(*reversed(items))
    assert [
        (r.action_type, r.amount, r.components) for r in first
    ] == [(r.action_type, r.amount, r.components) for r in second]
    assert first[0].amount == 0.3
    assert len(first[0].components) == 2


def test_multiple_symbols_and_dates_sorted_without_mixing():
    records = _combine(
        _component(symbol="600000", ex_date="2024-05-06", per_share=Decimal("0.1")),
        _component(symbol="000001", ex_date="2024-06-06", per_share=Decimal("0.2")),
        _component(symbol="000001", ex_date="2024-05-06", per_share=Decimal("0.3")),
        _component(
            symbol="600000",
            ex_date="2024-05-06",
            action_type="bonus_issue",
            per_share=Decimal("0.1"),
        ),
    )
    assert [(r.symbol, r.ex_date, r.action_type) for r in records] == [
        ("000001", "2024-05-06", "cash_dividend"),
        ("000001", "2024-06-06", "cash_dividend"),
        ("600000", "2024-05-06", "bonus_issue"),
        ("600000", "2024-05-06", "cash_dividend"),
    ]
    assert [r.amount for r in records] == [0.3, 0.2, None, 0.1]


def test_data_source_recorded_on_output():
    records = _combine(_component(), data_source="tushare")
    assert records[0].data_source == "tushare"


def test_empty_input_returns_empty_list():
    assert combine_cn_actions([], data_source=SOURCE) == []


def test_non_action_component_rejected():
    with pytest.raises(DataFormatError):
        combine_cn_actions(["not-a-component"], data_source=SOURCE)


@pytest.mark.parametrize("data_source", ["", "   "])
def test_empty_data_source_rejected(data_source):
    with pytest.raises(DataFormatError):
        combine_cn_actions([_component()], data_source=data_source)


def test_same_identity_different_amount_raises():
    with pytest.raises(DataFormatError) as excinfo:
        _combine(
            _component(per_share=Decimal("2.011")),
            _component(per_share=Decimal("2.012")),
        )
    assert excinfo.value.domain == "corporate_actions"
    assert excinfo.value.source == SOURCE


def test_same_identity_different_announce_date_raises():
    with pytest.raises(DataFormatError, match="公告日"):
        _combine(
            _component(announce_date="2024-04-23"),
            _component(announce_date="2024-04-24"),
        )


@pytest.mark.parametrize(
    ("field", "values"),
    [
        ("record_date", ("2024-04-29", "2024-04-28")),
        ("pay_date", ("2024-05-06", "2024-05-07")),
    ],
)
def test_group_date_conflict_rejected(field, values):
    first = _component(**{field: values[0]})
    second = _component(
        report_period="2024-06-30",
        distribution="special",
        **{field: values[1]},
    )
    with pytest.raises(DataFormatError, match=field):
        _combine(first, second)


def test_duplicate_identity_merges_missing_dates_and_resolves_group_dates():
    with_dates = _component(record_date="2024-04-29", pay_date="2024-05-06")
    without = _component()
    records = _combine(
        without,
        with_dates,
        _component(
            per_share=Decimal("3.017"),
            distribution="特别分红",
            announce_date="2024-04-24",
        ),
    )
    record = records[0]
    assert record.record_date == "2024-04-29"
    assert record.pay_date == "2024-05-06"
    assert record.announce_date == "2024-04-24"
    annual = next(c for c in record.components if c["distribution"] == "年度分红")
    assert annual["record_date"] == "2024-04-29"
    assert annual["pay_date"] == "2024-05-06"
    special = next(c for c in record.components if c["distribution"] == "特别分红")
    assert "record_date" not in special and "pay_date" not in special


def test_record_after_ex_date_rejected():
    with pytest.raises(DataFormatError, match="登记日"):
        _combine(_component(record_date="2024-05-01"))


def test_pay_before_ex_date_rejected():
    with pytest.raises(DataFormatError, match="到账日"):
        _combine(_component(pay_date="2024-04-29"))


@pytest.mark.parametrize(
    "bad",
    ["2024/04/30", "2024-13-01", "20240430", "2024-02-30", ""],
)
def test_invalid_dates_rejected(bad):
    for field in ("ex_date", "announce_date", "record_date", "pay_date"):
        with pytest.raises(DataFormatError):
            _combine(_component(**{field: bad}))


@pytest.mark.parametrize(
    "bad",
    [
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        Decimal("-0.01"),
        -1,
        float("nan"),
        float("inf"),
        "abc",
        True,
    ],
)
def test_invalid_per_share_rejected(bad):
    with pytest.raises(DataFormatError):
        _combine(_component(per_share=bad))


def test_huge_per_share_rejected():
    with pytest.raises(DataFormatError, match="上限"):
        _combine(_component(per_share=Decimal("1000000.01")))


def test_huge_aggregate_rejected():
    with pytest.raises(DataFormatError, match="上限"):
        _combine(
            _component(per_share=Decimal("600000"), distribution="a"),
            _component(per_share=Decimal("600000"), distribution="b"),
        )


def test_zero_per_share_does_not_create_event():
    assert _combine(_component(per_share=Decimal("0"))) == []
    assert _combine(
        _component(per_share=Decimal("0"), distribution="年度分红"),
        _component(per_share=Decimal("0.0"), distribution="特别分红"),
    ) == []


def test_zero_component_ignored_alongside_positive():
    records = _combine(
        _component(per_share=Decimal("0"), distribution="zero"),
        _component(per_share=Decimal("0.5"), distribution="cash"),
    )
    assert len(records) == 1
    assert records[0].amount == 0.5
    assert [c["distribution"] for c in records[0].components] == ["cash"]


@pytest.mark.parametrize("action_type", ["stock_split", "rights_issue", "配股", ""])
def test_unknown_or_empty_action_type_rejected(action_type):
    with pytest.raises(DataFormatError):
        _combine(_component(action_type=action_type))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"symbol": ""},
        {"symbol": "30075"},
        {"symbol": "300750.SZ"},
        {"symbol": "abcdef"},
        {"report_period": " "},
        {"distribution": ""},
    ],
)
def test_invalid_text_fields_rejected(kwargs):
    with pytest.raises(DataFormatError):
        _combine(_component(**kwargs))


def test_hk_us_records_remain_compatible_without_components():
    hk = CorporateActionsSchema(
        symbol="00700",
        market="HK",
        data_source="akshare_hk",
        ex_date="2024-05-15",
        action_type="cash_dividend",
        amount=1.5,
        currency="HKD",
    )
    us = CorporateActionsSchema(
        symbol="AAPL",
        market="US",
        data_source="yfinance",
        ex_date="2024-02-09",
        action_type="stock_split",
        ratio_from=1.0,
        ratio_to=4.0,
    )
    assert hk.components is None and us.components is None
    hk_doc = hk.to_db_doc()
    assert "components" not in hk_doc
    assert hk_doc["amount"] == 1.5
    assert us.to_db_doc()["action_type"] == "stock_split"


def test_combined_record_db_doc_keeps_float_components():
    records = _combine(
        _component(
            per_share=Decimal("2.011"),
            distribution="年度分红",
            record_date="2024-04-29",
            pay_date="2024-05-06",
        ),
        _component(per_share=Decimal("3.017"), distribution="特别分红"),
    )
    doc = records[0].to_db_doc()
    assert doc["amount"] == 5.028
    assert doc["currency"] == "CNY"
    assert doc["market"] == "CN"
    assert doc["record_date"] == "2024-04-29"
    assert doc["pay_date"] == "2024-05-06"
    components = doc["components"]
    assert {(c["distribution"], c["per_share"]) for c in components} == {
        ("年度分红", 2.011),
        ("特别分红", 3.017),
    }
    assert all(type(c["per_share"]) is float for c in components)
    keys = [(c["report_period"], c["distribution"]) for c in components]
    assert keys == sorted(keys)
    annual = next(c for c in components if c["distribution"] == "年度分红")
    assert annual["record_date"] == "2024-04-29"
    assert annual["pay_date"] == "2024-05-06"


def test_special_and_reform_distributions_allow_missing_report_period():
    records = _combine(
        _component(
            symbol="600519",
            ex_date="2022-12-27",
            announce_date="2022-12-21",
            record_date="2022-12-26",
            per_share=Decimal("21.91"),
            report_period=None,
            distribution="特别分红",
        ),
        _component(
            symbol="600519",
            ex_date="2023-12-20",
            announce_date="2023-12-14",
            record_date="2023-12-19",
            per_share=Decimal("19.106"),
            report_period=None,
            distribution="特别分红",
        ),
        _component(
            symbol="600519",
            ex_date="2006-05-19",
            action_type="capital_transfer",
            announce_date="2006-05-17",
            record_date="2006-05-18",
            per_share=Decimal("1"),
            report_period=None,
            distribution="股改分红",
        ),
    )
    assert [(r.ex_date, r.action_type, r.amount, r.ratio_to) for r in records] == [
        ("2006-05-19", "capital_transfer", None, 2.0),
        ("2022-12-27", "cash_dividend", 21.91, None),
        ("2023-12-20", "cash_dividend", 19.106, None),
    ]
    for record in records:
        assert len(record.components) == 1
        component = record.components[0]
        assert component["report_period"] is None
        assert component["distribution"] in {"特别分红", "股改分红"}


@pytest.mark.parametrize("distribution", ["年度分红", "中期分红"])
def test_regular_distribution_still_requires_report_period(distribution):
    with pytest.raises(DataFormatError, match="report_period"):
        _combine(_component(report_period=None, distribution=distribution))


@pytest.mark.parametrize(
    "action_type", ["cash_dividend", "bonus_issue", "capital_transfer"]
)
def test_decimal_underflow_rejected_instead_of_zero(action_type):
    with pytest.raises(DataFormatError, match="下溢"):
        _combine(
            _component(action_type=action_type, per_share=Decimal("1e-400"))
        )


@pytest.mark.parametrize("action_type", ["bonus_issue", "capital_transfer"])
def test_tiny_bonus_does_not_round_ratio_to_one(action_type):
    with pytest.raises(DataFormatError, match="ratio_to"):
        _combine(
            _component(action_type=action_type, per_share=Decimal("1e-20"))
        )


def test_undated_special_conflicting_amount_rejected_in_both_orders():
    event = dict(
        symbol="600519",
        ex_date="2023-12-20",
        announce_date="2023-12-14",
        report_period=None,
        distribution="特别分红",
    )
    actual = _component(**event, per_share=Decimal("19.106"))
    conflicting = _component(**event, per_share=Decimal("2.011"))
    for pair in ((actual, conflicting), (conflicting, actual)):
        with pytest.raises(DataFormatError, match="分项金额冲突"):
            _combine(*pair)


def test_input_order_does_not_change_sorted_output():
    special = dict(
        symbol="600519",
        ex_date="2023-12-20",
        announce_date="2023-12-14",
        per_share=Decimal("19.106"),
        report_period=None,
        distribution="特别分红",
    )
    items = [
        _component(**special, record_date="2023-12-19"),
        _component(per_share=Decimal("3.017"), distribution="特别分红"),
        _component(**special),
        _component(),
    ]
    first = _combine(*items)
    second = _combine(*reversed(items))
    assert first == second
    assert [(r.symbol, r.ex_date, r.amount) for r in first] == [
        ("300750", "2024-04-30", 5.028),
        ("600519", "2023-12-20", 19.106),
    ]
    assert [(c["report_period"], c["distribution"]) for c in first[0].components] == [
        ("2023-12-31", "年度分红"),
        ("2023-12-31", "特别分红"),
    ]
    assert len(first[1].components) == 1
    assert first[1].components[0]["report_period"] is None
    assert first[1].record_date == "2023-12-19"
