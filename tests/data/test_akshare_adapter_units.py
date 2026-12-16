"""AKShare CN Adapter 口径测试 — 0 值保真、单位换算、唯一键校验、财务公告日。

单位口径依据 2026-12-17 实测（akshare 1.20.78）：
- 东财 stock_zh_a_hist_em / stock_zh_a_spot_em / stock_zh_a_hist_min_em：
  成交量单位手（×100 → 股），成交额单位元。
- 新浪 stock_zh_a_hist_sina / stock_zh_a_spot_sina / stock_zh_a_hist_min_sina：
  volume 单位股、amount 单位元，不换算。
- 腾讯 qt.gtimg.cn 批量快照：volume 单位手（×100）、amount 单位万元（×10000）。
- 东财大宗交易 stock_dzjy_mrmx：成交量单位股、成交额单位元。
"""

import logging

import pandas as pd

from app.data.sources.cn.akshare.adapter import AKShareCNAdapter
from app.data.sources.cn.akshare.api.financial import (
    _YJBB_KEY_COLS,
    _build_financial_row,
    _rename_key_cols,
)

ADAPTER_LOGGER = "app.data.sources.cn.akshare.adapter"


def _adapter() -> AKShareCNAdapter:
    return AKShareCNAdapter()


def _messages(caplog) -> list:
    return [rec.getMessage() for rec in caplog.records]


# ============================================================
# 0 值保真
# ============================================================


class TestZeroValuesPreserved:
    def test_daily_quotes_zero_fields_kept(self):
        df = pd.DataFrame([{
            "symbol": "000001", "日期": "2024-01-15",
            "开盘": 0.0, "收盘": 0.0, "最高": 0.0, "最低": 0.0,
            "昨收": 0.0, "涨跌额": 0.0, "涨跌幅": 0.0,
            "成交量": 0, "成交额": 0.0, "换手率": 0.0,
        }])
        results = _adapter().adapt_daily_quotes(df)
        assert len(results) == 1
        r = results[0]
        assert r.open == 0.0
        assert r.close == 0.0
        assert r.high == 0.0
        assert r.low == 0.0
        assert r.pre_close == 0.0
        assert r.change == 0.0
        assert r.pct_chg == 0.0
        assert r.volume == 0.0
        assert r.amount == 0.0
        assert r.turnover_rate == 0.0

    def test_daily_quotes_primary_zero_not_overridden_by_alias(self):
        """主字段为 0 时不得回落到备用字段的非零值。"""
        df = pd.DataFrame([{
            "symbol": "000001", "trade_date": "2024-01-15",
            "close": 0.0, "收盘": 10.0,
            "pct_chg": 0.0, "涨跌幅": 5.0,
            "volume": 0, "成交量": 100,
            "amount": 0.0, "成交额": 999.0,
        }])
        r = _adapter().adapt_daily_quotes(df)[0]
        assert r.close == 0.0
        assert r.pct_chg == 0.0
        assert r.volume == 0.0
        assert r.amount == 0.0

    def test_market_quotes_zero_fields_kept(self):
        df = pd.DataFrame([{
            "symbol": "000001", "最新价": 0.0, "昨收": 0.0, "涨跌幅": 0.0,
            "今开": 0.0, "最高": 0.0, "最低": 0.0,
            "成交量": 0.0, "成交额": 0.0, "换手率": 0.0,
        }])
        r = _adapter().adapt_market_quotes(df)[0]
        assert r.close == 0.0
        assert r.pre_close == 0.0
        assert r.pct_chg == 0.0
        assert r.open == 0.0
        assert r.high == 0.0
        assert r.low == 0.0
        assert r.volume == 0.0
        assert r.amount == 0.0
        assert r.turnover_rate == 0.0
        assert r.last_price == 0.0
        assert r.last_volume == 0.0

    def test_money_flow_zero_fields_kept(self):
        df = pd.DataFrame([{
            "股票代码": "000001", "日期": "2026-12-16",
            "主力净流入-净额": 0.0, "主力净流入-净占比": 0.0,
            "超大单净流入-净额": 0.0, "大单净流入-净额": 0.0,
            "中单净流入-净额": 0.0, "小单净流入-净额": 0.0,
        }])
        r = _adapter().adapt_money_flow(df)[0]
        assert r.main_net_inflow == 0.0
        assert r.main_net_inflow_pct == 0.0
        assert r.huge_net_inflow == 0.0
        assert r.large_net_inflow == 0.0
        assert r.medium_net_inflow == 0.0
        assert r.small_net_inflow == 0.0

    def test_margin_and_dragon_and_block_zero_fields_kept(self):
        margin = pd.DataFrame([{
            "标的证券代码": "000001", "信用交易日期": "20261216",
            "融资余额": 0.0, "融券余额": 0.0, "融资买入额": 0.0,
            "融券卖出量": 0.0, "融资融券余额": 0.0, "融券余量": 0.0,
        }])
        m = _adapter().adapt_margin_trading(margin)[0]
        assert m.margin_balance == 0.0
        assert m.short_balance == 0.0
        assert m.margin_buy_amount == 0.0
        assert m.short_sell_volume == 0.0
        assert m.total_balance == 0.0
        assert m.short_volume == 0.0

        lhb = pd.DataFrame([{
            "代码": "000001", "名称": "平安银行", "上榜日": "2026-12-16",
            "收盘价": 0.0, "涨跌幅": 0.0,
            "龙虎榜买入额": 0.0, "龙虎榜卖出额": 0.0, "龙虎榜净买额": 0.0,
        }])
        d = _adapter().adapt_dragon_tiger(lhb)[0]
        assert d.close == 0.0
        assert d.pct_chg == 0.0
        assert d.buy_amount == 0.0
        assert d.sell_amount == 0.0
        assert d.net_amount == 0.0

        block = pd.DataFrame([{
            "证券代码": "000001", "交易日期": "2026-12-11", "证券简称": "平安银行",
            "成交价": 0.0, "成交量": 0.0, "成交额": 0.0,
            "买方营业部": "机构专用", "卖方营业部": "机构专用",
        }])
        b = _adapter().adapt_block_trade(block)[0]
        assert b.price == 0.0
        assert b.volume == 0.0
        assert b.amount == 0.0

    def test_intraday_zero_fields_kept(self):
        df = pd.DataFrame([{
            "symbol": "000001", "时间": "2026-12-16 15:00:00",
            "开盘": 0.0, "收盘": 0.0, "最高": 0.0, "最低": 0.0,
            "成交量": 0.0, "成交额": 0.0, "涨跌幅": 0.0,
        }])
        r = _adapter().adapt_intraday_quotes(df)[0]
        assert r.open == 0.0
        assert r.close == 0.0
        assert r.high == 0.0
        assert r.low == 0.0
        assert r.volume == 0.0
        assert r.amount == 0.0
        assert r.pct_chg == 0.0


# ============================================================
# 单位换算
# ============================================================


class TestVolumeAmountUnits:
    def test_daily_eastmoney_lots_to_shares(self):
        df = pd.DataFrame([{
            "symbol": "000001", "日期": "2024-01-15",
            "开盘": 1700.0, "收盘": 1710.0, "最高": 1720.0, "最低": 1690.0,
            "成交量": 30000, "成交额": 51000000,
        }])
        r = _adapter().adapt_daily_quotes(df)[0]
        assert r.volume == 30000 * 100
        assert r.amount == 51000000

    def test_daily_sina_english_already_shares(self):
        df = pd.DataFrame([{
            "symbol": "000001", "date": "2026-12-16",
            "open": 11.88, "high": 11.95, "low": 11.85, "close": 11.85,
            "volume": 114326261.0, "amount": 1359371000.0,
        }])
        r = _adapter().adapt_daily_quotes(df)[0]
        assert r.volume == 114326261.0
        assert r.amount == 1359371000.0

    def test_daily_sina_fallback_derives_prev_close_and_turnover_pct(self):
        """新浪回退路径：缺昨收时用上一行收盘补齐，turnover 小数比例 ×100 为百分比。"""
        df = pd.DataFrame([
            {
                "symbol": "000001", "date": "2026-12-15",
                "open": 11.93, "high": 12.01, "low": 11.90, "close": 11.91,
                "volume": 97023200.0, "amount": 1158934629.0,
                "outstanding_share": 19405684991.0, "turnover": 0.004999730751323521,
            },
            {
                "symbol": "000001", "date": "2026-12-16",
                "open": 11.88, "high": 11.95, "low": 11.85, "close": 11.85,
                "volume": 114326261.0, "amount": 1359371444.0,
                "outstanding_share": 19405684991.0, "turnover": 0.005891379822614992,
            },
        ])
        rows = _adapter().adapt_daily_quotes(df)
        assert rows[0].pre_close is None  # 区间首行无前收，不臆造
        assert rows[0].turnover_rate == 0.5
        assert rows[1].pre_close == 11.91
        assert rows[1].change == -0.06
        assert rows[1].pct_chg == -0.5038
        assert rows[1].turnover_rate == 0.5891

    def test_market_quotes_eastmoney_spot_lots_to_shares(self):
        df = pd.DataFrame([{
            "代码": "000001", "最新价": 11.85, "昨收": 11.91, "涨跌幅": -0.5,
            "今开": 11.88, "最高": 11.95, "最低": 11.85,
            "成交量": 1143263, "成交额": 1359370000.0, "换手率": 0.59,
        }])
        r = _adapter().adapt_market_quotes(df)[0]
        assert r.symbol == "000001"
        assert r.open == 11.88
        assert r.pct_chg == -0.5
        assert r.volume == 1143263 * 100
        assert r.amount == 1359370000.0

    def test_market_quotes_sina_snapshot_dict_with_shares_marker(self):
        """quotes_batch 返回 {code: row}；新浪快照标注成交量为股，不换算。"""
        raw = {
            "000001": {
                "代码": "sz000001", "名称": "平安银行", "最新价": 11.85,
                "昨收": 11.91, "涨跌幅": -0.504, "今开": 11.88,
                "最高": 11.95, "最低": 11.85,
                "成交量": 114326261.0, "成交额": 1359371000.0,
                "_volume_unit": "股", "_amount_unit": "元",
            }
        }
        results = _adapter().adapt_market_quotes(raw)
        assert len(results) == 1
        r = results[0]
        assert r.symbol == "000001"
        assert r.close == 11.85
        assert r.volume == 114326261.0
        assert r.amount == 1359371000.0

    def test_market_quotes_tencent_dict_lots_and_ten_thousand_yuan(self):
        raw = {
            "000001": {
                "name": "平安银行", "price": 11.85, "pre_close": 11.91,
                "change": -0.06, "change_pct": -0.5, "open": 11.88,
                "high": 11.95, "low": 11.85,
                "volume": 1143263, "amount": 135937.0,
                "turnover_rate": 0.59, "pe": 5.29,
                "_volume_unit": "手", "_amount_unit": "万元",
            }
        }
        results = _adapter().adapt_market_quotes(raw)
        assert len(results) == 1
        r = results[0]
        assert r.symbol == "000001"
        assert r.pct_chg == -0.5
        assert r.volume == 1143263 * 100
        assert r.amount == 135937.0 * 10000

    def test_intraday_eastmoney_lots_to_shares(self):
        df = pd.DataFrame([{
            "symbol": "000001", "时间": "2026-12-16 15:00:00",
            "开盘": 11.90, "收盘": 11.85, "最高": 11.91, "最低": 11.85,
            "成交量": 158526, "成交额": 188228917.47, "涨跌幅": -0.42,
        }])
        r = _adapter().adapt_intraday_quotes(df)[0]
        assert r.symbol == "000001"
        assert r.freq == "30min"
        assert r.volume == 158526 * 100
        assert r.amount == 188228917.47

    def test_intraday_sina_english_already_shares(self):
        df = pd.DataFrame([{
            "symbol": "000001", "day": "2026-12-16 15:00:00",
            "open": 11.90, "high": 11.91, "low": 11.85, "close": 11.85,
            "volume": 15852628, "amount": 188228917.4685,
        }])
        r = _adapter().adapt_intraday_quotes(df)[0]
        assert r.volume == 15852628
        assert r.amount == 188228917.4685

    def test_block_trade_shares_and_yuan_not_scaled(self):
        """stock_dzjy_mrmx 实测成交量=股、成交额=元（208100 × 12.1 ≈ 2,518,000）。"""
        df = pd.DataFrame([{
            "证券代码": "000001", "交易日期": "2026-12-11",
            "证券简称": "平安银行", "成交价": 12.1,
            "成交量": 208100, "成交额": 2518000,
            "买方营业部": "机构专用", "卖方营业部": "机构专用",
        }])
        r = _adapter().adapt_block_trade(df)[0]
        assert r.symbol == "000001"
        assert r.trade_date == "2026-12-11"
        assert r.name == "平安银行"
        assert r.volume == 208100
        assert r.amount == 2518000
        assert abs(r.price * r.volume - r.amount) < 100


# ============================================================
# 唯一键校验：缺键丢行并汇总计数
# ============================================================


class TestMissingKeyDropped:
    def test_daily_quotes_drops_missing_symbol_or_date(self, caplog):
        df = pd.DataFrame([
            {"symbol": "000001", "日期": "2024-01-15", "收盘": 10.0},
            {"symbol": "000002", "日期": None, "收盘": 11.0},
            {"symbol": "", "日期": "2024-01-16", "收盘": 12.0},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            results = _adapter().adapt_daily_quotes(df)
        assert len(results) == 1
        assert results[0].symbol == "000001"
        msg = " | ".join(_messages(caplog))
        assert "daily_quotes" in msg and "2/3" in msg
        assert "symbol=1" in msg and "trade_date=1" in msg

    def test_money_flow_drops_missing_symbol_or_date(self, caplog):
        df = pd.DataFrame([
            {"股票代码": "000001", "日期": "2026-12-16", "主力净流入-净额": 1.0},
            {"股票代码": "000002", "主力净流入-净额": 2.0},
            {"日期": "2026-12-16", "主力净流入-净额": 3.0},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            results = _adapter().adapt_money_flow(df)
        assert len(results) == 1
        assert results[0].symbol == "000001"
        msg = " | ".join(_messages(caplog))
        assert "money_flow" in msg and "2/3" in msg
        assert "symbol=1" in msg and "trade_date=1" in msg

    def test_margin_trading_drops_missing_keys_and_maps_sse_fields(self, caplog):
        df = pd.DataFrame([
            {"标的证券代码": "600000", "信用交易日期": "20261216",
             "融资余额": 100.0, "融资买入额": 10.0},
            {"信用交易日期": "20261216", "融资余额": 200.0},
            {"标的证券代码": "600001", "融资余额": 300.0},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            results = _adapter().adapt_margin_trading(df)
        assert len(results) == 1
        r = results[0]
        assert r.symbol == "600000"
        assert r.trade_date == "2026-12-16"
        assert r.margin_balance == 100.0
        assert r.margin_buy_amount == 10.0
        msg = " | ".join(_messages(caplog))
        assert "margin_trading" in msg and "2/3" in msg
        assert "symbol=1" in msg and "trade_date=1" in msg

    def test_dragon_tiger_drops_missing_keys_and_maps_em_fields(self, caplog):
        df = pd.DataFrame([
            {"代码": "000001", "名称": "平安银行", "上榜日": "2026-12-16",
             "收盘价": 11.85, "涨跌幅": 5.0, "解读": "主力做T",
             "龙虎榜买入额": 100.0, "龙虎榜卖出额": 60.0, "龙虎榜净买额": 40.0},
            {"代码": "000002", "龙虎榜买入额": 1.0},
            {"上榜日": "2026-12-16", "龙虎榜买入额": 2.0},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            results = _adapter().adapt_dragon_tiger(df)
        assert len(results) == 1
        r = results[0]
        assert r.symbol == "000001"
        assert r.trade_date == "2026-12-16"
        assert r.reason == "主力做T"
        assert r.buy_amount == 100.0
        assert r.sell_amount == 60.0
        assert r.net_amount == 40.0
        msg = " | ".join(_messages(caplog))
        assert "dragon_tiger" in msg and "2/3" in msg
        assert "symbol=1" in msg and "trade_date=1" in msg

    def test_block_trade_drops_missing_keys(self, caplog):
        df = pd.DataFrame([
            {"证券代码": "000001", "交易日期": "2026-12-11",
             "成交价": 12.1, "成交量": 100, "成交额": 1210},
            {"证券代码": "000002", "成交价": 10.0},
            {"交易日期": "2026-12-11", "成交价": 11.0},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            results = _adapter().adapt_block_trade(df)
        assert len(results) == 1
        assert results[0].symbol == "000001"
        msg = " | ".join(_messages(caplog))
        assert "block_trade" in msg and "2/3" in msg
        assert "symbol=1" in msg and "trade_date=1" in msg

    def test_intraday_drops_missing_symbol_or_datetime(self, caplog):
        df = pd.DataFrame([
            {"symbol": "000001", "时间": "2026-12-16 15:00:00", "收盘": 11.85},
            {"symbol": "000002", "收盘": 10.0},
            {"时间": "2026-12-16 15:00:00", "收盘": 12.0},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            results = _adapter().adapt_intraday_quotes(df)
        assert len(results) == 1
        assert results[0].symbol == "000001"
        msg = " | ".join(_messages(caplog))
        assert "intraday_quotes" in msg and "2/3" in msg
        assert "symbol=1" in msg and "datetime=1" in msg

    def test_market_quotes_drops_missing_symbol(self, caplog):
        df = pd.DataFrame([
            {"代码": "000001", "最新价": 11.85, "成交量": 100, "成交额": 1185},
            {"最新价": 10.0, "成交量": 200, "成交额": 2000},
        ])
        with caplog.at_level(logging.WARNING, logger=ADAPTER_LOGGER):
            results = _adapter().adapt_market_quotes(df)
        assert len(results) == 1
        assert results[0].symbol == "000001"
        msg = " | ".join(_messages(caplog))
        assert "market_quotes" in msg and "1/2" in msg
        assert "symbol=1" in msg


# ============================================================
# 财务公告日映射
# ============================================================


class TestFinancialAnnounceDate:
    def test_maps_announce_date_from_ann_date_and_chinese_alias(self):
        df = pd.DataFrame([
            {"symbol": "000001", "report_period": "2026-09-30",
             "ann_date": "2026-10-24", "revenue": 1e9},
            {"symbol": "000002", "report_period": "2026-09-30",
             "最新公告日期": "2026-10-25 00:00:00", "revenue": 2e9},
            {"symbol": "000003", "report_period": "2026-09-30",
             "announce_date": "20261026", "revenue": 3e9},
            {"symbol": "000004", "report_period": "2026-09-30", "revenue": 4e9},
        ])
        results = _adapter().adapt_financial_data(df)
        assert [r.announce_date for r in results] == [
            "2026-10-24", "2026-10-25", "2026-10-26", None,
        ]

    def test_em_batch_renamed_row_carries_announce_date(self):
        yjbb = _rename_key_cols(pd.DataFrame([{
            "股票代码": "000001", "每股收益": 1.2,
            "营业总收入-营业总收入": 1e9, "净利润-净利润": 2e8,
            "每股净资产": 10.0, "净资产收益率": 18.0,
            "销售毛利率": 35.0, "最新公告日期": "2026-09-12",
        }]), _YJBB_KEY_COLS)
        yjbb["report_period"] = "2026-06-30"
        yjbb["statement_type"] = "indicator"
        r = _adapter().adapt_financial_data(yjbb)[0]
        assert r.symbol == "000001"
        assert r.report_period == "2026-06-30"
        assert r.announce_date == "2026-09-12"

    def test_build_financial_row_extracts_notice_date(self):
        tables = {
            "abstract": pd.DataFrame([{"报告期": "2026-09-30"}]),
            "balance": pd.DataFrame([{
                "REPORT_DATE": "2026-09-30 00:00:00",
                "NOTICE_DATE": "2026-10-24 00:00:00",
                "总资产": 100.0,
            }]),
        }
        row = _build_financial_row("000001", tables)
        assert row["report_period"] == "2026-09-30"
        assert row["announce_date"] == "2026-10-24"
        r = _adapter().adapt_financial_data(pd.DataFrame([row]))[0]
        assert r.announce_date == "2026-10-24"

    def test_financial_zero_values_preserved(self):
        df = pd.DataFrame([{
            "symbol": "000001", "report_period": "2026-09-30",
            "revenue": 0.0, "营业收入": 9e8,
            "net_profit": 0.0, "净利润": 2e8,
            "roe": 0.0, "gross_margin": 0.0, "debt_ratio": 0.0,
            "eps": 0.0, "bps": 0.0,
        }])
        r = _adapter().adapt_financial_data(df)[0]
        assert r.revenue == 0.0
        assert r.net_profit == 0.0
        assert r.roe == 0.0
        assert r.gross_margin == 0.0
        assert r.debt_ratio == 0.0
        assert r.eps == 0.0
        assert r.bps == 0.0
