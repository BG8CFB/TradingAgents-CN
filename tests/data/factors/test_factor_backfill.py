"""因子分缺口补算：真实 MongoDB 上的「批算 → 制造缺口 → 补算 → 校验」。

背景：compute_and_store 只算 daily_quotes 的最新单日；某交易日跑批时当日行情尚未入库，
那天会被永久跳过。补算必须做到两点：
  ① 指定 as_of 时只用到该日为止的行情（动量因子取的是窗口末值，读到未来行情会算错日）；
  ② as_of 不在行情里时绝不落库（否则把上一日的结果错位写成 as_of）。
"""
import math

import pytest

pytestmark = pytest.mark.requires_db

from app.data.factors.engine import FactorScoreEngine
from app.data.storage.mongo.collections import get_collection_name
from tests.data.conftest import SEED_FACTOR_SYMBOLS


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
