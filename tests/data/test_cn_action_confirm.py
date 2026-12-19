"""AKShare CN 除权日缺口双明细核对纯函数测试（设计 v1 实测缺口与修订）。

覆盖东财/新浪逐日核对：公告、登记、金额不一致；同日多项冲突；非实施；
漏日；日期缺失与非法；零值与缺失补零；未来日期；送转合计；600519 双明细
经适配器换算为每股 25.6 元。本文件不使用 mock/桩，仅调用真实纯函数与适配器。
"""

from datetime import date, datetime

import pandas as pd
import pytest

from app.data.sources.base.exceptions import DataFormatError
from app.data.sources.cn.akshare.adapter import AKShareCNAdapter
from app.data.sources.cn.akshare.api.action_confirm import confirmed_action_rows

SYMBOL = "600519"
DAY = date(2026, 12, 18)
ANCHOR = date(2026, 12, 19)
NAN = float("nan")
OUTPUT_COLUMNS = [
    "symbol",
    "除权日",
    "实施方案公告日期",
    "股权登记日",
    "分红类型",
    "报告时间",
    "派息比例",
    "送股比例",
    "转增比例",
]


def _east(**overrides):
    row = {
        "方案进度": "实施分配",
        "报告期": "2026-09-30",
        "最新公告日期": date(2026, 12, 12),
        "股权登记日": date(2026, 12, 17),
        "除权除息日": DAY,
        "现金分红-现金分红比例": 256.0,
        "送转股份-送股比例": NAN,
        "送转股份-转股比例": NAN,
    }
    row.update(overrides)
    return row


def _sina(**overrides):
    row = {
        "进度": "实施",
        "公告日期": date(2026, 12, 12),
        "除权除息日": DAY,
        "股权登记日": date(2026, 12, 17),
        "派息": 256.0,
        "送股": 0.0,
        "转增": 0.0,
    }
    row.update(overrides)
    return row


def _run(
    *,
    east_rows=None,
    sina_rows=None,
    days=None,
    anchor=ANCHOR,
    symbol=SYMBOL,
):
    east = pd.DataFrame([_east()] if east_rows is None else east_rows)
    sina = pd.DataFrame([_sina()] if sina_rows is None else sina_rows)
    return confirmed_action_rows(
        symbol,
        {DAY} if days is None else days,
        east,
        sina,
        anchor=anchor,
    )


def test_600519_two_sources_confirm_and_adapter_amount_per_share():
    result = _run()
    assert list(result.columns) == OUTPUT_COLUMNS
    assert len(result) == 1
    row = result.iloc[0]
    assert row["symbol"] == SYMBOL
    assert row["除权日"] == "2026-12-18"
    assert row["实施方案公告日期"] == "2026-12-12"
    assert row["股权登记日"] == "2026-12-17"
    assert row["分红类型"] == "实施分配（东财与新浪核对）"
    assert row["报告时间"] == "2026-09-30"
    assert float(row["派息比例"]) == 256.0
    assert float(row["送股比例"]) == 0.0
    assert float(row["转增比例"]) == 0.0

    records = AKShareCNAdapter().adapt_corporate_actions(result)
    assert len(records) == 1
    record = records[0]
    assert (record.symbol, record.market, record.data_source) == (
        SYMBOL,
        "CN",
        "akshare",
    )
    assert record.action_type == "cash_dividend"
    assert record.amount == 25.6
    assert type(record.amount) is float
    assert (record.ex_date, record.announce_date, record.record_date) == (
        "2026-12-18",
        "2026-12-12",
        "2026-12-17",
    )
    assert record.pay_date is None
    component = record.components[0]
    assert component["distribution"] == "实施分配（东财与新浪核对）"
    assert component["report_period"] == "2026-09-30"


def test_multiple_days_sorted_and_date_types_supported():
    day2 = date(2026, 6, 19)
    east = pd.DataFrame(
        [
            _east(
                除权除息日=day2,
                最新公告日期=datetime(2026, 6, 12),
                股权登记日="2026-06-18",
                报告期=pd.Timestamp("2026-03-31"),
            ),
            _east(
                最新公告日期=pd.Timestamp("2026-12-12"),
                股权登记日=pd.Timestamp("2026-12-17"),
            ),
        ]
    )
    sina = pd.DataFrame(
        [
            _sina(
                除权除息日="2026-12-18",
                公告日期="2026-12-12",
                股权登记日="2026-12-17",
            ),
            _sina(
                除权除息日=pd.Timestamp(day2),
                公告日期=date(2026, 6, 12),
                股权登记日=date(2026, 6, 18),
            ),
        ]
    )
    result = confirmed_action_rows(SYMBOL, {day2, DAY}, east, sina, anchor=ANCHOR)
    assert [row["除权日"] for _, row in result.iterrows()] == [
        "2026-06-19",
        "2026-12-18",
    ]
    assert [row["报告时间"] for _, row in result.iterrows()] == [
        "2026-03-31",
        "2026-09-30",
    ]


def test_announce_date_mismatch_or_missing_rejected():
    with pytest.raises(DataFormatError, match="公告"):
        _run(sina_rows=[_sina(公告日期=date(2026, 12, 11))])
    with pytest.raises(DataFormatError, match="公告"):
        _run(sina_rows=[_sina(公告日期=pd.NaT)])


def test_record_date_mismatch_and_order_rejected():
    with pytest.raises(DataFormatError, match="登记"):
        _run(sina_rows=[_sina(股权登记日=date(2026, 12, 16))])
    later = date(2026, 12, 19)
    with pytest.raises(DataFormatError, match="登记"):
        _run(
            east_rows=[_east(股权登记日=later)],
            sina_rows=[_sina(股权登记日=later)],
        )


@pytest.mark.parametrize(
    ("east_override", "sina_override", "field"),
    [
        ({"现金分红-现金分红比例": 255.5}, {}, "派息"),
        ({"送转股份-送股比例": 1.0}, {"送股": 2.0}, "送股"),
        ({"送转股份-转股比例": 3.0}, {"转增": 4.0}, "转增"),
    ],
)
def test_amount_mismatch_rejected(east_override, sina_override, field):
    with pytest.raises(DataFormatError, match=field):
        _run(
            east_rows=[_east(**east_override)],
            sina_rows=[_sina(**sina_override)],
        )


def test_missing_amount_only_allowed_against_explicit_zero():
    with pytest.raises(DataFormatError, match="送股"):
        _run(sina_rows=[_sina(送股=5.0)])
    with pytest.raises(DataFormatError, match="送股"):
        _run(sina_rows=[_sina(送股=NAN)])
    result = _run(
        east_rows=[_east(**{"送转股份-送股比例": 0.0})],
        sina_rows=[_sina(送股=NAN)],
    )
    assert float(result.iloc[0]["送股比例"]) == 0.0


def test_same_day_multiple_rows_conflict_rejected():
    with pytest.raises(DataFormatError, match="不唯一|冲突"):
        _run(east_rows=[_east(), _east()])
    with pytest.raises(DataFormatError, match="不唯一|冲突"):
        _run(sina_rows=[_sina(), _sina(**{"派息": 100.0})])


def test_non_implemented_progress_rejected():
    with pytest.raises(DataFormatError, match="实施分配"):
        _run(east_rows=[_east(**{"方案进度": "预案"})])
    with pytest.raises(DataFormatError, match="实施分配"):
        _run(east_rows=[_east(**{"方案进度": NAN})])
    with pytest.raises(DataFormatError, match="实施"):
        _run(sina_rows=[_sina(进度="预案")])


def test_missing_day_in_either_source_rejected():
    other_day = date(2026, 12, 17)
    with pytest.raises(DataFormatError, match="漏日"):
        _run(east_rows=[_east(**{"除权除息日": other_day})])
    with pytest.raises(DataFormatError, match="漏日"):
        _run(sina_rows=[_sina(**{"除权除息日": other_day})])


def test_missing_or_invalid_dates_rejected():
    with pytest.raises(DataFormatError, match="最新公告日期"):
        _run(east_rows=[_east(**{"最新公告日期": pd.NaT})])
    with pytest.raises(DataFormatError, match="股权登记日"):
        _run(sina_rows=[_sina(股权登记日=None)])
    with pytest.raises(DataFormatError, match="漏日"):
        _run(east_rows=[_east(**{"除权除息日": None})])
    with pytest.raises(DataFormatError, match="报告期"):
        _run(east_rows=[_east(报告期=NAN)])
    with pytest.raises(DataFormatError, match="除权除息日"):
        _run(east_rows=[_east(**{"除权除息日": "2026/12/18"})])
    with pytest.raises(DataFormatError, match="除权除息日"):
        _run(east_rows=[_east(**{"除权除息日": "2026-02-30"})])


def test_zero_values_confirmed_but_adapter_emits_no_event():
    east = pd.DataFrame(
        [
            _east(
                **{
                    "现金分红-现金分红比例": 0.0,
                    "送转股份-送股比例": 0.0,
                    "送转股份-转股比例": 0.0,
                }
            )
        ]
    )
    sina = pd.DataFrame([_sina(派息=0.0, 送股=0.0, 转增=0.0)])
    result = confirmed_action_rows(SYMBOL, {DAY}, east, sina, anchor=ANCHOR)
    assert len(result) == 1
    row = result.iloc[0]
    assert (
        float(row["派息比例"]),
        float(row["送股比例"]),
        float(row["转增比例"]),
    ) == (0.0, 0.0, 0.0)
    assert AKShareCNAdapter().adapt_corporate_actions(result) == []


def test_future_ex_date_and_announce_date_rejected():
    with pytest.raises(DataFormatError, match="未来|截止"):
        _run(days={date(2026, 12, 20)})
    future_announce = date(2026, 12, 20)
    with pytest.raises(DataFormatError, match="未来|截止"):
        _run(
            east_rows=[_east(**{"最新公告日期": future_announce})],
            sina_rows=[_sina(公告日期=future_announce)],
        )


def test_stock_transfer_total_if_given_must_match():
    east_ok = _east(
        **{
            "送转股份-送股比例": 2.0,
            "送转股份-转股比例": 3.0,
            "送转股份-送转总比例": 5.0,
        }
    )
    result = _run(
        east_rows=[east_ok],
        sina_rows=[_sina(送股=2.0, 转增=3.0)],
    )
    assert len(result) == 1

    east_bad = dict(east_ok)
    east_bad["送转股份-送转总比例"] = 6.0
    with pytest.raises(DataFormatError, match="送转合计"):
        _run(east_rows=[east_bad], sina_rows=[_sina(送股=2.0, 转增=3.0)])

    sina_bad = _sina(送股=2.0, 转增=3.0, **{"送转总比例": 4.0})
    with pytest.raises(DataFormatError, match="送转合计"):
        _run(
            east_rows=[
                _east(**{"送转股份-送股比例": 2.0, "送转股份-转股比例": 3.0})
            ],
            sina_rows=[sina_bad],
        )


def test_empty_missing_days_returns_empty_with_columns():
    result = confirmed_action_rows(
        SYMBOL, set(), pd.DataFrame(), pd.DataFrame(), anchor=ANCHOR
    )
    assert result.empty
    assert list(result.columns) == OUTPUT_COLUMNS


def test_bad_symbol_missing_columns_and_non_dataframe_rejected():
    with pytest.raises(DataFormatError, match="symbol"):
        _run(symbol="60051")
    east = pd.DataFrame([_east()]).drop(columns=["现金分红-现金分红比例"])
    with pytest.raises(DataFormatError, match="缺少必要列"):
        confirmed_action_rows(
            SYMBOL, {DAY}, east, pd.DataFrame([_sina()]), anchor=ANCHOR
        )
    sina = pd.DataFrame([_sina()]).drop(columns=["派息"])
    with pytest.raises(DataFormatError, match="缺少必要列"):
        confirmed_action_rows(
            SYMBOL, {DAY}, pd.DataFrame([_east()]), sina, anchor=ANCHOR
        )
    with pytest.raises(DataFormatError, match="DataFrame"):
        confirmed_action_rows(
            SYMBOL, {DAY}, None, pd.DataFrame([_sina()]), anchor=ANCHOR
        )
