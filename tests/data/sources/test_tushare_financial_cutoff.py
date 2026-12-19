"""Tushare 财报日期口径与跨期合并的真实函数回归。"""

import math

import pandas as pd

from app.data.sources.cn.tushare.adapter import TushareCNAdapter
from app.data.sources.cn.tushare.api.financial import (
    _merge_financial_period,
    _pick_latest_statement,
    _standardize,
    calculate_ttm,
    effective_announcement,
)


def _income(end_date, revenue, f_ann_date=None, ann_date=None, ts_code="000001.SZ", **extra):
    row = {"ts_code": ts_code, "end_date": end_date, "ann_date": ann_date,
           "f_ann_date": f_ann_date, "revenue": revenue}
    row.update(extra)
    return row


def test_effective_announcement_prefers_actual_and_rejects_invalid():
    assert effective_announcement({"f_ann_date": "20260825", "ann_date": "20260820"}) == "20260825"
    assert effective_announcement({"f_ann_date": "2026-08-25"}) == "20260825"
    for missing in (None, "", float("nan"), "   "):
        assert effective_announcement({"f_ann_date": missing, "ann_date": "20260820"}) == "20260820"
    # 明确提供但无效的实际公告日不得回退到 ann_date
    for bad in ("20260230", "2026-02-30", "bad-date", "2026-13-01"):
        assert effective_announcement({"f_ann_date": bad, "ann_date": "20260820"}) is None
    assert effective_announcement({"f_ann_date": None, "ann_date": "20260230"}) is None
    assert effective_announcement({}) is None
    assert effective_announcement({"ann_date": "20260820"}) == "20260820"


def test_standardize_picks_latest_income_period_and_matching_tables():
    data = {
        # 打乱返回顺序：最新期应为 20260630
        "income_statement": [
            _income("20250630", 50, ann_date="20250810", ts_code="000001.SZ"),
            _income("20260630", 60, f_ann_date="20260825", ann_date="20260824"),
            _income("20251231", 100, ann_date="20260410"),
        ],
        "financial_indicators": [
            {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20260827",
             "roe": 12.5, "grossprofit_margin": 0.0},
            {"ts_code": "000001.SZ", "end_date": "20250630", "ann_date": "20250812",
             "roe": 9.9},
        ],
        "balance_sheet": [
            {"ts_code": "000001.SZ", "end_date": "20260331", "ann_date": "20260430",
             "total_assets": 555.0},
        ],
    }
    out = _standardize(data, "000001.SZ")
    assert out["report_period"] == "20260630"
    assert out["ann_date"] == "20260827"
    assert out["revenue"] == 60.0
    assert math.isclose(out["revenue_ttm"], 110.0)
    assert out["roe"] == 12.5
    assert out["gross_margin"] == 0.0
    assert out["total_assets"] is None
    assert out["report_type"] == "quarterly"


def test_standardize_same_period_and_missing_dates():
    base = {
        "income_statement": [
            _income("20250630", 50, ann_date="20250810"),
            _income("20251231", 100, ann_date="20260410"),
            _income("20260630", 60, f_ann_date="20260825", ann_date="20260824"),
        ],
        "financial_indicators": [
            {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20260827", "roe": 12.5},
        ],
    }
    # 参与合并的同期表无法证明日期有效 -> 合并公告日留空
    with_balance = {**base, "balance_sheet": [
        {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": None,
         "f_ann_date": None, "total_assets": 800.0},
    ]}
    out = _standardize(with_balance, "000001.SZ")
    assert out["total_assets"] == 800.0 and out["ann_date"] is None
    assert out["report_period"] == "20260630"

    bad_indicator = {**base, "financial_indicators": [
        {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20260230", "roe": 12.5},
    ]}
    assert _standardize(bad_indicator, "000001.SZ")["ann_date"] is None

    no_dates = {"income_statement": [_income("20260630", 60)], "financial_indicators": []}
    out = _standardize(no_dates, "000001.SZ")
    # 不得用报告期冒充公告日
    assert out["ann_date"] is None and out["report_period"] == "20260630"
    assert out["roe"] is None


def test_standardize_isolates_other_stocks():
    data = {
        "income_statement": [
            _income("20250630", 50, ann_date="20250810"),
            _income("20251231", 100, ann_date="20260410"),
            _income("20260630", 60, f_ann_date="20260825", ann_date="20260824"),
            _income("20250630", 999, ann_date="20250811", ts_code="600519.SH"),
            _income("20251231", 999, ann_date="20260411", ts_code="600519.SH"),
            _income("20260630", 999, f_ann_date="20260901", ts_code="600519.SH"),
        ],
        "financial_indicators": [
            {"ts_code": "600519.SH", "end_date": "20260630", "ann_date": "20260901", "roe": 99.0},
        ],
    }
    out = _standardize(data, "000001.SZ")
    assert out["revenue"] == 60.0
    assert math.isclose(out["revenue_ttm"], 110.0)
    assert out["ann_date"] == "20260825"
    assert out["roe"] is None


def test_calculate_ttm_exact_three_periods_and_isolation():
    rows = [
        _income("20260630", 60, f_ann_date="20260825"),
        _income("20251231", 100, ann_date="20260410"),
        # 其他股票的同报告期干扰项排在目标股票之前
        _income("20260630", 999, f_ann_date="20260901", ts_code="600519.SH"),
        _income("20250630", 999, ann_date="20250811", ts_code="600519.SH"),
        _income("20250630", 50, ann_date="20250810"),
        # 新旧期干扰项
        _income("20241231", 40, ann_date="20250410"),
        _income("20260331", 20, ann_date="20260430"),
    ]
    assert math.isclose(calculate_ttm(rows, "revenue"), 110.0)
    rows.append(_income("20260930", 999, ann_date="20261030", ts_code="600519.SH"))
    assert calculate_ttm(rows, "revenue") == 110
    annual = [_income("20251231", 100, ann_date="20260410")]
    assert math.isclose(calculate_ttm(annual, "revenue"), 100.0)
    missing_same = [_income("20251231", 100, ann_date="20260410"),
                    _income("20260630", 60, f_ann_date="20260825")]
    assert calculate_ttm(missing_same, "revenue") is None
    missing_annual = [_income("20250630", 50, ann_date="20250810"),
                      _income("20260630", 60, f_ann_date="20260825")]
    assert calculate_ttm(missing_annual, "revenue") is None


def test_pick_latest_statement_same_period_order_independent():
    rows = [
        {"ts_code": "000001.SZ", "end_date": "20260630", "report_type": "1",
         "update_flag": "0", "ann_date": "20260820", "roe": 1.0},
        {"ts_code": "000001.SZ", "end_date": "20260630", "report_type": "1",
         "update_flag": "1", "ann_date": "20260828", "roe": 3.0},
        {"ts_code": "000001.SZ", "end_date": "20260630", "report_type": "5",
         "update_flag": "1", "ann_date": "20260901", "roe": 2.0},
        {"ts_code": "000001.SZ", "end_date": "20260331", "report_type": "1",
         "update_flag": "0", "ann_date": "20260428", "roe": 9.0},
    ]
    for ordered in (rows, list(reversed(rows))):
        out = _pick_latest_statement(pd.DataFrame(ordered), subset=("ts_code", "end_date"))
        assert len(out) == 2
        latest = out[out["end_date"] == "20260630"].iloc[0]
        assert latest["roe"] == 3.0


def test_merge_financial_period_real_dataframe():
    ind = pd.DataFrame([
        {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20260820",
         "update_flag": "0", "report_type": "1", "roe": 10.0},
        {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20260827",
         "update_flag": "1", "report_type": "1", "roe": 12.5},
        {"ts_code": "000001.SZ", "end_date": "20260331", "ann_date": "20260428",
         "update_flag": "0", "report_type": "1", "roe": 8.0},
        {"ts_code": "600519.SH", "end_date": "20260630", "ann_date": "20260901",
         "update_flag": "0", "report_type": "1", "roe": 30.0},
        {"ts_code": "000002.SZ", "end_date": "20260630", "ann_date": "20260827",
         "update_flag": "0", "report_type": "1", "roe": 5.0},
    ])
    inc = pd.DataFrame([
        {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20260820",
         "f_ann_date": "20260825", "update_flag": "0", "report_type": "1",
         "total_revenue": 60.0, "n_income_attr_p": 6.0},
        {"ts_code": "000001.SZ", "end_date": "20260331", "ann_date": "20260420",
         "f_ann_date": "20260420", "update_flag": "0", "report_type": "1",
         "total_revenue": 20.0, "n_income_attr_p": 2.0},
        {"ts_code": "000002.SZ", "end_date": "20260630", "ann_date": "20260826",
         "f_ann_date": "20260230", "update_flag": "0", "report_type": "1",
         "total_revenue": 50.0, "n_income_attr_p": 5.0},
    ])
    out = _merge_financial_period(ind, inc, "20260630")
    assert set(out["ts_code"]) == {"000001.SZ", "600519.SH", "000002.SZ"}
    assert not (out["end_date"] != "20260630").any()
    by_code = {r["ts_code"]: r for r in out.to_dict("records")}
    merged = by_code["000001.SZ"]
    assert merged["roe"] == 12.5 and merged["total_revenue"] == 60.0
    # 指标 20260827 与利润表实际公告 20260825 取最晚
    assert effective_announcement(merged) == "20260827"
    # 仅有指标的行保留自身日期，且不并入他股利润表
    assert effective_announcement(by_code["600519.SH"]) == "20260901"
    assert math.isnan(by_code["600519.SH"]["total_revenue"])
    # 利润表日期明确非法时不允许合并行历史可见
    assert effective_announcement(by_code["000002.SZ"]) is None


def test_adapter_actual_dates_formats_invalid_and_zero_margin():
    adapter = TushareCNAdapter()
    rows = [
        {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20260827",
         "grossprofit_margin": 0.0, "gross_margin": 50.0},
        {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "2026-08-20",
         "f_ann_date": "20260825", "gross_margin": 25.0},
        {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20260820",
         "f_ann_date": "2026-02-30"},
        {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20260230"},
        {"ts_code": "000001.SZ", "end_date": "20260630"},
    ]
    out = adapter.adapt_financial_data(rows)
    assert [r.announce_date for r in out] == ["2026-08-27", "2026-08-25", None, None, None]
    assert [r.report_period for r in out] == ["2026-06-30"] * 5
    assert out[0].gross_margin == 0.0
    assert out[1].gross_margin == 25.0


def test_restatement_delays_only_used_trailing_values():
    """已更正的去年同期参与计算时，历史可见日应同步后移。"""
    rows = [
        _income("20260630", 60, ann_date="20260820"),
        _income("20251231", 100, ann_date="20260410"),
        _income("20250630", 50, ann_date="20250810", f_ann_date="20260902"),
    ]
    combined = _standardize({"income_statement": rows}, "000001.SZ")
    assert combined["ann_date"] == "20260902"
    assert combined["revenue_ttm"] == 110
    # 删去上一年报输入后不再形成 TTM，去年的更正不参加本期可见日计算。
    incomplete = _standardize({"income_statement": rows[::2]}, "000001.SZ")
    assert incomplete["revenue_ttm"] is None
    assert incomplete["ann_date"] == "20260820"


def test_period_selection_is_local_to_each_stock_and_excludes_missing_codes():
    rows = pd.DataFrame([
        _income("20260630", 60, ann_date="20260820", report_type=1.0),
        _income("20260630", 77, ann_date="20260821", report_type="5"),
        _income("20260630", 92, ann_date="20260902", report_type="1", ts_code="600519.SH"),
        _income("20260630", 12, ann_date="20260903", report_type="5", ts_code="600520.SH"),
        _income("20260630", 13, ann_date="20260904", report_type="1", ts_code=None),
    ])
    merged = _merge_financial_period(rows, None, "20260630")
    assert dict(zip(merged["ts_code"], merged["revenue"])) == {
        "000001.SZ": 60, "600519.SH": 92, "600520.SH": 12,
    }
    assert effective_announcement({"f_ann_date": "2026-08-20非法", "ann_date": "20260818"}) is None


def test_actual_date_breaks_revision_ties_and_revenue_is_consistent():
    """最新更正与营业收入优先规则在单股和批量路径保持一致。"""
    rows = [
        _income("20260630", 0, f_ann_date="20260901", ann_date="20260820", total_revenue=120),
        _income("20260630", 90, f_ann_date="20260825", ann_date="20260825", total_revenue=115),
    ]
    ind = {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20260820", "roe": 5}
    single = _standardize({"income_statement": rows, "financial_indicators": [ind]}, "000001.SZ")
    merged = _merge_financial_period(pd.DataFrame([ind]), pd.DataFrame(rows), "20260630")
    adapter = TushareCNAdapter()
    for result in (adapter.adapt_financial_data([single]), adapter.adapt_financial_data(merged)):
        assert result[0].announce_date == "2026-09-01"
        assert result[0].revenue == 0
    legacy = _income("20260630", None, ann_date="20260830", total_revenue=120)
    assert _standardize({"income_statement": [legacy]}, "000001.SZ")["revenue"] == 120
