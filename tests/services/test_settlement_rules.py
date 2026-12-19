"""结算规则纯函数测试：板块推断、涨跌停幅差、一字板判定、昨收推算、信号/置信度归一、Wilson 区间。"""

import pytest

from app.services.settlement_service import (
    board_limit_pct,
    fill_missing_pre_close,
    infer_board,
    is_limit_unfillable,
    normalize_signal,
    to_confidence,
    wilson_ci,
)


class TestInferBoard:
    @pytest.mark.parametrize(
        ("symbol", "expected"),
        [
            ("600519", "主板"),
            ("000001", "主板"),
            ("300750", "创业板"),
            ("301050", "创业板"),
            ("688981", "科创板"),
            ("830799", "北交所"),
            ("920001", "北交所"),
            ("430047", "北交所"),
            ("999990", "主板"),
        ],
    )
    def test_infer_board(self, symbol, expected):
        assert infer_board(symbol) == expected


class TestBoardLimitPct:
    def test_main_board_10(self):
        assert board_limit_pct("主板", False) == 10.0

    def test_st_main_board_5(self):
        assert board_limit_pct("主板", True) == 5.0

    def test_chinext_st_keeps_20(self):
        assert board_limit_pct("创业板", True) == 20.0

    def test_star_20(self):
        assert board_limit_pct("科创板", False) == 20.0

    def test_bse_30(self):
        assert board_limit_pct("北交所", False) == 30.0

    def test_unknown_no_limit(self):
        assert board_limit_pct(None, False) is None
        assert board_limit_pct("港股主板", False) is None


class TestLimitUnfillable:
    def test_buy_limit_up_one_word(self):
        # 主板 10%：昨收 10 → 涨停 11.0，一字开盘且全天无波动
        assert is_limit_unfillable(11.0, 11.0, 11.0, 10.0, "Buy", 10.0) is True

    def test_buy_limit_up_with_intraday_range(self):
        # 开盘即涨停但盘中有波动（非一字）→ 可成交
        assert is_limit_unfillable(11.0, 11.5, 10.8, 10.0, "Buy", 10.0) is False

    def test_buy_rounding_to_two_decimals(self):
        # 昨收 9.87 → 涨停 round(10.857)=10.86
        assert is_limit_unfillable(10.86, 10.86, 10.86, 9.87, "Buy", 10.0) is True
        assert is_limit_unfillable(10.85, 10.85, 10.85, 9.87, "Buy", 10.0) is False

    def test_buy_limit_down_not_blocking_buy(self):
        # Buy 信号遇一字跌停：开盘价远离涨停价 → 可成交
        assert is_limit_unfillable(9.0, 9.0, 9.0, 10.0, "Buy", 10.0) is False

    def test_sell_limit_down_one_word(self):
        assert is_limit_unfillable(9.0, 9.0, 9.0, 10.0, "Sell", 10.0) is True

    def test_sell_limit_up_not_blocking_sell(self):
        assert is_limit_unfillable(11.0, 11.0, 11.0, 10.0, "Sell", 10.0) is False

    def test_bse_30_percent(self):
        assert is_limit_unfillable(13.0, 13.0, 13.0, 10.0, "Buy", 30.0) is True
        assert is_limit_unfillable(12.99, 12.99, 12.99, 10.0, "Buy", 30.0) is False

    def test_missing_fields_not_unfillable(self):
        assert is_limit_unfillable(None, 11.0, 11.0, 10.0, "Buy", 10.0) is False
        assert is_limit_unfillable(11.0, 11.0, 11.0, None, "Buy", 10.0) is False

    def test_hold_never_unfillable(self):
        assert is_limit_unfillable(11.0, 11.0, 11.0, 10.0, "Hold", 10.0) is False


class TestFillMissingPreClose:
    def test_derives_from_previous_close_and_keeps_existing(self):
        rows = [
            {"trade_date": "2026-11-02", "close": 10.0, "pre_close": 9.9, "adj_factor": 1.0},
            {"trade_date": "2026-11-03", "close": 10.5, "pre_close": None, "adj_factor": 1.0},
        ]

        out = fill_missing_pre_close(rows)

        assert out[0]["pre_close"] == 9.9, "已有昨收的行原样返回"
        assert out[1]["pre_close"] == 10.0
        assert rows[1]["pre_close"] is None, "不改入参"

    def test_keeps_gap_on_ex_div_date(self):
        # 除权日：因子由 1.0 跳到 1.25，昨收是除权参考价 8.0 而不是前一日收盘 10.0
        rows = [
            {"trade_date": "2026-11-02", "close": 10.0, "pre_close": None, "adj_factor": 1.0},
            {"trade_date": "2026-11-03", "close": 8.2, "pre_close": None, "adj_factor": 1.25},
        ]

        out = fill_missing_pre_close(rows)

        assert out[0]["pre_close"] is None, "序列首行没有前一根"
        assert out[1]["pre_close"] == 8.0

    def test_rounds_to_price_tick(self):
        rows = [
            {"trade_date": "2026-11-02", "close": 10.0, "pre_close": None, "adj_factor": 1.0},
            {"trade_date": "2026-11-03", "close": 3.4, "pre_close": None, "adj_factor": 3.0},
        ]

        out = fill_missing_pre_close(rows)

        assert out[1]["pre_close"] == 3.33

    def test_derived_pre_close_feeds_limit_board_check(self):
        # 推算出昨收 10.0 → 主板涨停价 11.0，一字板判为买不进；昨收为空时这项判定是跳过的
        rows = [
            {"trade_date": "2026-11-02", "close": 10.0, "pre_close": 9.9, "adj_factor": 1.0},
            {
                "trade_date": "2026-11-03", "open": 11.0, "high": 11.0, "low": 11.0,
                "close": 11.0, "pre_close": None, "adj_factor": 1.0,
            },
        ]

        bar = fill_missing_pre_close(rows)[1]

        assert is_limit_unfillable(bar["open"], bar["high"], bar["low"], bar["pre_close"], "Buy", 10.0)


class TestNormalizeSignal:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("Buy", "Buy"),
            ("buy", "Buy"),
            ("BUY ", "Buy"),
            ("买入", "Buy"),
            ("看多", "Buy"),
            ("Sell", "Sell"),
            ("卖出", "Sell"),
            ("Hold", "Hold"),
            ("持有", "Hold"),
            ("观望", "Hold"),
            ("中性", "Hold"),
        ],
    )
    def test_known_signals(self, raw, expected):
        assert normalize_signal(raw) == expected

    @pytest.mark.parametrize("raw", ["减持", "", None, 123, ""])
    def test_unknown_signals_return_none(self, raw):
        assert normalize_signal(raw) is None


class TestToConfidence:
    def test_units_are_explicit_at_the_shared_boundary(self):
        assert to_confidence(1) == 100.0  # 旧单参调用
        assert to_confidence(1, unit="ratio") == 100.0
        assert to_confidence(1, unit="percent") == 1.0
        assert to_confidence("0.82", unit="percent") == 0.82
        assert to_confidence(0, unit="ratio") == 0.0
        assert to_confidence(0, unit="percent") == 0.0
        assert to_confidence(74, unit="ratio") == 74.0  # 旧交易员已写入百分值

    @pytest.mark.parametrize("value", [True, False, "NaN", float("inf"), float("-inf"), 10**400])
    def test_invalid_scores_are_missing(self, value):
        assert to_confidence(value) is None
        assert to_confidence(value, unit="percent") is None
        assert to_confidence(value, unit="ratio") is None

    def test_fraction_scaled_to_100(self):
        assert to_confidence(0.85) == 85.0

    def test_absolute_0_100_kept(self):
        assert to_confidence(65) == 65.0
        assert to_confidence("72") == 72.0

    def test_zero(self):
        assert to_confidence(0) == 0.0

    def test_clamped(self):
        assert to_confidence(150) == 100.0
        assert to_confidence(-5) == 0.0

    def test_invalid(self):
        assert to_confidence(None) is None
        assert to_confidence("abc") is None


class TestWilsonCi:
    def test_empty_returns_none(self):
        assert wilson_ci(0, 0) is None

    def test_contains_point_estimate(self):
        ci = wilson_ci(8, 10)
        assert ci is not None
        assert ci["low"] <= 0.8 <= ci["high"]
        assert 0.0 <= ci["low"] <= ci["high"] <= 1.0

    def test_zero_hits(self):
        ci = wilson_ci(0, 10)
        assert ci["low"] == 0.0
        assert ci["high"] <= 0.3   # 0/10 的 Wilson 上界约 0.28（rule of three ≈ 0.3）
