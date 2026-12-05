"""复权因子期初值带入：窗口内无行但窗口之前有行的标的不得整列 NaN。

背景：AKShare 累计复权因子（新浪稀疏序列）与同步中断都会造成「行情窗口
内没有 adj_factors 行、窗口之前有行」。修复语义：取窗口前最近一行因子作
期初值写入窗口首行，组内前向填充铺开（as-of：期初因子持有到窗口内第一
个真实因子行）；库里从头到尾都没有因子行的标的保持 NaN（主分支）或按
既有降级置 1（全市场窗口空 + 无期初值的 else 分支）。
"""

import math

import numpy as np
import pandas as pd
import pytest

from app.data.factors.engine import FactorScoreEngine
from app.data.storage.mongo.collections import get_collection_name
from tests.data.conftest import SEED_FACTOR_SYMBOLS, _cleanup_factor_seeds


# ---------------------------------------------------------------------------
# 单元层：期初值写入（纯 pandas，不依赖数据库）
# ---------------------------------------------------------------------------
class TestApplyPriorAdjFactors:
    def test_writes_first_row_only_for_missing(self):
        """首行 NaN 的标的被写入期初值；首行已有真实值的标的不受影响。"""
        q = pd.DataFrame({
            "symbol": ["A"] * 3 + ["B"] * 3,
            "trade_date": ["d1", "d2", "d3"] * 2,
            "adj_factor": [2.0, 2.0, 2.0, np.nan, np.nan, np.nan],
        })
        out = FactorScoreEngine._apply_prior_adj_factors(q, {"B": 3.0, "C": 9.0})
        assert out.loc[0, "adj_factor"] == 2.0  # 已有值不被覆盖
        assert out.loc[3, "adj_factor"] == 3.0  # 首行写入期初值
        assert math.isnan(out.loc[4, "adj_factor"])  # 只写首行，其余留给 ffill
        assert "C" not in out["symbol"].values  # 不在 quotes 中的标的无影响

    def test_prior_then_ffill_asof_semantics(self):
        """期初值 + 组内 ffill = as-of：期初持有到第一个真实因子行。"""
        q = pd.DataFrame({
            "symbol": ["A"] * 4,
            "trade_date": ["d1", "d2", "d3", "d4"],
            "adj_factor": [np.nan, np.nan, 2.0, np.nan],
        })
        out = FactorScoreEngine._apply_prior_adj_factors(q, {"A": 1.5})
        out["adj_factor"] = out.groupby("symbol")["adj_factor"].ffill()
        assert out["adj_factor"].tolist() == [1.5, 1.5, 2.0, 2.0]

    def test_empty_prior_returns_unchanged(self):
        q = pd.DataFrame({
            "symbol": ["A"], "trade_date": ["d1"], "adj_factor": [np.nan],
        })
        out = FactorScoreEngine._apply_prior_adj_factors(q, {})
        assert out.equals(q)


# ---------------------------------------------------------------------------
# 真实库：期初值带入全链路（只补种 adj_factors 行，不重种行情）
# ---------------------------------------------------------------------------

def _adj_docs(symbol: str, pairs) -> list:
    return [{"symbol": symbol, "trade_date": d, "adj_factor": f,
             "data_source": "test"} for d, f in pairs]


async def _seed_adj(db, symbol: str, pairs):
    coll = db[get_collection_name("adj_factors", "CN")]
    await coll.delete_many({"symbol": symbol})
    if pairs:
        await coll.insert_many(_adj_docs(symbol, pairs))


@pytest.mark.requires_db
async def test_prior_factor_brought_into_window(real_mongo_db, seed_factor_inputs):
    """窗口内无行、窗口之前有行：期初值带入，ret_5d 等于用期初因子手算。

    TESTF002 窗口内常种因子 2.0（使窗口查询非空，走主分支）；TESTF001
    窗口内不种、只在窗口前（dates[0]，行情窗口为后 120 日）种一行 3.0。
    """
    db = real_mongo_db
    dates = seed_factor_inputs["dates"]
    win = dates[-120:]

    await _seed_adj(db, "TESTF001", [(dates[0], 3.0)])          # 仅窗口前
    await _seed_adj(db, "TESTF002", [(d, 2.0) for d in win])    # 窗口内常量

    try:
        engine = FactorScoreEngine()
        df = await engine.compute_factors("CN")
        got = df.set_index("symbol")

        c = seed_factor_inputs["cfg"]["TESTF001"]["close"][-120:]
        # 期初因子 3.0 常量持有整个窗口：ret_5d 因子约掉，等于价格手算。
        # 修复前（不带期初值）：TESTF001 窗口内无行 → close_adj NaN → ret_5d NaN
        assert math.isclose(got.loc["TESTF001", "ret_5d"],
                            (c[-1] / c[-6] - 1) * 100, rel_tol=1e-6)
        c2 = seed_factor_inputs["cfg"]["TESTF002"]["close"][-120:]
        assert math.isclose(got.loc["TESTF002", "ret_5d"],
                            (c2[-1] / c2[-6] - 1) * 100, rel_tol=1e-6)
    finally:
        await _cleanup_factor_seeds(db, SEED_FACTOR_SYMBOLS)


@pytest.mark.requires_db
async def test_all_window_missing_with_prior_uses_initial_value(
        real_mongo_db, seed_factor_inputs):
    """全市场窗口内无因子行（同步中断形态）：else 分支同样带期初值。

    TESTF001 只在窗口前有行（期初 3.0 生效）；TESTF002 从未有过因子行
    （维持既有降级 close_adj = close，ret_5d 仍按价格手算）。
    """
    db = real_mongo_db
    dates = seed_factor_inputs["dates"]
    await _seed_adj(db, "TESTF001", [(dates[5], 3.0)])  # dates[5] 在窗口前
    await _seed_adj(db, "TESTF002", [])                 # 确保无任何行

    try:
        engine = FactorScoreEngine()
        df = await engine.compute_factors("CN")
        got = df.set_index("symbol")

        c1 = seed_factor_inputs["cfg"]["TESTF001"]["close"][-120:]
        assert math.isclose(got.loc["TESTF001", "ret_5d"],
                            (c1[-1] / c1[-6] - 1) * 100, rel_tol=1e-6)
        c2 = seed_factor_inputs["cfg"]["TESTF002"]["close"][-120:]
        assert math.isclose(got.loc["TESTF002", "ret_5d"],
                            (c2[-1] / c2[-6] - 1) * 100, rel_tol=1e-6)
    finally:
        await _cleanup_factor_seeds(db, SEED_FACTOR_SYMBOLS)


@pytest.mark.requires_db
async def test_very_long_gap_still_brought_in(real_mongo_db, seed_factor_inputs):
    """窗口前最近一行在多年前（十年没分红的标的形态）：期初值照样带入。

    守卫点查询不带时间下界的语义——若实现加了「只查窗口前 N 天」的
    下界，这类标的的期初值会丢、整列退回 NaN。
    """
    db = real_mongo_db
    win = seed_factor_inputs["dates"][-120:]
    await _seed_adj(db, "TESTF001", [("2015-06-30", 4.0)])   # 十年前的唯一一行
    await _seed_adj(db, "TESTF002", [(d, 2.0) for d in win])  # 使窗口查询非空

    try:
        engine = FactorScoreEngine()
        df = await engine.compute_factors("CN")
        got = df.set_index("symbol")
        c = seed_factor_inputs["cfg"]["TESTF001"]["close"][-120:]
        # 常量因子 4.0 约掉：ret_5d 等于价格手算
        assert math.isclose(got.loc["TESTF001", "ret_5d"],
                            (c[-1] / c[-6] - 1) * 100, rel_tol=1e-6)
    finally:
        await _cleanup_factor_seeds(db, SEED_FACTOR_SYMBOLS)


@pytest.mark.requires_db
async def test_mid_window_gap_forward_filled(real_mongo_db, seed_factor_inputs):
    """窗口中段缺因子行：按标的 ffill（窗口内已知值向前填充）。"""
    db = real_mongo_db
    win = seed_factor_inputs["dates"][-120:]
    # 前 70 天与末 2 天有 2.0，中段 48 天不写行
    pairs = [(d, 2.0) for d in win[:70]] + [(d, 2.0) for d in win[118:]]
    await _seed_adj(db, "TESTF001", pairs)

    try:
        engine = FactorScoreEngine()
        df = await engine.compute_factors("CN")
        got = df.set_index("symbol")
        c = seed_factor_inputs["cfg"]["TESTF001"]["close"][-120:]
        # 常量因子 2.0（含 ffill 区）约掉：ret_5d 等于价格手算
        assert math.isclose(got.loc["TESTF001", "ret_5d"],
                            (c[-1] / c[-6] - 1) * 100, rel_tol=1e-6)
    finally:
        await _cleanup_factor_seeds(db, SEED_FACTOR_SYMBOLS)
