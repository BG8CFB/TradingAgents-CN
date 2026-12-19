"""策略模板过滤/排序与每日推荐落库测试。"""
import pytest

pytestmark = pytest.mark.requires_db

from app.data.storage.mongo.client import get_motor_db
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.factor_scores_repo import FactorScoresRepo
from app.services.screening.strategy_service import StrategyService

_STRATEGY_IDS = ("volume_breakout", "trend_pullback", "oversold_rebound",
                 "high_roe_low_val", "quality_growth", "steady_inflow")


async def _cleanup():
    db = get_motor_db()
    await db[get_collection_name("factor_scores", "CN")].delete_many(
        {"symbol": {"$regex": "^TESTS"}})
    await db[get_collection_name("screening_recommendations", "CN")].delete_many(
        {"strategy_id": {"$in": list(_STRATEGY_IDS)}})


async def _seed_factors():
    """3 只股 × 同一 trade_date，量纲设计使 volume_breakout 只命中 2 只。"""
    await _cleanup()
    rows = [
        # 命中全部硬条件 + short_term 分最高
        {"symbol": "TESTS001", "trade_date": "2026-09-11", "name": "甲", "industry": "银行",
         "bias_ma20": 3.0, "turnover_amp": 2.0, "macd_golden_days": 3, "main_inflow_5d": 1e8,
         "score_short_term": 95.0, "score_balanced": 80.0, "score_value": 40.0, "ret_5d": 5.0},
        # 命中全部硬条件 + 分数次高
        {"symbol": "TESTS002", "trade_date": "2026-09-11", "name": "乙", "industry": "医药",
         "bias_ma20": 1.0, "turnover_amp": 1.6, "macd_golden_days": 2, "main_inflow_5d": 5e7,
         "score_short_term": 88.0, "score_balanced": 70.0, "score_value": 50.0, "ret_5d": 2.0},
        # 不命中：bias_ma20 < 0
        {"symbol": "TESTS003", "trade_date": "2026-09-11", "name": "丙", "industry": "电子",
         "bias_ma20": -1.0, "turnover_amp": 3.0, "macd_golden_days": 4, "main_inflow_5d": 2e8,
         "score_short_term": 99.0, "score_balanced": 90.0, "score_value": 60.0, "ret_5d": 8.0},
    ]
    await FactorScoresRepo().upsert_many(rows, market="CN")


async def test_list_strategies():  # 只读 YAML，不触 DB，无需 real_mongo_db
    strategies = await StrategyService().list_strategies()
    assert len(strategies) == 6
    default = [s for s in strategies if s["is_default"]]
    assert len(default) == 1 and default[0]["id"] == "volume_breakout"
    s0 = strategies[0]
    assert {"id", "name", "description", "style", "top_n", "is_default",
            "filters"} <= set(s0)


async def test_run_strategy_filters_and_sorts(real_mongo_db):
    await _seed_factors()
    result = await StrategyService().run_strategy("volume_breakout")
    assert result["total"] == 2
    assert [i["symbol"] for i in result["items"]] == ["TESTS001", "TESTS002"]
    item = result["items"][0]
    assert item["score"] == 95.0
    assert item["signals"]  # 命中信号非空
    assert result["as_of"] == "2026-09-11"
    await _cleanup()


async def test_run_strategy_extra_industry_filter(real_mongo_db):
    await _seed_factors()
    result = await StrategyService().run_strategy(
        "volume_breakout", extra_conditions=[{"field": "industry", "op": "==", "value": "银行"}])
    assert result["total"] == 1
    assert result["items"][0]["symbol"] == "TESTS001"
    await _cleanup()


async def test_board_universe_uses_factor_day_and_intersects_conditions(isolated_mongo_db):
    day = "2021-04-02"
    base = dict(trade_date=day, industry="软件", bias_ma20=3.0, turnover_amp=2.0,
                macd_golden_days=3, main_inflow_5d=1e8, score_short_term=90.0)
    rows = [
        {"symbol": "300001"}, {"symbol": "300002", "industry": "医药"},
        {"symbol": "300003"}, {"symbol": "600000"}, {"symbol": "002001"},
        {"symbol": "600001", "market": "科创板"},
        {"symbol": "600002", "market": "主板", "board": "创业板"},
        {"symbol": "UNKNOWN"},
    ]
    await FactorScoresRepo().upsert_many([{**base, **row} for row in rows], market="CN")

    async def select(universe):
        result = await StrategyService().run_strategy(
            "volume_breakout", universe=universe, date="2021-04-06",
            exclude_st=False, exclude_suspended=False, exclude_new_days=0,
        )
        assert result["as_of"] == day
        return {item["symbol"] for item in result["items"]}

    assert await select({
        "symbols": ["300001.SZ", "300002", "600000", "600001", "600002"],
        "industries": ["软件", "银行"], "market": ["创业板", "科创板"],
    }) == {"300001", "600001", "600002"}
    assert await select({"market": "主板"}) == {"600000"}
    assert await select({"market": "中小板"}) == {"002001"}
    assert await select({"market": ["cn", "A股", "ALL"]}) == {row["symbol"] for row in rows}


async def test_generate_daily_recommendations_persists(real_mongo_db):
    await _seed_factors()
    summary = await StrategyService().generate_daily_recommendations()
    assert summary["strategies_written"] == 6
    db = get_motor_db()
    coll = db[get_collection_name("screening_recommendations", "CN")]
    doc = await coll.find_one({"strategy_id": "volume_breakout"})
    assert doc and doc["trade_date"] == "2026-09-11"
    assert doc["insight_status"] == "none"
    assert len(doc["items"]) == 2
    # 幂等：重跑不产生重复文档
    await StrategyService().generate_daily_recommendations()
    cnt = await coll.count_documents({"strategy_id": "volume_breakout"})
    assert cnt == 1
    await _cleanup()


_TESTQ_AS_OF = "2026-09-11"
_TESTQ_SYMBOLS = [f"TESTQ{i:03d}" for i in range(1, 7)]


async def _cleanup_testq():
    db = get_motor_db()
    for domain in ("factor_scores", "daily_quotes", "market_quotes"):
        await db[get_collection_name(domain, "CN")].delete_many(
            {"symbol": {"$in": _TESTQ_SYMBOLS}})


async def _seed_testq():
    """停牌冲突场景：日线/快照互相矛盾、未来快照、无日期快照、缺失行情。"""
    await _cleanup_testq()
    rows = [{
        "symbol": sym, "trade_date": _TESTQ_AS_OF, "name": f"样本{sym[-3:]}",
        "industry": "银行", "bias_ma20": 3.0, "turnover_amp": 2.0,
        "macd_golden_days": 3, "main_inflow_5d": 1e8,
        "score_short_term": 90.0, "score_balanced": 80.0,
        "score_value": 40.0, "ret_5d": 5.0,
    } for sym in _TESTQ_SYMBOLS]
    await FactorScoresRepo().upsert_many(rows, market="CN")
    db = get_motor_db()
    daily = db[get_collection_name("daily_quotes", "CN")]
    quotes = db[get_collection_name("market_quotes", "CN")]
    # TESTQ001 过去停牌今日复牌：前一日停牌，当日日线放量；未来快照仍标停牌
    await daily.insert_one({"symbol": "TESTQ001", "trade_date": "2026-09-10",
                            "period": "daily", "volume": 0.0,
                            "suspended": True, "status": "suspended"})
    await daily.insert_one({"symbol": "TESTQ001", "trade_date": _TESTQ_AS_OF,
                            "period": "daily", "volume": 1000.0,
                            "suspended": False, "status": "normal"})
    await quotes.insert_one({"symbol": "TESTQ001", "trade_date": "2026-09-12",
                             "volume": 0.0, "suspended": True,
                             "status": "suspended"})
    # TESTQ002 反向：前一日正常，当日停牌，同日快照却显示正常
    await daily.insert_one({"symbol": "TESTQ002", "trade_date": "2026-09-10",
                            "period": "daily", "volume": 1000.0,
                            "suspended": False, "status": "normal"})
    await daily.insert_one({"symbol": "TESTQ002", "trade_date": _TESTQ_AS_OF,
                            "period": "daily", "volume": 0.0,
                            "suspended": True, "status": "suspended"})
    await quotes.insert_one({"symbol": "TESTQ002", "trade_date": _TESTQ_AS_OF,
                             "volume": 1000.0, "suspended": False,
                             "status": "normal"})
    # TESTQ003 只有未来日停牌快照，不得当作当日停牌
    await quotes.insert_one({"symbol": "TESTQ003", "trade_date": "2026-09-12",
                             "volume": 0.0, "suspended": True,
                             "status": "suspended"})
    # TESTQ004 无日线，回退到完全同日的停牌快照
    await quotes.insert_one({"symbol": "TESTQ004", "trade_date": _TESTQ_AS_OF,
                             "volume": 0.0, "suspended": True,
                             "status": "suspended"})
    # TESTQ005 只有无日期快照，不得使用；TESTQ006 无任何行情，按未知保留
    await quotes.insert_one({"symbol": "TESTQ005",
                             "volume": 0.0, "suspended": True,
                             "status": "suspended"})


async def test_run_strategy_suspension_uses_as_of_day_quotes(real_mongo_db):
    await _seed_testq()
    try:
        result = await StrategyService().run_strategy(
            "volume_breakout", exclude_new_days=0)
        got = {i["symbol"] for i in result["items"] if i["symbol"].startswith("TESTQ")}
        assert got == {"TESTQ001", "TESTQ003", "TESTQ005", "TESTQ006"}
        assert result["as_of"] == _TESTQ_AS_OF
        assert result["exclusions"]["st"] == 0
        assert result["exclusions"]["suspended"] == 2
    finally:
        await _cleanup_testq()


async def test_daily_period_legacy_suspension_before_realtime_fallback(isolated_mongo_db):
    day = "2026-01-15"
    await isolated_mongo_db.stock_daily_quotes.insert_many([
        {"symbol": "300001", "trade_date": day, "volume": 0},
        {"symbol": "300002", "trade_date": day, "period": None, "volume": 0},
        {"symbol": "300002", "trade_date": day, "period": "daily", "volume": 100},
        {"symbol": "300003", "trade_date": day, "period": "weekly", "volume": 0},
    ])
    await isolated_mongo_db.market_quotes.insert_many([
        {"symbol": symbol, "trade_date": day, "volume": 200} for symbol in ("300001", "300003")
    ])
    rows = [{"symbol": symbol} for symbol in ("300001", "300002", "300003")]
    kept, exclusions = await StrategyService()._apply_exclusion_rules(
        rows, exclude_st=False, exclude_suspended=True, exclude_new_days=0, as_of=day,
    )
    assert [r["symbol"] for r in kept] == ["300002", "300003"]
    assert exclusions["suspended"] == 1


async def test_apply_exclusion_rules_without_as_of_keeps_legacy(real_mongo_db):
    await _seed_testq()
    try:
        rows = [{"symbol": s, "name": s}
                for s in ("TESTQ001", "TESTQ003", "TESTQ005")]
        kept, exclusions = await StrategyService()._apply_exclusion_rules(
            rows, exclude_st=False, exclude_suspended=True,
            exclude_new_days=0, as_of=None)
        # as_of 未传：保持原行为，只看 market_quotes 是否有停牌记录
        assert kept == []
        assert exclusions["suspended"] == 3
    finally:
        await _cleanup_testq()
