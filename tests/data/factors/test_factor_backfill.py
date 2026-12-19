"""因子分缺口补算：真实 MongoDB 上的「批算 → 制造缺口 → 补算 → 校验」。

背景：compute_and_store 只算 daily_quotes 的最新单日；某交易日跑批时当日行情尚未入库，
那天会被永久跳过。补算必须做到两点：
  ① 指定 as_of 时只用到该日为止的行情（动量因子取的是窗口末值，读到未来行情会算错日）；
  ② as_of 不在行情里时绝不落库（否则把上一日的结果错位写成 as_of）。
"""
import math

import numpy as np
import pytest

pytestmark = pytest.mark.requires_db

from app.data.factors.engine import FactorScoreEngine, _macd_golden_days
from app.data.schema.domains.factor_scores import SCORE_FIELDS
from app.data.storage.mongo.collections import get_collection_name
from tests.data.conftest import SEED_FACTOR_SYMBOLS


async def test_recompute_clears_unavailable_industry_and_style_scores(seed_factor_inputs):
    """同主键更新时，缺值也要覆盖已有行业和综合分，原始行情因子仍可复算。"""
    db, dates = seed_factor_inputs["db"], seed_factor_inputs["dates"]
    key = {"symbol": "TESTF001", "trade_date": dates[-2]}
    scores = db[get_collection_name("factor_scores", "CN")]
    await db[get_collection_name("basic_info", "CN")].update_one(
        {"symbol": key["symbol"]}, {"$set": {"board": "主板"}},
    )
    engine = FactorScoreEngine()
    assert (await engine.compute_and_store("CN", as_of=dates[-2]))["status"] == "ok"
    before = await scores.find_one(key)
    assert before["board"] == "主板"
    assert before["industry"] == "银行" and all(before[col] is not None for col in SCORE_FIELDS)
    await db[get_collection_name("basic_info", "CN")].update_one(
        {"symbol": key["symbol"]},
        {"$set": {"name": "后更名", "updated_at": f"{dates[-1]}T09:00:00+08:00"}, "$unset": {"industry": ""}},
    )
    assert (await engine.compute_and_store("CN", as_of=dates[-2]))["status"] == "ok"
    after = await scores.find_one(key)
    assert after["_id"] == before["_id"] and await scores.count_documents(key) == 1
    assert after["board"] is None
    assert after["industry"] is None and all(after[col] is None for col in SCORE_FIELDS)
    assert after["name"] == key["symbol"] and after["ret_5d"] == before["ret_5d"]


async def test_backfill_missing_refills_only_missing_dates(real_mongo_db, seed_factor_inputs):
    dates = seed_factor_inputs["dates"]  # 升序 130 个工作日
    fs_coll = real_mongo_db[get_collection_name("factor_scores", "CN")]
    engine = FactorScoreEngine()
    sym_filter = {"symbol": {"$in": SEED_FACTOR_SYMBOLS}}

    # 1) 正常批算：只落最新交易日
    latest = await engine.compute_and_store("CN")
    assert latest["status"] == "ok"
    assert latest["trade_date"] == dates[-1]
    assert await fs_coll.count_documents(sym_filter) == len(SEED_FACTOR_SYMBOLS)

    # 2) as_of 不在行情里：跳过且零写入
    absent = await engine.compute_and_store("CN", as_of="2099-12-31")
    assert absent == {
        "status": "skipped", "reason": "as_of_not_available",
        "as_of": "2099-12-31", "got": dates[-1],
    }
    assert await fs_coll.count_documents(sym_filter) == len(SEED_FACTOR_SYMBOLS)

    # 3) lookback=3 → 窗口 [d-1, d-2, d-3]，库里只有 d-1；max_dates=1 → 只补 d-2
    res = await engine.backfill_missing("CN", lookback=3, max_dates=1)
    assert res["missing"] == [dates[-2], dates[-3]]
    assert res["filled"] == [dates[-2]]
    assert res["failed"] == []
    assert await fs_coll.count_documents({"trade_date": dates[-2], **sym_filter}) == len(SEED_FACTOR_SYMBOLS)
    assert await fs_coll.count_documents({"trade_date": dates[-3], **sym_filter}) == 0

    # 4) 补算日的因子值必须是「该日」的值：ret_5d = close[d-2] / close[d-2 的 5 个交易日前] - 1
    close = seed_factor_inputs["cfg"]["TESTF001"]["close"][-120:]
    doc = await fs_coll.find_one({"trade_date": dates[-2], "symbol": "TESTF001"})
    assert doc is not None
    assert math.isclose(doc["ret_5d"], (close[-2] / close[-7] - 1) * 100, rel_tol=1e-6)
    latest_doc = await fs_coll.find_one({"trade_date": dates[-1], "symbol": "TESTF001"})
    assert math.isclose(latest_doc["ret_5d"], (close[-1] / close[-6] - 1) * 100, rel_tol=1e-6)
    assert latest_doc["ret_5d"] != doc["ret_5d"]

    # 5) 已补齐后再跑：没有缺口可补
    again = await engine.backfill_missing("CN", lookback=1, max_dates=1)
    assert again["missing"] == [] and again["filled"] == []
    assert again["status"] == "ok"


async def test_valuation_uses_as_of_not_latest(real_mongo_db, seed_factor_inputs):
    """补算日的估值必须是该日时点的值，不得读到其后的 daily_indicators。

    种子 pe 恒 20；往库里补一行「未来日」pe=5 / vr=0.1：修复前估值窗口
    无上界且末值取最新一天，会把未来的 5 写进历史分位与量比。
    """
    db = real_mongo_db
    dates = seed_factor_inputs["dates"]
    i_coll = db[get_collection_name("daily_indicators", "CN")]
    await i_coll.insert_one({
        "symbol": "TESTF001", "trade_date": "2026-09-14",
        "pe_ttm": 5.0, "pb": 0.5, "dividend_yield": 9.0, "volume_ratio": 0.1,
        "data_source": "test",
    })

    engine = FactorScoreEngine()
    res = await engine.compute_and_store("CN", as_of=dates[-2])
    assert res["status"] == "ok" and res["trade_date"] == dates[-2]

    fs = db[get_collection_name("factor_scores", "CN")]
    doc = await fs.find_one({"trade_date": dates[-2], "symbol": "TESTF001"})
    assert doc is not None
    # as_of 日窗口内 pe 恒 20 → 分位 100；读到未来则 cur=5 → 分位≈0.76
    assert doc["pe_ttm_percentile"] == 100.0
    # 量比取 as_of 日值（种子恒 1.8），不是未来日的 0.1
    assert doc["volume_ratio"] == 1.8
    assert doc["dividend_yield"] == 3.0


async def test_adj_factor_ffill_and_missing_stays_nan(real_mongo_db, seed_factor_inputs):
    """复权因子缺失日按标的前值填充；无任何已知值的标的保持 NaN。

    TESTF001 全窗口因子 2.0 但最后一天缺失：修复前按 1.0 补，close_adj
    末值差一个因子量级，ret_5d 与手算不符；TESTF002 无因子行，受影响因子
    应为 NaN（写入 None），不得假设 1.0。
    """
    db = real_mongo_db
    dates = seed_factor_inputs["dates"]
    a_coll = db[get_collection_name("adj_factors", "CN")]
    await a_coll.insert_many([
        {"symbol": "TESTF001", "trade_date": d, "adj_factor": 2.0,
         "data_source": "test"}
        for d in dates[:-1]  # 最后一天不写行 = 因子缺失
    ])

    engine = FactorScoreEngine()
    df = await engine.compute_factors("CN")
    got = df.set_index("symbol")

    c = seed_factor_inputs["cfg"]["TESTF001"]["close"][-120:]
    assert math.isclose(got.loc["TESTF001", "ret_5d"],
                        (c[-1] / c[-6] - 1) * 100, rel_tol=1e-6)
    assert math.isnan(got.loc["TESTF002", "ret_5d"])
    assert math.isnan(got.loc["TESTF002", "ret_60d"])
    assert math.isnan(got.loc["TESTF002", "macd_golden_days"])


def test_macd_golden_days_is_nan_when_prices_missing():
    """窗口内有缺失价（复权价算不出）时，金叉状态天数是 NaN。

    缺失会让 EMA 递推一路传染到末位，dif / dea 的比较全部为假；不拦的话
    得到「-窗口长度」这种看似有效的脏值（独立评审实测 -120），在趋势类因子里
    拿到最低的名次。
    """
    all_nan = np.full(120, np.nan)
    assert math.isnan(_macd_golden_days(all_nan))

    lead_nan = np.linspace(10.0, 20.0, 120)
    lead_nan[:30] = np.nan
    assert math.isnan(_macd_golden_days(lead_nan))

    complete = np.linspace(10.0, 20.0, 120)
    assert math.isfinite(_macd_golden_days(complete))


async def test_incomplete_day_counts_as_missing(real_mongo_db, seed_factor_inputs):
    """某日只写了半截（非 ST 股部分缺失）不算已补，backfill 必须重算。"""
    db = real_mongo_db
    dates = seed_factor_inputs["dates"]
    fs = db[get_collection_name("factor_scores", "CN")]
    engine = FactorScoreEngine()

    latest = await engine.compute_and_store("CN")
    assert latest["status"] == "ok"
    await fs.delete_one({"trade_date": dates[-1], "symbol": "TESTF002"})

    res = await engine.backfill_missing("CN", lookback=1, max_dates=1)
    assert dates[-1] in res["missing"]
    assert res["filled"] == [dates[-1]]
    assert res["status"] == "ok"
    assert await fs.count_documents(
        {"trade_date": dates[-1],
         "symbol": {"$in": SEED_FACTOR_SYMBOLS}}) == len(SEED_FACTOR_SYMBOLS)


async def test_quality_respects_announce_date(real_mongo_db, seed_factor_inputs):
    """质量因子按「公告日 ≤ as_of」取报告期，不读未来公告。

    种一季报（2026-03-31，公告 2026-04-30，roe=9）；as_of=2026-05-15 时
    中报（公告 2026-08-30，roe=18）尚未公告，必须取一季报的 roe。
    """
    db = real_mongo_db
    f_coll = db[get_collection_name("financial_data", "CN")]
    await f_coll.update_one(
        {"symbol": "TESTF001", "report_period": "2026-03-31"},
        {"$set": {
            "symbol": "TESTF001", "report_period": "2026-03-31",
            "statement_type": "indicator", "announce_date": "2026-04-30",
            "net_profit": 120.0, "roe": 9.0, "gross_margin": 30.0,
            "debt_ratio": 40.0, "data_source": "test",
        }}, upsert=True)

    engine = FactorScoreEngine()
    # as_of 需保证行情窗口 ≥ 60 个交易日（MIN_QUOTE_ROWS），取中报公告前的 7 月中
    df = await engine.compute_factors("CN", as_of="2026-07-15")
    got = df.set_index("symbol")
    assert got.loc["TESTF001", "roe"] == 9.0

    # as_of 晚于中报公告日 → 取最新期
    df2 = await engine.compute_factors("CN", as_of="2026-09-30")
    got2 = df2.set_index("symbol")
    assert got2.loc["TESTF001", "roe"] == 18.0
